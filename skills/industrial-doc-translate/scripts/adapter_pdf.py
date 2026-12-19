#!/usr/bin/env python3
"""
PDF 安全适配器（原样副本试排 + 风险抽样 + BabelDOC / Docling 独立调度）。
核心红线：
  1. 绝不覆写原件（P0-01 路径检查 + 临时文件验收后原子替换）与单源单库门禁（P1-01）；
  2. 绝不物理拆页，完整原件副本写回以确保跨页链接与 TOC 目录书签 100% 保留；
  3. 擦除前双重检查链接/插图/邻近文字块与字符交叠（P1-07）并在空白副本试排（spare>=0, scale>=0.55, eff>=5pt）；
  4. 写后强制 subset_fonts() 瘦身，复核页数、链接数、书签数及全部锁定数字/件号 100% 存活。
"""
from __future__ import annotations

import argparse, csv, html, json, os, re, shutil, subprocess, sys
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import glossary_qa as gqa  # noqa: E402
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402

MIN_FONT_SCALE, MIN_READABLE_PT = 0.55, 5.0
PURE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/.]{2,}$")
PURE_NUM_RE = re.compile(r"^[\s\d.,+\-±~/%°℃Ø∅Φφ≥≤<>×x*():#]+$")
LOCATOR_RE = re.compile(r"^p(\d+)#b(\d+)$")
TOC_HINT_RE = re.compile(r"(?:目录|目\s*录|\bcontents\b|\.{4,}|·{4,})", re.IGNORECASE)


def _require_pymupdf():
    try:
        import pymupdf  # type: ignore
        return pymupdf
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 pymupdf，请运行 `bash scripts/doctor.sh --setup core` 安装。") from exc


def _find_cli(name: str) -> str | None:
    return shutil.which(name) or (str(c) if (c := Path.home() / ".local" / "bin" / name).is_file() else None)


def _parse_page_spec(spec: str, total_pages: int) -> list[int]:
    spec = spec.strip().lower()
    if spec in ("", "all"): return list(range(1, total_pages + 1))
    pages: set[int] = set()
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        if "-" in part:
            a, b = part.split("-", 1); pages.update(range(max(1, int(a)), min(total_pages, int(b)) + 1))
        elif 1 <= int(part) <= total_pages:
            pages.add(int(part))
    return sorted(pages)


def _split_visual_blocks(raw_blocks: list[dict]) -> list[dict]:
    """将 PyMuPDF 合并的同行跨列单元格按视觉邻近度拆分为独立文本块。"""
    out: list[dict] = []
    for b in raw_blocks:
        if b.get("type") != 0:
            continue
        lines = sorted((ln for ln in b.get("lines", []) if any(sp.get("text", "").strip() for sp in ln.get("spans", []))),
                       key=lambda ln: (round(float(ln["bbox"][1]), 1), round(float(ln["bbox"][0]), 1)))
        groups: list[list[dict]] = []
        for ln in lines:
            lx0, ly0, lx1, ly1 = (float(v) for v in ln["bbox"])
            lh, placed = max(ly1 - ly0, 8.0), False
            for g in groups:
                gx0, gy0 = min(float(x["bbox"][0]) for x in g), min(float(x["bbox"][1]) for x in g)
                gx1, gy1 = max(float(x["bbox"][2]) for x in g), max(float(x["bbox"][3]) for x in g)
                disjoint = (min(ly1, gy1) - max(ly0, gy0)) > lh * 0.35 and (lx0 > gx1 + 6.0 or gx0 > lx1 + 6.0)
                if not disjoint and (min(lx1, gx1) - max(lx0, gx0) > 0 or abs(lx0 - gx0) <= 12.0) and -2.0 <= ly0 - gy1 <= max(12.0, lh * 1.4):
                    g.append(ln); placed = True; break
            if not placed:
                groups.append([ln])
        for g in groups:
            out.append({"type": 0, "lines": g, "bbox": [min(float(x["bbox"][0]) for x in g), min(float(x["bbox"][1]) for x in g),
                                                        max(float(x["bbox"][2]) for x in g), max(float(x["bbox"][3]) for x in g)]})
    return sorted(out, key=lambda b: (round(float(b["bbox"][1]), 1), round(float(b["bbox"][0]), 1)))


def _extract_block_meta(block: dict) -> tuple[str, float, str, bool]:
    lines_out, size_w, color_w, bold_c, total_c = [], [], Counter(), 0, 0
    for ln in block.get("lines", []):
        spans = []
        for sp in ln.get("spans", []):
            if not (t := sp.get("text", "")):
                continue
            spans.append(t)
            if (n := len(t.strip())):
                size_w.append((float(sp.get("size", 10.0)), n)); color_w[int(sp.get("color", 0))] += n
                total_c += n; bold_c += n if (int(sp.get("flags", 0)) & 16) else 0
        if (j := "".join(spans).strip()):
            lines_out.append(j)
    merged = ""
    for ln in lines_out:
        merged += ("" if (merged and "\u4e00" <= merged[-1] <= "\u9fff" and "\u4e00" <= ln[0] <= "\u9fff") else (" " if merged else "")) + ln
    fs = (sum(s * w for s, w in size_w) / sum(w for _, w in size_w)) if size_w else 10.0
    return merged.strip(), round(fs, 2), f"#{color_w.most_common(1)[0][0] if color_w else 0:06x}", (total_c > 0 and bold_c / total_c >= 0.6)


def _analyze_pages(doc) -> list[dict]:
    stats: list[dict] = []
    for idx in range(len(doc)):
        page, p_no = doc[idx], idx + 1
        p_area = max(page.rect.width * page.rect.height, 1.0)
        texts = [t for b in _split_visual_blocks(page.get_text("dict").get("blocks", [])) if (t := _extract_block_meta(b)[0])]
        full_txt = "\n".join(texts)
        char_cnt = len(re.sub(r"\s+", "", full_txt))
        img_infos = page.get_image_info(xrefs=False)
        img_cnt = max(len(img_infos), len(page.get_images(full=True)))
        max_cov = max((max(0.0, (im["bbox"][2] - im["bbox"][0]) * (im["bbox"][3] - im["bbox"][1])) / p_area
                       for im in img_infos if im.get("bbox") and len(im["bbox"]) == 4), default=0.0)
        draw_cnt, link_cnt = len(page.get_drawings()), len(page.get_links())
        has_text = char_cnt >= 15 or (char_cnt > 0 and max_cov < 0.70 and draw_cnt < 80)
        is_front = (p_no == 1 and (char_cnt < 180 or len(texts) <= 6)) or (p_no <= 4 and (link_cnt >= 3 or bool(TOC_HINT_RE.search(full_txt))))
        stats.append({"page": p_no, "has_text": has_text, "needs_ocr": (not has_text) and (img_cnt > 0 or draw_cnt > 10),
                      "is_front_matter": is_front, "char_cnt": char_cnt, "block_cnt": len(texts),
                      "short_blocks": sum(1 for t in texts if len(t) <= 24),
                      "avg_block_chars": (char_cnt / len(texts)) if texts else 0.0, "img_cnt": img_cnt, "draw_cnt": draw_cnt})
    return stats


def _select_preview_risk_pages(page_stats: list[dict]) -> tuple[list[int], dict[str, int]]:
    cands = [s for s in page_stats if s["has_text"] and not s["is_front_matter"]]
    if len(cands) < 3: cands = [s for s in page_stats if s["has_text"]] or list(page_stats)
    if len(cands) <= 3:
        chosen = sorted(s["page"] for s in cands)
        return chosen, {f"sample_{i+1}": p for i, p in enumerate(chosen)}
    picked, used = {}, set()
    if (img_cands := [s for s in cands if s["img_cnt"] > 0]):
        p = max(img_cands, key=lambda s: (min(s["img_cnt"], 5) * 12 + min(s["char_cnt"], 800) / 40.0 - s["short_blocks"] * 0.2, s["page"]))["page"]
        picked["mixed_image"] = p; used.add(p)
    for key, scorer in (
        ("dense_table", lambda s: (s["block_cnt"] * 2.5 + s["short_blocks"] * 1.8 + min(s["draw_cnt"], 120) * 0.7, s["page"])),
        ("body_prose", lambda s: (s["avg_block_chars"] * 1.4 + min(s["char_cnt"], 1600) * 0.25 - min(s["draw_cnt"], 60) * 0.6, -s["img_cnt"], s["page"])),
    ):
        if (rem := [s for s in cands if s["page"] not in used]):
            p = max(rem, key=scorer)["page"]; picked[key] = p; used.add(p)
    while len(used) < 3 and (rem := [s for s in cands if s["page"] not in used]):
        p = max(rem, key=lambda s: (s["draw_cnt"] + s["block_cnt"], s["page"]))["page"]
        picked[f"extra_complex_{len(used)+1}"] = p; used.add(p)
    return sorted(used), picked


def extract_pdf(pdf_path: Path, db_path: Path, pack_paths: list[Path],
                pages_spec: str = "all", target_lang: str = "en", extra_terms: dict[str, str] | None = None) -> dict:
    pymupdf = _require_pymupdf()
    extra_terms = extra_terms or {}
    engine = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms)
    fhash = pr.sha256_file(pdf_path)
    doc = pymupdf.open(str(pdf_path))
    total_pages, page_stats = len(doc), _analyze_pages(doc)
    needs_ocr_pages = [s["page"] for s in page_stats if s["needs_ocr"]]
    selected_pages, preview_map = _select_preview_risk_pages(page_stats) if pages_spec.strip().lower() == "preview-risk" else (_parse_page_spec(pages_spec, total_pages), {})

    abs_pdf = str(pdf_path.resolve())
    conn = mf.open_db(db_path, init=True)
    mf.assert_single_source(conn, fhash, abs_pdf)
    mf.invalidate_on_glossary_change(conn, engine.version_tag)
    mf.store_glossary_snapshot(conn, pack_paths, extra_terms)
    sel_json = json.dumps(selected_pages)
    mf.set_meta(conn, {
        "source_file": abs_pdf, "source_sha256": fhash, "target_lang": target_lang,
        "glossary_version": engine.version_tag, "pack_paths": ",".join(str(p) for p in pack_paths),
        "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False), "pdf_total_pages": str(total_pages),
        "pdf_selected_pages": sel_json, "selected_pages_json": sel_json, "needs_ocr": json.dumps(needs_ocr_pages),
        "preview_risk_selection": json.dumps(preview_map, ensure_ascii=False),
    })
    ts = mf.now_iso()
    stats = {"total_pages": total_pages, "selected_pages": selected_pages, "needs_ocr": needs_ocr_pages,
             "preview_risk_selection": preview_map, "extracted": 0, "translatable": 0, "preserved_locked": 0}
    for p_no in selected_pages:
        b_idx = 0
        for b in _split_visual_blocks(doc[p_no - 1].get_text("dict").get("blocks", [])):
            text, fs, color_hex, is_bold = _extract_block_meta(b)
            if not text:
                continue
            b_idx += 1
            bbox = [round(float(v), 2) for v in b["bbox"]]
            locator = f"p{p_no:03d}#b{b_idx:03d}"
            col_role = "pdf_heading" if (fs >= 13.5 or (is_bold and len(text) <= 40)) else ("pdf_cell" if (bbox[2] - bbox[0]) < 140 else "pdf_body")
            header_ctx = json.dumps({"page": p_no, "block": b_idx, "bbox": bbox, "font_size": fs, "color": color_hex, "bold": is_bold}, ensure_ascii=False)
            translatable, preserve_reason = (0, "pure_code_or_number_locked") if (PURE_CODE_RE.match(text) or PURE_NUM_RE.match(text)) else (1, "")
            stats["preserved_locked"] += int(not translatable)
            src_masked, dnt_map = engine.mask_dnt(text) if translatable else (text, {})
            matched = engine.match_terms(text) if translatable else []
            ckey = mf.make_cache_key(text, target_lang, col_role, col_role, engine.version_tag)
            conn.execute(
                "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
                "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,glossary_version,status,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                "file_path=excluded.file_path, header_context=excluded.header_context, column_role=excluded.column_role, "
                "src_masked=excluded.src_masked, dnt_map_json=excluded.dnt_map_json, matched_terms_json=excluded.matched_terms_json, "
                "translatable=excluded.translatable, preserve_reason=excluded.preserve_reason, cache_key=excluded.cache_key, glossary_version=excluded.glossary_version, "
                "tgt_masked=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.tgt_masked ELSE NULL END, "
                "tgt_text=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.tgt_text ELSE NULL END, "
                "qa_json=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.qa_json ELSE '{}' END, "
                "active_batch_id=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.active_batch_id ELSE '' END, "
                "qa_retry_count=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.qa_retry_count ELSE 0 END, "
                "status=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN 'done' ELSE excluded.status END, "
                "updated_at=excluded.updated_at",
                (f"{pdf_path.name}#{locator}", abs_pdf, fhash, locator, header_ctx, col_role, text, src_masked,
                 json.dumps(dnt_map, ensure_ascii=False), json.dumps(matched, ensure_ascii=False),
                 translatable, preserve_reason, ckey, engine.version_tag, "pending" if translatable else "preserved", ts),
            )
            stats["extracted"] += 1; stats["translatable"] += translatable
    conn.commit(); conn.close(); doc.close()
    return stats


def _sample_bg_color(pymupdf, page, rect, text_hex: str) -> tuple[float, float, float]:
    clip = pymupdf.Rect(rect.x0 - 1.5, rect.y0 - 1.5, rect.x1 + 1.5, rect.y1 + 1.5) & page.rect
    if clip.is_empty or clip.width < 1 or clip.height < 1: return (1.0, 1.0, 1.0)
    try:
        pix = page.get_pixmap(clip=clip, dpi=72, alpha=False)
        w, h, s = pix.width, pix.height, pix.samples
        if w < 2 or h < 2: return (1.0, 1.0, 1.0)
        coords = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(1, h - 1) for x in (0, w - 1)]
        r, g, b = Counter((s[(y * w + x) * 3], s[(y * w + x) * 3 + 1], s[(y * w + x) * 3 + 2]) for x, y in coords).most_common(1)[0][0]
        tr, tg, tb = int(text_hex[1:3], 16), int(text_hex[3:5], 16), int(text_hex[5:7], 16)
        return ((1.0, 1.0, 1.0) if (tr + tg + tb) < 380 else (0.12, 0.16, 0.22)) if abs(r - tr) + abs(g - tg) + abs(b - tb) < 90 else (r / 255.0, g / 255.0, b / 255.0)
    except Exception:
        return (1.0, 1.0, 1.0)


def _same_rect(a, b) -> bool:
    return abs(a.x0 - b.x0) < 2.0 and abs(a.y0 - b.y0) < 2.0 and abs(a.x1 - b.x1) < 2.0 and abs(a.y1 - b.y1) < 2.0


def _rect_hits_any(rect, others: list) -> bool:
    return any(not (rect & ob).is_empty and (rect & ob).get_area() > 0.0 for ob in others)


def _collect_char_rects(pymupdf, page) -> list[tuple]:
    return [
        (pymupdf.Rect(ln["bbox"]), pymupdf.Rect(ch["bbox"]))
        for b in page.get_text("rawdict").get("blocks", []) if b.get("type") == 0
        for ln in b.get("lines", []) for sp in ln.get("spans", [])
        for ch in sp.get("chars", []) if ch.get("c", "").strip() and ch.get("bbox")
    ]


def _compute_safe_write_rect(pymupdf, page, orig_rect, all_blocks: list, draw_rects: list, obstacles: list):
    other_blocks = [ob for ob in all_blocks if not _same_rect(ob, orig_rect)]
    enclosing = [dr for dr in draw_rects if dr.width < page.rect.width * 0.85 and dr.height < page.rect.height * 0.45 and dr.contains(orig_rect)]
    if enclosing:
        cell = min(enclosing, key=lambda d: d.get_area())
        inner = pymupdf.Rect(orig_rect.x0, orig_rect.y0, max(orig_rect.x1, cell.x1 - 2.5), max(orig_rect.y1, cell.y1 - 2.0))
        return inner if not _rect_hits_any(inner, other_blocks + obstacles) else orig_rect
    if orig_rect.width < 70 or orig_rect.height < 11:
        return orig_rect
    max_x1 = min(page.rect.width - 42.0, orig_rect.x0 + orig_rect.width * 2.0)
    for ob in other_blocks + draw_rects + obstacles:
        if ob.y1 > orig_rect.y0 - 2.0 and ob.y0 < orig_rect.y1 + 2.0 and ob.x0 >= orig_rect.x1 - 1.0:
            max_x1 = min(max_x1, ob.x0 - 4.0)
    cand = pymupdf.Rect(orig_rect.x0, orig_rect.y0, max_x1, orig_rect.y1) if max_x1 > orig_rect.x1 + 6.0 else orig_rect
    return cand if not _rect_hits_any(cand, other_blocks + obstacles) else orig_rect


def _write_overflow_html(out_path: Path, pdf_name: str, target_lang: str, records: list[dict], protected: list[Path] | None = None) -> None:
    trs = "".join(
        f"<tr><td class='loc'>{html.escape(r['locator'])}</td><td>P.{r['page']}</td><td>{html.escape(r['src_text'])}</td>"
        f"<td>{html.escape(r['tgt_text'])}</td><td class='rsn'>{html.escape(r['reason'])}</td></tr>"
        for r in records
    ) or "<tr><td colspan='5'>全部已译文本块均通过试排安全闸门，无溢出保留项。</td></tr>"
    mf.atomic_write_text(
        out_path,
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/><title>PDF 溢出与保护区外置双语对照表</title>"
        "<style>body{font-family:-apple-system,'PingFang SC','Noto Sans CJK SC',Arial,sans-serif;margin:20px;color:#1e293b}"
        "table{width:100%;border-collapse:collapse;table-layout:fixed}th,td{border:1px solid #cbd5e1;padding:6px 8px;font-size:12px;word-wrap:break-word;vertical-align:top}"
        "th{background:#1e293b;color:#fff;text-align:left}tr:nth-child(even){background:#f8fafc}.loc{width:12%;font-family:monospace}.rsn{width:24%;color:#b45309}</style></head><body>"
        f"<h2>PDF 溢出与保护区外置双语对照表</h2><p>原文件：{html.escape(pdf_name)} | 目标语种：{html.escape(target_lang)} | 外置保留条数：{len(records)}</p>"
        f"<table><thead><tr><th>位置</th><th>页码</th><th>原文（原件保持不动）</th><th>完整译文</th><th>安全拦截原因</th></tr></thead><tbody>{trs}</tbody></table></body></html>",
        protected_paths=protected,
    )


def apply_pdf(pdf_path: Path, db_path: Path, out_path: Path, overflow_html: Path | None = None) -> dict:
    pymupdf = _require_pymupdf()
    mf.assert_safe_output_path(pdf_path, out_path); mf.assert_safe_output_path(db_path, out_path)
    if overflow_html is not None: mf.assert_safe_output_path(pdf_path, overflow_html); mf.assert_safe_output_path(db_path, overflow_html)
    src_hash = pr.sha256_file(pdf_path)
    conn = mf.open_db(db_path)
    meta = mf.get_meta(conn)
    if meta.get("source_sha256") and meta["source_sha256"] != src_hash:
        conn.close(); raise RuntimeError("输入 PDF 指纹与建单时不一致，拒绝回填以防写错页！")
    target_lang, gl_ver = meta.get("target_lang", "en"), meta.get("glossary_version", "").strip()
    sel_raw = meta.get("selected_pages_json") or meta.get("pdf_selected_pages") or ""
    selected_pages_set = set(json.loads(sel_raw)) if sel_raw else None
    qmarks = ",".join("?" for _ in mf.DELIVERABLE_STATUSES)
    gv_sql, gv_p = (" AND (glossary_version='' OR glossary_version=?)", (gl_ver,)) if gl_ver else ("", ())
    rows = conn.execute(
        f"SELECT locator, header_context, column_role, cache_key, src_text, tgt_text FROM items "
        f"WHERE file_hash=? AND translatable=1 AND status IN ({qmarks}){gv_sql} ORDER BY rowid",
        (src_hash, *mf.DELIVERABLE_STATUSES, *gv_p),
    ).fetchall()
    locked_rows = conn.execute("SELECT locator, header_context, src_text FROM items WHERE file_hash=? AND translatable=0 ORDER BY rowid", (src_hash,)).fetchall()
    conn.close()

    by_page: dict[int, list[dict]] = {}
    for r in rows:
        if not r["tgt_text"]: continue
        if gl_ver and r["cache_key"] != mf.make_cache_key(r["src_text"], target_lang, r["column_role"], r["column_role"], gl_ver): continue
        ctx = json.loads(r["header_context"]) if r["header_context"].startswith("{") else {}
        p_no = int(ctx.get("page", 0)) or (int(m.group(1)) if (m := LOCATOR_RE.match(r["locator"])) else 0)
        if selected_pages_set is not None and p_no not in selected_pages_set: continue
        if p_no > 0 and ctx.get("bbox"):
            by_page.setdefault(p_no, []).append({
                "locator": r["locator"], "page": p_no, "bbox": ctx["bbox"], "font_size": float(ctx.get("font_size", 10.0)),
                "color": ctx.get("color", "#000000"), "bold": bool(ctx.get("bold", False)), "src_text": r["src_text"], "tgt_text": r["tgt_text"],
            })
    locked_by_page: dict[int, set[str]] = {}
    for lr in locked_rows:
        ctx = json.loads(lr["header_context"]) if lr["header_context"].startswith("{") else {}
        p_no = int(ctx.get("page", 0)) or (int(m.group(1)) if (m := LOCATOR_RE.match(lr["locator"])) else 0)
        if p_no > 0 and (tok := re.sub(r"\s+", "", lr["src_text"] or "")):
            locked_by_page.setdefault(p_no, set()).add(tok)

    doc = pymupdf.open(str(pdf_path))
    orig_pages, orig_toc_cnt, size_before = len(doc), len(doc.get_toc()), pdf_path.stat().st_size
    orig_links_cnt = sum(len(doc[i].get_links()) for i in range(orig_pages))
    locked_before = {(p_no, tok): re.sub(r"\s+", "", doc[p_no - 1].get_text("text")).count(tok)
                     for p_no, toks in locked_by_page.items() if p_no <= orig_pages for tok in toks}

    trial_doc, overflow_records = pymupdf.open(), []
    applied_cnt = overflow_cnt = protected_cnt = 0
    for p_no in sorted(by_page):
        if p_no > orig_pages: continue
        page = doc[p_no - 1]
        page_area = max(page.rect.width * page.rect.height, 1.0)
        link_rects = [pymupdf.Rect(lk["from"]) for lk in page.get_links() if lk.get("from")]
        img_rects = [pymupdf.Rect(im["bbox"]) for im in page.get_image_info(xrefs=False) if im.get("bbox") and pymupdf.Rect(im["bbox"]).get_area() < page_area * 0.85]
        draw_rects = [pymupdf.Rect(d["rect"]) for d in page.get_drawings() if d.get("rect")]
        all_trects = [pymupdf.Rect(b["bbox"]) for b in _split_visual_blocks(page.get_text("dict").get("blocks", []))]
        char_entries, accepted, used_wrects = _collect_char_rects(pymupdf, page), [], []
        for item in by_page[p_no]:
            orig_rect = pymupdf.Rect(item["bbox"])
            if any((orig_rect & lr).get_area() > 2.0 for lr in link_rects):
                protected_cnt += 1; overflow_records.append({**item, "reason": "link_protected: 文本框与页面链接重叠，已保留原文"}); continue
            if any((orig_rect & ir).get_area() / max(orig_rect.get_area(), 1.0) > 0.25 for ir in img_rects):
                protected_cnt += 1; overflow_records.append({**item, "reason": "image_protected: 文本框压在插图上，已保留原文"}); continue
            other_trects = [tr for tr in all_trects if not _same_rect(tr, orig_rect)]
            outside_chars = [cr for lrect, cr in char_entries if not orig_rect.contains(lrect) and (orig_rect & lrect).get_area() / max(lrect.get_area(), 1.0) < 0.85]
            if _rect_hits_any(orig_rect, other_trects) or _rect_hits_any(orig_rect, outside_chars):
                protected_cnt += 1; overflow_records.append({**item, "reason": "text_overlap_protected: 擦除框与邻近文字块或字符相交，已保留原文防误删邻行"}); continue
            write_rect = _compute_safe_write_rect(pymupdf, page, orig_rect, all_trects, draw_rects, link_rects + img_rects + used_wrects)
            if _rect_hits_any(write_rect, other_trects + used_wrects):
                protected_cnt += 1; overflow_records.append({**item, "reason": "text_overlap_protected: 写回框与邻近文字块冲突，已保留原文"}); continue
            fw = "font-weight:bold;" if item["bold"] else ""
            block_html = f"<div style='font-size:{item['font_size']:.1f}pt;line-height:1.15;color:{item['color']};font-family:sans-serif;margin:0;padding:0;{fw}'>{html.escape(item['tgt_text']).replace(chr(10), '<br/>')}</div>"
            trial_doc.new_page(width=page.rect.width, height=page.rect.height)
            spare_h, scale = trial_doc[-1].insert_htmlbox(write_rect, block_html, scale_low=0.0); trial_doc.delete_page(-1)
            eff_pt = item["font_size"] * scale
            if spare_h >= 0 and scale >= MIN_FONT_SCALE and eff_pt >= MIN_READABLE_PT:
                accepted.append((orig_rect, write_rect, block_html, _sample_bg_color(pymupdf, page, orig_rect, item["color"]))); used_wrects.append(write_rect)
            else:
                overflow_cnt += 1; overflow_records.append({**item, "reason": f"trial_layout_rejected(spare={spare_h:.2f}, scale={scale:.2f}, eff_pt={eff_pt:.1f})"})
        if accepted:
            for orig_rect, _wr, _bh, bg_fill in accepted: page.add_redact_annot(orig_rect, fill=bg_fill)
            page.apply_redactions(images=0, graphics=0)
            for _or, write_rect, block_html, _bg in accepted: page.insert_htmlbox(write_rect, block_html, scale_low=0.0); applied_cnt += 1

    trial_doc.close(); out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_pdf = out_path.parent / f".{out_path.name}.tmp.{os.getpid()}.pdf"
    try:
        doc.subset_fonts(); doc.save(str(tmp_pdf), garbage=3, deflate=True); doc.close()
        chk = pymupdf.open(str(tmp_pdf))
        after_pages, after_toc_cnt = len(chk), len(chk.get_toc())
        after_links_cnt = sum(len(chk[i].get_links()) for i in range(after_pages))
        missing_locked = [f"P.{p_no}:{tok}" for (p_no, tok), bc in locked_before.items() if bc > 0 and re.sub(r"\s+", "", chk[p_no - 1].get_text("text")).count(tok) < bc]
        chk.close()
        for ok, msg in (
            (after_pages == orig_pages, f"PDF 页数校验失败：原 {orig_pages}，后 {after_pages}"),
            (orig_links_cnt == 0 or after_links_cnt >= orig_links_cnt, f"PDF 内部链接校验失败：原 {orig_links_cnt}，后 {after_links_cnt}"),
            (orig_toc_cnt == 0 or after_toc_cnt >= orig_toc_cnt, f"PDF 目录书签校验失败：原 {orig_toc_cnt}，后 {after_toc_cnt}"),
            (not missing_locked, f"PDF 锁定数字/件号存活校验失败（P1-07）：丢失 {missing_locked[:10]}"),
        ):
            if not ok: raise RuntimeError(msg)
        os.replace(tmp_pdf, out_path)
    except Exception:
        tmp_pdf.unlink(missing_ok=True); raise

    overflow_out = overflow_html or (out_path.with_suffix(".overflow.html") if overflow_records else None)
    if overflow_out is not None:
        _write_overflow_html(overflow_out, pdf_path.name, target_lang, overflow_records, protected=[pdf_path, db_path])
    return {
        "out": str(out_path), "pages_total": after_pages, "blocks_applied": applied_cnt,
        "blocks_preserved_overflow": overflow_cnt, "blocks_preserved_protected": protected_cnt,
        "locked_verified": len(locked_before), "links_before": orig_links_cnt, "links_after": after_links_cnt,
        "toc_before": orig_toc_cnt, "toc_after": after_toc_cnt, "size_before_bytes": size_before,
        "size_after_bytes": out_path.stat().st_size, "overflow_html": str(overflow_out) if overflow_out else "", "overflow_count": len(overflow_records),
    }


def export_babeldoc_glossary(pack_paths: list[Path], out_csv: Path, target_lang: str = "en", extra_terms: dict[str, str] | None = None) -> dict:
    engine = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms or {})
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    rows = [[src, rec["en"], target_lang] for src, rec in engine.entries_by_src.items() if src and rec.get("en")]
    with out_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f); w.writerow(["source", "target", "tgt_lng"]); w.writerows(rows)
    return {"out": str(out_csv), "entries": len(rows), "target_lang": target_lang, "glossary_version": engine.version_tag}


def _run_cli(name: str, install_hint: str, cmd: list[str]) -> None:
    if not (exe := _find_cli(name)):
        raise RuntimeError(f"未检测到 {name} CLI；请按需安装：`{install_hint}` 或 `bash scripts/doctor.sh --setup pro`。")
    proc = subprocess.run([exe, *cmd], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{name} 执行失败 (code={proc.returncode}): {(proc.stderr or proc.stdout)[-800:]}")


def run_babeldoc(pdf_path: Path, out_dir: Path, pack_paths: list[Path], lang_in: str = "zh", lang_out: str = "en",
                 service: str = "openai", pages: str = "", extra_terms: dict[str, str] | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    args = [str(pdf_path), "--lang-in", lang_in, "--lang-out", lang_out, "--output", str(out_dir)]
    if service: args.append(f"--{service.lstrip('-').lower()}")
    if pages and pages.lower() != "all": args.extend(["--pages", pages])
    glossary_csv = ""
    if pack_paths or extra_terms:
        csv_path = out_dir / "babeldoc_glossary.csv"
        export_babeldoc_glossary(pack_paths, csv_path, target_lang=lang_out, extra_terms=extra_terms)
        args.extend(["--glossaries", str(csv_path)]); glossary_csv = str(csv_path)
    _run_cli("pdf2zh_next", "uv tool install --python 3.12 pdf2zh-next", args)
    return {"out_dir": str(out_dir), "glossary_csv": glossary_csv, "files": sorted(p.name for p in out_dir.iterdir() if p.is_file())}


def parse_docling(pdf_path: Path, out_dir: Path, formats: list[str]) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    _run_cli("docling", "uv tool install --python 3.12 docling", ["convert", str(pdf_path), "--output", str(out_dir)] + [x for f in formats for x in ("--to", f.strip())])
    return {"out_dir": str(out_dir), "formats": formats, "files": sorted(p.name for p in out_dir.iterdir() if p.is_file())}


def main() -> int:
    ap = argparse.ArgumentParser(description="PDF 安全抽取、副本试排回填与 BabelDOC/Docling 调度器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, opts in (
        ("extract", [("pdf", {}), ("--db", {"required": True}), ("--packs", {"default": ""}), ("--pages", {"default": "all"}), ("--target-lang", {"default": "en"}), ("--extra-terms", {"default": "{}"})]),
        ("apply", [("pdf", {}), ("--db", {"required": True}), ("--out", {"required": True}), ("--overflow-html", {})]),
        ("export-babeldoc-glossary", [("--packs", {"default": ""}), ("--out", {"required": True}), ("--target-lang", {"default": "en"}), ("--extra-terms", {"default": "{}"})]),
        ("run-babeldoc", [("pdf", {}), ("--out-dir", {"required": True}), ("--packs", {"default": ""}), ("--lang-in", {"default": "zh"}), ("--lang-out", {"default": "en"}), ("--service", {"default": "openai"}), ("--pages", {"default": ""}), ("--extra-terms", {"default": "{}"})]),
        ("parse-docling", [("pdf", {}), ("--out-dir", {"required": True}), ("--to", {"default": "md,json"})]),
    ):
        sp = sub.add_parser(name)
        for flag, kw in opts: sp.add_argument(flag, **kw)
    a, pks = ap.parse_args(), (lambda s: [Path(p) for p in s.split(",") if p.strip()])
    dispatch = {
        "extract": lambda: extract_pdf(Path(a.pdf), Path(a.db), pks(a.packs), a.pages, a.target_lang, json.loads(a.extra_terms)),
        "apply": lambda: apply_pdf(Path(a.pdf), Path(a.db), Path(a.out), Path(a.overflow_html) if a.overflow_html else None),
        "export-babeldoc-glossary": lambda: export_babeldoc_glossary(pks(a.packs), Path(a.out), a.target_lang, json.loads(a.extra_terms)),
        "run-babeldoc": lambda: run_babeldoc(Path(a.pdf), Path(a.out_dir), pks(a.packs), a.lang_in, a.lang_out, a.service, a.pages, json.loads(a.extra_terms)),
        "parse-docling": lambda: parse_docling(Path(a.pdf), Path(a.out_dir), [x for x in a.to.split(",") if x.strip()]),
    }
    print(json.dumps(dispatch[a.cmd](), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
