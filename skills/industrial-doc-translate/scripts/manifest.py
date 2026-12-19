#!/usr/bin/env python3
"""
统一「逐位置翻译任务清单」SQLite 管理器（100% Python 标准库）。
核心保障：
  1. 单写入者 SQLite 事务 + attempt_no 条件提交，防并发迟到回包或重复回包覆盖正确译文；
  2. schema_version 门禁：旧版本脚本打开高版本任务库直接拒写，防旧 VM 缓存写坏进度；
  3. 完整语义缓存键（原文 + 语向 + 语境 + 词库版本 + 质量档位），改词库自动失效旧缓存；
  4. 全量漏斗统计（应翻/实翻/主动保留/跳过/待审/失败）与双语对照 HTML 导出。
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import glossary_qa as gqa  # noqa: E402

SUPPORTED_SCHEMA_VERSION = 1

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


def open_db(db_path: Path, init: bool = False) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    if init:
        conn.executescript(SCHEMA_SQL)
        cur = conn.execute("SELECT value FROM job_meta WHERE key='manifest_schema_version'").fetchone()
        if cur is None:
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


def next_batch(db_path: Path, limit: int, out_path: Path | None) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    rows = conn.execute(
        "SELECT * FROM items WHERE translatable=1 AND status IN ('pending', 'retry') ORDER BY rowid LIMIT ?",
        (limit,),
    ).fetchall()
    batch_units = []
    ts = now_iso()
    for r in rows:
        # 检查是否存在完全相同 cache_key 且已通过 QA 的译文（仅语义完全等价时复用）
        cached = conn.execute(
            "SELECT tgt_masked, tgt_text, qa_json FROM items WHERE cache_key=? AND status='done' LIMIT 1",
            (r["cache_key"],),
        ).fetchone()
        if cached:
            conn.execute(
                "UPDATE items SET tgt_masked=?, tgt_text=?, qa_json=?, status='done', updated_at=? WHERE item_id=?",
                (cached["tgt_masked"], cached["tgt_text"], cached["qa_json"], ts, r["item_id"]),
            )
            continue
        new_attempt = int(r["attempt_no"]) + 1
        conn.execute(
            "UPDATE items SET status='running', attempt_no=?, updated_at=? WHERE item_id=?",
            (new_attempt, ts, r["item_id"]),
        )
        batch_units.append({
            "item_id": r["item_id"],
            "attempt_no": new_attempt,
            "locator": r["locator"],
            "header_context": r["header_context"],
            "column_role": r["column_role"],
            "src_masked": r["src_masked"],
            "matched_terms": json.loads(r["matched_terms_json"]),
        })
    conn.commit()
    conn.close()
    payload = {
        "schema_version": SUPPORTED_SCHEMA_VERSION,
        "target_lang": meta.get("target_lang", "en"),
        "glossary_version": meta.get("glossary_version", "none"),
        "units": batch_units,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
    return payload


def commit_batch(db_path: Path, in_path: Path) -> dict:
    conn = open_db(db_path)
    meta = get_meta(conn)
    pack_paths = [Path(p) for p in meta.get("pack_paths", "").split(",") if p.strip() and Path(p).exists()]
    extra_terms = json.loads(meta.get("extra_terms_json", "{}"))
    engine = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms)
    target_lang = meta.get("target_lang", "en")

    data = json.loads(in_path.read_text(encoding="utf-8"))
    committed, ignored_stale, failed, warned = 0, 0, 0, 0
    ts = now_iso()

    for unit in data.get("units", []):
        item_id = unit["item_id"]
        attempt_no = int(unit["attempt_no"])
        tgt_masked = str(unit["tgt_masked"])
        row = conn.execute("SELECT * FROM items WHERE item_id=?", (item_id,)).fetchone()
        if row is None or row["status"] != "running" or int(row["attempt_no"]) != attempt_no:
            ignored_stale += 1
            continue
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
    rows = conn.execute("SELECT translatable, status, COUNT(*) AS cnt FROM items GROUP BY translatable, status").fetchall()
    conn.close()
    funnel = {
        "total_items": 0, "should_translate": 0, "translated_done": 0,
        "preserved_unmodified": 0, "skipped": 0, "needs_review": 0, "failed": 0, "pending_or_running": 0,
    }
    for r in rows:
        cnt = int(r["cnt"])
        funnel["total_items"] += cnt
        if int(r["translatable"]) == 0:
            if r["status"] == "skipped":
                funnel["skipped"] += cnt
            else:
                funnel["preserved_unmodified"] += cnt
        else:
            funnel["should_translate"] += cnt
            if r["status"] == "done":
                funnel["translated_done"] += cnt
            elif r["status"] == "needs_review":
                funnel["needs_review"] += cnt
            elif r["status"] == "failed":
                funnel["failed"] += cnt
            else:
                funnel["pending_or_running"] += cnt
    return {"meta": meta, "funnel": funnel}


def export_html(db_path: Path, out_path: Path, mode: str = "side-by-side") -> None:
    conn = open_db(db_path)
    meta = get_meta(conn)
    rows = conn.execute("SELECT * FROM items ORDER BY rowid").fetchall()
    conn.close()
    trs = []
    for r in rows:
        qa = json.loads(r["qa_json"] or "{}")
        badge = r["status"]
        note = "; ".join(qa.get("blockers", []) + qa.get("warnings", [])) or r["preserve_reason"]
        tgt_show = r["tgt_text"] if r["tgt_text"] is not None else f"[{r['preserve_reason'] or r['status']}]"
        if mode == "stacked":
            trs.append(
                f"<tr><td class='loc'>{html.escape(r['locator'])}</td>"
                f"<td><div>{html.escape(r['src_text'])}</div><div class='tgt'>{html.escape(tgt_show)}</div></td>"
                f"<td class='st'>{html.escape(badge)}<div class='note'>{html.escape(note)}</div></td></tr>"
            )
        else:
            trs.append(
                f"<tr><td class='loc'>{html.escape(r['locator'])}</td>"
                f"<td>{html.escape(r['header_context'])}</td>"
                f"<td>{html.escape(r['src_text'])}</td>"
                f"<td class='tgt'>{html.escape(tgt_show)}</td>"
                f"<td class='st'>{html.escape(badge)}<div class='note'>{html.escape(note)}</div></td></tr>"
            )
    header_cols = "<th>位置</th><th>原文 / 译文</th><th>状态与说明</th>" if mode == "stacked" else "<th>位置</th><th>栏目</th><th>原文</th><th>译文</th><th>状态与说明</th>"
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<title>双语对照译稿</title>
<style>
  @page {{ size: A4 landscape; margin: 12mm; }}
  body {{ font-family: -apple-system, "PingFang SC", "Noto Sans CJK SC", "Hiragino Sans GB", Arial, sans-serif; color: #1b1b1d; margin: 18px; }}
  h2 {{ margin-bottom: 6px; }}
  .meta {{ color: #475569; font-size: 12px; margin-bottom: 14px; }}
  table {{ width: 100%; border-collapse: collapse; table-layout: fixed; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 6px 8px; font-size: 12px; word-wrap: break-word; vertical-align: top; }}
  th {{ background: #1f2937; color: #fff; text-align: left; }}
  tr:nth-child(even) {{ background: #f8fafc; }}
  .loc {{ width: 14%; font-family: monospace; color: #334155; }}
  .st {{ width: 16%; }}
  .tgt {{ color: #0f172a; }}
  .note {{ font-size: 11px; color: #b45309; margin-top: 3px; }}
</style></head><body>
<h2>工业多格式双语对照译稿</h2>
<div class="meta">目标语种：{html.escape(meta.get('target_lang', 'en'))} | 词库版本：{html.escape(meta.get('glossary_version', 'none'))} | 模式：{html.escape(mode)}</div>
<table><thead><tr>{header_cols}</tr></thead><tbody>{''.join(trs)}</tbody></table>
</body></html>"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")


def _run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="manifest_st_") as td:
        db = Path(td) / "job.sqlite"
        conn = open_db(db, init=True)
        set_meta(conn, {"target_lang": "en", "glossary_version": "v1"})
        k1 = make_cache_key("套", "en", "计量单位", "unit", "v1")
        k2 = make_cache_key("套", "en", "零件名称", "part", "v1")
        assert k1 != k2, "different column roles must not share cache_key"
        ts = now_iso()
        conn.execute(
            "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,cache_key,status,attempt_no,updated_at) "
            "VALUES('u1','a.xlsx','h1','S!C2','计量单位','unit','套','套',?, 'pending', 0, ?)", (k1, ts)
        )
        conn.commit(); conn.close()
        b = next_batch(db, 10, None)
        assert len(b["units"]) == 1 and b["units"][0]["attempt_no"] == 1
        # 测试迟到与重复回包保护 (L02)
        in_f = Path(td) / "out.json"
        in_f.write_text(json.dumps({"units": [
            {"item_id": "u1", "attempt_no": 99, "tgt_masked": "WrongStale"},
            {"item_id": "u1", "attempt_no": 1, "tgt_masked": "Set"},
            {"item_id": "u1", "attempt_no": 1, "tgt_masked": "Dup"},
        ]}), encoding="utf-8")
        c = commit_batch(db, in_f)
        assert c["committed"] == 1 and c["ignored_stale_or_dup"] == 2
        # 测试高版本 schema 拒写防护 (V01)
        conn2 = sqlite3.connect(str(db))
        conn2.execute("UPDATE job_meta SET value='99' WHERE key='manifest_schema_version'")
        conn2.commit(); conn2.close()
        try:
            open_db(db)
            raise AssertionError("should reject newer schema version")
        except RuntimeError:
            pass
    print("OK manifest self-test passed (L01/L02/L03/V01 verified)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="SQLite 逐位置翻译任务清单工具")
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    p_next = sub.add_parser("next-batch")
    p_next.add_argument("--db", required=True)
    p_next.add_argument("--limit", type=int, default=30)
    p_next.add_argument("--out")

    p_com = sub.add_parser("commit")
    p_com.add_argument("--db", required=True)
    p_com.add_argument("--in", dest="in_file", required=True)

    p_st = sub.add_parser("status")
    p_st.add_argument("--db", required=True)

    p_ex = sub.add_parser("export-html")
    p_ex.add_argument("--db", required=True)
    p_ex.add_argument("--out", required=True)
    p_ex.add_argument("--mode", choices=["side-by-side", "stacked"], default="side-by-side")

    args = ap.parse_args()
    if args.self_test:
        return _run_self_test()
    if args.cmd == "next-batch":
        res = next_batch(Path(args.db), args.limit, Path(args.out) if args.out else None)
        print(json.dumps({"dispatched": len(res["units"])}, ensure_ascii=False))
        return 0
    if args.cmd == "commit":
        res = commit_batch(Path(args.db), Path(args.in_file))
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.cmd == "status":
        print(json.dumps(status_funnel(Path(args.db)), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "export-html":
        export_html(Path(args.db), Path(args.out), mode=args.mode)
        print(json.dumps({"exported": args.out}, ensure_ascii=False))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
