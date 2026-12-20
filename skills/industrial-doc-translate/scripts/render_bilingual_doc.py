#!/usr/bin/env python3
"""
标配图文双语重排版渲染引擎（100% Python 标准库底座 + Chrome Headless PDF/PNG）：
  - 正文按标题层级、段落、列表、警示框与轻量双语文字表重新排版（stacked / side-by-side / monolingual）；
  - 工程图（drawing）、示意图（diagram/figure）、标识（logo/stamp/icon）与密集数值表（dense_table）
    从 crop_visuals.py 产出的 assets_manifest.json 无损嵌入原位，配双语图题、表头导读与标注对照；
  - 硬门禁：绝不覆写输入、缺图硬阻断、QA failed 项一律保原文红标 [QA FAILED]、高密度数值文字表告警。
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402
import render_beautify as rb  # noqa: E402

VISUAL_TYPES = frozenset({"visual", "figure", "drawing", "diagram", "dense_table", "logo", "stamp", "icon", "photo"})
VISUAL_TAGS = {
    "dense_table": "原表无损裁图 · 防数字误改 / Original Table Crop",
    "drawing": "工程图原件裁切 / Original Drawing",
    "diagram": "示意图原件裁切 / Original Diagram",
    "figure": "原件插图裁切 / Original Figure",
    "logo": "原件标识裁切 / Original Logo",
    "stamp": "原件印记裁切 / Original Stamp",
    "icon": "原件图标裁切 / Original Icon",
    "photo": "原件照片裁切 / Original Photo",
    "visual": "原件无损裁切 / Original Visual",
}
NUMERIC_CELL_RE = re.compile(r"^[\s\d.,+\-±~/<>=≤≥×xX°%()\[\]ØΦφμMmKkGgNnPaHzVAs·•:/]+$")
CSS_LEN_RE = re.compile(r"^\d+(?:\.\d+)?(?:px|%|mm|cm|em|rem)$")


def _esc_br(text: str) -> str:
    return html.escape(text).replace("\n", "<br/>")


def _load_assets(assets_path: Path | None) -> dict[str, dict[str, Any]]:
    if assets_path is None:
        return {}
    raw = json.loads(assets_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("assets"), dict):
        return raw["assets"]
    if isinstance(raw, dict):
        return raw
    raise ValueError(f"无法识别的 assets_manifest.json 格式：{assets_path}")


def _resolve_asset_uri(asset_id: str, assets: dict[str, dict[str, Any]], base_dir: Path) -> tuple[str, dict[str, Any]]:
    entry = assets.get(asset_id)
    if not isinstance(entry, dict):
        raise RuntimeError(f"资产校验失败：文档引用了不存在的 asset_id={asset_id!r}（请先用 crop_visuals.py 裁切并核对 ID）。")
    uri = str(entry.get("data_uri") or "").strip()
    if uri.startswith("data:image/"):
        return uri, entry
    raw_path = str(entry.get("path") or "").strip()
    if raw_path:
        p = Path(raw_path)
        p = p if p.is_absolute() else (base_dir / p).resolve()
        if p.is_file():
            ext = p.suffix.lower().lstrip(".")
            mime = "image/jpeg" if ext in ("jpg", "jpeg") else (f"image/{ext}" if ext in ("png", "webp", "gif") else "image/png")
            return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii"), entry
    raise RuntimeError(f"资产文件缺失或无效：asset_id={asset_id!r}, path={raw_path!r}")


def _resolve_bilingual(obj: dict[str, Any], stats: dict[str, int]) -> tuple[str, str, bool]:
    src = str(obj.get("src") or obj.get("src_text") or "").strip()
    tgt = str(obj.get("tgt") or obj.get("tgt_text") or "").strip()
    if str(obj.get("status") or "done").strip().lower() in ("failed", "fail", "error"):
        stats["failed_count"] += 1
        return src, f"[QA FAILED] {src or tgt}", True
    return src, (tgt or src), False


def _is_numeric_cell(text: str) -> bool:
    s = text.strip()
    return bool(s) and any(ch.isdigit() for ch in s) and bool(NUMERIC_CELL_RE.fullmatch(s))


def _render_pair_html(src: str, tgt: str, is_fail: bool, layout: str, source_first: bool) -> str:
    f_cls = " is-failed" if is_fail else ""
    if layout == "monolingual":
        return f"<div class='para-block para-stacked'><div class='p-tgt{f_cls}'>{_esc_br(tgt)}</div></div>"
    if layout == "side-by-side":
        return f"<div class='para-block para-side'><div class='p-src'>{_esc_br(src)}</div><div class='p-tgt{f_cls}'>{_esc_br(tgt)}</div></div>"
    s_html = f"<div class='p-src'>{_esc_br(src)}</div>" if src else ""
    t_html = f"<div class='p-tgt{f_cls}'>{_esc_br(tgt)}</div>"
    cls = "para-block para-stacked src-first" if source_first else "para-block para-stacked"
    return f"<div class='{cls}'>{(s_html + t_html) if source_first else (t_html + s_html)}</div>"


def _render_visual_block(
    blk: dict[str, Any], assets: dict[str, dict[str, Any]], base_dir: Path,
    layout: str, stats: dict[str, int], used_assets: set[str],
) -> str:
    btype = str(blk.get("type") or "visual").strip().lower()
    aid = str(blk.get("asset_id") or "").strip()
    if not aid:
        raise RuntimeError(f"视觉块缺少 asset_id：{blk!r}")
    uri, meta = _resolve_asset_uri(aid, assets, base_dir)
    used_assets.add(aid)
    kind = str(blk.get("kind") or (btype if btype != "visual" else meta.get("kind") or "visual")).strip().lower()
    stats["embedded_visuals"] += 1
    if kind == "dense_table":
        stats["dense_table_crops"] += 1

    cap_src = str(blk.get("caption_src") or meta.get("caption_src") or "").strip()
    cap_tgt = str(blk.get("caption_tgt") or meta.get("caption_tgt") or "").strip()
    cap_fail = str(blk.get("status") or "done").strip().lower() in ("failed", "fail", "error")
    if cap_fail:
        stats["failed_count"] += 1
        cap_tgt = f"[QA FAILED] {cap_src or cap_tgt}"
    tag = str(blk.get("badge") or VISUAL_TAGS.get(kind, VISUAL_TAGS["visual"]))
    alt = str(blk.get("alt") or meta.get("alt") or cap_tgt or cap_src or aid)
    max_w = str(blk.get("max_width") or meta.get("max_width") or "").strip()
    img_style = f" style='max-width:{html.escape(max_w)};'" if CSS_LEN_RE.fullmatch(max_w) else ""

    if cap_tgt or cap_src:
        c_tgt = f"<div class='visual-cap-tgt{' is-failed' if cap_fail else ''}'>{_esc_br(cap_tgt or cap_src)}</div>"
        c_src = f"<div class='visual-cap-src'>{_esc_br(cap_src)}</div>" if (cap_src and layout != "monolingual" and cap_src != cap_tgt) else ""
        cap_html = f"<div>{c_tgt}{c_src}</div>"
    else:
        cap_html = f"<div class='visual-cap-tgt'>{html.escape(aid)}</div>"

    guide_parts: list[str] = []
    guides = blk.get("headers_guide") or blk.get("callouts") or []
    if isinstance(guides, list) and guides:
        g_title = "表头 / 字段双语导读 · Column & Term Guide" if kind == "dense_table" else "关键标注双语对照 · Callout Legend"
        g_items = []
        for g in guides:
            if not isinstance(g, dict):
                continue
            lbl = str(g.get("label") or g.get("col") or "").strip()
            gsrc, gtgt, gfail = _resolve_bilingual(g, stats)
            unit = str(g.get("unit") or "").strip()
            key_h = f"<span class='guide-key'>{html.escape(lbl)}</span>" if lbl else ""
            src_h = f"<span class='guide-src'>({html.escape(gsrc)})</span>" if (gsrc and layout != "monolingual" and gsrc != gtgt) else ""
            unit_h = f"<span class='guide-unit'>[{html.escape(unit)}]</span>" if unit else ""
            g_items.append(f"<div class='guide-item'>{key_h}<span class='guide-tgt{' is-failed' if gfail else ''}'>{html.escape(gtgt)}</span>{src_h}{unit_h}</div>")
        if g_items:
            guide_parts.append(f"<div class='guide-title'>{g_title}</div><div class='guide-grid'>{''.join(g_items)}</div>")

    notes = blk.get("notes") or ([{"src": blk.get("note_src") or meta.get("note_src") or "", "tgt": blk.get("note_tgt") or meta.get("note_tgt") or ""}]
                                 if (blk.get("note_tgt") or blk.get("note_src") or meta.get("note_tgt") or meta.get("note_src")) else [])
    if isinstance(notes, list) and notes:
        n_li = []
        for n in notes:
            if isinstance(n, str):
                n_li.append(f"<li><span class='n-tgt'>{_esc_br(n)}</span></li>")
            elif isinstance(n, dict):
                nsrc, ntgt, nfail = _resolve_bilingual(n, stats)
                s_bit = f" <span class='guide-src'>/ {_esc_br(nsrc)}</span>" if (nsrc and layout != "monolingual" and nsrc != ntgt) else ""
                n_li.append(f"<li><span class='n-tgt{' is-failed' if nfail else ''}'>{_esc_br(ntgt)}</span>{s_bit}</li>")
        if n_li:
            guide_parts.append(f"<ul class='visual-notes'>{''.join(n_li)}</ul>")

    guide_html = f"<div class='visual-guide'>{''.join(guide_parts)}</div>" if guide_parts else ""
    return (
        f"<figure class='visual-card kind-{html.escape(kind)}'>"
        f"<div class='visual-head'>{cap_html}<span class='visual-tag'>{html.escape(tag)}</span></div>"
        f"<div class='visual-media'><img src='{uri}' alt='{html.escape(alt)}'{img_style}/></div>{guide_html}</figure>"
    )


def _render_table_block(
    blk: dict[str, Any], idx: int, assets: dict[str, dict[str, Any]], base_dir: Path,
    layout: str, stats: dict[str, int], used_assets: set[str], warnings: list[str],
) -> str:
    cap_tgt, cap_src = str(blk.get("caption_tgt") or "").strip(), str(blk.get("caption_src") or "").strip()
    cap_html = ""
    if cap_tgt or cap_src:
        c_s = f"<div class='t-src'>{_esc_br(cap_src)}</div>" if (cap_src and layout != "monolingual" and cap_src != cap_tgt) else ""
        cap_html = f"<div class='table-cap'><div class='t-tgt'>{_esc_br(cap_tgt or cap_src)}</div>{c_s}</div>"

    thead_html = ""
    if blk.get("headers"):
        ths = []
        for h in blk["headers"]:
            if isinstance(h, dict):
                hsrc, htgt, hfail = _resolve_bilingual(h, stats)
                s_h = f"<span class='th-src'>{_esc_br(hsrc)}</span>" if (hsrc and layout != "monolingual" and hsrc != htgt) else ""
                ths.append(f"<th class='{'is-failed' if hfail else ''}'>{_esc_br(htgt)}{s_h}</th>")
            else:
                ths.append(f"<th>{_esc_br(str(h))}</th>")
        thead_html = f"<thead><tr>{''.join(ths)}</tr></thead>"

    total_cells, num_cells, trs = 0, 0, []
    for row in blk.get("rows") or []:
        tds = []
        for cell in row:
            attrs, hl_cls, parts = "", "", []
            if isinstance(cell, dict):
                if cell.get("colspan"): attrs += f" colspan='{int(cell['colspan'])}'"
                if cell.get("rowspan"): attrs += f" rowspan='{int(cell['rowspan'])}'"
                if cell.get("highlight"): hl_cls = " class='cell-hl'"
                cid = str(cell.get("asset_id") or "").strip()
                if cid:
                    uri, meta = _resolve_asset_uri(cid, assets, base_dir)
                    used_assets.add(cid); stats["embedded_visuals"] += 1
                    parts.append(f"<img class='cell-img' src='{uri}' alt='{html.escape(str(cell.get('alt') or meta.get('alt') or cid))}'/>")
                if any(cell.get(k) for k in ("src", "tgt", "src_text", "tgt_text")):
                    csrc, ctgt, cfail = _resolve_bilingual(cell, stats)
                    total_cells += 1; num_cells += int(_is_numeric_cell(csrc or ctgt))
                    parts.append(f"<div class='cell-tgt{' is-failed' if cfail else ''}'>{_esc_br(ctgt)}</div>")
                    if csrc and layout != "monolingual" and csrc != ctgt:
                        parts.append(f"<div class='cell-src'>{_esc_br(csrc)}</div>")
            else:
                txt = str(cell)
                total_cells += 1; num_cells += int(_is_numeric_cell(txt))
                parts.append(f"<div class='cell-tgt'>{_esc_br(txt)}</div>")
            tds.append(f"<td{attrs}{hl_cls}>{''.join(parts)}</td>")
        trs.append(f"<tr>{''.join(tds)}</tr>")

    if not blk.get("allow_text_numeric_table") and total_cells >= 12 and (num_cells / total_cells) >= 0.40:
        warnings.append(
            f"table#{idx}（{cap_tgt or cap_src or '未命名表'}）含高密度数值格（{num_cells}/{total_cells}），"
            "扫描件/图片场景请优先改用 dense_table 无损裁切原表图，避免 OCR/视觉识图改错数字。"
        )
    return f"<div class='table-wrap'>{cap_html}<table class='doc-table'>{thead_html}<tbody>{''.join(trs)}</tbody></table></div>"


def render_bilingual_document(
    doc_path: Path, out_path: Path, *, assets_path: Path | None = None,
    layout: str = "stacked", theme: str = "slate", source_first: bool = False,
    include_toc: bool = True, coverage_path: Path | None = None,
    preview_png: Path | None = None, allow_html_only: bool = False,
) -> dict[str, Any]:
    doc_data = json.loads(doc_path.read_text(encoding="utf-8"))
    blocks = doc_data.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("bilingual_doc.json 必须包含非空的 blocks 数组。")

    assets = _load_assets(assets_path)
    base_dir = assets_path.parent if assets_path else doc_path.parent
    cov_out = coverage_path or (out_path.parent / "coverage_report.json")
    png_out = preview_png or (out_path.parent / f"{out_path.stem}_preview.png")
    html_out = out_path if out_path.suffix.lower() == ".html" else out_path.with_suffix(".html")
    protected = [doc_path] + ([assets_path] if assets_path else []) + ([Path(str(doc_data["source_file"]))] if doc_data.get("source_file") else [])
    for sp in protected:
        for dp in (out_path, html_out, cov_out, png_out):
            mf.assert_safe_output_path(sp, dp)

    stats = {"total_blocks": len(blocks), "headings": 0, "paragraphs": 0, "lists": 0, "tables": 0,
             "embedded_visuals": 0, "dense_table_crops": 0, "failed_count": 0}
    used_assets, dense_warnings, toc_entries, body_parts = set(), [], [], []

    for idx, blk in enumerate(blocks, 1):
        if not isinstance(blk, dict):
            raise ValueError(f"blocks[{idx}] 必须是 JSON 对象")
        btype = str(blk.get("type") or "paragraph").strip().lower()
        if btype == "heading":
            stats["headings"] += 1
            lvl = max(1, min(4, int(blk.get("level") or 1)))
            src, tgt, is_fail = _resolve_bilingual(blk, stats)
            hid = f"sec-{idx}"
            if lvl <= 2: toc_entries.append((lvl, hid, tgt, src))
            s_html = f"<div class='h-src'>{_esc_br(src)}</div>" if (src and layout != "monolingual" and src != tgt) else ""
            body_parts.append(f"<section id='{hid}' class='sec-heading sec-h{lvl}'><div class='h-tgt{' is-failed' if is_fail else ''}'>{_esc_br(tgt)}</div>{s_html}</section>")
        elif btype == "paragraph":
            stats["paragraphs"] += 1
            body_parts.append(_render_pair_html(*_resolve_bilingual(blk, stats), layout, source_first))
        elif btype == "list":
            stats["lists"] += 1
            tag = "ol" if blk.get("ordered") else "ul"
            lis = []
            for it in blk.get("items") or []:
                if isinstance(it, dict):
                    src, tgt, is_fail = _resolve_bilingual(it, stats)
                    s_h = f"<div class='li-src'>{_esc_br(src)}</div>" if (src and layout != "monolingual" and src != tgt) else ""
                    lis.append(f"<li><div class='li-tgt{' is-failed' if is_fail else ''}'>{_esc_br(tgt)}</div>{s_h}</li>")
                else:
                    lis.append(f"<li><div class='li-tgt'>{_esc_br(str(it))}</div></li>")
            body_parts.append(f"<{tag} class='bi-list'>{''.join(lis)}</{tag}>")
        elif btype == "callout":
            raw_tone = str(blk.get("tone") or "info").strip().lower()
            tone = raw_tone if raw_tone in ("info", "warn", "danger", "note") else "info"
            t_tgt, t_src = str(blk.get("title_tgt") or blk.get("title") or "").strip(), str(blk.get("title_src") or "").strip()
            t_src_h = f"<span>{html.escape(t_src)}</span>" if (t_src and layout != "monolingual" and t_src != t_tgt) else ""
            title_h = f"<div class='callout-title'>{html.escape(t_tgt or t_src)}{t_src_h}</div>" if (t_tgt or t_src) else ""
            body_parts.append(f"<aside class='callout-box tone-{tone}'>{title_h}{_render_pair_html(*_resolve_bilingual(blk, stats), layout, source_first)}</aside>")
        elif btype in VISUAL_TYPES:
            body_parts.append(_render_visual_block(blk, assets, base_dir, layout, stats, used_assets))
        elif btype == "table":
            stats["tables"] += 1
            body_parts.append(_render_table_block(blk, idx, assets, base_dir, layout, stats, used_assets, dense_warnings))
        elif btype == "page_break":
            body_parts.append("<div class='page-break'></div>")
        else:
            raise ValueError(f"不支持的块类型：{btype!r}（位置 blocks[{idx}]）")

    toc_html = ""
    if include_toc and len(toc_entries) >= 3:
        t_items = []
        for lvl, hid, tgt, src in toc_entries:
            s_bit = f"<span class='toc-src'>{html.escape(src)}</span>" if (src and layout != "monolingual" and src != tgt) else ""
            t_items.append(f"<li class='toc-item toc-l{lvl}'><a href='#{hid}'>{html.escape(tgt)}{s_bit}</a></li>")
        toc_html = f"<nav class='toc-box'><div class='toc-title'>目录 / Contents</div><ul class='toc-list'>{''.join(t_items)}</ul></nav>"

    title_tgt = str(doc_data.get("title_tgt") or doc_data.get("title") or doc_path.stem).strip()
    title_src = str(doc_data.get("title_src") or "").strip()
    src_lang, tgt_lang = str(doc_data.get("source_lang") or "auto").upper(), str(doc_data.get("target_lang") or "zh")
    src_name, subtitle = Path(str(doc_data.get("source_file") or doc_path.name)).name, str(doc_data.get("subtitle") or "").strip()
    meta_bits = [
        "<span class='mode-pill'>标配图文双语重排版 · 原件图表无损嵌入</span>",
        f"<span><strong>源文件：</strong>{html.escape(src_name)}</span>",
        f"<span><strong>语向：</strong>{html.escape(src_lang)} → {html.escape(tgt_lang.upper())}</span>",
        f"<span><strong>排版：</strong>{html.escape(layout)}</span>",
    ] + ([f"<span><strong>文档信息：</strong>{html.escape(subtitle)}</span>"] if subtitle else [])

    tpl = (SKILL_DIR / "templates" / "bilingual_doc.html").read_text(encoding="utf-8")
    for k, v in {
        "{{HTML_LANG}}": html.escape(tgt_lang), "{{THEME}}": html.escape(theme), "{{LAYOUT}}": html.escape(layout),
        "{{PAGE_SIZE}}": "A4 landscape" if layout == "side-by-side" else "A4 portrait",
        "{{TITLE}}": html.escape(title_tgt), "{{TITLE_TGT}}": html.escape(title_tgt),
        "{{TITLE_SRC_HTML}}": f"<div class='doc-title-src'>{html.escape(title_src)}</div>" if (title_src and layout != "monolingual" and title_src != title_tgt) else "",
        "{{META_BAR}}": "".join(meta_bits), "{{TOC_HTML}}": toc_html, "{{BODY_HTML}}": "".join(body_parts),
        "{{COVERAGE_SUMMARY}}": (
            f"<span><strong>排版块数：</strong>{stats['total_blocks']}</span>"
            f"<span><strong>原件无损裁图：</strong>{stats['embedded_visuals']} 张</span>"
            f"<span><strong>密集数值表原图保真：</strong>{stats['dense_table_crops']} 张</span>"
            f"<span><strong>QA 拦截：</strong>{stats['failed_count']}</span>"
            "<span><strong>缺图校验：</strong>missing_assets=0</span>"
        ),
    }.items():
        tpl = tpl.replace(k, v)
    rb._atomic_write_text(html_out, tpl)

    pdf_ok, png_ok, pdf_skip = False, False, None
    if out_path.suffix.lower() == ".pdf":
        chrome = pr.find_chrome()
        if not chrome:
            if allow_html_only:
                pdf_skip = "chrome_not_found_html_only"
            else:
                raise RuntimeError("未检测到 Chrome/Chromium，无法打印 PDF（可传 --allow-html-only 仅交付自包含离线 HTML）。")
        else:
            uri = html_out.resolve().as_uri()
            pdf_ok, err = rb._run_cmd_atomic(
                lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                            "--virtual-time-budget=4000", f"--print-to-pdf={tp}", uri],
                out_path, timeout=90,
            )
            if not pdf_ok:
                raise RuntimeError(f"Chrome 渲染图文双语 PDF 失败：{err[:240]}")
            png_ok = rb._pdf_preview_png(out_path, png_out)
            if not png_ok:
                win = "1400,990" if layout == "side-by-side" else "1000,1414"
                png_ok, _ = rb._run_cmd_atomic(
                    lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                                "--force-device-scale-factor=2", f"--window-size={win}", "--virtual-time-budget=2500",
                                f"--screenshot={tp}", uri],
                    png_out, timeout=45,
                )

    coverage = {
        "schema": "bilingual_document_v1", "source_name": src_name, "target_lang": tgt_lang, "layout": layout, "theme": theme,
        **stats, "used_asset_ids": sorted(used_assets), "unused_asset_ids": sorted(set(assets.keys()) - used_assets),
        "missing_assets": 0, "dense_table_warnings": dense_warnings,
    }
    rb._atomic_write_text(cov_out, json.dumps(coverage, ensure_ascii=False, indent=2))
    return {"html": str(html_out), "pdf": str(out_path) if pdf_ok else None, "pdf_skipped_reason": pdf_skip,
            "preview_png": str(png_out) if png_ok else None, "coverage_report": str(cov_out), "coverage": coverage}


def _run_self_test() -> int:
    tiny_png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR4nGNgGAWjAAAABQABfM1w7wAAAABJRU5ErkJggg=="
    with tempfile.TemporaryDirectory(prefix="idt_bidoc_st_") as td:
        t = Path(td)
        assets_p = t / "assets_manifest.json"
        assets_p.write_text(json.dumps({"source": "demo.pdf", "count": 2, "assets": {
            "fig_1": {"id": "fig_1", "kind": "drawing", "data_uri": tiny_png},
            "tbl_num": {"id": "tbl_num", "kind": "dense_table", "data_uri": tiny_png},
        }}), encoding="utf-8")
        doc_p = t / "doc.json"
        doc_p.write_text(json.dumps({
            "schema": "bilingual_document_v1", "title_tgt": "前下控制臂规范（中英双语版）", "title_src": "Front Lower Control Arm Spec",
            "source_lang": "en", "target_lang": "zh",
            "blocks": [
                {"type": "heading", "level": 1, "src": "1. Scope", "tgt": "1. 适用范围"},
                {"type": "paragraph", "src": "Torque 85 ±5 N·m.", "tgt": "拧紧扭矩 85 ±5 N·m。"},
                {"type": "drawing", "asset_id": "fig_1", "caption_src": "Fig. 1", "caption_tgt": "图 1 装配图",
                 "callouts": [{"label": "1", "src": "Ball Joint", "tgt": "球头总成"}]},
                {"type": "dense_table", "asset_id": "tbl_num", "caption_src": "Table 1", "caption_tgt": "表 1 数值矩阵",
                 "headers_guide": [{"col": "Col 1", "src": "Torque", "tgt": "扭矩", "unit": "N·m"}]},
                {"type": "paragraph", "src": "Failed item text", "tgt": "WRONG_TRANSLATION", "status": "failed"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        res = render_bilingual_document(doc_p, t / "out.html", assets_path=assets_p)
        html_txt = Path(res["html"]).read_text(encoding="utf-8")
        assert res["coverage"]["embedded_visuals"] == 2 and res["coverage"]["dense_table_crops"] == 1
        assert res["coverage"]["failed_count"] == 1 and res["coverage"]["missing_assets"] == 0
        assert "[QA FAILED] Failed item text" in html_txt and "WRONG_TRANSLATION" not in html_txt
        bad_doc = t / "bad.json"
        bad_doc.write_text(json.dumps({"blocks": [{"type": "dense_table", "asset_id": "missing_id"}]}), encoding="utf-8")
        try:
            render_bilingual_document(bad_doc, t / "bad.html", assets_path=assets_p)
            raise AssertionError("missing asset_id must fail")
        except RuntimeError:
            pass
    print("OK render_bilingual_doc self-test passed (bilingual layout + lossless visual/dense_table embed + QA/asset gates)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="标配图文双语重排版渲染引擎（标题段落 + 无损裁图嵌入 + 密集数值表原图保真）")
    ap.add_argument("--doc"); ap.add_argument("--assets"); ap.add_argument("--out")
    ap.add_argument("--layout", choices=["stacked", "side-by-side", "monolingual"], default="stacked")
    ap.add_argument("--theme", choices=["slate", "mono", "industrial-red"], default="slate")
    ap.add_argument("--source-first", action="store_true"); ap.add_argument("--no-toc", action="store_true")
    ap.add_argument("--coverage"); ap.add_argument("--preview-png"); ap.add_argument("--allow-html-only", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return _run_self_test()
    if not (a.doc and a.out):
        ap.error("需要提供 --doc 与 --out（或传 --self-test）")
    res = render_bilingual_document(
        Path(a.doc), Path(a.out), assets_path=Path(a.assets) if a.assets else None,
        layout=a.layout, theme=a.theme, source_first=a.source_first, include_toc=not a.no_toc,
        coverage_path=Path(a.coverage) if a.coverage else None, preview_png=Path(a.preview_png) if a.preview_png else None,
        allow_html_only=a.allow_html_only,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
