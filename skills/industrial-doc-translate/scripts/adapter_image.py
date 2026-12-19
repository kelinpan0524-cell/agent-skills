#!/usr/bin/env python3
"""
工业图片多模式安全翻译适配器（严控零件轮廓、尺寸公差与锁定编码）：
  - extract: 本机 RapidOCR / 云端 --ocr-json 建单，直径符归一、锁定区分类、OpenCV 压轮廓检测；
  - render-three-piece: 工程图三件套（SHA-256 零改动原图 + 避让尺寸区编号标注图 + 双语图例 HTML/PNG）；
  - render-inplace: 白底纯色安全区原位替字（RTL 走 Chrome 贴回，写后断言锁定区与 Mask 外 Diff=0）；
  - render-poster: 模式 B 宣传图美化重排（原图保留 + HTML/CSS/SVG + JS 防溢出 + Chrome 2× PNG）。
"""
from __future__ import annotations

import argparse, base64, html, json, math, mimetypes, re, shutil, subprocess, sys, tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import glossary_qa as gqa  # noqa: E402
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402

BBOX_LOC_RE = re.compile(r"\[(\d+),(\d+),(\d+),(\d+)\]$")
RTL_RE = re.compile(r"[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")
LTR_SPAN_RE = re.compile(r"(?<![A-Za-z0-9\u0590-\u08FF])[+≥≤≧≦±<>Ø∅ΦφøA-Za-z0-9](?:[A-Za-z0-9≥≤≧≦±<>Ø∅Φφø°℃μµ×·/\-+~%().,:\s]*[A-Za-z0-9°℃%)])?")
NON_LATIN_RE = re.compile(r"[\u4e00-\u9fff\u0600-\u06FF\u0400-\u04FF]")
DIM_TOKEN_RE = re.compile(
    r"(?:±|\+/-|[≥≤<>]|[×xX*]|Ø|R|C|M|Ra|Rz|HRC|HBW|HV|°C|°|mm|μm|um|cm|m|kN|N·m|Nm|N|MPa|GPa|kg|g|h|hrs?|%|rpm|"
    r"[A-HJ-NP-Z]{1,2}\d{1,2}|\d+(?:\.\d+)?|[+\-/():,.~])", re.IGNORECASE,
)
PURE_CODE_RE = re.compile(r"^(?:(?:P/?N|NO\.?|CODE|MODEL|LOT|S/?N|DRW|ITEM)[:#\s]*)?[A-Z0-9][A-Z0-9\-_./ ]{1,}$")
FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/arial.ttf",
)

def normalize_diameter(text: str) -> str:
    return re.sub(r"ø(?=\s*[\d.])", "Ø", re.sub(r"[∅Φφ]", "Ø", text))

def is_rtl_text(text: str, target_lang: str = "") -> bool:
    return bool(RTL_RE.search(text)) or target_lang.lower().split("-")[0] in {"ar", "he", "fa", "ur"}

def _fmt_html_text(text: str, rtl: bool) -> str:
    if not rtl: return html.escape(text)
    out, pos = [], 0
    for m in LTR_SPAN_RE.finditer(text):
        raw = m.group(0); lstrip = raw.lstrip(); seg = lstrip.rstrip()
        while seg.endswith(")") and seg.count(")") > seg.count("("): seg = seg[:-1].rstrip()
        if not seg or not re.search(r"[0-9≥≤≧≦±Ø∅Φφ°℃×·]|[A-Za-z]{2,}", seg): continue
        st = m.start() + len(raw) - len(lstrip); ed = st + len(seg)
        if st > pos: out.append(html.escape(text[pos:st]))
        out.append(f'<bdi dir="ltr">{html.escape(seg)}</bdi>'); pos = ed
    if pos < len(text): out.append(html.escape(text[pos:]))
    return "".join(out) or html.escape(text)

def is_locked_dimension_or_code(text: str, engine: gqa.GlossaryEngine) -> bool:
    s = normalize_diameter(text).strip()
    if not s: return True
    if NON_LATIN_RE.search(s): return False
    rem = s
    for _rid, pat in engine.dnt_rules: rem = pat.sub(" ", rem)
    if not DIM_TOKEN_RE.sub(" ", rem).strip() or re.fullmatch(r"[A-Z](?:-[A-Z])?", s): return True
    return bool(PURE_CODE_RE.match(s) and re.search(r"\d", s) and not re.search(r"[a-z]{3,}", s))

def _intersects(a: list[int], b: list[int], pad: int = 0) -> bool:
    return not (a[2] <= b[0] - pad or a[0] >= b[2] + pad or a[3] <= b[1] - pad or a[1] >= b[3] + pad)

def _apply_tpl(name: str, mapping: dict[str, str]) -> str:
    txt = (SKILL_DIR / "templates" / name).read_text(encoding="utf-8")
    for k, v in mapping.items(): txt = txt.replace(k, v)
    return txt

def _find_font(size: int):
    from PIL import ImageFont  # type: ignore
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            try: return ImageFont.truetype(p, size)
            except OSError: pass
    return ImageFont.load_default()

def _analyze_box_bg(img_rgb, bbox: list[int]) -> dict:
    import cv2, numpy as np  # type: ignore
    h, w = img_rgb.shape[:2]
    x1, y1 = max(0, int(bbox[0])), max(0, int(bbox[1]))
    x2, y2 = min(w, max(x1 + 1, int(bbox[2]))), min(h, max(y1 + 1, int(bbox[3])))
    bw, bh = x2 - x1, y2 - y1
    ox1, oy1, ox2, oy2 = max(0, x1 - 4), max(0, y1 - 4), min(w, x2 + 4), min(h, y2 + 4)
    rmask = np.ones((oy2 - oy1, ox2 - ox1), dtype=bool)
    rmask[max(0, y1 - 1 - oy1):min(oy2 - oy1, y2 + 1 - oy1), max(0, x1 - 1 - ox1):min(ox2 - ox1, x2 + 1 - ox1)] = False
    ring_px = img_rgb[oy1:oy2, ox1:ox2][rmask]
    ring_px = ring_px if len(ring_px) else img_rgb[y1:y2, x1:x2].reshape(-1, 3)
    bg_med = np.median(ring_px, axis=0)
    bg_std = float(np.mean(np.std(ring_px.astype(np.float32), axis=0)))
    pierce = float(np.mean(np.linalg.norm(ring_px.astype(np.float32) - bg_med.astype(np.float32), axis=1) > 35.0))
    rx1, ry1, rx2, ry2 = max(0, x1 - 6), max(0, y1 - 6), min(w, x2 + 6), min(h, y2 + 6)
    edges = cv2.Canny(cv2.cvtColor(img_rgb[ry1:ry2, rx1:rx2], cv2.COLOR_RGB2GRAY), 60, 160)
    lines = cv2.HoughLinesP(edges, 1, math.pi / 180, 18, minLineLength=max(18, int(min(bw, bh) * 0.65)), maxLineGap=4)
    diag_hits = span_hits = 0
    if lines is not None:
        for lx1, ly1, lx2, ly2 in lines.reshape(-1, 4):
            ax1, ay1, ax2, ay2 = int(lx1) + rx1, int(ly1) + ry1, int(lx2) + rx1, int(ly2) + ry1
            ang, length = abs(math.degrees(math.atan2(ay2 - ay1, ax2 - ax1))) % 180, math.hypot(ax2 - ax1, ay2 - ay1)
            mx, my = (ax1 + ax2) / 2, (ay1 + ay2) / 2
            crosses = any(not (x1 - 2 <= px <= x2 + 2 and y1 - 2 <= py <= y2 + 2) for px, py in ((ax1, ay1), (ax2, ay2)))
            if (x1 - 2 <= mx <= x2 + 2) and (y1 - 2 <= my <= y2 + 2) and (crosses or pierce >= 0.025 or bg_std >= 8.0):
                diag_hits += int((12 <= ang <= 78 or 102 <= ang <= 168) and length >= max(18, int(min(bw, bh) * 0.65)))
                span_hits += int((y1 + bh * 0.2 <= my <= y2 - bh * 0.2) and length >= max(24, bw * 0.85))
    return {"overlap_danger": bool(diag_hits or span_hits or pierce >= 0.08 or bg_std >= 22.0), "bg_std": round(bg_std, 2),
            "pierce_ratio": round(pierce, 3), "diag_hits": diag_hits, "bg_color": [int(round(c)) for c in bg_med.tolist()]}

def _run_ocr(image_path: Path, ocr_mode: str, ocr_json: Path | None) -> list[dict]:
    if ocr_mode == "json" or (ocr_mode == "auto" and ocr_json is not None):
        if ocr_json is None or not ocr_json.exists():
            raise RuntimeError("使用 --ocr json 时必须提供有效的 --ocr-json 文件。")
        raw = json.loads(ocr_json.read_text(encoding="utf-8"))
        out = []
        for e in (raw if isinstance(raw, list) else raw.get("boxes", raw.get("items", []))):
            txt, quad, bbox = str(e.get("text", e.get("txt", ""))).strip(), e.get("quad") or e.get("points"), e.get("bbox")
            if not bbox and quad:
                bbox = [min(p[0] for p in quad), min(p[1] for p in quad), max(p[0] for p in quad), max(p[1] for p in quad)]
            if txt and bbox and len(bbox) == 4:
                out.append({"text": txt, "bbox": [int(round(v)) for v in bbox], "quad": quad,
                            "score": float(e.get("score", 1.0)), "overlap_danger_hint": bool(e.get("overlap_danger", False))})
        return out
    try:
        from rapidocr import RapidOCR  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 rapidocr，请改用 --ocr json --ocr-json <VLM坐标文件> 或在本机 .venv 运行。") from exc
    res = RapidOCR(params={"Global.log_level": "error"})(str(image_path))
    boxes, txts, scores = getattr(res, "boxes", None), getattr(res, "txts", None), getattr(res, "scores", None)
    if boxes is None or txts is None: return []
    out = []
    for i, (qa, txt) in enumerate(zip(boxes, txts)):
        t = str(txt).strip()
        if not t: continue
        quad = [[int(round(float(p[0]))), int(round(float(p[1])))] for p in qa]
        out.append({"text": t, "bbox": [min(p[0] for p in quad), min(p[1] for p in quad), max(p[0] for p in quad), max(p[1] for p in quad)],
                    "quad": quad, "score": round(float(scores[i]) if scores is not None and i < len(scores) else 1.0, 4), "overlap_danger_hint": False})
    return out

def extract_image(image_path: Path, db_path: Path, pack_paths: list[Path], target_lang: str = "en",
                  extra_terms: dict[str, str] | None = None, ocr_mode: str = "auto", ocr_json: Path | None = None) -> dict:
    extra_terms = extra_terms or {}
    engine, fhash = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms), pr.sha256_file(image_path)
    raw_boxes, img_rgb, img_size = _run_ocr(image_path, ocr_mode, ocr_json), None, [0, 0]
    try:
        import numpy as np  # type: ignore
        from PIL import Image  # type: ignore
        with Image.open(image_path) as im: rgb = im.convert("RGB"); img_size, img_rgb = list(rgb.size), np.array(rgb)
    except ImportError: pass
    avg_h = max(14.0, sum(max(1, b["bbox"][3] - b["bbox"][1]) for b in raw_boxes) / max(1, len(raw_boxes)))
    raw_boxes.sort(key=lambda b: (int(b["bbox"][1] / max(10.0, avg_h * 0.55)), b["bbox"][0]))
    conn, ts, box_meta = mf.open_db(db_path, init=True), mf.now_iso(), {}
    stats = {"extracted": 0, "translatable": 0, "locked": 0, "overlap_danger": 0, "size_px": img_size}
    for idx, b in enumerate(raw_boxes, 1):
        norm_text, (x1, y1, x2, y2) = normalize_diameter(b["text"]), b["bbox"]
        if img_size[0] > 0:
            x1, y1 = max(0, min(img_size[0] - 1, x1)), max(0, min(img_size[1] - 1, y1))
            x2, y2 = max(x1 + 1, min(img_size[0], x2)), max(y1 + 1, min(img_size[1], y2))
        bbox = [x1, y1, x2, y2]
        bg = {"overlap_danger": b["overlap_danger_hint"], "bg_std": 0.0, "pierce_ratio": 0.0, "diag_hits": 0, "bg_color": [255, 255, 255]}
        if img_rgb is not None:
            try: bg = _analyze_box_bg(img_rgb, bbox); bg["overlap_danger"] = bool(bg["overlap_danger"] or b["overlap_danger_hint"])
            except ImportError: pass
        locked = is_locked_dimension_or_code(norm_text, engine)
        trans, reason = (0, "locked_dimension_or_code") if locked else (1, "")
        role = "locked_dimension_or_code" if locked else ("image_overlap_danger" if bg["overlap_danger"] else "image_clean_text")
        locator, item_id = f"{image_path.name}#b{idx:03d}[{x1},{y1},{x2},{y2}]", f"{image_path.name}#b{idx:03d}"
        src_masked, dnt_map = engine.mask_dnt(norm_text) if trans else (norm_text, {})
        matched, ckey = (engine.match_terms(norm_text) if trans else []), mf.make_cache_key(norm_text, target_lang, "image_callout", role, engine.version_tag)
        conn.execute(
            "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
            "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,status,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(item_id) DO UPDATE SET locator=excluded.locator,column_role=excluded.column_role,src_text=excluded.src_text,"
            "src_masked=excluded.src_masked,dnt_map_json=excluded.dnt_map_json,matched_terms_json=excluded.matched_terms_json,"
            "translatable=excluded.translatable,preserve_reason=excluded.preserve_reason,cache_key=excluded.cache_key,"
            "status=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN 'done' ELSE excluded.status END,updated_at=excluded.updated_at",
            (item_id, str(image_path), fhash, locator, "image_callout", role, norm_text, src_masked,
             json.dumps(dnt_map, ensure_ascii=False), json.dumps(matched, ensure_ascii=False), trans, reason, ckey, "pending" if trans else "preserved", ts),
        )
        box_meta[item_id] = {"idx": idx, "bbox": bbox, "quad": b.get("quad"), "score": b.get("score", 1.0), "locked": locked, **bg}
        stats["extracted"] += 1; stats["locked" if locked else "translatable"] += 1; stats["overlap_danger"] += int(bool(bg["overlap_danger"]))
    mf.set_meta(conn, {"source_file": str(image_path), "source_sha256": fhash, "source_kind": "image", "target_lang": target_lang,
                       "glossary_version": engine.version_tag, "pack_paths": ",".join(str(p) for p in pack_paths),
                       "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False), "image_boxes_json": json.dumps(box_meta, ensure_ascii=False)})
    conn.close(); return stats

def _load_image_items(db_path: Path, image_path: Path) -> tuple[dict, list[dict]]:
    conn = mf.open_db(db_path); meta, rows = mf.get_meta(conn), conn.execute("SELECT * FROM items ORDER BY rowid").fetchall(); conn.close()
    if meta.get("source_sha256") and meta["source_sha256"] != pr.sha256_file(image_path):
        raise RuntimeError("输入图片 SHA-256 与建单时不一致，拒绝渲染以防坐标错位！")
    bmeta, items = json.loads(meta.get("image_boxes_json", "{}")), []
    for r in rows:
        info = dict(bmeta.get(r["item_id"], {}))
        if "bbox" not in info:
            m = BBOX_LOC_RE.search(r["locator"]); info["bbox"] = [int(m.group(i)) for i in range(1, 5)] if m else [0, 0, 1, 1]
        items.append({**dict(r), **info})
    return meta, items

def _chrome_screenshot(html_path: Path, png_path: Path, width: int, height: int, scale: int = 2) -> bool:
    chrome = pr.find_chrome()
    if not chrome: return False
    res = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                          f"--force-device-scale-factor={scale}", f"--window-size={width},{height}",
                          "--virtual-time-budget=2500", f"--screenshot={png_path}", html_path.resolve().as_uri()],
                         capture_output=True, text=True, timeout=45)
    return res.returncode == 0 and png_path.exists() and png_path.stat().st_size > 0

def _write_legend_html(out_html: Path, title: str, target_lang: str, entries: list[dict], locked_items: list[dict]) -> None:
    trs = []
    for e in entries:
        tgt = e.get("tgt_text") or "[" + e.get("status", "pending") + "]"
        rtl = is_rtl_text(tgt, target_lang)
        tag = e.get("legend_note") or ("overlap_danger" if e.get("overlap_danger") else e.get("status", ""))
        trs.append(f"<tr><td class='num'><span class='pill'>{e['badge_no']}</span></td><td class='loc'>{html.escape(e['locator'])}</td>"
                   f"<td>{html.escape(e['src_text'])}</td><td class='tgt{' rtl' if rtl else ''}'>{_fmt_html_text(tgt, rtl)}</td>"
                   f"<td class='st'>{html.escape(tag)}</td></tr>")
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(_apply_tpl("legend.html", {
        "{{TITLE}}": html.escape(title),
        "{{META}}": html.escape(f"目标语种：{target_lang} | 对照条目：{len(entries)} | 锁定尺寸/编码区：{len(locked_items)}"),
        "{{ROWS}}": "".join(trs),
        "{{LOCK_CHIPS}}": " ".join(f"<span class='chip'>{html.escape(x['src_text'])}</span>" for x in locked_items) or "无",
    }), encoding="utf-8")

def render_three_piece(image_path: Path, db_path: Path, out_dir: Path) -> dict:
    meta, items = _load_image_items(db_path, image_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    orig_copy = out_dir / f"01_original_untouched{image_path.suffix.lower() or '.png'}"
    shutil.copy2(image_path, orig_copy)
    orig_sha, copy_sha = pr.sha256_file(image_path), pr.sha256_file(orig_copy)
    assert orig_sha == copy_sha, f"原图拷贝 SHA-256 校验失败: {orig_sha} != {copy_sha}"
    trans, locked = [it for it in items if int(it["translatable"]) == 1], [it for it in items if int(it["translatable"]) == 0]
    for i, it in enumerate(trans, 1):
        it["badge_no"] = i
    legend_html, legend_png = out_dir / "03_bilingual_legend.html", out_dir / "03_bilingual_legend.png"
    _write_legend_html(legend_html, f"工程图双语对照图例 — {image_path.name}", meta.get("target_lang", "en"), trans, locked)
    legend_png_ok = _chrome_screenshot(legend_html, legend_png, 980, max(320, min(2600, 190 + len(trans) * 44 + (len(locked) // 5) * 28)), 2)

    annot_png, overlaps_locked = out_dir / "02_annotated_numbered.png", 0
    if pr.probe_env()["python_libs"].get("PIL"):
        from PIL import Image, ImageDraw  # type: ignore
        with Image.open(image_path) as src_im:
            base = src_im.convert("RGBA")
        w, h, lrects = *base.size, [it["bbox"] for it in locked]
        placed, placements, bh, gutter = [], [], max(22, min(28, int(min(w, h) * 0.036))), False
        for it in trans:
            x1, y1, x2, y2 = it["bbox"]; bw, best, leader = max(bh, 14 + len(str(it["badge_no"])) * 9), None, False
            for d in (6, 18, 34, 54):
                for c in ([x1 - bw - d, y1 - 2, x1 - d, y1 - 2 + bh], [x2 + d, y1 - 2, x2 + d + bw, y1 - 2 + bh],
                          [x1, y1 - bh - d, x1 + bw, y1 - d], [x2 - bw, y1 - bh - d, x2, y1 - d],
                          [x1, y2 + d, x1 + bw, y2 + d + bh], [x2 - bw, y2 + d, x2, y2 + d + bh]):
                    if c[0] >= 2 and c[1] >= 2 and c[2] <= w - 2 and c[3] <= h - 2 \
                       and not any(_intersects(c, lr, 5) for lr in lrects) and not any(_intersects(c, pb, 3) for pb in placed):
                        best, leader = c, (d > 6); break
                if best: break
            if best is None:
                gutter, gy = True, 12 + (it["badge_no"] - 1) * (bh + 8)
                best, leader = [w + 14, gy, w + 14 + bw, gy + bh], True
            placed.append(best); placements.append((it, best, leader))
        canvas = Image.new("RGBA", (w + 64 if gutter else w, max(h, (placed[-1][3] + 16) if (gutter and placed) else h)), (248, 250, 252, 255))
        canvas.paste(base, (0, 0)); draw, font = ImageDraw.Draw(canvas, "RGBA"), _find_font(max(13, bh - 9))
        for it, br, leader in placements:
            bx1, by1, bx2, by2 = it["bbox"]
            if not any(_intersects([bx1, by1, bx2, by2], lr, 1) for lr in lrects):
                draw.rectangle([bx1 - 2, by1 - 2, bx2 + 2, by2 + 2], outline=(200, 16, 46, 210), width=2)
            if leader:
                pc = ((br[0] + br[2]) // 2, (br[1] + br[3]) // 2)
                draw.line([pc, (min(max(pc[0], bx1), bx2), min(max(pc[1], by1), by2))], fill=(200, 16, 46, 220), width=2)
            draw.rounded_rectangle([br[0] - 2, br[1] - 2, br[2] + 2, br[3] + 2], radius=bh // 2, fill=(255, 255, 255, 240))
            draw.rounded_rectangle(br, radius=bh // 2, fill=(200, 16, 46, 255))
            txt = str(it["badge_no"]); tb = draw.textbbox((0, 0), txt, font=font)
            draw.text((br[0] + (br[2] - br[0] - tb[2] + tb[0]) // 2 - tb[0], br[1] + (br[3] - br[1] - tb[3] + tb[1]) // 2 - tb[1]),
                      txt, fill=(255, 255, 255, 255), font=font)
            overlaps_locked += int(any(_intersects(br, lr, 0) for lr in lrects))
        assert overlaps_locked == 0, f"编号气泡覆盖了 {overlaps_locked} 处锁定尺寸区！"
        canvas.convert("RGB").save(annot_png)
    return {"original_untouched": str(orig_copy), "original_sha256": orig_sha, "sha256_verified": orig_sha == copy_sha,
            "annotated_png": str(annot_png) if annot_png.exists() else None, "legend_html": str(legend_html),
            "legend_png": str(legend_png) if legend_png_ok else None, "numbered_items": len(trans),
            "locked_zones_avoided": len(locked), "badge_overlaps_locked": overlaps_locked}

def _render_rtl_patch(text: str, w: int, h: int, bg_rgb: list[int], fg_rgb: tuple[int, int, int]):
    from PIL import Image  # type: ignore
    with tempfile.TemporaryDirectory(prefix="rtl_patch_") as td:
        hp, pp = Path(td) / "s.html", Path(td) / "s.png"
        hp.write_text(_apply_tpl("rtl_patch.html", {
            "{{W}}": str(w), "{{H}}": str(h), "{{FS}}": str(max(10, int(h * 0.66))),
            "{{MAX_W}}": str(max(6, w - 4)), "{{MAX_H}}": str(max(6, h - 2)),
            "{{BG}}": f"rgb({bg_rgb[0]},{bg_rgb[1]},{bg_rgb[2]})",
            "{{FG}}": f"rgb({fg_rgb[0]},{fg_rgb[1]},{fg_rgb[2]})", "{{TEXT}}": _fmt_html_text(text, True),
        }), encoding="utf-8")
        if not _chrome_screenshot(hp, pp, max(16, w), max(16, h), 1): return None
        with Image.open(pp) as im: return im.convert("RGB").crop((0, 0, w, h))

def _fit_pillow_text(draw, text: str, max_w: int, max_h: int):
    for fs in range(max(10, min(42, int(max_h * 0.78))), 8, -1):
        font = _find_font(fs); tb = draw.textbbox((0, 0), text, font=font)
        if (tb[2] - tb[0]) <= max_w and (tb[3] - tb[1]) <= max_h: return font, [text]
    if max_h >= 24 and (" " in text or len(text) >= 6):
        mid = len(text) // 2; sp = text.rfind(" ", 0, mid + 3); sp = sp if sp > 0 else text.find(" ", mid)
        lines = [text[:sp].strip(), text[sp:].strip()] if sp > 0 else [text[:mid], text[mid:]]
        for fs in range(max(9, int(max_h * 0.44)), 8, -1):
            font = _find_font(fs); ws = [draw.textbbox((0, 0), ln, font=font) for ln in lines]
            if max(b[2] - b[0] for b in ws) <= max_w and sum(b[3] - b[1] for b in ws) + 2 <= max_h: return font, lines
    return None

def render_inplace(image_path: Path, db_path: Path, out_path: Path, legend_out: Path | None = None) -> dict:
    import numpy as np  # type: ignore
    from PIL import Image, ImageDraw  # type: ignore
    meta, items = _load_image_items(db_path, image_path)
    target_lang = meta.get("target_lang", "en")
    with Image.open(image_path) as im: orig_img = im.convert("RGB")
    orig_arr, out_img = np.array(orig_img), orig_img.copy()
    draw, (h, w) = ImageDraw.Draw(out_img), orig_arr.shape[:2]
    locked = [it for it in items if int(it["translatable"]) == 0]
    lrects, mask, used, replaced, deferred = [it["bbox"] for it in locked], np.zeros((h, w), dtype=bool), [], [], []
    for it in items:
        if int(it["translatable"]) == 0: continue
        x1, y1, x2, y2 = [max(0, min(lim, int(v))) for v, lim in zip(it["bbox"], (w, h, w, h))]
        tgt, live = (it.get("tgt_text") or "").strip(), _analyze_box_bg(orig_arr, [x1, y1, x2, y2])
        reason = (
            "untranslated" if (it["status"] not in ("done", "needs_review") or not tgt) else
            "overlap_danger_preserved" if (it.get("overlap_danger") or live["overlap_danger"]) else
            f"bg_variance_high({live['bg_std']})" if live["bg_std"] > 18.0 else
            "touches_locked_zone" if any(_intersects([x1, y1, x2, y2], lr, 2) for lr in lrects) else
            "touches_other_mask" if any(_intersects([x1, y1, x2, y2], ur, 1) for ur in used) else ""
        )
        if reason: deferred.append({**it, "legend_note": reason}); continue
        bg_rgb, bw, bh = live["bg_color"], x2 - x1, y2 - y1
        fg_rgb = (18, 22, 28) if sum(bg_rgb) > 380 else (245, 247, 250)
        if is_rtl_text(tgt, target_lang):
            patch = _render_rtl_patch(tgt, bw, bh, bg_rgb, fg_rgb)
            if patch is None: deferred.append({**it, "legend_note": "rtl_chrome_unavailable"}); continue
            out_img.paste(patch, (x1, y1))
        else:
            fitted = _fit_pillow_text(draw, tgt, max(4, bw - 4), max(4, bh - 2))
            if fitted is None: deferred.append({**it, "legend_note": "text_overflow_deferred"}); continue
            font, lines = fitted; draw.rectangle([x1, y1, x2 - 1, y2 - 1], fill=tuple(bg_rgb))
            lbs = [draw.textbbox((0, 0), ln, font=font) for ln in lines]
            cy = y1 + max(0, (bh - (sum(b[3] - b[1] for b in lbs) + max(0, len(lines) - 1) * 2)) // 2)
            for ln, lb in zip(lines, lbs):
                draw.text((x1 + 2 - lb[0], cy - lb[1]), ln, fill=fg_rgb, font=font); cy += (lb[3] - lb[1]) + 2
        mask[y1:y2, x1:x2] = True; used.append([x1, y1, x2, y2]); replaced.append(it["item_id"])

    out_arr = np.array(out_img)
    out_diff = int(np.max(np.abs(out_arr[~mask].astype(np.int16) - orig_arr[~mask].astype(np.int16)))) if np.any(~mask) else 0
    assert out_diff == 0, f"Mask 外部区域像素发生未授权修改！max_diff={out_diff}"
    lock_diff = max((int(np.max(np.abs(out_arr[max(0, b[1]):min(h, b[3]), max(0, b[0]):min(w, b[2])].astype(np.int16)
                     - orig_arr[max(0, b[1]):min(h, b[3]), max(0, b[0]):min(w, b[2])].astype(np.int16))))
                     for b in lrects if min(w, b[2]) > max(0, b[0]) and min(h, b[3]) > max(0, b[1])), default=0)
    assert lock_diff == 0, f"锁定尺寸/编码区像素被改动！locked_max_diff={lock_diff}"
    out_path.parent.mkdir(parents=True, exist_ok=True); out_img.save(out_path)
    sup_path = legend_out or (out_path.parent / f"{out_path.stem}_supplement_legend.html")
    if deferred or legend_out is not None:
        for i, d_it in enumerate(deferred, 1): d_it["badge_no"] = i
        _write_legend_html(sup_path, f"原位替字外置补充图例 — {image_path.name}", target_lang, deferred, locked)
    return {"out": str(out_path), "replaced_count": len(replaced), "deferred_to_legend_count": len(deferred),
            "locked_zones_verified": len(lrects), "outside_mask_max_diff": out_diff, "locked_max_diff": lock_diff,
            "supplement_legend": str(sup_path) if sup_path.exists() else None}

def render_poster(image_path: Path, db_path: Path, out_path: Path, theme: str = "slate") -> dict:
    meta, items = _load_image_items(db_path, image_path)
    target_lang = meta.get("target_lang", "en")
    mime = mimetypes.guess_type(str(image_path))[0] or "image/png"
    data_uri = f"data:{mime};base64,{base64.b64encode(image_path.read_bytes()).decode('ascii')}"
    trans, locked = [i for i in items if int(i["translatable"]) == 1], [i for i in items if int(i["translatable"]) == 0]
    hero_t = (trans[0].get("tgt_text") or trans[0]["src_text"]) if trans else image_path.stem
    hero_s = (trans[1].get("tgt_text") or trans[1]["src_text"]) if len(trans) > 1 else ""
    pts = [f"<div class='point-card{' rtl' if is_rtl_text(v, target_lang) else ''}'>"
           f"<div class='point-tgt'>{_fmt_html_text(v, is_rtl_text(v, target_lang))}</div>"
           f"<div class='point-src'>{html.escape(i['src_text'])}</div></div>"
           for i in trans[2:8] for v in [i.get("tgt_text") or i["src_text"]]]
    specs = [f"<tr><td>#{n:02d}</td><td>{html.escape(i['src_text'])}</td><td{' class=rtl' if is_rtl_text(v, target_lang) else ''}>{_fmt_html_text(v, is_rtl_text(v, target_lang))}</td></tr>"
             for n, i in enumerate(locked + trans[8:], 1)
             for v in [i.get("tgt_text") if (int(i["translatable"]) == 1 and i.get("tgt_text")) else i["src_text"]]]
    out_path.parent.mkdir(parents=True, exist_ok=True); html_out = out_path.with_suffix(".html")
    hrtl = is_rtl_text(hero_t + hero_s, target_lang)
    html_out.write_text(_apply_tpl("poster.html", {
        "{{HTML_LANG}}": html.escape(target_lang), "{{THEME}}": html.escape(theme), "{{TITLE}}": html.escape(hero_t),
        "{{BADGE_LABEL}}": "INDUSTRIAL PRODUCT SHEET", "{{META_RIGHT}}": html.escape(f"{image_path.name} | {target_lang.upper()}"),
        "{{RTL_CLASS}}": "rtl" if hrtl else "", "{{HERO_TITLE}}": _fmt_html_text(hero_t, hrtl),
        "{{HERO_SUB}}": _fmt_html_text(hero_s, hrtl), "{{IMG_DATA_URI}}": data_uri, "{{POINTS_HTML}}": "".join(pts),
        "{{SPECS_ROWS}}": "".join(specs) or "<tr><td>-</td><td>No locked specs</td><td>All callouts rendered above</td></tr>",
        "{{FOOTER_LEFT}}": html.escape(f"Glossary: {meta.get('glossary_version', 'none')}"),
        "{{FOOTER_RIGHT}}": html.escape(f"Coverage: {len(items)}/{len(items)} items preserved"),
    }), encoding="utf-8")
    est_h = max(860, min(2200, 680 + ((len(pts) + 1) // 2) * 115 + len(specs) * 44))
    png_ok = _chrome_screenshot(html_out, out_path, 1200, est_h, 2)
    return {"out": str(out_path) if png_ok else None, "html": str(html_out), "chrome_rendered_2x": png_ok,
            "items_total": len(items), "items_rendered": len(items)}

def main() -> int:
    ap = argparse.ArgumentParser(description="工业图片多模式安全翻译适配器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, opts in (
        ("extract", [("image", {}), ("--db", {"required": True}), ("--packs", {"default": ""}), ("--target-lang", {"default": "en"}),
                     ("--extra-terms", {"default": "{}"}), ("--ocr", {"choices": ["auto", "rapidocr", "json"], "default": "auto"}), ("--ocr-json", {})]),
        ("render-three-piece", [("image", {}), ("--db", {"required": True}), ("--out-dir", {"required": True})]),
        ("render-inplace", [("image", {}), ("--db", {"required": True}), ("--out", {"required": True}), ("--legend-out", {})]),
        ("render-poster", [("image", {}), ("--db", {"required": True}), ("--out", {"required": True}), ("--theme", {"choices": ["slate", "mono", "industrial-red"], "default": "slate"})]),
    ):
        p = sub.add_parser(name)
        for flag, kw in opts: p.add_argument(flag, **kw)
    a = ap.parse_args()
    res = (
        extract_image(Path(a.image), Path(a.db), [Path(p) for p in a.packs.split(",") if p.strip()],
                      a.target_lang, json.loads(a.extra_terms), a.ocr, Path(a.ocr_json) if a.ocr_json else None) if a.cmd == "extract" else
        render_three_piece(Path(a.image), Path(a.db), Path(a.out_dir)) if a.cmd == "render-three-piece" else
        render_inplace(Path(a.image), Path(a.db), Path(a.out), Path(a.legend_out) if a.legend_out else None) if a.cmd == "render-inplace" else
        render_poster(Path(a.image), Path(a.db), Path(a.out), theme=a.theme)
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(main())
