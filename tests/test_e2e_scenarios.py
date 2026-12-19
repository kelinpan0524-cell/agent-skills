#!/usr/bin/env python3
"""
industrial-doc-translate 全场景端到端测试与视觉比对套件（100% 虚构工业样件，零真实业务数据）。
支持双环境运行：
  1. 本机满血 .venv 全量 6 场景测试 + 生成原件 vs 译件并排视觉比对图（--visual-dir）；
  2. 零第三方包纯 Python 3.12 标准库（python -I -S）云电脑 Fallback 基础全链路测试。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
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
import xml.etree.ElementTree as ET
import zipfile
import zlib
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


def find_cjk_font() -> str | None:
    candidates = [
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    for p in candidates:
        if Path(p).exists():
            return p
    return None


def make_valid_png_bytes(width: int = 120, height: int = 80, rgb: tuple[int, int, int] = (46, 108, 178), label: str = "") -> bytes:
    """生成合法 PNG 字节流；有 Pillow 时画清晰图标，零依赖时用纯标准库 zlib/struct 编码。"""
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
        import io
        im = Image.new("RGB", (width, height), rgb)
        dr = ImageDraw.Draw(im)
        dr.rectangle([2, 2, width - 3, height - 3], outline=(255, 255, 255), width=2)
        if label:
            fnt = None
            fp = find_cjk_font()
            if fp:
                try:
                    fnt = ImageFont.truetype(fp, max(12, min(18, height // 4)))
                except Exception:
                    fnt = None
            dr.text((8, height // 3), label, fill=(255, 255, 255), font=fnt)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        r, g, b = rgb
        row = b"\x00" + bytes([r, g, b]) * width
        raw = row * height

        def _chunk(ctype: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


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
        # macOS headless LibreOffice 默认 fontconfig 缺系统 CJK 字体目录，注入临时 fonts.conf 确保原件中文清晰渲染
        if platform.system() == "Darwin":
            fc = Path(prof) / "fonts.conf"
            fc.write_text(
                '<?xml version="1.0"?>\n'
                '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
                "<fontconfig>\n"
                "  <dir>/System/Library/Fonts</dir>\n"
                "  <dir>/System/Library/Fonts/Supplemental</dir>\n"
                "  <dir>/Applications/LibreOffice.app/Contents/Resources/fonts/truetype</dir>\n"
                f"  <cachedir>{Path(tempfile.gettempdir()) / 'idt_fc_cache'}</cachedir>\n"
                "</fontconfig>\n",
                encoding="utf-8",
            )
            run_env["FONTCONFIG_FILE"] = str(fc)
        cmd = [
            soffice,
            f"-env:UserInstallation=file://{prof}",
            "--headless", "--norestore", "--nofirststartwizard",
            "--convert-to", fmt, "--outdir", str(out_dir), str(src),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=run_env)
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
        pix = doc[idx].get_pixmap(dpi=dpi)
        p = out_dir / f"{pdf_path.stem}_p{idx + 1}.png"
        pix.save(str(p))
        paths.append(p)
    doc.close()
    return paths


def html_to_png_chrome(html_path: Path, out_png: Path, width: int = 1280, height: int = 900) -> bool:
    chrome = pr.find_chrome()
    if not chrome:
        return False
    out_png.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
        "--force-device-scale-factor=2", f"--window-size={width},{height}",
        "--virtual-time-budget=2500", f"--screenshot={out_png}",
        html_path.resolve().as_uri(),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    return res.returncode == 0 and out_png.exists() and out_png.stat().st_size > 0


def stitch_panels(
    panels: list[tuple[str, Path | None]],
    out_png: Path,
    title: str,
    subtitle: str = "",
    max_panel_w: int = 920,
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
        im = Image.open(p).convert("RGB")
        im.thumbnail((max_panel_w, max_panel_h), Image.Resampling.LANCZOS)
        loaded.append((lbl, im))

    pad = 20
    header_h = 74 if subtitle else 50
    label_h = 34
    total_w = pad + sum(im.width + pad for _, im in loaded)
    max_h = max(im.height for _, im in loaded)
    total_h = header_h + label_h + max_h + pad * 2

    canvas = Image.new("RGB", (total_w, total_h), (241, 245, 249))
    dr = ImageDraw.Draw(canvas)
    dr.rectangle([0, 0, total_w, header_h], fill=(15, 23, 42))
    dr.text((pad, 12), title, fill=(248, 250, 252), font=title_f)
    if subtitle:
        dr.text((pad, 44), subtitle, fill=(148, 163, 184), font=sub_f)

    x = pad
    y_lbl = header_h + 10
    y_img = y_lbl + label_h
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
    w = max(im.width for im in ims)
    h = sum(im.height for im in ims) + gap * (len(ims) - 1)
    canvas = Image.new("RGB", (w, h), (226, 232, 240))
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
      <left style="thin"><color rgb="FFCBD5E1"/></left>
      <right style="thin"><color rgb="FFCBD5E1"/></right>
      <top style="thin"><color rgb="FFCBD5E1"/></top>
      <bottom style="thin"><color rgb="FFCBD5E1"/></bottom>
      <diagonal/>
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
        zf.writestr("_rels/.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""")
        zf.writestr("xl/workbook.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="多义明细" sheetId="1" r:id="rId1"/></sheets>
</workbook>""")
        zf.writestr("xl/_rels/workbook.xml.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>""")
        zf.writestr("xl/styles.xml", XLSX_STYLES_XML)
        zf.writestr("xl/worksheets/sheet1.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
  <cols>
    <col min="1" max="1" width="16" customWidth="1"/>
    <col min="2" max="5" width="16" customWidth="1"/>
    <col min="6" max="6" width="46" customWidth="1"/>
  </cols>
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


def build_excel_formula_images(path: Path) -> None:
    """场景 1b/1c：含 IF/COUNTIF/INDIRECT 活公式 + WPS DISPIMG + Excel 365 richData 嵌图的双 Sheet 合法 OOXML。"""
    sst_items = [
        "检验结果", "判定标准", "技术规格说明", "逻辑比对", "合格计数", "WPS嵌图", "Excel365嵌图",
        "合格", "不合格",
        "前下控制臂总成（A356-T6），盐雾试验 720h（符合 ISO 9227）",
        "球头销径向间隙 ≤0.15 mm，表面粗糙度 Ra 1.6",
        "超长紧凑备注：热模锻调质处理与全尺寸检验控制计划要求",
        "状态代码", "动态取值", "说明", "待复检", "本页含动态引用公式须保护",
    ]
    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(sst_items)}" uniqueCount="{len(sst_items)}">'
        + "".join(f"<si><t>{s}</t></si>" for s in sst_items)
        + "</sst>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
  <Override PartName="/xl/metadata.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheetMetadata+xml"/>
  <Override PartName="/xl/richData/rdrichvalue.xml" ContentType="application/vnd.ms-excel.rdrichvalue+xml"/>
  <Override PartName="/xl/richData/rdrichvaluestructure.xml" ContentType="application/vnd.ms-excel.rdrichvaluestructure+xml"/>
  <Override PartName="/xl/richData/richValueRel.xml" ContentType="application/vnd.ms-excel.richvaluerel+xml"/>
</Types>""")
        zf.writestr("_rels/.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""")
        zf.writestr("xl/workbook.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="质检汇总" sheetId="1" r:id="rId1"/>
    <sheet name="动态引用表" sheetId="2" r:id="rId2"/>
  </sheets>
</workbook>""")
        zf.writestr("xl/_rels/workbook.xml.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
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
  <cols>
    <col min="1" max="2" width="15" customWidth="1"/>
    <col min="3" max="3" width="46" customWidth="1"/>
    <col min="4" max="7" width="15" customWidth="1"/>
  </cols>
  <sheetData>
    <row r="1">
      <c r="A1" s="1" t="s"><v>0</v></c>
      <c r="B1" s="1" t="s"><v>1</v></c>
      <c r="C1" s="1" t="s"><v>2</v></c>
      <c r="D1" s="1" t="s"><v>3</v></c>
      <c r="E1" s="1" t="s"><v>4</v></c>
      <c r="F1" s="1" t="s"><v>5</v></c>
      <c r="G1" s="1" t="s"><v>6</v></c>
    </row>
    <row r="2">
      <c r="A2" s="2" t="s"><v>7</v></c>
      <c r="B2" s="2" t="s"><v>7</v></c>
      <c r="C2" s="2" t="s"><v>9</v></c>
      <c r="D2" s="2"><f>IF(A2=B2,1,0)</f><v>1</v></c>
      <c r="E2" s="2"><f>COUNTIF(A2:A4,"合格")</f><v>2</v></c>
      <c r="F2" s="2" t="str"><f>_xlfn.DISPIMG("ID_IMG_1",1)</f><v>ID_IMG_1</v></c>
      <c r="G2" s="2" t="e" vm="1"><v>#VALUE!</v></c>
    </row>
    <row r="3">
      <c r="A3" s="2" t="s"><v>7</v></c>
      <c r="B3" s="2" t="s"><v>7</v></c>
      <c r="C3" s="2" t="s"><v>10</v></c>
      <c r="D3" s="2"><f>IF(A3=B3,1,0)</f><v>1</v></c>
      <c r="F3" s="2" t="str"><f>_xlfn.DISPIMG("ID_IMG_2",1)</f><v>ID_IMG_2</v></c>
      <c r="G3" s="2" t="e" vm="2"><v>#VALUE!</v></c>
    </row>
    <row r="4">
      <c r="A4" s="2" t="s"><v>8</v></c>
      <c r="B4" s="2" t="s"><v>7</v></c>
      <c r="C4" s="2" t="s"><v>11</v></c>
      <c r="D4" s="2"><f>IF(A4=B4,1,0)</f><v>0</v></c>
    </row>
  </sheetData>
  <pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/>
</worksheet>""")
        zf.writestr("xl/worksheets/sheet2.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
  <cols><col min="1" max="3" width="24" customWidth="1"/></cols>
  <sheetData>
    <row r="1">
      <c r="A1" s="1" t="s"><v>12</v></c>
      <c r="B1" s="1" t="s"><v>13</v></c>
      <c r="C1" s="1" t="s"><v>14</v></c>
    </row>
    <row r="2">
      <c r="A2" s="2" t="s"><v>15</v></c>
      <c r="B2" s="2"><f>INDIRECT("A2")</f><v>待复检</v></c>
      <c r="C2" s="2" t="s"><v>16</v></c>
    </row>
  </sheetData>
  <pageSetup orientation="landscape" fitToWidth="1" fitToHeight="0"/>
</worksheet>""")
        zf.writestr("xl/cellimages.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<etc:cellImages xmlns:etc="http://www.wps.cn/officeDocument/2017/etCustomData" xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="1" name="ID_IMG_1"/></xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId1"/></xdr:blipFill></xdr:pic></etc:cellImage>
  <etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="2" name="ID_IMG_2"/></xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId2"/></xdr:blipFill></xdr:pic></etc:cellImage>
</etc:cellImages>""")
        zf.writestr("xl/_rels/cellimages.xml.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image2.png"/>
</Relationships>""")
        zf.writestr("xl/metadata.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<metadata xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:xlrd="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata">
  <metadataTypes count="1"><metadataType name="XLRICHVALUE" minSupportedVersion="120000" copy="1" pasteAll="1" pasteValues="1" merge="1" splitFirst="1" rowColShift="1" clearFormats="1" clearComments="1" assign="1" coerce="1"/></metadataTypes>
  <futureMetadata name="XLRICHVALUE" count="2">
    <bk><extLst><ext uri="{3e2802c4-a4d2-4d8b-9148-e3be6c30e623}"><xlrd:rvb i="0"/></ext></extLst></bk>
    <bk><extLst><ext uri="{3e2802c4-a4d2-4d8b-9148-e3be6c30e623}"><xlrd:rvb i="1"/></ext></extLst></bk>
  </futureMetadata>
  <valueMetadata count="2">
    <bk><rc t="1" v="0"/></bk>
    <bk><rc t="1" v="1"/></bk>
  </valueMetadata>
</metadata>""")
        zf.writestr("xl/richData/rdrichvaluestructure.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<rvStructures xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="1">
  <s t="_localImage"><k n="_rvRel:LocalImageIdentifier" t="i"/><k n="CalcOrigin" t="i"/></s>
</rvStructures>""")
        zf.writestr("xl/richData/rdrichvalue.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<rvData xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="2">
  <rv s="0"><v>0</v><v>5</v></rv>
  <rv s="0"><v>1</v><v>5</v></rv>
</rvData>""")
        zf.writestr("xl/richData/richValueRel.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<richValueRels xmlns="http://schemas.microsoft.com/office/spreadsheetml/2022/richvaluerel" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <rel r:id="rId1"/>
  <rel r:id="rId2"/>
</richValueRels>""")
        zf.writestr("xl/richData/_rels/richValueRel.xml.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image3.png"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image4.png"/>
</Relationships>""")
        zf.writestr("xl/media/image1.png", make_valid_png_bytes(120, 80, (37, 99, 235), "WPS-1"))
        zf.writestr("xl/media/image2.png", make_valid_png_bytes(120, 80, (22, 163, 74), "WPS-2"))
        zf.writestr("xl/media/image3.png", make_valid_png_bytes(120, 80, (217, 119, 6), "365-1"))
        zf.writestr("xl/media/image4.png", make_valid_png_bytes(120, 80, (147, 51, 234), "365-2"))


def build_word_full_boundary(path: Path) -> None:
    """场景 2：拆碎 Run + 加粗局部 + 超链接 + 页码/图号域代码 + 嵌套表格 + 页眉页脚 + mc:AlternateContent 文本框 + 嵌入图片。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>
  <Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>
</Types>""")
        zf.writestr("_rels/.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>""")
        zf.writestr("word/_rels/document.xml.rels", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdSty" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rIdHdr" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>
  <Relationship Id="rIdFtr" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>
  <Relationship Id="rIdLink" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.com/spec-iso-9227" TargetMode="External"/>
  <Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
</Relationships>""")
        zf.writestr("word/styles.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults><w:rPrDefault><w:rPr>
    <w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="Heiti SC"/>
    <w:sz w:val="21"/>
  </w:rPr></w:rPrDefault></w:docDefaults>
</w:styles>""")
        zf.writestr("word/header1.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p><w:r><w:rPr><w:color w:val="475569"/><w:sz w:val="18"/></w:rPr><w:t>示例工业制造有限公司 — 虚拟件号 DEMO-CA-001 技术规格书</w:t></w:r></w:p>
</w:hdr>""")
        zf.writestr("word/footer1.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p>
    <w:r><w:t xml:space="preserve">受控示例文档 — 第 </w:t></w:r>
    <w:r><w:fldChar w:fldCharType="begin"/></w:r>
    <w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>
    <w:r><w:fldChar w:fldCharType="separate"/></w:r>
    <w:r><w:t>1</w:t></w:r>
    <w:r><w:fldChar w:fldCharType="end"/></w:r>
    <w:r><w:t xml:space="preserve"> 页 / 共 </w:t></w:r>
    <w:r><w:fldChar w:fldCharType="begin"/></w:r>
    <w:r><w:instrText xml:space="preserve"> NUMPAGES </w:instrText></w:r>
    <w:r><w:fldChar w:fldCharType="separate"/></w:r>
    <w:r><w:t>1</w:t></w:r>
    <w:r><w:fldChar w:fldCharType="end"/></w:r>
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
    <w:p>
      <w:r><w:rPr><w:b/><w:sz w:val="32"/><w:color w:val="0F172A"/></w:rPr><w:t>汽车底盘前下控制臂总成技术协议</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>前下</w:t></w:r>
      <w:proofErr w:type="spellStart"/>
      <w:r><w:t>控制臂</w:t></w:r>
      <w:proofErr w:type="spellEnd"/>
      <w:r><w:t>总成采用 </w:t></w:r>
      <w:r><w:rPr><w:b/><w:color w:val="B91C1C"/></w:rPr><w:t>A356-T6 压铸铝合金</w:t></w:r>
      <w:r><w:t>，盐雾试验 720h 须符合 </w:t></w:r>
      <w:hyperlink r:id="rIdLink" w:history="1">
        <w:r><w:rPr><w:color w:val="1D4ED8"/><w:u w:val="single"/></w:rPr><w:t>ISO 9227 耐腐蚀规范</w:t></w:r>
      </w:hyperlink>
      <w:r><w:t>。</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t xml:space="preserve">图 </w:t></w:r>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> SEQ Figure \\* ARABIC </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>1</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
      <w:r><w:t>：橡胶衬套与球头销压装示意图（直径 Ø42.0 ±0.05 mm）</w:t></w:r>
    </w:p>
    <w:p>
      <w:r>
        <w:drawing>
          <wp:inline distT="0" distB="0" distL="0" distR="0">
            <wp:extent cx="1800000" cy="900000"/>
            <wp:docPr id="1" name="DemoPartImg"/>
            <a:graphic>
              <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
                <pic:pic>
                  <pic:nvPicPr><pic:cNvPr id="1" name="image1.png"/><pic:cNvPicPr/></pic:nvPicPr>
                  <pic:blipFill><a:blip r:embed="rIdImg1"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
                  <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1800000" cy="900000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
                </pic:pic>
              </a:graphicData>
            </a:graphic>
          </wp:inline>
        </w:drawing>
      </w:r>
    </w:p>
    <w:tbl>
      <w:tblPr>
        <w:tblW w:w="9000" w:type="dxa"/>
        <w:tblBorders>
          <w:top w:val="single" w:sz="6" w:color="334155"/>
          <w:left w:val="single" w:sz="6" w:color="334155"/>
          <w:bottom w:val="single" w:sz="6" w:color="334155"/>
          <w:right w:val="single" w:sz="6" w:color="334155"/>
          <w:insideH w:val="single" w:sz="4" w:color="CBD5E1"/>
          <w:insideV w:val="single" w:sz="4" w:color="CBD5E1"/>
        </w:tblBorders>
      </w:tblPr>
      <w:tblGrid><w:gridCol w:w="2400"/><w:gridCol w:w="6600"/></w:tblGrid>
      <w:tr>
        <w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>检测项目</w:t></w:r></w:p></w:tc>
        <w:tc><w:tcPr><w:tcW w:w="6600" w:type="dxa"/></w:tcPr><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>技术指标与嵌套明细</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>紧固与热处理</w:t></w:r></w:p></w:tc>
        <w:tc>
          <w:tcPr><w:tcW w:w="6600" w:type="dxa"/></w:tcPr>
          <w:p><w:r><w:t>子项检验标准如下：</w:t></w:r></w:p>
          <w:tbl>
            <w:tblPr>
              <w:tblW w:w="6200" w:type="dxa"/>
              <w:tblBorders>
                <w:top w:val="single" w:sz="4" w:color="64748B"/>
                <w:left w:val="single" w:sz="4" w:color="64748B"/>
                <w:bottom w:val="single" w:sz="4" w:color="64748B"/>
                <w:right w:val="single" w:sz="4" w:color="64748B"/>
                <w:insideH w:val="single" w:sz="4" w:color="CBD5E1"/>
                <w:insideV w:val="single" w:sz="4" w:color="CBD5E1"/>
              </w:tblBorders>
            </w:tblPr>
            <w:tblGrid><w:gridCol w:w="2200"/><w:gridCol w:w="4000"/></w:tblGrid>
            <w:tr>
              <w:tc><w:tcPr><w:tcW w:w="2200" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>拧紧扭矩</w:t></w:r></w:p></w:tc>
              <w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>85 ±5 N·m（M12×1.5 锁紧螺母）</w:t></w:r></w:p></w:tc>
            </w:tr>
            <w:tr>
              <w:tc><w:tcPr><w:tcW w:w="2200" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>调质处理</w:t></w:r></w:p></w:tc>
              <w:tc><w:tcPr><w:tcW w:w="4000" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>42CrMo 锻件，硬度 HRC 28-32</w:t></w:r></w:p></w:tc>
            </w:tr>
          </w:tbl>
          <w:p/>
        </w:tc>
      </w:tr>
    </w:tbl>
    <w:p>
      <w:r>
        <mc:AlternateContent>
          <mc:Choice Requires="wps">
            <w:drawing>
              <wp:inline distT="0" distB="0" distL="0" distR="0">
                <wp:extent cx="5200000" cy="760000"/>
                <wp:docPr id="2" name="AlertTextBox"/>
                <a:graphic>
                  <a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">
                    <wps:wsp>
                      <wps:cNvSpPr txBox="1"/>
                      <wps:spPr>
                        <a:xfrm><a:off x="0" y="0"/><a:ext cx="5200000" cy="760000"/></a:xfrm>
                        <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
                        <a:solidFill><a:srgbClr val="FEF3C7"/></a:solidFill>
                        <a:ln w="12700"><a:solidFill><a:srgbClr val="D97706"/></a:solidFill></a:ln>
                      </wps:spPr>
                      <wps:txbx>
                        <w:txbxContent>
                          <w:p><w:r><w:rPr><w:b/></w:rPr><w:t>重要提示：所有球头销安装孔须经全尺寸检验并彻底去毛刺。</w:t></w:r></w:p>
                        </w:txbxContent>
                      </wps:txbx>
                      <wps:bodyPr wrap="square" lIns="91440" tIns="45720" rIns="91440" bIns="45720"/>
                    </wps:wsp>
                  </a:graphicData>
                </a:graphic>
              </wp:inline>
            </w:drawing>
          </mc:Choice>
          <mc:Fallback>
            <w:pict>
              <v:shape id="TextBoxFallback1" style="width:390pt;height:56pt" fillcolor="#FEF3C7" strokecolor="#D97706">
                <v:textbox>
                  <w:txbxContent>
                    <w:p><w:r><w:rPr><w:b/></w:rPr><w:t>重要提示：所有球头销安装孔须经全尺寸检验并彻底去毛刺。</w:t></w:r></w:p>
                  </w:txbxContent>
                </v:textbox>
              </v:shape>
            </w:pict>
          </mc:Fallback>
        </mc:AlternateContent>
      </w:r>
    </w:p>
    <w:sectPr>
      <w:headerReference w:type="default" r:id="rIdHdr"/>
      <w:footerReference w:type="default" r:id="rIdFtr"/>
    </w:sectPr>
  </w:body>
</w:document>""")
        zf.writestr("word/media/image1.png", make_valid_png_bytes(280, 140, (30, 64, 175), "DEMO-CA-001 BUSHING"))


def build_pdf_multiscenario(path: Path) -> None:
    """场景 3：含 TOC 书签、跨页内部链接、技术正文、密集参数表、故意极小溢出框与内嵌图的 4 页工业 PDF。"""
    import pymupdf  # type: ignore

    doc = pymupdf.open()
    fp = find_cjk_font()
    font_name = "cjkf"

    def _setup_page(p: pymupdf.Page) -> None:
        if fp:
            p.insert_font(fontname=font_name, fontfile=fp)

    def _ins(p: pymupdf.Page, rect: tuple[float, float, float, float], text: str, fontsize: float = 11, color=(0.08, 0.1, 0.14)) -> None:
        if fp:
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname=font_name, fontsize=fontsize, color=color)
        else:
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname="china-s", fontsize=fontsize, color=color)

    for _ in range(4):
        doc.new_page(width=595, height=842)

    p1 = doc[0]
    _setup_page(p1)
    _ins(p1, (50, 50, 540, 110), "汽车底盘前下控制臂技术手册（虚构样件 DEMO-CA-001）", fontsize=17)
    _ins(p1, (50, 120, 540, 210), "本手册定义压铸铝合金 A356-T6 控制臂总成的设计要求、表面阴极电泳工艺、盐雾试验 720h（符合 ISO 9227）与全尺寸检验流程。", fontsize=11)
    link_rect = pymupdf.Rect(50, 230, 340, 255)
    _ins(p1, tuple(link_rect), "跳转至第 3 页：关键性能与公差参数表 ->", fontsize=11, color=(0.1, 0.3, 0.8))
    p1.insert_link({"kind": pymupdf.LINK_GOTO, "from": link_rect, "page": 2, "to": pymupdf.Point(50, 50)})
    uri_rect = pymupdf.Rect(50, 265, 350, 290)
    _ins(p1, tuple(uri_rect), "外部标准参考：ISO 9227 腐蚀试验说明", fontsize=11, color=(0.1, 0.3, 0.8))
    p1.insert_link({"kind": pymupdf.LINK_URI, "from": uri_rect, "uri": "https://example.com/iso-9227"})

    p2 = doc[1]
    _setup_page(p2)
    _ins(p2, (50, 45, 540, 80), "第 2 章 材料、公差与防锈要求", fontsize=15)
    _ins(p2, (50, 95, 540, 190), "1. 球头销孔径 Ø42.0 ±0.05 mm，表面粗糙度 Ra 1.6，须彻底去毛刺。\n2. 橡胶衬套动静刚度比满足主机厂规范，疲劳寿命 ≥500,000 次循环。", fontsize=11)
    # 故意极小溢出框：宽仅 88pt 高仅 16pt，放较长中文（英译后必然无法在 scale>=0.55 下塞入）
    tiny_rect = pymupdf.Rect(50, 220, 138, 236)
    p2.draw_rect(tiny_rect, color=(0.8, 0.2, 0.2), width=0.8)
    _ins(p2, (52, 221, 136, 235), "前下控制臂总成全尺寸检验与疲劳寿命控制计划复核专用注记", fontsize=5.5)

    p3 = doc[2]
    _setup_page(p3)
    _ins(p3, (50, 45, 540, 80), "第 3 章 关键参数与检验对照表", fontsize=15)
    headers = ["编号", "检测项目", "标准要求", "抽检频次", "判定依据"]
    rows = [
        ["1", "球头销径向间隙", "≤0.15 mm", "首件检验", "全检"],
        ["2", "拧紧扭矩", "85 ±5 N·m", "每批 5 件", "控制计划"],
        ["3", "盐雾试验", "≥720h（ISO 9227）", "每季度", "特殊特性"],
        ["4", "表面粗糙度", "Ra 1.6", "每班首检", "全尺寸检验"],
        ["5", "调质硬度", "HRC 28-32", "每炉 3 件", "42CrMo"],
    ]
    col_x = [50, 95, 225, 360, 450, 545]
    y = 95
    for r_vals in [headers] + rows:
        h = 30
        for c_idx, val in enumerate(r_vals):
            cell = pymupdf.Rect(col_x[c_idx], y, col_x[c_idx + 1], y + h)
            p3.draw_rect(cell, color=(0.3, 0.35, 0.45), width=0.6)
            _ins(p3, (cell.x0 + 3, cell.y0 + 6, cell.x1 - 3, cell.y1 - 2), val, fontsize=9.5)
        y += h

    p4 = doc[3]
    _setup_page(p4)
    _ins(p4, (50, 45, 540, 80), "第 4 章 结构示意图与装配说明", fontsize=15)
    p4.insert_image(pymupdf.Rect(50, 100, 320, 260), stream=make_valid_png_bytes(320, 180, (30, 58, 138), "DEMO-CA-001 VIEW"))
    _ins(p4, (340, 105, 545, 260), "装配须使用尼龙锁紧螺母 M12×1.5，涂抹防松胶后按规定拧紧扭矩锁紧。", fontsize=10.5)
    back_rect = pymupdf.Rect(50, 290, 260, 315)
    _ins(p4, tuple(back_rect), "<- 返回第 1 页目录", fontsize=10.5, color=(0.1, 0.3, 0.8))
    p4.insert_link({"kind": pymupdf.LINK_GOTO, "from": back_rect, "page": 0, "to": pymupdf.Point(50, 50)})

    doc.set_toc([
        [1, "1. 封面与总览", 1],
        [1, "2. 材料、公差与防锈要求", 2],
        [1, "3. 关键参数与检验对照表", 3],
        [1, "4. 结构示意图与装配说明", 4],
    ])
    doc.save(str(path), deflate=True)
    doc.close()


def build_pdf_50pages(path: Path) -> None:
    """场景 5：50 页合成工业 PDF（p1 封面、p2 目录、p27 超密表格、p38 图文混排、p50 扫描图像页、其余正文）。"""
    import pymupdf  # type: ignore

    doc = pymupdf.open()
    fp = find_cjk_font()
    font_name = "cjkf"
    img_bytes = make_valid_png_bytes(260, 150, (15, 118, 110), "FIG-P38")
    scan_bytes = make_valid_png_bytes(500, 700, (245, 245, 245), "SCANNED-P50")

    def _ins(p: pymupdf.Page, rect: tuple[float, float, float, float], text: str, fontsize: float = 10) -> None:
        if fp:
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname=font_name, fontsize=fontsize)
        else:
            p.insert_textbox(pymupdf.Rect(*rect), text, fontname="china-s", fontsize=fontsize)

    for page_no in range(1, 51):
        p = doc.new_page(width=595, height=842)
        if fp:
            p.insert_font(fontname=font_name, fontfile=fp)
        if page_no == 1:
            _ins(p, (80, 300, 500, 380), "大型底盘制造工艺手册（50页测试样件）", fontsize=20)
        elif page_no == 2:
            _ins(p, (60, 80, 520, 260), "目录\n1. 总则 ...... 3\n2. 密表规范 ...... 27\n3. 图文装配 ...... 38", fontsize=12)
        elif page_no == 27:
            _ins(p, (40, 30, 540, 55), "第 27 页：高密度质量控制计划参数矩阵", fontsize=13)
            for r in range(12):
                for c in range(4):
                    x0, y0 = 40 + c * 128, 70 + r * 55
                    p.draw_rect(pymupdf.Rect(x0 - 2, y0 - 2, x0 + 122, y0 + 50), color=(0.4, 0.4, 0.4), width=0.5)
                    _ins(p, (x0, y0, x0 + 120, y0 + 48), f"项{r + 1}-{c + 1}：公差 ±0.05 mm 球头销控制计划", fontsize=8.5)
        elif page_no == 38:
            _ins(p, (40, 35, 540, 65), "第 38 页：图文混排装配与检验说明", fontsize=14)
            p.insert_image(pymupdf.Rect(40, 80, 270, 220), stream=img_bytes)
            p.insert_image(pymupdf.Rect(300, 80, 530, 220), stream=img_bytes)
            for idx in range(6):
                _ins(p, (40, 245 + idx * 80, 540, 315 + idx * 80), f"图文说明 {idx + 1}：橡胶衬套压装力 ≥12 kN，盐雾试验 720h（ISO 9227）。", fontsize=10.5)
        elif page_no == 50:
            # 纯图像扫描页（无数字文本层，应被标入 needs_ocr）
            p.insert_image(pymupdf.Rect(40, 40, 555, 800), stream=scan_bytes)
        else:
            _ins(p, (50, 45, 540, 75), f"第 {page_no} 页：底盘零部件通用制造与检验条款", fontsize=13)
            for idx in range(5):
                _ins(p, (50, 95 + idx * 120, 540, 195 + idx * 120),
                     f"条款 {page_no}.{idx + 1}：前下控制臂总成（件号 DEMO-CA-{page_no:03d}）采用压铸铝合金 A356-T6，执行首件检验与全尺寸检验，拧紧扭矩 85 ±5 N·m。",
                     fontsize=10.5)

    doc.save(str(path), deflate=True)
    doc.close()


def build_test_images(out_dir: Path) -> dict[str, Path]:
    """场景 4：构造 5 张清晰工业测试 PNG（尺寸线图、3×重复爆炸图、白底铭牌、斜线压字图、宣传图）。"""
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
    p1 = out_dir / "img1_dim_drawing.png"
    im1.save(str(p1))
    paths["dim_drawing"] = p1

    # 图 2：含 3 处重复「锁紧螺母」的爆炸图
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
    p2 = out_dir / "img2_exploded_3x.png"
    im2.save(str(p2))
    paths["exploded_3x"] = p2

    # 图 3：白底清晰铭牌（宽裕文本留白，便于原位清晰替字无截断）
    im3 = Image.new("RGB", (1000, 560), (255, 255, 255))
    d3 = ImageDraw.Draw(im3)
    d3.rectangle([25, 25, 975, 535], outline=(15, 23, 42), width=4)
    d3.line([(25, 115), (975, 115)], fill=(15, 23, 42), width=3)
    d3.text((60, 50), "示例工业制造有限公司合格铭牌", fill=(15, 23, 42), font=f_lg)
    d3.rectangle([50, 145, 440, 225], outline=(148, 163, 184), width=2)
    d3.text((70, 168), "DEMO-CA-001", fill=(185, 28, 28), font=f_md)
    d3.rectangle([500, 145, 930, 225], outline=(148, 163, 184), width=2)
    d3.text((530, 168), "A356-T6 / ISO 9227", fill=(29, 78, 216), font=f_md)
    d3.text((65, 275), "前下控制臂总成", fill=(15, 23, 42), font=f_md)
    d3.text((65, 355), "阴极电泳 ≥720h", fill=(15, 23, 42), font=f_md)
    d3.text((65, 435), "拧紧扭矩 85 ±5 Nm", fill=(15, 23, 42), font=f_md)
    p3 = out_dir / "img3_nameplate.png"
    im3.save(str(p3))
    paths["nameplate"] = p3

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
    p4 = out_dir / "img4_hatch_overlap.png"
    im4.save(str(p4))
    paths["hatch_overlap"] = p4

    # 图 5：工业宣传图
    im5 = Image.new("RGB", (1100, 700), (248, 250, 252))
    d5 = ImageDraw.Draw(im5)
    d5.rectangle([0, 0, 1100, 120], fill=(15, 23, 42))
    d5.text((45, 38), "高耐久汽车底盘控制臂总成", fill=(255, 255, 255), font=f_lg)
    d5.rounded_rectangle([60, 170, 520, 590], radius=16, fill=(226, 232, 240), outline=(51, 65, 85), width=3)
    d5.polygon([(140, 500), (280, 230), (450, 480)], fill=(100, 116, 139), outline=(15, 23, 42))
    d5.ellipse([240, 200, 320, 280], fill=(30, 64, 175), outline=(15, 23, 42), width=3)
    d5.ellipse([110, 460, 190, 540], fill=(30, 64, 175), outline=(15, 23, 42), width=3)
    d5.ellipse([410, 440, 490, 520], fill=(30, 64, 175), outline=(15, 23, 42), width=3)
    d5.text((580, 190), "压铸铝合金轻量化结构", fill=(15, 23, 42), font=f_md)
    d5.text((580, 280), "盐雾试验 ≥720h（ISO 9227）", fill=(15, 23, 42), font=f_md)
    d5.text((580, 370), "动静刚度比精准调校", fill=(15, 23, 42), font=f_md)
    d5.text((580, 460), "疲劳寿命 500,000 次循环", fill=(15, 23, 42), font=f_md)
    p5 = out_dir / "img5_promo_poster.png"
    im5.save(str(p5))
    paths["promo_poster"] = p5

    return paths


# ---------------------------------------------------------------------------
# 场景 1：Excel 全边界比对
# ---------------------------------------------------------------------------

def run_scenario_1_excel(work_dir: Path, visual_dir: Path | None, env: dict) -> dict:
    sdir = work_dir / "s1_excel"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S1_excel", "checks": []}

    # 1a: inlineStr + 同词多义列
    f_inline = sdir / "inline_homograph.xlsx"
    build_excel_inline_homograph(f_inline)
    db_in = sdir / "inline.sqlite"
    st_in = ax.extract_xlsx(f_inline, db_in, packs, "en", {})
    assert st_in["extracted"] == 18, f"S1a expected 18 cells, got {st_in}"
    conn = mf.open_db(db_in)
    rows = {r["locator"]: dict(r) for r in conn.execute("SELECT * FROM items").fetchall()}
    conn.close()
    assert rows["多义明细!A2"]["translatable"] == 0 and rows["多义明细!A3"]["translatable"] == 0
    assert rows["多义明细!B2"]["cache_key"] != rows["多义明细!C2"]["cache_key"]
    assert rows["多义明细!D2"]["cache_key"] != rows["多义明细!E2"]["cache_key"]

    in_trans = {
        "多义明细!A1": "Part No.", "多义明细!B1": "Part Name", "多义明细!C1": "Unit",
        "多义明细!D1": "Surface Treatment", "多义明细!E1": "Color", "多义明细!F1": "Technical Notes",
        "多义明细!B2": "Sleeve", "多义明细!C2": "Set", "多义明细!D2": "Black Oxide", "多义明细!E2": "Black",
        "多义明细!F2": 'Front Lower Control Arm Rubber Bushing, Salt Spray Test 720h (per <x id="P1"/>)',
        "多义明细!B3": "Lock Nut", "多义明细!C3": "PCS",
        "多义明细!D3": "Zinc Flake Coating (Dacromet)", "多义明细!E3": "Silver Gray",
        "多义明细!F3": '<x id="P1"/> Property Class 10, Tightening Torque 85 ±5 N·m',
    }
    b_in = mf.next_batch(db_in, 50, None)
    out_in_json = sdir / "inline_out.json"
    out_in_json.write_text(json.dumps({"units": [
        {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": in_trans[u["locator"]]}
        for u in b_in["units"] if u["locator"] in in_trans
    ]}, ensure_ascii=False), encoding="utf-8")
    c_in = mf.commit_batch(db_in, out_in_json)
    assert c_in["committed"] == len(in_trans) and c_in["failed"] == 0, f"S1a commit failed: {c_in}"
    report["checks"].append("1a_inline_homograph_extract_and_qa_ok")

    out_inline = sdir / "inline_translated.xlsx"
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        ap_in = ax.apply_xlsx(f_inline, db_in, out_inline)
        assert ap_in["cells_applied"] == len(in_trans)
        with zipfile.ZipFile(out_inline, "r") as zf:
            assert "xl/sharedStrings.xml" not in zf.namelist()
            ws = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
            got = {c.attrib["r"]: "".join(el.text or "" for el in c.iter() if el.tag.split("}")[-1] == "t")
                   for c in ws.iter() if c.tag.split("}")[-1] == "c"}
            assert got["B2"] == "Sleeve" and got["C2"] == "Set"
            assert got["D2"] == "Black Oxide" and got["E2"] == "Black" and got["A2"] == "DEMO-CA-001"
        report["checks"].append("1a_inline_apply_ok")
    else:
        try:
            ax.apply_xlsx(f_inline, db_in, out_inline)
            raise AssertionError("apply_xlsx must refuse without lxml")
        except RuntimeError:
            report["checks"].append("1a_no_lxml_refusal_ok")

    # 1b/1c/1d: 公式(IF/COUNTIF/INDIRECT) + WPS DISPIMG + Excel 365 richData + export-bilingual-xlsx
    f_fm = sdir / "formula_images.xlsx"
    build_excel_formula_images(f_fm)
    db_fm = sdir / "formula.sqlite"
    st_fm = ax.extract_xlsx(f_fm, db_fm, packs, "en", {})
    assert st_fm["dispimg_ownership"] == {"质检汇总!F2": "media/image1.png", "质检汇总!F3": "media/image2.png"}
    assert st_fm["richdata_ownership"] == {"质检汇总!G2": "media/image3.png", "质检汇总!G3": "media/image4.png"}
    conn_fm = mf.open_db(db_fm)
    fm_rows = {r["locator"]: dict(r) for r in conn_fm.execute("SELECT * FROM items").fetchall()}
    conn_fm.close()
    for locked_loc in ["质检汇总!A2", "质检汇总!B2", "质检汇总!A3", "质检汇总!B3", "质检汇总!A4", "质检汇总!B4",
                       "动态引用表!A2", "动态引用表!C2"]:
        assert fm_rows[locked_loc]["translatable"] == 0 and fm_rows[locked_loc]["preserve_reason"] == "formula_dependency_protected"
    report["checks"].append("1b_1c_formula_and_dual_image_extract_ok")

    fm_trans = {
        "质检汇总!A1": "Inspection Result", "质检汇总!B1": "Acceptance Criteria",
        "质检汇总!C1": "Technical Specification", "质检汇总!D1": "Logic Check",
        "质检汇总!E1": "Pass Count", "质检汇总!F1": "WPS Cell Image", "质检汇总!G1": "Excel 365 Image",
        "质检汇总!C2": 'Front Lower Control Arm Assembly (<x id="P1"/>), Salt Spray Test 720h (per <x id="P2"/>)',
        "质检汇总!C3": 'Ball Joint Radial Clearance ≤0.15 mm, Surface Roughness <x id="P1"/>',
        "质检汇总!C4": "Extended Compact Engineering Note: Hot Die Forging, Quenching and Tempering, Full Dimensional Inspection and Control Plan Verification Requirements",
    }
    b_fm = mf.next_batch(db_fm, 50, None)
    out_fm_json = sdir / "formula_out.json"
    out_fm_json.write_text(json.dumps({"units": [
        {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": fm_trans[u["locator"]]}
        for u in b_fm["units"] if u["locator"] in fm_trans
    ]}, ensure_ascii=False), encoding="utf-8")
    c_fm = mf.commit_batch(db_fm, out_fm_json)
    assert c_fm["committed"] == len(fm_trans) and c_fm["failed"] == 0, f"S1b commit failed: {c_fm}"

    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        out_fm = sdir / "formula_translated.xlsx"
        ap_fm = ax.apply_xlsx(f_fm, db_fm, out_fm)
        assert ap_fm["dispimg_verified"] == 2 and ap_fm["richdata_verified"] == 2 and ap_fm["formulas_verified"] == 7
        assert len(ap_fm["overflow_warnings"]) >= 1
        report["overflow_warnings_count"] = len(ap_fm["overflow_warnings"])
        report["checks"].append("1b_1c_apply_and_overflow_warnings_ok")

        if env["python_libs"].get("openpyxl"):
            bi_xlsx = sdir / "formula_bilingual.xlsx"
            bi_res = ax.export_bilingual_xlsx(f_fm, db_fm, bi_xlsx)
            assert bi_xlsx.exists() and bi_res["rows_exported"] == st_fm["extracted"]
            import openpyxl  # type: ignore
            wb_bi = openpyxl.load_workbook(bi_xlsx)
            assert "双语对照" in wb_bi.sheetnames and "汇总" in wb_bi.sheetnames
            # 为 PDF 渲染截图给双语表设置横向适宽（不改源导出结果，仅对副本做打印展示校验）
            bi_print = sdir / "formula_bilingual_print.xlsx"
            for sh_b in wb_bi.worksheets:
                sh_b.page_setup.orientation = sh_b.ORIENTATION_LANDSCAPE
                sh_b.sheet_properties.pageSetUpPr.fitToPage = True
                sh_b.page_setup.fitToWidth = 1
                sh_b.page_setup.fitToHeight = 0
            wb_bi.save(bi_print)
            report["checks"].append("1d_export_bilingual_xlsx_ok")

            if find_soffice():
                orig_recalc = libreoffice_convert(f_fm, sdir / "lo_orig_x", "xlsx")
                trans_recalc = libreoffice_convert(out_fm, sdir / "lo_trans_x", "xlsx")
                wb_o = openpyxl.load_workbook(orig_recalc, data_only=True)
                wb_t = openpyxl.load_workbook(trans_recalc, data_only=True)
                for sh, coord in [("质检汇总", "D2"), ("质检汇总", "D3"), ("质检汇总", "D4"), ("质检汇总", "E2"), ("动态引用表", "B2")]:
                    assert wb_o[sh][coord].value == wb_t[sh][coord].value, f"Formula recalc drift at {sh}!{coord}"
                report["formula_recalc_verified"] = {
                    "D2": wb_t["质检汇总"]["D2"].value, "D3": wb_t["质检汇总"]["D3"].value,
                    "D4": wb_t["质检汇总"]["D4"].value, "E2": wb_t["质检汇总"]["E2"].value,
                    "INDIRECT_B2": wb_t["动态引用表"]["B2"].value,
                }
                report["checks"].append("1b_libreoffice_formula_recalc_exact_match_ok")

                if visual_dir and env["unlocked"]["L2_pdf_pymupdf"]:
                    p_orig = libreoffice_convert(f_fm, sdir / "lo_orig_p", "pdf")
                    p_trans = libreoffice_convert(out_fm, sdir / "lo_trans_p", "pdf")
                    p_in_o = libreoffice_convert(f_inline, sdir / "lo_ino_p", "pdf")
                    p_in_t = libreoffice_convert(out_inline, sdir / "lo_int_p", "pdf")
                    p_bi = libreoffice_convert(bi_print, sdir / "lo_bi_p", "pdf")

                    o_stack = stack_vertical(pdf_to_pngs(p_orig, sdir / "png_o", 150, 2), sdir / "o_st.png")
                    t_stack = stack_vertical(pdf_to_pngs(p_trans, sdir / "png_t", 150, 2), sdir / "t_st.png")
                    stitch_panels(
                        [("Original Excel (2 Sheets: Formulas + Dual Images)", o_stack), ("Translated Excel (Inplace lxml)", t_stack)],
                        visual_dir / "01a_excel_formula_orig_vs_trans.png",
                        "Scenario 1b/1c: Excel Live Formulas (IF/COUNTIF/INDIRECT) + DISPIMG/365 Images",
                        f"LibreOffice recalc match: {report['formula_recalc_verified']} | overflow_warnings={len(ap_fm['overflow_warnings'])}",
                    )
                    png_io = pdf_to_pngs(p_in_o, sdir / "png_io", 150, 1)[0]
                    png_it = pdf_to_pngs(p_in_t, sdir / "png_it", 150, 1)[0]
                    stitch_panels(
                        [("Original inlineStr (套/黑)", png_io), ("Translated inlineStr (Sleeve/Set, Black Oxide/Black)", png_it)],
                        visual_dir / "01b_excel_inline_homograph.png",
                        "Scenario 1a: inlineStr (No sharedStrings) + Homograph Disambiguation",
                    )
                    bi_stack = stack_vertical(pdf_to_pngs(p_bi, sdir / "png_bi", 150, 2), sdir / "bi_st.png")
                    stitch_panels(
                        [("Standalone Bilingual Excel (双语对照 + 汇总)", bi_stack)],
                        visual_dir / "01c_excel_bilingual_export.png",
                        "Scenario 1d: export-bilingual-xlsx Output",
                    )
                    report["checks"].append("1e_visual_pngs_generated")
    return report


# ---------------------------------------------------------------------------
# 场景 2：Word 全边界比对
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
    assert st["textbox_items"] == 1, f"S2 textbox must extract Choice ONCE (no Fallback duplicate), got {st}"
    assert st["styled_items"] >= 1, f"S2 must detect styled/hyperlink paragraph with <r id>, got {st}"

    conn = mf.open_db(db_doc)
    items = {r["locator"]: dict(r) for r in conn.execute("SELECT * FROM items ORDER BY rowid").fetchall()}
    conn.close()
    all_src = "\n".join(r["src_text"] for r in items.values())
    assert "NUMPAGES" not in all_src and "SEQ Figure" not in all_src and " PAGE " not in all_src
    assert any("前下控制臂" in r["src_text"] for r in items.values())
    report["checks"].append("2a_extract_merge_no_fallback_dup_no_field_leak_ok")

    b = mf.next_batch(db_doc, 100, None)
    units_out = []
    for u in b["units"]:
        sm = u["src_masked"]
        if "技术协议" in sm:
            tgt = "Automotive Chassis Front Lower Control Arm Assembly Technical Specification"
        elif "压铸铝合金" in sm:
            r_tags = re.findall(r'<r id="(\d+)">(.*?)</r>', sm)
            assert len(r_tags) == 2
            (r1_id, r1_body), (r2_id, r2_body) = r_tags
            p1_m = re.search(r'<x id="P\d+"/>', r1_body)
            p2_m = re.search(r'<x id="P\d+"/>', r2_body)
            assert p1_m and p2_m
            tgt = (
                f'The Front Lower Control Arm assembly uses <r id="{r1_id}">{p1_m.group(0)} Die-Cast Aluminum Alloy</r>, '
                f'and 720h Salt Spray Test shall comply with <r id="{r2_id}">{p2_m.group(0)} Corrosion Specification</r>.'
            )
        elif "压装示意图" in sm:
            tgt = ": Rubber Bushing and Ball Joint Press-Fit Diagram (Diameter Ø42.0 ±0.05 mm)"
        elif sm.strip() == "图":
            tgt = "Fig. "
        elif "检测项目" in sm:
            tgt = "Inspection Item"
        elif "技术指标与嵌套明细" in sm:
            tgt = "Technical Criteria & Nested Details"
        elif "紧固与热处理" in sm:
            tgt = "Fastening & Heat Treatment"
        elif "子项检验标准" in sm:
            tgt = "Sub-item inspection criteria as follows:"
        elif "拧紧扭矩" in sm:
            tgt = "Tightening Torque"
        elif "锁紧螺母" in sm:
            p_m = re.search(r'<x id="P\d+"/>', sm)
            tgt = f"85 ±5 N·m ({p_m.group(0)} Lock Nut)"
        elif "调质处理" in sm:
            tgt = "Quenching and Tempering"
        elif "锻件" in sm:
            ps = re.findall(r'<x id="P\d+"/>', sm)
            tgt = f"{ps[0]} Forging, Hardness {ps[1]}"
        elif "重要提示" in sm:
            tgt = "IMPORTANT: All Ball Joint mounting holes must undergo Full Dimensional Inspection and thorough Deburring."
        elif "技术规格书" in sm:
            p_m = re.search(r'<x id="P\d+"/>', sm)
            tgt = f"Demo Industrial Mfg. Co., Ltd. — Part No. {p_m.group(0)} Specification"
        elif "受控示例文档" in sm:
            tgt = "Controlled Demo Doc — Page "
        elif "页 / 共" in sm:
            tgt = " of "
        elif sm.strip() == "页":
            tgt = " Pages"
        else:
            tgt = sm
        units_out.append({"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": tgt})

    out_json = sdir / "docx_out.json"
    out_json.write_text(json.dumps({"units": units_out}, ensure_ascii=False), encoding="utf-8")
    c_res = mf.commit_batch(db_doc, out_json)
    assert c_res["failed"] == 0, f"S2 commit QA failed: {c_res}"
    report["checks"].append("2b_commit_and_qa_ok")

    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        out_doc = sdir / "word_translated.docx"
        ap = ad.apply_docx(f_doc, db_doc, out_doc, verify_libreoffice=bool(find_soffice()))
        assert ap["segments_applied"] >= 12 and ap["textbox_fallbacks_synced"] == 1
        assert ap["fields_verified"] == 3 and ap["media_verified"] == 1 and ap["mc_ignorable_parts_verified"] >= 1
        assert len(ap["skipped"]) == 0
        with zipfile.ZipFile(out_doc, "r") as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert 'mc:Ignorable="w14 wp14"' in doc_xml
            assert doc_xml.count("Full Dimensional Inspection") == 2
        report["apply_summary"] = {k: ap[k] for k in ("segments_applied", "textbox_fallbacks_synced", "fields_verified", "media_verified")}
        report["checks"].append("2c_apply_invariants_and_fallback_sync_ok")

        # 破坏性标签测试：损坏 <r id> 时安全跳过不脏写
        db_bad = sdir / "docx_bad_tag.sqlite"
        shutil.copy2(db_doc, db_bad)
        conn_b = mf.open_db(db_bad)
        styled_loc = next(loc for loc, r in items.items() if "<r id=" in r["src_text"])
        conn_b.execute(
            "UPDATE items SET tgt_text=?, tgt_masked=?, status='done' WHERE locator=?",
            ('BROKEN <r id="99">Wrong ID</r>', 'BROKEN <r id="99">Wrong ID</r>', styled_loc),
        )
        conn_b.commit(); conn_b.close()
        out_bad = sdir / "word_bad_skipped.docx"
        ap_bad = ad.apply_docx(f_doc, db_bad, out_bad, verify_libreoffice=False)
        assert any(s["locator"] == styled_loc for s in ap_bad["skipped"])
        with zipfile.ZipFile(out_bad, "r") as zf:
            bad_xml = zf.read("word/document.xml").decode("utf-8")
            assert "BROKEN" not in bad_xml and "压铸铝合金" in bad_xml
        report["checks"].append("2d_broken_r_tag_safe_skip_ok")

        if visual_dir and find_soffice() and env["unlocked"]["L2_pdf_pymupdf"]:
            p_o = libreoffice_convert(f_doc, sdir / "lo_o", "pdf")
            p_t = libreoffice_convert(out_doc, sdir / "lo_t", "pdf")
            o_img = stack_vertical(pdf_to_pngs(p_o, sdir / "png_o", 160, 2), sdir / "orig_stack.png")
            t_img = stack_vertical(pdf_to_pngs(p_t, sdir / "png_t", 160, 2), sdir / "trans_stack.png")
            stitch_panels(
                [("Original Word (.docx -> PDF)", o_img), ("Translated Word (lxml surgical apply)", t_img)],
                visual_dir / "02_docx_orig_vs_trans.png",
                "Scenario 2: Word Full Boundary (Split Runs, Bold, Hyperlink, Fields, Nested Table, Header/Footer, TextBox)",
                f"Applied={ap['segments_applied']} | Fields={ap['fields_verified']} | TextBox Fallback Sync={ap['textbox_fallbacks_synced']}",
            )
            report["checks"].append("2e_visual_png_generated")
    else:
        try:
            ad.apply_docx(f_doc, db_doc, sdir / "should_fail.docx")
            raise AssertionError("apply_docx must refuse without lxml")
        except RuntimeError:
            report["checks"].append("2c_no_lxml_refusal_ok")
    return report


# ---------------------------------------------------------------------------
# 场景 3：PDF 原样试排 vs 美化重排（Chrome + Typst）vs BabelDOC 词表
# ---------------------------------------------------------------------------

def run_scenario_3_pdf_and_beautify(work_dir: Path, visual_dir: Path | None, env: dict) -> dict:
    sdir = work_dir / "s3_pdf"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S3_pdf_and_beautify", "checks": []}

    # 3a: BabelDOC 词表导出（纯标准库也必须可用！）
    csv_out = sdir / "babeldoc_glossary.csv"
    gl_res = apdf.export_babeldoc_glossary(packs, csv_out, target_lang="en", extra_terms={"自定义球铰": "Custom Spherical Joint"})
    assert csv_out.exists() and gl_res["entries"] >= 200, f"Expected >=200 glossary entries, got {gl_res}"
    with csv_out.open("r", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["source", "target", "tgt_lng"], f"Bad BabelDOC CSV header: {rows[0]}"
    # 确认没有危险缩写：泛指「盐雾试验」绝不能被导成 NSS
    bad_nss = [r for r in rows[1:] if r[0] == "盐雾试验" and "NSS" in r[1]]
    assert not bad_nss, f"Dangerous ISO 9227 narrowing in BabelDOC glossary: {bad_nss}"
    report["babeldoc_glossary_entries"] = gl_res["entries"]
    report["checks"].append("3a_babeldoc_glossary_csv_ok")

    # 3b: PDF 原样副本试排（需 pymupdf）
    db_pdf = sdir / "pdf.sqlite"
    if env["unlocked"]["L2_pdf_pymupdf"]:
        f_pdf = sdir / "manual_4p.pdf"
        build_pdf_multiscenario(f_pdf)
        st = apdf.extract_pdf(f_pdf, db_pdf, packs, pages_spec="all", target_lang="en")
        assert st["total_pages"] == 4 and st["extracted"] >= 15, f"PDF extract unexpected: {st}"

        # 用离线确定性 mock-translator 翻译全部条目
        t_res = tapi.run_translation(db_pdf, batch_size=20, concurrency=2, mock_translator=True)
        assert t_res["still_failed"] == 0, f"PDF mock translate had failures: {t_res}"
        # 故意把极小溢出框的译文设成完整长英文，确保必触发试排安全拦截并保留原中文 + 进入 overflow.html
        conn = mf.open_db(db_pdf)
        tiny_row = conn.execute("SELECT item_id FROM items WHERE src_text LIKE '%复核专用注记%'").fetchone()
        assert tiny_row is not None, "Tiny overflow box not extracted!"
        conn.execute(
            "UPDATE items SET tgt_text=?, status='done' WHERE item_id=?",
            ("Front Lower Control Arm Assembly Full Dimensional Inspection and Fatigue Life Control Plan Dedicated Verification Note", tiny_row["item_id"]),
        )
        conn.commit(); conn.close()

        out_pdf = sdir / "manual_4p_translated.pdf"
        ov_html = sdir / "manual_4p_overflow.html"
        ap = apdf.apply_pdf(f_pdf, db_pdf, out_pdf, overflow_html=ov_html)
        assert ap["links_before"] == 3 and ap["links_after"] == 3, f"Links lost: {ap}"
        assert ap["toc_before"] == 4 and ap["toc_after"] == 4, f"TOC bookmarks lost: {ap}"
        assert ap["blocks_preserved_overflow"] >= 1, f"Tiny overflow box must be caught by trial layout! {ap}"
        assert ap["blocks_preserved_protected"] >= 3, f"3 link-overlapping text blocks must be link_protected! {ap}"
        assert ov_html.exists() and "复核专用注记" in ov_html.read_text(encoding="utf-8")
        # 字体子集化检验：输出体积不应暴涨到数 MB
        assert ap["size_after_bytes"] < 600_000, f"PDF size bloated (subset_fonts missing?): {ap['size_after_bytes']}"
        report["pdf_apply"] = {
            "blocks_applied": ap["blocks_applied"],
            "blocks_preserved_overflow": ap["blocks_preserved_overflow"],
            "blocks_preserved_protected": ap["blocks_preserved_protected"],
            "links": f"{ap['links_after']}/{ap['links_before']}",
            "toc": f"{ap['toc_after']}/{ap['toc_before']}",
            "size_kb": round(ap["size_after_bytes"] / 1024, 1),
        }
        report["checks"].append("3b_pdf_inplace_trial_links_toc_overflow_subset_ok")

        if visual_dir:
            o_pngs = pdf_to_pngs(f_pdf, sdir / "pdf_o", dpi=135, max_pages=4)
            t_pngs = pdf_to_pngs(out_pdf, sdir / "pdf_t", dpi=135, max_pages=4)
            # 拼 P1+P2 与 P3+P4 两张清晰双页并排图
            stitch_panels(
                [("Original PDF (P1+P2)", stack_vertical(o_pngs[:2], sdir / "op12.png")),
                 ("Translated PDF (P1+P2: Links Protected, Tiny Box Preserved)", stack_vertical(t_pngs[:2], sdir / "tp12.png"))],
                visual_dir / "03a_pdf_inplace_p1_p2.png",
                "Scenario 3b: PDF Trial-Layout Inplace (Pages 1-2)",
                f"Links={ap['links_after']}/{ap['links_before']} | TOC={ap['toc_after']}/{ap['toc_before']} | OverflowPreserved={ap['blocks_preserved_overflow']} | Size={report['pdf_apply']['size_kb']}KB",
            )
            stitch_panels(
                [("Original PDF (P3 Dense Table + P4 Figure)", stack_vertical(o_pngs[2:4], sdir / "op34.png")),
                 ("Translated PDF (P3+P4)", stack_vertical(t_pngs[2:4], sdir / "tp34.png"))],
                visual_dir / "03b_pdf_inplace_p3_p4.png",
                "Scenario 3b: PDF Trial-Layout Inplace (Pages 3-4: Table & Figure)",
            )
            ov_png = sdir / "overflow_html.png"
            if html_to_png_chrome(ov_html, ov_png, 1100, 760):
                stitch_panels(
                    [("Overflow & Protected Bilingual Supplement HTML", ov_png)],
                    visual_dir / "03c_pdf_overflow_html.png",
                    "Scenario 3b: PDF External Overflow & Link-Protected Bilingual Table",
                )
            report["checks"].append("3b_visual_pngs_generated")
    else:
        # 纯标准库下验证 extract_pdf 明确报缺少 pymupdf 而非静默失败
        try:
            apdf.extract_pdf(sdir / "none.pdf", db_pdf, packs)
            raise AssertionError("extract_pdf must raise RuntimeError when pymupdf missing")
        except RuntimeError:
            report["checks"].append("3b_no_pymupdf_clean_error_ok")

    # 3c: 美化重排双引擎对比（Chrome HTML->PDF vs Typst PDF），含中文、英文、工程符号 Ø±≥≤Ra 与阿拉伯语 RTL！
    db_multi = sdir / "beautify_multilang.sqlite"
    conn_m = mf.open_db(db_multi, init=True)
    mf.set_meta(conn_m, {"source_file": "demo_multilang_spec.pdf", "target_lang": "en/ar", "glossary_version": "multi@1.0"})
    ts = mf.now_iso()
    multi_rows = [
        ("m1", "p001#b001", "Technical Spec", "前下控制臂总成（压铸铝合金 A356-T6）",
         "Front Lower Control Arm Assembly (Die-Cast Aluminum Alloy A356-T6)", 1, "", "done"),
        ("m2", "p001#b002", "Dimensions", "球头销孔径 Ø42.0 ±0.05 mm，表面粗糙度 Ra 1.6，盐雾试验 ≥720h，径向间隙 ≤0.15 mm",
         "Ball Joint Bore Ø42.0 ±0.05 mm, Surface Roughness Ra 1.6, Salt Spray Test ≥720h, Radial Clearance ≤0.15 mm", 1, "", "done"),
        ("m3", "p001#b003", "Locked Code", "DEMO-CA-001 / ISO 9227 / M12×1.5",
         None, 0, "locked_code", "preserved"),
        ("m4", "p002#b001", "Arabic RTL", "前下控制臂总成 — 孔径 Ø42.0 ±0.05 mm，表面粗糙度 Ra 1.6（阿拉伯语 RTL 验证）",
         "تجميع ذراع التحكم السفلي الأمامي — القطر Ø42.0 ±0.05 mm، الخشونة السطحية Ra 1.6، اختبار رش الملح ≥720h", 1, "", "done"),
        ("m5", "p002#b002", "Arabic RTL", "拧紧扭矩 85 ±5 N·m，必须使用尼龙锁紧螺母 DIN 985",
         "عزم الشد 85 ±5 N·m، يجب استخدام صامولة قفل نايلون DIN 985", 1, "", "done"),
    ]
    for iid, loc, ctx, src, tgt, tr, prsn, st_val in multi_rows:
        conn_m.execute(
            "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
            "translatable,preserve_reason,cache_key,tgt_masked,tgt_text,status,attempt_no,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (iid, "demo_multilang_spec.pdf", "demo", loc, ctx, ctx, src, src, tr, prsn, iid, tgt, tgt, st_val, ts),
        )
    conn_m.commit(); conn_m.close()

    chrome_pdf = sdir / "beautify_chrome.pdf"
    chrome_png = sdir / "beautify_chrome_preview.png"
    chrome_cov = sdir / "coverage_chrome.json"
    r_chr = rb.render_beautify(
        chrome_pdf, db_path=db_multi, engine="chrome", layout="side-by-side", theme="slate",
        title="工业多语种双语对照手册（Chrome 引擎：中/英/符号/阿语 RTL）",
        preview_png=chrome_png, coverage_path=chrome_cov,
    )
    assert r_chr["coverage"]["missing_count"] == 0 and r_chr["coverage"]["rendered_items"] == 5
    if env["unlocked"]["L1_browser_beautify"]:
        assert r_chr["pdf"] and Path(r_chr["pdf"]).exists()
        assert r_chr["preview_png"] and Path(r_chr["preview_png"]).exists()
    report["checks"].append("3c_beautify_chrome_coverage_and_rtl_ok")

    typst_pdf = sdir / "beautify_typst.pdf"
    typst_png = sdir / "beautify_typst_preview.png"
    typst_cov = sdir / "coverage_typst.json"
    r_typ = rb.render_beautify(
        typst_pdf, db_path=db_multi, engine="typst", layout="side-by-side", theme="industrial-red",
        title="工业多语种双语对照手册（Typst 引擎：中/英/符号/阿语 RTL）",
        preview_png=typst_png, coverage_path=typst_cov,
    )
    assert r_typ["coverage"]["missing_count"] == 0 and r_typ["coverage"]["rendered_items"] == 5
    if env["unlocked"]["L3_typst"]:
        assert r_typ["engine_used"] == "typst" and r_typ["pdf"] and Path(r_typ["pdf"]).exists()
        # 测试 IDT_DISABLE_TYPST=1 时优雅回退到 chrome
        old_env = os.environ.get("IDT_DISABLE_TYPST")
        os.environ["IDT_DISABLE_TYPST"] = "1"
        try:
            r_fb = rb.render_beautify(sdir / "beautify_fb.pdf", db_path=db_multi, engine="typst", layout="stacked")
            assert r_fb["engine_used"] == "chrome" and r_fb["fallback_reason"] == "typst_not_found_fallback_to_chrome"
        finally:
            if old_env is None:
                os.environ.pop("IDT_DISABLE_TYPST", None)
            else:
                os.environ["IDT_DISABLE_TYPST"] = old_env
        report["checks"].append("3c_beautify_typst_and_graceful_fallback_ok")

    if visual_dir and env["unlocked"]["L2_pdf_pymupdf"] and r_chr["pdf"] and r_typ["pdf"]:
        c_pngs = pdf_to_pngs(Path(r_chr["pdf"]), sdir / "chr_p", 150, 2)
        t_pngs = pdf_to_pngs(Path(r_typ["pdf"]), sdir / "typ_p", 150, 2)
        stitch_panels(
            [("Chrome HTML->PDF (Side-by-Side, EN + Ø±≥≤Ra + AR RTL)", stack_vertical(c_pngs, sdir / "chr_st.png")),
             ("Typst Native PDF (Side-by-Side, EN + Ø±≥≤Ra + AR RTL)", stack_vertical(t_pngs, sdir / "typ_st.png"))],
            visual_dir / "03d_beautify_chrome_vs_typst.png",
            "Scenario 3c: Beautify Dual-Engine Visual Compare (Chrome vs Typst — CJK, EN, Ø±≥≤Ra, Arabic RTL)",
            f"Chrome coverage={r_chr['coverage']['rendered_items']}/{r_chr['coverage']['source_total_items']} | Typst engine={r_typ['engine_used']} coverage={r_typ['coverage']['rendered_items']}/{r_typ['coverage']['source_total_items']}",
        )
        report["checks"].append("3c_visual_png_generated")

    return report


# ---------------------------------------------------------------------------
# 场景 4：图片 4+1 种情况对比
# ---------------------------------------------------------------------------

def _commit_image_translations(db_path: Path, mapping: dict[str, str], default_fn=None) -> dict:
    b = mf.next_batch(db_path, 100, None)
    units_out = []
    for u in b["units"]:
        sm = u["src_masked"]
        tgt = None
        for k, v in mapping.items():
            if k in sm:
                tgt = v
                break
        if tgt is None:
            tgt = default_fn(u) if default_fn else tapi._mock_translate_text(sm, u.get("matched_terms", []), b["target_lang"])
        units_out.append({"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": tgt})
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump({"units": units_out}, tf, ensure_ascii=False)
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

    # 纯标准库（无 RapidOCR/PIL）模式：验证 --ocr json + render-three-piece (原图 SHA-256 + 双语图例 HTML) + render-poster HTML
    if not (env["unlocked"]["L2_ocr_rapidocr"] and env["python_libs"].get("PIL") and env["python_libs"].get("cv2")):
        dummy_img = sdir / "stdlib_demo.png"
        dummy_img.write_bytes(make_valid_png_bytes(400, 240, (255, 255, 255)))
        ocr_json = sdir / "ocr.json"
        ocr_json.write_text(json.dumps([
            {"text": "∅42.0 H7", "bbox": [40, 40, 160, 75]},
            {"text": "前下控制臂安装孔", "bbox": [40, 110, 260, 145]},
            {"text": "锁紧螺母", "bbox": [40, 170, 180, 205]},
        ], ensure_ascii=False), encoding="utf-8")
        db_j = sdir / "stdlib_img.sqlite"
        st = ai.extract_image(dummy_img, db_j, packs, "en", {}, ocr_mode="json", ocr_json=ocr_json)
        assert st["locked"] == 1 and st["translatable"] == 2
        _commit_image_translations(db_j, {"前下控制臂安装孔": "Front Lower Control Arm Mounting Bore", "锁紧螺母": "Lock Nut"})
        tp = ai.render_three_piece(dummy_img, db_j, sdir / "three_piece_stdlib")
        assert tp["sha256_verified"] is True and Path(tp["legend_html"]).exists()
        ps = ai.render_poster(dummy_img, db_j, sdir / "poster_stdlib.png")
        assert Path(ps["html"]).exists() and ps["items_rendered"] == 3
        report["checks"].append("4_stdlib_ocr_json_three_piece_and_poster_ok")
        return report

    import numpy as np  # type: ignore
    from PIL import Image  # type: ignore

    imgs = build_test_images(sdir / "inputs")

    # 4a: 图 1 尺寸线紧贴汉字零件图 -> 工程图三件套
    db1 = sdir / "img1.sqlite"
    st1 = ai.extract_image(imgs["dim_drawing"], db1, packs, "en", {}, ocr_mode="rapidocr")
    assert st1["locked"] >= 3 and st1["translatable"] >= 3, f"img1 extract mismatch: {st1}"
    conn1 = mf.open_db(db1)
    src1 = [r["src_text"] for r in conn1.execute("SELECT src_text, translatable FROM items").fetchall()]
    conn1.close()
    assert any("Ø42.0" in s for s in src1), f"Diameter symbol normalization ∅->Ø failed! got {src1}"
    _commit_image_translations(db1, {
        "前下控制臂安装孔": "Front Lower Control Arm Mounting Bore",
        "去毛刺倒角": "Deburr & Chamfer",
        "表面阴极电泳处理": "Cathodic Electrophoretic Coating (E-Coat)",
        "未注公差": 'General Tolerances per <x id="P1"/>',
    })
    tp1 = ai.render_three_piece(imgs["dim_drawing"], db1, sdir / "out_img1_3pc")
    assert tp1["sha256_verified"] is True and tp1["badge_overlaps_locked"] == 0
    assert tp1["annotated_png"] and Path(tp1["annotated_png"]).exists()
    assert tp1["legend_png"] and Path(tp1["legend_png"]).exists()
    report["img1_three_piece"] = {"sha256_ok": tp1["sha256_verified"], "numbered": tp1["numbered_items"], "locked_avoided": tp1["locked_zones_avoided"], "overlaps": tp1["badge_overlaps_locked"]}
    report["checks"].append("4a_img1_three_piece_sha256_and_zero_dim_overlap_ok")

    # 4b: 图 2 含 3 处重复「锁紧螺母」的爆炸图 -> 验证 3 个独立坐标气泡无错配
    db2 = sdir / "img2.sqlite"
    st2 = ai.extract_image(imgs["exploded_3x"], db2, packs, "en", {}, ocr_mode="rapidocr")
    conn2 = mf.open_db(db2)
    nut_rows = conn2.execute("SELECT item_id, locator, src_text FROM items WHERE src_text='锁紧螺母'").fetchall()
    conn2.close()
    assert len(nut_rows) == 3, f"Expected 3 separate '锁紧螺母' items, got {len(nut_rows)}: {[dict(r) for r in nut_rows]}"
    assert len({r["locator"] for r in nut_rows}) == 3, "3 Lock Nut locators must have distinct coordinates!"
    _commit_image_translations(db2, {
        "悬架连接件爆炸示意图": "Suspension Fastener Exploded View",
        "锁紧螺母": "Lock Nut",
        "橡胶衬套": "Rubber Bushing",
    })
    tp2 = ai.render_three_piece(imgs["exploded_3x"], db2, sdir / "out_img2_3pc")
    assert tp2["sha256_verified"] is True and tp2["badge_overlaps_locked"] == 0 and tp2["numbered_items"] >= 5
    report["img2_exploded_3x"] = {"lock_nut_count": len(nut_rows), "distinct_locators": [r["locator"] for r in nut_rows]}
    report["checks"].append("4b_img2_3x_duplicate_lock_nut_distinct_ok")

    # 4c: 图 3 白底清晰铭牌 -> 原位替字（EN + Arabic RTL）+ 独立验算锁定件号区像素 Diff = 0
    db3_en = sdir / "img3_en.sqlite"
    st3 = ai.extract_image(imgs["nameplate"], db3_en, packs, "en", {}, ocr_mode="rapidocr")
    assert st3["locked"] >= 2 and st3["translatable"] >= 4, f"img3 extract unexpected: {st3}"
    _commit_image_translations(db3_en, {
        "合格铭牌": "Demo Industrial Mfg. Co., Ltd. Nameplate",
        "前下控制臂总成": "Front Lower Control Arm Assembly",
        "阴极电泳": "E-Coat ≥720h",
        "拧紧扭矩": "Tightening Torque 85 ±5 Nm",
    })
    out3_en = sdir / "img3_nameplate_en.png"
    ip3_en = ai.render_inplace(imgs["nameplate"], db3_en, out3_en)
    assert ip3_en["outside_mask_max_diff"] == 0 and ip3_en["locked_max_diff"] == 0
    assert ip3_en["replaced_count"] >= 3, f"Expected >=3 nameplate boxes replaced inplace, got {ip3_en}"
    # 独立验算锁定件号框区域 [50,145,930,225] 像素 Diff == 0
    orig3_arr = np.array(Image.open(imgs["nameplate"]).convert("RGB"))
    en3_arr = np.array(Image.open(out3_en).convert("RGB"))
    locked_band_diff = int(np.max(np.abs(orig3_arr[145:225, 50:930].astype(np.int16) - en3_arr[145:225, 50:930].astype(np.int16))))
    assert locked_band_diff == 0, f"Independent pixel check failed in locked nameplate zone: diff={locked_band_diff}"

    # 同样测试阿拉伯语 RTL 铭牌原位贴回（含工程比较符 ≥720h / 85 ±5 N·m 验 BiDi 不镜像不倒排）
    db3_ar = sdir / "img3_ar.sqlite"
    ai.extract_image(imgs["nameplate"], db3_ar, packs, "ar", {}, ocr_mode="rapidocr")
    _commit_image_translations(db3_ar, {
        "合格铭牌": "لوحة بيانات شركة التصنيع الصناعي",
        "前下控制臂总成": "ذراع التحكم السفلي الأمامي",
        "阴极电泳": "طلاء كاثودي ≥720h",
        "拧紧扭矩": "عزم الشد 85 ±5 Nm",
    })
    out3_ar = sdir / "img3_nameplate_ar.png"
    ip3_ar = ai.render_inplace(imgs["nameplate"], db3_ar, out3_ar)
    assert ip3_ar["outside_mask_max_diff"] == 0 and ip3_ar["locked_max_diff"] == 0 and ip3_ar["replaced_count"] >= 3
    report["img3_nameplate"] = {"en_replaced": ip3_en["replaced_count"], "ar_replaced": ip3_ar["replaced_count"], "locked_band_diff": locked_band_diff}
    report["checks"].append("4c_img3_nameplate_inplace_en_ar_zero_locked_diff_ok")

    # 4d: 图 4 斜线压零件轮廓图 -> 必须自动检测 overlap_danger 并拒绝硬擦，转外置图例！
    db4 = sdir / "img4.sqlite"
    st4 = ai.extract_image(imgs["hatch_overlap"], db4, packs, "en", {}, ocr_mode="rapidocr")
    assert st4["overlap_danger"] >= 2, f"Expected >=2 hatched overlap_danger detections, got {st4}"
    _commit_image_translations(db4, {
        "热模锻": "Hot Die Forging Section",
        "高频淬火": "Local Induction Hardening Zone",
        "底部安全区": "Bottom Safe Zone: Deburred PASS",
    })
    out4 = sdir / "img4_guarded.png"
    leg4 = sdir / "img4_supplement_legend.html"
    ip4 = ai.render_inplace(imgs["hatch_overlap"], db4, out4, legend_out=leg4)
    assert ip4["deferred_to_legend_count"] >= 2, f"Hatched boxes MUST be deferred to legend, got {ip4}"
    assert ip4["outside_mask_max_diff"] == 0 and leg4.exists()
    # 独立验算剖面斜线框区域 [60,60,940,420] 像素 100% 未被擦除（diff == 0）
    orig4_arr = np.array(Image.open(imgs["hatch_overlap"]).convert("RGB"))
    out4_arr = np.array(Image.open(out4).convert("RGB"))
    hatch_zone_diff = int(np.max(np.abs(orig4_arr[60:420, 60:940].astype(np.int16) - out4_arr[60:420, 60:940].astype(np.int16))))
    assert hatch_zone_diff == 0, f"Hatched overlap zone was destructively modified! diff={hatch_zone_diff}"
    report["img4_overlap_guard"] = {"overlap_detected": st4["overlap_danger"], "deferred": ip4["deferred_to_legend_count"], "replaced_clean": ip4["replaced_count"], "hatch_zone_diff": hatch_zone_diff}
    report["checks"].append("4d_img4_hatch_overlap_refused_erase_and_legend_ok")

    # 4e: 图 5 宣传图美化重排 2× PNG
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
    with Image.open(out5) as im_p5:
        assert im_p5.width >= 2000, f"Expected 2x hi-res PNG (~2400px wide), got {im_p5.size}"
        report["img5_poster_px"] = list(im_p5.size)
    report["checks"].append("4e_img5_promo_poster_2x_png_ok")

    # 生成全部 5 张视觉比对拼图
    if visual_dir:
        stitch_panels(
            [("Original Dim Drawing", imgs["dim_drawing"]),
             ("02 Annotated Numbered (Avoids Locked Dims)", Path(tp1["annotated_png"])),
             ("03 Bilingual Legend", Path(tp1["legend_png"]))],
            visual_dir / "04a_img1_dim_three_piece.png",
            "Scenario 4a: Dimension Drawing Three-Piece Delivery (SHA-256 Verified, 0 Dim Overlap)",
            f"SHA-256 equal={tp1['sha256_verified']} | Locked dims avoided={tp1['locked_zones_avoided']} | ∅->Ø normalized",
            max_panel_w=640,
        )
        stitch_panels(
            [("Original Exploded (3x 锁紧螺母)", imgs["exploded_3x"]),
             ("02 Annotated (3 Distinct Bubbles)", Path(tp2["annotated_png"])),
             ("03 Bilingual Legend", Path(tp2["legend_png"]))],
            visual_dir / "04b_img2_exploded_3x.png",
            "Scenario 4b: Exploded Diagram with 3x Duplicate '锁紧螺母' (Zero Position Mismatch)",
            max_panel_w=640,
        )
        stitch_panels(
            [("Original Nameplate", imgs["nameplate"]),
             ("Inplace EN (Locked Diff=0)", out3_en),
             ("Inplace Arabic RTL (Chrome Patch, Locked Diff=0)", out3_ar)],
            visual_dir / "04c_img3_nameplate_inplace.png",
            "Scenario 4c: Clean White Nameplate Inplace (EN + Arabic RTL, Locked Part Code Diff=0)",
            f"EN replaced={ip3_en['replaced_count']} | AR replaced={ip3_ar['replaced_count']} | Independent locked zone pixel diff={locked_band_diff}",
            max_panel_w=640,
        )
        leg4_png = sdir / "img4_legend.png"
        html_to_png_chrome(leg4, leg4_png, 980, 560)
        stitch_panels(
            [("Original Hatched Part Drawing", imgs["hatch_overlap"]),
             ("Safe-Guarded Output (Hatched Zone Diff=0!)", out4),
             ("Auto-Deferred Supplement Legend", leg4_png if leg4_png.exists() else None)],
            visual_dir / "04d_img4_hatch_overlap_guard.png",
            "Scenario 4d: Diagonal Hatch Overlap Guard (Refuses Destructive Erase -> External Legend)",
            f"Overlap detected={st4['overlap_danger']} | Deferred={ip4['deferred_to_legend_count']} | Hatched zone pixel diff={hatch_zone_diff}",
            max_panel_w=640,
        )
        stitch_panels(
            [("Original Promo Graphic", imgs["promo_poster"]),
             ("Beautified 2x Industrial Poster (HTML/CSS/SVG + Chrome)", out5)],
            visual_dir / "04e_img5_promo_poster.png",
            "Scenario 4e: Promo Graphic Mode-B Beautified Poster (2x Hi-Res PNG)",
            f"Rendered size={report['img5_poster_px']} | Coverage={ps5['items_rendered']}/{ps5['items_total']}",
            max_panel_w=860,
        )
        report["checks"].append("4f_all_5_visual_pngs_generated")

    return report


# ---------------------------------------------------------------------------
# 场景 5：50 页大 PDF 风险抽样 + 并发 Mock 翻译 + 断点续传 + QA 重试 + L02/L03/V01 对抗
# ---------------------------------------------------------------------------

def run_scenario_5_large_pdf_api_qa(work_dir: Path, env: dict) -> dict:
    sdir = work_dir / "s5_large_qa"
    sdir.mkdir(parents=True, exist_ok=True)
    packs = all_pack_paths()
    report: dict = {"scenario": "S5_large_pdf_api_qa", "checks": []}

    # 5a: 50 页大 PDF 智能风险抽样（有 pymupdf 时跑全量；纯标准库时用 Excel 跑并发 mock + 断点 + QA 重试）
    db_api = sdir / "api_job.sqlite"
    if env["unlocked"]["L2_pdf_pymupdf"]:
        f_50 = sdir / "manual_50p.pdf"
        build_pdf_50pages(f_50)
        st = apdf.extract_pdf(f_50, db_api, packs, pages_spec="preview-risk", target_lang="en")
        sel = st["selected_pages"]
        assert len(sel) == 3, f"preview-risk must pick 3 pages, got {sel}"
        assert 1 not in sel and 2 not in sel, f"preview-risk MUST skip cover(p1) & TOC(p2)! got {sel}"
        assert 27 in sel, f"preview-risk must catch dense table p27! got {sel}"
        assert 38 in sel, f"preview-risk must catch mixed image p38! got {sel}"
        assert 50 in st["needs_ocr"], f"Scanned page 50 must be flagged in needs_ocr! got {st['needs_ocr']}"
        report["preview_risk_50p"] = {"selected_pages": sel, "selection_roles": st["preview_risk_selection"], "needs_ocr": st["needs_ocr"]}
        report["checks"].append("5a_50p_preview_risk_smart_sampling_and_ocr_detect_ok")
    else:
        f_fb = sdir / "stdlib_api.xlsx"
        build_excel_inline_homograph(f_fb)
        ax.extract_xlsx(f_fb, db_api, packs, "en", {})
        report["checks"].append("5a_stdlib_db_prepared_for_mock_api_ok")

    # 5b: 中途打断（max_batches=1 + 注入 3 个 QA 阻断失败）+ 模拟崩溃残留 running + 续传自动修复
    r1 = tapi.run_translation(db_api, batch_size=8, concurrency=2, max_batches=1, max_retries=2, mock_translator=True, mock_inject_qa_fail=3)
    assert r1["batches_processed"] == 1
    # 故意把 1 条 pending 改为 running 模拟进程崩溃中断
    conn = mf.open_db(db_api)
    pending_one = conn.execute("SELECT item_id FROM items WHERE translatable=1 AND status='pending' LIMIT 1").fetchone()
    if pending_one:
        conn.execute("UPDATE items SET status='running', attempt_no=attempt_no+1 WHERE item_id=?", (pending_one["item_id"],))
        conn.commit()
    conn.close()

    r2 = tapi.run_translation(db_api, batch_size=12, concurrency=4, max_batches=0, max_retries=2, mock_translator=True)
    assert r2["still_failed"] == 0, f"QA retry should auto-fix all injected blockers! {r2}"
    assert r2["funnel"]["pending_or_running"] == 0, f"Resume left unfinished items: {r2}"
    assert r2["qa_retried_items"] >= 3 and r2["qa_fixed_on_retry"] >= 3, f"Expected >=3 QA retries fixed, got {r2}"
    if pending_one:
        assert r2["recovered_running"] >= 1, f"Crashed running item not recovered! {r2}"
    report["api_resume_and_retry"] = {
        "recovered_running": r2["recovered_running"],
        "qa_retried_items": r2["qa_retried_items"],
        "qa_fixed_on_retry": r2["qa_fixed_on_retry"],
        "still_failed": r2["still_failed"],
        "translated_done": r2["funnel"]["translated_done"],
    }
    report["checks"].append("5b_interrupt_resume_crash_recovery_and_qa_retry_fix_ok")

    # 5c: L02 迟到/重复回包零覆盖 + L03 改词库缓存失效 + V01 高版本 schema 拒写 + Q01/Q02 语义对抗
    f_guard = sdir / "guards.xlsx"
    build_excel_inline_homograph(f_guard)
    db_g = sdir / "guards.sqlite"
    ax.extract_xlsx(f_guard, db_g, packs, "en", {})
    bg = mf.next_batch(db_g, 5, None)
    u0 = bg["units"][0]
    u0_tgt = tapi._mock_translate_text(u0["src_masked"], u0["matched_terms"], "en")
    stale_f = sdir / "stale.json"
    stale_f.write_text(json.dumps({"units": [
        {"item_id": u0["item_id"], "attempt_no": 999, "tgt_masked": "WRONG_STALE"},
        {"item_id": u0["item_id"], "attempt_no": u0["attempt_no"], "tgt_masked": u0_tgt},
        {"item_id": u0["item_id"], "attempt_no": u0["attempt_no"], "tgt_masked": "WRONG_DUP"},
    ]}, ensure_ascii=False), encoding="utf-8")
    cg = mf.commit_batch(db_g, stale_f)
    assert cg["committed"] == 1 and cg["ignored_stale_or_dup"] == 2
    # 校验库里写入的是正确值而非 WRONG_DUP
    conn_g = mf.open_db(db_g)
    got_t = conn_g.execute("SELECT tgt_text FROM items WHERE item_id=?", (u0["item_id"],)).fetchone()["tgt_text"]
    conn_g.close()
    assert "WRONG_" not in got_t

    # L03: 改自定义术语 -> 缓存失效
    ax.extract_xlsx(f_guard, db_g, packs, "en", {"锁紧螺母": "Custom Torque Lock Nut"})
    conn_g2 = mf.open_db(db_g)
    st_after = conn_g2.execute("SELECT status FROM items WHERE item_id=?", (u0["item_id"],)).fetchone()["status"]
    conn_g2.close()
    assert st_after == "pending", f"L03 cache invalidation failed: status={st_after}"

    # V01: 旧程序拒写高版本 schema
    raw_c = sqlite3.connect(str(db_g))
    raw_c.execute("UPDATE job_meta SET value='99' WHERE key='manifest_schema_version'")
    raw_c.commit(); raw_c.close()
    try:
        mf.open_db(db_g)
        raise AssertionError("V01 must refuse higher schema version")
    except RuntimeError:
        pass

    # Q01/Q02/Q03 语义对抗（含 #17 修复回归：官方词库 全检->100% Inspection 不误杀，但同句恶意改 ≥28°->≤28° 仍必阻断）
    eng = gqa.GlossaryEngine(packs)
    assert gqa.run_semantic_qa("A 10 mm，B 20 mm", "A 10 mm，B 20 mm", "A 20 mm, B 10 mm", "A 20 mm, B 10 mm", {}, [], eng)["status"] == "failed"
    assert gqa.run_semantic_qa("厚度 ≥5 mm", "厚度 ≥5 mm", "Thickness ≤5 mm", "Thickness ≤5 mm", {}, [], eng)["status"] == "failed"
    assert gqa.run_semantic_qa("盐雾试验 720h（符合 ISO 9227）", '盐雾试验 720h（符合 <x id="P1"/>）',
                               '720h NSS (<x id="P1"/>)', "720h NSS (ISO 9227)", {"P1": "ISO 9227"}, [], eng)["status"] == "failed"
    assert gqa.run_semantic_qa("第一项：长度 1,000 mm", "第一项：长度 1,000 mm", "1st item: length 1000 mm", "1st item: length 1000 mm", {}, [], eng)["status"] == "pass"
    m_full = eng.match_terms("全检")
    assert gqa.run_semantic_qa("全检", "全检", "100% Inspection", "100% Inspection", {}, m_full, eng)["status"] == "pass"
    m_mix = eng.match_terms("全检，摆角 ≥28°")
    assert gqa.run_semantic_qa("全检，摆角 ≥28°", "全检，摆角 ≥28°", "100% Inspection, articulation ≤28°", "100% Inspection, articulation ≤28°", {}, m_mix, eng)["status"] == "failed"
    m_wood = eng.match_terms("熏蒸木托盘")
    assert gqa.run_semantic_qa("熏蒸木托盘", "熏蒸木托盘", "ISPM 15 Heat-Treated Wooden Pallet", "ISPM 15 Heat-Treated Wooden Pallet", {}, m_wood, eng)["status"] == "pass"
    report["checks"].append("5c_l02_l03_v01_q01_q02_q03_adversarial_ok")
    return report


# ---------------------------------------------------------------------------
# 场景 6：代码行数预算、词库规模与模板体积门禁
# ---------------------------------------------------------------------------

def run_scenario_6_budgets_and_packs() -> dict:
    budgets = {
        "adapter_docx.py": 420,
        "adapter_xlsx.py": 460,
        "adapter_pdf.py": 450,
        "translate_api.py": 320,
        "adapter_image.py": 420,
        "render_beautify.py": 420,
        "glossary_qa.py": 360,
    }
    line_counts = {}
    for fname, limit in budgets.items():
        p = SCRIPTS / fname
        assert p.exists(), f"Missing script: {p}"
        cnt = len(p.read_text(encoding="utf-8").splitlines())
        line_counts[fname] = f"{cnt}/{limit}"
        assert cnt <= limit, f"Line budget exceeded: {fname} has {cnt} > {limit} lines!"

    tpl_bytes = sum(p.stat().st_size for p in TEMPLATES_DIR.rglob("*") if p.is_file()) if TEMPLATES_DIR.exists() else 0
    assert 0 < tpl_bytes < 100_000, f"templates/ size out of bounds: {tpl_bytes} bytes"

    ids: set[str] = set()
    unique_zh: set[str] = set()
    for p in all_pack_paths():
        data = json.loads(p.read_text(encoding="utf-8"))
        for entry in data.get("entries", []):
            eid = entry["id"]
            assert eid not in ids, f"Duplicate term ID across packs: {eid}"
            ids.add(eid)
            unique_zh.add(entry["zh"])
            if entry["zh"] == "盐雾试验":
                assert "NSS" not in entry["en"] and "NSS" not in entry.get("safe_short", ""), f"Dangerous NSS narrowing in {p.name}: {entry}"
    assert len(unique_zh) >= 200, f"Expected >=200 unique domain terms across packs, got {len(unique_zh)}"
    # 校验全部 250+ 官方词条自身译法 100% 过 glossary_qa（零误杀、零误告警）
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
            assert qa["status"] == "pass", f"Official pack term self-QA failed: {rec['id']} {src} -> {tgt}: {qa}"
    return {
        "scenario": "S6_budgets_and_packs",
        "line_counts": line_counts,
        "templates_bytes": tpl_bytes,
        "unique_terms": len(unique_zh),
        "checks": ["6a_all_script_line_budgets_ok", "6b_templates_under_100kb_ok", "6c_packs_200plus_terms_zero_conflict_and_self_qa_ok"],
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
        if "1" in wanted:
            results.append(run_scenario_1_excel(t, visual_dir, env))
        if "2" in wanted:
            results.append(run_scenario_2_docx(t, visual_dir, env))
        if "3" in wanted:
            results.append(run_scenario_3_pdf_and_beautify(t, visual_dir, env))
        if "4" in wanted:
            results.append(run_scenario_4_images(t, visual_dir, env))
        if "5" in wanted:
            results.append(run_scenario_5_large_pdf_api_qa(t, env))
        if "6" in wanted:
            results.append(run_scenario_6_budgets_and_packs())
    print(json.dumps({
        "python": env["python"],
        "mode": "full_venv" if env["unlocked"]["L2_ooxml_lxml_inplace"] else "stdlib_fallback",
        "results": results,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
