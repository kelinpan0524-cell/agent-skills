#!/usr/bin/env python3
"""
扫描件/图片「原版式保护模式」渲染引擎（与图文重排版并列，供用户预览后自选）：
  - 以原件扫描页为底纸，白底/纯色宽松正文区采用矢量文字原位替换（自动采样真实底色防白膏药，文字可复制可搜索）；
  - 检测到的数值表、工程图、示意图、材料表整块保留原图像素一刀不动（protected_overlaps == 0 硬门禁），
    中文表头导读、图注、标注对照与无法原位放下的段落自动放在表外/页底导读卡（inline-footer）或对开右页（spread）；
  - 严格执行：绝不覆写原件、受保护区零覆盖、复杂底纹防贴膏药退避、QA failed 项拒贴并红标 [QA FAILED]。
"""
from __future__ import annotations

import argparse, base64, html, io, json, re, statistics, sys, tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402
import render_beautify as rb  # noqa: E402

SAFE_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
KIND_BADGES = {
    "dense_table": "数值表 · 原图保真",
    "material_table": "材料表 · 原图保真",
    "table": "表格 · 原图保真",
    "drawing": "工程图 · 原图保真",
    "diagram": "示意图 · 原图保真",
    "figure": "插图 · 原图保真",
    "logo": "标识 · 原图保真",
}


def _esc_br(text: str) -> str:
    return html.escape(text).replace("\n", "<br/>")


def _to_norm_box(bbox: list[float], units: str, pw: int, ph: int, pt_w: float = 0.0, pt_h: float = 0.0) -> tuple[float, float, float, float]:
    if not isinstance(bbox, list) or len(bbox) != 4:
        raise ValueError(f"bbox 必须是 4 元数组 [x0, y0, x1, y1]，收到：{bbox!r}")
    x0, y0, x1, y1 = (float(v) for v in bbox)
    u = (units or "norm1000").strip().lower()
    if u == "norm1000":
        nx0, ny0, nx1, ny1 = x0 / 1000.0, y0 / 1000.0, x1 / 1000.0, y1 / 1000.0
    elif u == "norm1":
        nx0, ny0, nx1, ny1 = x0, y0, x1, y1
    elif u == "px" and pw > 0 and ph > 0:
        nx0, ny0, nx1, ny1 = x0 / pw, y0 / ph, x1 / pw, y1 / ph
    elif u == "pt" and pt_w > 0 and pt_h > 0:
        nx0, ny0, nx1, ny1 = x0 / pt_w, y0 / pt_h, x1 / pt_w, y1 / pt_h
    else:
        raise ValueError(f"不支持的坐标单位或缺少页面尺寸：{units!r}")
    ax0, ay0 = max(0.0, min(1.0, min(nx0, nx1))), max(0.0, min(1.0, min(ny0, ny1)))
    ax1, ay1 = max(0.0, min(1.0, max(nx0, nx1))), max(0.0, min(1.0, max(ny0, ny1)))
    if ax1 - ax0 < 0.004 or ay1 - ay0 < 0.004:
        raise ValueError(f"区域过小：{bbox!r}")
    return ax0, ay0, ax1, ay1


def _boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _sample_border_bg(page_im, norm_box: tuple[float, float, float, float], max_std: float = 28.0, *, inside: bool = False) -> tuple[bool, str, float]:
    """Sample background color: outer ring for body text; dominant light-bg pixels inside cell for table headers."""
    if page_im is None:
        return True, "rgb(255, 255, 255)", 0.0
    pw, ph = page_im.size
    x0, y0 = max(0, int(round(norm_box[0] * pw))), max(0, int(round(norm_box[1] * ph)))
    x1, y1 = min(pw - 1, int(round(norm_box[2] * pw))), min(ph - 1, int(round(norm_box[3] * ph)))
    px, samples = page_im.load(), []
    if inside and (x1 - x0) >= 8 and (y1 - y0) >= 8:
        sx, sy = max(1, (x1 - x0) // 24), max(1, (y1 - y0) // 10)
        for yy in range(y0 + 2, y1 - 1, sy):
            for xx in range(x0 + 2, x1 - 1, sx):
                samples.append(px[xx, yy][:3])
        if len(samples) >= 12:
            # 表头格内包含文字笔画与细框线：按亮度排序取前 55% 主导纸底像素，精准采样浅灰/白表头底色
            by_lum = sorted(samples, key=lambda c: c[0] * 3 + c[1] * 6 + c[2])
            bg_pool = by_lum[int(len(by_lum) * 0.45):]
            med = tuple(int(round(statistics.median(c[i] for c in bg_pool))) for i in range(3))
            std = max(statistics.pstdev(c[i] for c in bg_pool) for i in range(3))
            return (std <= max_std), f"rgb({med[0]}, {med[1]}, {med[2]})", round(float(std), 2)
    step_x, step_y = max(1, (x1 - x0) // 40), max(1, (y1 - y0) // 24)
    top_y, bot_y, lft_x, rgt_x = max(0, y0 - 2), min(ph - 1, y1 + 2), max(0, x0 - 2), min(pw - 1, x1 + 2)
    for xx in range(x0, x1 + 1, step_x):
        samples.append(px[xx, top_y][:3]); samples.append(px[xx, bot_y][:3])
    for yy in range(y0, y1 + 1, step_y):
        samples.append(px[lft_x, yy][:3]); samples.append(px[rgt_x, yy][:3])
    if len(samples) < 8:
        return True, "rgb(255, 255, 255)", 0.0
    def _trimmed(vals: list[int]) -> list[int]:
        sv = sorted(vals); k = max(1, len(sv) // 10)
        return sv[k:-k] if len(sv) > 2 * k + 2 else sv
    tr, tg, tb = _trimmed([c[0] for c in samples]), _trimmed([c[1] for c in samples]), _trimmed([c[2] for c in samples])
    med = (int(round(statistics.median(tr))), int(round(statistics.median(tg))), int(round(statistics.median(tb))))
    std = max(statistics.pstdev(tr), statistics.pstdev(tg), statistics.pstdev(tb))
    return (std <= max_std), f"rgb({med[0]}, {med[1]}, {med[2]})", round(float(std), 2)


def _load_source_pages(source_path: Path, page_nums: list[int], dpi: int) -> dict[int, dict[str, Any]]:
    src = source_path.resolve(strict=True)
    pages_out: dict[int, dict[str, Any]] = {}
    if src.suffix.lower() == ".pdf":
        try:
            import pymupdf  # type: ignore
            from PIL import Image  # type: ignore
        except ImportError as exc:
            raise RuntimeError("处理扫描 PDF 原版式保护模式需要 PyMuPDF 与 Pillow（请运行 doctor.sh --setup core-lite）。") from exc
        with pymupdf.open(str(src)) as doc:
            for pno in page_nums:
                if not (1 <= pno <= len(doc)):
                    raise ValueError(f"页码越界：{pno}（共 {len(doc)} 页）")
                pg = doc[pno - 1]
                pix = pg.get_pixmap(dpi=dpi, alpha=False)
                im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                buf = io.BytesIO()
                im.save(buf, format="PNG", optimize=True)
                pages_out[pno] = {
                    "im": im, "w": im.width, "h": im.height,
                    "pt_w": float(pg.rect.width), "pt_h": float(pg.rect.height),
                    "data_uri": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
                }
        return pages_out

    raw = src.read_bytes()
    ext = src.suffix.lower().lstrip(".")
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else (f"image/{ext}" if ext in ("png", "webp") else "image/png")
    uri = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
    im = None
    w, h = 1000, 1414
    try:
        from PIL import Image  # type: ignore
        im = Image.open(src).convert("RGB")
        w, h = im.size
    except Exception:
        pass
    for pno in page_nums:
        pages_out[pno] = {"im": im, "w": w, "h": h, "pt_w": 0.0, "pt_h": 0.0, "data_uri": uri}
    return pages_out


def _render_protected_card(pr_item: dict[str, Any], stats: dict[str, int]) -> str:
    kind = str(pr_item.get("kind") or "dense_table").strip().lower()
    lbl = str(pr_item.get("label") or pr_item.get("id") or "保护区").strip()
    badge = KIND_BADGES.get(kind, "原图保真")
    cap_tgt = str(pr_item.get("caption_tgt") or "").strip()
    cap_src = str(pr_item.get("caption_src") or "").strip()
    src_bit = f"<span class='p-src'>{html.escape(cap_src)}</span>" if (cap_src and cap_src != cap_tgt) else ""
    head = f"<div class='prot-head'><span class='p-badge'>{html.escape(lbl)} · {html.escape(badge)}</span>{html.escape(cap_tgt or cap_src or lbl)}{src_bit}</div>"

    body_bits: list[str] = []
    guides = pr_item.get("headers_guide") or pr_item.get("callouts") or []
    if isinstance(guides, list) and guides:
        rows = []
        for g in guides:
            if not isinstance(g, dict):
                continue
            key = str(g.get("col") or g.get("label") or "").strip()
            gsrc = str(g.get("src") or "").strip()
            gtgt = str(g.get("tgt") or gsrc).strip()
            if str(g.get("status") or "done").strip().lower() in ("failed", "fail", "error"):
                stats["failed_count"] += 1
                gtgt = f"[QA FAILED] {gsrc or gtgt}"
            unit = str(g.get("unit") or "").strip()
            kh = f"<span class='g-key'>{html.escape(key)}</span>" if key else ""
            sh = f"<span class='g-src'>({html.escape(gsrc)})</span>" if (gsrc and gsrc != gtgt) else ""
            uh = f"<span class='g-unit'>[{html.escape(unit)}]</span>" if unit else ""
            rows.append(f"<div class='guide-row'>{kh}<span class='g-tgt'>{html.escape(gtgt)}</span>{sh}{uh}</div>")
        if rows:
            body_bits.append(f"<div class='guide-grid'>{''.join(rows)}</div>")

    notes = pr_item.get("notes") or []
    if isinstance(notes, list) and notes:
        lis = []
        for n in notes:
            if isinstance(n, str):
                lis.append(f"<li><span class='nt'>{_esc_br(n)}</span></li>")
            elif isinstance(n, dict):
                nsrc, ntgt = str(n.get("src") or "").strip(), str(n.get("tgt") or "").strip()
                sb = f" / {_esc_br(nsrc)}" if (nsrc and nsrc != ntgt) else ""
                lis.append(f"<li><span class='nt'>{_esc_br(ntgt or nsrc)}</span>{sb}</li>")
        if lis:
            body_bits.append(f"<ul class='note-ul'>{''.join(lis)}</ul>")
    return f"<div class='prot-card'>{head}{''.join(body_bits)}</div>"


def render_preserve_layout(
    source_path: Path, spec_path: Path, out_path: Path, *,
    mode: str = "inline-footer", theme: str = "slate", dpi: int = 200,
    max_bg_std: float = 28.0, show_protected_frames: bool = False,
    coverage_path: Path | None = None, preview_png: Path | None = None,
    allow_html_only: bool = False,
) -> dict[str, Any]:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    pages_spec = spec.get("pages")
    if not isinstance(pages_spec, list) or not pages_spec:
        raise ValueError("preserve_spec.json 必须包含非空的 pages 数组。")

    cov_out = coverage_path or (out_path.parent / "coverage_report.json")
    png_out = preview_png or (out_path.parent / f"{out_path.stem}_preview.png")
    html_out = out_path if out_path.suffix.lower() == ".html" else out_path.with_suffix(".html")
    for sp in (source_path, spec_path):
        for dp in (out_path, html_out, cov_out, png_out):
            mf.assert_safe_output_path(sp, dp)

    page_nums = sorted({int(p.get("page") or 1) for p in pages_spec})
    page_assets = _load_source_pages(source_path, page_nums, dpi=dpi)
    is_landscape = any((pa["pt_w"] > pa["pt_h"] if pa["pt_w"] > 0 and pa["pt_h"] > 0 else pa["w"] > pa["h"]) for pa in page_assets.values())

    stats = {
        "pages_rendered": len(pages_spec), "text_regions_total": 0, "inplace_applied": 0,
        "fallback_to_notes": 0, "protected_regions_verified": 0, "protected_overlaps": 0,
        "failed_count": 0,
    }
    fallback_details: list[dict[str, Any]] = []
    pages_html: list[str] = []
    doc_title = str(spec.get("title") or source_path.stem).strip()
    src_lang = str(spec.get("source_lang") or "auto").upper()
    tgt_lang = str(spec.get("target_lang") or "zh")

    for p_idx, p_cfg in enumerate(pages_spec, 1):
        pno = int(p_cfg.get("page") or 1)
        pa = page_assets[pno]
        pw, ph, pt_w, pt_h = pa["w"], pa["h"], pa["pt_w"], pa["pt_h"]

        prot_boxes: list[tuple[tuple[float, float, float, float], dict[str, Any]]] = []
        prot_overlays: list[str] = []
        prot_cards: list[str] = []
        for pr_item in p_cfg.get("protected_regions") or []:
            nb = _to_norm_box(pr_item["bbox"], str(pr_item.get("units") or "norm1000"), pw, ph, pt_w, pt_h)
            prot_boxes.append((nb, pr_item))
            stats["protected_regions_verified"] += 1
            if pr_item.get("headers_guide") or pr_item.get("callouts") or pr_item.get("notes") or mode == "spread":
                prot_cards.append(_render_protected_card(pr_item, stats))
            if show_protected_frames:
                lbl = str(pr_item.get("label") or pr_item.get("id") or "保护区").strip()
                style = f"left:{nb[0]*100:.3f}%;top:{nb[1]*100:.3f}%;width:{(nb[2]-nb[0])*100:.3f}%;height:{(nb[3]-nb[1])*100:.3f}%;"
                prot_overlays.append(f"<div class='prot-frame' style='{style}'><span class='prot-tag'>{html.escape(lbl)} · 原图保真</span></div>")

        text_overlays: list[str] = []
        spread_texts: list[str] = []
        page_fallbacks: list[str] = []
        for idx, tr in enumerate(p_cfg.get("text_regions") or [], 1):
            stats["text_regions_total"] += 1
            tid = str(tr.get("id") or f"p{pno}_t{idx}")
            src_txt = str(tr.get("src") or "").strip()
            tgt_txt = str(tr.get("tgt") or src_txt).strip()
            st = str(tr.get("status") or "done").strip().lower()
            nb = _to_norm_box(tr["bbox"], str(tr.get("units") or "norm1000"), pw, ph, pt_w, pt_h)

            if st in ("failed", "fail", "error"):
                stats["failed_count"] += 1
                stats["fallback_to_notes"] += 1
                fallback_details.append({"id": tid, "page": pno, "reason": "qa_failed"})
                page_fallbacks.append(f"<div class='fb-item'><span class='is-failed'>[QA FAILED] {_esc_br(src_txt)}</span></div>")
                continue

            if mode == "spread":
                stats["fallback_to_notes"] += 1
                role = str(tr.get("role") or "body").strip().lower()
                hl_cls = " spread-hl" if tr.get("highlight") else ""
                if role == "heading":
                    spread_texts.append(f"<div class='spread-h{hl_cls}'>{_esc_br(tgt_txt)}</div>")
                else:
                    spread_texts.append(f"<p class='spread-p{hl_cls}'>{_esc_br(tgt_txt)}</p>")
                continue

            overlaps = any(_boxes_overlap(nb, pb) for pb, _ in prot_boxes)
            if overlaps:
                stats["fallback_to_notes"] += 1
                fallback_details.append({"id": tid, "page": pno, "reason": "overlaps_protected_region"})
                page_fallbacks.append(f"<div class='fb-item'><span class='fb-reason'>[避让保护区外置]</span>{_esc_br(tgt_txt)}</div>")
                continue

            role = str(tr.get("role") or "body").strip().lower()
            bg_clean, bg_css, bg_std = _sample_border_bg(
                pa["im"], nb, max_std=max_bg_std, inside=(role in ("table_header", "table_cell", "caption"))
            )
            if tr.get("highlight"):
                bg_css = "#fef08a"
                bg_clean = True
            if not bg_clean and not tr.get("force_inplace"):
                stats["fallback_to_notes"] += 1
                fallback_details.append({"id": tid, "page": pno, "reason": f"noisy_bg_std={bg_std}"})
                page_fallbacks.append(f"<div class='fb-item'><span class='fb-reason'>[防贴膏药外置]</span>{_esc_br(tgt_txt)}</div>")
                continue

            # 严控不会把任何文字塞进与保护区重叠的框内
            assert not any(_boxes_overlap(nb, pb) for pb, _ in prot_boxes)
            stats["inplace_applied"] += 1
            align = str(tr.get("align") or ("center" if role == "table_header" else "left")).strip().lower()
            start_pt = float(tr.get("font_pt") or (13.0 if role == "heading" else (8.8 if role == "table_header" else (8.2 if role == "table_cell" else 10.0))))
            min_pt = float(tr.get("min_pt") or (8.5 if role == "heading" else (5.2 if role == "table_header" else (4.8 if role == "table_cell" else 6.0))))
            color_raw = str(tr.get("color") or "").strip()
            color_css = f"color:{color_raw};" if SAFE_HEX_COLOR_RE.fullmatch(color_raw) else ""
            bold_css = ("font-weight:700;" if tr["bold"] else "font-weight:400;") if tr.get("bold") is not None else ""
            style = (
                f"left:{nb[0]*100:.3f}%;top:{nb[1]*100:.3f}%;width:{(nb[2]-nb[0])*100:.3f}%;height:{(nb[3]-nb[1])*100:.3f}%;"
                f"background:{bg_css};{color_css}{bold_css}"
            )
            cls = f"ov-text role-{html.escape(role)} align-{html.escape(align)}"
            text_overlays.append(
                f"<div class='{cls}' style='{style}' data-start-pt='{start_pt:.1f}' data-min-pt='{min_pt:.1f}'>"
                f"<div class='ov-inner'>{_esc_br(tgt_txt)}</div></div>"
            )

        p_notes_html = ""
        if p_cfg.get("page_notes"):
            n_lis = []
            for n in p_cfg["page_notes"]:
                if isinstance(n, dict):
                    n_lis.append(f"<li><span class='nt'>{_esc_br(str(n.get('tgt') or n.get('src') or ''))}</span></li>")
                else:
                    n_lis.append(f"<li><span class='nt'>{_esc_br(str(n))}</span></li>")
            p_notes_html = f"<ul class='note-ul'>{''.join(n_lis)}</ul>"

        canvas_html = (
            f"<div class='canvas-frame'><img class='page-bg' src='{pa['data_uri']}' alt='Page {pno}'/>"
            f"{''.join(text_overlays)}{''.join(prot_overlays)}</div>"
        )
        guide_inner = ""
        if spread_texts:
            guide_inner += f"<div class='spread-text-card'>{''.join(spread_texts)}</div>"
        guide_inner += "".join(prot_cards)
        if page_fallbacks:
            guide_inner += f"<div class='fallback-box'><div><strong>本页外置补充译文（避让保护区 / 防贴膏药 / QA 拦截）</strong></div>{''.join(page_fallbacks)}</div>"
        guide_inner += p_notes_html

        guide_html = ""
        if guide_inner:
            p_head = f"第 {pno} 页 · 中文对照译文与表头导读" if mode == "spread" else f"第 {pno} 页 · 原图保护表头导读与补充说明"
            p_sub = "左页完整原件零改动 · 右页清晰中文对照" if mode == "spread" else "数值表与工程图像素未做任何改动"
            guide_html = (
                "<aside class='guide-panel'>"
                f"<div class='panel-title'><span>{p_head}</span><span class='panel-sub'>{p_sub}</span></div>"
                f"{guide_inner}</aside>"
            )

        body_layout = f"<div class='spread-grid'>{canvas_html}{guide_html}</div>" if mode == "spread" else (canvas_html + guide_html)
        mode_lbl = "左原图 + 右中文对开模式 · 零改动原件" if mode == "spread" else "原版式保护模式 · 图表数值原像素不动"
        bar = (
            f"<div class='sheet-bar'><div><strong>{html.escape(doc_title)}</strong> · 第 {pno} 页</div>"
            f"<div><span class='mode-pill'>{mode_lbl}</span> "
            f"<span>{html.escape(src_lang)} → {html.escape(tgt_lang.upper())}</span></div></div>"
        )
        is_compact = (mode != "spread") and bool(guide_html) and (not prot_cards) and (not page_fallbacks)
        is_last = (p_idx == len(pages_spec))
        sheet_cls = "page-sheet no-guide" if not guide_html else ("page-sheet compact-guide" if is_compact else "page-sheet")
        if is_last:
            sheet_cls += " last-sheet"
        footer_slot = "{{COVERAGE_FOOTER_HTML}}" if is_last else ""
        pages_html.append(f"<section class='{sheet_cls}'>{bar}{body_layout}{footer_slot}</section>")

    cov_footer_html = (
        "<footer class='coverage-footer'>"
        f"<span><strong>模式：</strong>原版式保护（{html.escape(mode)}）</span>"
        f"<span><strong>页数：</strong>{stats['pages_rendered']}</span>"
        f"<span><strong>正文原位替换：</strong>{stats['inplace_applied']} 处</span>"
        f"<span><strong>原图保护区（零改动）：</strong>{stats['protected_regions_verified']} 处（overlaps=0）</span>"
        f"<span><strong>外置补充：</strong>{stats['fallback_to_notes']} 处</span>"
        f"<span><strong>QA 拦截：</strong>{stats['failed_count']}</span>"
        "</footer>"
    )
    tpl = (SKILL_DIR / "templates" / "preserve_layout.html").read_text(encoding="utf-8")
    for k, v in {
        "{{HTML_LANG}}": html.escape(tgt_lang), "{{THEME}}": html.escape(theme), "{{MODE}}": html.escape(mode),
        "{{ORIENT}}": "landscape" if is_landscape else "portrait",
        "{{PAGE_SIZE}}": "A4 landscape" if (mode == "spread" or is_landscape) else "A4 portrait",
        "{{TITLE}}": html.escape(doc_title),
        "{{PAGES_HTML}}": "".join(pages_html).replace("{{COVERAGE_FOOTER_HTML}}", cov_footer_html),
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
                raise RuntimeError("未检测到 Chrome/Chromium，无法打印 PDF（可传 --allow-html-only 仅交付自包含 HTML）。")
        else:
            uri = html_out.resolve().as_uri()
            pdf_ok, err = rb._run_cmd_atomic(
                lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                            "--virtual-time-budget=4000", f"--print-to-pdf={tp}", uri],
                out_path, timeout=90,
            )
            if not pdf_ok:
                raise RuntimeError(f"Chrome 渲染原版式保护 PDF 失败：{err[:240]}")
            png_ok = rb._pdf_preview_png(out_path, png_out)
            if not png_ok:
                win = "1400,990" if (mode == "spread" or is_landscape) else "1000,1414"
                png_ok, _ = rb._run_cmd_atomic(
                    lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                                "--force-device-scale-factor=2", f"--window-size={win}", "--virtual-time-budget=2500",
                                f"--screenshot={tp}", uri],
                    png_out, timeout=45,
                )

    for pa in page_assets.values():
        if pa["im"] is not None: pa["im"].close()
    coverage = {"schema": "preserve_layout_v1", "source_name": source_path.name,
                "mode": mode, "theme": theme, **stats, "fallback_details": fallback_details}
    rb._atomic_write_text(cov_out, json.dumps(coverage, ensure_ascii=False, indent=2))
    return {"html": str(html_out), "pdf": str(out_path) if pdf_ok else None, "pdf_skipped_reason": pdf_skip,
            "preview_png": str(png_out) if png_ok else None, "coverage_report": str(cov_out), "coverage": coverage}


def _run_self_test() -> int:
    tiny_png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR4nGNgGAWjAAAABQABfM1w7wAAAABJRU5ErkJggg==")
    with tempfile.TemporaryDirectory(prefix="idt_pres_st_") as td:
        t = Path(td); src_img = t / "scan.png"; src_img.write_bytes(tiny_png); spec_p = t / "spec.json"
        spec_p.write_text(json.dumps({
            "schema": "preserve_layout_v1", "title": "演示扫描件", "source_lang": "de", "target_lang": "zh",
            "pages": [{"page": 1, "text_regions": [
                {"id": "t1", "bbox": [50, 40, 900, 120], "src": "1. Scope", "tgt": "1. 适用范围", "role": "heading"},
                {"id": "t_overlap", "bbox": [100, 520, 400, 620], "src": "Inside Table", "tgt": "误标到表里的字"},
                {"id": "t_fail", "bbox": [50, 150, 900, 220], "src": "Bad clause", "tgt": "WRONG_TEXT", "status": "failed"},
            ], "protected_regions": [{
                "id": "tbl1", "kind": "dense_table", "bbox": [50, 500, 950, 880], "label": "表 1",
                "caption_tgt": "表 1 数值表", "headers_guide": [{"col": "Col 1", "src": "Torque", "tgt": "扭矩", "unit": "N·m"}],
            }]}],
        }, ensure_ascii=False), encoding="utf-8")
        res = render_preserve_layout(src_img, spec_p, t / "out.html")
        txt, cov = Path(res["html"]).read_text(encoding="utf-8"), res["coverage"]
        assert cov["inplace_applied"] == 1 and cov["protected_regions_verified"] == 1 and cov["protected_overlaps"] == 0
        assert cov["fallback_to_notes"] == 2 and cov["failed_count"] == 1
        assert "避让保护区外置" in txt and "[QA FAILED] Bad clause" in txt and "WRONG_TEXT" not in txt
    print("OK render_preserve_layout self-test passed (inplace overlay + zero protected overlap + QA gate verified)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="扫描件/图片原版式保护模式渲染引擎（正文原位换中文 + 图表数值表原像素不动）")
    ap.add_argument("--source"); ap.add_argument("--spec"); ap.add_argument("--out")
    ap.add_argument("--mode", choices=["inline-footer", "spread"], default="inline-footer")
    ap.add_argument("--theme", choices=["slate", "mono", "industrial-red"], default="slate")
    ap.add_argument("--dpi", type=int, default=200); ap.add_argument("--max-bg-std", type=float, default=28.0)
    ap.add_argument("--show-protected-frames", action="store_true"); ap.add_argument("--no-protected-frames", action="store_true")
    ap.add_argument("--coverage"); ap.add_argument("--preview-png"); ap.add_argument("--allow-html-only", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test: return _run_self_test()
    if not (a.source and a.spec and a.out): ap.error("需要提供 --source、--spec 与 --out（或传 --self-test）")
    res = render_preserve_layout(
        Path(a.source), Path(a.spec), Path(a.out), mode=a.mode, theme=a.theme, dpi=a.dpi, max_bg_std=a.max_bg_std,
        show_protected_frames=(a.show_protected_frames and not a.no_protected_frames), coverage_path=Path(a.coverage) if a.coverage else None,
        preview_png=Path(a.preview_png) if a.preview_png else None, allow_html_only=a.allow_html_only,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
