#!/usr/bin/env python3
"""
工业图片多模式安全翻译适配器（支持 zh/en/de/es/ru 五语种全 LTR，严控零件轮廓、尺寸公差与锁定编码）：
  - extract: 本机 RapidOCR / 云端 --ocr-json 建单，一库一源 + 词库快照冻结，直径符归一与 OpenCV 压轮廓检测；
  - render-three-piece: 工程图三件套（SHA-256 零改动原图 + 避让尺寸区编号标注图 + 双语图例 HTML/PNG）；
  - render-inplace: 仅限无损 PNG + 保留 RGBA 透明通道，落盘重读强断言锁定区与 Mask 外 Diff=0；
  - render-poster: 模式 B 宣传图美化重排（原图保留 + HTML/CSS/SVG + JS 防溢出 + Chrome 2× PNG）。
"""
from __future__ import annotations

import argparse, base64, contextlib, html, json, math, mimetypes, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import glossary_qa as gqa  # noqa: E402
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402

BBOX_LOC_RE = re.compile(r"\[(\d+),(\d+),(\d+),(\d+)\]$")
NON_LATIN_RE = re.compile(r"[\u4e00-\u9fff\u0400-\u04FF]")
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

@contextlib.contextmanager
def _atomic_path(dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.stem}_", suffix=dst.suffix or ".tmp", dir=str(dst.parent))
    os.close(fd); p = Path(tmp)
    try:
        yield p
        if p.exists() and p.stat().st_size > 0: os.replace(p, dst)
        else: p.unlink(missing_ok=True)
    except Exception:
        p.unlink(missing_ok=True); raise

def _deliverable_tgt(it: dict) -> tuple[str, str]:
    if int(it["translatable"]) == 0: return it["src_text"], "preserved"
    st = it.get("status", "pending")
    if st in mf.DELIVERABLE_STATUSES and gqa.strip_invisible(str(it.get("tgt_text") or "")): return str(it["tgt_text"]).strip(), "translated"
    if st == "failed": return f"[QA FAILED] {it['src_text']}", "failed"
    return f"[{st}] {it['src_text']}", "pending"

def _find_font(size: int):
    from PIL import ImageFont  # type: ignore
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            try: return ImageFont.truetype(p, size)
            except OSError: pass
    return ImageFont.load_default()

def _analyze_box_bg(img_arr, bbox: list[int]) -> dict:
    import cv2, numpy as np  # type: ignore
    img_rgb = img_arr[:, :, :3]; h, w = img_rgb.shape[:2]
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
    bg_alpha, alpha_std = 255, 0.0
    if img_arr.ndim == 3 and img_arr.shape[2] == 4:
        ra = img_arr[oy1:oy2, ox1:ox2, 3][rmask]
        if len(ra): bg_alpha, alpha_std = int(round(float(np.median(ra)))), float(np.std(ra.astype(np.float32)))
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
    return {"overlap_danger": bool(diag_hits or span_hits or pierce >= 0.08 or bg_std >= 22.0 or alpha_std >= 12.0),
            "bg_std": round(bg_std, 2), "pierce_ratio": round(pierce, 3), "diag_hits": diag_hits,
            "bg_color": [int(round(c)) for c in bg_med.tolist()], "bg_alpha": bg_alpha, "alpha_std": round(alpha_std, 2)}

def _run_ocr(image_path: Path, ocr_mode: str, ocr_json: Path | None) -> list[dict]:
    if ocr_mode == "json" or (ocr_mode == "auto" and ocr_json is not None):
        if ocr_json is None or not ocr_json.exists(): raise RuntimeError("使用 --ocr json 时必须提供有效的 --ocr-json 文件。")
        raw, out = json.loads(ocr_json.read_text(encoding="utf-8")), []
        for e in (raw if isinstance(raw, list) else raw.get("boxes", raw.get("items", []))):
            txt, quad, bbox = str(e.get("text", e.get("txt", ""))).strip(), e.get("quad") or e.get("points"), e.get("bbox")
            if not bbox and quad:
                bbox = [min(p[0] for p in quad), min(p[1] for p in quad), max(p[0] for p in quad), max(p[1] for p in quad)]
            if txt and bbox and len(bbox) == 4:
                out.append({"text": txt, "bbox": [int(round(v)) for v in bbox], "quad": quad,
                            "score": float(e.get("score", 1.0)), "overlap_danger_hint": bool(e.get("overlap_danger", False))})
        return out
    try: from rapidocr import RapidOCR  # type: ignore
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
    extra_terms, src_abs = (extra_terms or {}), str(image_path.resolve())
    engine, fhash, conn = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms), pr.sha256_file(image_path), mf.open_db(db_path, init=True)
    try:
        mf.assert_single_source(conn, fhash, src_abs)
        raw_boxes, img_arr, img_size = _run_ocr(image_path, ocr_mode, ocr_json), None, [0, 0]
        mf.store_glossary_snapshot(conn, pack_paths, extra_terms); mf.invalidate_on_glossary_change(conn, engine.version_tag)
        try:
            import numpy as np  # type: ignore
            from PIL import Image  # type: ignore
            with Image.open(image_path) as im:
                has_a = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
                conv = im.convert("RGBA" if has_a else "RGB"); img_size, img_arr = list(conv.size), np.array(conv)
        except ImportError: pass
        avg_h = max(14.0, sum(max(1, b["bbox"][3] - b["bbox"][1]) for b in raw_boxes) / max(1, len(raw_boxes)))
        raw_boxes.sort(key=lambda b: (int(b["bbox"][1] / max(10.0, avg_h * 0.55)), b["bbox"][0]))
        ts, box_meta = mf.now_iso(), {}
        stats = {"extracted": 0, "translatable": 0, "locked": 0, "overlap_danger": 0, "size_px": img_size}
        for idx, b in enumerate(raw_boxes, 1):
            norm_text, (x1, y1, x2, y2) = normalize_diameter(b["text"]), b["bbox"]
            if img_size[0] > 0:
                x1, y1 = max(0, min(img_size[0] - 1, x1)), max(0, min(img_size[1] - 1, y1))
                x2, y2 = max(x1 + 1, min(img_size[0], x2)), max(y1 + 1, min(img_size[1], y2))
            bbox = [x1, y1, x2, y2]
            bg = {"overlap_danger": b["overlap_danger_hint"], "bg_std": 0.0, "pierce_ratio": 0.0, "diag_hits": 0,
                  "bg_color": [255, 255, 255], "bg_alpha": 255, "alpha_std": 0.0}
            if img_arr is not None:
                try: bg = _analyze_box_bg(img_arr, bbox); bg["overlap_danger"] = bool(bg["overlap_danger"] or b["overlap_danger_hint"])
                except ImportError: pass
            locked = is_locked_dimension_or_code(norm_text, engine)
            trans, reason = (0, "locked_dimension_or_code") if locked else (1, "")
            role = "locked_dimension_or_code" if locked else ("image_overlap_danger" if bg["overlap_danger"] else "image_clean_text")
            locator, item_id = f"{image_path.name}#b{idx:03d}[{x1},{y1},{x2},{y2}]", f"{image_path.name}#b{idx:03d}"
            src_masked, dnt_map = engine.mask_dnt(norm_text) if trans else (norm_text, {})
            matched, ckey = (engine.match_terms(norm_text, target_lang=target_lang) if trans else []), mf.make_cache_key(norm_text, target_lang, "image_callout", role, engine.version_tag)
            conn.execute(
                "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
                "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,glossary_version,status,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET file_path=excluded.file_path,file_hash=excluded.file_hash,locator=excluded.locator,"
                "column_role=excluded.column_role,src_text=excluded.src_text,src_masked=excluded.src_masked,dnt_map_json=excluded.dnt_map_json,"
                "matched_terms_json=excluded.matched_terms_json,translatable=excluded.translatable,preserve_reason=excluded.preserve_reason,"
                "cache_key=excluded.cache_key,glossary_version=excluded.glossary_version,"
                "tgt_masked=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.tgt_masked ELSE NULL END,"
                "tgt_text=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.tgt_text ELSE NULL END,"
                "qa_json=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.qa_json ELSE '{}' END,"
                "qa_retry_count=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.qa_retry_count ELSE 0 END,"
                "active_batch_id=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN items.active_batch_id ELSE '' END,"
                "status=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN 'done' ELSE excluded.status END,updated_at=excluded.updated_at",
                (item_id, src_abs, fhash, locator, "image_callout", role, norm_text, src_masked,
                 json.dumps(dnt_map, ensure_ascii=False), json.dumps(matched, ensure_ascii=False), trans, reason, ckey, engine.version_tag, "pending" if trans else "preserved", ts),
            )
            box_meta[item_id] = {"idx": idx, "bbox": bbox, "quad": b.get("quad"), "score": b.get("score", 1.0), "locked": locked, **bg}
            stats["extracted"] += 1; stats["locked" if locked else "translatable"] += 1; stats["overlap_danger"] += int(bool(bg["overlap_danger"]))
        mf.set_meta(conn, {"source_file": src_abs, "source_sha256": fhash, "source_kind": "image", "target_lang": target_lang,
                           "glossary_version": engine.version_tag, "pack_paths": ",".join(str(p) for p in pack_paths),
                           "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False), "image_boxes_json": json.dumps(box_meta, ensure_ascii=False)})
        return stats
    finally: conn.close()

def _load_image_items(db_path: Path, image_path: Path) -> tuple[dict, list[dict]]:
    fhash, conn = pr.sha256_file(image_path), mf.open_db(db_path); meta = mf.get_meta(conn)
    if meta.get("source_sha256") and meta["source_sha256"] != fhash:
        conn.close(); raise RuntimeError("输入图片 SHA-256 与建单时不一致，拒绝渲染以防跨文件错位！")
    rows = conn.execute("SELECT * FROM items WHERE file_hash=? AND status!='stale' ORDER BY rowid", (fhash,)).fetchall(); conn.close()
    bmeta, gver, items = json.loads(meta.get("image_boxes_json", "{}")), meta.get("glossary_version", ""), []
    for r in rows:
        rd = dict(r)
        if gver and rd.get("glossary_version") and rd["glossary_version"] != gver: continue
        info = dict(bmeta.get(rd["item_id"], {}))
        if "bbox" not in info:
            m = BBOX_LOC_RE.search(rd["locator"]); info["bbox"] = [int(m.group(i)) for i in range(1, 5)] if m else [0, 0, 1, 1]
        items.append({**rd, **info})
    return meta, items

def _chrome_screenshot(html_path: Path, png_path: Path, width: int, height: int, scale: int = 2) -> bool:
    chrome = pr.find_chrome()
    if not chrome: return False
    png_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{png_path.stem}_", suffix=".png", dir=str(png_path.parent))
    os.close(fd); tmp_p = Path(tmp)
    try:
        res = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                              f"--force-device-scale-factor={scale}", f"--window-size={width},{height}",
                              "--virtual-time-budget=2500", f"--screenshot={tmp_p}", html_path.resolve().as_uri()],
                             capture_output=True, text=True, timeout=45)
        if res.returncode == 0 and tmp_p.exists() and tmp_p.stat().st_size > 0:
            os.replace(tmp_p, png_path); return True
        tmp_p.unlink(missing_ok=True); return False
    except Exception:
        tmp_p.unlink(missing_ok=True); return False

def _write_legend_html(out_html: Path, title: str, target_lang: str, entries: list[dict], locked_items: list[dict]) -> int:
    trs, failed_cnt = [], 0
    for e in entries:
        disp, kind = _deliverable_tgt(e); is_fail = (kind == "failed"); failed_cnt += int(is_fail)
        tag = "QA FAILED" if is_fail else (e.get("legend_note") or ("overlap_danger" if e.get("overlap_danger") else e.get("status", "")))
        trs.append(f"<tr><td class='num'><span class='pill'>{e['badge_no']}</span></td><td class='loc'>{html.escape(e['locator'])}</td><td>{html.escape(e['src_text'])}</td><td class='{'tgt-fail' if is_fail else 'tgt'}'>{html.escape(disp)}</td><td class='{'st st-fail' if is_fail else 'st'}'>{html.escape(tag)}</td></tr>")
    with _atomic_path(out_html) as tmp_p:
        tmp_p.write_text(_apply_tpl("legend.html", {"{{TITLE}}": html.escape(title), "{{META}}": html.escape(f"目标语种：{target_lang} | 对照条目：{len(entries)} | QA 阻断：{failed_cnt} | 锁定区：{len(locked_items)}"), "{{ROWS}}": "".join(trs), "{{LOCK_CHIPS}}": " ".join(f"<span class='chip'>{html.escape(x['src_text'])}</span>" for x in locked_items) or "无"}), encoding="utf-8")
    return failed_cnt

def render_three_piece(image_path: Path, db_path: Path, out_dir: Path) -> dict:
    meta, items = _load_image_items(db_path, image_path); out_dir.mkdir(parents=True, exist_ok=True)
    orig_copy = out_dir / f"01_original_untouched{image_path.suffix.lower() or '.png'}"
    annot_png, legend_html, legend_png = out_dir / "02_annotated_numbered.png", out_dir / "03_bilingual_legend.html", out_dir / "03_bilingual_legend.png"
    for dst in (orig_copy, annot_png, legend_html, legend_png):
        for s in (image_path, db_path): mf.assert_safe_output_path(s, dst)
    with _atomic_path(orig_copy) as tmp_orig:
        shutil.copy2(image_path, tmp_orig); orig_sha, copy_sha = pr.sha256_file(image_path), pr.sha256_file(tmp_orig)
        assert orig_sha == copy_sha, f"原图拷贝 SHA-256 校验失败: {orig_sha} != {copy_sha}"
    trans, locked = [it for it in items if int(it["translatable"]) == 1], [it for it in items if int(it["translatable"]) == 0]
    for i, it in enumerate(trans, 1): it["badge_no"] = i
    failed_cnt = _write_legend_html(legend_html, f"工程图双语对照图例 — {image_path.name}", meta.get("target_lang", "en"), trans, locked)
    translated_cnt = sum(1 for it in trans if _deliverable_tgt(it)[1] == "translated")
    legend_png_ok = _chrome_screenshot(legend_html, legend_png, 980, max(320, min(2600, 190 + len(trans) * 44 + (len(locked) // 5) * 28)), 2)
    overlaps_locked = 0
    if pr.probe_env()["python_libs"].get("PIL"):
        from PIL import Image, ImageDraw  # type: ignore
        with Image.open(image_path) as src_im: base = src_im.convert("RGBA")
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
                gutter, gy = True, 12 + (it["badge_no"] - 1) * (bh + 8); best, leader = [w + 14, gy, w + 14 + bw, gy + bh], True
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
        with _atomic_path(annot_png) as tmp_an: canvas.convert("RGB").save(tmp_an, format="PNG")
    return {"original_untouched": str(orig_copy), "original_sha256": orig_sha, "sha256_verified": orig_sha == copy_sha,
            "annotated_png": str(annot_png) if annot_png.exists() else None, "legend_html": str(legend_html),
            "legend_png": str(legend_png) if legend_png_ok else None, "numbered_items": len(trans),
            "translated_items": translated_cnt, "failed_items": failed_cnt,
            "locked_zones_avoided": len(locked), "badge_overlaps_locked": overlaps_locked}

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
    if out_path.suffix.lower() != ".png":
        raise RuntimeError(f"原位替字模式仅允许无损 .png 输出，拒绝有损路径 '{out_path.name}'（防止重编码破坏锁定区像素）！")
    sup_path = legend_out or (out_path.parent / f"{out_path.stem}_supplement_legend.html")
    for s in (image_path, db_path): mf.assert_safe_output_path(s, out_path); mf.assert_safe_output_path(s, sup_path)
    meta, items = _load_image_items(db_path, image_path)
    with Image.open(image_path) as im:
        has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        orig_img = im.convert("RGBA" if has_alpha else "RGB")
    orig_arr, out_img = np.array(orig_img), orig_img.copy()
    draw, (h, w), locked = ImageDraw.Draw(out_img), orig_arr.shape[:2], [it for it in items if int(it["translatable"]) == 0]
    lrects, mask, used, replaced, deferred, failed_cnt = [it["bbox"] for it in locked], np.zeros((h, w), dtype=bool), [], [], [], 0
    for it in items:
        if int(it["translatable"]) == 0: continue
        x1, y1, x2, y2 = [max(0, min(lim, int(v))) for v, lim in zip(it["bbox"], (w, h, w, h))]
        tgt, kind = _deliverable_tgt(it)
        if kind == "failed": failed_cnt += 1; deferred.append({**it, "legend_note": "qa_failed_blocked"}); continue
        live = _analyze_box_bg(orig_arr, [x1, y1, x2, y2])
        reason = ("untranslated" if kind != "translated" else
                  "overlap_danger_preserved" if (it.get("overlap_danger") or live["overlap_danger"]) else
                  f"bg_variance_high({live['bg_std']})" if live["bg_std"] > 18.0 else
                  "touches_locked_zone" if any(_intersects([x1, y1, x2, y2], lr, 2) for lr in lrects) else
                  "touches_other_mask" if any(_intersects([x1, y1, x2, y2], ur, 1) for ur in used) else "")
        if reason: deferred.append({**it, "legend_note": reason}); continue
        bg_rgb, bw, bh = live["bg_color"], x2 - x1, y2 - y1
        fill_c = (*bg_rgb, live["bg_alpha"]) if has_alpha else tuple(bg_rgb)
        fg_b = (18, 22, 28) if sum(bg_rgb) > 380 else (245, 247, 250)
        fg_c = (*fg_b, 255) if has_alpha else fg_b
        fitted = _fit_pillow_text(draw, tgt, max(4, bw - 4), max(4, bh - 2))
        if fitted is None: deferred.append({**it, "legend_note": "text_overflow_deferred"}); continue
        font, lines = fitted; draw.rectangle([x1, y1, x2 - 1, y2 - 1], fill=fill_c)
        lbs = [draw.textbbox((0, 0), ln, font=font) for ln in lines]
        cy = y1 + max(0, (bh - (sum(b[3] - b[1] for b in lbs) + max(0, len(lines) - 1) * 2)) // 2)
        for ln, lb in zip(lines, lbs): draw.text((x1 + 2 - lb[0], cy - lb[1]), ln, fill=fg_c, font=font); cy += (lb[3] - lb[1]) + 2
        mask[y1:y2, x1:x2] = True; used.append([x1, y1, x2, y2]); replaced.append(it["item_id"])
    with _atomic_path(out_path) as tmp_p:
        out_img.save(tmp_p, format="PNG")
        with Image.open(tmp_p) as disk_im:
            assert disk_im.mode == orig_img.mode, f"落盘模式漂移：{disk_im.mode} != {orig_img.mode}"
            disk_arr = np.array(disk_im)
        assert disk_arr.shape == orig_arr.shape, f"落盘通道/尺寸漂移：{disk_arr.shape} != {orig_arr.shape}"
        out_diff = int(np.max(np.abs(disk_arr[~mask].astype(np.int16) - orig_arr[~mask].astype(np.int16)))) if np.any(~mask) else 0
        assert out_diff == 0, f"落盘复读校验失败：Mask 外像素被改动 max_diff={out_diff}"
        lock_diff = max((int(np.max(np.abs(disk_arr[max(0, b[1]):min(h, b[3]), max(0, b[0]):min(w, b[2])].astype(np.int16)
                         - orig_arr[max(0, b[1]):min(h, b[3]), max(0, b[0]):min(w, b[2])].astype(np.int16))))
                         for b in lrects if min(w, b[2]) > max(0, b[0]) and min(h, b[3]) > max(0, b[1])), default=0)
        assert lock_diff == 0, f"落盘复读校验失败：锁定区像素被改动 locked_max_diff={lock_diff}"
    if deferred or legend_out is not None:
        for i, d_it in enumerate(deferred, 1): d_it["badge_no"] = i
        _write_legend_html(sup_path, f"原位替字外置补充图例 — {image_path.name}", meta.get("target_lang", "en"), deferred, locked)
    return {"out": str(out_path), "output_mode": orig_img.mode, "replaced_count": len(replaced), "deferred_to_legend_count": len(deferred),
            "failed_count": failed_cnt, "locked_zones_verified": len(lrects), "outside_mask_max_diff": out_diff, "locked_max_diff": lock_diff,
            "verified_from_disk": True, "supplement_legend": str(sup_path) if sup_path.exists() else None}

def render_poster(image_path: Path, db_path: Path, out_path: Path, theme: str = "slate") -> dict:
    html_out = out_path.with_suffix(".html")
    for s in (image_path, db_path): mf.assert_safe_output_path(s, out_path); mf.assert_safe_output_path(s, html_out)
    meta, items = _load_image_items(db_path, image_path)
    target_lang, mime = meta.get("target_lang", "en"), mimetypes.guess_type(str(image_path))[0] or "image/png"
    data_uri = f"data:{mime};base64,{base64.b64encode(image_path.read_bytes()).decode('ascii')}"
    trans, locked = [i for i in items if int(i["translatable"]) == 1], [i for i in items if int(i["translatable"]) == 0]
    failed_cnt = sum(1 for i in trans if _deliverable_tgt(i)[1] == "failed")
    translated_cnt = sum(1 for i in trans if _deliverable_tgt(i)[1] == "translated")
    def _ph(it: dict) -> tuple[str, bool]:
        disp, kind = _deliverable_tgt(it)
        return (f"<span class='qa-fail-tag'>[QA FAILED]</span> {html.escape(it['src_text'])}", True) if kind == "failed" \
               else (html.escape(disp if kind == "translated" else it["src_text"]), False)
    hero_t, hero_s = (_ph(trans[0])[0] if trans else html.escape(image_path.stem)), (_ph(trans[1])[0] if len(trans) > 1 else "")
    pts = [f"<div class='point-card{' is-failed' if f else ''}'><div class='point-tgt'>{t}</div><div class='point-src'>{html.escape(i['src_text'])}</div></div>"
           for i in trans[2:8] for t, f in [_ph(i)]]
    specs = [f"<tr><td>#{n:02d}</td><td>{html.escape(i['src_text'])}</td><td>{t}</td></tr>"
             for n, i in enumerate(locked + trans[8:], 1) for t in [html.escape(i["src_text"]) if int(i["translatable"]) == 0 else _ph(i)[0]]]
    with _atomic_path(html_out) as tmp_h:
        tmp_h.write_text(_apply_tpl("poster.html", {
            "{{HTML_LANG}}": html.escape(target_lang), "{{THEME}}": html.escape(theme), "{{TITLE}}": html.escape(trans[0]["src_text"] if trans else image_path.stem),
            "{{BADGE_LABEL}}": "INDUSTRIAL PRODUCT SHEET", "{{META_RIGHT}}": html.escape(f"{image_path.name} | {target_lang.upper()}"),
            "{{HERO_TITLE}}": hero_t, "{{HERO_SUB}}": hero_s, "{{IMG_DATA_URI}}": data_uri, "{{POINTS_HTML}}": "".join(pts),
            "{{SPECS_ROWS}}": "".join(specs) or "<tr><td>-</td><td>No locked specs</td><td>All callouts rendered above</td></tr>",
            "{{FOOTER_LEFT}}": html.escape(f"Glossary: {meta.get('glossary_version', 'none')}"),
            "{{FOOTER_RIGHT}}": html.escape(f"Coverage: {len(items)}/{len(items)} (translated={translated_cnt}, failed={failed_cnt})"),
        }), encoding="utf-8")
    png_ok = _chrome_screenshot(html_out, out_path, 1200, max(860, min(2200, 680 + ((len(pts) + 1) // 2) * 115 + len(specs) * 44)), 2)
    return {"out": str(out_path) if png_ok else None, "html": str(html_out), "chrome_rendered_2x": png_ok,
            "items_total": len(items), "items_rendered": len(items), "translated_count": translated_cnt, "failed_count": failed_cnt}

def main() -> int:
    ap = argparse.ArgumentParser(description="工业图片多模式安全翻译适配器"); sub = ap.add_subparsers(dest="cmd", required=True)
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
    res = (extract_image(Path(a.image), Path(a.db), [Path(p) for p in a.packs.split(",") if p.strip()],
                         a.target_lang, json.loads(a.extra_terms), a.ocr, Path(a.ocr_json) if a.ocr_json else None) if a.cmd == "extract" else
           render_three_piece(Path(a.image), Path(a.db), Path(a.out_dir)) if a.cmd == "render-three-piece" else
           render_inplace(Path(a.image), Path(a.db), Path(a.out), Path(a.legend_out) if a.legend_out else None) if a.cmd == "render-inplace" else
           render_poster(Path(a.image), Path(a.db), Path(a.out), theme=a.theme))
    print(json.dumps(res, ensure_ascii=False, indent=2)); return 0

if __name__ == "__main__": sys.exit(main())
