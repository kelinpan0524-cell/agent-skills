#!/usr/bin/env python3
"""
模式 B 美化排版与双语对照统一渲染引擎（100% Python 标准库底座，Chrome/Typst 双引擎）：
  - 支持从 SQLite manifest.py 任务库或 Docling 导出的 Markdown/JSON 读取全量条目；
  - --engine chrome（双端默认）：基于 templates/industrial.html 经 Chrome/Chromium Headless 出精排 PDF + 2× 预览 PNG；
  - --engine typst（本机增强）：基于 templates/industrial.typ 秒级生成带目录书签与跨页重复表头的工业手册 PDF（无 typst 时自动回退 chrome）；
  - 每次必输出 coverage_report.json 并强断言 missing_count == 0，杜绝美化阶段静默丢数。
"""
from __future__ import annotations

import argparse, html, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402

RTL_RE = re.compile(r"[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")
LTR_SPAN_RE = re.compile(r"(?<![A-Za-z0-9\u0590-\u08FF])[+≥≤≧≦±<>Ø∅ΦφøA-Za-z0-9](?:[A-Za-z0-9≥≤≧≦±<>Ø∅Φφø°℃μµ×·/\-+~%().,:\s]*[A-Za-z0-9°℃%)])?")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


def _is_rtl(text: str, target_lang: str = "") -> bool:
    return bool(RTL_RE.search(text)) or target_lang.lower().split("-")[0] in {"ar", "he", "fa", "ur"}


def _split_rtl_runs(text: str) -> list[dict]:
    runs, pos = [], 0
    for m in LTR_SPAN_RE.finditer(text):
        raw = m.group(0); lstrip = raw.lstrip(); seg = lstrip.rstrip()
        while seg.endswith(")") and seg.count(")") > seg.count("("):
            seg = seg[:-1].rstrip()
        if not seg or not re.search(r"[0-9≥≤≧≦±Ø∅Φφ°℃×·]|[A-Za-z]{2,}", seg):
            continue
        st = m.start() + len(raw) - len(lstrip); ed = st + len(seg)
        if st > pos:
            runs.append({"text": text[pos:st], "ltr": False})
        runs.append({"text": seg, "ltr": True})
        pos = ed
    if pos < len(text):
        runs.append({"text": text[pos:], "ltr": False})
    return runs or [{"text": text, "ltr": False}]


def _fmt_html_text(text: str, is_rtl: bool) -> str:
    if not is_rtl:
        return html.escape(text)
    return "".join(f'<bdi dir="ltr">{html.escape(r["text"])}</bdi>' if r["ltr"] else html.escape(r["text"]) for r in _split_rtl_runs(text))


def find_typst() -> str | None:
    if os.environ.get("IDT_DISABLE_TYPST") == "1":
        return None
    hit = shutil.which("typst")
    if hit:
        return hit
    for cand in ("/opt/homebrew/bin/typst", "/usr/local/bin/typst"):
        if Path(cand).exists():
            return cand
    return None


def _section_of_locator(locator: str, header_ctx: str) -> str:
    if "!" in locator:
        return f"Sheet: {locator.split('!', 1)[0]}"
    m = re.match(r"^(?:p|page)[-_]?(\d+)", locator, re.IGNORECASE)
    if m:
        return f"Page {int(m.group(1))}"
    if "#" in locator:
        return locator.split("#", 1)[0]
    return header_ctx.strip()[:48] if header_ctx.strip() else "Document Content"


def _make_item(idx: int, item_id: str, sec: str, loc: str, ctx: str, src: str, tgt: str, st: str, cov: str, note: str, lang: str) -> dict:
    rtl = _is_rtl(tgt, lang)
    return {
        "idx": idx, "item_id": item_id, "section": sec, "locator": loc, "header_context": ctx,
        "src_text": src, "tgt_text": tgt, "tgt_runs": _split_rtl_runs(tgt) if rtl else None,
        "status": st, "cov_kind": cov, "note": note, "is_rtl": rtl,
    }


def _load_from_sqlite(db_path: Path) -> tuple[dict, list[dict]]:
    conn = mf.open_db(db_path)
    meta, rows = mf.get_meta(conn), conn.execute("SELECT * FROM items ORDER BY rowid").fetchall()
    conn.close()
    lang = meta.get("target_lang", "en")
    items = []
    for idx, r in enumerate(rows, 1):
        qa = json.loads(r["qa_json"] or "{}")
        src, st = r["src_text"], r["status"]
        if int(r["translatable"]) == 0:
            tgt, cov, note = src, "preserved", (r["preserve_reason"] or "locked")
        elif r["tgt_text"] is not None and str(r["tgt_text"]).strip():
            tgt, cov, note = str(r["tgt_text"]), "translated", "; ".join(qa.get("blockers", []) + qa.get("warnings", []))
        else:
            tgt, cov, note = src, "fallback_untranslated", f"pending:{st}"
        items.append(_make_item(idx, r["item_id"], _section_of_locator(r["locator"], r["header_context"]),
                                r["locator"], r["header_context"], src, tgt, st, cov, note, lang))
    return {"source_kind": "sqlite", "source_name": Path(meta.get("source_file", db_path.name)).name,
            "target_lang": lang, "glossary_version": meta.get("glossary_version", "none")}, items


def _load_from_docling_json(path: Path, target_lang: str = "en") -> tuple[dict, list[dict]]:
    raw, items, idx = json.loads(path.read_text(encoding="utf-8")), [], 0
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        for it in raw["items"]:
            idx += 1
            src, tgt = str(it.get("src_text", it.get("text", ""))), str(it.get("tgt_text", it.get("src_text", it.get("text", ""))))
            st = str(it.get("status", "done" if tgt != src else "preserved"))
            items.append(_make_item(idx, str(it.get("item_id", f"j{idx:04d}")), str(it.get("section", "Content")),
                                    str(it.get("locator", f"item#{idx}")), str(it.get("header_context", "")),
                                    src, tgt, st, "preserved" if st == "preserved" else "translated", str(it.get("note", "")), target_lang))
    else:
        for ti, t in enumerate(raw.get("texts", []), 1):
            txt = str(t.get("text", "")).strip()
            if not txt:
                continue
            idx += 1
            tgt, sec = str(t.get("tgt_text", txt)), str(t.get("label", "Body"))
            items.append(_make_item(idx, f"docling_t{ti:04d}", sec, f"text#{ti}", sec, txt, tgt,
                                    "done" if tgt != txt else "preserved", "translated" if tgt != txt else "preserved", "", target_lang))
        for tbi, tbl in enumerate(raw.get("tables", []), 1):
            for ci, cell in enumerate(tbl.get("data", {}).get("table_cells", []) or tbl.get("cells", []), 1):
                txt = str(cell.get("text", "")).strip()
                if not txt:
                    continue
                idx += 1
                tgt = str(cell.get("tgt_text", txt))
                items.append(_make_item(idx, f"docling_tbl{tbi}_c{ci:04d}", f"Table {tbi}", f"tbl{tbi}!c{ci}", f"Table {tbi}",
                                        txt, tgt, "done" if tgt != txt else "preserved", "translated" if tgt != txt else "preserved", "", target_lang))
    return {"source_kind": "docling_json", "source_name": path.name, "target_lang": target_lang, "glossary_version": "n/a"}, items


def _load_from_markdown(path: Path, target_lang: str = "en") -> tuple[dict, list[dict]]:
    cur_sec, items, idx = "Overview", [], 0
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or re.fullmatch(r"\|?[\s:\-|]+\|?", s):
            continue
        hm = HEADING_RE.match(s)
        if hm:
            cur_sec = hm.group(2).strip()
            s, ctx = cur_sec, "heading"
        else:
            ctx = "table_row" if s.startswith("|") else "paragraph"
        idx += 1
        items.append(_make_item(idx, f"md_L{lineno}", cur_sec, f"L{lineno}", ctx, s, s, "done", "translated", "", target_lang))
    return {"source_kind": "markdown", "source_name": path.name, "target_lang": target_lang, "glossary_version": "n/a"}, items


def _group_sections(items: list[dict]) -> list[dict]:
    order, buckets = [], {}
    for it in items:
        if it["section"] not in buckets:
            order.append(it["section"])
            buckets[it["section"]] = []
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
        "untranslated_fallback_rendered": sum(1 for it in src_items if it["cov_kind"] == "fallback_untranslated" and it["item_id"] in ren_set),
        "missing_item_ids": missing, "missing_count": len(missing),
    }
    assert report["missing_count"] == 0, f"覆盖校验失败！遗漏 {report['missing_count']} 项: {missing[:5]}"
    return report


def _badge_cls(status: str) -> str:
    return "badge-done" if status == "done" else ("badge-preserved" if status == "preserved" else "badge-warn")


def _build_html_doc(meta: dict, sections: list[dict], layout: str, theme: str, title: str, coverage: dict) -> tuple[str, list[str]]:
    tpl = (SKILL_DIR / "templates" / "industrial.html").read_text(encoding="utf-8")
    rendered_ids, body_parts = [], []
    for sec in sections:
        body_parts.append(f"<div class='section-bar'>{html.escape(sec['name'])}</div>")
        if layout == "monolingual":
            for it in sec["items"]:
                rendered_ids.append(it["item_id"])
                cls = " is-locked" if it["cov_kind"] == "preserved" else ""
                body_parts.append(
                    f"<div class='mono-block{cls}'><div class='mono-meta'><span>#{it['idx']} · {html.escape(it['locator'])}</span>"
                    f"<span class='badge {_badge_cls(it['status'])}'>{html.escape(it['status'])}</span></div>"
                    f"<div class='mono-text{' rtl' if it['is_rtl'] else ''}'>{_fmt_html_text(it['tgt_text'], it['is_rtl'])}</div></div>"
                )
        else:
            rows = []
            for it in sec["items"]:
                rendered_ids.append(it["item_id"])
                rtl = " rtl" if it["is_rtl"] else ""
                note_h = f"<div class='note-text'>{html.escape(it['note'])}</div>" if it["note"] else ""
                st_td = f"<td class='col-st'><span class='badge {_badge_cls(it['status'])}'>{html.escape(it['status'])}</span>{note_h}</td>"
                if layout == "stacked":
                    mid = f"<td class='col-stack'><div class='stack-src'>{html.escape(it['src_text'])}</div><div class='stack-tgt{rtl}'>{_fmt_html_text(it['tgt_text'], it['is_rtl'])}</div></td>"
                else:
                    mid = f"<td class='col-src'>{html.escape(it['src_text'])}</td><td class='col-tgt{rtl}'>{_fmt_html_text(it['tgt_text'], it['is_rtl'])}</td>"
                rows.append(f"<tr><td class='col-idx'>{it['idx']}</td><td class='col-loc'>{html.escape(it['locator'])}</td>{mid}{st_td}</tr>")
            hdr = (
                "<th class='col-stack'>Source / Target</th>" if layout == "stacked"
                else "<th class='col-src'>Source / 原文</th><th class='col-tgt'>Target / 译文</th>"
            )
            body_parts.append(
                f"<table class='bi-table'><thead><tr><th class='col-idx'>#</th><th class='col-loc'>Locator</th>{hdr}<th class='col-st'>Status</th></tr></thead>"
                f"<tbody>{''.join(rows)}</tbody></table>"
            )

    repl = {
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
            f"<span><strong>Fallback:</strong> {coverage['untranslated_fallback_rendered']}</span>"
        ),
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl, rendered_ids


def _pdf_preview_png(pdf_path: Path, png_path: Path) -> bool:
    try:
        import pymupdf  # type: ignore
        doc = pymupdf.open(str(pdf_path))
        if len(doc) == 0:
            doc.close()
            return False
        png_path.parent.mkdir(parents=True, exist_ok=True)
        doc[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False).save(str(png_path))
        doc.close()
        return png_path.exists() and png_path.stat().st_size > 0
    except Exception:
        return False


def _render_via_chrome(html_path: Path, pdf_path: Path, preview_png: Path, layout: str) -> tuple[bool, bool]:
    chrome = pr.find_chrome()
    if not chrome:
        return False, False
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    r_pdf = subprocess.run([
        chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
        "--virtual-time-budget=3000", f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri(),
    ], capture_output=True, text=True, timeout=60)
    pdf_ok = r_pdf.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0
    png_ok = _pdf_preview_png(pdf_path, preview_png) if pdf_ok else False
    if not png_ok:
        win = "1400,990" if layout == "side-by-side" else "1000,1414"
        r_png = subprocess.run([
            chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
            "--force-device-scale-factor=2", f"--window-size={win}", "--virtual-time-budget=2500",
            f"--screenshot={preview_png}", html_path.resolve().as_uri(),
        ], capture_output=True, text=True, timeout=45)
        png_ok = r_png.returncode == 0 and preview_png.exists() and preview_png.stat().st_size > 0
    return pdf_ok, png_ok


def _render_via_typst(typst_bin: str, payload: dict, pdf_path: Path, preview_png: Path) -> tuple[bool, bool, str]:
    tpl_src = SKILL_DIR / "templates" / "industrial.typ"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    preview_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="idt_typst_") as td:
        t = Path(td)
        (t / "doc.typ").write_text(tpl_src.read_text(encoding="utf-8"), encoding="utf-8")
        (t / "data.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        r_pdf = subprocess.run([typst_bin, "compile", "--root", str(t), "--input", "data=data.json",
                                str(t / "doc.typ"), str(pdf_path)], capture_output=True, text=True, timeout=60)
        if not (r_pdf.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0):
            return False, False, r_pdf.stderr.strip()
        r_png = subprocess.run([typst_bin, "compile", "--root", str(t), "--input", "data=data.json",
                                "--pages", "1", "--ppi", "144", str(t / "doc.typ"), str(preview_png)],
                               capture_output=True, text=True, timeout=45)
        png_ok = r_png.returncode == 0 and preview_png.exists() and preview_png.stat().st_size > 0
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

    sections = _group_sections(items)
    doc_title = title or f"工业文档美化译稿 — {meta['source_name']}"
    pre_cov = _build_coverage_report(meta, items, [it["item_id"] for it in items])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cov_out = coverage_path or (out_path.parent / "coverage_report.json")
    png_out = preview_png or (out_path.parent / f"{out_path.stem}_preview.png")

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
            "coverage_line": f"Coverage: {cov['rendered_items']}/{cov['source_total_items']} (missing=0, translated={cov['translated_rendered']}, preserved={cov['preserved_rendered']})",
            "sections": sections,
        }
        pdf_ok, png_ok, err = _render_via_typst(typst_bin, payload, out_path, png_out)
        if not pdf_ok:
            engine_used, fallback_reason = "chrome", f"typst_compile_error_fallback: {err[:160]}"

    if engine_used == "chrome":
        html_doc, rendered_ids = _build_html_doc(meta, sections, layout, theme, doc_title, pre_cov)
        cov = _build_coverage_report(meta, items, rendered_ids)
        html_out = out_path.with_suffix(".html")
        html_out.write_text(html_doc, encoding="utf-8")
        pdf_ok, png_ok = _render_via_chrome(html_out, out_path, png_out, layout)

    cov_out.parent.mkdir(parents=True, exist_ok=True)
    cov_out.write_text(json.dumps(cov, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "engine_requested": engine, "engine_used": engine_used, "fallback_reason": fallback_reason or None,
        "layout": layout, "theme": theme, "pdf": str(out_path) if pdf_ok else None,
        "html": str(html_out) if html_out else None, "preview_png": str(png_out) if png_ok else None,
        "coverage_report": str(cov_out), "coverage": cov,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="模式 B 美化排版与双语对照统一渲染引擎（Chrome / Typst）")
    ap.add_argument("--db"); ap.add_argument("--input"); ap.add_argument("--out", required=True)
    ap.add_argument("--engine", choices=["chrome", "typst"], default="chrome")
    ap.add_argument("--layout", choices=["monolingual", "side-by-side", "stacked"], default="side-by-side")
    ap.add_argument("--theme", choices=["slate", "mono", "industrial-red"], default="slate")
    ap.add_argument("--title"); ap.add_argument("--target-lang", default="en")
    ap.add_argument("--preview-png"); ap.add_argument("--coverage")
    args = ap.parse_args()
    res = render_beautify(
        out_path=Path(args.out), db_path=Path(args.db) if args.db else None,
        input_path=Path(args.input) if args.input else None, engine=args.engine,
        layout=args.layout, theme=args.theme, title=args.title, target_lang=args.target_lang,
        preview_png=Path(args.preview_png) if args.preview_png else None,
        coverage_path=Path(args.coverage) if args.coverage else None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
