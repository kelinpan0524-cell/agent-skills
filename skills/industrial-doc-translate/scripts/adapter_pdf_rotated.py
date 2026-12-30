#!/usr/bin/env python3
"""90°/270° 旋转 CAD 矢量标注后置提取与透明原位回填（零白膏药、保 CAD 线段、源指纹校验与原有批注/链接/书签）。"""
from __future__ import annotations
import argparse, hashlib, html, json, os, re, sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adapter_pdf as apdf, glossary_qa as gqa, manifest as mf  # noqa: E402

SAFE_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_norm_ws = lambda s: " ".join(str(s).split())
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""): h.update(chunk)
    return h.hexdigest()
def _visual_vert_angle(direction, rot_mat) -> int | None:
    if not direction or len(direction) < 2: return None
    vdy = rot_mat.b * float(direction[0]) + rot_mat.d * float(direction[1])
    return (90 if vdy < 0 else 270) if abs(vdy) >= 0.85 else None
def _line_meta(line: dict) -> tuple[str, float, str, bool]:
    parts, size_w, color_w, bold_c, tot_c = [], [], Counter(), 0, 0
    for sp in line.get("spans", []):
        if not (t := sp.get("text", "")): continue
        parts.append(t)
        if (n := len(t.strip())):
            size_w.append((float(sp.get("size", 10.0)), n)); color_w[int(sp.get("color", 0))] += n
            tot_c += n; bold_c += n if (int(sp.get("flags", 0)) & 16) else 0
    fs = (sum(s * w for s, w in size_w) / sum(w for _, w in size_w)) if size_w else 10.0
    return "".join(parts).strip(), round(fs, 2), f"#{color_w.most_common(1)[0][0] if color_w else 0:06x}", (tot_c > 0 and bold_c / tot_c >= 0.6)
def extract_rotated_cad_items(pdf_path: Path | str, engine: gqa.GlossaryEngine, target_lang: str = "zh", pages: list[int] | None = None) -> list[dict]:
    """提取页面中视觉 90° 与 270° 竖排旋转 CAD 矢量文字标注（兼容页面自身旋转并绑定源 PDF 指纹）。"""
    pymupdf, pdf_p, items = apdf._require_pymupdf(), Path(pdf_path), []
    src_sha = _sha256(pdf_p)
    with pymupdf.open(str(pdf_p)) as doc:
        sel = sorted({int(p) for p in pages if 1 <= int(p) <= len(doc)}) if pages else list(range(1, len(doc) + 1))
        for p_no in sel:
            pg = doc[p_no - 1]; rm = pg.rotation_matrix; idx = 0
            for b in pg.get_text("dict").get("blocks", []):
                if b.get("type") != 0: continue
                for ln in b.get("lines", []):
                    angle = _visual_vert_angle(ln.get("dir"), rm)
                    if angle is None or not ln.get("bbox"): continue
                    text, fs, color_hex, is_bold = _line_meta(ln)
                    if not text or apdf.PURE_CODE_RE.match(text) or apdf.PURE_NUM_RE.match(text): continue
                    if target_lang.lower().startswith("zh") and gqa.CJK_RE.search(text): continue
                    src_masked, dnt_map = engine.mask_dnt(text)
                    if not gqa.has_translatable_body(src_masked, list(dnt_map.values())): continue
                    idx += 1
                    items.append({
                        "id": f"p{p_no:03d}#rot{idx:03d}", "page": p_no, "source_sha256": src_sha,
                        "bbox": [round(float(v), 2) for v in ln["bbox"]], "angle": angle, "font_size": fs,
                        "color": color_hex, "bold": is_bold, "src_text": text, "src_masked": src_masked,
                        "dnt_map": dnt_map, "matched_terms": engine.match_terms(text, target_lang=target_lang),
                    })
    return items
def apply_rotated_cad_translations(pdf_path: Path | str, items_with_tgt: list[dict], out_path: Path | str, engine: gqa.GlossaryEngine | None = None, target_lang: str = "zh") -> dict:
    """校验源指纹、实时原文与 QA 后，将 90°/270° 旋转 CAD 译文零白膏药原位写回，保 CAD 线段与批注/链接/书签。"""
    pymupdf, pdf_p, out_p = apdf._require_pymupdf(), Path(pdf_path), Path(out_path)
    mf.assert_safe_output_path(pdf_p, out_p); eng, cur_sha = engine or gqa.GlossaryEngine(), _sha256(pdf_p)
    by_page: dict[int, list[dict]] = {}
    for it in items_with_tgt:
        if it.get("source_sha256") and str(it["source_sha256"]) != cur_sha:
            raise RuntimeError(f"源 PDF 指纹不匹配（疑似旧版图纸提取结果）：item={it.get('id', '?')}")
        if (p_no := int(it.get("page", 0))) > 0 and it.get("bbox") and len(it["bbox"]) == 4: by_page.setdefault(p_no, []).append(it)

    doc = pymupdf.open(str(pdf_p)); trial_doc = pymupdf.open()
    orig_pages, orig_toc = len(doc), doc.get_toc(simple=False)
    orig_links_cnt = sum(len(doc[i].get_links()) for i in range(orig_pages))
    applied, rejected_qa, rejected_stale, skipped_overlap, skipped_overflow, pre_redact_counts = 0, [], [], [], [], {}

    for p_no in sorted(by_page):
        if p_no > orig_pages: continue
        page = doc[p_no - 1]; pbox = apdf._page_box(page); pg_rot = int(page.rotation or 0); rm = page.rotation_matrix
        link_rects = [(pymupdf.Rect(lk["from"]) * page.derotation_matrix if pg_rot else pymupdf.Rect(lk["from"])) for lk in page.get_links() if lk.get("from")]
        all_line_rects, live_rot = [], []
        for b in page.get_text("dict").get("blocks", []):
            if b.get("type") != 0: continue
            for ln in b.get("lines", []):
                if not ln.get("bbox"): continue
                lr = pymupdf.Rect(ln["bbox"]); all_line_rects.append(lr)
                if (la := _visual_vert_angle(ln.get("dir"), rm)) is not None: live_rot.append((lr, la, _norm_ws(_line_meta(ln)[0])))
        accepted, used_rects = [], []
        for it in by_page[p_no]:
            iid, angle, src_raw = str(it.get("id", f"p{p_no:03d}")), int(it.get("angle", 90)), str(it.get("src_text", ""))
            if angle not in (90, 270) or not src_raw.strip():
                skipped_overlap.append({"id": iid, "reason": "empty_src" if not src_raw.strip() else f"unsupported_angle:{angle}"}); continue
            orig_rect = pymupdf.Rect(it["bbox"])
            if not any(apdf._same_rect(lr, orig_rect) and la == angle and lt == _norm_ws(src_raw) for lr, la, lt in live_rot):
                rejected_stale.append({"id": iid, "reason": "stale_source_mismatch"}); continue
            if it.get("dnt_map") is None and it.get("src_masked") is None:
                src_masked, dnt_map = eng.mask_dnt(src_raw); tgt_restored = str(it.get("tgt_text") or ""); tgt_masked = tgt_restored
                for k, v in sorted(dnt_map.items(), key=lambda kv: len(kv[1]), reverse=True): tgt_masked = tgt_masked.replace(v, f'<x id="{k}"/>', 1)
            else:
                dnt_map = dict(it.get("dnt_map") or {}); src_masked = str(it.get("src_masked") or src_raw)
                tgt_masked = str(it.get("tgt_masked") if it.get("tgt_masked") is not None else it.get("tgt_text", ""))
                tgt_restored = eng.restore_dnt(tgt_masked, dnt_map) if (dnt_map and "<x" in tgt_masked) else str(it.get("tgt_text") or tgt_masked)
            matched = list(it.get("matched_terms") or eng.match_terms(src_raw, target_lang=target_lang))
            qa = gqa.run_semantic_qa(src_raw, src_masked, tgt_masked, tgt_restored, dnt_map, matched, eng, target_lang=target_lang)
            if qa["status"] == "failed": rejected_qa.append({"id": iid, "blockers": qa["blockers"]}); continue
            other_lines = [r for r in all_line_rects if not apdf._same_rect(r, orig_rect)]
            if apdf._rect_hits_any(orig_rect, link_rects + other_lines + used_rects):
                skipped_overlap.append({"id": iid, "reason": "overlap_protected"}); continue
            raw_ang = (angle + pg_rot) % 360
            px, py = (2.0, 1.5) if raw_ang in (0, 180) else (1.5, 2.0)
            padded = pymupdf.Rect(orig_rect.x0 - px, orig_rect.y0 - py, orig_rect.x1 + px, orig_rect.y1 + py) & pbox
            write_rect = padded if (not padded.is_empty and not apdf._rect_hits_any(padded, link_rects + other_lines + used_rects)) else orig_rect
            fs = max(4.0, float(it.get("font_size", 10.0)))
            col = str(it.get("color", "#000000")); col = col if SAFE_HEX_RE.match(col) else "#000000"
            fw = "font-weight:bold;" if bool(it.get("bold", False)) else ""
            block_html = f"<div style='font-size:{fs:.1f}pt;line-height:1.1;color:{col};font-family:sans-serif;margin:0;padding:0;white-space:nowrap;{fw}'>{html.escape(tgt_restored)}</div>"
            trial_doc.new_page(width=pbox.width, height=pbox.height)
            spare_h, scale = trial_doc[-1].insert_htmlbox(write_rect, block_html, rotate=raw_ang, scale_low=0.0)
            trial_doc.delete_page(-1)
            if spare_h >= 0 and scale >= apdf.MIN_FONT_SCALE and fs * scale >= apdf.MIN_READABLE_PT:
                accepted.append((orig_rect, write_rect, block_html, raw_ang)); used_rects.append(write_rect)
            else: skipped_overflow.append({"id": iid, "spare": round(spare_h, 2), "scale": round(scale, 2)})

        if accepted:
            pre_red = [(pymupdf.Rect(an.rect), dict(an.colors or {}), dict(an.info or {})) for an in list(page.annots() or []) if an.type and an.type[0] == pymupdf.PDF_ANNOT_REDACT]
            pre_redact_counts[p_no] = len(pre_red)
            for an in list(page.annots() or []):
                if an.type and an.type[0] == pymupdf.PDF_ANNOT_REDACT: page.delete_annot(an)
            for orig_rect, _wr, _bh, _ra in accepted: page.add_redact_annot(orig_rect, fill=False)
            page.apply_redactions(images=0, graphics=0)
            for r_pre, cols, inf in pre_red:
                na = page.add_redact_annot(r_pre, fill=tuple(cols["fill"]) if cols.get("fill") else False)
                if cols.get("stroke"): na.set_colors(stroke=tuple(cols["stroke"]))
                if (ic := {k: v for k, v in inf.items() if k in ("title", "content", "subject") and v}): na.set_info(ic)
            for _or, write_rect, block_html, raw_ang in accepted:
                page.insert_htmlbox(write_rect, block_html, rotate=raw_ang, scale_low=0.0); applied += 1

    trial_doc.close(); out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_pdf = out_p.parent / f".{out_p.name}.tmp.{os.getpid()}.pdf"
    try:
        doc.subset_fonts(); doc.save(str(tmp_pdf), garbage=3, deflate=True); doc.close()
        with pymupdf.open(str(tmp_pdf)) as chk:
            after_pages, after_toc, after_links = len(chk), len(chk.get_toc(simple=False)), sum(len(chk[i].get_links()) for i in range(len(chk)))
            if after_pages != orig_pages: raise RuntimeError(f"旋转标注回填后页数不一致：原 {orig_pages}，后 {after_pages}")
            if orig_links_cnt and after_links < orig_links_cnt: raise RuntimeError(f"旋转标注回填后链接丢失：原 {orig_links_cnt}，后 {after_links}")
            if len(orig_toc) and after_toc < len(orig_toc): raise RuntimeError(f"旋转标注回填后书签丢失：原 {len(orig_toc)}，后 {after_toc}")
            for p_no, cnt in pre_redact_counts.items():
                pgc = chk[p_no - 1]
                if (got := sum(1 for a in (pgc.annots() or []) if a.type and a.type[0] == pymupdf.PDF_ANNOT_REDACT)) < cnt:
                    raise RuntimeError(f"旋转标注回填后第 {p_no} 页原有涂黑批注丢失：原 {cnt}，后 {got}")
        os.replace(tmp_pdf, out_p)
    except Exception: tmp_pdf.unlink(missing_ok=True); raise
    return {"out": str(out_p), "pages_total": after_pages, "applied": applied, "rejected_qa": rejected_qa, "rejected_stale": rejected_stale, "skipped_overlap": skipped_overlap,
            "skipped_overflow": skipped_overflow, "links_before": orig_links_cnt, "links_after": after_links, "toc_before": len(orig_toc), "toc_after": after_toc, "size_bytes": out_p.stat().st_size}
def main() -> int:
    ap = argparse.ArgumentParser(description="90°/270° 旋转 CAD 矢量标注后置提取与透明原位回填")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for cname, flags in (("extract-rotated", (("pdf", {}), ("--out", {"required": True}), ("--packs", {"default": ""}), ("--target-lang", {"default": "zh"}), ("--pages", {"default": "all"}), ("--extra-terms", {"default": "{}"}))),
                         ("apply-rotated", (("pdf", {}), ("--items", {"required": True}), ("--out", {"required": True}), ("--packs", {"default": ""}), ("--target-lang", {"default": "zh"}), ("--extra-terms", {"default": "{}"})))):
        sp = sub.add_parser(cname)
        for f, kw in flags: sp.add_argument(f, **kw)
    a = ap.parse_args(); eng = gqa.GlossaryEngine([Path(p) for p in a.packs.split(",") if p.strip()], extra_terms=json.loads(a.extra_terms))
    if a.cmd == "extract-rotated":
        sel = None
        if a.pages and a.pages.strip().lower() != "all":
            with apdf._require_pymupdf().open(a.pdf) as d: sel = apdf._parse_page_spec(a.pages, len(d))
        res = extract_rotated_cad_items(Path(a.pdf), eng, target_lang=a.target_lang, pages=sel)
        mf.atomic_write_text(Path(a.out), json.dumps(res, ensure_ascii=False, indent=2), protected_paths=[Path(a.pdf)])
        print(json.dumps({"out": a.out, "count": len(res)}, ensure_ascii=False, indent=2))
    else:
        items = json.loads(Path(a.items).read_text(encoding="utf-8"))
        print(json.dumps(apply_rotated_cad_translations(Path(a.pdf), items, Path(a.out), eng, target_lang=a.target_lang), ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__": sys.exit(main())
