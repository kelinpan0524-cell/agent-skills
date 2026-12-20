#!/usr/bin/env python3
"""
100% Python 标准库零依赖环境与文件探查器（本机满血主力 + 云电脑 Fallback 通用）。
不修改任何输入文件，输出能力档位、4 版本戳、文件结构摘要与逐文件推荐方案。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

VERSIONS = {
    "build_version": "1.3.0",
    "glossary_version": "1.0.0",
    "template_version": "1.2.0",
    "manifest_schema_version": 1,
}

PYTHON_LIBS = [
    "lxml", "openpyxl", "docx", "docxtpl", "pymupdf", "pdfplumber", "pikepdf",
    "pypdfium2", "PIL", "cv2", "yaml", "rapidocr", "onnxruntime", "httpx", "openai",
]

CLI_TOOLS = [
    "uv", "node", "typst", "soffice", "libreoffice", "pdf2zh_next", "docling", "qpdf",
]

CHROME_BINS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
]


def find_chrome() -> str | None:
    for cand in CHROME_BINS:
        if os.path.isabs(cand):
            if Path(cand).exists():
                return cand
        else:
            hit = shutil.which(cand)
            if hit:
                return hit
    for env_var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env_var)
        if not base:
            continue
        for rel in (
            "Google/Chrome/Application/chrome.exe",
            "Chromium/Application/chrome.exe",
            "Microsoft/Edge/Application/msedge.exe",
        ):
            cand_p = Path(base) / rel
            if cand_p.exists():
                return str(cand_p)
    for win_root in (Path("C:/Program Files"), Path("C:/Program Files (x86)")):
        for rel in ("Google/Chrome/Application/chrome.exe", "Chromium/Application/chrome.exe"):
            cand_p = win_root / rel
            if cand_p.exists():
                return str(cand_p)
    return None


def detect_runtime() -> str:
    if platform.system() == "Linux" and (Path.home() / ".doubao" / "agent_mode").exists():
        return "doubao_cloud_vm"
    if platform.system() == "Darwin":
        return "local_macos"
    return f"local_{platform.system().lower()}"


def check_pillow_raqm() -> bool | None:
    if not importlib.util.find_spec("PIL"):
        return None
    try:
        from PIL import features  # type: ignore
        return bool(features.check("raqm"))
    except Exception:
        return False


def probe_env() -> dict:
    libs = {name: bool(importlib.util.find_spec(name)) for name in PYTHON_LIBS}
    clis = {name: shutil.which(name) for name in CLI_TOOLS}
    chrome = find_chrome()
    unlocked = {
        "L0_stdlib_core": True,
        "L1_browser_beautify": bool(chrome),
        "L2_ooxml_lxml_inplace": libs["lxml"],
        "L2_pdf_pymupdf": libs["pymupdf"],
        "L2_ocr_rapidocr": libs["rapidocr"],
        "L2_image_pillow_raqm": bool(check_pillow_raqm()),
        "L3_babeldoc": bool(clis["pdf2zh_next"]),
        "L3_typst": bool(clis["typst"]),
        "L3_docling": bool(clis["docling"]),
        "L3_libreoffice": bool(clis["soffice"] or clis["libreoffice"]),
    }
    return {
        "versions": VERSIONS,
        "runtime_mode": detect_runtime(),
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "chrome_path": chrome,
        "python_libs": libs,
        "cli_tools": clis,
        "unlocked": unlocked,
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_xlsx(path: Path, env: dict) -> dict:
    info: dict = {"format": "xlsx", "sheets": [], "formulas": 0, "inline_strings": 0,
                  "shared_strings": 0, "has_dispimg": False, "has_richdata": False,
                  "media_files": 0, "recommended": ""}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            info["has_dispimg"] = "xl/cellimages.xml" in names
            info["has_richdata"] = any(n.startswith("xl/richData/") for n in names)
            info["media_files"] = len([n for n in names if n.startswith("xl/media/")])
            if "xl/sharedStrings.xml" in names:
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                info["shared_strings"] = sum(1 for el in root.iter() if el.tag.endswith("}si") or el.tag == "si")
            if "xl/workbook.xml" in names:
                wb = ET.fromstring(zf.read("xl/workbook.xml"))
                info["sheets"] = [el.attrib.get("name", "") for el in wb.iter() if el.tag.endswith("}sheet") or el.tag == "sheet"]
            for n in sorted(names):
                if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"):
                    ws = ET.fromstring(zf.read(n))
                    for el in ws.iter():
                        tag = el.tag.split("}")[-1]
                        if tag == "f":
                            info["formulas"] += 1
                        elif tag == "c" and el.attrib.get("t") == "inlineStr":
                            info["inline_strings"] += 1
    except Exception as exc:
        info["error"] = str(exc)
        return info

    if info["formulas"] > 0:
        info["recommended"] = "含活公式：常规文字安全回填，公式依赖格默认保留原表并附精确坐标双语对照"
    elif env["unlocked"]["L2_ooxml_lxml_inplace"]:
        info["recommended"] = "无公式冲突：推荐走 lxml 手术级原样直翻（完好保护嵌图与样式）"
    else:
        info["recommended"] = "当前环境无 lxml：推荐抽取并交付带精确坐标的双语对照表/HTML，或导出任务包回本机回填"
    return info


def inspect_docx(path: Path, env: dict) -> dict:
    info: dict = {"format": "docx", "paragraphs": 0, "tables": 0, "has_fields": False,
                  "has_textbox": False, "media_files": 0, "recommended": ""}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            info["media_files"] = len([n for n in names if n.startswith("word/media/")])
            if "word/document.xml" in names:
                doc = ET.fromstring(zf.read("word/document.xml"))
                for el in doc.iter():
                    tag = el.tag.split("}")[-1]
                    if tag == "p":
                        info["paragraphs"] += 1
                    elif tag == "tbl":
                        info["tables"] += 1
                    elif tag == "instrText":
                        info["has_fields"] = True
                    elif tag == "txbxContent":
                        info["has_textbox"] = True
    except Exception as exc:
        info["error"] = str(exc)
        return info

    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        info["recommended"] = "推荐逐段建单；普通正文/表格可原样直翻，含复杂域或文本框区域优先双语对照保护"
    else:
        info["recommended"] = "当前环境无 lxml：推荐抽取生成双语对照 HTML，或回本机做原样回填"
    return info


def inspect_pdf(path: Path, env: dict) -> dict:
    info: dict = {"format": "pdf", "pages": None, "text_pages": None, "has_links": None, "recommended": ""}
    if env["unlocked"]["L2_pdf_pymupdf"]:
        try:
            import pymupdf  # type: ignore
            doc = pymupdf.open(str(path))
            pages = len(doc)
            sample_n = min(pages, 10)
            text_pages = sum(1 for i in range(sample_n) if len(doc[i].get_text("text").strip()) > 30)
            image_pages = sum(1 for i in range(sample_n) if len(doc[i].get_images()) > 0)
            has_links = any(len(doc[i].get_links()) > 0 for i in range(sample_n))
            doc.close()
            info.update({"pages": pages, "sampled_text_pages": f"{text_pages}/{sample_n}", "sampled_image_pages": f"{image_pages}/{sample_n}", "has_links": has_links})
            if text_pages == 0:
                info["recommended"] = "扫描件/图纸 PDF（不可原位改字）：先看样式对比预览（examples/mode_comparison_preview.png）再选 4 种保原图不改错数字模式：①左原图+右中文对开（速度/批量效率/稳定性最高）；②原版式保护（单页最像原件）；③图文双语重排（精读校对最佳）；④图文纯中文重排（扫读最快）"
            elif pages > 30:
                info["recommended"] = "大页数电子版 PDF：默认优先原件格式直翻（建议先风险抽样试翻 3 页确认词表，再副本试排/BabelDOC 原位直翻）；若要交付双语版或原位过密，改走标配图文双语重排版（密集数值表保原表裁图）"
            elif image_pages > 0:
                info["recommended"] = "可编辑电子版图文 PDF：默认优先原件格式直翻（BabelDOC / PyMuPDF 副本试排保原版面与插图）；若要交付双语版或原位过密塞不下，改走标配图文双语重排版（工程图/示意图/密集数值表无损裁切嵌入）"
            else:
                info["recommended"] = "可编辑电子版文字 PDF：默认优先原件格式直翻（BabelDOC / PyMuPDF 副本试排保原版面）；如需双语版，改走标配图文双语重排版"
            return info
        except Exception as exc:
            info["error"] = str(exc)
    info["recommended"] = "当前环境无 PDF 抽字库：请改用本机模式、上传可编辑源文件，或仅选关键页视觉识别"
    return info


def inspect_image(path: Path, env: dict) -> dict:
    info: dict = {"format": path.suffix.lstrip(".").lower(), "size_px": None, "recommended": ""}
    if env["python_libs"].get("PIL"):
        try:
            from PIL import Image  # type: ignore
            with Image.open(path) as im:
                info["size_px"] = list(im.size)
        except Exception:
            pass
    info["recommended"] = "默认优先交豆包/宿主多模态视觉模型结合 5 套工业词库识图翻译，交付标配图文双语重排版（正文按标题/段落重排，工程图/示意图/标识与密集数值表无损裁切原位嵌入防数字改错；大量图片每批 3-6 张分批汇总）；仅纯离线或确需像素级气泡/无损 PNG 原位替字时再调用 RapidOCR 三件套"
    if env["unlocked"]["L2_ocr_rapidocr"]:
        info["offline_ocr_fallback"] = "本机 RapidOCR 已就绪（仅作纯离线或像素级气泡/无损 PNG 原位替字可选兜底）"
    return info


def inspect_path(target: Path, env: dict) -> list[dict]:
    files = [target] if target.is_file() else sorted(p for p in target.rglob("*") if p.is_file() and not p.name.startswith("."))
    items = []
    for f in files:
        ext = f.suffix.lower()
        base = {"file": str(f), "name": f.name, "size_bytes": f.stat().st_size, "sha256": sha256_file(f)}
        if ext == ".xlsx":
            base.update(inspect_xlsx(f, env))
        elif ext == ".docx":
            base.update(inspect_docx(f, env))
        elif ext == ".pdf":
            base.update(inspect_pdf(f, env))
        elif ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
            base.update(inspect_image(f, env))
        elif ext in {".doc", ".xls", ".ppt"}:
            base["format"] = ext.lstrip(".")
            base["recommended"] = "老格式 Office：本机有 LibreOffice 可隔离预转新版，否则请先在桌面软件另存为 .docx/.xlsx"
        elif ext in {".dwg", ".dxf"}:
            base["format"] = ext.lstrip(".")
            base["recommended"] = "CAD 图纸：.dxf 可专用提取，.dwg 需额外 ODA 转换器；暂不纳入通用首版自动直翻"
        else:
            base["format"] = ext.lstrip(".") or "unknown"
            base["recommended"] = "暂不在自动支持格式列表中"
        items.append(base)
    return items


def _assert_safe_out(protected: list[Path], dst: Path) -> None:
    dst_abs = Path(os.path.abspath(str(dst)))
    try:
        dst_res = dst.resolve()
    except OSError:
        dst_res = dst_abs
    for src in protected:
        src_abs = Path(os.path.abspath(str(src)))
        try:
            src_res = src.resolve()
        except OSError:
            src_res = src_abs
        same = (src_abs == dst_abs) or (src_res == dst_res)
        if not same and src.exists() and dst.exists():
            try:
                same = os.path.samefile(src, dst)
            except OSError:
                same = False
        if same:
            raise RuntimeError(f"安全门禁（P0-01）：禁止将 --out '{dst}' 写回输入文件 '{src}'！")


def _atomic_write_text(dst: Path, text: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.stem}_", suffix=".tmp", dir=str(dst.parent))
    tmp_p = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_p, dst)
    except Exception:
        tmp_p.unlink(missing_ok=True)
        raise


def main() -> int:
    ap = argparse.ArgumentParser(description="环境与文件探查器（纯 Python 标准库零依赖）")
    ap.add_argument("target", nargs="?", help="待探查的文件或目录路径")
    ap.add_argument("--env-only", action="store_true", help="仅体检环境与已解锁能力")
    ap.add_argument("--out", help="输出 JSON 路径")
    args = ap.parse_args()

    env = probe_env()
    report = dict(env)
    protected: list[Path] = []
    if not args.env_only and args.target:
        t = Path(args.target)
        if not t.exists():
            print(f"✗ 路径不存在：{t}", file=sys.stderr)
            return 2
        protected.append(t)
        if args.out:
            _assert_safe_out(protected, Path(args.out))
        report["files"] = inspect_path(t, env)
        report["file_count"] = len(report["files"])
        protected.extend(Path(item["file"]) for item in report["files"] if item.get("file"))

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_p = Path(args.out)
        _assert_safe_out(protected, out_p)
        _atomic_write_text(out_p, text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
