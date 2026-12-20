#!/usr/bin/env python3
"""Lossless visual-region cropper for PDFs/images: icons, logos, drawings, diagrams, and dense numeric tables.

Designed for the standard "Illustrated Bilingual Rebuild" workflow:
  1. Multimodal vision model (or PDF layout probe) reads & translates headings/paragraphs and
     locates non-text visuals (drawings, diagrams, logos/stamps) plus dense numeric tables via
     normalized 0..1000 bboxes (or norm1/pt/px);
  2. This script renders each target page at crisp DPI (zero PyTorch/Docling; >=300 DPI by default
     for drawings/diagrams/dense_table), crops the exact original pixels, and emits lossless PNGs
     plus an HTML-ready `assets_manifest.json` (with data URIs and pass-through captions/metadata):
     - Small icons/logos/stamps (`icon`/`logo`/`stamp`): auto-clean tiny stray edge text fragments;
     - Drawings, diagrams, and dense numeric tables (`drawing`/`diagram`/`figure`/`table`/`dense_table`):
       disable edge-noise cleanup by default so fine dimension numbers and table borders are never erased.
"""
from __future__ import annotations

import argparse
import base64
from collections import deque
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
PRESERVE_EDGE_KINDS = frozenset({"drawing", "diagram", "figure", "table", "dense_table", "photo", "chart"})
HIGH_DPI_KINDS = frozenset({"drawing", "diagram", "table", "dense_table"})
PASS_THROUGH_META_KEYS = ("caption_src", "caption_tgt", "note_src", "note_tgt", "alt", "max_width")


def _normalize_kind(raw: Any) -> str:
    k = str(raw or "icon").strip().lower().replace("-", "_")
    return k or "icon"


def _resolve_item_options(item: dict[str, Any], *, default_dpi: int, default_pad: int, default_trim: bool) -> tuple[str, int, int, bool]:
    kind = _normalize_kind(item.get("kind"))
    if item.get("dpi") is not None:
        eff_dpi = max(72, int(item["dpi"]))
    elif kind in HIGH_DPI_KINDS:
        eff_dpi = max(default_dpi, 300)
    else:
        eff_dpi = max(72, int(default_dpi))
    eff_pad = max(0, int(item["pad"])) if item.get("pad") is not None else (max(default_pad, 8) if kind in PRESERVE_EDGE_KINDS else default_pad)
    if "trim_edge_noise" in item and item["trim_edge_noise"] is not None:
        eff_trim = bool(item["trim_edge_noise"])
    elif not default_trim:
        eff_trim = False
    else:
        eff_trim = kind not in PRESERVE_EDGE_KINDS
    return kind, eff_dpi, eff_pad, eff_trim


def _require_pil():
    try:
        from PIL import Image, ImageOps  # type: ignore

        return Image, ImageOps
    except ImportError as exc:
        raise RuntimeError("缺少 Pillow，请运行 `bash scripts/doctor.sh --setup core-lite` 安装。") from exc


def _clean_edge_fragments_and_trim(im, *, pad: int = 6, ink_thresh: int = 235, trim_edge_noise: bool = True):
    """Remove tiny stray text fragments clipped at crop borders and tight-trim white margins."""
    Image, _ = _require_pil()
    rgb = im.convert("RGB")
    gray = rgb.convert("L")
    w, h = gray.size
    if w < 4 or h < 4:
        return rgb

    px = gray.load()
    # Downscale mask for fast pure-Python BFS if crop is large (> 480px)
    scale = max(1, max(w, h) // 360)
    mw, mh = (w + scale - 1) // scale, (h + scale - 1) // scale
    dark = [[False] * mw for _ in range(mh)]
    for my in range(mh):
        y0, y1 = my * scale, min(h, (my + 1) * scale)
        for mx in range(mw):
            x0, x1 = mx * scale, min(w, (mx + 1) * scale)
            found = False
            for yy in range(y0, y1):
                for xx in range(x0, x1):
                    if px[xx, yy] < ink_thresh:
                        found = True
                        break
                if found:
                    break
            dark[my][mx] = found

    visited = [[False] * mw for _ in range(mh)]
    comps: list[dict[str, Any]] = []
    for sy in range(mh):
        for sx in range(mw):
            if not dark[sy][sx] or visited[sy][sx]:
                continue
            q = deque([(sx, sy)])
            visited[sy][sx] = True
            cells: list[tuple[int, int]] = []
            min_x = max_x = sx
            min_y = max_y = sy
            touches_tb = False
            while q:
                cx, cy = q.popleft()
                cells.append((cx, cy))
                if cx < min_x: min_x = cx
                if cx > max_x: max_x = cx
                if cy < min_y: min_y = cy
                if cy > max_y: max_y = cy
                if cy <= 1 or cy >= mh - 2:
                    touches_tb = True
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)):
                    nx, ny = cx + dx, cy + dy
                    if 0 <= nx < mw and 0 <= ny < mh and dark[ny][nx] and not visited[ny][nx]:
                        visited[ny][nx] = True
                        q.append((nx, ny))
            comps.append({
                "cells": cells,
                "area": len(cells),
                "bbox": (min_x, min_y, max_x, max_y),
                "touches_tb": touches_tb,
                "height": max_y - min_y + 1,
            })

    if not comps:
        return rgb

    max_area = max(c["area"] for c in comps)
    out = rgb.copy()
    out_px = out.load()
    kept_boxes: list[tuple[int, int, int, int]] = []
    for c in comps:
        # 仅清除紧贴裁剪上下边缘、面积小且贴边浅（< 整图 18% 高度）的误截邻行残字，绝不伤主体图标
        is_stray_edge_text = (
            trim_edge_noise
            and c["touches_tb"]
            and c["area"] < max(8, int(max_area * 0.12))
            and c["height"] <= max(3, int(mh * 0.18))
        )
        if is_stray_edge_text:
            for cx, cy in c["cells"]:
                for yy in range(cy * scale, min(h, (cy + 1) * scale)):
                    for xx in range(cx * scale, min(w, (cx + 1) * scale)):
                        out_px[xx, yy] = (255, 255, 255)
        else:
            bx0, by0, bx1, by1 = c["bbox"]
            kept_boxes.append((bx0 * scale, by0 * scale, min(w, (bx1 + 1) * scale), min(h, (by1 + 1) * scale)))

    if not kept_boxes:
        return rgb

    x0 = max(0, min(b[0] for b in kept_boxes))
    y0 = max(0, min(b[1] for b in kept_boxes))
    x1 = min(w, max(b[2] for b in kept_boxes))
    y1 = min(h, max(b[3] for b in kept_boxes))
    tight = out.crop((x0, y0, x1, y1))
    if pad <= 0:
        return tight
    canvas = Image.new("RGB", (tight.width + pad * 2, tight.height + pad * 2), (255, 255, 255))
    canvas.paste(tight, (pad, pad))
    return canvas


def _resolve_pixel_box(bbox: list[float], w: int, h: int, units: str, *, page_pt_w: float = 0.0, page_pt_h: float = 0.0) -> tuple[int, int, int, int]:
    if not isinstance(bbox, list) or len(bbox) != 4:
        raise ValueError(f"bbox 必须是 4 元数组 [x0, y0, x1, y1]，收到：{bbox!r}")
    x0, y0, x1, y1 = (float(v) for v in bbox)
    u = (units or "norm1000").strip().lower()
    if u == "norm1000":
        rx0, ry0, rx1, ry1 = x0 / 1000.0 * w, y0 / 1000.0 * h, x1 / 1000.0 * w, y1 / 1000.0 * h
    elif u == "norm1":
        rx0, ry0, rx1, ry1 = x0 * w, y0 * h, x1 * w, y1 * h
    elif u == "pt" and page_pt_w > 0 and page_pt_h > 0:
        rx0, ry0, rx1, ry1 = x0 / page_pt_w * w, y0 / page_pt_h * h, x1 / page_pt_w * w, y1 / page_pt_h * h
    elif u == "px":
        rx0, ry0, rx1, ry1 = x0, y0, x1, y1
    else:
        raise ValueError(f"不支持的坐标单位：{units!r}（可选 norm1000 / norm1 / pt / px）")
    ix0, iy0 = max(0, int(round(min(rx0, rx1)))), max(0, int(round(min(ry0, ry1))))
    ix1, iy1 = min(w, int(round(max(rx0, rx1)))), min(h, int(round(max(ry0, ry1))))
    if ix1 - ix0 < 4 or iy1 - iy0 < 4:
        raise ValueError(f"裁切区域过小：{bbox!r} -> {(ix0, iy0, ix1, iy1)}")
    return ix0, iy0, ix1, iy1


def crop_visual_regions(
    source_path: Path,
    specs: list[dict[str, Any]],
    out_dir: Path,
    *,
    dpi: int = 240,
    pad: int = 6,
    trim_edge_noise: bool = True,
    embed_data_uri: bool = True,
) -> dict[str, Any]:
    """Crop lossless PNG icons/symbols/photos from a PDF or image and write assets_manifest.json."""
    Image, _ = _require_pil()
    src = source_path.resolve(strict=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    is_pdf = src.suffix.lower() == ".pdf"

    by_page_dpi: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for idx, item in enumerate(specs, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"specs[{idx}] 必须是 JSON 对象")
        cid = str(item.get("id") or f"asset_{idx:03d}").strip()
        if not SAFE_ID_RE.fullmatch(cid):
            raise ValueError(f"非法素材 ID：{cid!r}（仅允许字母/数字/下划线/连字符）")
        pno = int(item.get("page") or 1)
        kind, eff_dpi, eff_pad, eff_trim = _resolve_item_options(
            item, default_dpi=dpi, default_pad=pad, default_trim=trim_edge_noise
        )
        by_page_dpi.setdefault((pno, eff_dpi), []).append(
            {**item, "_id": cid, "_kind": kind, "_dpi": eff_dpi, "_pad": eff_pad, "_trim": eff_trim}
        )

    def _emit_crop(cropped_im, item: dict[str, Any], pno: int) -> dict[str, Any]:
        cid = item["_id"]
        out_png = out_dir / f"{cid}.png"
        if out_png.resolve() == src:
            raise RuntimeError("禁止覆写源文件")
        buf = io.BytesIO()
        cropped_im.save(buf, format="PNG", optimize=True)
        raw_png = buf.getvalue()
        out_png.write_bytes(raw_png)
        entry: dict[str, Any] = {
            "id": cid, "kind": item["_kind"], "page": pno, "dpi": item["_dpi"],
            "trim_edge_noise": item["_trim"], "path": str(out_png),
            "width": cropped_im.width, "height": cropped_im.height, "bytes": len(raw_png),
        }
        for mk in PASS_THROUGH_META_KEYS:
            if item.get(mk) is not None and str(item.get(mk)).strip() != "":
                entry[mk] = item[mk]
        if embed_data_uri:
            entry["data_uri"] = "data:image/png;base64," + base64.b64encode(raw_png).decode("ascii")
        return entry

    manifest_items: dict[str, dict[str, Any]] = {}
    if is_pdf:
        try:
            import pymupdf  # type: ignore
        except ImportError as exc:
            raise RuntimeError("裁剪 PDF 视觉图块需要 PyMuPDF，请运行 `bash scripts/doctor.sh --setup core-lite`。") from exc
        with pymupdf.open(str(src)) as doc:
            for (pno, eff_dpi) in sorted(by_page_dpi):
                if not (1 <= pno <= len(doc)):
                    raise ValueError(f"页码越界：{pno}（共 {len(doc)} 页）")
                page = doc[pno - 1]
                pt_w, pt_h = float(page.rect.width), float(page.rect.height)
                pix = page.get_pixmap(dpi=eff_dpi)
                page_im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                pix = None
                pw, ph = page_im.size
                for item in by_page_dpi[(pno, eff_dpi)]:
                    box = _resolve_pixel_box(
                        item["bbox"], pw, ph, str(item.get("units") or "norm1000"), page_pt_w=pt_w, page_pt_h=pt_h
                    )
                    cropped = _clean_edge_fragments_and_trim(
                        page_im.crop(box), pad=item["_pad"], trim_edge_noise=item["_trim"]
                    )
                    manifest_items[item["_id"]] = _emit_crop(cropped, item, pno)
                page_im.close()
    else:
        with Image.open(src) as img_in:
            page_im = img_in.convert("RGB")
            pw, ph = page_im.size
            for key in sorted(by_page_dpi):
                for item in by_page_dpi[key]:
                    box = _resolve_pixel_box(item["bbox"], pw, ph, str(item.get("units") or "norm1000"))
                    cropped = _clean_edge_fragments_and_trim(
                        page_im.crop(box), pad=item["_pad"], trim_edge_noise=item["_trim"]
                    )
                    manifest_items[item["_id"]] = _emit_crop(cropped, item, 1)

    result = {"source": src.name, "count": len(manifest_items), "assets": manifest_items}
    manifest_path = out_dir / "assets_manifest.json"
    manifest_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"manifest": str(manifest_path), "count": len(manifest_items), "asset_ids": list(manifest_items.keys())}


def _run_self_test() -> int:
    try:
        Image, _ = _require_pil()
        from PIL import ImageDraw  # type: ignore
    except Exception:
        print("OK crop_visuals self-test skipped (Pillow not installed in L0 stdlib mode)")
        return 0
    with tempfile.TemporaryDirectory(prefix="idt_crop_st_") as td:
        tdir = Path(td)
        img = Image.new("RGB", (400, 300), (255, 255, 255))
        dr = ImageDraw.Draw(img)
        # 主体三角形图标（居中）
        dr.polygon([(200, 90), (145, 190), (255, 190)], outline=(0, 0, 0), fill=(255, 255, 255))
        dr.line([(200, 90), (145, 190), (255, 190), (200, 90)], fill=(0, 0, 0), width=5)
        dr.ellipse([(186, 132), (214, 178)], fill=(0, 0, 0))
        # 故意在裁切区底部边界放一条模拟被截半截的邻行残字（如 "Bei der"）
        dr.rectangle([(155, 226), (175, 229)], fill=(0, 0, 0))
        dr.rectangle([(185, 226), (205, 229)], fill=(0, 0, 0))
        src_png = tdir / "scan_page.png"
        img.save(src_png)

        res = crop_visual_regions(
            src_png,
            [
                {"id": "owl_a", "kind": "icon", "page": 1, "bbox": [120, 75, 280, 230], "units": "px"},
                {
                    "id": "tbl_num_1", "kind": "dense_table", "page": 1,
                    "bbox": [120, 75, 280, 230], "units": "px",
                    "caption_src": "Table 1", "caption_tgt": "表 1 密集数值表",
                },
            ],
            tdir / "assets",
            pad=6,
            trim_edge_noise=True,
        )
        assert res["count"] == 2
        out_im = Image.open(tdir / "assets" / "owl_a.png").convert("L")
        # icon 边缘残字已被清除：输出高度应紧贴主体图标（~105+12=117px），显著小于含残字高度（155px）
        assert out_im.height < 130, f"edge noise not cleaned: height={out_im.height}"
        assert out_im.width >= 100
        # dense_table 默认关闭边缘清理：底部细小数字块必须完整保留（高度 ~140+16=156px）
        out_tbl = Image.open(tdir / "assets" / "tbl_num_1.png").convert("L")
        assert out_tbl.height >= 145, f"dense_table edge digits unexpectedly trimmed: height={out_tbl.height}"
        man = json.loads((tdir / "assets" / "assets_manifest.json").read_text(encoding="utf-8"))
        assert man["assets"]["owl_a"]["data_uri"].startswith("data:image/png;base64,")
        assert man["assets"]["tbl_num_1"]["kind"] == "dense_table"
        assert man["assets"]["tbl_num_1"]["trim_edge_noise"] is False
        assert man["assets"]["tbl_num_1"]["caption_tgt"] == "表 1 密集数值表"
    print("OK crop_visuals self-test passed (icon cleanup + dense_table edge preservation verified)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="PDF/图片无损视觉裁切器（工程图、示意图、密集数值表与标识通用）")
    ap.add_argument("source", nargs="?", help="源 PDF 或图片路径")
    ap.add_argument("--spec", help="裁切规格 JSON 文件路径（数组或 {items:[...]}）")
    ap.add_argument("--out-dir", help="输出目录（生成 *.png 与 assets_manifest.json）")
    ap.add_argument("--dpi", type=int, default=240)
    ap.add_argument("--pad", type=int, default=6)
    ap.add_argument("--no-trim-edge-noise", action="store_true")
    ap.add_argument("--no-data-uri", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return _run_self_test()
    if not (args.source and args.spec and args.out_dir):
        ap.error("需要提供 source、--spec 与 --out-dir（或传 --self-test）")
    raw_spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    items = raw_spec["items"] if isinstance(raw_spec, dict) and isinstance(raw_spec.get("items"), list) else raw_spec
    res = crop_visual_regions(
        Path(args.source),
        items,
        Path(args.out_dir),
        dpi=args.dpi,
        pad=args.pad,
        trim_edge_noise=not args.no_trim_edge_noise,
        embed_data_uri=not args.no_data_uri,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
