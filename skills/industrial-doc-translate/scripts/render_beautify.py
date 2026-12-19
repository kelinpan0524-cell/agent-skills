#!/usr/bin/env python3
"""
模式 B 美化排版与双语对照统一渲染引擎（100% Python 标准库底座，Chrome/Typst 双引擎，支持 zh/en/de/es/ru 五语种全 LTR）：
  - SQLite 与 Docling JSON 共用同一套 DELIVERABLE_STATUSES 白名单，failed 项严禁放行错译（统一保原文 + 红标 [QA FAILED]）；
  - --engine chrome（双端默认）与 --engine typst（本机增强，缺 typst 回退 chrome），严格校核进程返回码=0 且临时文件非空才替换交付；
  - 必输出 coverage_report.json 强断言 missing_count == 0，主 PDF 渲染失败直接抛错。
"""
from __future__ import annotations

import argparse, html, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

def find_typst() -> str | None:
    if os.environ.get("IDT_DISABLE_TYPST") == "1": return None
    hit = shutil.which("typst")
    if hit: return hit
    for cand in ("/opt/homebrew/bin/typst", "/usr/local/bin/typst"):
        if Path(cand).exists(): return cand
    return None

def _atomic_write_text(dst: Path, content: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.stem}_", suffix=dst.suffix or ".tmp", dir=str(dst.parent))
    p = Path(tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f: f.write(content)
        os.replace(p, dst)
    except Exception:
        p.unlink(missing_ok=True); raise

def _run_cmd_atomic(cmd_builder, dst: Path, timeout: int = 60) -> tuple[bool, str]:
    """先向全新临时文件渲染；仅当 returncode==0 且临时文件存在非空时才 os.replace 并返回 True。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.stem}_", suffix=dst.suffix or ".tmp", dir=str(dst.parent))
    os.close(fd); p = Path(tmp)
    try:
        res = subprocess.run(cmd_builder(p), capture_output=True, text=True, timeout=timeout)
        if res.returncode == 0 and p.exists() and p.stat().st_size > 0:
            os.replace(p, dst); return True, ""
        err = (res.stderr or res.stdout or f"exit_code={res.returncode}").strip()
        p.unlink(missing_ok=True); return False, err
    except Exception as exc:
        p.unlink(missing_ok=True); return False, str(exc)

def _section_of_locator(locator: str, header_ctx: str) -> str:
    if "!" in locator: return f"Sheet: {locator.split('!', 1)[0]}"
    m = re.match(r"^(?:p|page)[-_]?(\d+)", locator, re.IGNORECASE)
    if m: return f"Page {int(m.group(1))}"
    if "#" in locator: return locator.split("#", 1)[0]
    return header_ctx.strip()[:48] if header_ctx.strip() else "Document Content"

def _make_item(idx: int, item_id: str, sec: str, loc: str, ctx: str, src: str, tgt: str, st: str, cov: str, note: str) -> dict:
    return {"idx": idx, "item_id": item_id, "section": sec, "locator": loc, "header_context": ctx,
            "src_text": src, "tgt_text": tgt, "status": st, "cov_kind": cov, "note": note}


def _resolve_status(src: str, raw_tgt, st: str, translatable: int = 1, qa_note: str = "", preserve_reason: str = "") -> tuple[str, str, str, str]:
    """SQLite 与 Docling JSON 共用的状态白名单解析器（P1-14）：绝不放行 failed 或非白名单错误候选译文。"""
    if translatable == 0 or st == "preserved":
        return src, "preserved", "preserved", (preserve_reason or qa_note or "locked")
    if st in ("failed", "fail", "error"):
        return f"[QA FAILED] {src}", "failed", "failed", f"QA FAILED: {qa_note or 'blocked_by_qa'}"
    if st in mf.DELIVERABLE_STATUSES and raw_tgt is not None and mf.gqa.strip_invisible(str(raw_tgt)):
        return str(raw_tgt), st, "translated", qa_note
    return src, st, "fallback_untranslated", (qa_note or f"pending:{st}")

def _page_of_row(locator: str, header_ctx: str) -> int | None:
    if header_ctx.strip().startswith("{"):
        try:
            pg = json.loads(header_ctx).get("page")
            if isinstance(pg, int): return pg
        except Exception: pass
    m = re.search(r"(?:^|#)(?:p|page)[-_]?(\d+)", locator, re.IGNORECASE)
    return int(m.group(1)) if m else None

def _load_from_sqlite(db_path: Path) -> tuple[dict, list[dict]]:
    conn = mf.open_db(db_path); meta = mf.get_meta(conn)
    fhash, gver = meta.get("source_sha256", ""), meta.get("glossary_version", "")
    sel_raw = (meta.get("selected_pages_json") or meta.get("pdf_selected_pages") or "").strip()
    selected_pages = {int(p) for p in json.loads(sel_raw)} if sel_raw else None
    rows = conn.execute("SELECT * FROM items WHERE file_hash=? AND status!='stale' ORDER BY rowid", (fhash,)).fetchall() if fhash \
        else conn.execute("SELECT * FROM items WHERE status!='stale' ORDER BY rowid").fetchall()
    conn.close()
    lang, items, idx = meta.get("target_lang", "en"), [], 0
    for r in rows:
        rd = dict(r)
        if gver and rd.get("glossary_version") and rd["glossary_version"] != gver: continue
        if selected_pages is not None:
            pg = _page_of_row(rd["locator"], rd["header_context"])
            if pg is not None and pg not in selected_pages: continue
        idx += 1
        qa = json.loads(rd.get("qa_json") or "{}")
        qa_blks = qa.get("blockers") if isinstance(qa.get("blockers"), list) else []
        qa_warns = qa.get("warnings") if isinstance(qa.get("warnings"), list) else []
        qa_note = "; ".join(str(x) for x in (qa_blks + qa_warns))
        st = "failed" if (rd["status"] == "failed" or str(qa.get("status") or "").lower() in ("failed", "fail", "error") or qa_blks) else rd["status"]
        tgt, st_out, cov, note = _resolve_status(rd["src_text"], rd["tgt_text"], st, int(rd["translatable"]), qa_note, rd.get("preserve_reason") or "")
        items.append(_make_item(idx, rd["item_id"], _section_of_locator(rd["locator"], rd["header_context"]),
                                rd["locator"], rd["header_context"], rd["src_text"], tgt, st_out, cov, note))
    src_file = meta.get("source_file", str(db_path))
    return {"source_kind": "sqlite", "source_file": src_file, "source_name": Path(src_file).name,
            "target_lang": lang, "glossary_version": gver or "none"}, items

def _resolve_docling_entry(entry: dict, src: str) -> tuple[str, str, str, str]:
    raw_tgt = entry.get("tgt_text")
    raw_qa = entry.get("qa") if entry.get("qa") is not None else entry.get("qa_json")
    if isinstance(raw_qa, str) and raw_qa.strip().startswith("{"):
        try: raw_qa = json.loads(raw_qa)
        except Exception: raw_qa = {}
    qa = raw_qa if isinstance(raw_qa, dict) else {}
    qa_st = str(qa.get("status") or "").strip().lower()
    qa_blks = qa.get("blockers") if isinstance(qa.get("blockers"), list) else []
    qa_warns = qa.get("warnings") if isinstance(qa.get("warnings"), list) else []
    qa_note = str(entry.get("note", "")).strip() or "; ".join(str(x) for x in (qa_blks + qa_warns))
    raw_st = entry.get("status")
    st = str(raw_st).strip().lower() if (raw_st is not None and str(raw_st).strip()) else ""
    translatable = int(entry.get("translatable", 0 if st == "preserved" else 1))
    if st in ("failed", "fail", "error") or qa_st in ("failed", "fail", "error") or len(qa_blks) > 0:
        return _resolve_status(src, None, "failed", 1, qa_note)
    if translatable == 0 or st == "preserved":
        return _resolve_status(src, raw_tgt, "preserved", 0, qa_note, str(entry.get("preserve_reason", "")))
    if st in mf.DELIVERABLE_STATUSES: return _resolve_status(src, raw_tgt, st, 1, qa_note)
    if not st and qa_st in ("pass", "warn"): return _resolve_status(src, raw_tgt, "done" if qa_st == "pass" else "needs_review", 1, qa_note)
    if not st and (raw_tgt is None or not str(raw_tgt).strip() or str(raw_tgt) == src):
        return _resolve_status(src, src, "preserved", 0, qa_note, "source_only")
    return _resolve_status(src, None, st or "unverified", 1, qa_note or "missing_qa_or_status")


def _load_from_docling_json(path: Path, target_lang: str = "en") -> tuple[dict, list[dict]]:
    raw, items, idx = json.loads(path.read_text(encoding="utf-8")), [], 0
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        for it in raw["items"]:
            idx += 1
            src = str(it.get("src_text", it.get("text", "")))
            tgt, st, cov, note = _resolve_docling_entry(it, src)
            items.append(_make_item(idx, str(it.get("item_id", f"j{idx:04d}")), str(it.get("section", "Content")),
                                    str(it.get("locator", f"item#{idx}")), str(it.get("header_context", "")),
                                    src, tgt, st, cov, note))
    else:
        for ti, t in enumerate(raw.get("texts", []), 1):
            src = str(t.get("text", "")).strip()
            if not src: continue
            idx += 1; sec = str(t.get("label", "Body"))
            tgt, st, cov, note = _resolve_docling_entry(t, src)
            items.append(_make_item(idx, f"docling_t{ti:04d}", sec, f"text#{ti}", sec, src, tgt, st, cov, note))
        for tbi, tbl in enumerate(raw.get("tables", []), 1):
            for ci, cell in enumerate(tbl.get("data", {}).get("table_cells", []) or tbl.get("cells", []), 1):
                src = str(cell.get("text", "")).strip()
                if not src: continue
                idx += 1
                tgt, st, cov, note = _resolve_docling_entry(cell, src)
                items.append(_make_item(idx, f"docling_tbl{tbi}_c{ci:04d}", f"Table {tbi}", f"tbl{tbi}!c{ci}", f"Table {tbi}",
                                        src, tgt, st, cov, note))
    return {"source_kind": "docling_json", "source_file": str(path), "source_name": path.name,
            "target_lang": target_lang, "glossary_version": "n/a"}, items


def _load_from_markdown(path: Path, target_lang: str = "en") -> tuple[dict, list[dict]]:
    cur_sec, items, idx = "Overview", [], 0
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or re.fullmatch(r"\|?[\s:\-|]+\|?", s): continue
        hm = HEADING_RE.match(s)
        if hm: cur_sec = hm.group(2).strip(); s, ctx = cur_sec, "heading"
        else: ctx = "table_row" if s.startswith("|") else "paragraph"
        idx += 1
        items.append(_make_item(idx, f"md_L{lineno}", cur_sec, f"L{lineno}", ctx, s, s, "done", "translated", ""))
    return {"source_kind": "markdown", "source_file": str(path), "source_name": path.name,
            "target_lang": target_lang, "glossary_version": "n/a"}, items

def _group_sections(items: list[dict]) -> list[dict]:
    order, buckets = [], {}
    for it in items:
        if it["section"] not in buckets: order.append(it["section"]); buckets[it["section"]] = []
        buckets[it["section"]].append(it)
    return [{"name": s, "items": buckets[s]} for s in order]

def _build_coverage_report(meta: dict, src_items: list[dict], rendered_ids: list[str]) -> dict:
    ren_set = set(rendered_ids)
    missing = [it["item_id"] for it in src_items if it["item_id"] not in ren_set]
    report = {
        "source_kind": meta["source_kind"], "source_name": meta["source_name"], "target_lang": meta["target_lang"],
        "source_total_items": len(src_items), "rendered_items": len(rendered_ids),
        "translated_rendered": sum(1 for it in src_items if it["cov_kind"] == "translated" and it["item_id"] in ren_set),
        "preserved_rendered": sum(1 for it in src_items if it["cov_kind"] == "preserved" and it["item_id"] in ren_set),
        "failed_count": sum(1 for it in src_items if it["cov_kind"] == "failed" and it["item_id"] in ren_set),
        "untranslated_fallback_rendered": sum(1 for it in src_items if it["cov_kind"] == "fallback_untranslated" and it["item_id"] in ren_set),
        "missing_item_ids": missing, "missing_count": len(missing),
    }
    assert report["missing_count"] == 0, f"覆盖校验失败！遗漏 {report['missing_count']} 项: {missing[:5]}"
    return report

def _badge_cls(status: str) -> str:
    return {"done": "badge-done", "preserved": "badge-preserved", "failed": "badge-failed"}.get(status, "badge-warn")


def _build_html_doc(meta: dict, sections: list[dict], layout: str, theme: str, title: str, coverage: dict) -> tuple[str, list[str]]:
    tpl = (SKILL_DIR / "templates" / "industrial.html").read_text(encoding="utf-8")
    rendered_ids, body_parts = [], []
    for sec in sections:
        body_parts.append(f"<div class='section-bar'>{html.escape(sec['name'])}</div>")
        if layout == "monolingual":
            for it in sec["items"]:
                rendered_ids.append(it["item_id"])
                cls = " is-failed-block" if it["cov_kind"] == "failed" else (" is-locked" if it["cov_kind"] == "preserved" else "")
                tcls = " is-failed" if it["cov_kind"] == "failed" else ""
                body_parts.append(
                    f"<div class='mono-block{cls}'><div class='mono-meta'><span>#{it['idx']} · {html.escape(it['locator'])}</span>"
                    f"<span class='badge {_badge_cls(it['status'])}'>{html.escape(it['status'])}</span></div>"
                    f"<div class='mono-text{tcls}'>{html.escape(it['tgt_text'])}</div></div>"
                )
        else:
            rows = []
            for it in sec["items"]:
                rendered_ids.append(it["item_id"])
                f_cls = " is-failed" if it["cov_kind"] == "failed" else ""
                n_cls = " note-failed" if it["cov_kind"] == "failed" else ""
                note_h = f"<div class='note-text{n_cls}'>{html.escape(it['note'])}</div>" if it["note"] else ""
                st_td = f"<td class='col-st'><span class='badge {_badge_cls(it['status'])}'>{html.escape(it['status'])}</span>{note_h}</td>"
                mid = (f"<td class='col-stack'><div class='stack-src'>{html.escape(it['src_text'])}</div><div class='stack-tgt{f_cls}'>{html.escape(it['tgt_text'])}</div></td>"
                       if layout == "stacked" else f"<td class='col-src'>{html.escape(it['src_text'])}</td><td class='col-tgt{f_cls}'>{html.escape(it['tgt_text'])}</td>")
                rows.append(f"<tr><td class='col-idx'>{it['idx']}</td><td class='col-loc'>{html.escape(it['locator'])}</td>{mid}{st_td}</tr>")
            hdr = "<th class='col-stack'>Source / Target</th>" if layout == "stacked" else "<th class='col-src'>Source / 原文</th><th class='col-tgt'>Target / 译文</th>"
            body_parts.append(f"<table class='bi-table'><thead><tr><th class='col-idx'>#</th><th class='col-loc'>Locator</th>{hdr}<th class='col-st'>Status</th></tr></thead><tbody>{''.join(rows)}</tbody></table>")

    for k, v in {
        "{{HTML_LANG}}": html.escape(meta["target_lang"]), "{{THEME}}": html.escape(theme),
        "{{LAYOUT}}": html.escape(layout), "{{PAGE_SIZE}}": "A4 landscape" if layout == "side-by-side" else "A4 portrait",
        "{{TITLE}}": html.escape(title),
        "{{META_BAR}}": (
            f"<span><strong>Source:</strong> {html.escape(meta['source_name'])}</span>"
            f"<span><strong>Target:</strong> {html.escape(meta['target_lang'])}</span>"
            f"<span><strong>Layout:</strong> {html.escape(layout)}</span>"
            f"<span><strong>Theme:</strong> {html.escape(theme)}</span>"
            f"<span><strong>Glossary:</strong> {html.escape(meta['glossary_version'])}</span>"
        ),
        "{{BODY_HTML}}": "".join(body_parts),
        "{{COVERAGE_SUMMARY}}": (
            f"<span><strong>Coverage Verified:</strong> {coverage['rendered_items']}/{coverage['source_total_items']} (missing=0)</span>"
            f"<span><strong>Translated:</strong> {coverage['translated_rendered']}</span>"
            f"<span><strong>Preserved:</strong> {coverage['preserved_rendered']}</span>"
            f"<span><strong>QA Failed:</strong> {coverage['failed_count']}</span>"
            f"<span><strong>Fallback:</strong> {coverage['untranslated_fallback_rendered']}</span>"
        ),
    }.items():
        tpl = tpl.replace(k, v)
    return tpl, rendered_ids


def _pdf_preview_png(pdf_path: Path, png_path: Path) -> bool:
    try:
        import pymupdf  # type: ignore
        doc = pymupdf.open(str(pdf_path))
        if len(doc) == 0: doc.close(); return False
        png_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{png_path.stem}_", suffix=".png", dir=str(png_path.parent))
        os.close(fd); p = Path(tmp)
        try:
            doc[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False).save(str(p))
            if p.exists() and p.stat().st_size > 0:
                os.replace(p, png_path); return True
            p.unlink(missing_ok=True); return False
        except Exception:
            p.unlink(missing_ok=True); return False
        finally:
            doc.close()
    except Exception:
        return False


def _render_via_chrome(html_path: Path, pdf_path: Path, preview_png: Path, layout: str) -> tuple[bool, bool]:
    chrome = pr.find_chrome()
    if not chrome: return False, False
    uri = html_path.resolve().as_uri()
    pdf_ok, _ = _run_cmd_atomic(
        lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                    "--virtual-time-budget=3000", f"--print-to-pdf={tp}", uri],
        pdf_path, timeout=60,
    )
    png_ok = _pdf_preview_png(pdf_path, preview_png) if pdf_ok else False
    if not png_ok:
        win = "1400,990" if layout == "side-by-side" else "1000,1414"
        png_ok, _ = _run_cmd_atomic(
            lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                        "--force-device-scale-factor=2", f"--window-size={win}", "--virtual-time-budget=2500",
                        f"--screenshot={tp}", uri],
            preview_png, timeout=45,
        )
    return pdf_ok, png_ok


def _render_via_typst(typst_bin: str, payload: dict, pdf_path: Path, preview_png: Path) -> tuple[bool, bool, str]:
    tpl_src = SKILL_DIR / "templates" / "industrial.typ"
    with tempfile.TemporaryDirectory(prefix="idt_typst_") as td:
        t = Path(td)
        (t / "doc.typ").write_text(tpl_src.read_text(encoding="utf-8"), encoding="utf-8")
        (t / "data.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        pdf_ok, err = _run_cmd_atomic(
            lambda tp: [typst_bin, "compile", "--root", str(t), "--input", "data=data.json", str(t / "doc.typ"), str(tp)],
            pdf_path, timeout=60,
        )
        if not pdf_ok:
            return False, False, err
        png_ok, _ = _run_cmd_atomic(
            lambda tp: [typst_bin, "compile", "--root", str(t), "--input", "data=data.json", "--pages", "1", "--ppi", "144", str(t / "doc.typ"), str(tp)],
            preview_png, timeout=45,
        )
        return True, (png_ok or _pdf_preview_png(pdf_path, preview_png)), ""


def render_beautify(
    out_path: Path, db_path: Path | None = None, input_path: Path | None = None,
    engine: str = "chrome", layout: str = "side-by-side", theme: str = "slate",
    title: str | None = None, target_lang: str = "en",
    preview_png: Path | None = None, coverage_path: Path | None = None,
) -> dict:
    if db_path is not None:
        meta, items = _load_from_sqlite(db_path)
    elif input_path is not None:
        meta, items = _load_from_docling_json(input_path, target_lang) if input_path.suffix.lower() == ".json" else _load_from_markdown(input_path, target_lang)
    else:
        raise RuntimeError("必须指定 --db <job.sqlite> 或 --input <docling.json|docling.md>。")

    cov_out = coverage_path or (out_path.parent / "coverage_report.json")
    png_out = preview_png or (out_path.parent / f"{out_path.stem}_preview.png")
    html_target = out_path.with_suffix(".html")
    protected_srcs = [p for p in (db_path, input_path, Path(meta["source_file"]) if meta.get("source_file") else None) if p is not None]
    for src_p in protected_srcs:
        for dst_p in (out_path, cov_out, png_out, html_target):
            mf.assert_safe_output_path(src_p, dst_p)

    sections = _group_sections(items)
    doc_title = title or f"工业文档美化译稿 — {meta['source_name']}"
    pre_cov = _build_coverage_report(meta, items, [it["item_id"] for it in items])
    engine_used, fallback_reason = engine, ""
    typst_bin = find_typst() if engine == "typst" else None
    if engine == "typst" and not typst_bin:
        engine_used, fallback_reason = "chrome", "typst_not_found_fallback_to_chrome"

    html_out, pdf_ok, png_ok, cov = None, False, False, pre_cov
    if engine_used == "typst" and typst_bin:
        cov = _build_coverage_report(meta, items, [it["item_id"] for s in sections for it in s["items"]])
        payload = {
            "title": doc_title, "theme": theme, "layout": layout,
            "meta_short": f"{meta['target_lang'].upper()} | {layout}",
            "meta_line": f"Source: {meta['source_name']}  |  Target: {meta['target_lang']}  |  Glossary: {meta['glossary_version']}",
            "coverage_line": f"Coverage: {cov['rendered_items']}/{cov['source_total_items']} (missing=0, translated={cov['translated_rendered']}, preserved={cov['preserved_rendered']}, failed={cov['failed_count']})",
            "sections": sections,
        }
        pdf_ok, png_ok, err = _render_via_typst(typst_bin, payload, out_path, png_out)
        if not pdf_ok:
            engine_used, fallback_reason = "chrome", f"typst_compile_error_fallback: {err[:160]}"

    if engine_used == "chrome":
        html_doc, rendered_ids = _build_html_doc(meta, sections, layout, theme, doc_title, pre_cov)
        cov = _build_coverage_report(meta, items, rendered_ids)
        html_out = html_target
        _atomic_write_text(html_out, html_doc)
        pdf_ok, png_ok = _render_via_chrome(html_out, out_path, png_out, layout)

    _atomic_write_text(cov_out, json.dumps(cov, ensure_ascii=False, indent=2))
    if not pdf_ok:
        raise RuntimeError(f"主 PDF 渲染失败（engine={engine_used}，进程返回非零或未产出有效文件；原已有文件未被修改）")
    return {"engine_requested": engine, "engine_used": engine_used, "fallback_reason": fallback_reason or None,
            "layout": layout, "theme": theme, "pdf": str(out_path),
            "html": str(html_out) if html_out else None, "preview_png": str(png_out) if png_ok else None,
            "coverage_report": str(cov_out), "coverage": cov}


def main() -> int:
    ap = argparse.ArgumentParser(description="模式 B 美化排版与双语对照统一渲染引擎（Chrome / Typst）")
    ap.add_argument("--db"); ap.add_argument("--input"); ap.add_argument("--out", required=True)
    ap.add_argument("--engine", choices=["chrome", "typst"], default="chrome")
    ap.add_argument("--layout", choices=["monolingual", "side-by-side", "stacked"], default="side-by-side")
    ap.add_argument("--theme", choices=["slate", "mono", "industrial-red"], default="slate")
    ap.add_argument("--title"); ap.add_argument("--target-lang", default="en")
    ap.add_argument("--preview-png"); ap.add_argument("--coverage")
    a = ap.parse_args()
    res = render_beautify(
        out_path=Path(a.out), db_path=Path(a.db) if a.db else None, input_path=Path(a.input) if a.input else None,
        engine=a.engine, layout=a.layout, theme=a.theme, title=a.title, target_lang=a.target_lang,
        preview_png=Path(a.preview_png) if a.preview_png else None, coverage_path=Path(a.coverage) if a.coverage else None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
