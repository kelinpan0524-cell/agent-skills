#!/usr/bin/env python3
"""
统一「逐位置翻译任务清单」SQLite 管理器（100% Python 标准库）。
核心保障：
  1. 单源单库门禁（assert_single_source）与输入/输出防覆写门禁（assert_safe_output_path）；
  2. 词库快照冻结（glossary_snapshot_json）：commit 必须基于建单快照质检，缺快照直接拒写；
  3. 单写入者 SQLite 事务 + attempt_no 条件提交 + 连续缓存命中穿透扫描；
  4. 状态白名单 DELIVERABLE_STATUSES：严禁将 QA 失败项混充正式译文交付。
"""
from __future__ import annotations

import argparse, hashlib, html, json, os, sqlite3, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import glossary_qa as gqa  # noqa: E402

SUPPORTED_SCHEMA_VERSION = 1
DELIVERABLE_STATUSES = ("done", "needs_review")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS job_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
  item_id TEXT PRIMARY KEY,
  file_path TEXT NOT NULL,
  file_hash TEXT NOT NULL,
  locator TEXT NOT NULL,
  header_context TEXT NOT NULL DEFAULT '',
  column_role TEXT NOT NULL DEFAULT '',
  src_text TEXT NOT NULL,
  src_masked TEXT NOT NULL DEFAULT '',
  dnt_map_json TEXT NOT NULL DEFAULT '{}',
  matched_terms_json TEXT NOT NULL DEFAULT '[]',
  translatable INTEGER NOT NULL DEFAULT 1,
  preserve_reason TEXT NOT NULL DEFAULT '',
  cache_key TEXT NOT NULL DEFAULT '',
  tgt_masked TEXT,
  tgt_text TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  attempt_no INTEGER NOT NULL DEFAULT 0,
  qa_json TEXT NOT NULL DEFAULT '{}',
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_cache ON items(cache_key);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def assert_safe_output_path(src: Path, dst: Path) -> None:
    """P0-01 原件防损毁门禁：覆盖相对路径、软链接与硬链接，严禁输出指向输入原件。"""
    src_p, dst_p = Path(src), Path(dst)
    if src_p.resolve(strict=False) == dst_p.resolve(strict=False):
        raise RuntimeError(f"安全红线（P0-01）：输出路径 {dst_p} 与输入原件 {src_p} 指向同一文件，严禁覆写原件！")
    if src_p.exists() and dst_p.exists():
        try:
            if os.path.samefile(src_p, dst_p):
                raise RuntimeError(f"安全红线（P0-01）：输出路径 {dst_p} 与输入原件 {src_p} 互为同一底层文件（硬链/软链），严禁覆写原件！")
        except OSError:
            pass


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
    snap = {"packs": packs_data, "extra_terms": dict(extra_terms or {})}
    set_meta(conn, {"glossary_snapshot_json": json.dumps(snap, ensure_ascii=False)})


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


def open_db(db_path: Path, init: bool = False) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    if init:
        conn.executescript(SCHEMA_SQL)
        if conn.execute("SELECT value FROM job_meta WHERE key='manifest_schema_version'").fetchone() is None:
            conn.execute("INSERT INTO job_meta(key, value) VALUES('manifest_schema_version', ?)", (str(SUPPORTED_SCHEMA_VERSION),))
            conn.commit()
    row = conn.execute("SELECT value FROM job_meta WHERE key='manifest_schema_version'").fetchone()
    if row is None:
        conn.close()
        raise RuntimeError("任务库缺少 manifest_schema_version 元数据，拒绝操作。")
    db_ver = int(row["value"])
    if db_ver > SUPPORTED_SCHEMA_VERSION:
        conn.close()
        raise RuntimeError(
            f"版本不兼容（V01 防护）：任务库 schema={db_ver} 高于当前脚本支持版本 {SUPPORTED_SCHEMA_VERSION}，禁止旧程序续写！"
        )
    return conn


def make_cache_key(src: str, target_lang: str, header: str, col_role: str, glossary_ver: str, quality: str = "standard") -> str:
    raw = json.dumps([src, target_lang, header, col_role, glossary_ver, quality], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def set_meta(conn: sqlite3.Connection, kv: dict[str, str]) -> None:
    for k, v in kv.items():
        conn.execute("INSERT INTO job_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
    conn.commit()


def get_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM job_meta").fetchall()}


def recover_running(db_path: Path) -> dict:
    """将中断残留的 running 单元恢复为 retry，供 Agent 原生或执行器断点续跑。"""
    conn = open_db(db_path)
    src_hash = get_meta(conn).get("source_sha256", "").strip()
    sql = "UPDATE items SET status='retry', updated_at=? WHERE translatable=1 AND status='running'" + (" AND file_hash=?" if src_hash else "")
    cur = conn.execute(sql, (now_iso(), src_hash) if src_hash else (now_iso(),))
    recovered = cur.rowcount
    conn.commit(); conn.close()
    return {"recovered_running": recovered}


def next_batch(db_path: Path, limit: int, out_path: Path | None) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    src_hash = meta.get("source_sha256", "").strip()
    batch_units: list[dict] = []
    cache_hits, last_rowid, ts = 0, 0, now_iso()
    scan_chunk = max(limit * 2, 50)
    where_src = "file_hash=? AND " if src_hash else ""

    while len(batch_units) < limit:
        params = (src_hash, last_rowid, scan_chunk) if src_hash else (last_rowid, scan_chunk)
        rows = conn.execute(
            f"SELECT rowid AS _rid, * FROM items WHERE {where_src}translatable=1 AND status IN ('pending', 'retry') "
            "AND rowid > ? ORDER BY rowid LIMIT ?", params
        ).fetchall()
        if not rows:
            break
        for r in rows:
            last_rowid = int(r["_rid"])
            cached = conn.execute(
                "SELECT tgt_masked, tgt_text, qa_json FROM items WHERE file_hash=? AND cache_key=? AND status='done' LIMIT 1",
                (r["file_hash"], r["cache_key"]),
            ).fetchone()
            if cached:
                conn.execute(
                    "UPDATE items SET tgt_masked=?, tgt_text=?, qa_json=?, status='done', updated_at=? WHERE item_id=?",
                    (cached["tgt_masked"], cached["tgt_text"], cached["qa_json"], ts, r["item_id"]),
                )
                cache_hits += 1
                continue
            new_attempt = int(r["attempt_no"]) + 1
            conn.execute("UPDATE items SET status='running', attempt_no=?, updated_at=? WHERE item_id=?", (new_attempt, ts, r["item_id"]))
            batch_units.append({
                "item_id": r["item_id"], "attempt_no": new_attempt, "locator": r["locator"],
                "header_context": r["header_context"], "column_role": r["column_role"],
                "src_masked": r["src_masked"], "matched_terms": json.loads(r["matched_terms_json"]),
            })
            if len(batch_units) >= limit:
                break

    remaining = int(conn.execute(
        f"SELECT COUNT(*) FROM items WHERE {where_src}translatable=1 AND status IN ('pending', 'retry')",
        (src_hash,) if src_hash else (),
    ).fetchone()[0])
    conn.commit(); conn.close()
    payload = {
        "schema_version": SUPPORTED_SCHEMA_VERSION, "target_lang": meta.get("target_lang", "en"),
        "glossary_version": meta.get("glossary_version", "none"), "cache_hits": cache_hits,
        "remaining_pending": remaining, "units": batch_units,
    }
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def commit_batch(db_path: Path, in_path: Path) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    engine = load_glossary_from_db(conn)
    target_lang = meta.get("target_lang", "en")
    src_hash = meta.get("source_sha256", "").strip()

    data = json.loads(in_path.read_text(encoding="utf-8"))
    committed = ignored_stale = failed = warned = 0
    ts = now_iso()

    for unit in data.get("units", []):
        if not isinstance(unit, dict) or "item_id" not in unit or "attempt_no" not in unit:
            ignored_stale += 1
            continue
        item_id, attempt_no = unit["item_id"], int(unit["attempt_no"])
        row = conn.execute("SELECT * FROM items WHERE item_id=?", (item_id,)).fetchone()
        if row is None or row["status"] != "running" or int(row["attempt_no"]) != attempt_no or (src_hash and row["file_hash"] != src_hash):
            ignored_stale += 1
            continue

        raw_tgt = unit.get("tgt_masked")
        if not isinstance(raw_tgt, str) or not raw_tgt.strip():
            tgt_masked, tgt_restored = "", ""
            qa = {"status": "failed", "blockers": ["empty_translation: 译文为空、纯空白或非字符串"], "warnings": []}
        else:
            tgt_masked = raw_tgt
            dnt_map = json.loads(row["dnt_map_json"])
            matched = json.loads(row["matched_terms_json"])
            tgt_restored = engine.restore_dnt(tgt_masked, dnt_map)
            qa = gqa.run_semantic_qa(
                row["src_text"], row["src_masked"], tgt_masked, tgt_restored, dnt_map, matched, engine, target_lang=target_lang
            )

        if qa["status"] == "failed":
            new_status = "failed"
            failed += 1
        elif qa["status"] == "warn":
            new_status = "needs_review"
            warned += 1
        else:
            new_status = "done"

        cur = conn.execute(
            "UPDATE items SET tgt_masked=?, tgt_text=?, qa_json=?, status=?, updated_at=? "
            "WHERE item_id=? AND attempt_no=? AND status='running'",
            (tgt_masked, tgt_restored, json.dumps(qa, ensure_ascii=False), new_status, ts, item_id, attempt_no),
        )
        if cur.rowcount == 1:
            committed += 1
        else:
            ignored_stale += 1

    conn.commit()
    conn.close()
    return {"committed": committed, "ignored_stale_or_dup": ignored_stale, "needs_review": warned, "failed": failed}


def status_funnel(db_path: Path) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    src_hash = meta.get("source_sha256", "").strip()
    sql = "SELECT translatable, status, COUNT(*) AS cnt FROM items" + (" WHERE file_hash=?" if src_hash else "") + " GROUP BY translatable, status"
    rows = conn.execute(sql, (src_hash,) if src_hash else ()).fetchall()
    conn.close()
    funnel = {"total_items": 0, "should_translate": 0, "translated_done": 0, "preserved_unmodified": 0,
              "skipped": 0, "needs_review": 0, "failed": 0, "pending_or_running": 0}
    st_map = {"done": "translated_done", "needs_review": "needs_review", "failed": "failed"}
    for r in rows:
        cnt = int(r["cnt"])
        funnel["total_items"] += cnt
        if int(r["translatable"]) == 0:
            funnel["skipped" if r["status"] == "skipped" else "preserved_unmodified"] += cnt
        else:
            funnel["should_translate"] += cnt
            funnel[st_map.get(r["status"], "pending_or_running")] += cnt
    return {"meta": meta, "funnel": funnel}


def export_html(db_path: Path, out_path: Path, mode: str = "side-by-side") -> None:
    conn = open_db(db_path)
    meta = get_meta(conn)
    if meta.get("source_file"):
        assert_safe_output_path(Path(meta["source_file"]), out_path)
    src_hash = meta.get("source_sha256", "").strip()
    sql = "SELECT * FROM items" + (" WHERE file_hash=?" if src_hash else "") + " ORDER BY rowid"
    rows = conn.execute(sql, (src_hash,) if src_hash else ()).fetchall()
    conn.close()

    trs = []
    for r in rows:
        qa = json.loads(r["qa_json"] or "{}")
        st = r["status"]
        note = "; ".join(qa.get("blockers", []) + qa.get("warnings", [])) or r["preserve_reason"]
        if st in DELIVERABLE_STATUSES and r["tgt_text"] is not None:
            tgt_html = html.escape(r["tgt_text"])
        elif st == "failed":
            tgt_html = f"<span class='fail'>[QA FAILED]</span> {html.escape(r['src_text'])}"
        else:
            tgt_html = html.escape(f"[{r['preserve_reason'] or st}]")
        if mode == "stacked":
            trs.append(
                f"<tr><td class='loc'>{html.escape(r['locator'])}</td>"
                f"<td><div>{html.escape(r['src_text'])}</div><div class='tgt'>{tgt_html}</div></td>"
                f"<td class='st'>{html.escape(st)}<div class='note'>{html.escape(note)}</div></td></tr>"
            )
        else:
            trs.append(
                f"<tr><td class='loc'>{html.escape(r['locator'])}</td><td>{html.escape(r['header_context'])}</td>"
                f"<td>{html.escape(r['src_text'])}</td><td class='tgt'>{tgt_html}</td>"
                f"<td class='st'>{html.escape(st)}<div class='note'>{html.escape(note)}</div></td></tr>"
            )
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
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")


def _run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="manifest_st_") as td:
        tdir = Path(td)
        src_f, sym_f = tdir / "src.txt", tdir / "sym.txt"
        src_f.write_text("x", encoding="utf-8")
        sym_f.symlink_to(src_f)
        for bad_dst in (src_f, sym_f):
            try:
                assert_safe_output_path(src_f, bad_dst)
                raise AssertionError("P0-01 must block samefile/symlink")
            except RuntimeError:
                pass
        db = tdir / "job.sqlite"
        conn = open_db(db, init=True)
        set_meta(conn, {"target_lang": "en", "glossary_version": "v1", "source_sha256": "h1", "source_file": str(src_f)})
        # P1-01: 拒绝混写不同源文件
        try:
            assert_single_source(conn, "h2", "b.docx")
            raise AssertionError("P1-01 must reject second source file")
        except RuntimeError:
            pass
        # P1-10: 缺少快照必须拒绝加载
        try:
            load_glossary_from_db(conn)
            raise AssertionError("P1-10 must reject missing snapshot")
        except RuntimeError:
            pass
        store_glossary_snapshot(conn, [], {})
        k1 = make_cache_key("套", "en", "计量单位", "unit", "v1")
        k2 = make_cache_key("套", "en", "零件名称", "part", "v1")
        assert k1 != k2
        ts = now_iso()
        conn.execute(
            "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,cache_key,status,attempt_no,updated_at) "
            "VALUES('u1','a.xlsx','h1','S!C2','计量单位','unit','套','套',?,'pending',0,?),"
            "('u2','a.xlsx','h1','S!C3','计量单位','unit','套','套',?,'pending',0,?),"
            "('u3','a.xlsx','h1','S!C4','零件名称','part','控制臂','控制臂',?,'pending',0,?)",
            (k1, ts, k1, ts, k2, ts),
        )
        conn.commit(); conn.close()
        b = next_batch(db, 1, None)
        assert len(b["units"]) == 1 and b["units"][0]["attempt_no"] == 1 and b["remaining_pending"] == 2
        in_f = tdir / "out.json"
        in_f.write_text(json.dumps({"units": [
            {"item_id": "u1", "attempt_no": 99, "tgt_masked": "WrongStale"},
            {"item_id": "u1", "attempt_no": 1, "tgt_masked": "Set"},
            {"item_id": "u1", "attempt_no": 1, "tgt_masked": "Dup"},
        ]}), encoding="utf-8")
        c = commit_batch(db, in_f)
        assert c["committed"] == 1 and c["ignored_stale_or_dup"] == 2
        # P1-13: 缓存命中 u2 后继续扫描取到 u3
        b2 = next_batch(db, 1, None)
        assert b2["cache_hits"] == 1 and len(b2["units"]) == 1 and b2["units"][0]["item_id"] == "u3"
        # P1-12 + P1-14: 空译文标 failed，export_html 绝不展示错误译文
        in_f.write_text(json.dumps({"units": [{"item_id": "u3", "attempt_no": 1, "tgt_masked": "   "}]}), encoding="utf-8")
        assert commit_batch(db, in_f)["failed"] == 1
        out_html = tdir / "rep.html"
        export_html(db, out_html)
        assert "[QA FAILED]" in out_html.read_text(encoding="utf-8")
        # V01
        conn2 = sqlite3.connect(str(db))
        conn2.execute("UPDATE job_meta SET value='99' WHERE key='manifest_schema_version'")
        conn2.commit(); conn2.close()
        try:
            open_db(db)
            raise AssertionError("V01 must reject newer schema")
        except RuntimeError:
            pass
    print("OK manifest self-test passed (P0-01/P1-01/P1-10/P1-12..14/L01..03/V01 verified)")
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
        for flag, kw in opts:
            sp.add_argument(flag, **kw)
    args = ap.parse_args()
    if args.self_test:
        return _run_self_test()
    if args.cmd == "next-batch":
        res = next_batch(Path(args.db), args.limit, Path(args.out) if args.out else None)
        print(json.dumps({"dispatched": len(res["units"]), "cache_hits": res["cache_hits"], "remaining_pending": res["remaining_pending"]}, ensure_ascii=False))
    elif args.cmd == "commit":
        print(json.dumps(commit_batch(Path(args.db), Path(args.in_file)), ensure_ascii=False))
    elif args.cmd == "status":
        print(json.dumps(status_funnel(Path(args.db)), ensure_ascii=False, indent=2))
    elif args.cmd == "recover-running":
        print(json.dumps(recover_running(Path(args.db)), ensure_ascii=False))
    elif args.cmd == "export-html":
        export_html(Path(args.db), Path(args.out), mode=args.mode)
        print(json.dumps({"exported": args.out}, ensure_ascii=False))
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
