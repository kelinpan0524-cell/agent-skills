#!/usr/bin/env python3
"""
统一「逐位置翻译任务清单」SQLite 管理器（100% Python 标准库）。
核心保障：
  1. 原件/任务库防覆写（assert_safe_output_path + atomic_write_text + 相对路径/指纹复核，P0-01）；
  2. 强来源绑定（job_id + source_sha256 + batch_id/active_batch_id + glossary_version），堵死跨库串写与旧批抢写；
  3. 词库快照冻结（glossary_snapshot_json）与词库变更旧记录置 stale（永不归零 attempt_no，持久化 qa_retry_count）；
  4. 状态白名单 DELIVERABLE_STATUSES：严禁将 QA 失败或 stale 项混充正式译文交付。
"""
from __future__ import annotations

import argparse, hashlib, html, json, os, sqlite3, sys, tempfile, uuid
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import glossary_qa as gqa  # noqa: E402

SUPPORTED_SCHEMA_VERSION = 1
DELIVERABLE_STATUSES = ("done", "needs_review")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS job_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
  item_id TEXT PRIMARY KEY, file_path TEXT NOT NULL, file_hash TEXT NOT NULL, locator TEXT NOT NULL,
  header_context TEXT NOT NULL DEFAULT '', column_role TEXT NOT NULL DEFAULT '', src_text TEXT NOT NULL,
  src_masked TEXT NOT NULL DEFAULT '', dnt_map_json TEXT NOT NULL DEFAULT '{}',
  matched_terms_json TEXT NOT NULL DEFAULT '[]', translatable INTEGER NOT NULL DEFAULT 1,
  preserve_reason TEXT NOT NULL DEFAULT '', cache_key TEXT NOT NULL DEFAULT '', tgt_masked TEXT, tgt_text TEXT,
  status TEXT NOT NULL DEFAULT 'pending', attempt_no INTEGER NOT NULL DEFAULT 0,
  active_batch_id TEXT NOT NULL DEFAULT '', glossary_version TEXT NOT NULL DEFAULT '',
  qa_retry_count INTEGER NOT NULL DEFAULT 0, qa_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_cache ON items(cache_key);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""): h.update(chunk)
    return h.hexdigest()


def assert_safe_output_path(src: Path, dst: Path) -> None:
    """P0-01 原件防损毁门禁：覆盖相对路径、软链接与硬链接，严禁输出指向受保护文件。"""
    src_p, dst_p = Path(src), Path(dst)
    if src_p.resolve(strict=False) == dst_p.resolve(strict=False):
        raise RuntimeError(f"安全红线（P0-01）：输出路径 {dst_p} 与受保护文件 {src_p} 指向同一文件，严禁覆写！")
    if src_p.exists() and dst_p.exists():
        try:
            if os.path.samefile(src_p, dst_p): raise RuntimeError(f"安全红线（P0-01）：输出路径 {dst_p} 与受保护文件 {src_p} 互为同一底层文件，严禁覆写！")
        except OSError: pass


def _guard_db_output(out_path: Path, db_path: Path, meta: dict[str, str]) -> list[Path]:
    dst, protected = Path(out_path), [Path(db_path)]
    sf, src_hash = meta.get("source_file", "").strip(), meta.get("source_sha256", "").strip()
    if sf:
        sf_p = Path(sf); protected.append(sf_p)
        if not sf_p.is_absolute() and not sf_p.exists() and dst.exists():
            raise RuntimeError(f"安全红线（P0-01）：源路径 '{sf}' 为不可定位相对路径，禁止覆盖已存在文件 {dst}！")
    for p in protected: assert_safe_output_path(p, dst)
    if src_hash and dst.is_file() and _sha256_file(dst) == src_hash:
        raise RuntimeError(f"安全红线（P0-01）：输出路径 {dst} 内容指纹与源原件一致（{src_hash[:12]}...），严禁覆写原件！")
    return protected


def atomic_write_text(out_path: Path, text: str, protected_paths: list[Path] | None = None) -> None:
    dst = Path(out_path)
    for p in (protected_paths or []): assert_safe_output_path(p, dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.tmp.", dir=str(dst.parent))
    tmp_p = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f: f.write(text)
        os.replace(tmp_p, dst)
    except Exception:
        tmp_p.unlink(missing_ok=True); raise


def assert_single_source(conn: sqlite3.Connection, file_hash: str, source_file: str) -> None:
    """P1-01 单源单库门禁：首版强制一个任务库只服务一份源文件，防止跨文件串译。"""
    meta = get_meta(conn)
    old_hash = meta.get("source_sha256", "").strip()
    if old_hash and old_hash != file_hash:
        raise RuntimeError(
            f"任务库单源门禁（P1-01）：任务库已绑定 '{meta.get('source_file', '')}' ({old_hash[:12]}...)，"
            f"拒绝复用给不同源文件 '{source_file}' ({file_hash[:12]}...)，请换用独立 --db！"
        )
    other = conn.execute("SELECT file_path FROM items WHERE file_hash != ? LIMIT 1", (file_hash,)).fetchone()
    if other is not None:
        raise RuntimeError(f"任务库单源门禁（P1-01）：任务库已含其他源文件 '{other['file_path']}' 的记录，拒绝混写！")


def store_glossary_snapshot(conn: sqlite3.Connection, pack_paths: list[Path], extra_terms: dict[str, str] | None = None) -> None:
    """P1-10 冻结词库快照进 job_meta，确保任务迁移或原路径消失后质检仍 100% 确定性。"""
    packs_data = []
    for p in pack_paths:
        pp = Path(p)
        if not pp.is_file():
            raise FileNotFoundError(f"词库文件不存在：{pp}")
        packs_data.append(json.loads(pp.read_text(encoding="utf-8")))
    set_meta(conn, {"glossary_snapshot_json": json.dumps({"packs": packs_data, "extra_terms": dict(extra_terms or {})}, ensure_ascii=False)})


def load_glossary_from_db(conn: sqlite3.Connection) -> gqa.GlossaryEngine:
    """P1-10 必须从冻结快照加载质检词库；快照缺失立即报错拒绝质检，绝不静默跳过。"""
    raw = get_meta(conn).get("glossary_snapshot_json", "").strip()
    if not raw:
        raise RuntimeError("任务库缺少冻结词库快照 glossary_snapshot_json（P1-10 防护），拒绝在无词库条件下质检提交！")
    try:
        snap = json.loads(raw)
        if not isinstance(snap, dict) or not isinstance(snap.get("packs"), list):
            raise ValueError("invalid snapshot schema")
    except Exception as exc:
        raise RuntimeError(f"词库快照 glossary_snapshot_json 损坏：{exc}") from exc
    return gqa.GlossaryEngine(pack_paths=[], extra_terms=snap.get("extra_terms") or {}, pack_dicts=snap["packs"])


def invalidate_on_glossary_change(conn: sqlite3.Connection, new_glossary_version: str) -> int:
    """P1-11 & P1-R04: 词库版本变动时将旧版本记录置为 stale（退出派发与交付），清 qa_retry_count 且永不归零 attempt_no。"""
    old_ver = get_meta(conn).get("glossary_version", "").strip()
    if not old_ver or old_ver == new_glossary_version:
        return 0
    cur = conn.execute(
        "UPDATE items SET status='stale', tgt_masked=NULL, tgt_text=NULL, qa_json='{}', active_batch_id='', "
        "qa_retry_count=0, updated_at=? WHERE translatable=1 AND glossary_version != ?",
        (now_iso(), new_glossary_version),
    )
    conn.commit()
    return cur.rowcount


def open_db(db_path: Path, init: bool = False) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    if init:
        conn.executescript(SCHEMA_SQL)
        conn.execute("INSERT OR IGNORE INTO job_meta(key, value) VALUES('manifest_schema_version', ?)", (str(SUPPORTED_SCHEMA_VERSION),))
        conn.execute("INSERT OR IGNORE INTO job_meta(key, value) VALUES('job_id', ?)", (uuid.uuid4().hex,))
        conn.commit()
    row = conn.execute("SELECT value FROM job_meta WHERE key='manifest_schema_version'").fetchone()
    if row is None:
        conn.close(); raise RuntimeError("任务库缺少 manifest_schema_version 元数据，拒绝操作。")
    if (db_ver := int(row["value"])) > SUPPORTED_SCHEMA_VERSION:
        conn.close()
        raise RuntimeError(f"版本不兼容（V01 防护）：任务库 schema={db_ver} 高于支持版本 {SUPPORTED_SCHEMA_VERSION}，禁止旧程序续写！")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)").fetchall()}
    for col, ddl in (("active_batch_id", "TEXT NOT NULL DEFAULT ''"), ("glossary_version", "TEXT NOT NULL DEFAULT ''"), ("qa_retry_count", "INTEGER NOT NULL DEFAULT 0")):
        if col not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")
    conn.execute("INSERT OR IGNORE INTO job_meta(key, value) VALUES('job_id', ?)", (uuid.uuid4().hex,))
    conn.commit()
    return conn


def make_cache_key(src: str, target_lang: str, header: str, col_role: str, glossary_ver: str, quality: str = "standard") -> str:
    return hashlib.sha256(json.dumps([src, target_lang, header, col_role, glossary_ver, quality], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def set_meta(conn: sqlite3.Connection, kv: dict[str, str]) -> None:
    for k, v in kv.items():
        conn.execute("INSERT INTO job_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
    conn.commit()


def get_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM job_meta").fetchall()}


def _scope_clause(meta: dict[str, str]) -> tuple[str, list[str]]:
    clauses, params = [], []
    if (sh := meta.get("source_sha256", "").strip()): clauses.append("file_hash=?"); params.append(sh)
    if (gv := meta.get("glossary_version", "").strip()): clauses.append("(glossary_version='' OR glossary_version=?)"); params.append(gv)
    if (sp := (meta.get("selected_pages_json") or meta.get("pdf_selected_pages") or "").strip()):
        pages = sorted({int(p) for p in json.loads(sp)})
        clauses.append(f"(locator NOT GLOB 'p[0-9]*#*' OR CAST(SUBSTR(locator,2,INSTR(locator,'#')-2) AS INTEGER) IN ({','.join(str(p) for p in pages)}))")
    return (" AND ".join(clauses) + " AND ") if clauses else "", params


def recover_running(db_path: Path) -> dict:
    """将中断残留的 running 单元恢复为 retry 并清空旧 active_batch_id。"""
    conn = open_db(db_path)
    meta = get_meta(conn)
    w, p = _scope_clause(meta)
    cur = conn.execute(f"UPDATE items SET status='retry', active_batch_id='', updated_at=? WHERE {w}translatable=1 AND status='running'", [now_iso(), *p])
    recovered = cur.rowcount
    conn.commit(); conn.close()
    return {"recovered_running": recovered}


def next_batch(db_path: Path, limit: int, out_path: Path | None) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    protected: list[Path] = []
    if out_path is not None:
        try: protected = _guard_db_output(out_path, db_path, meta)
        except Exception: conn.close(); raise

    src_hash, gl_ver = meta.get("source_sha256", "").strip(), meta.get("glossary_version", "").strip()
    batch_id, batch_units, cache_hits, last_rowid, ts, scan_chunk = uuid.uuid4().hex, [], 0, 0, now_iso(), max(limit * 2, 50)
    w, wp = _scope_clause(meta)
    while len(batch_units) < limit:
        rows = conn.execute(
            f"SELECT rowid AS _rid, * FROM items WHERE {w}translatable=1 AND status IN ('pending', 'retry') "
            "AND rowid > ? ORDER BY rowid LIMIT ?", [*wp, last_rowid, scan_chunk],
        ).fetchall()
        if not rows: break
        for r in rows:
            last_rowid = int(r["_rid"])
            c_sql = "SELECT tgt_masked, tgt_text, qa_json FROM items WHERE file_hash=? AND cache_key=? AND status='done'" + (" AND (glossary_version='' OR glossary_version=?)" if gl_ver else "") + " LIMIT 1"
            cached = conn.execute(c_sql, (r["file_hash"], r["cache_key"], gl_ver) if gl_ver else (r["file_hash"], r["cache_key"])).fetchone()
            if cached:
                conn.execute("UPDATE items SET tgt_masked=?, tgt_text=?, qa_json=?, status='done', active_batch_id='', updated_at=? WHERE item_id=?",
                             (cached["tgt_masked"], cached["tgt_text"], cached["qa_json"], ts, r["item_id"]))
                cache_hits += 1; continue
            new_attempt = int(r["attempt_no"]) + 1
            conn.execute("UPDATE items SET status='running', attempt_no=?, active_batch_id=?, updated_at=? WHERE item_id=?", (new_attempt, batch_id, ts, r["item_id"]))
            batch_units.append({
                "item_id": r["item_id"], "attempt_no": new_attempt, "batch_id": batch_id, "locator": r["locator"],
                "header_context": r["header_context"], "column_role": r["column_role"],
                "src_masked": r["src_masked"], "matched_terms": json.loads(r["matched_terms_json"]),
            })
            if len(batch_units) >= limit: break

    remaining = int(conn.execute(f"SELECT COUNT(*) FROM items WHERE {w}translatable=1 AND status IN ('pending', 'retry')", wp).fetchone()[0])
    payload = {
        "schema_version": SUPPORTED_SCHEMA_VERSION, "job_id": meta.get("job_id", ""), "source_sha256": src_hash,
        "batch_id": batch_id, "target_lang": meta.get("target_lang", "en"), "glossary_version": gl_ver or "none",
        "cache_hits": cache_hits, "remaining_pending": remaining, "units": batch_units,
    }
    if out_path is not None:
        try: atomic_write_text(out_path, json.dumps(payload, ensure_ascii=False, indent=2), protected_paths=protected)
        except Exception: conn.rollback(); conn.close(); raise
    conn.commit(); conn.close()
    return payload


def commit_batch(db_path: Path, in_path: Path) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    engine = load_glossary_from_db(conn)
    target_lang, db_job_id = meta.get("target_lang", "en"), meta.get("job_id", "").strip()
    src_hash, db_gl_ver = meta.get("source_sha256", "").strip(), meta.get("glossary_version", "").strip()

    data = json.loads(in_path.read_text(encoding="utf-8"))
    sub_job_id, sub_src_hash = str(data.get("job_id", "")).strip(), str(data.get("source_sha256", "")).strip()
    sub_gl_ver, sub_batch_id = str(data.get("glossary_version", "")).strip(), str(data.get("batch_id", "")).strip()
    if db_job_id and sub_job_id != db_job_id:
        conn.close(); raise RuntimeError(f"提交批次来源不匹配（P1-01）：job_id={sub_job_id!r} != {db_job_id!r}，拒绝跨库串写！")
    if src_hash and sub_src_hash != src_hash:
        conn.close(); raise RuntimeError(f"提交批次源文件指纹不匹配（P1-01）：source_sha256={sub_src_hash[:12]!r} != {src_hash[:12]!r}，拒绝提交！")
    if db_gl_ver and sub_gl_ver and sub_gl_ver != db_gl_ver:
        conn.close(); raise RuntimeError(f"提交批次词库版本已过期（P1-11）：{sub_gl_ver!r} != {db_gl_ver!r}，拒绝写入旧版本译文！")

    committed = ignored_stale = failed = warned = 0
    ts = now_iso()
    for unit in data.get("units", []):
        if not isinstance(unit, dict) or "item_id" not in unit or "attempt_no" not in unit:
            ignored_stale += 1; continue
        item_id, attempt_no = unit["item_id"], int(unit["attempt_no"])
        u_batch = str(unit.get("batch_id") or sub_batch_id).strip()
        row = conn.execute("SELECT * FROM items WHERE item_id=?", (item_id,)).fetchone()
        if (
            row is None or row["status"] != "running" or int(row["attempt_no"]) != attempt_no
            or not u_batch or row["active_batch_id"] != u_batch
            or (src_hash and row["file_hash"] != src_hash)
            or (db_gl_ver and row["glossary_version"] and row["glossary_version"] != db_gl_ver)
        ):
            ignored_stale += 1; continue

        raw_tgt = unit.get("tgt_masked")
        if not isinstance(raw_tgt, str) or not gqa.strip_invisible(raw_tgt):
            tgt_masked, tgt_restored = "", ""
            qa = {"status": "failed", "blockers": ["empty_translation: 译文为空、纯空白或非字符串"], "warnings": []}
        else:
            tgt_masked = raw_tgt
            dnt_map, matched = json.loads(row["dnt_map_json"]), json.loads(row["matched_terms_json"])
            tgt_restored = engine.restore_dnt(tgt_masked, dnt_map)
            qa = gqa.run_semantic_qa(row["src_text"], row["src_masked"], tgt_masked, tgt_restored, dnt_map, matched, engine, target_lang=target_lang)

        new_status = "failed" if qa["status"] == "failed" else ("needs_review" if qa["status"] == "warn" else "done")
        if new_status == "failed": failed += 1
        elif new_status == "needs_review": warned += 1

        cur = conn.execute(
            "UPDATE items SET tgt_masked=?, tgt_text=?, qa_json=?, status=?, active_batch_id='', updated_at=? "
            "WHERE item_id=? AND attempt_no=? AND active_batch_id=? AND status='running'",
            (tgt_masked, tgt_restored, json.dumps(qa, ensure_ascii=False), new_status, ts, item_id, attempt_no, u_batch),
        )
        if cur.rowcount == 1: committed += 1
        else: ignored_stale += 1

    conn.commit(); conn.close()
    return {"committed": committed, "ignored_stale_or_dup": ignored_stale, "needs_review": warned, "failed": failed}


def status_funnel(db_path: Path) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    w, wp = _scope_clause(meta)
    rows = conn.execute(f"SELECT translatable, status, COUNT(*) AS cnt FROM items WHERE {w}status != 'stale' GROUP BY translatable, status", wp).fetchall()
    conn.close()
    funnel = {"total_items": 0, "should_translate": 0, "translated_done": 0, "preserved_unmodified": 0,
              "skipped": 0, "needs_review": 0, "failed": 0, "pending_or_running": 0}
    st_map = {"done": "translated_done", "needs_review": "needs_review", "failed": "failed"}
    for r in rows:
        cnt = int(r["cnt"]); funnel["total_items"] += cnt
        if int(r["translatable"]) == 0:
            funnel["skipped" if r["status"] == "skipped" else "preserved_unmodified"] += cnt
        else:
            funnel["should_translate"] += cnt
            funnel[st_map.get(r["status"], "pending_or_running")] += cnt
    return {"meta": meta, "funnel": funnel}


def export_html(db_path: Path, out_path: Path, mode: str = "side-by-side") -> None:
    conn = open_db(db_path)
    meta = get_meta(conn)
    try: protected = _guard_db_output(out_path, db_path, meta)
    except Exception: conn.close(); raise
    w, wp = _scope_clause(meta)
    rows = conn.execute(f"SELECT * FROM items WHERE {w}status != 'stale' ORDER BY rowid", wp).fetchall()
    conn.close()

    trs = []
    for r in rows:
        qa, st = json.loads(r["qa_json"] or "{}"), r["status"]
        note = "; ".join(qa.get("blockers", []) + qa.get("warnings", [])) or r["preserve_reason"]
        if st in DELIVERABLE_STATUSES and r["tgt_text"] is not None: tgt_html = html.escape(r["tgt_text"])
        elif st == "failed": tgt_html = f"<span class='fail'>[QA FAILED]</span> {html.escape(r['src_text'])}"
        else: tgt_html = html.escape(f"[{r['preserve_reason'] or st}]")
        if mode == "stacked":
            trs.append(f"<tr><td class='loc'>{html.escape(r['locator'])}</td><td><div>{html.escape(r['src_text'])}</div><div class='tgt'>{tgt_html}</div></td><td class='st'>{html.escape(st)}<div class='note'>{html.escape(note)}</div></td></tr>")
        else:
            trs.append(f"<tr><td class='loc'>{html.escape(r['locator'])}</td><td>{html.escape(r['header_context'])}</td><td>{html.escape(r['src_text'])}</td><td class='tgt'>{tgt_html}</td><td class='st'>{html.escape(st)}<div class='note'>{html.escape(note)}</div></td></tr>")
    header_cols = "<th>位置</th><th>原文 / 译文</th><th>状态与说明</th>" if mode == "stacked" else "<th>位置</th><th>栏目</th><th>原文</th><th>译文</th><th>状态与说明</th>"
    doc = (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/><title>双语对照译稿</title>"
        "<style>@page{size:A4 landscape;margin:12mm}body{font-family:-apple-system,'PingFang SC','Noto Sans CJK SC',Arial,sans-serif;color:#1b1b1d;margin:18px}"
        "h2{margin-bottom:6px}.meta{color:#475569;font-size:12px;margin-bottom:14px}table{width:100%;border-collapse:collapse;table-layout:fixed}"
        "th,td{border:1px solid #cbd5e1;padding:6px 8px;font-size:12px;word-wrap:break-word;vertical-align:top}"
        "th{background:#1f2937;color:#fff;text-align:left}tr:nth-child(even){background:#f8fafc}"
        ".loc{width:14%;font-family:monospace;color:#334155}.st{width:16%}.tgt{color:#0f172a}"
        ".fail{display:inline-block;background:#dc2626;color:#fff;font-weight:700;padding:1px 5px;border-radius:3px;font-size:11px;margin-right:4px}"
        ".note{font-size:11px;color:#b45309;margin-top:3px}</style></head><body>"
        f"<h2>工业多格式双语对照译稿</h2><div class='meta'>目标语种：{html.escape(meta.get('target_lang', 'en'))} | 词库版本：{html.escape(meta.get('glossary_version', 'none'))} | 模式：{html.escape(mode)}</div>"
        f"<table><thead><tr>{header_cols}</tr></thead><tbody>{''.join(trs)}</tbody></table></body></html>"
    )
    atomic_write_text(out_path, doc, protected_paths=protected)


def _run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="manifest_st_") as td:
        tdir = Path(td)
        src_f, sym_f = tdir / "src.txt", tdir / "sym.txt"
        src_f.write_text("ORIG_KEEP", encoding="utf-8"); sym_f.symlink_to(src_f)
        src_h = _sha256_file(src_f)
        for bad_dst in (src_f, sym_f):
            try: assert_safe_output_path(src_f, bad_dst); raise AssertionError("P0-01 must block")
            except RuntimeError: pass
        db = tdir / "job.sqlite"
        conn = open_db(db, init=True)
        # 故意写入相对 source_file 模拟切换 cwd 后 P0-01 防护
        set_meta(conn, {"target_lang": "en", "glossary_version": "v1", "source_sha256": src_h, "source_file": "rel_missing.txt"})
        for fn in (lambda: assert_single_source(conn, "h2", "b.docx"), lambda: load_glossary_from_db(conn)):
            try: fn(); raise AssertionError("guard must reject")
            except RuntimeError: pass
        store_glossary_snapshot(conn, [], {})
        k1, k2 = make_cache_key("套", "en", "计量单位", "unit", "v1"), make_cache_key("套", "en", "零件名称", "part", "v1")
        assert k1 != k2
        ts = now_iso()
        conn.execute(
            "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,cache_key,glossary_version,status,attempt_no,updated_at) "
            "VALUES('u1','a.xlsx',?,'S!C2','计量单位','unit','套','套',?,'v1','pending',0,?),"
            "('u2','a.xlsx',?,'S!C3','计量单位','unit','套','套',?,'v1','pending',0,?),"
            "('u3','a.xlsx',?,'S!C4','零件名称','part','控制臂','控制臂',?,'v1','pending',0,?)", (src_h, k1, ts, src_h, k1, ts, src_h, k2, ts),
        )
        conn.commit(); conn.close()
        for bad_out in (src_f, db):
            try: next_batch(db, 1, bad_out); raise AssertionError("P0-01 next_batch must block")
            except RuntimeError: pass
        assert src_f.read_text(encoding="utf-8") == "ORIG_KEEP"
        b = next_batch(db, 1, tdir / "b1.json")
        assert len(b["units"]) == 1 and b["units"][0]["attempt_no"] == 1 and b["remaining_pending"] == 2
        in_f = tdir / "out.json"
        for bad_hdr in ({"job_id": "wrong", "source_sha256": src_h, "batch_id": b["batch_id"]}, {"job_id": b["job_id"], "source_sha256": "wrong", "batch_id": b["batch_id"]}):
            in_f.write_text(json.dumps({**bad_hdr, "units": [{"item_id": "u1", "attempt_no": 1, "tgt_masked": "Set"}]}), encoding="utf-8")
            try: commit_batch(db, in_f); raise AssertionError("P1-01 must block")
            except RuntimeError: pass
        in_f.write_text(json.dumps({"job_id": b["job_id"], "source_sha256": src_h, "batch_id": b["batch_id"], "units": [
            {"item_id": "u1", "attempt_no": 99, "tgt_masked": "WrongStale"}, {"item_id": "u1", "attempt_no": 1, "batch_id": "bad", "tgt_masked": "WrongBatch"},
            {"item_id": "u1", "attempt_no": 1, "tgt_masked": "Set"}, {"item_id": "u1", "attempt_no": 1, "tgt_masked": "Dup"},
        ]}), encoding="utf-8")
        c = commit_batch(db, in_f)
        assert c["committed"] == 1 and c["ignored_stale_or_dup"] == 3
        b2 = next_batch(db, 1, None)
        assert b2["cache_hits"] == 1 and len(b2["units"]) == 1 and b2["units"][0]["item_id"] == "u3"
        # P1-11: 词库变化旧记录置 stale、不派发且 attempt_no 不归零；仅重抽后的新版本项可派发
        conn = open_db(db); inv = invalidate_on_glossary_change(conn, "v2"); set_meta(conn, {"glossary_version": "v2"})
        a1 = conn.execute("SELECT attempt_no, status, qa_retry_count FROM items WHERE item_id='u1'").fetchone()
        conn.close()
        assert inv == 3 and int(a1["attempt_no"]) == 1 and a1["status"] == "stale" and int(a1["qa_retry_count"]) == 0
        assert len(next_batch(db, 10, None)["units"]) == 0  # stale 绝不派发
        conn = open_db(db); conn.execute("UPDATE items SET status='pending', glossary_version='v2' WHERE item_id='u1'"); conn.commit(); conn.close()
        b3 = next_batch(db, 10, None)
        assert len(b3["units"]) == 1 and b3["units"][0]["item_id"] == "u1" and b3["units"][0]["attempt_no"] == 2
        in_f.write_text(json.dumps({"job_id": b3["job_id"], "source_sha256": src_h, "batch_id": b3["batch_id"],
                                    "units": [{"item_id": "u1", "attempt_no": 2, "tgt_masked": "\u200b"}]}), encoding="utf-8")
        assert commit_batch(db, in_f)["failed"] == 1
        out_html = tdir / "rep.html"; export_html(db, out_html)
        assert "[QA FAILED]" in out_html.read_text(encoding="utf-8")
        conn2 = sqlite3.connect(str(db)); conn2.execute("UPDATE job_meta SET value='99' WHERE key='manifest_schema_version'"); conn2.commit(); conn2.close()
        try: open_db(db); raise AssertionError("V01 must reject")
        except RuntimeError: pass
    print("OK manifest self-test passed (P0-01/P1-01/P1-10..14/V01 R3 verified)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="SQLite 逐位置翻译任务清单工具")
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    for name, opts in (
        ("next-batch", [("--db", {"required": True}), ("--limit", {"type": int, "default": 30}), ("--out", {})]),
        ("commit", [("--db", {"required": True}), ("--in", {"dest": "in_file", "required": True})]),
        ("status", [("--db", {"required": True})]),
        ("recover-running", [("--db", {"required": True})]),
        ("export-html", [("--db", {"required": True}), ("--out", {"required": True}), ("--mode", {"choices": ["side-by-side", "stacked"], "default": "side-by-side"})]),
    ):
        sp = sub.add_parser(name)
        for flag, kw in opts: sp.add_argument(flag, **kw)
    args = ap.parse_args()
    if args.self_test: return _run_self_test()
    if args.cmd == "next-batch":
        res = next_batch(Path(args.db), args.limit, Path(args.out) if args.out else None)
        print(json.dumps({"dispatched": len(res["units"]), "batch_id": res["batch_id"], "cache_hits": res["cache_hits"], "remaining_pending": res["remaining_pending"]}, ensure_ascii=False))
    elif args.cmd == "commit": print(json.dumps(commit_batch(Path(args.db), Path(args.in_file)), ensure_ascii=False))
    elif args.cmd == "status": print(json.dumps(status_funnel(Path(args.db)), ensure_ascii=False, indent=2))
    elif args.cmd == "recover-running": print(json.dumps(recover_running(Path(args.db)), ensure_ascii=False))
    elif args.cmd == "export-html":
        export_html(Path(args.db), Path(args.out), mode=args.mode); print(json.dumps({"exported": args.out}, ensure_ascii=False))
    else: ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
