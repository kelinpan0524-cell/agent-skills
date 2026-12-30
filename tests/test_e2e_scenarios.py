#!/usr/bin/env python3
"""
industrial-doc-translate 全场景端到端测试与视觉比对套件（100% 虚构工业样件，零真实业务数据）。
支持双环境运行：
  1. 本机满血 .venv 全量 6 场景测试 + 生成原件 vs 译件并排视觉比对图（--visual-dir）；
  2. 零第三方包纯 Python 3.12 标准库（python -I -S）云电脑 Fallback 基础全链路测试。
覆盖全部 5 官方支持语种（zh / en / de / es / ru 全 LTR）及 Codex 审查全部 15 项 P0/P1 阻断回归。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "industrial-doc-translate"
SCRIPTS = SKILL_DIR / "scripts"
PACKS_DIR = SKILL_DIR / "packs"
TEMPLATES_DIR = SKILL_DIR / "templates"

sys.path.insert(0, str(SCRIPTS))
import adapter_docx as ad  # noqa: E402
import adapter_image as ai  # noqa: E402
import adapter_pdf as apdf  # noqa: E402
import adapter_xlsx as ax  # noqa: E402
import glossary_qa as gqa  # noqa: E402
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402
import render_beautify as rb  # noqa: E402
import translate_api as tapi  # noqa: E402


# ---------------------------------------------------------------------------
# 通用工具：字体定位、纯标准库 PNG 生成、LibreOffice 隔离转换、PDF->PNG 与并排视觉拼接
# ---------------------------------------------------------------------------

def all_pack_paths() -> list[Path]:
    core = PACKS_DIR / "L0-industrial-core.json"
    others = sorted(p for p in PACKS_DIR.glob("*.json") if p.name != "L0-industrial-core.json")
    return [core] + others if core.exists() else others


def _batch_payload(batch: dict, units: list[dict]) -> dict:
    return {
        "job_id": batch["job_id"],
        "source_sha256": batch["source_sha256"],
        "batch_id": batch["batch_id"],
        "glossary_version": batch["glossary_version"],
        "units": units,
    }


def find_cjk_font() -> str | None:
    for p in (
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ):
        if Path(p).exists():
            return p
    return None


def make_valid_png_bytes(width: int = 120, height: int = 80, rgb: tuple[int, int, int] = (46, 108, 178), label: str = "") -> bytes:
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
        import io
        im = Image.new("RGB", (width, height), rgb)
        dr = ImageDraw.Draw(im)
        dr.rectangle([2, 2, width - 3, height - 3], outline=(255, 255, 255), width=2)
        if label:
            fp = find_cjk_font()
            fnt = ImageFont.truetype(fp, max(12, min(18, height // 4))) if fp else None
            dr.text((8, height // 3), label, fill=(255, 255, 255), font=fnt)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        r, g, b = rgb
        raw = (b"\x00" + bytes([r, g, b]) * width) * height
        _ck = lambda ct, d: struct.pack(">I", len(d)) + ct + d + struct.pack(">I", zlib.crc32(ct + d) & 0xFFFFFFFF)
        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + _ck(b"IHDR", ihdr) + _ck(b"IDAT", zlib.compress(raw)) + _ck(b"IEND", b"")


def find_soffice() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice") or (
        "/opt/homebrew/bin/soffice" if Path("/opt/homebrew/bin/soffice").exists() else None
    )


def libreoffice_convert(src: Path, out_dir: Path, fmt: str = "pdf", timeout: int = 60) -> Path:
    soffice = find_soffice()
    if not soffice:
        raise RuntimeError("soffice not installed")
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="idt_lo_prof_") as prof:
        run_env = dict(os.environ)
        if platform.system() == "Darwin":
            fc = Path(prof) / "fonts.conf"
            fc.write_text(
                '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
                "<fontconfig>\n  <dir>/System/Library/Fonts</dir>\n  <dir>/System/Library/Fonts/Supplemental</dir>\n"
                "  <dir>/Applications/LibreOffice.app/Contents/Resources/fonts/truetype</dir>\n"
                f"  <cachedir>{Path(tempfile.gettempdir()) / 'idt_fc_cache'}</cachedir>\n</fontconfig>\n",
                encoding="utf-8",
            )
            run_env["FONTCONFIG_FILE"] = str(fc)
        res = subprocess.run(
            [soffice, f"-env:UserInstallation=file://{prof}", "--headless", "--norestore", "--nofirststartwizard",
             "--convert-to", fmt, "--outdir", str(out_dir), str(src)],
            capture_output=True, text=True, timeout=timeout, env=run_env,
        )
        if res.returncode != 0:
            raise RuntimeError(f"LibreOffice convert failed ({res.returncode}): {res.stderr}\n{res.stdout}")
    out_file = out_dir / f"{src.stem}.{fmt}"
    if not out_file.exists():
        raise RuntimeError(f"LibreOffice did not produce expected output: {out_file}")
    return out_file


def pdf_to_pngs(pdf_path: Path, out_dir: Path, dpi: int = 150, max_pages: int = 4) -> list[Path]:
    import pymupdf  # type: ignore
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(str(pdf_path))
    paths: list[Path] = []
    for idx in range(min(len(doc), max_pages)):
        p = out_dir / f"{pdf_path.stem}_p{idx + 1}.png"
        doc[idx].get_pixmap(dpi=dpi).save(str(p))
        paths.append(p)
    doc.close()
    return paths


def html_to_png_chrome(html_path: Path, out_png: Path, width: int = 1280, height: int = 900) -> bool:
    chrome = pr.find_chrome()
    if not chrome:
        return False
    out_png.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
         "--force-device-scale-factor=2", f"--window-size={width},{height}",
         "--virtual-time-budget=2500", f"--screenshot={out_png}", html_path.resolve().as_uri()],
        capture_output=True, text=True, timeout=45,
    )
    return res.returncode == 0 and out_png.exists() and out_png.stat().st_size > 0


def stitch_panels(
    panels: list[tuple[str, Path | None]],
    out_png: Path,
    title: str,
    subtitle: str = "",
    max_panel_w: int = 900,
    max_panel_h: int = 1400,
) -> Path | None:
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
    except ImportError:
        return None
    valid = [(lbl, p) for lbl, p in panels if p is not None and p.exists()]
    if not valid:
        return None
    fp = find_cjk_font()
    title_f = ImageFont.truetype(fp, 24) if fp else ImageFont.load_default()
    sub_f = ImageFont.truetype(fp, 15) if fp else ImageFont.load_default()
    lbl_f = ImageFont.truetype(fp, 17) if fp else ImageFont.load_default()
    loaded: list[tuple[str, Image.Image]] = []
    for lbl, p in valid:
        im = Image.open(p)
        if im.mode == "RGBA":
            # 棋盘格背景直观展示透明通道（用于 RGBA 透明图视觉验收）
            bg = Image.new("RGB", im.size, (226, 232, 240))
            bdr = ImageDraw.Draw(bg)
            for y0 in range(0, im.height, 20):
                for x0 in range(0, im.width, 20):
                    if ((x0 // 20) + (y0 // 20)) % 2 == 0:
                        bdr.rectangle([x0, y0, x0 + 19, y0 + 19], fill=(248, 250, 252))
            bg.paste(im, (0, 0), im)
            im = bg
        else:
            im = im.convert("RGB")
        im.thumbnail((max_panel_w, max_panel_h), Image.Resampling.LANCZOS)
        loaded.append((lbl, im))
    pad, header_h, label_h = 20, (74 if subtitle else 50), 34
    total_w = pad + sum(im.width + pad for _, im in loaded)
    total_h = header_h + label_h + max(im.height for _, im in loaded) + pad * 2
    canvas = Image.new("RGB", (total_w, total_h), (241, 245, 249))
    dr = ImageDraw.Draw(canvas)
    dr.rectangle([0, 0, total_w, header_h], fill=(15, 23, 42))
    dr.text((pad, 12), title, fill=(248, 250, 252), font=title_f)
    if subtitle:
        dr.text((pad, 44), subtitle, fill=(148, 163, 184), font=sub_f)
    x, y_lbl, y_img = pad, header_h + 10, header_h + 10 + label_h
    for lbl, im in loaded:
        dr.rectangle([x, y_lbl, x + im.width, y_lbl + label_h - 4], fill=(30, 41, 59))
        dr.text((x + 10, y_lbl + 6), lbl, fill=(226, 232, 240), font=lbl_f)
        dr.rectangle([x - 1, y_img - 1, x + im.width + 1, y_img + im.height + 1], outline=(100, 116, 139), width=2)
        canvas.paste(im, (x, y_img))
        x += im.width + pad
    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out_png))
    return out_png


def stack_vertical(img_paths: list[Path], out_png: Path, gap: int = 12) -> Path | None:
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        return None
    ims = [Image.open(p).convert("RGB") for p in img_paths if p.exists()]
    if not ims:
        return None
    canvas = Image.new("RGB", (max(im.width for im in ims), sum(im.height for im in ims) + gap * (len(ims) - 1)), (226, 232, 240))
    y = 0
    for im in ims:
        canvas.paste(im, (0, y))
        y += im.height + gap
    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out_png))
    return out_png


# ---------------------------------------------------------------------------
# 虚构样件构造器（100% 虚构件号/公司/数据）
# ---------------------------------------------------------------------------

XLSX_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2">
    <font><sz val="11"/><name val="Heiti SC"/></font>
    <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Heiti SC"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF1F2937"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFCBD5E1"/></left><right style="thin"><color rgb="FFCBD5E1"/></right>
      <top style="thin"><color rgb="FFCBD5E1"/></top><bottom style="thin"><color rgb="FFCBD5E1"/></bottom><diagonal/>
    </border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="3">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment wrapText="1" vertical="center"/></xf>
  </cellXfs>
</styleSheet>"""


def build_excel_inline_homograph(path: Path) -> None:
    """场景 1a：无 sharedStrings 的全 inlineStr 合法 OOXML，含同词多义列（套 / 黑）。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>""")
        zf.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        zf.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="多义明细" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        zf.writestr("xl/styles.xml", XLSX_STYLES_XML)
        zf.writestr("xl/worksheets/sheet1.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
  <cols><col min="1" max="1" width="16" customWidth="1"/><col min="2" max="5" width="16" customWidth="1"/><col min="6" max="6" width="46" customWidth="1"/></cols>
  <sheetData>
    <row r="1">
      <c r="A1" s="1" t="inlineStr"><is><t>虚拟件号</t></is></c>
      <c r="B1" s="1" t="inlineStr"><is><t>零件名称</t></is></c>
      <c r="C1" s="1" t="inlineStr"><is><t>计量单位</t></is></c>
      <c r="D1" s="1" t="inlineStr"><is><t>表面处理</t></is></c>
      <c r="E1" s="1" t="inlineStr"><is><t>产品颜色</t></is></c>
      <c r="F1" s="1" t="inlineStr"><is><t>技术备注</t></is></c>
    </row>
    <row r="2">
      <c r="A2" s="2" t="inlineStr"><is><t>DEMO-CA-001</t></is></c>
      <c r="B2" s="2" t="inlineStr"><is><t>套</t></is></c>
      <c r="C2" s="2" t="inlineStr"><is><t>套</t></is></c>
      <c r="D2" s="2" t="inlineStr"><is><t>黑</t></is></c>
      <c r="E2" s="2" t="inlineStr"><is><t>黑</t></is></c>
      <c r="F2" s="2" t="inlineStr"><is><t>前下控制臂橡胶衬套，盐雾试验 720h（符合 ISO 9227）</t></is></c>
    </row>
    <row r="3">
      <c r="A3" s="2" t="inlineStr"><is><t>DEMO-LN-002</t></is></c>
      <c r="B3" s="2" t="inlineStr"><is><t>锁紧螺母</t></is></c>
      <c r="C3" s="2" t="inlineStr"><is><t>件</t></is></c>
      <c r="D3" s="2" t="inlineStr"><is><t>达克罗</t></is></c>
      <c r="E3" s="2" t="inlineStr"><is><t>银灰</t></is></c>
      <c r="F3" s="2" t="inlineStr"><is><t>M12×1.5 性能等级 10 级，拧紧扭矩 85 ±5 N·m</t></is></c>
    </row>
  </sheetData>
  <pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/>
</worksheet>""")


def build_excel_formula_images(path: Path, include_indirect: bool = False, drop_missing_media: bool = False) -> None:
    """
    场景 1b/1c：含共享公式 IF(A2=B2,1,0)、整列 COUNTIF(A:A,"合格")、命名范围 COUNTIF(Status,"合格")、
    WPS DISPIMG + Excel 365 richData 嵌图；可选含跨表动态 INDIRECT（P1-02）或缺媒体（P1-03）。
    """
    sst_items = [
        "检验结果", "判定标准", "技术规格说明", "共享比对", "整列计数", "命名计数", "WPS嵌图", "Excel365嵌图",
        "合格", "不合格",
        "前下控制臂总成（A356-T6），盐雾试验 720h（符合 ISO 9227）",
        "球头销径向间隙 ≤0.15 mm，表面粗糙度 Ra 1.6",
        "超长紧凑备注：热模锻调质处理与全尺寸检验控制计划要求",
        "状态代码", "动态引用", "说明", "待复检", "跨表动态引用样本",
    ]
    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(sst_items)}" uniqueCount="{len(sst_items)}">'
        + "".join(f"<si><t>{s}</t></si>" for s in sst_items) + "</sst>"
    )
    sheet2_rel = '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>' if include_indirect else ""
    sheet2_def = '<sheet name="Data" sheetId="2" r:id="rId2"/>' if include_indirect else ""
    sheet2_ct = '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' if include_indirect else ""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  {sheet2_ct}
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
  <Override PartName="/xl/metadata.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheetMetadata+xml"/>
  <Override PartName="/xl/richData/rdrichvalue.xml" ContentType="application/vnd.ms-excel.rdrichvalue+xml"/>
  <Override PartName="/xl/richData/rdrichvaluestructure.xml" ContentType="application/vnd.ms-excel.rdrichvaluestructure+xml"/>
  <Override PartName="/xl/richData/richValueRel.xml" ContentType="application/vnd.ms-excel.richvaluerel+xml"/>
</Types>""")
        zf.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        zf.writestr("xl/workbook.xml", f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="质检汇总" sheetId="1" r:id="rId1"/>{sheet2_def}</sheets>
  <definedNames><definedName name="Status">质检汇总!$B$2:$B$4</definedName></definedNames>
</workbook>""")
        zf.writestr("xl/_rels/workbook.xml.rels", f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  {sheet2_rel}
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
  <Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId5" Type="http://www.wps.cn/officeDocument/2020/cellImage" Target="cellimages.xml"/>
  <Relationship Id="rId6" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sheetMetadata" Target="metadata.xml"/>
  <Relationship Id="rId7" Type="http://schemas.microsoft.com/office/2017/06/relationships/rdRichValue" Target="richData/rdrichvalue.xml"/>
  <Relationship Id="rId8" Type="http://schemas.microsoft.com/office/2017/06/relationships/rdRichValueStructure" Target="richData/rdrichvaluestructure.xml"/>
  <Relationship Id="rId9" Type="http://schemas.microsoft.com/office/2022/10/relationships/richValueRel" Target="richData/richValueRel.xml"/>
</Relationships>""")
        zf.writestr("xl/styles.xml", XLSX_STYLES_XML)
        zf.writestr("xl/sharedStrings.xml", sst_xml)
        zf.writestr("xl/worksheets/sheet1.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
  <cols><col min="1" max="2" width="14" customWidth="1"/><col min="3" max="3" width="44" customWidth="1"/><col min="4" max="8" width="14" customWidth="1"/></cols>
  <sheetData>
    <row r="1">
      <c r="A1" s="1" t="s"><v>0</v></c><c r="B1" s="1" t="s"><v>1</v></c><c r="C1" s="1" t="s"><v>2</v></c>
      <c r="D1" s="1" t="s"><v>3</v></c><c r="E1" s="1" t="s"><v>4</v></c><c r="F1" s="1" t="s"><v>5</v></c>
      <c r="G1" s="1" t="s"><v>6</v></c><c r="H1" s="1" t="s"><v>7</v></c>
    </row>
    <row r="2">
      <c r="A2" s="2" t="s"><v>8</v></c><c r="B2" s="2" t="s"><v>8</v></c><c r="C2" s="2" t="s"><v>10</v></c>
      <c r="D2" s="2"><f t="shared" ref="D2:D4" si="0">IF(A2=B2,1,0)</f><v>1</v></c>
      <c r="E2" s="2"><f>COUNTIF(A:A,"合格")</f><v>2</v></c>
      <c r="F2" s="2"><f>COUNTIF(Status,"合格")</f><v>3</v></c>
      <c r="G2" s="2" t="str"><f>_xlfn.DISPIMG("ID_IMG_1",1)</f><v>ID_IMG_1</v></c>
      <c r="H2" s="2" t="e" vm="1"><v>#VALUE!</v></c>
    </row>
    <row r="3">
      <c r="A3" s="2" t="s"><v>8</v></c><c r="B3" s="2" t="s"><v>8</v></c><c r="C3" s="2" t="s"><v>11</v></c>
      <c r="D3" s="2"><f t="shared" si="0"/><v>1</v></c>
      <c r="G3" s="2" t="str"><f>_xlfn.DISPIMG("ID_IMG_2",1)</f><v>ID_IMG_2</v></c>
      <c r="H3" s="2" t="e" vm="2"><v>#VALUE!</v></c>
    </row>
    <row r="4">
      <c r="A4" s="2" t="s"><v>9</v></c><c r="B4" s="2" t="s"><v>8</v></c><c r="C4" s="2" t="s"><v>12</v></c>
      <c r="D4" s="2"><f t="shared" si="0"/><v>0</v></c>
    </row>
  </sheetData>
  <pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/>
</worksheet>""")
        if include_indirect:
            zf.writestr("xl/worksheets/sheet2.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
  <cols><col min="1" max="3" width="24" customWidth="1"/></cols>
  <sheetData>
    <row r="1"><c r="A1" s="1" t="s"><v>13</v></c><c r="B1" s="1" t="s"><v>14</v></c><c r="C1" s="1" t="s"><v>15</v></c></row>
    <row r="2"><c r="A2" s="2" t="s"><v>16</v></c><c r="B2" s="2"><f>INDIRECT("Data!A"&amp;2)</f><v>待复检</v></c><c r="C2" s="2" t="s"><v>17</v></c></row>
  </sheetData>
  <pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/>
</worksheet>""")
        zf.writestr("xl/cellimages.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<etc:cellImages xmlns:etc="http://www.wps.cn/officeDocument/2017/etCustomData" xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="1" name="ID_IMG_1"/></xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId1"/></xdr:blipFill></xdr:pic></etc:cellImage>
  <etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="2" name="ID_IMG_2"/></xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId2"/></xdr:blipFill></xdr:pic></etc:cellImage>
</etc:cellImages>""")
        zf.writestr("xl/_rels/cellimages.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image2.png"/></Relationships>')
        zf.writestr("xl/metadata.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<metadata xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:xlrd="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata">
  <metadataTypes count="1"><metadataType name="XLRICHVALUE" minSupportedVersion="120000" copy="1" pasteAll="1" pasteValues="1" merge="1" splitFirst="1" rowColShift="1" clearFormats="1" clearComments="1" assign="1" coerce="1"/></metadataTypes>
  <futureMetadata name="XLRICHVALUE" count="2">
    <bk><extLst><ext uri="{3e2802c4-a4d2-4d8b-9148-e3be6c30e623}"><xlrd:rvb i="0"/></ext></extLst></bk>
    <bk><extLst><ext uri="{3e2802c4-a4d2-4d8b-9148-e3be6c30e623}"><xlrd:rvb i="1"/></ext></extLst></bk>
  </futureMetadata>
  <valueMetadata count="2"><bk><rc t="1" v="0"/></bk><bk><rc t="1" v="1"/></bk></valueMetadata>
</metadata>""")
        zf.writestr("xl/richData/rdrichvaluestructure.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><rvStructures xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="1"><s t="_localImage"><k n="_rvRel:LocalImageIdentifier" t="i"/><k n="CalcOrigin" t="i"/></s></rvStructures>')
        zf.writestr("xl/richData/rdrichvalue.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><rvData xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="2"><rv s="0"><v>0</v><v>5</v></rv><rv s="0"><v>1</v><v>5</v></rv></rvData>')
        zf.writestr("xl/richData/richValueRel.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><richValueRels xmlns="http://schemas.microsoft.com/office/spreadsheetml/2022/richvaluerel" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><rel r:id="rId1"/><rel r:id="rId2"/></richValueRels>')
        zf.writestr("xl/richData/_rels/richValueRel.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image3.png"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image4.png"/></Relationships>')
        zf.writestr("xl/media/image1.png", make_valid_png_bytes(120, 80, (37, 99, 235), "WPS-1"))
        if not drop_missing_media:
            zf.writestr("xl/media/image2.png", make_valid_png_bytes(120, 80, (22, 163, 74), "WPS-2"))
        zf.writestr("xl/media/image3.png", make_valid_png_bytes(120, 80, (217, 119, 6), "365-1"))
        if not drop_missing_media:
            zf.writestr("xl/media/image4.png", make_valid_png_bytes(120, 80, (147, 51, 234), "365-2"))


def build_word_full_boundary(path: Path) -> None:
    """
    场景 2：拆碎 Run + 加粗 + 超链接 + 页码/图号/跨段复杂域 + 混合 Run(w:br) + 块级/行内 w:sdt +
    嵌套表格 + 页眉页脚 + mc:AlternateContent 文本框(含件号多段保护) + 嵌入图片。
    """
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>
  <Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>
</Types>""")
        zf.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        zf.writestr("word/_rels/document.xml.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdSty" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rIdHdr" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>
  <Relationship Id="rIdFtr" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>
  <Relationship Id="rIdLink" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.com/spec-iso-9227" TargetMode="External"/>
  <Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
</Relationships>""")
        zf.writestr("word/styles.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="Heiti SC"/><w:sz w:val="21"/></w:rPr></w:rPrDefault></w:docDefaults></w:styles>')
        zf.writestr("word/header1.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:rPr><w:color w:val="475569"/><w:sz w:val="18"/></w:rPr><w:t>示例工业制造有限公司 — 虚拟件号 DEMO-CA-001 技术规格书</w:t></w:r></w:p></w:hdr>')
        zf.writestr("word/footer1.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p>
    <w:r><w:t xml:space="preserve">受控示例文档 — 第 </w:t></w:r>
    <w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>
    <w:r><w:t xml:space="preserve"> 页 / 共 </w:t></w:r>
    <w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> NUMPAGES </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>
    <w:r><w:t xml:space="preserve"> 页</w:t></w:r>
  </w:p>
</w:ftr>""")
        zf.writestr("word/document.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document
  xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
  xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
  xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
  xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"
  xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
  xmlns:wp14="http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing"
  xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
  xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"
  xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
  xmlns:v="urn:schemas-microsoft-com:vml"
  mc:Ignorable="w14 wp14">
  <w:body>
    <w:p><w:r><w:rPr><w:b/><w:sz w:val="30"/><w:color w:val="0F172A"/></w:rPr><w:t>汽车底盘前下控制臂总成技术协议</w:t></w:r></w:p>
    <!-- P1-04 块级 w:sdt 与普通 p1 绝不能 locator 冲突 -->
    <w:sdt><w:sdtContent><w:p><w:r><w:rPr><w:b/><w:color w:val="B45309"/></w:rPr><w:t>控件警示：请勿修改受控件号</w:t></w:r></w:p></w:sdtContent></w:sdt>
    <w:p>
      <w:r><w:t>前下</w:t></w:r><w:proofErr w:type="spellStart"/><w:r><w:t>控制臂</w:t></w:r><w:proofErr w:type="spellEnd"/>
      <w:r><w:t>总成采用 </w:t></w:r>
      <w:r><w:rPr><w:b/><w:color w:val="B91C1C"/></w:rPr><w:t>A356-T6 压铸铝合金</w:t></w:r>
      <w:r><w:t>，盐雾试验 720h 须符合 </w:t></w:r>
      <w:hyperlink r:id="rIdLink" w:history="1"><w:r><w:rPr><w:color w:val="1D4ED8"/><w:u w:val="single"/></w:rPr><w:t>ISO 9227 耐腐蚀规范</w:t></w:r></w:hyperlink>
      <w:r><w:t>。</w:t></w:r>
    </w:p>
    <!-- P1-04 行内 w:sdt 含受保护件号 ABC-123 + P1-06 混合 Run 含 w:br -->
    <w:p>
      <w:r><w:t>零件编号：</w:t></w:r>
      <w:sdt><w:sdtContent><w:r><w:rPr><w:b/></w:rPr><w:t>ABC-123</w:t></w:r></w:sdtContent></w:sdt>
    </w:p>
    <w:p><w:r><w:t>混合行首：首件检验</w:t><w:br/><w:t>混合行尾：全尺寸检验</w:t></w:r></w:p>
    <!-- P1-06 跨段复杂域（TOC 示例，第二段缓存文字严禁进入翻译） -->
    <w:p>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>目录缓存第一项</w:t></w:r>
    </w:p>
    <w:p><w:r><w:t>目录缓存跨段第二项</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>
    <w:p>
      <w:r><w:t xml:space="preserve">图 </w:t></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> SEQ Figure \\* ARABIC </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:t>：橡胶衬套与球头销压装示意图（直径 Ø42.0 ±0.05 mm）</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="1600000" cy="760000"/><wp:docPr id="1" name="DemoPartImg"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="image1.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rIdImg1"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1600000" cy="760000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>
    </w:p>
    <w:tbl>
      <w:tblPr><w:tblW w:w="9000" w:type="dxa"/><w:tblBorders><w:top w:val="single" w:sz="6" w:color="334155"/><w:left w:val="single" w:sz="6" w:color="334155"/><w:bottom w:val="single" w:sz="6" w:color="334155"/><w:right w:val="single" w:sz="6" w:color="334155"/><w:insideH w:val="single" w:sz="4" w:color="CBD5E1"/><w:insideV w:val="single" w:sz="4" w:color="CBD5E1"/></w:tblBorders></w:tblPr>
      <w:tblGrid><w:gridCol w:w="2400"/><w:gridCol w:w="6600"/></w:tblGrid>
      <w:tr><w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>检测项目</w:t></w:r></w:p></w:tc><w:tc><w:tcPr><w:tcW w:w="6600" w:type="dxa"/></w:tcPr><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>技术指标与嵌套明细</w:t></w:r></w:p></w:tc></w:tr>
      <w:tr>
        <w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>紧固与热处理</w:t></w:r></w:p></w:tc>
        <w:tc><w:tcPr><w:tcW w:w="6600" w:type="dxa"/></w:tcPr>
          <w:p><w:r><w:t>子项检验标准如下：</w:t></w:r></w:p>
          <w:tbl>
            <w:tblPr><w:tblW w:w="6200" w:type="dxa"/><w:tblBorders><w:top w:val="single" w:sz="4" w:color="64748B"/><w:left w:val="single" w:sz="4" w:color="64748B"/><w:bottom w:val="single" w:sz="4" w:color="64748B"/><w:right w:val="single" w:sz="4" w:color="64748B"/><w:insideH w:val="single" w:sz="4" w:color="CBD5E1"/><w:insideV w:val="single" w:sz="4" w:color="CBD5E1"/></w:tblBorders></w:tblPr>
            <w:tblGrid><w:gridCol w:w="2200"/><w:gridCol w:w="4000"/></w:tblGrid>
            <w:tr><w:tc><w:tcPr><w:tcW w:w="2200" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>拧紧扭矩</w:t></w:r></w:p></w:tc><w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>85 ±5 N·m（M12×1.5 锁紧螺母）</w:t></w:r></w:p></w:tc></w:tr>
            <w:tr><w:tc><w:tcPr><w:tcW w:w="2200" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>调质处理</w:t></w:r></w:p></w:tc><w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>42CrMo 锻件，硬度 HRC 28-32</w:t></w:r></w:p></w:tc></w:tr>
          </w:tbl><w:p/>
        </w:tc>
      </w:tr>
    </w:tbl>
    <!-- P1-05 文本框多段：第一段待译「件号」，tab 屏障后第二段受保护编码「ABC-123」，Fallback 绝不可清空 ABC-123 -->
    <w:p>
      <w:r>
        <mc:AlternateContent>
          <mc:Choice Requires="wps">
            <w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="5200000" cy="640000"/><wp:docPr id="2" name="AlertTextBox"/><a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="5200000" cy="640000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="FEF3C7"/></a:solidFill><a:ln w="12700"><a:solidFill><a:srgbClr val="D97706"/></a:solidFill></a:ln></wps:spPr><wps:txbx><w:txbxContent><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>件号</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>ABC-123</w:t></w:r></w:p></w:txbxContent></wps:txbx><wps:bodyPr wrap="square" lIns="91440" tIns="45720" rIns="91440" bIns="45720"/></wps:wsp></a:graphicData></a:graphic></wp:inline></w:drawing>
          </mc:Choice>
          <mc:Fallback>
            <w:pict><v:shape id="TextBoxFallback1" style="width:390pt;height:48pt" fillcolor="#FEF3C7" strokecolor="#D97706"><v:textbox><w:txbxContent><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>件号</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>ABC-123</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict>
          </mc:Fallback>
        </mc:AlternateContent>
      </w:r>
    </w:p>
    <w:sectPr><w:headerReference w:type="default" r:id="rIdHdr"/><w:footerReference w:type="default" r:id="rIdFtr"/></w:sectPr>
  </w:body>
</w:document>""")
        zf.writestr("word/media/image1.png", make_valid_png_bytes(280, 140, (30, 64, 175), "DEMO-CA-001 BUSHING"))


def build_pdf_multiscenario(path: Path) -> None:
    import pymupdf  # type: ignore
    doc = pymupdf.open()
    fp, fn = find_cjk_font(), "cjkf"
    for _ in range(4):
        doc.new_page(width=595, height=842)

    def _ins(p, rect, text, fs=11, color=(0.08, 0.1, 0.14)):
        if fp:
            p.insert_font(fontname=fn, fontfile=fp)
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname=fn, fontsize=fs, color=color)
        else:
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname="china-s", fontsize=fs, color=color)

    p1 = doc[0]
    _ins(p1, (50, 50, 540, 110), "汽车底盘前下控制臂技术手册（虚构样件 DEMO-CA-001）", 17)
    _ins(p1, (50, 120, 540, 210), "本手册定义压铸铝合金 A356-T6 控制臂总成的设计要求、表面阴极电泳工艺、盐雾试验 720h（符合 ISO 9227）与全尺寸检验流程。", 11)
    lr1 = pymupdf.Rect(50, 230, 340, 255)
    _ins(p1, tuple(lr1), "跳转至第 3 页：关键性能与公差参数表 ->", 11, (0.1, 0.3, 0.8))
    p1.insert_link({"kind": pymupdf.LINK_GOTO, "from": lr1, "page": 2, "to": pymupdf.Point(50, 50)})
    lr2 = pymupdf.Rect(50, 265, 350, 290)
    _ins(p1, tuple(lr2), "外部标准参考：ISO 9227 腐蚀试验说明", 11, (0.1, 0.3, 0.8))
    p1.insert_link({"kind": pymupdf.LINK_URI, "from": lr2, "uri": "https://example.com/iso-9227"})

    p2 = doc[1]
    _ins(p2, (50, 45, 540, 80), "第 2 章 材料、公差与防锈要求", 15)
    _ins(p2, (50, 95, 540, 190), "1. 球头销孔径 Ø42.0 ±0.05 mm，表面粗糙度 Ra 1.6，须彻底去毛刺。\n2. 橡胶衬套动静刚度比满足主机厂规范，疲劳寿命 ≥500,000 次循环。", 11)
    tiny_rect = pymupdf.Rect(50, 220, 138, 236)
    p2.draw_rect(tiny_rect, color=(0.8, 0.2, 0.2), width=0.8)
    _ins(p2, (52, 221, 136, 235), "前下控制臂总成全尺寸检验与疲劳寿命控制计划复核专用注记", 5.5)

    p3 = doc[2]
    _ins(p3, (50, 45, 540, 80), "第 3 章 关键参数与检验对照表", 15)
    table_rows = [
        ["编号", "检测项目", "标准要求", "抽检频次", "判定依据"],
        ["1", "球头销径向间隙", "≤0.15 mm", "首件检验", "全检"],
        ["2", "拧紧扭矩", "85 ±5 N·m", "每批 5 件", "控制计划"],
        ["3", "盐雾试验", "≥720h（ISO 9227）", "每季度", "特殊特性"],
        ["4", "表面粗糙度", "Ra 1.6", "每班首检", "全尺寸检验"],
        ["5", "调质硬度", "HRC 28-32", "每炉 3 件", "42CrMo"],
    ]
    col_x, y = [50, 95, 225, 360, 450, 545], 95
    for r_vals in table_rows:
        for ci, val in enumerate(r_vals):
            cell = pymupdf.Rect(col_x[ci], y, col_x[ci + 1], y + 30)
            p3.draw_rect(cell, color=(0.3, 0.35, 0.45), width=0.6)
            _ins(p3, (cell.x0 + 3, cell.y0 + 6, cell.x1 - 3, cell.y1 - 2), val, 9.5)
        y += 30

    p4 = doc[3]
    _ins(p4, (50, 45, 540, 80), "第 4 章 结构示意图与装配说明", 15)
    p4.insert_image(pymupdf.Rect(50, 100, 320, 260), stream=make_valid_png_bytes(320, 180, (30, 58, 138), "DEMO-CA-001 VIEW"))
    _ins(p4, (340, 105, 545, 260), "装配须使用尼龙锁紧螺母 M12×1.5，涂抹防松胶后按规定拧紧扭矩锁紧。", 10.5)
    br = pymupdf.Rect(50, 290, 260, 315)
    _ins(p4, tuple(br), "<- 返回第 1 页目录", 10.5, (0.1, 0.3, 0.8))
    p4.insert_link({"kind": pymupdf.LINK_GOTO, "from": br, "page": 0, "to": pymupdf.Point(50, 50)})

    doc.set_toc([[1, "1. 封面与总览", 1], [1, "2. 材料、公差与防锈要求", 2], [1, "3. 关键参数与检验对照表", 3], [1, "4. 结构示意图与装配说明", 4]])
    doc.save(str(path), deflate=True)
    doc.close()


def build_pdf_adjacent_locked(path: Path) -> None:
    """P1-07 复现样件：12pt 紧邻行（dy=10/11/12/14pt 触发重叠保护；dy=26pt 安全替换），确保锁定数字 12345 零丢失。"""
    import pymupdf  # type: ignore
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=560)
    page.insert_text((50, 42), "P1-07 Adjacent Locked Number Guard Test (12pt baseline gaps)", fontsize=13, fontname="helv")
    y = 95
    for idx, dy in enumerate((10, 11, 12, 14, 26), 1):
        code = f"1234{idx}"
        page.insert_text((50, y), f"Warning label {idx}", fontsize=12, fontname="helv", color=(0.7, 0.1, 0.1))
        page.insert_text((50, y + dy), code, fontsize=12, fontname="helv", color=(0.05, 0.25, 0.7))
        page.insert_text((280, y + 4), f"[dy={dy}pt -> locked {code}]", fontsize=9.5, fontname="helv", color=(0.35, 0.4, 0.45))
        y += 82
    doc.save(str(path), deflate=True)
    doc.close()


def build_pdf_50pages(path: Path) -> None:
    import pymupdf  # type: ignore
    doc = pymupdf.open()
    fp, fn = find_cjk_font(), "cjkf"
    img_bytes = make_valid_png_bytes(260, 150, (15, 118, 110), "FIG-P38")
    scan_bytes = make_valid_png_bytes(500, 700, (245, 245, 245), "SCANNED-P50")

    def _ins(p, rect, text, fs=10):
        if fp:
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname=fn, fontsize=fs)
        else:
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname="china-s", fontsize=fs)

    for page_no in range(1, 51):
        p = doc.new_page(width=595, height=842)
        if fp:
            p.insert_font(fontname=fn, fontfile=fp)
        if page_no == 1:
            _ins(p, (80, 300, 500, 380), "大型底盘制造工艺手册（50页测试样件）", 20)
        elif page_no == 2:
            _ins(p, (60, 80, 520, 260), "目录\n1. 总则 ...... 3\n2. 密表规范 ...... 27\n3. 图文装配 ...... 38", 12)
        elif page_no == 27:
            _ins(p, (40, 30, 540, 55), "第 27 页：高密度质量控制计划参数矩阵", 13)
            for r in range(12):
                for c in range(4):
                    x0, y0 = 40 + c * 128, 70 + r * 55
                    p.draw_rect(pymupdf.Rect(x0 - 2, y0 - 2, x0 + 122, y0 + 50), color=(0.4, 0.4, 0.4), width=0.5)
                    _ins(p, (x0, y0, x0 + 120, y0 + 48), f"项{r + 1}-{c + 1}：公差 ±0.05 mm 球头销控制计划", 8.5)
        elif page_no == 38:
            _ins(p, (40, 35, 540, 65), "第 38 页：图文混排装配与检验说明", 14)
            p.insert_image(pymupdf.Rect(40, 80, 270, 220), stream=img_bytes)
            p.insert_image(pymupdf.Rect(300, 80, 530, 220), stream=img_bytes)
            for idx in range(6):
                _ins(p, (40, 245 + idx * 80, 540, 315 + idx * 80), f"图文说明 {idx + 1}：橡胶衬套压装力 ≥12 kN，盐雾试验 720h（ISO 9227）。", 10.5)
        elif page_no == 50:
            p.insert_image(pymupdf.Rect(40, 40, 555, 800), stream=scan_bytes)
        else:
            _ins(p, (50, 45, 540, 75), f"第 {page_no} 页：底盘零部件通用制造与检验条款", 13)
            for idx in range(5):
                _ins(p, (50, 95 + idx * 120, 540, 195 + idx * 120),
                     f"条款 {page_no}.{idx + 1}：前下控制臂总成（件号 DEMO-CA-{page_no:03d}）采用压铸铝合金 A356-T6，执行首件检验与全尺寸检验，拧紧扭矩 85 ±5 N·m。", 10.5)
    doc.save(str(path), deflate=True)
    doc.close()


def build_test_images(out_dir: Path) -> dict[str, Path]:
    """场景 4：构造 5 张清晰工业测试 PNG（尺寸图、3×重复爆炸图、RGBA 透明边白底铭牌、斜线压字图、宣传图）。"""
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
    out_dir.mkdir(parents=True, exist_ok=True)
    fp = find_cjk_font()
    f_lg = ImageFont.truetype(fp, 34) if fp else ImageFont.load_default()
    f_md = ImageFont.truetype(fp, 26) if fp else ImageFont.load_default()
    f_sm = ImageFont.truetype(fp, 22) if fp else ImageFont.load_default()
    paths: dict[str, Path] = {}

    # 图 1：尺寸线紧贴汉字零件图
    im1 = Image.new("RGB", (1100, 720), (255, 255, 255))
    d1 = ImageDraw.Draw(im1)
    d1.rectangle([20, 20, 1080, 700], outline=(30, 41, 59), width=3)
    d1.rectangle([240, 220, 760, 460], outline=(15, 23, 42), width=4)
    d1.ellipse([310, 290, 410, 390], outline=(15, 23, 42), width=4)
    d1.ellipse([610, 290, 710, 390], outline=(15, 23, 42), width=4)
    d1.line([(240, 165), (760, 165)], fill=(29, 78, 216), width=2)
    d1.line([(240, 155), (240, 220)], fill=(29, 78, 216), width=2)
    d1.line([(760, 155), (760, 220)], fill=(29, 78, 216), width=2)
    d1.text((420, 128), "180.0 ±0.05", fill=(29, 78, 216), font=f_md)
    d1.text((285, 410), "Ø42.0 H7", fill=(29, 78, 216), font=f_md)
    d1.text((620, 410), "Ra 1.6", fill=(29, 78, 216), font=f_md)
    d1.text((60, 60), "前下控制臂安装孔", fill=(15, 23, 42), font=f_md)
    d1.line([(270, 90), (340, 290)], fill=(71, 85, 105), width=2)
    d1.text((790, 250), "去毛刺倒角", fill=(15, 23, 42), font=f_md)
    d1.text((790, 520), "表面阴极电泳处理", fill=(15, 23, 42), font=f_md)
    d1.text((60, 620), "未注公差按 ISO 2768-mK", fill=(15, 23, 42), font=f_sm)
    p1 = out_dir / "img1_dim_drawing.png"; im1.save(str(p1)); paths["dim_drawing"] = p1

    # 图 2：3×重复「锁紧螺母」爆炸图
    im2 = Image.new("RGB", (1100, 720), (255, 255, 255))
    d2 = ImageDraw.Draw(im2)
    d2.rectangle([20, 20, 1080, 700], outline=(30, 41, 59), width=3)
    d2.text((40, 35), "悬架连接件爆炸示意图", fill=(15, 23, 42), font=f_lg)
    for (nx, ny), (lx, ly) in zip([(260, 200), (800, 240), (320, 540)], [(70, 140), (820, 130), (70, 560)]):
        d2.regular_polygon((nx, ny, 28), 6, outline=(15, 23, 42), fill=(226, 232, 240))
        d2.ellipse([nx - 12, ny - 12, nx + 12, ny + 12], fill=(255, 255, 255), outline=(15, 23, 42), width=2)
        d2.line([(lx + 90, ly + 20), (nx - 25, ny)], fill=(100, 116, 139), width=2)
        d2.text((lx, ly), "锁紧螺母", fill=(15, 23, 42), font=f_md)
    d2.rectangle([470, 310, 630, 420], fill=(203, 213, 225), outline=(15, 23, 42), width=3)
    d2.text((760, 450), "橡胶衬套", fill=(15, 23, 42), font=f_md)
    d2.text((760, 560), "DIN 985", fill=(29, 78, 216), font=f_md)
    p2 = out_dir / "img2_exploded_3x.png"; im2.save(str(p2)); paths["exploded_3x"] = p2

    # 图 3（P1-08 增强）：带真正 RGBA 透明外框（alpha=0）的白底工业铭牌
    im3 = Image.new("RGBA", (1040, 600), (0, 0, 0, 0))
    d3 = ImageDraw.Draw(im3)
    d3.rounded_rectangle([35, 35, 1005, 565], radius=22, fill=(255, 255, 255, 255), outline=(15, 23, 42, 255), width=4)
    d3.line([(35, 130), (1005, 130)], fill=(15, 23, 42, 255), width=3)
    d3.text((70, 62), "示例工业制造有限公司合格铭牌", fill=(15, 23, 42, 255), font=f_lg)
    d3.rectangle([65, 160, 455, 240], outline=(148, 163, 184, 255), width=2)
    d3.text((85, 184), "DEMO-CA-001", fill=(185, 28, 28, 255), font=f_md)
    d3.rectangle([515, 160, 945, 240], outline=(148, 163, 184, 255), width=2)
    d3.text((545, 184), "A356-T6 / ISO 9227", fill=(29, 78, 216, 255), font=f_md)
    d3.text((80, 290), "前下控制臂总成", fill=(15, 23, 42, 255), font=f_md)
    d3.text((80, 370), "阴极电泳 ≥720h", fill=(15, 23, 42, 255), font=f_md)
    d3.text((80, 450), "拧紧扭矩 85 ±5 Nm", fill=(15, 23, 42, 255), font=f_md)
    p3 = out_dir / "img3_nameplate_rgba.png"; im3.save(str(p3), format="PNG"); paths["nameplate"] = p3

    # 图 4：斜线剖面线压零件轮廓图
    im4 = Image.new("RGB", (1000, 620), (255, 255, 255))
    d4 = ImageDraw.Draw(im4)
    d4.rectangle([60, 60, 940, 420], outline=(15, 23, 42), width=4)
    for offset in range(-420, 960, 14):
        d4.line([(60 + offset, 60), (60 + offset + 360, 420)], fill=(120, 130, 145), width=2)
    d4.ellipse([200, 110, 780, 370], outline=(15, 23, 42), width=4)
    d4.text((180, 160), "热模锻件剖面区", fill=(15, 23, 42), font=f_lg)
    d4.text((480, 280), "局部高频淬火区", fill=(15, 23, 42), font=f_lg)
    d4.text((80, 490), "底部安全区去毛刺合格", fill=(15, 23, 42), font=f_md)
    p4 = out_dir / "img4_hatch_overlap.png"; im4.save(str(p4)); paths["hatch_overlap"] = p4

    # 图 5：工业宣传图
    im5 = Image.new("RGB", (1100, 700), (248, 250, 252))
    d5 = ImageDraw.Draw(im5)
    d5.rectangle([0, 0, 1100, 120], fill=(15, 23, 42))
    d5.text((45, 38), "高耐久汽车底盘控制臂总成", fill=(255, 255, 255), font=f_lg)
    d5.rounded_rectangle([60, 170, 520, 590], radius=16, fill=(226, 232, 240), outline=(51, 65, 85), width=3)
    d5.polygon([(140, 500), (280, 230), (450, 480)], fill=(100, 116, 139), outline=(15, 23, 42))
    for cx, cy in ((280, 240), (150, 500), (450, 480)):
        d5.ellipse([cx - 40, cy - 40, cx + 40, cy + 40], fill=(30, 64, 175), outline=(15, 23, 42), width=3)
    d5.text((580, 190), "压铸铝合金轻量化结构", fill=(15, 23, 42), font=f_md)
    d5.text((580, 280), "盐雾试验 ≥720h（ISO 9227）", fill=(15, 23, 42), font=f_md)
    d5.text((580, 370), "动静刚度比精准调校", fill=(15, 23, 42), font=f_md)
    d5.text((580, 460), "疲劳寿命 500,000 次循环", fill=(15, 23, 42), font=f_md)
    p5 = out_dir / "img5_promo_poster.png"; im5.save(str(p5)); paths["promo_poster"] = p5
    return paths


# ---------------------------------------------------------------------------
# 场景 1：Excel 全边界 + Codex P0-01 / P1-01 / P1-02 / P1-03 / P1-11
# ---------------------------------------------------------------------------

def run_scenario_1_excel(work_dir: Path, visual_dir: Path | None, env: dict) -> dict:
    sdir = work_dir / "s1_excel"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S1_excel", "checks": []}

    # 1a: inlineStr + 同词多义列 + P1-01 拒复用 DB + P1-11 二次改 extra_terms
    f_inline = sdir / "inline_homograph.xlsx"
    build_excel_inline_homograph(f_inline)
    db_in = sdir / "inline.sqlite"
    st_in = ax.extract_xlsx(f_inline, db_in, packs, "en", {"达克罗": "Dacromet"})
    assert st_in["extracted"] == 18
    in_trans = {
        "多义明细!A1": "Part No.", "多义明细!B1": "Part Name", "多义明细!C1": "Unit",
        "多义明细!D1": "Surface Treatment", "多义明细!E1": "Color", "多义明细!F1": "Technical Notes",
        "多义明细!B2": "Sleeve", "多义明细!C2": "Set", "多义明细!D2": "Black Oxide", "多义明细!E2": "Black",
        "多义明细!F2": 'Front Lower Control Arm Rubber Bushing, Salt Spray Test 720h (per <x id="P1"/>)',
        "多义明细!B3": "Lock Nut", "多义明细!C3": "PCS", "多义明细!D3": "Dacromet", "多义明细!E3": "Silver Gray",
        "多义明细!F3": '<x id="P1"/> Property Class 10, Tightening Torque 85 ±5 N·m',
    }
    b_in = mf.next_batch(db_in, 50, None)
    oj = sdir / "inline_out.json"
    oj.write_text(json.dumps(_batch_payload(b_in, [
        {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": in_trans[u["locator"]]}
        for u in b_in["units"] if u["locator"] in in_trans
    ]), ensure_ascii=False), encoding="utf-8")
    assert mf.commit_batch(db_in, oj)["committed"] == len(in_trans)
    # P1-11: 第二次改自定义译名 {"达克罗": "Zinc Flake"} -> 必须失效旧缓存、清空旧 tgt_text，且 attempt_no 绝不归零
    ax.extract_xlsx(f_inline, db_in, packs, "en", {"达克罗": "Zinc Flake"})
    conn_in = mf.open_db(db_in)
    r_d3 = conn_in.execute("SELECT status, tgt_text, attempt_no, active_batch_id FROM items WHERE locator='多义明细!D3'").fetchone()
    conn_in.close()
    assert r_d3["status"] == "pending" and r_d3["tgt_text"] is None and int(r_d3["attempt_no"]) == 1 and r_d3["active_batch_id"] == ""
    # 迟到旧批次 b_in 必须被拒绝
    try:
        mf.commit_batch(db_in, oj)
        raise AssertionError("P1-11 stale glossary_version batch must be rejected!")
    except RuntimeError:
        pass
    # 重新翻完 D3 及受版本影响的项供视觉比对（新 attempt_no 必单调递增为 2）
    in_trans["多义明细!D3"] = "Zinc Flake"
    b_in2 = mf.next_batch(db_in, 50, None)
    assert all(int(u["attempt_no"]) == 2 for u in b_in2["units"] if u["locator"] in in_trans)
    oj.write_text(json.dumps(_batch_payload(b_in2, [
        {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": in_trans[u["locator"]]}
        for u in b_in2["units"] if u["locator"] in in_trans
    ]), ensure_ascii=False), encoding="utf-8")
    assert mf.commit_batch(db_in, oj)["failed"] == 0
    report["checks"].append("1a_inline_homograph_and_p1_11_extra_terms_invalidation_ok")

    out_inline = sdir / "inline_translated.xlsx"
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        # P0-01: 同路径与软链拒写且原件哈希零变动
        orig_sha = pr.sha256_file(f_inline)
        sym_in = sdir / "sym_inline.xlsx"
        sym_in.symlink_to(f_inline)
        for bad in (f_inline, sym_in):
            try:
                ax.apply_xlsx(f_inline, db_in, bad)
                raise AssertionError("P0-01 apply_xlsx must block samefile/symlink")
            except RuntimeError:
                pass
        assert pr.sha256_file(f_inline) == orig_sha
        ap_in = ax.apply_xlsx(f_inline, db_in, out_inline)
        assert ap_in["cells_applied"] == len(in_trans)
        report["checks"].append("1a_p0_01_and_inline_apply_ok")
    else:
        try:
            ax.apply_xlsx(f_inline, db_in, out_inline)
            raise AssertionError("apply_xlsx must refuse without lxml")
        except RuntimeError:
            report["checks"].append("1a_no_lxml_refusal_ok")

    # 1b-1: 共享公式 + 整列 COUNTIF(A:A) + 命名范围 Status + WPS DISPIMG + Excel 365 richData
    f_fm = sdir / "formula_images.xlsx"
    build_excel_formula_images(f_fm, include_indirect=False, drop_missing_media=False)
    # P1-01: 尝试复用 db_in 抽取 f_fm 必须报错拒绝！
    try:
        ax.extract_xlsx(f_fm, db_in, packs, "en", {})
        raise AssertionError("P1-01 must refuse reusing Excel DB for another workbook")
    except RuntimeError:
        report["checks"].append("1b_p1_01_single_source_guard_ok")

    db_fm = sdir / "formula.sqlite"
    st_fm = ax.extract_xlsx(f_fm, db_fm, packs, "en", {})
    assert st_fm["unsafe_dynamic_formulas"] is False
    assert st_fm["dispimg_ownership"] == {"质检汇总!G2": "media/image1.png", "质检汇总!G3": "media/image2.png"}
    assert st_fm["richdata_ownership"] == {"质检汇总!H2": "media/image3.png", "质检汇总!H3": "media/image4.png"}
    assert st_fm["broken_image_refs"] == {}
    conn_fm = mf.open_db(db_fm)
    fm_rows = {r["locator"]: dict(r) for r in conn_fm.execute("SELECT * FROM items").fetchall()}
    conn_fm.close()
    # P1-02: 整列 A:A（含 A1/A2/A3/A4）、命名范围 Status（B2:B4）及共享公式（A2:B4）全被保护！
    for loc in ("质检汇总!A1", "质检汇总!A2", "质检汇总!A3", "质检汇总!A4", "质检汇总!B2", "质检汇总!B3", "质检汇总!B4"):
        assert fm_rows[loc]["translatable"] == 0, f"P1-02 {loc} must be formula_dependency_protected!"
    report["checks"].append("1b_p1_02_whole_col_defined_name_shared_formula_protected_ok")

    fm_trans = {
        "质检汇总!B1": "Acceptance Criteria", "质检汇总!C1": "Technical Specification",
        "质检汇总!D1": "Shared Check", "质检汇总!E1": "Col Count", "质检汇总!F1": "Named Count",
        "质检汇总!G1": "WPS Image", "质检汇总!H1": "Excel 365 Image",
        "质检汇总!C2": 'Front Lower Control Arm Assembly (<x id="P1"/>), Salt Spray Test 720h (per <x id="P2"/>)',
        "质检汇总!C3": 'Ball Joint Radial Clearance ≤0.15 mm, Surface Roughness <x id="P1"/>',
        "质检汇总!C4": "Extended Compact Note: Hot Die Forging, Quenching and Tempering, Full Dimensional Inspection and Control Plan Requirements",
    }
    b_fm = mf.next_batch(db_fm, 50, None)
    oj_fm = sdir / "fm_out.json"
    oj_fm.write_text(json.dumps(_batch_payload(b_fm, [
        {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": fm_trans[u["locator"]]}
        for u in b_fm["units"] if u["locator"] in fm_trans
    ]), ensure_ascii=False), encoding="utf-8")
    assert mf.commit_batch(db_fm, oj_fm)["failed"] == 0

    # 1b-2 (P1-R01): 含跨表动态 INDIRECT("Data!A"&2) -> 常规文字保持 translatable>0，apply_xlsx 仍拒写，但降级 export-bilingual-xlsx 含真译文！
    f_dyn = sdir / "formula_dynamic_indirect.xlsx"
    build_excel_formula_images(f_dyn, include_indirect=True, drop_missing_media=False)
    db_dyn = sdir / "formula_dyn.sqlite"
    st_dyn = ax.extract_xlsx(f_dyn, db_dyn, packs, "en", {})
    assert st_dyn["unsafe_dynamic_formulas"] is True and st_dyn["translatable"] > 0, f"P1-R01 expected translatable>0: {st_dyn}"
    tapi.run_translation(db_dyn, batch_size=30, concurrency=2, mock_translator=True)
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        try:
            ax.apply_xlsx(f_dyn, db_dyn, sdir / "dyn_should_refuse.xlsx")
            raise AssertionError("P1-R01 apply_xlsx MUST still refuse workbook with dynamic INDIRECT/OFFSET!")
        except RuntimeError:
            report["checks"].append("1b_p1_r01_dynamic_indirect_apply_refused_ok")
    if env["python_libs"].get("openpyxl"):
        import openpyxl  # type: ignore
        dyn_bi = sdir / "formula_dyn_bilingual.xlsx"
        ax.export_bilingual_xlsx(f_dyn, db_dyn, dyn_bi)
        wb_dbi = openpyxl.load_workbook(dyn_bi)
        bi_rows = list(wb_dbi["双语对照"].iter_rows(min_row=2, values_only=True))
        c2_row = next(r for r in bi_rows if r[0] == "质检汇总" and r[1] == "C2")
        assert c2_row[4] and c2_row[4] != c2_row[3] and "Control Arm" in str(c2_row[4]), f"P1-R01 bilingual export missing real translation: {c2_row}"
        report["checks"].append("1b_p1_r01_dynamic_bilingual_has_real_translations_ok")

    # 1b-3 (P1-02): 跨表局部 definedName (Data!Status 与俄语 Data!Статус) 保护 + LibreOffice 重算结果保持 1
    for tag, dn_name in (("en", "Status"), ("ru", "Статус")):
        f_xlocal = sdir / f"cross_local_{tag}.xlsx"
        with zipfile.ZipFile(f_xlocal, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>""")
            zf.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            zf.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Calc" sheetId="1" r:id="rId1"/><sheet name="Data" sheetId="2" r:id="rId2"/></sheets><definedNames><definedName name="{dn_name}" localSheetId="1">Data!$A$1</definedName></definedNames></workbook>')
            zf.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/><Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
            zf.writestr("xl/styles.xml", XLSX_STYLES_XML)
            zf.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>IF(Data!{dn_name}="合格",1,0)</f><v>1</v></c></row></sheetData></worksheet>')
            zf.writestr("xl/worksheets/sheet2.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>合格</t></is></c><c r="B1" t="inlineStr"><is><t>锁紧螺母</t></is></c></row></sheetData></worksheet>')
        db_xl = sdir / f"cross_local_{tag}.sqlite"
        st_xl = ax.extract_xlsx(f_xlocal, db_xl, packs, "en", {})
        assert st_xl["unsafe_dynamic_formulas"] is False and st_xl["preserved_formula_dep"] == 1
        b_xl = mf.next_batch(db_xl, 10, None)
        assert [u["locator"] for u in b_xl["units"]] == ["Data!B1"]
        xl_j = sdir / f"xl_out_{tag}.json"
        xl_j.write_text(json.dumps(_batch_payload(b_xl, [{"item_id": b_xl["units"][0]["item_id"], "attempt_no": 1, "tgt_masked": "Lock Nut"}])), encoding="utf-8")
        assert mf.commit_batch(db_xl, xl_j)["committed"] == 1
        if env["unlocked"]["L2_ooxml_lxml_inplace"]:
            out_xl = sdir / f"cross_local_{tag}_out.xlsx"
            ax.apply_xlsx(f_xlocal, db_xl, out_xl)
            if env["python_libs"].get("openpyxl") and find_soffice():
                import openpyxl  # type: ignore
                rx_xl = libreoffice_convert(out_xl, sdir / f"lo_xl_{tag}", "xlsx")
                wb_xl = openpyxl.load_workbook(rx_xl, data_only=True)
                assert wb_xl["Calc"]["A1"].value == 1 and wb_xl["Data"]["A1"].value == "合格" and wb_xl["Data"]["B1"].value == "Lock Nut"
    report["checks"].append("1b_p1_02_cross_sheet_local_defined_name_en_and_ru_ok")

    # 1c (P1-03): 移除 1 张 WPS 媒体 + 1 张 Excel 365 媒体 + 损坏 rvb i="bad"/缺失 rvb -> 严禁虚报 verified，必须输出 broken_image_refs
    f_brk = sdir / "formula_broken_media.xlsx"
    build_excel_formula_images(f_brk, include_indirect=False, drop_missing_media=True)
    db_brk = sdir / "formula_brk.sqlite"
    st_brk = ax.extract_xlsx(f_brk, db_brk, packs, "en", {})
    assert len(st_brk["broken_image_refs"]) == 2, f"P1-03 must detect 2 missing media refs: {st_brk['broken_image_refs']}"
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        ap_brk = ax.apply_xlsx(f_brk, db_brk, sdir / "formula_brk_out.xlsx")
        assert ap_brk["dispimg_verified"] == 1 and ap_brk["richdata_verified"] == 1 and len(ap_brk["broken_image_refs"]) == 2
        report["checks"].append("1c_p1_03_broken_media_not_falsely_verified_ok")
    f_rvb = sdir / "formula_bad_rvb.xlsx"
    with zipfile.ZipFile(f_fm, "r") as zin, zipfile.ZipFile(f_rvb, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == "xl/metadata.xml":
                raw = raw.replace(b'<xlrd:rvb i="1"/>', b'<xlrd:rvb i="bad"/>')
            zout.writestr(info, raw)
    st_rvb = ax.extract_xlsx(f_rvb, sdir / "formula_rvb.sqlite", packs, "en", {})
    assert st_rvb["broken_image_refs"] == {"质检汇总!H3": "BROKEN_RICHDATA_PTR"}, f"P1-03 rvb i=bad not caught: {st_rvb['broken_image_refs']}"
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        ap_rvb = ax.apply_xlsx(f_rvb, sdir / "formula_rvb.sqlite", sdir / "formula_rvb_out.xlsx")
        assert ap_rvb["richdata_verified"] == 1 and ap_rvb["broken_image_refs"] == {"质检汇总!H3": "BROKEN_RICHDATA_PTR"}
    report["checks"].append("1c_p1_03_corrupt_rvb_broken_ptr_ok")

    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        out_fm = sdir / "formula_translated.xlsx"
        ap_fm = ax.apply_xlsx(f_fm, db_fm, out_fm)
        assert ap_fm["dispimg_verified"] == 2 and ap_fm["richdata_verified"] == 2 and ap_fm["broken_image_refs"] == {}
        assert len(ap_fm["overflow_warnings"]) >= 1
        report["checks"].append("1b_1c_apply_and_overflow_warnings_ok")

        if env["python_libs"].get("openpyxl"):
            bi_xlsx = sdir / "formula_bilingual.xlsx"
            ax.export_bilingual_xlsx(f_fm, db_fm, bi_xlsx)
            import openpyxl  # type: ignore
            wb_bi = openpyxl.load_workbook(bi_xlsx)
            bi_print = sdir / "formula_bilingual_print.xlsx"
            for sh_b in wb_bi.worksheets:
                sh_b.page_setup.orientation = sh_b.ORIENTATION_LANDSCAPE
                sh_b.sheet_properties.pageSetUpPr.fitToPage = True
                sh_b.page_setup.fitToWidth = 1; sh_b.page_setup.fitToHeight = 0
            wb_bi.save(bi_print)
            report["checks"].append("1d_export_bilingual_xlsx_ok")

            if find_soffice():
                orig_rx = libreoffice_convert(f_fm, sdir / "lo_ox", "xlsx")
                trans_rx = libreoffice_convert(out_fm, sdir / "lo_tx", "xlsx")
                wb_o = openpyxl.load_workbook(orig_rx, data_only=True)
                wb_t = openpyxl.load_workbook(trans_rx, data_only=True)
                for coord in ("D2", "D3", "D4", "E2", "F2"):
                    assert wb_o["质检汇总"][coord].value == wb_t["质检汇总"][coord].value, f"Recalc drift at {coord}"
                report["formula_recalc_verified"] = {c: wb_t["质检汇总"][c].value for c in ("D2", "D3", "D4", "E2", "F2")}
                report["checks"].append("1b_libreoffice_formula_recalc_exact_match_ok")

                if visual_dir and env["unlocked"]["L2_pdf_pymupdf"]:
                    po = libreoffice_convert(f_fm, sdir / "lo_op", "pdf")
                    pt = libreoffice_convert(out_fm, sdir / "lo_tp", "pdf")
                    pio = libreoffice_convert(f_inline, sdir / "lo_iop", "pdf")
                    pit = libreoffice_convert(out_inline, sdir / "lo_itp", "pdf")
                    pbi = libreoffice_convert(bi_print, sdir / "lo_bip", "pdf")
                    stitch_panels(
                        [("Original Excel (Shared/Col/Named Formulas)", pdf_to_pngs(po, sdir / "po", 150, 1)[0]),
                         ("Translated Excel (Inplace lxml)", pdf_to_pngs(pt, sdir / "pt", 150, 1)[0])],
                        visual_dir / "01a_excel_formula_orig_vs_trans.png",
                        "Scenario 1b/1c: Excel Live Formulas (Shared IF, Whole-Col COUNTIF, Named Status) + Dual Images",
                        f"LibreOffice recalc match: {report['formula_recalc_verified']} | broken_refs=0 | overflow={len(ap_fm['overflow_warnings'])}",
                    )
                    stitch_panels(
                        [("Original inlineStr (套/黑)", pdf_to_pngs(pio, sdir / "pio", 150, 1)[0]),
                         ("Translated inlineStr (Sleeve/Set, Black Oxide/Black, Zinc Flake)", pdf_to_pngs(pit, sdir / "pit", 150, 1)[0])],
                        visual_dir / "01b_excel_inline_homograph.png",
                        "Scenario 1a: inlineStr + Homograph Disambiguation + P1-11 Override",
                    )
                    stitch_panels(
                        [("Standalone Bilingual Excel (双语对照 + 汇总)", stack_vertical(pdf_to_pngs(pbi, sdir / "pbi", 150, 2), sdir / "bi_st.png"))],
                        visual_dir / "01c_excel_bilingual_export.png",
                        "Scenario 1d: export-bilingual-xlsx Output",
                    )
                    report["checks"].append("1e_visual_pngs_generated")
    return report


# ---------------------------------------------------------------------------
# 场景 2：Word 全边界 + Codex P0-01 / P1-01 / P1-04 / P1-05 / P1-06
# ---------------------------------------------------------------------------

def run_scenario_2_docx(work_dir: Path, visual_dir: Path | None, env: dict) -> dict:
    sdir = work_dir / "s2_docx"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S2_docx", "checks": []}

    f_doc = sdir / "word_boundary.docx"
    build_word_full_boundary(f_doc)
    db_doc = sdir / "docx.sqlite"
    st = ad.extract_docx(f_doc, db_doc, packs, "en", {}, include_textbox=True)
    conn = mf.open_db(db_doc)
    items = {r["locator"]: dict(r) for r in conn.execute("SELECT * FROM items ORDER BY rowid").fetchall()}
    conn.close()
    all_src = "\n".join(r["src_text"] for r in items.values())
    # P1-04: 普通 p1 与块级 sdt 必须分道扬镳，行内 sdt 件号 ABC-123 被独立锁定
    assert any("#sdt" in loc for loc in items), f"P1-04 block w:sdt must have independent locator: {list(items)}"
    assert any(r["src_text"] == "ABC-123" and r["translatable"] == 0 for r in items.values()), "P1-04/05 ABC-123 must be locked!"
    # P1-06: 跨段 TOC 复杂域缓存文字严禁进入抽取；混合 Run(w:br) 首尾两行均须抽取！
    assert "目录缓存跨段第二项" not in all_src and "目录缓存第一项" not in all_src, "P1-06 cross-paragraph field leaked!"
    assert "混合行首：首件检验" in all_src and "混合行尾：全尺寸检验" in all_src, "P1-06 mixed Run with w:br missed!"
    assert "NUMPAGES" not in all_src and "SEQ Figure" not in all_src
    assert any("前下控制臂" in r["src_text"] for r in items.values())
    report["checks"].append("2a_extract_sdt_cross_field_mixed_run_ok")

    b = mf.next_batch(db_doc, 100, None)
    units_out = []
    for u in b["units"]:
        sm = u["src_masked"]
        if "技术协议" in sm: tgt = "Automotive Chassis Front Lower Control Arm Assembly Technical Specification"
        elif "控件警示" in sm: tgt = "SDT Alert: Do not alter controlled part code"
        elif "压铸铝合金" in sm:
            rt = re.findall(r'<r id="(\d+)">(.*?)</r>', sm)
            (r1, b1), (r2, b2) = rt
            p1, p2 = re.search(r'<x id="P\d+"/>', b1).group(0), re.search(r'<x id="P\d+"/>', b2).group(0)
            tgt = f'The Front Lower Control Arm uses <r id="{r1}">{p1} Die-Cast Aluminum Alloy</r>, 720h Salt Spray Test per <r id="{r2}">{p2} Corrosion Spec</r>.'
        elif "零件编号" in sm: tgt = "Part No.: "
        elif "混合行首" in sm: tgt = "Mixed Run Line 1: First Article Inspection"
        elif "混合行尾" in sm: tgt = "Mixed Run Line 2: Full Dimensional Inspection"
        elif "压装示意图" in sm: tgt = ": Rubber Bushing and Ball Joint Press-Fit Diagram (Diameter Ø42.0 ±0.05 mm)"
        elif sm.strip() == "图": tgt = "Fig. "
        elif "检测项目" in sm: tgt = "Inspection Item"
        elif "技术指标与嵌套明细" in sm: tgt = "Technical Criteria & Nested Details"
        elif "紧固与热处理" in sm: tgt = "Fastening & Heat Treatment"
        elif "子项检验标准" in sm: tgt = "Sub-item inspection criteria as follows:"
        elif "拧紧扭矩" in sm: tgt = "Tightening Torque"
        elif "锁紧螺母" in sm:
            px = re.search(r'<x id="P\d+"/>', sm).group(0)
            tgt = f"85 ±5 N·m ({px} Lock Nut)"
        elif "调质处理" in sm: tgt = "Quenching and Tempering"
        elif "锻件" in sm:
            ps = re.findall(r'<x id="P\d+"/>', sm)
            tgt = f"{ps[0]} Forging, Hardness {ps[1]}"
        elif sm.strip() == "件号": tgt = "Part No."
        elif "技术规格书" in sm:
            px = re.search(r'<x id="P\d+"/>', sm).group(0)
            tgt = f"Demo Industrial Mfg. Co., Ltd. — {px} Spec"
        elif "受控示例文档" in sm: tgt = "Controlled Demo Doc — Page "
        elif "页 / 共" in sm: tgt = " of "
        elif sm.strip() == "页": tgt = " Pages"
        else: tgt = sm
        units_out.append({"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": tgt})
    oj = sdir / "docx_out.json"
    oj.write_text(json.dumps(_batch_payload(b, units_out), ensure_ascii=False), encoding="utf-8")
    assert mf.commit_batch(db_doc, oj)["failed"] == 0
    report["checks"].append("2b_commit_and_qa_ok")

    # 2d (P1-05 + P1-09 + P1-12): 同段数子段错位文本框保原 Fallback + 加粗 <5 mm / NBSP·NNBSP 负号 / U+200B 零宽壳 / 仅剩编码拦截与纵深防御
    f_r2w = sdir / "word_r2_adv.docx"
    with zipfile.ZipFile(f_r2w, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        zf.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        zf.writestr("word/document.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml"><w:body>
  <w:p><w:r><w:t>厚度 </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>&lt;5 mm</w:t></w:r></w:p>
  <w:p><w:r><w:t>注意事项 </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>危险</w:t></w:r></w:p>
  <w:p><w:r><w:t>温度 &#x2212;&#x00a0;40 °C</w:t></w:r></w:p>
  <w:p><w:r><w:t>温度 &#x2212;&#x202f;40 °C</w:t></w:r></w:p>
  <w:p><w:r><w:t>禁止使用 EPDM</w:t></w:r></w:p>
  <w:p><w:r><mc:AlternateContent>
    <mc:Choice Requires="wps"><w:drawing><wp:inline><a:graphic><a:graphicData><wps:wsp><wps:txbx><w:txbxContent><w:p><w:r><w:t>件号</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>ABC-123</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>名称 主轴</w:t></w:r></w:p></w:txbxContent></wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>
    <mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent><w:p><w:r><w:t>件号 ABC-123</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>名称</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>主轴</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback>
  </mc:AlternateContent></w:r></w:p>
</w:body></w:document>""")
    db_r2w = sdir / "docx_r2.sqlite"
    ad.extract_docx(f_r2w, db_r2w, packs, "en", {}, include_textbox=True)
    b_r2w = mf.next_batch(db_r2w, 20, None)
    r2w_bad = sdir / "r2w_bad.json"
    r2w_bad.write_text(json.dumps(_batch_payload(b_r2w, [
        {"item_id": u["item_id"], "attempt_no": u["attempt_no"],
         "tgt_masked": ('Thickness <r id="1">&gt;5 mm</r>' if "5 mm" in u["src_masked"] else
                        '<r id="1">\u200b</r>' if "危险" in u["src_masked"] else
                        "Temperature 40 °C" if "40 °C" in u["src_masked"] else
                        '<x id="P1"/>' if "禁止使用" in u["src_masked"] else
                        "Part No." if u["src_masked"].strip() == "件号" else "Name Spindle")}
        for u in b_r2w["units"]
    ]), ensure_ascii=False), encoding="utf-8")
    r2w_res = mf.commit_batch(db_r2w, r2w_bad)
    assert r2w_res["failed"] == 5 and r2w_res["committed"] == 7, f"Expected 5 QA blockers + 2 ok: {r2w_res}"
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        # 纵深防御：即使强行将零宽空壳和仅剩 EPDM 写为 done，apply_docx 仍拒写并保原文
        c_def = mf.open_db(db_r2w)
        c_def.execute("UPDATE items SET status='done', tgt_masked='<r id=\"1\">\u200b</r>', tgt_text='<r id=\"1\">\u200b</r>' WHERE src_text LIKE '%危险%'")
        c_def.execute("UPDATE items SET status='done', tgt_masked='<x id=\"P1\"/>', tgt_text='EPDM' WHERE src_text LIKE '%禁止使用%'")
        c_def.commit(); c_def.close()
        out_r2w = sdir / "docx_r2_out.docx"
        ap_r2w = ad.apply_docx(f_r2w, db_r2w, out_r2w)
        assert ap_r2w["textbox_fallbacks_synced"] == 0 and any(w["reason"] == "fallback_content_mismatch" for w in ap_r2w["textbox_fallback_warnings"])
        sk_rsns = {s["reason"] for s in ap_r2w["skipped"]}
        assert "empty_visible_translation" in sk_rsns and "missing_translatable_body" in sk_rsns
        with zipfile.ZipFile(out_r2w, "r") as zf:
            dxml_r2 = zf.read("word/document.xml").decode("utf-8")
            fb_el = next(el for el in ET.fromstring(dxml_r2).iter() if el.tag.endswith("}Fallback"))
            assert "件号 ABC-123" in "".join(fb_el.itertext()) and "注意事项" in dxml_r2 and "禁止使用 EPDM" in dxml_r2
    report["checks"].append("2d_p1_05_mismatch_p1_09_nbsp_nnbsp_p1_12_zwsp_dnt_only_ok")

    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        # P0-01: 同路径与软链拒写且原件字节无损
        orig_sha = pr.sha256_file(f_doc)
        sym_doc = sdir / "sym_word.docx"
        sym_doc.symlink_to(f_doc)
        for bad in (f_doc, sym_doc):
            try:
                ad.apply_docx(f_doc, db_doc, bad)
                raise AssertionError("P0-01 apply_docx must block samefile/symlink")
            except RuntimeError:
                pass
        assert pr.sha256_file(f_doc) == orig_sha

        out_doc = sdir / "word_translated.docx"
        ap = ad.apply_docx(f_doc, db_doc, out_doc, verify_libreoffice=bool(find_soffice()))
        assert ap["textbox_fallbacks_synced"] == 1 and ap["fields_verified"] == 4 and len(ap["skipped"]) == 0
        with zipfile.ZipFile(out_doc, "r") as zf:
            dxml = zf.read("word/document.xml").decode("utf-8")
            assert 'mc:Ignorable="w14 wp14"' in dxml
            # P1-04/P1-05: 标题没被 SDT 覆盖；行内 SDT + 文本框 Choice + Fallback 共 3 处 ABC-123 全部存活！
            assert "Automotive Chassis Front Lower Control Arm" in dxml and "SDT Alert" in dxml
            wt_texts = [el.text or "" for el in ET.fromstring(dxml).iter() if el.tag.split("}")[-1] == "t"]
            assert wt_texts.count("ABC-123") == 3, f"P1-04/P1-05 ABC-123 lost in <w:t>! count={wt_texts.count('ABC-123')}"
            assert dxml.count("Part No.") >= 2, "P1-05 Choice & Fallback must BOTH get Part No."
            # P1-06: 跨段 TOC 缓存文字未改，混合 Run w:br 保留且首尾两行已译
            assert "目录缓存跨段第二项" in dxml and "Mixed Run Line 1" in dxml and "Mixed Run Line 2" in dxml and "<w:br" in dxml
        report["apply_summary"] = {k: ap[k] for k in ("segments_applied", "textbox_fallbacks_synced", "fields_verified", "media_verified")}
        report["checks"].append("2c_p0_01_p1_04_p1_05_p1_06_apply_invariants_ok")

        if visual_dir and find_soffice() and env["unlocked"]["L2_pdf_pymupdf"]:
            po = libreoffice_convert(f_doc, sdir / "lo_o", "pdf")
            pt = libreoffice_convert(out_doc, sdir / "lo_t", "pdf")
            stitch_panels(
                [("Original Word (SDT + Cross-Field + Mixed br + TextBox)", stack_vertical(pdf_to_pngs(po, sdir / "po", 160, 2), sdir / "os.png")),
                 ("Translated Word (lxml surgical apply)", stack_vertical(pdf_to_pngs(pt, sdir / "pt", 160, 2), sdir / "ts.png"))],
                visual_dir / "02_docx_orig_vs_trans.png",
                "Scenario 2: Word Full Boundary + Codex P1-04 (SDT) / P1-05 (TextBox ABC-123) / P1-06 (Cross-Field & Mixed br)",
                f"Applied={ap['segments_applied']} | Fields={ap['fields_verified']} | TextBox Fallback Sync={ap['textbox_fallbacks_synced']}",
            )
            report["checks"].append("2e_visual_png_generated")
    else:
        try:
            ad.apply_docx(f_doc, db_doc, sdir / "no_lxml.docx")
            raise AssertionError("apply_docx must refuse without lxml")
        except RuntimeError:
            report["checks"].append("2c_no_lxml_refusal_ok")
    return report


# ---------------------------------------------------------------------------
# 场景 3：PDF 试排 + P1-07 邻行锁定数字保护 + 5 语种 Chrome vs Typst + P1-14
# ---------------------------------------------------------------------------

def run_scenario_3_pdf_and_beautify(work_dir: Path, visual_dir: Path | None, env: dict) -> dict:
    sdir = work_dir / "s3_pdf"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S3_pdf_and_beautify", "checks": []}

    # 3a: BabelDOC 词表 CSV
    csv_out = sdir / "babeldoc_glossary.csv"
    gl_res = apdf.export_babeldoc_glossary(packs, csv_out, target_lang="en", extra_terms={"自定义球铰": "Custom Spherical Joint"})
    assert csv_out.exists() and gl_res["entries"] >= 200
    with csv_out.open("r", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["source", "target", "tgt_lng"]
    assert not [r for r in rows[1:] if r[0] == "盐雾试验" and "NSS" in r[1]]
    report["babeldoc_glossary_entries"] = gl_res["entries"]
    report["checks"].append("3a_babeldoc_glossary_csv_ok")

    db_pdf = sdir / "pdf.sqlite"
    if env["unlocked"]["L2_pdf_pymupdf"]:
        import pymupdf  # type: ignore
        # 3b: 4 页多元素 PDF 原样副本试排
        f_pdf = sdir / "manual_4p.pdf"
        build_pdf_multiscenario(f_pdf)
        apdf.extract_pdf(f_pdf, db_pdf, packs, pages_spec="all", target_lang="en")
        t_res = tapi.run_translation(db_pdf, batch_size=20, concurrency=2, mock_translator=True)
        assert t_res["still_failed"] == 0
        conn = mf.open_db(db_pdf)
        tiny_row = conn.execute("SELECT item_id FROM items WHERE src_text LIKE '%复核专用注记%'").fetchone()
        conn.execute("UPDATE items SET tgt_text=?, status='done' WHERE item_id=?",
                     ("Front Lower Control Arm Assembly Full Dimensional Inspection and Fatigue Life Control Plan Dedicated Verification Note", tiny_row["item_id"]))
        conn.commit(); conn.close()
        # P0-01: 同路径拒写
        try:
            apdf.apply_pdf(f_pdf, db_pdf, f_pdf)
            raise AssertionError("P0-01 apply_pdf must reject samefile")
        except RuntimeError:
            pass
        out_pdf, ov_html = sdir / "manual_4p_translated.pdf", sdir / "manual_4p_overflow.html"
        ap = apdf.apply_pdf(f_pdf, db_pdf, out_pdf, overflow_html=ov_html)
        assert ap["links_before"] == 3 and ap["links_after"] == 3 and ap["toc_before"] == 4 and ap["toc_after"] == 4
        assert ap["blocks_preserved_overflow"] >= 1 and ap["blocks_preserved_protected"] >= 3 and ap["size_after_bytes"] < 600_000
        report["pdf_apply"] = {"blocks_applied": ap["blocks_applied"], "overflow": ap["blocks_preserved_overflow"], "protected": ap["blocks_preserved_protected"], "links": f"{ap['links_after']}/{ap['links_before']}", "toc": f"{ap['toc_after']}/{ap['toc_before']}", "size_kb": round(ap["size_after_bytes"] / 1024, 1)}
        report["checks"].append("3b_pdf_inplace_trial_links_toc_overflow_subset_ok")

        # 3c (P1-07): 紧邻行锁定数字保护（dy=10/11/12/14pt 绝不误擦 12341..12344；dy=26pt 安全替换为 Alert 5 且 12345 存活）
        f_adj = sdir / "pdf_adjacent_locked.pdf"
        build_pdf_adjacent_locked(f_adj)
        db_adj = sdir / "pdf_adj.sqlite"
        apdf.extract_pdf(f_adj, db_adj, packs, pages_spec="all", target_lang="de")
        b_adj = mf.next_batch(db_adj, 50, None)
        adj_units = [{"item_id": u["item_id"], "attempt_no": u["attempt_no"],
                      "tgt_masked": u["src_masked"].replace("Warning label", "Warnhinweis")} for u in b_adj["units"]]
        oj_adj = sdir / "adj_out.json"
        oj_adj.write_text(json.dumps(_batch_payload(b_adj, adj_units), ensure_ascii=False), encoding="utf-8")
        mf.commit_batch(db_adj, oj_adj)
        out_adj, ov_adj = sdir / "pdf_adjacent_out.pdf", sdir / "pdf_adjacent_ov.html"
        ap_adj = apdf.apply_pdf(f_adj, db_adj, out_adj, overflow_html=ov_adj)
        chk_doc = pymupdf.open(str(out_adj))
        txt_adj = chk_doc[0].get_text("text")
        chk_doc.close()
        for code in ("12341", "12342", "12343", "12344", "12345"):
            assert code in txt_adj, f"P1-07 FAILED: locked number {code} erased! text={txt_adj!r}"
        assert "Warnhinweis 5" in txt_adj, "dy=26pt non-overlapping line should translate cleanly!"
        assert ap_adj["blocks_preserved_protected"] >= 4 and ap_adj["locked_verified"] >= 5
        report["p1_07_adjacent_locked"] = {"locked_verified": ap_adj["locked_verified"], "protected": ap_adj["blocks_preserved_protected"], "applied": ap_adj["blocks_applied"]}
        report["checks"].append("3c_p1_07_pdf_adjacent_locked_numbers_100pct_preserved_ok")

        # 3c-2 (P1-11 R3): 2 页 PDF 改词库仅重抽第 1 页 -> next_batch 绝不派发第 2 页且 apply_pdf / render_beautify 零混入旧译名 Black
        f_part = sdir / "pdf_p1_11_partial.pdf"
        pdoc = pymupdf.open()
        pdoc.new_page(width=595, height=400).insert_textbox(pymupdf.Rect(50, 50, 500, 120), "Page one Blackening spec", fontsize=12)
        pdoc.new_page(width=595, height=400).insert_textbox(pymupdf.Rect(50, 50, 500, 120), "Page two Blackening spec", fontsize=12)
        pdoc.save(str(f_part)); pdoc.close()
        db_part = sdir / "pdf_partial.sqlite"
        apdf.extract_pdf(f_part, db_part, packs, pages_spec="all", target_lang="en", extra_terms={"Blackening": "Black"})
        bp_all = mf.next_batch(db_part, 20, None)
        pj1 = sdir / "part_c1.json"
        pj1.write_text(json.dumps(_batch_payload(bp_all, [
            {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": u["src_masked"].replace("Blackening", "Black")}
            for u in bp_all["units"]
        ])), encoding="utf-8")
        assert mf.commit_batch(db_part, pj1)["committed"] == 2
        apdf.extract_pdf(f_part, db_part, packs, pages_spec="1", target_lang="en", extra_terms={"Blackening": "Black Oxide"})
        bp_p1 = mf.next_batch(db_part, 20, None)
        assert len(bp_p1["units"]) == 1 and bp_p1["units"][0]["locator"].startswith("p001#") and bp_p1["units"][0]["attempt_no"] == 2
        p1_u = bp_p1["units"][0]
        pj2 = sdir / "part_c2.json"
        pj2.write_text(json.dumps(_batch_payload(bp_p1, [
            {"item_id": p1_u["item_id"], "attempt_no": p1_u["attempt_no"], "tgt_masked": "Page one Black Oxide spec"}
        ])), encoding="utf-8")
        assert mf.commit_batch(db_part, pj2)["committed"] == 1
        out_part = sdir / "pdf_p1_11_out.pdf"
        apdf.apply_pdf(f_part, db_part, out_part)
        chk_pt = pymupdf.open(str(out_part))
        assert "Black Oxide" in chk_pt[0].get_text("text") and "Page two Black " not in chk_pt[1].get_text("text")
        chk_pt.close()
        rb_part = rb.render_beautify(sdir / "pdf_p1_11_beautify.pdf", db_path=db_part, engine="chrome", layout="side-by-side", title="P1-11 Partial")
        rb_part_html = Path(rb_part["html"]).read_text(encoding="utf-8")
        assert rb_part["coverage"]["rendered_items"] == 1 and "Black Oxide" in rb_part_html and "Page two Black" not in rb_part_html and "p002#" not in rb_part_html
        report["checks"].append("3c_p1_11_pdf_partial_reextract_no_dispatch_and_beautify_clean_ok")

        if visual_dir:
            o_pngs, t_pngs = pdf_to_pngs(f_pdf, sdir / "po", 135, 4), pdf_to_pngs(out_pdf, sdir / "pt", 135, 4)
            stitch_panels([("Original PDF (P1+P2)", stack_vertical(o_pngs[:2], sdir / "o12.png")), ("Translated PDF (P1+P2)", stack_vertical(t_pngs[:2], sdir / "t12.png"))],
                          visual_dir / "03a_pdf_inplace_p1_p2.png", "Scenario 3b: PDF Trial-Layout Inplace (Pages 1-2)",
                          f"Links=3/3 | TOC=4/4 | Overflow={ap['blocks_preserved_overflow']} | Size={report['pdf_apply']['size_kb']}KB")
            stitch_panels([("Original PDF (P3+P4)", stack_vertical(o_pngs[2:4], sdir / "o34.png")), ("Translated PDF (P3+P4)", stack_vertical(t_pngs[2:4], sdir / "t34.png"))],
                          visual_dir / "03b_pdf_inplace_p3_p4.png", "Scenario 3b: PDF Trial-Layout Inplace (Pages 3-4: Table & Figure)")
            ov_png = sdir / "ov.png"
            if html_to_png_chrome(ov_html, ov_png, 1100, 760):
                stitch_panels([("Overflow & Protected Bilingual Supplement HTML", ov_png)], visual_dir / "03c_pdf_overflow_html.png", "Scenario 3b: PDF External Overflow HTML")
            stitch_panels(
                [("Original Tight-Spacing PDF (dy=10/11/12/14/26pt)", pdf_to_pngs(f_adj, sdir / "ao", 150, 1)[0]),
                 ("Translated PDF (P1-07: All 12341..12345 Preserved!)", pdf_to_pngs(out_adj, sdir / "at", 150, 1)[0])],
                visual_dir / "03e_pdf_adjacent_locked_guard.png",
                "Scenario 3c (Codex P1-07): Adjacent Locked Number Guard (dy=10..14pt Protected, dy=26pt Translated)",
                f"locked_verified={ap_adj['locked_verified']} | protected={ap_adj['blocks_preserved_protected']} | applied={ap_adj['blocks_applied']}",
            )
            report["checks"].append("3b_3c_visual_pngs_generated")
    else:
        try:
            apdf.extract_pdf(sdir / "none.pdf", db_pdf, packs)
            raise AssertionError("extract_pdf must raise RuntimeError without pymupdf")
        except RuntimeError:
            report["checks"].append("3b_no_pymupdf_clean_error_ok")

    # 3d: 5 官方语种（zh/en/de/es/ru）Chrome vs Typst 双引擎 + P1-14 QA-Failed 绝不泄漏校验！
    db_5l = sdir / "beautify_5lang.sqlite"
    cm = mf.open_db(db_5l, init=True)
    mf.set_meta(cm, {"source_file": "demo_5lang_manual.pdf", "source_sha256": "h5l", "target_lang": "en/de/es/ru", "glossary_version": "5lang@1.0"})
    ts = mf.now_iso()
    rows_5l = [
        ("m1", "p001#b001", "EN", "前下控制臂总成（压铸铝合金 A356-T6），孔径 Ø42.0 ±0.05 mm，粗糙度 Ra 1.6",
         "Front Lower Control Arm Assembly (Die-Cast Aluminum Alloy A356-T6), Bore Ø42.0 ±0.05 mm, Surface Roughness Ra 1.6", 1, "", "done", "{}"),
        ("m2", "p001#b002", "DE (äöüß + Compound)", "高温耐腐蚀涂层与尺寸稳定性检验要求：盐雾试验 ≥720h，径向间隙 ≤0.15 mm",
         "Hochtemperaturkorrosionsschutzbeschichtung und Maßhaltigkeitsprüfungsanforderungen: Salzsprühnebelprüfung ≥720h, Radialspiel ≤0.15 mm (Überprüfung gemäß ISO 9227)", 1, "", "done", "{}"),
        ("m3", "p001#b003", "ES (áéíóúñ¿¡)", "拧紧扭矩 85 ±5 N·m，尼龙锁紧螺母 DIN 985 — 是否满足全尺寸检验规范？必须执行首件检验！",
         "Par de apriete 85 ±5 N·m, tuerca de seguridad con inserto de nailon DIN 985 — ¿Cumple la especificación de inspección dimensional completa? ¡Ejecución obligatoria de inspección de primera pieza!", 1, "", "done", "{}"),
        ("m4", "p002#b001", "RU (Cyrillic)", "橡胶衬套动静刚度比与疲劳寿命 ≥500,000 次循环，工作温度 -40 °C ~ +120 °C",
         "Отношение динамической жёсткости к статической резиновой втулки и усталостная долговечность ≥500,000 циклов, рабочая температура -40 °C ~ +120 °C", 1, "", "done", "{}"),
        ("m5", "p002#b002", "Locked Code", "DEMO-CA-001 / ISO 9227 / M12×1.5 / 42CrMo", None, 0, "locked_code", "preserved", "{}"),
        ("m6", "p002#b003", "P1-14 QA Failed", "厚度 ≥5 mm，温度 -40 °C",
         "Thickness ≤5 mm, temperature 40 °C", 1, "", "failed", '{"status":"failed","blockers":["tech_quant_mismatch: comparator and sign flipped"]}'),
    ]
    for iid, loc, ctx, src, tgt, tr, prsn, stv, qaj in rows_5l:
        cm.execute(
            "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
            "translatable,preserve_reason,cache_key,tgt_masked,tgt_text,status,attempt_no,qa_json,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
            (iid, "demo_5lang_manual.pdf", "h5l", loc, ctx, ctx, src, src, tr, prsn, iid, tgt, tgt, stv, qaj, ts),
        )
    cm.commit(); cm.close()

    c_pdf, c_png, c_cov = sdir / "b5_chrome.pdf", sdir / "b5_chrome.png", sdir / "cov_chrome.json"
    rc = rb.render_beautify(c_pdf, db_path=db_5l, engine="chrome", layout="side-by-side", theme="slate",
                            title="工业 5 语种双语手册（Chrome：中/英/德/西/俄 + P1-14 失败拦截）", preview_png=c_png, coverage_path=c_cov)
    assert rc["coverage"]["missing_count"] == 0 and rc["coverage"]["failed_count"] == 1 and rc["coverage"]["translated_rendered"] == 4
    c_html_txt = Path(rc["html"]).read_text(encoding="utf-8")
    assert "Thickness ≤5 mm" not in c_html_txt and "[QA FAILED]" in c_html_txt, "P1-14 Chrome HTML leaked QA-failed text!"
    report["checks"].append("3d_5lang_chrome_and_p1_14_no_leak_ok")

    t_pdf, t_png, t_cov = sdir / "b5_typst.pdf", sdir / "b5_typst.png", sdir / "cov_typst.json"
    rt = rb.render_beautify(t_pdf, db_path=db_5l, engine="typst", layout="side-by-side", theme="industrial-red",
                            title="工业 5 语种双语手册（Typst：中/英/德/西/俄 + P1-14 失败拦截）", preview_png=t_png, coverage_path=t_cov)
    assert rt["coverage"]["missing_count"] == 0 and rt["coverage"]["failed_count"] == 1 and rt["coverage"]["translated_rendered"] == 4
    if env["unlocked"]["L3_typst"]:
        assert rt["engine_used"] == "typst" and rt["pdf"] and Path(rt["pdf"]).exists()
        if env["unlocked"]["L2_pdf_pymupdf"]:
            import pymupdf  # type: ignore
            tdoc = pymupdf.open(str(t_pdf))
            t_full = "\n".join(tdoc[i].get_text("text") for i in range(len(tdoc)))
            tdoc.close()
            assert "Thickness ≤5 mm" not in t_full and "[QA FAILED]" in t_full, "P1-14 Typst PDF leaked QA-failed text!"
        old_e = os.environ.get("IDT_DISABLE_TYPST")
        os.environ["IDT_DISABLE_TYPST"] = "1"
        try:
            rfb = rb.render_beautify(sdir / "b5_fb.pdf", db_path=db_5l, engine="typst", layout="stacked")
            assert rfb["engine_used"] == "chrome" and rfb["fallback_reason"] == "typst_not_found_fallback_to_chrome"
        finally:
            if old_e is None: os.environ.pop("IDT_DISABLE_TYPST", None)
            else: os.environ["IDT_DISABLE_TYPST"] = old_e
        report["checks"].append("3d_5lang_typst_p1_14_and_fallback_ok")

    # 3d-2 (P1-14 R3: Docling JSON texts + table_cells 省略顶层 status 但带 qa.status="failed" 0 泄漏) & 3d-3 (P1-R03)
    eng_dl = gqa.GlossaryEngine(packs)
    qa_fail_real = gqa.run_semantic_qa("厚度 ≥5 mm", "厚度 ≥5 mm", "Thickness ≤5 mm", "Thickness ≤5 mm", {}, [], eng_dl)
    assert qa_fail_real["status"] == "failed"
    dl_json = sdir / "docling_r3_p14.json"
    dl_json.write_text(json.dumps({
        "texts": [
            {"label": "Heading", "text": "前下控制臂技术规范", "tgt_text": "Front Lower Control Arm Spec", "qa": {"status": "pass", "blockers": [], "warnings": []}},
            {"label": "Body", "text": "厚度 ≥5 mm", "tgt_text": "Thickness ≤5 mm", "qa": qa_fail_real},
            {"label": "Body", "text": "未验证草稿原文", "tgt_text": "UNVERIFIED_DRAFT_LEAK"},
        ],
        "tables": [{"data": {"table_cells": [
            {"text": "锁紧螺母", "tgt_text": "Lock Nut", "status": "done"},
            {"text": "厚度 ≥5 mm", "tgt_text": "Thickness ≤5 mm", "qa": qa_fail_real},
        ]}}],
    }, ensure_ascii=False), encoding="utf-8")
    dl_c_pdf = sdir / "dl_chrome.pdf"
    dl_rc = rb.render_beautify(dl_c_pdf, input_path=dl_json, engine="chrome", layout="side-by-side", title="Docling P1-14 R3")
    assert dl_rc["coverage"]["failed_count"] == 2 and dl_rc["coverage"]["translated_rendered"] == 2 and dl_rc["coverage"]["untranslated_fallback_rendered"] == 1 and dl_rc["coverage"]["missing_count"] == 0
    dl_html = Path(dl_rc["html"]).read_text(encoding="utf-8")
    assert "Thickness ≤5 mm" not in dl_html and "UNVERIFIED_DRAFT_LEAK" not in dl_html and dl_html.count("[QA FAILED]") == 2
    if env["unlocked"]["L3_typst"] and env["unlocked"]["L2_pdf_pymupdf"]:
        import pymupdf  # type: ignore
        dl_t_pdf = sdir / "dl_typst.pdf"
        dl_rt = rb.render_beautify(dl_t_pdf, input_path=dl_json, engine="typst", layout="side-by-side", title="Docling P1-14 Typst R3")
        assert dl_rt["coverage"]["failed_count"] == 2 and dl_rt["coverage"]["translated_rendered"] == 2
        td2 = pymupdf.open(str(dl_t_pdf))
        t2_txt = "\n".join(td2[i].get_text("text") for i in range(len(td2)))
        td2.close()
        assert "Thickness ≤5 mm" not in t2_txt and "UNVERIFIED_DRAFT_LEAK" not in t2_txt and "[QA FAILED]" in t2_txt
    stale_pdf, stale_png = sdir / "r03_stale.pdf", sdir / "r03_stale.png"
    stale_pdf.write_bytes(b"%PDF-STALE-E2E"); stale_png.write_bytes(b"PNG-STALE-E2E")
    orig_rb_run = rb.subprocess.run
    rb.subprocess.run = lambda cmd, *_a, **_kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="chrome failed")  # type: ignore[assignment]
    try:
        try:
            rb.render_beautify(stale_pdf, input_path=dl_json, engine="chrome", preview_png=stale_png)
            raise AssertionError("P1-R03 render_beautify must fail when Chrome returns exit code 1")
        except RuntimeError:
            pass
        assert stale_pdf.read_bytes() == b"%PDF-STALE-E2E" and stale_png.read_bytes() == b"PNG-STALE-E2E"
    finally:
        rb.subprocess.run = orig_rb_run
    report["checks"].append("3d_p1_14_docling_and_p1_r03_exit1_guard_ok")

    if visual_dir and env["unlocked"]["L2_pdf_pymupdf"] and rc["pdf"] and rt["pdf"]:
        stitch_panels(
            [("Chrome HTML->PDF (ZH/EN/DE/ES/RU + [QA FAILED])", stack_vertical(pdf_to_pngs(Path(rc["pdf"]), sdir / "cp", 150, 2), sdir / "cs.png")),
             ("Typst Native PDF (ZH/EN/DE/ES/RU + [QA FAILED])", stack_vertical(pdf_to_pngs(Path(rt["pdf"]), sdir / "tp", 150, 2), sdir / "ts.png"))],
            visual_dir / "03d_beautify_5lang_chrome_vs_typst.png",
            "Scenario 3d: 5 Official Languages (ZH/EN/DE/ES/RU) Chrome vs Typst + Codex P1-14 QA-Failed Guard",
            f"Coverage=6/6 (translated=4, preserved=1, failed=1, missing=0) | Bad candidate 'Thickness ≤5 mm' blocked 100%",
        )
        report["checks"].append("3d_visual_png_generated")
    return report


# ---------------------------------------------------------------------------
# 场景 4：图片 4+1 模式 + Codex P0-01 / P1-01 / P1-08 (RGBA 无损落盘) / P1-14
# ---------------------------------------------------------------------------

def _commit_image_translations(db_path: Path, mapping: dict[str, str]) -> dict:
    b = mf.next_batch(db_path, 100, None)
    units_out = []
    for u in b["units"]:
        sm = u["src_masked"]
        tgt = next((v for k, v in mapping.items() if k in sm), None)
        if tgt is None:
            tgt = tapi._mock_translate_text(sm, u.get("matched_terms", []), b["target_lang"])
        units_out.append({"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": tgt})
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(_batch_payload(b, units_out), tf, ensure_ascii=False)
        tf_path = Path(tf.name)
    try:
        res = mf.commit_batch(db_path, tf_path)
    finally:
        tf_path.unlink(missing_ok=True)
    assert res["failed"] == 0, f"Image commit QA failed: {res}"
    return res


def run_scenario_4_images(work_dir: Path, visual_dir: Path | None, env: dict) -> dict:
    sdir = work_dir / "s4_images"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S4_images", "checks": []}

    if not (env["unlocked"]["L2_ocr_rapidocr"] and env["python_libs"].get("PIL") and env["python_libs"].get("cv2")):
        dummy = sdir / "stdlib_demo.png"
        dummy.write_bytes(make_valid_png_bytes(400, 240, (255, 255, 255)))
        ocr_j = sdir / "ocr.json"
        ocr_j.write_text(json.dumps([
            {"text": "∅42.0 H7", "bbox": [40, 40, 160, 75]},
            {"text": "前下控制臂安装孔", "bbox": [40, 110, 260, 145]},
            {"text": "厚度 ≥5 mm", "bbox": [40, 170, 200, 205]},
        ], ensure_ascii=False), encoding="utf-8")
        db_j = sdir / "stdlib_img.sqlite"
        ai.extract_image(dummy, db_j, packs, "en", {}, ocr_mode="json", ocr_json=ocr_j)
        # P1-14: 故意把 厚度 ≥5 mm 翻错成 Thickness ≤5 mm -> 标 failed，确认图例与宣传图绝不泄漏错译！
        bj = mf.next_batch(db_j, 10, None)
        oj = sdir / "stdlib_out.json"
        oj.write_text(json.dumps(_batch_payload(bj, [
            {"item_id": u["item_id"], "attempt_no": u["attempt_no"],
             "tgt_masked": "Thickness ≤5 mm" if "厚度" in u["src_masked"] else "Front Lower Control Arm Mounting Bore"}
            for u in bj["units"]
        ]), ensure_ascii=False), encoding="utf-8")
        assert mf.commit_batch(db_j, oj)["failed"] == 1
        tp = ai.render_three_piece(dummy, db_j, sdir / "three_piece_stdlib")
        assert tp["sha256_verified"] and tp["failed_items"] == 1
        assert "Thickness ≤5 mm" not in Path(tp["legend_html"]).read_text(encoding="utf-8")
        ps = ai.render_poster(dummy, db_j, sdir / "poster_stdlib.png")
        assert ps["failed_count"] == 1 and "Thickness ≤5 mm" not in Path(ps["html"]).read_text(encoding="utf-8")
        report["checks"].append("4_stdlib_ocr_json_three_piece_poster_and_p1_14_ok")
        return report

    import numpy as np  # type: ignore
    from PIL import Image  # type: ignore

    imgs = build_test_images(sdir / "inputs")

    # 4a: 尺寸图三件套
    db1 = sdir / "img1.sqlite"
    st1 = ai.extract_image(imgs["dim_drawing"], db1, packs, "en", {}, ocr_mode="rapidocr")
    assert st1["locked"] >= 3 and st1["translatable"] >= 3
    # P1-01: 复用 db1 抽取第二张图必须拒绝
    try:
        ai.extract_image(imgs["exploded_3x"], db1, packs, "en", {}, ocr_mode="rapidocr")
        raise AssertionError("P1-01 image DB reuse must raise RuntimeError")
    except RuntimeError:
        pass
    _commit_image_translations(db1, {
        "前下控制臂安装孔": "Front Lower Control Arm Mounting Bore",
        "去毛刺倒角": "Deburr & Chamfer",
        "表面阴极电泳处理": "Cathodic Electrophoretic Coating (E-Coat)",
        "未注公差": 'General Tolerances per <x id="P1"/>',
    })
    tp1 = ai.render_three_piece(imgs["dim_drawing"], db1, sdir / "out_img1_3pc")
    assert tp1["sha256_verified"] and tp1["badge_overlaps_locked"] == 0 and tp1["failed_items"] == 0
    report["checks"].append("4a_img1_three_piece_and_p1_01_ok")

    # 4b: 3×重复「锁紧螺母」爆炸图
    db2 = sdir / "img2.sqlite"
    ai.extract_image(imgs["exploded_3x"], db2, packs, "en", {}, ocr_mode="rapidocr")
    conn2 = mf.open_db(db2)
    nut_rows = conn2.execute("SELECT locator FROM items WHERE src_text='锁紧螺母'").fetchall()
    conn2.close()
    assert len(nut_rows) == 3 and len({r["locator"] for r in nut_rows}) == 3
    _commit_image_translations(db2, {"悬架连接件爆炸示意图": "Suspension Fastener Exploded View", "锁紧螺母": "Lock Nut", "橡胶衬套": "Rubber Bushing"})
    tp2 = ai.render_three_piece(imgs["exploded_3x"], db2, sdir / "out_img2_3pc")
    assert tp2["sha256_verified"] and tp2["badge_overlaps_locked"] == 0 and tp2["numbered_items"] >= 5
    report["checks"].append("4b_img2_3x_duplicate_lock_nut_ok")

    # 4c (P1-08 + P0-01 + 多语种 EN/DE/RU): RGBA 透明边白底铭牌
    db3_en = sdir / "img3_en.sqlite"
    ai.extract_image(imgs["nameplate"], db3_en, packs, "en", {}, ocr_mode="rapidocr")
    _commit_image_translations(db3_en, {
        "合格铭牌": "Demo Industrial Mfg. Co., Ltd. Nameplate",
        "前下控制臂总成": "Front Lower Control Arm Assembly",
        "阴极电泳": "E-Coat ≥720h",
        "拧紧扭矩": "Tightening Torque 85 ±5 Nm",
    })
    # P1-08: 拒绝 .jpg/.jpeg 有损输出；P0-01: 拒绝覆写原图
    for bad_out in (sdir / "bad_lossy.jpg", imgs["nameplate"]):
        try:
            ai.render_inplace(imgs["nameplate"], db3_en, bad_out)
            raise AssertionError(f"render_inplace must reject {bad_out.name}")
        except RuntimeError:
            pass
    out3_en = sdir / "img3_en.png"
    ip3_en = ai.render_inplace(imgs["nameplate"], db3_en, out3_en)
    assert ip3_en["output_mode"] == "RGBA" and ip3_en["verified_from_disk"] is True and ip3_en["locked_max_diff"] == 0 and ip3_en["outside_mask_max_diff"] == 0
    # 从磁盘独立重读，断言 RGBA 透明角点 alpha==0 且锁定件号带全 4 通道 Diff==0
    orig3 = np.array(Image.open(imgs["nameplate"]))
    disk_en = np.array(Image.open(out3_en))
    assert disk_en.shape == orig3.shape and int(disk_en[5, 5, 3]) == 0
    assert int(np.max(np.abs(orig3[160:240, 65:945].astype(np.int16) - disk_en[160:240, 65:945].astype(np.int16)))) == 0

    # 德语（äöüß）+ 俄语（西里尔）RGBA 原位替字
    db3_de, db3_ru = sdir / "img3_de.sqlite", sdir / "img3_ru.sqlite"
    ai.extract_image(imgs["nameplate"], db3_de, packs, "de", {}, ocr_mode="rapidocr")
    _commit_image_translations(db3_de, {
        "合格铭牌": "Prüfschild — Muster Fertigung GmbH",
        "前下控制臂总成": "Vorderer unterer Querlenker",
        "阴极电泳": "KTL-Beschichtung ≥720h",
        "拧紧扭矩": "Anziehmoment 85 ±5 Nm",
    })
    out3_de = sdir / "img3_de.png"
    ip3_de = ai.render_inplace(imgs["nameplate"], db3_de, out3_de)
    assert ip3_de["output_mode"] == "RGBA" and ip3_de["verified_from_disk"] is True and ip3_de["replaced_count"] >= 3

    ai.extract_image(imgs["nameplate"], db3_ru, packs, "ru", {}, ocr_mode="rapidocr")
    _commit_image_translations(db3_ru, {
        "合格铭牌": "Паспорт изделия — Демо Завод",
        "前下控制臂总成": "Передний нижний рычаг",
        "阴极电泳": "Катафорез ≥720h",
        "拧紧扭矩": "Момент затяжки 85 ±5 Nm",
    })
    out3_ru = sdir / "img3_ru.png"
    ip3_ru = ai.render_inplace(imgs["nameplate"], db3_ru, out3_ru)
    assert ip3_ru["output_mode"] == "RGBA" and ip3_ru["verified_from_disk"] is True and ip3_ru["replaced_count"] >= 3
    report["img3_rgba"] = {"mode": ip3_en["output_mode"], "en": ip3_en["replaced_count"], "de": ip3_de["replaced_count"], "ru": ip3_ru["replaced_count"], "corner_alpha": int(disk_en[5, 5, 3])}
    report["checks"].append("4c_p1_08_rgba_lossless_disk_verify_en_de_ru_ok")

    # 4d: 斜线压轮廓防误擦转图例
    db4 = sdir / "img4.sqlite"
    st4 = ai.extract_image(imgs["hatch_overlap"], db4, packs, "en", {}, ocr_mode="rapidocr")
    assert st4["overlap_danger"] >= 2
    _commit_image_translations(db4, {"热模锻": "Hot Die Forging Section", "高频淬火": "Local Induction Hardening Zone", "底部安全区": "Bottom Safe Zone: Deburred PASS"})
    out4, leg4 = sdir / "img4_guarded.png", sdir / "img4_leg.html"
    ip4 = ai.render_inplace(imgs["hatch_overlap"], db4, out4, legend_out=leg4)
    assert ip4["deferred_to_legend_count"] >= 2 and ip4["outside_mask_max_diff"] == 0
    o4, d4 = np.array(Image.open(imgs["hatch_overlap"]).convert("RGB")), np.array(Image.open(out4).convert("RGB"))
    assert int(np.max(np.abs(o4[60:420, 60:940].astype(np.int16) - d4[60:420, 60:940].astype(np.int16)))) == 0
    report["checks"].append("4d_img4_hatch_overlap_guard_ok")

    # 4e: 宣传图 2× PNG + P1-14 QA-Failed 全 3 链路严禁透传测试
    db5 = sdir / "img5.sqlite"
    ai.extract_image(imgs["promo_poster"], db5, packs, "en", {}, ocr_mode="rapidocr")
    _commit_image_translations(db5, {
        "高耐久汽车底盘": "High-Durability Automotive Chassis Control Arm Assembly",
        "压铸铝合金": "Lightweight Die-Cast Aluminum Alloy Structure",
        "盐雾试验": 'Salt Spray Test ≥720h (<x id="P1"/>)',
        "动静刚度比": "Precision-Tuned Dynamic-to-Static Stiffness Ratio",
        "疲劳寿命": "Fatigue Life: 500,000 Load Cycles",
    })
    out5 = sdir / "img5_poster_2x.png"
    ps5 = ai.render_poster(imgs["promo_poster"], db5, out5, theme="industrial-red")
    assert ps5["chrome_rendered_2x"] is True and out5.exists()
    with Image.open(out5) as ip5:
        assert ip5.width >= 2000
        report["img5_poster_px"] = list(ip5.size)

    # P1-14 图片全 3 链路验证：向 db3_en 副本注入 1 条 QA 失败错译（≥720h -> ≤720h），验证图例/原位/海报全部拒放行
    db_fail = sdir / "img3_p14_fail.sqlite"
    shutil.copy2(db3_en, db_fail)
    cf = mf.open_db(db_fail)
    cf.execute("UPDATE items SET tgt_text='BAD_LEAK ≤720h', status='failed', qa_json='{\"status\":\"failed\",\"blockers\":[\"flip\"]}' WHERE src_text LIKE '%720h%'")
    cf.commit(); cf.close()
    tp_f = ai.render_three_piece(imgs["nameplate"], db_fail, sdir / "p14_3pc")
    assert tp_f["failed_items"] == 1 and "BAD_LEAK" not in Path(tp_f["legend_html"]).read_text(encoding="utf-8")
    ip_f = ai.render_inplace(imgs["nameplate"], db_fail, sdir / "p14_ip.png")
    assert ip_f["failed_count"] == 1 and "BAD_LEAK" not in Path(ip_f["supplement_legend"]).read_text(encoding="utf-8")
    ps_f = ai.render_poster(imgs["nameplate"], db_fail, sdir / "p14_poster.png")
    assert ps_f["failed_count"] == 1 and "BAD_LEAK" not in Path(ps_f["html"]).read_text(encoding="utf-8")
    # P1-R03: Chrome exit 1 绝不把已有旧海报 PNG 误报成功
    stale_p5 = sdir / "r03_stale_poster.png"
    stale_p5.write_bytes(b"STALE-POSTER-BYTES")
    orig_ai_run = ai.subprocess.run
    ai.subprocess.run = lambda cmd, *_a, **_kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="chrome crash")  # type: ignore[assignment]
    try:
        ps_fail = ai.render_poster(imgs["promo_poster"], db5, stale_p5)
        assert ps_fail["chrome_rendered_2x"] is False and ps_fail["out"] is None and stale_p5.read_bytes() == b"STALE-POSTER-BYTES"
    finally:
        ai.subprocess.run = orig_ai_run
    report["checks"].append("4e_promo_poster_2x_p1_14_and_p1_r03_ok")

    if visual_dir:
        stitch_panels([("Original Dim Drawing", imgs["dim_drawing"]), ("02 Annotated Numbered", Path(tp1["annotated_png"])), ("03 Bilingual Legend", Path(tp1["legend_png"]))],
                      visual_dir / "04a_img1_dim_three_piece.png", "Scenario 4a: Dimension Drawing Three-Piece (SHA-256 Verified, 0 Overlap)", max_panel_w=640)
        stitch_panels([("Original Exploded (3x 锁紧螺母)", imgs["exploded_3x"]), ("02 Annotated (3 Distinct Bubbles)", Path(tp2["annotated_png"])), ("03 Bilingual Legend", Path(tp2["legend_png"]))],
                      visual_dir / "04b_img2_exploded_3x.png", "Scenario 4b: Exploded Diagram 3x Duplicate '锁紧螺母'", max_panel_w=640)
        stitch_panels([("Original RGBA (Checkerboard=Alpha 0)", imgs["nameplate"]), ("Inplace EN (RGBA Disk Diff=0)", out3_en),
                       ("Inplace DE (äöüß, RGBA)", out3_de), ("Inplace RU (Cyrillic, RGBA)", out3_ru)],
                      visual_dir / "04c_img3_nameplate_rgba_en_de_ru.png",
                      "Scenario 4c (P1-08): RGBA Transparent PNG Lossless Disk-Verified Inplace (EN / DE / RU)",
                      f"mode=RGBA | corner_alpha={int(disk_en[5, 5, 3])} | locked_max_diff=0 | verified_from_disk=True", max_panel_w=540)
        leg4_png = sdir / "img4_leg.png"
        html_to_png_chrome(leg4, leg4_png, 980, 560)
        stitch_panels([("Original Hatched Drawing", imgs["hatch_overlap"]), ("Safe-Guarded Output (Hatch Diff=0)", out4), ("Supplement Legend", leg4_png if leg4_png.exists() else None)],
                      visual_dir / "04d_img4_hatch_overlap_guard.png", "Scenario 4d: Diagonal Hatch Overlap Guard", max_panel_w=640)
        stitch_panels([("Original Promo Graphic", imgs["promo_poster"]), ("Beautified 2x Industrial Poster", out5)],
                      visual_dir / "04e_img5_promo_poster.png", "Scenario 4e: Mode-B Beautified Poster (2x Hi-Res PNG)", f"size={report['img5_poster_px']}", max_panel_w=860)
        report["checks"].append("4f_all_5_visual_pngs_generated")
    return report


# ---------------------------------------------------------------------------
# 场景 5：50 页风险抽样 + 断点恢复 + Codex P1-09..P1-13 全量对抗
# ---------------------------------------------------------------------------

def run_scenario_5_large_pdf_api_qa(work_dir: Path, env: dict) -> dict:
    sdir = work_dir / "s5_large_qa"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S5_large_pdf_api_qa", "checks": []}

    db_api = sdir / "api_job.sqlite"
    if env["unlocked"]["L2_pdf_pymupdf"]:
        f_50 = sdir / "manual_50p.pdf"
        build_pdf_50pages(f_50)
        st = apdf.extract_pdf(f_50, db_api, packs, pages_spec="preview-risk", target_lang="en")
        sel = st["selected_pages"]
        assert len(sel) == 3 and 1 not in sel and 2 not in sel and 27 in sel and 38 in sel and 50 in st["needs_ocr"]
        report["preview_risk_50p"] = {"selected_pages": sel, "needs_ocr": st["needs_ocr"]}
        report["checks"].append("5a_50p_preview_risk_smart_sampling_and_ocr_detect_ok")
    else:
        f_fb = sdir / "stdlib_api.xlsx"
        build_excel_inline_homograph(f_fb)
        ax.extract_xlsx(f_fb, db_api, packs, "en", {})
        report["checks"].append("5a_stdlib_db_prepared_ok")

    # 5b: 中途中断 + 崩溃 running 恢复（含 manifest.recover_running）+ 注入 3 个 QA 阻断自动修复
    r1 = tapi.run_translation(db_api, batch_size=8, concurrency=2, max_batches=1, max_retries=2, mock_translator=True, mock_inject_qa_fail=3)
    assert r1["batches_processed"] == 1
    conn = mf.open_db(db_api)
    p_one = conn.execute("SELECT item_id FROM items WHERE translatable=1 AND status='pending' LIMIT 1").fetchone()
    if p_one:
        conn.execute("UPDATE items SET status='running', attempt_no=attempt_no+1 WHERE item_id=?", (p_one["item_id"],))
        conn.commit()
    conn.close()
    r2 = tapi.run_translation(db_api, batch_size=12, concurrency=4, max_batches=0, max_retries=2, mock_translator=True)
    assert r2["still_failed"] == 0 and r2["funnel"]["pending_or_running"] == 0 and r2["qa_retried_items"] >= 3 and r2["qa_fixed_on_retry"] >= 3
    if p_one:
        assert r2["recovered_running"] >= 1
    report["api_resume_and_retry"] = {"recovered_running": r2["recovered_running"], "qa_retried": r2["qa_retried_items"], "qa_fixed": r2["qa_fixed_on_retry"], "done": r2["funnel"]["translated_done"]}
    report["checks"].append("5b_interrupt_resume_crash_recovery_and_qa_retry_fix_ok")

    # 5c: P1-09 / P1-10（含原词库文件删除后快照生效）/ P1-13 (160 缓存命中 + 1 新项) / P2 (同句别名 2× 全检) / V01
    eng = gqa.GlossaryEngine(packs)
    assert gqa.run_semantic_qa("温度 -40 °C", "温度 -40 °C", "Temperature 40 °C", "Temperature 40 °C", {}, [], eng)["status"] == "failed"
    assert gqa.run_semantic_qa("厚度 <5 mm", "厚度 <5 mm", "Thickness >5 mm", "Thickness >5 mm", {}, [], eng)["status"] == "failed"
    assert gqa.run_semantic_qa("扭矩 85 ±5 N·m", "扭矩 85 ±5 N·m", "Torque 58 ±5 N·m", "Torque 58 ±5 N·m", {}, [], eng)["status"] == "failed"
    m_ep, d_ep = eng.mask_dnt("选用EPDM材料")
    assert "EPDM" in d_ep.values() and gqa.run_semantic_qa("选用EPDM材料", m_ep, "Use NBR", "Use NBR", d_ep, [], eng)["status"] == "failed"
    m_i9, d_i9 = eng.mask_dnt("按ISO9227试验")
    assert "ISO9227" in d_i9.values() and gqa.run_semantic_qa("按ISO9227试验", m_i9, f"NSS per {m_i9}", "NSS per ISO9227", d_i9, [], eng)["status"] == "failed"
    mt_alias = eng.match_terms("全检及百分百检验")
    assert gqa.run_semantic_qa("全检及百分百检验", "全检及百分百检验", "100% Inspection and 100% Inspection", "100% Inspection and 100% Inspection", {}, mt_alias, eng)["status"] == "pass"

    # P1-10: 拷贝临时词库建单后立刻删除磁盘词库，验证 commit_batch 依靠冻结快照依然阻断 ISO9227->NSS
    tmp_pdir = sdir / "ephemeral_packs"
    tmp_pdir.mkdir()
    tmp_packs = [shutil.copy2(p, tmp_pdir / p.name) for p in packs]
    f_ep = sdir / "ephem.xlsx"
    build_excel_inline_homograph(f_ep)
    db_ep = sdir / "ephem.sqlite"
    ax.extract_xlsx(f_ep, db_ep, tmp_packs, "en", {})
    shutil.rmtree(tmp_pdir)  # 删除原词库文件！
    b_ep = mf.next_batch(db_ep, 20, None)
    f2_u = next(u for u in b_ep["units"] if u["locator"] == "多义明细!F2")
    oj_ep = sdir / "ep_bad.json"
    oj_ep.write_text(json.dumps(_batch_payload(b_ep, [{"item_id": f2_u["item_id"], "attempt_no": f2_u["attempt_no"], "tgt_masked": 'Front Lower Control Arm Rubber Bushing, 720h NSS (<x id="P1"/>)'}])), encoding="utf-8")
    assert mf.commit_batch(db_ep, oj_ep)["failed"] == 1, "P1-10 frozen snapshot MUST still block ISO 9227->NSS after pack files deleted!"

    # 5d (P0-01 probe/next_batch + chdir 相对建库拒覆写 + P1-R02 --no-recover-running + P1-R04 重启 3 次累计派发=3)
    assert subprocess.run([sys.executable, str(SCRIPTS / "probe.py"), str(f_ep), "--out", str(f_ep)], capture_output=True, text=True, timeout=30).returncode != 0
    for bad_nb in (f_ep, db_ep):
        try:
            mf.next_batch(db_ep, 1, bad_nb)
            raise AssertionError("P0-01 next_batch must block protected path")
        except RuntimeError:
            pass
    cd_a, cd_b = sdir / "cd_a", sdir / "cd_b"
    cd_a.mkdir(); cd_b.mkdir()
    rel_x = cd_a / "spec.xlsx"
    build_excel_inline_homograph(rel_x)
    rel_sha = pr.sha256_file(rel_x)
    rel_db = cd_a / "rel.sqlite"
    orig_cwd = os.getcwd()
    try:
        os.chdir(cd_a)
        ax.extract_xlsx(Path("spec.xlsx"), Path("rel.sqlite"), packs, "en", {})
        os.chdir(cd_b)
        try:
            mf.next_batch(rel_db, 1, rel_x)
            raise AssertionError("P0-01 chdir relative extract must refuse overwriting abs source")
        except RuntimeError:
            pass
    finally:
        os.chdir(orig_cwd)
    assert pr.sha256_file(rel_x) == rel_sha

    db_nr = sdir / "r02_no_recover.sqlite"
    ax.extract_xlsx(f_ep, db_nr, packs, "en", {})
    b_ag = mf.next_batch(db_nr, 1, None)
    r_nr = tapi.run_translation(db_nr, batch_size=20, concurrency=2, mock_translator=True, recover_running=False)
    assert r_nr["recovered_running"] == 0 and r_nr["remaining_running"] == 1 and r_nr["running_untouched"] == 1
    ag_j = sdir / "ag_r02.json"
    ag_j.write_text(json.dumps(_batch_payload(b_ag, [{"item_id": b_ag["units"][0]["item_id"], "attempt_no": 1, "tgt_masked": "Part Code"}])), encoding="utf-8")
    assert mf.commit_batch(db_nr, ag_j)["committed"] == 1

    # P1-R04: 永久失败接口 + max_retries=2 连续启动 3 次，累计派发严格为 3（3 + 0 + 0）
    db_r04 = sdir / "r04_persist.sqlite"
    c_r04 = mf.open_db(db_r04, init=True)
    mf.set_meta(c_r04, {"source_file": str(sdir / "r04.txt"), "source_sha256": "hr04", "target_lang": "en", "glossary_version": eng.version_tag})
    mf.store_glossary_snapshot(c_r04, packs, {})
    c_r04.execute(
        "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
        "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,glossary_version,status,attempt_no,updated_at) "
        "VALUES('r04_1','r04.txt','hr04','L1','c','c','厚度 ≥5 mm','厚度 ≥5 mm','{}','[]',1,'','k1',?,'pending',0,?)",
        (eng.version_tag, mf.now_iso()),
    )
    c_r04.commit(); c_r04.close()
    hits_r04 = [0]

    class _PermFailHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            hits_r04[0] += 1
            ln = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(ln).decode("utf-8"))
            payload = json.loads(req["messages"][1]["content"])
            resp = {"choices": [{"message": {"content": json.dumps({"units": [
                {"item_id": u["item_id"], "tgt_masked": "Thickness ≤5 mm"} for u in payload["units"]
            ]})}}]}
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers()
            self.wfile.write(raw)
        def log_message(self, *_args):
            pass

    srv_r04 = HTTPServer(("127.0.0.1", 0), _PermFailHandler)
    threading.Thread(target=srv_r04.serve_forever, daemon=True).start()
    try:
        old_k = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test-placeholder-key"
        try:
            res_runs = [tapi.run_translation(db_r04, batch_size=10, concurrency=1, max_retries=2,
                                             base_url=f"http://127.0.0.1:{srv_r04.server_port}/v1", model="mock-ep", mock_translator=False)
                        for _ in range(3)]
        finally:
            if old_k is None: os.environ.pop("OPENAI_API_KEY", None)
            else: os.environ["OPENAI_API_KEY"] = old_k
    finally:
        srv_r04.shutdown(); srv_r04.server_close()
    assert [r["units_dispatched"] for r in res_runs] == [3, 0, 0] and hits_r04[0] == 3
    report["checks"].append("5d_p0_01_chdir_p1_r02_and_p1_r04_persistent_retry_cap_ok")

    # P1-13: 160 连续缓存命中 + 第 161 条不同，全部 161 完成
    db_161 = sdir / "c161.sqlite"
    c161 = mf.open_db(db_161, init=True)
    mf.set_meta(c161, {"source_file": "c161.txt", "source_sha256": "h161", "target_lang": "en", "glossary_version": eng.version_tag})
    mf.store_glossary_snapshot(c161, packs, {})
    ts = mf.now_iso()
    kd, kl = mf.make_cache_key("锁紧螺母", "en", "c", "c", eng.version_tag), mf.make_cache_key("橡胶衬套", "en", "c", "c", eng.version_tag)
    c161.executemany(
        "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,status,attempt_no,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(f"x{i:03d}", "c161.txt", "h161", f"L{i}", "c", "c", "锁紧螺母", "锁紧螺母", "{}", "[]", 1, "", kd, "pending", 0, ts) for i in range(1, 161)]
        + [("x161", "c161.txt", "h161", "L161", "c", "c", "橡胶衬套", "橡胶衬套", "{}", "[]", 1, "", kl, "pending", 0, ts)],
    )
    c161.commit(); c161.close()
    r161 = tapi.run_translation(db_161, batch_size=20, concurrency=4, mock_translator=True)
    assert r161["funnel"]["translated_done"] == 161 and r161["funnel"]["pending_or_running"] == 0
    report["checks"].append("5c_p1_09_p1_10_snapshot_p1_13_161_and_p2_alias_ok")
    return report


# ---------------------------------------------------------------------------
# 场景 6：代码行数预算、模板体积、词库全量自检与 doctor.sh run 统一入口
# ---------------------------------------------------------------------------

def run_scenario_6_budgets_and_packs() -> dict:
    budgets = {
        "adapter_docx.py": 480, "adapter_xlsx.py": 500, "adapter_pdf.py": 460,
        "adapter_pdf_rotated.py": 180, "manifest.py": 460, "glossary_qa.py": 460, "translate_api.py": 460,
        "adapter_image.py": 420, "render_beautify.py": 400, "probe.py": 340,
        "crop_visuals.py": 420, "render_bilingual_doc.py": 460,
        "render_preserve_layout.py": 460, "generate_mode_preview.py": 450,
    }
    line_counts = {}
    for fname, limit in budgets.items():
        p = SCRIPTS / fname
        cnt = len(p.read_text(encoding="utf-8").splitlines())
        line_counts[fname] = f"{cnt}/{limit}"
        assert cnt <= limit, f"Line budget exceeded: {fname} ({cnt} > {limit})"
    skill_lines = len((SKILL_DIR / "SKILL.md").read_text(encoding="utf-8").splitlines())
    line_counts["SKILL.md"] = f"{skill_lines}/200"
    assert skill_lines <= 200

    assert not (TEMPLATES_DIR / "rtl_patch.html").exists(), "Removed RTL template rtl_patch.html should not remain"
    tpl_bytes = sum(p.stat().st_size for p in TEMPLATES_DIR.rglob("*") if p.is_file())
    assert 0 < tpl_bytes < 100_000

    ids, unique_zh = set(), set()
    for p in all_pack_paths():
        for entry in json.loads(p.read_text(encoding="utf-8")).get("entries", []):
            assert entry["id"] not in ids
            ids.add(entry["id"]); unique_zh.add(entry["zh"])
            if entry["zh"] == "盐雾试验":
                assert "NSS" not in entry["en"] and "NSS" not in entry.get("safe_short", "")
    assert len(unique_zh) >= 200
    eng = gqa.GlossaryEngine(all_pack_paths())
    for src, rec in eng.entries_by_src.items():
        if src != rec["zh"]:
            continue
        sm, dnt = eng.mask_dnt(src)
        mt = eng.match_terms(src)
        for field in ("en", "safe_short"):
            tgt = rec.get(field, "")
            if not tgt:
                continue
            tm = tgt
            for pid, orig in dnt.items():
                tm = tm.replace(orig, f'<x id="{pid}"/>')
            qa = gqa.run_semantic_qa(src, sm, tm, tgt, dnt, mt, eng, target_lang="en")
            assert qa["status"] == "pass", f"Official pack self-QA failed: {rec['id']} {src}->{tgt}: {qa}"

    # P2 验证：doctor.sh run 统一解释器入口正常跑通
    doc_sh = SCRIPTS / "doctor.sh"
    res = subprocess.run(["bash", str(doc_sh), "run", "probe.py", "--env-only"], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0 and json.loads(res.stdout)["versions"]["build_version"] == pr.VERSIONS["build_version"]

    return {
        "scenario": "S6_budgets_packs_and_doctor_run",
        "line_counts": line_counts,
        "templates_bytes": tpl_bytes,
        "unique_terms": len(unique_zh),
        "checks": ["6a_all_script_and_skill_budgets_ok", "6b_templates_5lang_under_100kb_ok", "6c_250_terms_self_qa_ok", "6d_doctor_run_unified_entry_ok"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="industrial-doc-translate E2E 多场景测试与视觉比对")
    ap.add_argument("--visual-dir", help="保存原件 vs 译件视觉比对 PNG 的目录")
    ap.add_argument("--scenarios", default="1,2,3,4,5,6", help="逗号分隔运行的场景编号（默认 1,2,3,4,5,6）")
    args = ap.parse_args()
    visual_dir = Path(args.visual_dir) if args.visual_dir else None
    wanted = {s.strip() for s in args.scenarios.split(",") if s.strip()}
    env = pr.probe_env()
    results = []
    with tempfile.TemporaryDirectory(prefix="idt_e2e_") as td:
        t = Path(td)
        if "1" in wanted: results.append(run_scenario_1_excel(t, visual_dir, env))
        if "2" in wanted: results.append(run_scenario_2_docx(t, visual_dir, env))
        if "3" in wanted: results.append(run_scenario_3_pdf_and_beautify(t, visual_dir, env))
        if "4" in wanted: results.append(run_scenario_4_images(t, visual_dir, env))
        if "5" in wanted: results.append(run_scenario_5_large_pdf_api_qa(t, env))
        if "6" in wanted: results.append(run_scenario_6_budgets_and_packs())
    print(json.dumps({"python": env["python"], "mode": "full_venv" if env["unlocked"]["L2_ooxml_lxml_inplace"] else "stdlib_fallback", "results": results}, ensure_ascii=False, indent=2))
    return 0


def test_e2e_all_scenarios() -> None:
    env = pr.probe_env()
    with tempfile.TemporaryDirectory(prefix="idt_e2e_") as td:
        t = Path(td)
        run_scenario_1_excel(t, None, env)
        run_scenario_2_docx(t, None, env)
        run_scenario_3_pdf_and_beautify(t, None, env)
        run_scenario_4_images(t, None, env)
        run_scenario_5_large_pdf_api_qa(t, env)
        run_scenario_6_budgets_and_packs()


if __name__ == "__main__":
    sys.exit(main())
