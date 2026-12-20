#!/usr/bin/env python3
"""
核心离线回归测试套件（100% 虚构测试样件，零联网、零真实业务数据，兼容 .venv 与零依赖 python3 -I -S）。
覆盖：
  - Phase 1 经典回归：E01 无共享串表、E02 同词多义列、E03 IF(A2=B2,1,0) 活公式、E04 WPS DISPIMG、
    Q01/Q02/Q03 语义 QA、L01 断点续传、L02 迟到/重复防覆盖、L03 词库失效、V01 高版本拒写；
  - Codex 审查全部 15 项 P0/P1 阻断项对抗回归（P0-01 + P1-01 至 P1-14）与 P2 恢复/别名配额。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "industrial-doc-translate"
SCRIPTS = SKILL_DIR / "scripts"
PACKS = [SKILL_DIR / "packs" / "L0-industrial-core.json", SKILL_DIR / "packs" / "auto-chassis-mfg.json"]
ALL_PACKS = [SKILL_DIR / "packs" / "L0-industrial-core.json"] + sorted(
    p for p in (SKILL_DIR / "packs").glob("*.json") if p.name != "L0-industrial-core.json"
)

sys.path.insert(0, str(SCRIPTS))
import adapter_docx as ad  # noqa: E402
import adapter_image as ai  # noqa: E402
import adapter_pdf as apdf  # noqa: E402
import adapter_xlsx as ax  # noqa: E402
import crop_visuals as cv  # noqa: E402
import glossary_qa as gqa  # noqa: E402
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402
import render_beautify as rb  # noqa: E402
import render_bilingual_doc as rbd  # noqa: E402
import render_preserve_layout as rpl  # noqa: E402
import generate_mode_preview as gmp  # noqa: E402
import translate_api as tapi  # noqa: E402


def _batch_payload(batch: dict, units: list[dict]) -> dict:
    return {
        "job_id": batch["job_id"],
        "source_sha256": batch["source_sha256"],
        "batch_id": batch["batch_id"],
        "glossary_version": batch["glossary_version"],
        "units": units,
    }


def _make_e01_e02_inline(path: Path) -> None:
    """E01 (无 sharedStrings 全 inlineStr) + E02 (同词多义列: 套 / 黑)。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/></Types>')
        zf.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="明细" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
  <row r="1">
    <c r="A1" t="inlineStr"><is><t>虚拟件号</t></is></c>
    <c r="B1" t="inlineStr"><is><t>零件名称</t></is></c>
    <c r="C1" t="inlineStr"><is><t>计量单位</t></is></c>
    <c r="D1" t="inlineStr"><is><t>表面处理</t></is></c>
    <c r="E1" t="inlineStr"><is><t>产品颜色</t></is></c>
  </row>
  <row r="2">
    <c r="A2" t="inlineStr"><is><t>DEMO-CA-001</t></is></c>
    <c r="B2" t="inlineStr"><is><t>套</t></is></c>
    <c r="C2" t="inlineStr"><is><t>套</t></is></c>
    <c r="D2" t="inlineStr"><is><t>黑</t></is></c>
    <c r="E2" t="inlineStr"><is><t>黑</t></is></c>
  </row>
</sheetData></worksheet>""")


def _make_e03_e04_formula_dispimg(path: Path) -> None:
    """E03 (=IF(A2=B2,1,0) 无引号活公式) + E04 (WPS DISPIMG 嵌图归属)。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/></Types>')
        zf.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="质检" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/><Relationship Id="rId3" Type="http://www.wps.cn/officeDocument/2020/cellImage" Target="cellimages.xml"/></Relationships>')
        zf.writestr("xl/sharedStrings.xml", """<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="5" uniqueCount="5">
  <si><t>检验结果</t></si>
  <si><t>判定标准</t></si>
  <si><t>说明</t></si>
  <si><t>合格</t></si>
  <si><t>前下控制臂总成（A356-T6），盐雾试验 720h（符合 ISO 9227）</t></si>
</sst>""")
        zf.writestr("xl/worksheets/sheet1.xml", """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
  <row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>
  <row r="2">
    <c r="A2" t="s"><v>3</v></c>
    <c r="B2" t="s"><v>3</v></c>
    <c r="C2" t="s"><v>4</v></c>
    <c r="D2"><f>IF(A2=B2,1,0)</f><v>1</v></c>
    <c r="E2" t="str"><f>_xlfn.DISPIMG("ID_IMG_1",1)</f><v>ID_IMG_1</v></c>
  </row>
  <row r="3">
    <c r="E3" t="str"><f>_xlfn.DISPIMG("ID_IMG_2",1)</f><v>ID_IMG_2</v></c>
  </row>
</sheetData></worksheet>""")
        zf.writestr("xl/cellimages.xml", """<?xml version="1.0" encoding="UTF-8"?>
<etc:cellImages xmlns:etc="http://www.wps.cn/officeDocument/2017/etCustomData" xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="1" name="ID_IMG_1"/></xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId1"/></xdr:blipFill></xdr:pic></etc:cellImage>
  <etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr id="2" name="ID_IMG_2"/></xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId2"/></xdr:blipFill></xdr:pic></etc:cellImage>
</etc:cellImages>""")
        zf.writestr("xl/_rels/cellimages.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image2.png"/></Relationships>')
        zf.writestr("xl/media/image1.png", b"\x89PNG\r\n\x1a\nFAKE1")
        zf.writestr("xl/media/image2.png", b"\x89PNG\r\n\x1a\nFAKE2")


def _make_simple_docx(path: Path, body_xml: str) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        zf.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        zf.writestr("word/document.xml", f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml"><w:body>{body_xml}</w:body></w:document>')


def _test_codex_adversarial(t: Path, env: dict) -> None:
    """集中回归 Codex 第 1/2 轮全部 P0/P1 阻断项（P0-01、P1-01..P1-14、P1-R01..P1-R03）。"""
    # P0-01: assert_safe_output_path + probe.py --out + manifest.next_batch --out 保护原件与 DB
    f_orig = t / "p0_orig.xlsx"
    _make_e01_e02_inline(f_orig)
    orig_sha = pr.sha256_file(f_orig)
    f_sym = t / "p0_sym.xlsx"
    f_sym.symlink_to(f_orig)
    for bad_dst in (f_orig, f_sym):
        try:
            mf.assert_safe_output_path(f_orig, bad_dst)
            raise AssertionError("P0-01 must reject samefile / symlink")
        except RuntimeError:
            pass
    p0_dir = t / "p0_probe_dir"
    p0_dir.mkdir()
    p0_child = p0_dir / "child.xlsx"
    _make_e01_e02_inline(p0_child)
    child_sha = pr.sha256_file(p0_child)
    for args in (
        [str(f_orig), "--out", str(f_orig)],
        [str(f_orig), "--out", str(f_sym)],
        [str(p0_dir), "--out", str(p0_child)],
    ):
        proc = subprocess.run([sys.executable, str(SCRIPTS / "probe.py"), *args], capture_output=True, text=True, timeout=30)
        assert proc.returncode != 0, f"P0-01 probe.py must refuse overwriting input: {args}"
    assert pr.sha256_file(f_orig) == orig_sha and pr.sha256_file(p0_child) == child_sha

    db_p0 = t / "p0_nb.sqlite"
    ax.extract_xlsx(f_orig, db_p0, PACKS, "en", {})
    for bad_nb in (f_orig, f_sym, db_p0):
        try:
            mf.next_batch(db_p0, 1, bad_nb)
            raise AssertionError(f"P0-01 next_batch must reject protected out={bad_nb}")
        except RuntimeError:
            pass
    conn_p0 = mf.open_db(db_p0)
    run_cnt = conn_p0.execute("SELECT COUNT(*) FROM items WHERE status='running'").fetchone()[0]
    conn_p0.close()
    assert run_cnt == 0 and pr.sha256_file(f_orig) == orig_sha, "P0-01 next_batch flipped status before rejecting!"

    # P0-01 (R3): 相对路径建库 + os.chdir 切换工作目录后 next-batch/export-html 指向原件绝对路径必须拒写且不进入 running
    cd_a, cd_b = t / "p0_cd_a", t / "p0_cd_b"
    cd_a.mkdir(); cd_b.mkdir()
    rel_src = cd_a / "spec.xlsx"
    _make_e01_e02_inline(rel_src)
    rel_sha = pr.sha256_file(rel_src)
    rel_db = cd_a / "rel_job.sqlite"
    orig_cwd = os.getcwd()
    try:
        os.chdir(cd_a)
        ax.extract_xlsx(Path("spec.xlsx"), Path("rel_job.sqlite"), PACKS, "en", {})
        conn_rel = mf.open_db(rel_db)
        stored_sf = mf.get_meta(conn_rel)["source_file"]
        conn_rel.close()
        assert Path(stored_sf).is_absolute() and Path(stored_sf) == rel_src.resolve()
        os.chdir(cd_b)
        for fn in (lambda: mf.next_batch(rel_db, 1, rel_src), lambda: mf.export_html(rel_db, rel_src)):
            try:
                fn(); raise AssertionError("P0-01 after chdir must reject overwriting source")
            except RuntimeError:
                pass
        # 模拟旧库残留相对路径 source_file='spec.xlsx'（即使当前目录恰有同名诱饵文件且原件已改导致 SHA 变化，也必须拒写）
        (cd_b / "spec.xlsx").write_bytes(b"decoy-same-name")
        conn_rel = mf.open_db(rel_db)
        mf.set_meta(conn_rel, {"source_file": "spec.xlsx", "source_sha256": "0" * 64})
        conn_rel.close()
        for fn in (lambda: mf.next_batch(rel_db, 1, rel_src), lambda: mf.export_html(rel_db, rel_src)):
            try:
                fn(); raise AssertionError("P0-01 legacy relative source_file with decoy + drifted sha must reject")
            except RuntimeError:
                pass
    finally:
        os.chdir(orig_cwd)
    conn_rel = mf.open_db(rel_db)
    assert conn_rel.execute("SELECT COUNT(*) FROM items WHERE status='running'").fetchone()[0] == 0
    conn_rel.close()
    assert pr.sha256_file(rel_src) == rel_sha

    # P1-01: 复用同一 DB 抽取不同源文件必须拒写 + 两目录同名文件跨库提交批次必须拒写
    doc_a, doc_b = t / "doc_a.docx", t / "doc_b.docx"
    _make_simple_docx(doc_a, "<w:p><w:r><w:t>标题甲</w:t></w:r></w:p><w:p><w:r><w:t>禁止进入</w:t></w:r></w:p>")
    _make_simple_docx(doc_b, "<w:p><w:r><w:t>标题乙</w:t></w:r></w:p><w:p><w:r><w:t>ABC-123</w:t></w:r></w:p>")
    db_ab = t / "single_src.sqlite"
    ad.extract_docx(doc_a, db_ab, PACKS, "en", {})
    try:
        ad.extract_docx(doc_b, db_ab, PACKS, "en", {})
        raise AssertionError("P1-01 must refuse reusing DB for a different source file")
    except RuntimeError:
        pass
    dir_a, dir_b = t / "same_a", t / "same_b"
    dir_a.mkdir(); dir_b.mkdir()
    spec_a, spec_b = dir_a / "spec.docx", dir_b / "spec.docx"
    _make_simple_docx(spec_a, "<w:p><w:r><w:t>禁止进入</w:t></w:r></w:p>")
    _make_simple_docx(spec_b, "<w:p><w:r><w:t>允许进入</w:t></w:r></w:p>")
    db_sa, db_sb = dir_a / "a.sqlite", dir_b / "b.sqlite"
    ad.extract_docx(spec_a, db_sa, PACKS, "en", {})
    ad.extract_docx(spec_b, db_sb, PACKS, "en", {})
    ba = mf.next_batch(db_sa, 10, None)
    bb = mf.next_batch(db_sb, 10, None)
    assert ba["units"][0]["item_id"] == bb["units"][0]["item_id"] == "spec.docx#document#p1"
    swap_json = t / "swap_a_to_b.json"
    swap_json.write_text(json.dumps(_batch_payload(ba, [
        {"item_id": ba["units"][0]["item_id"], "attempt_no": 1, "tgt_masked": "No Entry"}
    ])), encoding="utf-8")
    try:
        mf.commit_batch(db_sb, swap_json)
        raise AssertionError("P1-01 must reject cross-DB batch submission for same-filename files!")
    except RuntimeError:
        pass
    # 即使伪造 job_id 与 source_sha256，只要 batch_id 不匹配也零写入
    forge_json = t / "forge_batch_id.json"
    forge_json.write_text(json.dumps({
        "job_id": bb["job_id"], "source_sha256": bb["source_sha256"], "batch_id": ba["batch_id"],
        "units": [{"item_id": bb["units"][0]["item_id"], "attempt_no": 1, "tgt_masked": "Forged"}],
    }), encoding="utf-8")
    assert mf.commit_batch(db_sb, forge_json)["committed"] == 0
    conn_sb = mf.open_db(db_sb)
    sb_row = conn_sb.execute("SELECT status, tgt_text FROM items").fetchone()
    conn_sb.close()
    assert sb_row["status"] == "running" and sb_row["tgt_text"] is None

    # P1-02: 跨表局部 definedName (Data!Status) 保护 + 无法解析跨表名 (Data!MissingName) 判动态不安全
    f_xname = t / "cross_local_dn.xlsx"
    with zipfile.ZipFile(f_xname, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/></Types>')
        zf.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Calc" sheetId="1" r:id="rId1"/><sheet name="Data" sheetId="2" r:id="rId2"/></sheets><definedNames><definedName name="Status" localSheetId="1">Data!$A$1</definedName></definedNames></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>IF(Data!Status="合格",1,0)</f><v>1</v></c></row></sheetData></worksheet>')
        zf.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>合格</t></is></c><c r="B1" t="inlineStr"><is><t>锁紧螺母</t></is></c></row></sheetData></worksheet>')
    db_xn = t / "cross_dn.sqlite"
    st_xn = ax.extract_xlsx(f_xname, db_xn, PACKS, "en", {})
    assert st_xn["unsafe_dynamic_formulas"] is False and st_xn["preserved_formula_dep"] == 1
    conn_xn = mf.open_db(db_xn)
    xn_rows = {r["locator"]: dict(r) for r in conn_xn.execute("SELECT * FROM items").fetchall()}
    conn_xn.close()
    assert xn_rows["Data!A1"]["translatable"] == 0 and xn_rows["Data!B1"]["translatable"] == 1
    # 无法解析的跨表命名范围 Data!MissingName -> 保守判 unsafe_dynamic_formulas=True
    f_miss = t / "cross_missing_dn.xlsx"
    with zipfile.ZipFile(f_xname, "r") as zin, zipfile.ZipFile(f_miss, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                raw = raw.replace(b"Data!Status", b"Data!MissingName")
            zout.writestr(info, raw)
    st_miss = ax.extract_xlsx(f_miss, t / "cross_miss.sqlite", PACKS, "en", {})
    assert st_miss["unsafe_dynamic_formulas"] is True
    # P1-02 (R3): 俄语西里尔跨表局部命名范围 Data!Статус 保护 Data!A1；未定义俄语名 Data!Неизвестно 保守拒写
    f_ru_dn = t / "cross_local_ru.xlsx"
    with zipfile.ZipFile(f_xname, "r") as zin, zipfile.ZipFile(f_ru_dn, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename).decode("utf-8")
            if info.filename in ("xl/workbook.xml", "xl/worksheets/sheet1.xml"):
                raw = raw.replace("Status", "Статус")
            zout.writestr(info, raw.encode("utf-8"))
    db_ru_dn = t / "cross_ru.sqlite"
    st_ru_dn = ax.extract_xlsx(f_ru_dn, db_ru_dn, PACKS, "en", {})
    assert st_ru_dn["unsafe_dynamic_formulas"] is False and st_ru_dn["preserved_formula_dep"] == 1
    conn_ru = mf.open_db(db_ru_dn)
    ru_rows = {r["locator"]: dict(r) for r in conn_ru.execute("SELECT * FROM items").fetchall()}
    conn_ru.close()
    assert ru_rows["Data!A1"]["translatable"] == 0 and ru_rows["Data!B1"]["translatable"] == 1
    f_ru_miss = t / "cross_ru_missing.xlsx"
    with zipfile.ZipFile(f_ru_dn, "r") as zin, zipfile.ZipFile(f_ru_miss, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename).decode("utf-8")
            if info.filename == "xl/worksheets/sheet1.xml":
                raw = raw.replace("Data!Статус", "Data!Неизвестно")
            zout.writestr(info, raw.encode("utf-8"))
    assert ax.extract_xlsx(f_ru_miss, t / "cross_ru_miss.sqlite", PACKS, "en", {})["unsafe_dynamic_formulas"] is True
    # P1-02 (R4): 超过 XFD 列的德语局部命名范围 Data!Zug1 + 小写跨表坐标 data!a1 / Data!a:a 均须保护 Data!A1
    f_de_dn = t / "cross_local_zug1.xlsx"
    with zipfile.ZipFile(f_xname, "r") as zin, zipfile.ZipFile(f_de_dn, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename).decode("utf-8")
            if info.filename in ("xl/workbook.xml", "xl/worksheets/sheet1.xml"):
                raw = raw.replace("Status", "Zug1")
            zout.writestr(info, raw.encode("utf-8"))
    db_de_dn = t / "cross_zug1.sqlite"
    st_de_dn = ax.extract_xlsx(f_de_dn, db_de_dn, PACKS, "en", {})
    assert st_de_dn["unsafe_dynamic_formulas"] is False and st_de_dn["preserved_formula_dep"] == 1
    conn_de = mf.open_db(db_de_dn)
    de_rows = {r["locator"]: dict(r) for r in conn_de.execute("SELECT * FROM items").fetchall()}
    conn_de.close()
    assert de_rows["Data!A1"]["translatable"] == 0 and de_rows["Data!B1"]["translatable"] == 1
    f_de_miss = t / "cross_zug9_missing.xlsx"
    with zipfile.ZipFile(f_de_dn, "r") as zin, zipfile.ZipFile(f_de_miss, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename).decode("utf-8")
            if info.filename == "xl/worksheets/sheet1.xml":
                raw = raw.replace("Data!Zug1", "Data!Zug9")
            zout.writestr(info, raw.encode("utf-8"))
    assert ax.extract_xlsx(f_de_miss, t / "cross_zug9.sqlite", PACKS, "en", {})["unsafe_dynamic_formulas"] is True
    for tag, ref_expr in (("low_cell", "data!a1"), ("low_col", "Data!a:a")):
        f_low = t / f"cross_{tag}.xlsx"
        with zipfile.ZipFile(f_xname, "r") as zin, zipfile.ZipFile(f_low, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                raw = zin.read(info.filename).decode("utf-8")
                if info.filename == "xl/worksheets/sheet1.xml":
                    raw = raw.replace("Data!Status", ref_expr)
                zout.writestr(info, raw.encode("utf-8"))
        db_low = t / f"cross_{tag}.sqlite"
        st_low = ax.extract_xlsx(f_low, db_low, PACKS, "en", {})
        assert st_low["unsafe_dynamic_formulas"] is False and st_low["preserved_formula_dep"] == 1, f"P1-02 {tag}: {st_low}"
        conn_low = mf.open_db(db_low)
        low_rows = {r["locator"]: dict(r) for r in conn_low.execute("SELECT * FROM items").fetchall()}
        conn_low.close()
        assert low_rows["Data!A1"]["translatable"] == 0 and low_rows["Data!B1"]["translatable"] == 1

    # P1-03: Excel 365 metadata.xml 损坏 rvb i="bad" 与缺失 rvb 必须报 BROKEN_RICHDATA_PTR，绝不静默归入 verified
    f_bad_rvb = t / "bad_rvb.xlsx"
    with zipfile.ZipFile(f_bad_rvb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/></Types>')
        zf.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="e" vm="1"><v>#VALUE!</v></c><c r="A2" t="e" vm="2"><v>#VALUE!</v></c><c r="A3" t="e" vm="3"><v>#VALUE!</v></c></row></sheetData></worksheet>')
        zf.writestr("xl/metadata.xml", '<metadata xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:xlrd="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata"><metadataTypes count="1"><metadataType name="XLRICHVALUE" minSupportedVersion="120000"/></metadataTypes><futureMetadata name="XLRICHVALUE" count="3"><bk><extLst><ext uri="{1}"><xlrd:rvb i="0"/></ext></extLst></bk><bk><extLst><ext uri="{1}"><xlrd:rvb i="bad"/></ext></extLst></bk><bk><extLst><ext uri="{1}"/></extLst></bk></futureMetadata><valueMetadata count="3"><bk><rc t="1" v="0"/></bk><bk><rc t="1" v="1"/></bk><bk><rc t="1" v="2"/></bk></valueMetadata></metadata>')
        zf.writestr("xl/richData/rdrichvaluestructure.xml", '<rvStructures xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="1"><s t="_localImage"><k n="_rvRel:LocalImageIdentifier" t="i"/></s></rvStructures>')
        zf.writestr("xl/richData/rdrichvalue.xml", '<rvData xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="1"><rv s="0"><v>0</v></rv></rvData>')
        zf.writestr("xl/richData/richValueRel.xml", '<richValueRels xmlns="http://schemas.microsoft.com/office/spreadsheetml/2022/richvaluerel" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><rel r:id="rId1"/></richValueRels>')
        zf.writestr("xl/richData/_rels/richValueRel.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.png"/></Relationships>')
        zf.writestr("xl/media/image1.png", b"\x89PNG\r\n\x1a\nOK")
    own_rvb = ax.inspect_richdata_ownership(f_bad_rvb)
    assert own_rvb == {"S1!A1": "media/image1.png", "S1!A2": "BROKEN_RICHDATA_PTR", "S1!A3": "BROKEN_RICHDATA_PTR"}, f"P1-03 bad rvb: {own_rvb}"
    st_rvb = ax.extract_xlsx(f_bad_rvb, t / "bad_rvb.sqlite", PACKS, "en", {})
    assert st_rvb["broken_image_refs"] == {"S1!A2": "BROKEN_RICHDATA_PTR", "S1!A3": "BROKEN_RICHDATA_PTR"}

    # P1-05: Word 文本框段落数相同但子段切分错位 -> 完整保住 Fallback 的 ABC-123 并记入告警
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        f_tb = t / "p1_05_tb_mismatch.docx"
        _make_simple_docx(f_tb, """<w:p><w:r><mc:AlternateContent>
          <mc:Choice Requires="wps"><w:drawing><wp:inline><a:graphic><a:graphicData><wps:wsp><wps:txbx><w:txbxContent>
            <w:p><w:r><w:t>件号</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>ABC-123</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>名称 主轴</w:t></w:r></w:p>
          </w:txbxContent></wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>
          <mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent>
            <w:p><w:r><w:t>件号 ABC-123</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>名称</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>主轴</w:t></w:r></w:p>
          </w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback>
        </mc:AlternateContent></w:r></w:p>""")
        db_tb = t / "tb_mm.sqlite"
        ad.extract_docx(f_tb, db_tb, PACKS, "en", {}, include_textbox=True)
        btb = mf.next_batch(db_tb, 10, None)
        tb_map = {"件号": "Part No.", "名称 主轴": "Name Spindle"}
        tb_j = t / "tb_out.json"
        tb_j.write_text(json.dumps(_batch_payload(btb, [
            {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": tb_map[u["src_masked"]]}
            for u in btb["units"]
        ])), encoding="utf-8")
        assert mf.commit_batch(db_tb, tb_j)["failed"] == 0
        out_tb = t / "tb_out.docx"
        ap_tb = ad.apply_docx(f_tb, db_tb, out_tb)
        assert ap_tb["textbox_fallbacks_synced"] == 0 and any(w["reason"] == "fallback_content_mismatch" for w in ap_tb["textbox_fallback_warnings"])
        with zipfile.ZipFile(out_tb, "r") as zf:
            droot = ET.fromstring(zf.read("word/document.xml"))
            fb_txt = "".join("".join(el.itertext()) for el in droot.iter() if el.tag.endswith("}Fallback"))
            assert "件号 ABC-123" in fb_txt and "名称" in fb_txt and "主轴" in fb_txt, f"P1-05 corrupted fallback: {fb_txt!r}"

    # P1-09 & P1-10 & P1-12: 负号(ASCII/Unicode −/空格/U+00A0/U+202F)/Word 加粗 <5 mm/基准±公差/紧邻 EPDM & ISO9227/空样式壳/零宽 U+200B/仅剩保护编码
    eng = gqa.GlossaryEngine(ALL_PACKS)
    for bad_s, bad_t in (
        ("温度 -40 °C", "Temperature 40 °C"),
        ("温度 −40 °C", "Temperature 40 °C"),
        ("温度 - 40 °C", "Temperature 40 °C"),
        ("温度 \u2212\u00a040 °C", "Temperature 40 °C"),
        ("温度 \u2212\u202f40 °C", "Temperature 40 °C"),
        ("厚度 <5 mm", "Thickness >5 mm"),
        ("扭矩 85 ±5 N·m", "Torque 58 ±5 N·m"),
    ):
        assert gqa.run_semantic_qa(bad_s, bad_s, bad_t, bad_t, {}, [], eng)["status"] == "failed", f"P1-09 failed to block {bad_s!r}->{bad_t!r}"
    # P1-12 (R4): 不可见填充符 U+3164/U+2800 拦截 + "禁止使用 EPDM 5 mm" -> "<x id='P1'/> 5 mm" 拦截 + 纯量词 "5毫米"->"5 mm" 放行
    for inv in ("\u3164", '<r id="1">\u3164</r>', "\u2800"):
        assert gqa.run_semantic_qa("危险警告", "危险警告", inv, inv, {}, [], eng)["status"] == "failed", f"P1-12 failed to block {inv!r}"
    m_e5, d_e5 = eng.mask_dnt("禁止使用 EPDM 5 mm")
    qa_e5_bad = gqa.run_semantic_qa("禁止使用 EPDM 5 mm", m_e5, '<x id="P1"/> 5 mm', "EPDM 5 mm", d_e5, [], eng)
    assert qa_e5_bad["status"] == "failed" and any("missing_translatable_body" in b for b in qa_e5_bad["blockers"]), f"P1-12 EPDM 5 mm: {qa_e5_bad}"
    assert gqa.run_semantic_qa("禁止使用 EPDM 5 mm", m_e5, 'Do not use <x id="P1"/> 5 mm', "Do not use EPDM 5 mm", d_e5, [], eng)["status"] == "pass"
    assert gqa.run_semantic_qa("长度 5 mm", "长度 5 mm", "5 mm", "5 mm", {}, [], eng)["status"] == "failed"
    assert gqa.has_translatable_body("5毫米") is False and gqa.has_translatable_body("5 mm") is False
    assert gqa.run_semantic_qa("5 mm", "5 mm", "5 mm", "5 mm", {}, [], eng)["status"] == "pass"
    # Word 加粗 <5 mm、NBSP/NNBSP 负号、空样式壳/零宽 U+200B/填充符 U+3164、仅剩保护编码(+量词)
    f_wqa = t / "p1_09_12_word.docx"
    _make_simple_docx(f_wqa, (
        '<w:p><w:r><w:t>厚度 </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>&lt;5 mm</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>注意事项 </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>危险</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>温度 \u2212\u00a040 °C</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>温度 \u2212\u202f40 °C</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>禁止使用 EPDM</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>禁止使用 EPDM 5 mm</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>高压警告</w:t></w:r></w:p>'
    ))
    db_wqa = t / "wqa.sqlite"
    ad.extract_docx(f_wqa, db_wqa, ALL_PACKS, "en", {})
    bw = mf.next_batch(db_wqa, 10, None)
    assert any("&lt;5 mm" in u["src_masked"] for u in bw["units"])
    wbad_j = t / "wqa_bad.json"
    wbad_units = []
    for u in bw["units"]:
        sm = u["src_masked"]
        if "禁止使用" in sm and "5 mm" in sm: tm = '<x id="P1"/> 5 mm'
        elif "5 mm" in sm: tm = 'Thickness <r id="1">&gt;5 mm</r>'
        elif "危险" in sm: tm = '<r id="1">\u200b</r>'
        elif "高压警告" in sm: tm = "\u3164"
        elif "40 °C" in sm: tm = "Temperature 40 °C"
        elif "禁止使用" in sm: tm = '<x id="P1"/>'
        else: tm = ""
        wbad_units.append({"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": tm})
    wbad_j.write_text(json.dumps(_batch_payload(bw, wbad_units)), encoding="utf-8")
    assert mf.commit_batch(db_wqa, wbad_j)["failed"] == 7, "P1-09 & P1-12 (U+200B/U+3164/DNT+unit) must ALL 7 be blocked!"
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        # 纵深防御：即使强行注入 U+200B/U+3164 空壳或仅剩 EPDM / EPDM 5 mm 为 done，apply_docx 也绝不覆写原段落！
        conn_w = mf.open_db(db_wqa)
        conn_w.execute("UPDATE items SET status='done', tgt_masked='<r id=\"1\">\u200b</r>', tgt_text='<r id=\"1\">\u200b</r>' WHERE src_text LIKE '%危险%'")
        conn_w.execute("UPDATE items SET status='done', tgt_masked='\u3164', tgt_text='\u3164' WHERE src_text='高压警告'")
        conn_w.execute("UPDATE items SET status='done', tgt_masked='<x id=\"P1\"/>', tgt_text='EPDM' WHERE src_text='禁止使用 EPDM'")
        conn_w.execute("UPDATE items SET status='done', tgt_masked='<x id=\"P1\"/> 5 mm', tgt_text='EPDM 5 mm' WHERE src_text='禁止使用 EPDM 5 mm'")
        conn_w.execute("UPDATE items SET status='retry' WHERE src_text LIKE '%厚度%'")
        conn_w.commit(); conn_w.close()
        bw2 = mf.next_batch(db_wqa, 10, None)
        wgood_j = t / "wqa_good.json"
        wgood_j.write_text(json.dumps(_batch_payload(bw2, [
            {"item_id": bw2["units"][0]["item_id"], "attempt_no": bw2["units"][0]["attempt_no"], "tgt_masked": 'Thickness <r id="1">&lt;5 mm</r>'}
        ])), encoding="utf-8")
        assert mf.commit_batch(db_wqa, wgood_j)["failed"] == 0
        out_wqa = t / "wqa_out.docx"
        ap_wqa = ad.apply_docx(f_wqa, db_wqa, out_wqa)
        skip_reasons = {s["reason"] for s in ap_wqa["skipped"]}
        assert "empty_visible_translation" in skip_reasons and "missing_translatable_body" in skip_reasons and len(ap_wqa["skipped"]) == 4, f"P1-12 defense-in-depth skipped={ap_wqa['skipped']}"
        with zipfile.ZipFile(out_wqa, "r") as zf:
            dxml_w = zf.read("word/document.xml").decode("utf-8")
            assert "Thickness" in dxml_w and "&lt;5 mm" in dxml_w and "注意事项" in dxml_w and "危险" in dxml_w and "高压警告" in dxml_w and "禁止使用 EPDM" in dxml_w and "禁止使用 EPDM 5 mm" in dxml_w

    m_epdm, d_epdm = eng.mask_dnt("选用EPDM材料")
    assert "EPDM" in d_epdm.values()
    assert gqa.run_semantic_qa("选用EPDM材料", m_epdm, "Use NBR rubber", "Use NBR rubber", d_epdm, [], eng)["status"] == "failed"
    m_iso, d_iso = eng.mask_dnt("按ISO9227试验")
    assert "ISO9227" in d_iso.values()
    assert gqa.run_semantic_qa("按ISO9227试验", m_iso, f"NSS per {m_iso}", "NSS per ISO9227", d_iso, [], eng)["status"] == "failed"
    # 删除快照后 commit 必报错（不能静默跳过质检）
    conn_snap = mf.open_db(db_ab)
    conn_snap.execute("DELETE FROM job_meta WHERE key='glossary_snapshot_json'")
    conn_snap.commit(); conn_snap.close()
    empty_in = t / "empty_in.json"
    empty_in.write_text('{"units":[]}', encoding="utf-8")
    try:
        mf.commit_batch(db_ab, empty_in)
        raise AssertionError("P1-10 must reject commit when glossary_snapshot_json missing")
    except RuntimeError:
        pass

    # P1-11: 改词库后 attempt_no 绝不归零 + 迟到旧批次必被拒 + 新批次成功
    doc_ovr = t / "ovr.docx"
    _make_simple_docx(doc_ovr, "<w:p><w:r><w:t>发黑</w:t></w:r></w:p>")
    db_ovr = t / "ovr.sqlite"
    ad.extract_docx(doc_ovr, db_ovr, PACKS, "en", {"发黑": "Black Oxide"})
    bo_old = mf.next_batch(db_ovr, 10, None)
    assert bo_old["units"][0]["attempt_no"] == 1
    ad.extract_docx(doc_ovr, db_ovr, PACKS, "en", {"发黑": "Black"})
    conn_o = mf.open_db(db_ovr)
    row_o = conn_o.execute("SELECT status, tgt_text, attempt_no, active_batch_id FROM items").fetchone()
    conn_o.close()
    assert row_o["status"] == "pending" and row_o["tgt_text"] is None and int(row_o["attempt_no"]) == 1 and row_o["active_batch_id"] == ""
    bo_new = mf.next_batch(db_ovr, 10, None)
    assert bo_new["units"][0]["attempt_no"] == 2
    old_j = t / "ovr_old.json"
    old_j.write_text(json.dumps(_batch_payload(bo_old, [{"item_id": bo_old["units"][0]["item_id"], "attempt_no": 1, "tgt_masked": "Black Oxide"}])), encoding="utf-8")
    try:
        mf.commit_batch(db_ovr, old_j)
        raise AssertionError("P1-11 must reject old glossary_version batch")
    except RuntimeError:
        pass
    old_nogl = t / "ovr_old_nogl.json"
    old_nogl.write_text(json.dumps({"job_id": bo_old["job_id"], "source_sha256": bo_old["source_sha256"], "batch_id": bo_old["batch_id"],
                                    "units": [{"item_id": bo_old["units"][0]["item_id"], "attempt_no": 1, "tgt_masked": "Black Oxide"}]}), encoding="utf-8")
    assert mf.commit_batch(db_ovr, old_nogl)["committed"] == 0
    new_j = t / "ovr_new.json"
    new_j.write_text(json.dumps(_batch_payload(bo_new, [{"item_id": bo_new["units"][0]["item_id"], "attempt_no": 2, "tgt_masked": "Black"}])), encoding="utf-8")
    assert mf.commit_batch(db_ovr, new_j)["committed"] == 1

    # P1-11 (PDF 部分页重抽 R3): 2 页 PDF 改词库仅重抽第 1 页 -> next_batch 绝不派发第 2 页且 apply_pdf / export_html / render_beautify 零混入旧译名 Black
    if env["unlocked"]["L2_pdf_pymupdf"]:
        import pymupdf  # type: ignore
        f_p2 = t / "p1_11_two_pages.pdf"
        pdoc = pymupdf.open()
        pdoc.new_page(width=595, height=400).insert_textbox(pymupdf.Rect(50, 50, 500, 120), "Page one Blackening spec", fontsize=12)
        pdoc.new_page(width=595, height=400).insert_textbox(pymupdf.Rect(50, 50, 500, 120), "Page two Blackening check", fontsize=12)
        pdoc.save(str(f_p2)); pdoc.close()
        db_p2 = t / "p1_11_p2.sqlite"
        apdf.extract_pdf(f_p2, db_p2, PACKS, pages_spec="all", target_lang="en", extra_terms={"Blackening": "Black"})
        bp1 = mf.next_batch(db_p2, 20, None)
        p2_j = t / "p2_c1.json"
        p2_j.write_text(json.dumps(_batch_payload(bp1, [
            {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": u["src_masked"].replace("Blackening", "Black")}
            for u in bp1["units"]
        ])), encoding="utf-8")
        assert mf.commit_batch(db_p2, p2_j)["committed"] == 2
        apdf.extract_pdf(f_p2, db_p2, PACKS, pages_spec="1", target_lang="en", extra_terms={"Blackening": "Black Oxide"})
        conn_p2 = mf.open_db(db_p2)
        r_p2 = conn_p2.execute("SELECT status, tgt_text, attempt_no FROM items WHERE locator LIKE 'p002#%'").fetchone()
        conn_p2.close()
        assert r_p2["status"] == "stale" and r_p2["tgt_text"] is None and int(r_p2["attempt_no"]) == 1
        bp2 = mf.next_batch(db_p2, 20, None)
        assert len(bp2["units"]) == 1 and bp2["units"][0]["locator"].startswith("p001#") and bp2["units"][0]["attempt_no"] == 2
        p2_j2 = t / "p2_c2.json"
        p2_j2.write_text(json.dumps(_batch_payload(bp2, [
            {"item_id": bp2["units"][0]["item_id"], "attempt_no": bp2["units"][0]["attempt_no"], "tgt_masked": "Page one Black Oxide spec"}
        ])), encoding="utf-8")
        assert mf.commit_batch(db_p2, p2_j2)["committed"] == 1
        out_p2 = t / "p1_11_out.pdf"
        apdf.apply_pdf(f_p2, db_p2, out_p2)
        chk_p2 = pymupdf.open(str(out_p2))
        assert "Black Oxide" in chk_p2[0].get_text("text") and "Page two Black " not in chk_p2[1].get_text("text") and "Blackening" in chk_p2[1].get_text("text")
        chk_p2.close()
        bmeta, bitems = rb._load_from_sqlite(db_p2)
        assert len(bitems) == 1 and bitems[0]["locator"].startswith("p001#")
        bcov = rb._build_coverage_report(bmeta, bitems, [it["item_id"] for it in bitems])
        bhtml, _ = rb._build_html_doc(bmeta, rb._group_sections(bitems), "side-by-side", "slate", "P1-11 Partial", bcov)
        assert "Black Oxide" in bhtml and "Page two Black" not in bhtml and "p002#" not in bhtml

    # P1-12 & P1-14: 空译文拦截 + API 漏返绝不拿原文冒充 + export_html & Docling JSON (texts+table_cells) 不放行 failed 错译
    doc_api = t / "api_partial.docx"
    _make_simple_docx(doc_api, "<w:p><w:r><w:t>厚度 ≥5 mm</w:t></w:r></w:p><w:p><w:r><w:t>安全警示</w:t></w:r></w:p>")
    db_api = t / "api_partial.sqlite"
    ad.extract_docx(doc_api, db_api, PACKS, "en", {})

    class _PartialHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(ln).decode("utf-8"))
            payload = json.loads(req["messages"][1]["content"])
            first = payload["units"][0]
            resp = {"choices": [{"message": {"content": json.dumps({"units": [{"item_id": first["item_id"], "tgt_masked": "Thickness ≤5 mm"}]})}}]}
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers()
            self.wfile.write(raw)
        def log_message(self, *_args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _PartialHandler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        old_k = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test-placeholder-key"
        try:
            r_api = tapi.run_translation(db_api, batch_size=10, concurrency=1, max_retries=1, base_url=f"http://127.0.0.1:{srv.server_port}/v1", model="mock-ep", mock_translator=False)
        finally:
            if old_k is None: os.environ.pop("OPENAI_API_KEY", None)
            else: os.environ["OPENAI_API_KEY"] = old_k
    finally:
        srv.shutdown(); srv.server_close()
    assert r_api["funnel"]["translated_done"] == 0 and r_api["funnel"]["failed"] == 2, f"P1-12 partial/bad API must fail both items: {r_api}"
    bad_html = t / "p14_export.html"
    mf.export_html(db_api, bad_html)
    htxt = bad_html.read_text(encoding="utf-8")
    assert "Thickness ≤5 mm" not in htxt and "[QA FAILED]" in htxt, "P1-14: export_html leaked QA-failed text!"

    docling_j = t / "docling_p14.json"
    real_fail_qa = gqa.run_semantic_qa("厚度 ≥5 mm", "厚度 ≥5 mm", "Thickness ≤5 mm", "Thickness ≤5 mm", {}, [], eng)
    assert real_fail_qa["status"] == "failed"
    docling_j.write_text(json.dumps({
        "texts": [
            {"label": "Body", "text": "前下控制臂总成", "tgt_text": "Front Lower Control Arm Assembly", "qa": {"status": "pass", "blockers": [], "warnings": []}},
            {"label": "Body", "text": "厚度 ≥5 mm", "tgt_text": "Thickness ≤5 mm", "qa": real_fail_qa},
            {"label": "Body", "text": "未验证原文", "tgt_text": "UNVERIFIED_CANDIDATE_MUST_NOT_LEAK"},
        ],
        "tables": [{"data": {"table_cells": [
            {"text": "锁紧螺母", "tgt_text": "Lock Nut", "status": "done"},
            {"text": "厚度 ≥5 mm", "tgt_text": "Thickness ≤5 mm", "qa": real_fail_qa},
        ]}}],
    }, ensure_ascii=False), encoding="utf-8")
    dmeta, ditems = rb._load_from_docling_json(docling_j, "en")
    dcov = rb._build_coverage_report(dmeta, ditems, [it["item_id"] for it in ditems])
    dhtml, _ = rb._build_html_doc(dmeta, rb._group_sections(ditems), "side-by-side", "slate", "Docling P1-14", dcov)
    assert dcov["failed_count"] == 2 and dcov["translated_rendered"] == 2 and dcov["untranslated_fallback_rendered"] == 1 and dcov["missing_count"] == 0
    assert "Thickness ≤5 mm" not in dhtml and "UNVERIFIED_CANDIDATE_MUST_NOT_LEAK" not in dhtml and dhtml.count("[QA FAILED]") == 2

    # P1-R01: INDIRECT 动态工作簿仍保持常规文字 translatable=1，apply_xlsx 拒写，export_bilingual_xlsx 输出真译文
    f_ind = t / "p1_r01_indirect.xlsx"
    with zipfile.ZipFile(f_ind, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/></Types>')
        zf.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>零件名称</t></is></c><c r="B1"><f>INDIRECT("A1")</f><v>零件名称</v></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>锁紧螺母</t></is></c></row></sheetData></worksheet>')
    db_ind = t / "p1_r01.sqlite"
    st_ind = ax.extract_xlsx(f_ind, db_ind, PACKS, "en", {})
    assert st_ind["unsafe_dynamic_formulas"] is True and st_ind["translatable"] == 2
    tapi.run_translation(db_ind, batch_size=10, concurrency=1, mock_translator=True)
    if env["unlocked"]["L2_ooxml_lxml_inplace"]:
        try:
            ax.apply_xlsx(f_ind, db_ind, t / "ind_refuse.xlsx")
            raise AssertionError("P1-R01 apply_xlsx must refuse INDIRECT workbook")
        except RuntimeError:
            pass
    if env["python_libs"].get("openpyxl"):
        import openpyxl  # type: ignore
        bi_ind = t / "ind_bilingual.xlsx"
        ax.export_bilingual_xlsx(f_ind, db_ind, bi_ind)
        wb_ind = openpyxl.load_workbook(bi_ind)
        tgt_vals = [row[4] for row in wb_ind["双语对照"].iter_rows(min_row=2, values_only=True)]
        assert any("Lock Nut" in str(v) for v in tgt_vals), f"P1-R01 bilingual xlsx missing real translation: {tgt_vals}"

    # P1-R02: translate_api --no-recover-running 绝不抢走 Agent 正在执行的 running 任务
    doc_r02 = t / "p1_r02.docx"
    _make_simple_docx(doc_r02, "<w:p><w:r><w:t>止动垫圈</w:t></w:r></w:p><w:p><w:r><w:t>锁紧螺母</w:t></w:r></w:p><w:p><w:r><w:t>橡胶衬套</w:t></w:r></w:p>")
    db_r02 = t / "p1_r02.sqlite"
    ad.extract_docx(doc_r02, db_r02, PACKS, "en", {})
    b_ag = mf.next_batch(db_r02, 1, None)
    r_nr = tapi.run_translation(db_r02, batch_size=10, concurrency=2, mock_translator=True, recover_running=False)
    assert r_nr["recovered_running"] == 0 and r_nr["remaining_running"] == 1 and r_nr["running_untouched"] == 1
    assert r_nr["funnel"]["translated_done"] == 2
    ag_j = t / "ag_commit.json"
    ag_j.write_text(json.dumps(_batch_payload(b_ag, [
        {"item_id": b_ag["units"][0]["item_id"], "attempt_no": b_ag["units"][0]["attempt_no"], "tgt_masked": "Lock washer"}
    ])), encoding="utf-8")
    assert mf.commit_batch(db_r02, ag_j)["committed"] == 1
    conn_r02 = mf.open_db(db_r02)
    assert conn_r02.execute("SELECT tgt_text FROM items WHERE item_id=?", (b_ag["units"][0]["item_id"],)).fetchone()["tgt_text"] == "Lock washer"
    conn_r02.close()

    # P1-R04: max_retries=2 面对永久失败接口连续重启 3 次，累计派发严格为 3 次（3 + 0 + 0）
    doc_r04 = t / "p1_r04.docx"
    _make_simple_docx(doc_r04, "<w:p><w:r><w:t>厚度 ≥5 mm</w:t></w:r></w:p>")
    db_r04 = t / "p1_r04.sqlite"
    ad.extract_docx(doc_r04, db_r04, PACKS, "en", {})
    r04_hits = [0]

    class _AlwaysBadHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            r04_hits[0] += 1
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

    srv_r04 = HTTPServer(("127.0.0.1", 0), _AlwaysBadHandler)
    threading.Thread(target=srv_r04.serve_forever, daemon=True).start()
    try:
        old_k = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "test-placeholder-key"
        try:
            r04_1 = tapi.run_translation(db_r04, batch_size=10, concurrency=1, max_retries=2, base_url=f"http://127.0.0.1:{srv_r04.server_port}/v1", model="mock-ep", mock_translator=False)
            r04_2 = tapi.run_translation(db_r04, batch_size=10, concurrency=1, max_retries=2, base_url=f"http://127.0.0.1:{srv_r04.server_port}/v1", model="mock-ep", mock_translator=False)
            r04_3 = tapi.run_translation(db_r04, batch_size=10, concurrency=1, max_retries=2, base_url=f"http://127.0.0.1:{srv_r04.server_port}/v1", model="mock-ep", mock_translator=False)
        finally:
            if old_k is None: os.environ.pop("OPENAI_API_KEY", None)
            else: os.environ["OPENAI_API_KEY"] = old_k
    finally:
        srv_r04.shutdown(); srv_r04.server_close()
    assert r04_1["units_dispatched"] == 3 and r04_2["units_dispatched"] == 0 and r04_3["units_dispatched"] == 0 and r04_hits[0] == 3, \
        f"P1-R04 retry cap breached across restarts: hits={r04_hits[0]} r1={r04_1['units_dispatched']} r2={r04_2['units_dispatched']} r3={r04_3['units_dispatched']}"

    # P1-R03: Chrome / Typst 退出码=1 绝不能把已有旧 PDF/PNG 误报成功，且原旧文件字节保持不变
    stale_pdf, stale_png, dummy_html = t / "stale.pdf", t / "stale.png", t / "dummy.html"
    stale_pdf.write_bytes(b"%PDF-STALE-SENTINEL")
    stale_png.write_bytes(b"PNG-STALE-SENTINEL")
    dummy_html.write_text("<html><body>test</body></html>", encoding="utf-8")

    def _fake_fail_run(cmd, *_a, **_kw):
        # 即使失败进程向临时目标写了残片再以 exit 1 退出，也必须拒绝替换！
        for arg in cmd:
            if isinstance(arg, str) and (arg.startswith("--print-to-pdf=") or arg.startswith("--screenshot=")):
                Path(arg.split("=", 1)[1]).write_bytes(b"CORRUPT_PARTIAL")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="simulated crash")

    orig_rb_run, orig_ai_run, orig_find_chrome = rb.subprocess.run, ai.subprocess.run, pr.find_chrome
    rb.subprocess.run = _fake_fail_run  # type: ignore[assignment]
    ai.subprocess.run = _fake_fail_run  # type: ignore[assignment]
    pr.find_chrome = lambda: "/fake/chrome"  # type: ignore[assignment]
    try:
        assert ai._chrome_screenshot(dummy_html, stale_png, 800, 600) is False
        assert stale_png.read_bytes() == b"PNG-STALE-SENTINEL"
        assert rb._render_via_chrome(dummy_html, stale_pdf, stale_png, "side-by-side") == (False, False)
        assert stale_pdf.read_bytes() == b"%PDF-STALE-SENTINEL" and stale_png.read_bytes() == b"PNG-STALE-SENTINEL"
        t_ok, tp_ok, _ = rb._render_via_typst("/fake/typst", {"title": "t", "theme": "slate", "layout": "side-by-side", "meta_short": "", "meta_line": "", "coverage_line": "", "sections": []}, stale_pdf, stale_png)
        assert (t_ok, tp_ok) == (False, False) and stale_pdf.read_bytes() == b"%PDF-STALE-SENTINEL"
        try:
            rb.render_beautify(stale_pdf, input_path=docling_j, engine="chrome", preview_png=stale_png)
            raise AssertionError("P1-R03 render_beautify must raise RuntimeError when Chrome exits non-zero")
        except RuntimeError:
            pass
        assert stale_pdf.read_bytes() == b"%PDF-STALE-SENTINEL" and stale_png.read_bytes() == b"PNG-STALE-SENTINEL"
    finally:
        rb.subprocess.run, ai.subprocess.run, pr.find_chrome = orig_rb_run, orig_ai_run, orig_find_chrome

    # P1-13: 160 条连续重复 + 第 161 条不同，默认 batch=20 concurrency=4 必须 161/161 全部完成
    db_161 = t / "cache161.sqlite"
    conn161 = mf.open_db(db_161, init=True)
    mf.set_meta(conn161, {"source_file": "dup161.txt", "source_sha256": "h161", "target_lang": "en", "glossary_version": eng.version_tag})
    mf.store_glossary_snapshot(conn161, PACKS, {})
    ts = mf.now_iso()
    k_dup = mf.make_cache_key("锁紧螺母", "en", "col", "col", eng.version_tag)
    k_last = mf.make_cache_key("橡胶衬套", "en", "col", "col", eng.version_tag)
    rows_161 = [
        (f"d{i:03d}", "dup161.txt", "h161", f"L{i}", "col", "col", "锁紧螺母", "锁紧螺母", "{}", "[]", 1, "", k_dup, "pending", 0, ts)
        for i in range(1, 161)
    ] + [("d161", "dup161.txt", "h161", "L161", "col", "col", "橡胶衬套", "橡胶衬套", "{}", "[]", 1, "", k_last, "pending", 0, ts)]
    conn161.executemany(
        "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
        "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,status,attempt_no,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows_161,
    )
    conn161.commit(); conn161.close()
    r161 = tapi.run_translation(db_161, batch_size=20, concurrency=4, mock_translator=True)
    assert r161["funnel"]["translated_done"] == 161 and r161["funnel"]["pending_or_running"] == 0, f"P1-13 premature exit: {r161}"


def run_all() -> None:
    with tempfile.TemporaryDirectory(prefix="idt_reg_") as td:
        t = Path(td)
        env = pr.probe_env()

        # 1. E01 + E02: inlineStr 全抽取 + 同词多义列独立 cache_key 不串翻
        f1 = t / "e01_e02.xlsx"
        _make_e01_e02_inline(f1)
        db1 = t / "job1.sqlite"
        st1 = ax.extract_xlsx(f1, db1, PACKS, "en", {})
        assert st1["extracted"] == 10, f"E01 expected 10 cells, got {st1}"
        conn = mf.open_db(db1)
        rows = {r["locator"]: dict(r) for r in conn.execute("SELECT * FROM items").fetchall()}
        conn.close()
        assert rows["明细!A2"]["translatable"] == 0
        assert rows["明细!B2"]["cache_key"] != rows["明细!C2"]["cache_key"]
        assert rows["明细!D2"]["cache_key"] != rows["明细!E2"]["cache_key"]
        b_e01 = mf.next_batch(db1, 20, None)
        e01_map = {"明细!B2": "Sleeve", "明细!C2": "Set", "明细!D2": "Black Oxide", "明细!E2": "Black"}
        e01_out = t / "e01_out.json"
        e01_out.write_text(json.dumps(_batch_payload(b_e01, [
            {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": e01_map[u["locator"]]}
            for u in b_e01["units"] if u["locator"] in e01_map
        ])), encoding="utf-8")
        assert mf.commit_batch(db1, e01_out)["committed"] == 4
        if env["unlocked"]["L2_ooxml_lxml_inplace"]:
            out_e01 = t / "e01_applied.xlsx"
            ax.apply_xlsx(f1, db1, out_e01)
            with zipfile.ZipFile(out_e01, "r") as zf:
                ws = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
                got = {c.attrib["r"]: "".join(el.text or "" for el in c.iter() if el.tag.split("}")[-1] == "t")
                       for c in ws.iter() if c.tag.split("}")[-1] == "c"}
                assert got["B2"] == "Sleeve" and got["C2"] == "Set" and got["D2"] == "Black Oxide" and got["E2"] == "Black"

        # 2. E03 + E04 + L01/L02/L03 + Q01 + apply_xlsx + export_html
        f2 = t / "e03_e04.xlsx"
        _make_e03_e04_formula_dispimg(f2)
        db2 = t / "job2.sqlite"
        st2 = ax.extract_xlsx(f2, db2, PACKS, "en", {})
        assert st2["preserved_formula_dep"] == 2
        assert st2["dispimg_ownership"] == {"质检!E2": "media/image1.png", "质检!E3": "media/image2.png"}
        b1 = mf.next_batch(db2, 10, None)
        c2_unit = next(u for u in b1["units"] if u["locator"] == "质检!C2")
        bad_out = t / "bad_out.json"
        bad_out.write_text(json.dumps(_batch_payload(b1, [
            {"item_id": c2_unit["item_id"], "attempt_no": c2_unit["attempt_no"],
             "tgt_masked": 'Front Lower Control Arm Assembly (<x id="P1"/>), 720h NSS (<x id="P2"/>)'}
        ])), encoding="utf-8")
        assert mf.commit_batch(db2, bad_out)["failed"] == 1
        conn2 = mf.open_db(db2)
        conn2.execute("UPDATE items SET status='retry' WHERE item_id=?", (c2_unit["item_id"],))
        conn2.commit(); conn2.close()
        b2 = mf.next_batch(db2, 10, None)
        c2_retry = next(u for u in b2["units"] if u["locator"] == "质检!C2")
        assert c2_retry["attempt_no"] == 2
        good_out = t / "good_out.json"
        good_out.write_text(json.dumps(_batch_payload(b2, [
            {"item_id": c2_retry["item_id"], "attempt_no": 1, "tgt_masked": "STALE_ATTEMPT"},
            {"item_id": c2_retry["item_id"], "attempt_no": 2,
             "tgt_masked": 'Front Lower Control Arm Assembly (<x id="P1"/>), Salt Spray Test 720h (per <x id="P2"/>)'},
            {"item_id": c2_retry["item_id"], "attempt_no": 2, "tgt_masked": "DUP_ATTEMPT"},
        ])), encoding="utf-8")
        res_good = mf.commit_batch(db2, good_out)
        assert res_good["committed"] == 1 and res_good["ignored_stale_or_dup"] == 2 and res_good["failed"] == 0
        html_out = t / "bilingual.html"
        mf.export_html(db2, html_out, mode="side-by-side")
        assert html_out.exists() and "Front Lower Control Arm Assembly" in html_out.read_text(encoding="utf-8")

        if env["unlocked"]["L2_ooxml_lxml_inplace"]:
            out_xlsx = t / "e03_e04_translated.xlsx"
            ap_res = ax.apply_xlsx(f2, db2, out_xlsx)
            assert ap_res["cells_applied"] == 1 and ap_res["dispimg_verified"] == 2 and ap_res["formulas_verified"] == 3
            with zipfile.ZipFile(out_xlsx, "r") as zf:
                sst = ax._read_shared_strings(zf)
                ws = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
                cells = {c.attrib["r"]: sst[int(v)] for c in ws.iter() if c.tag.split("}")[-1] == "c" and c.attrib.get("t") == "s"
                         for v in [next((ch.text for ch in c if ch.tag.split("}")[-1] == "v"), None)] if v and v.isdigit()}
                assert cells["A2"] == "合格" and cells["B2"] == "合格" and "Front Lower Control Arm Assembly" in cells["C2"]

        # 3. L03 + V01 + funnel
        ax.extract_xlsx(f2, db2, PACKS, "en", {"前下控制臂": "Custom Front LCA"})
        conn3 = mf.open_db(db2)
        assert conn3.execute("SELECT status FROM items WHERE locator='质检!C2'").fetchone()["status"] == "pending"
        conn3.close()
        conn4 = sqlite3.connect(str(db2))
        conn4.execute("UPDATE job_meta SET value='99' WHERE key='manifest_schema_version'")
        conn4.commit(); conn4.close()
        try:
            mf.open_db(db2)
            raise AssertionError("V01 must reject higher manifest_schema_version")
        except RuntimeError:
            pass
        funnel = mf.status_funnel(db1)["funnel"]
        assert funnel["total_items"] == 10 and funnel["preserved_unmodified"] == 1 and funnel["should_translate"] == 9

        # 4. Codex P0-01 + P1-01..P1-14 对抗回归
        _test_codex_adversarial(t, env)

        # 5. 德英混排 PDF 回归：裸 <= / < / & 与 <x/> 共存、德语小数逗号（0,15 / ±0,5）与 ZFN/ZF-Norm/IEC 标准号保护
        eng_de = gqa.GlossaryEngine(PACKS)
        src_de = "Anforderung nach ZFN 13001-2 (ZF-Norm 5032 / IEC 60529): EPDM Dichtmanschette Q&T, Spiel <= 0,15 mm, Drehmoment 85 ±0,5 N·m, Temp -40,5 °C bis +120,5 °C."
        m_de, d_de = eng_de.mask_dnt(src_de)
        assert {"ZFN 13001-2", "ZF-Norm 5032", "IEC 60529", "EPDM"}.issubset(set(d_de.values())), f"Missing DNT values: {d_de}"
        p_inv = {v: k for k, v in d_de.items()}
        tgt_de_masked = (
            f'按 <x id="{p_inv["ZFN 13001-2"]}"/>（<x id="{p_inv["ZF-Norm 5032"]}"/> / <x id="{p_inv["IEC 60529"]}"/>）要求：'
            f'<x id="{p_inv["EPDM"]}"/> 调质 Q&T 防尘套，间隙 <= 0.15 mm，扭矩 85 ±0.5 N·m，温度 -40.5 °C 至 +120.5 °C。'
        )
        tgt_de_restored = eng_de.restore_dnt(tgt_de_masked, d_de)
        qa_ok = gqa.run_semantic_qa(src_de, m_de, tgt_de_masked, tgt_de_restored, d_de, [], eng_de, target_lang="zh")
        assert qa_ok["status"] == "pass", f"Expected DE/EN QA pass, got {qa_ok}"
        # 反例：比较符翻转（<= -> >=）与残缺 <x 仍必须硬阻断
        qa_flip = gqa.run_semantic_qa(
            src_de, m_de, tgt_de_masked.replace("<= 0.15", ">= 0.15"),
            tgt_de_restored.replace("<= 0.15", ">= 0.15"), d_de, [], eng_de, target_lang="zh",
        )
        assert qa_flip["status"] == "failed", f"Expected comparator flip blocked, got {qa_flip}"
        qa_bad_x = gqa.run_semantic_qa(
            src_de, m_de, tgt_de_masked.replace(f'<x id="{p_inv["EPDM"]}"/>', f'<x id="{p_inv["EPDM"]}">'),
            tgt_de_restored, d_de, [], eng_de, target_lang="zh",
        )
        assert qa_bad_x["status"] == "failed", f"Expected broken <x> blocked, got {qa_bad_x}"

        # 6. v1.2.0 标配图文双语重排版（无损裁图分类型护边缘 + 密集数值表原图保真 + 缺图/QA 拦截 + 真实 Chrome PDF）
        _test_bilingual_illustrated_default(t, env)

        # 7. v1.3.0 扫描件原版式保护模式 + 选型对比预览板回归（零重叠、防贴膏药底色采样、QA 拦截、spread 对开与对比拼板）
        _test_preserve_layout_and_preview(t, env)

    print("✓ ALL regression tests passed (E01-E04/Q01-Q03/L01-L03/V01 + Codex R1/R2/R3 + DE-XML/Decimal/ZF-STD + v1.2/v1.3 dual modes)")


def _test_bilingual_illustrated_default(t: Path, env: dict) -> None:
    bt = t / "bilingual_default"
    bt.mkdir(parents=True, exist_ok=True)
    assets_manifest = bt / "assets" / "assets_manifest.json"
    if env["python_libs"].get("PIL"):
        from PIL import Image, ImageDraw  # type: ignore

        src_img = bt / "synthetic_spec_page.png"
        im = Image.new("RGB", (900, 760), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        # 区域 1: 工程示意图 (y=20..240)，底边贴着模拟细小尺寸数字
        dr.rectangle([(60, 40), (420, 210)], outline=(15, 23, 42), width=3)
        dr.ellipse([(150, 75), (330, 175)], outline=(29, 78, 216), width=3)
        dr.line([(60, 125), (420, 125)], fill=(100, 116, 139), width=1)
        dr.rectangle([(210, 224), (242, 231)], fill=(15, 23, 42))
        # 区域 2: 密集数值表 (y=260..520)，顶部和底部都有模拟数值小块
        dr.rectangle([(60, 280), (840, 495)], outline=(15, 23, 42), width=2)
        for ry in (325, 368, 411, 454):
            dr.line([(60, ry), (840, ry)], fill=(148, 163, 184), width=1)
        for cx in (220, 380, 540, 690):
            dr.line([(cx, 280), (cx, 495)], fill=(148, 163, 184), width=1)
        dr.rectangle([(80, 504), (112, 511)], fill=(15, 23, 42))
        # 区域 3: 小标识图标 (y=550..720)，底部故意放模拟被截半截的邻行残字
        dr.polygon([(200, 570), (145, 665), (255, 665)], outline=(0, 0, 0), fill=(255, 255, 255))
        dr.ellipse([(186, 610), (214, 650)], fill=(0, 0, 0))
        dr.rectangle([(155, 715), (178, 718)], fill=(0, 0, 0))
        im.save(src_img)

        crop_res = cv.crop_visual_regions(
            src_img,
            [
                {"id": "fig_arm", "kind": "drawing", "page": 1, "bbox": [50, 25, 440, 238], "units": "px",
                 "caption_src": "Fig. 1 Control Arm Section", "caption_tgt": "图 1 控制臂剖面示意图"},
                {"id": "tbl_torque", "kind": "dense_table", "page": 1, "bbox": [50, 270, 850, 518], "units": "px",
                 "caption_src": "Table 1 Torque Matrix", "caption_tgt": "表 1 扭矩与公差数值矩阵"},
                {"id": "mark_owl", "kind": "logo", "page": 1, "bbox": [125, 555, 275, 719], "units": "px"},
            ],
            bt / "assets",
            pad=6,
            trim_edge_noise=True,
        )
        assert crop_res["count"] == 3
        man = json.loads(assets_manifest.read_text(encoding="utf-8"))
        assert man["assets"]["fig_arm"]["trim_edge_noise"] is False and man["assets"]["fig_arm"]["dpi"] >= 300
        assert man["assets"]["tbl_torque"]["trim_edge_noise"] is False and man["assets"]["tbl_torque"]["dpi"] >= 300
        assert man["assets"]["mark_owl"]["trim_edge_noise"] is True
        # 验证 dense_table 保留了底部贴边数值，而 logo 清掉了底部邻行残字
        assert man["assets"]["tbl_torque"]["height"] >= 245, f"dense_table edge trimmed: {man['assets']['tbl_torque']}"
        assert man["assets"]["mark_owl"]["height"] < 125, f"logo stray edge text not cleaned: {man['assets']['mark_owl']}"
    else:
        tiny_png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR4nGNgGAWjAAAABQABfM1w7wAAAABJRU5ErkJggg=="
        assets_manifest.parent.mkdir(parents=True, exist_ok=True)
        assets_manifest.write_text(json.dumps({"source": "demo.png", "count": 3, "assets": {
            "fig_arm": {"id": "fig_arm", "kind": "drawing", "data_uri": tiny_png},
            "tbl_torque": {"id": "tbl_torque", "kind": "dense_table", "data_uri": tiny_png},
            "mark_owl": {"id": "mark_owl", "kind": "logo", "data_uri": tiny_png},
        }}), encoding="utf-8")

    doc_json = bt / "bilingual_doc.json"
    doc_json.write_text(json.dumps({
        "schema": "bilingual_document_v1",
        "title_tgt": "底盘控制臂装配技术规范（中英双语版）",
        "title_src": "Chassis Control Arm Assembly Technical Specification",
        "subtitle": "DEMO-SPEC-120 Rev.A",
        "source_file": "synthetic_spec_page.png",
        "source_lang": "en",
        "target_lang": "zh",
        "blocks": [
            {"type": "heading", "level": 1, "src": "1. Scope & General", "tgt": "1. 适用范围与总则"},
            {"type": "paragraph", "src": "This specification defines torque and marking rules for control arm assemblies.",
             "tgt": "本规范规定了控制臂总成的拧紧扭矩与永久标识要求。"},
            {"type": "callout", "tone": "warn", "title_tgt": "关键安全提示", "title_src": "Safety Notice",
             "src": "Do not reuse prevailing torque lock nuts after disassembly.", "tgt": "拆卸后严禁重复使用防松锁紧螺母。"},
            {"type": "heading", "level": 1, "src": "2. Engineering Drawing", "tgt": "2. 工程示意图"},
            {"type": "drawing", "asset_id": "fig_arm", "caption_src": "Fig. 1 Control Arm Section", "caption_tgt": "图 1 控制臂剖面示意图",
             "callouts": [{"label": "A", "src": "Rubber Bushing", "tgt": "橡胶衬套"}, {"label": "B", "src": "Ball Stud", "tgt": "球头销"}]},
            {"type": "heading", "level": 1, "src": "3. Torque & Tolerance Matrix", "tgt": "3. 扭矩与公差数值表"},
            {"type": "dense_table", "asset_id": "tbl_torque", "caption_src": "Table 1 Torque Matrix", "caption_tgt": "表 1 扭矩与公差数值矩阵",
             "headers_guide": [{"col": "Col 1", "src": "Fastener Size", "tgt": "紧固件规格"}, {"col": "Col 2", "src": "Tightening Torque", "tgt": "拧紧扭矩", "unit": "N·m"}],
             "notes": [{"src": "All tests at 23 ±2 °C.", "tgt": "全部测试均在 23 ±2 °C 条件下进行。"}]},
            {"type": "table", "caption_tgt": "表 2 标识与打标要求", "caption_src": "Table 2 Marking Requirements",
             "headers": [{"src": "Mark", "tgt": "原件标识"}, {"src": "Requirement", "tgt": "打标要求"}],
             "rows": [[{"asset_id": "mark_owl"}, {"src": "Laser mark depth >= 0.08 mm", "tgt": "激光打标深度 >= 0.08 mm", "highlight": True}]]},
            {"type": "table", "caption_tgt": "表 3 故意纯数字表测试告警",
             "headers": ["A", "B", "C", "D"],
             "rows": [["10.5", "20.0", "85 ±5", "120"], ["11.2", "21.5", "90 ±5", "125"], ["12.0", "22.0", "95 ±5", "130"]]},
            {"type": "paragraph", "src": "Unverified clause", "tgt": "BAD_UNSAFE_TEXT", "status": "failed"},
        ],
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1) HTML + QA/密集表告警验证 + side-by-side 布局验证
    res_sbs = rbd.render_bilingual_document(doc_json, bt / "out_sbs.html", assets_path=assets_manifest, layout="side-by-side")
    sbs_html = Path(res_sbs["html"]).read_text(encoding="utf-8")
    assert "toc-box" in sbs_html and "原表无损裁图" in sbs_html and "cell-img" in sbs_html
    assert "[QA FAILED] Unverified clause" in sbs_html and "BAD_UNSAFE_TEXT" not in sbs_html
    assert res_sbs["coverage"]["embedded_visuals"] == 3 and res_sbs["coverage"]["dense_table_crops"] == 1
    assert res_sbs["coverage"]["failed_count"] == 1 and len(res_sbs["coverage"]["dense_table_warnings"]) == 1

    # 2) 真实 Chrome PDF + 2x PNG 预览验证
    if env["unlocked"]["L1_browser_beautify"]:
        pdf_out = bt / "out_stacked.pdf"
        res_pdf = rbd.render_bilingual_document(doc_json, pdf_out, assets_path=assets_manifest, layout="stacked", theme="industrial-red")
        assert pdf_out.is_file() and pdf_out.read_bytes()[:5] == b"%PDF-"
        assert res_pdf["preview_png"] and Path(res_pdf["preview_png"]).stat().st_size > 1000

    # 3) 安全门禁：禁止覆写输入 JSON 与禁止缺图
    try:
        rbd.render_bilingual_document(doc_json, doc_json, assets_path=assets_manifest)
        raise AssertionError("render_bilingual_document must reject overwriting input --doc")
    except RuntimeError:
        pass
    bad_doc = bt / "bad_missing.json"
    bad_doc.write_text(json.dumps({"blocks": [{"type": "drawing", "asset_id": "nonexistent"}]}), encoding="utf-8")
    try:
        rbd.render_bilingual_document(bad_doc, bt / "bad.html", assets_path=assets_manifest)
        raise AssertionError("render_bilingual_document must reject missing asset_id")
    except RuntimeError:
        pass


def _test_preserve_layout_and_preview(t: Path, env: dict) -> None:
    pt = t / "preserve_v13"
    pt.mkdir(parents=True, exist_ok=True)
    src_img = pt / "scan_demo.png"
    if env["python_libs"].get("PIL"):
        from PIL import Image, ImageDraw  # type: ignore
        im = Image.new("RGB", (800, 1000), (246, 246, 244))
        dr = ImageDraw.Draw(im)
        # 干净浅灰底正文区 + 杂乱条纹区（测试防贴膏药退避） + 保护数值表区
        dr.rectangle([(40, 40), (760, 120)], fill=(246, 246, 244))
        for xx in range(40, 760, 6):
            dr.line([(xx, 200), (xx, 300)], fill=(20, 20, 20) if (xx // 6) % 2 == 0 else (240, 240, 240), width=3)
        # 浅灰带黑框的表头单元格（y=440..490）+ 底下受保护数值数据行（y=495..865）
        dr.rectangle([(40, 440), (760, 490)], outline=(15, 23, 42), width=2, fill=(241, 245, 249))
        dr.text((80, 458), "Torque Header (N m)", fill=(15, 23, 42))
        dr.rectangle([(40, 495), (760, 865)], outline=(15, 23, 42), width=3, fill=(255, 255, 255))
        im.save(src_img)
    else:
        import base64 as _b64
        src_img.write_bytes(_b64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR4nGNgGAWjAAAABQABfM1w7wAAAABJRU5ErkJggg=="))

    spec_p = pt / "preserve_spec.json"
    spec_p.write_text(json.dumps({
        "schema": "preserve_layout_v1", "title": "扫描规范原版式保护测试", "source_lang": "de", "target_lang": "zh",
        "pages": [{
            "page": 1,
            "text_regions": [
                {"id": "clean_h", "bbox": [50, 45, 920, 115], "src": "1. Scope", "tgt": "1. 适用范围", "role": "heading"},
                {"id": "tbl_hdr", "bbox": [52, 442, 948, 488], "src": "Torque Header", "tgt": "拧紧扭矩表头", "role": "table_header"},
                {"id": "noisy_p", "bbox": [60, 210, 900, 290], "src": "Noisy stripe text", "tgt": "杂乱底纹上的字"},
                {"id": "overlap_tbl", "bbox": [100, 540, 400, 620], "src": "Inside Table", "tgt": "误覆盖表格"},
                {"id": "failed_p", "bbox": [50, 130, 900, 180], "src": "Unsafe item", "tgt": "BAD_TRANSLATION", "status": "failed"},
            ],
            "protected_regions": [{
                "id": "tbl1", "kind": "dense_table", "bbox": [45, 495, 955, 865], "label": "表 1",
                "caption_tgt": "表 1 扭矩数值矩阵", "headers_guide": [{"col": "Col 1", "src": "Torque", "tgt": "拧紧扭矩", "unit": "N·m"}],
            }],
        }],
    }, ensure_ascii=False), encoding="utf-8")

    res_html = rpl.render_preserve_layout(src_img, spec_p, pt / "out_pres.html", mode="inline-footer")
    cov = res_html["coverage"]
    html_txt = Path(res_html["html"]).read_text(encoding="utf-8")
    assert cov["protected_regions_verified"] == 1 and cov["protected_overlaps"] == 0 and cov["failed_count"] == 1
    assert "避让保护区外置" in html_txt and "[QA FAILED] Unsafe item" in html_txt and "BAD_TRANSLATION" not in html_txt
    if env["python_libs"].get("PIL"):
        assert cov["inplace_applied"] == 2 and cov["fallback_to_notes"] == 3 and "防贴膏药外置" in html_txt
        assert "rgb(246, 246, 244)" in html_txt and "rgb(241, 245, 249)" in html_txt and "role-table_header" in html_txt

    # spread 对开模式 + 禁止覆写输入
    res_sp = rpl.render_preserve_layout(src_img, spec_p, pt / "out_spread.html", mode="spread")
    assert "spread-grid" in Path(res_sp["html"]).read_text(encoding="utf-8")
    try:
        rpl.render_preserve_layout(src_img, spec_p, src_img)
        raise AssertionError("render_preserve_layout must reject overwriting source")
    except RuntimeError:
        pass

    # Chrome PDF + 对比拼板测试
    if env["unlocked"]["L1_browser_beautify"]:
        res_pdf = rpl.render_preserve_layout(src_img, spec_p, pt / "out_pres.pdf", mode="inline-footer")
        assert Path(res_pdf["pdf"]).read_bytes()[:5] == b"%PDF-" and res_pdf["preview_png"]
        board = gmp.build_comparison_board(
            [
                {"badge": "原件", "name": "扫描原件", "image": str(src_img), "best_for": "参考", "pros": ["原图"]},
                {"badge": "模式 1", "name": "原版式保护", "image": res_pdf["preview_png"], "best_for": "保原貌", "pros": ["零改表"]},
            ],
            pt / "cmp.html", pt / "cmp.png",
        )
        assert Path(board["html"]).is_file() and board["png"] and Path(board["png"]).stat().st_size > 1000
    # 内置预览案例文件存在校验
    assert (SKILL_DIR / "examples" / "mode_comparison_preview.png").is_file()
    assert (SKILL_DIR / "examples" / "mode_comparison_preview.html").is_file()


if __name__ == "__main__":
    run_all()
