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
import adapter_pdf_rotated as aprot  # noqa: E402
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


def _assert_raises(exc_type, fn, msg: str = ""):
    raised = False
    try:
        fn()
    except exc_type as exc:
        raised = True
        return exc
    assert raised, msg or f"Expected {exc_type.__name__} to be raised"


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
        _assert_raises(RuntimeError, lambda d=bad_dst: mf.assert_safe_output_path(f_orig, d), "P0-01 must reject samefile / symlink")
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
        _assert_raises(RuntimeError, lambda b=bad_nb: mf.next_batch(db_p0, 1, b), f"P0-01 next_batch must reject protected out={bad_nb}")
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
            _assert_raises(RuntimeError, fn, "P0-01 after chdir must reject overwriting source")
        # 模拟旧库残留相对路径 source_file='spec.xlsx'（即使当前目录恰有同名诱饵文件且原件已改导致 SHA 变化，也必须拒写）
        (cd_b / "spec.xlsx").write_bytes(b"decoy-same-name")
        conn_rel = mf.open_db(rel_db)
        mf.set_meta(conn_rel, {"source_file": "spec.xlsx", "source_sha256": "0" * 64})
        conn_rel.close()
        for fn in (lambda: mf.next_batch(rel_db, 1, rel_src), lambda: mf.export_html(rel_db, rel_src)):
            _assert_raises(RuntimeError, fn, "P0-01 legacy relative source_file with decoy + drifted sha must reject")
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
    _assert_raises(RuntimeError, lambda: ad.extract_docx(doc_b, db_ab, PACKS, "en", {}), "P1-01 must refuse reusing DB for a different source file")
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
    _assert_raises(RuntimeError, lambda: mf.commit_batch(db_sb, swap_json), "P1-01 must reject cross-DB batch submission for same-filename files!")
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
    _assert_raises(RuntimeError, lambda: mf.commit_batch(db_ab, empty_in), "P1-10 must reject commit when glossary_snapshot_json missing")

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
    _assert_raises(RuntimeError, lambda: mf.commit_batch(db_ovr, old_j), "P1-11 must reject old glossary_version batch")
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
        _assert_raises(RuntimeError, lambda: ax.apply_xlsx(f_ind, db_ind, t / "ind_refuse.xlsx"), "P1-R01 apply_xlsx must refuse INDIRECT workbook")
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
        _assert_raises(RuntimeError, lambda: rb.render_beautify(stale_pdf, input_path=docling_j, engine="chrome", preview_png=stale_png), "P1-R03 render_beautify must raise RuntimeError when Chrome exits non-zero")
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
        _assert_raises(RuntimeError, lambda: mf.open_db(db2), "V01 must reject higher manifest_schema_version")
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

        # 8. v1.4.0 六大升级全面回归（L0 复合标准/欧式小数/件号防误锁 + 双向词库/单位/2D/跨量纲重排/欧式3位小数/PasteGuard/页级体检 + probe 全页扫描 + PDF 零白膏药/按框P1-07/双向BabelDOC/拼页 + 横向A4/字色加粗/防腰斩）
        _test_v14_upgrades(t, env)

    print("✓ ALL regression tests passed (E01-E04/Q01-Q03/L01-L03/V01 + Codex R1/R2/R3 + DE-XML/Decimal/ZF-STD + v1.2/v1.3/v1.4)")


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
    _assert_raises(RuntimeError, lambda: rbd.render_bilingual_document(doc_json, doc_json, assets_path=assets_manifest), "render_bilingual_document must reject overwriting input --doc")
    bad_doc = bt / "bad_missing.json"
    bad_doc.write_text(json.dumps({"blocks": [{"type": "drawing", "asset_id": "nonexistent"}]}), encoding="utf-8")
    _assert_raises(RuntimeError, lambda: rbd.render_bilingual_document(bad_doc, bt / "bad.html", assets_path=assets_manifest), "render_bilingual_document must reject missing asset_id")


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
    _assert_raises(RuntimeError, lambda: rpl.render_preserve_layout(src_img, spec_p, src_img), "render_preserve_layout must reject overwriting source")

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


def _test_v14_upgrades(t: Path, env: dict) -> None:
    """v1.4.0 六大升级 + Codex Round 1 全部 11 P1 / 2 P2 完整离线回归。"""
    import csv as _csv
    import shutil as _shutil
    vdir = t / "v14_upgrades"
    vdir.mkdir(parents=True, exist_ok=True)
    eng = gqa.GlossaryEngine(ALL_PACKS)

    # 1. L0-industrial-core.json v1.2.0: 复合标准号 + 欧式逗号小数螺纹/GD&T + PART_CODE 至少含数字
    l0_data = json.loads((SKILL_DIR / "packs" / "L0-industrial-core.json").read_text(encoding="utf-8"))
    assert l0_data["version"] == "1.2.0"
    std_sample = "Per DIN EN 10204 3.1, DIN EN ISO 898-1, ISO/TS 16949, ASME Y14.5-2018, ASTM B117, SAE J429, EN 10083-3"
    m_std, d_std = eng.mask_dnt(std_sample)
    expected_stds = {"DIN EN 10204", "DIN EN ISO 898-1", "ISO/TS 16949", "ASME Y14.5-2018", "ASTM B117", "SAE J429", "EN 10083-3"}
    assert expected_stds <= set(d_std.values()), f"L0 STD_CODE missed composite standards: {d_std}"
    assert "DIN <x" not in m_std, f"DIN EN 10204 was split: {m_std}"

    _, d_eu = eng.mask_dnt("Thread M14x1,5, roughness Ra 0,8, pos ⌖ Ø 20,0 A")
    assert {"M14x1,5", "Ra 0,8", "⌖ Ø 20,0 A"} <= set(d_eu.values()), f"L0 EU comma THREAD/GDT failed: {d_eu}"
    assert gqa.extract_technical_quants("Ø 20,0") == gqa.extract_technical_quants("Ø 20.0")

    _, d_pc = eng.mask_dnt("E-COAT NO-PAINT PUSH-OUT DEMO-CA-001 ABC-123")
    assert {"DEMO-CA-001", "ABC-123"} <= set(d_pc.values()), f"Real PART_CODE missed: {d_pc}"
    assert not ({"E-COAT", "NO-PAINT", "PUSH-OUT"} & set(d_pc.values())), f"English words wrongly locked as PART_CODE: {d_pc}"

    # 2a. glossary_qa.py: 双向词库匹配（EN->ZH）与第 5 步中文译法核对
    hits_en = eng.match_terms("Front Lower Control Arm with E-Coat and Rubber Bushing, pressure drop 15 Pa", target_lang="zh")
    hit_zhs = {h["zh"] for h in hits_en}
    assert {"前下控制臂", "阴极电泳", "橡胶衬套"} <= hit_zhs, f"EN->ZH match_terms missed terms: {hits_en}"
    assert all(h.get("direction") == "en2zh" for h in hits_en)
    assert "预防措施" not in hit_zhs, f"15 Pa falsely matched acronym PA: {hits_en}"
    assert gqa.run_semantic_qa("Front Lower Control Arm with E-Coat and Rubber Bushing", "Front Lower Control Arm with E-Coat and Rubber Bushing",
                               "带电泳涂层的橡胶衬套前下控制臂", "带电泳涂层的橡胶衬套前下控制臂", {}, hits_en, eng, target_lang="zh")["status"] == "pass"
    qa_dev = gqa.run_semantic_qa("Front Lower Control Arm", "Front Lower Control Arm", "前部连杆件", "前部连杆件", {}, eng.match_terms("Front Lower Control Arm", target_lang="zh"), eng, target_lang="zh")
    assert qa_dev["status"] == "warn" and any("前下控制臂" in w for w in qa_dev["warnings"]), f"Expected EN->ZH term_deviation warn: {qa_dev}"
    eng_ovr = gqa.GlossaryEngine(ALL_PACKS, extra_terms={"Control Arm": "特种控制臂"})
    qa_ovr_fail = gqa.run_semantic_qa("Control Arm", "Control Arm", "普通摆臂", "普通摆臂", {}, eng_ovr.match_terms("Control Arm", target_lang="zh"), eng_ovr, target_lang="zh")
    assert qa_ovr_fail["status"] == "failed" and any("mandatory_term_deviation" in b for b in qa_ovr_fail["blockers"])
    # 确保 ZH->EN 原有行为 100% 不变
    hits_zh = eng.match_terms("前下控制臂与橡胶衬套", target_lang="en")
    assert {h["zh"] for h in hits_zh} == {"前下控制臂", "橡胶衬套"} and all("direction" not in h for h in hits_zh)

    # 2b/c/d/e. 中英文单位等价、+ 2D/3D、同物理量纲顺序、电气/换行单位、单向正公差、严格欧式 3 位小数、跨行 PasteGuard [[...]]
    for s, tgt in (
        ("Salt spray 720 hrs", "盐雾 720 小时"),
        ("Bake 20 min, hold 30 sec", "烘烤 20 分钟，保压 30 秒"),
        ("Thickness 15 mm, film 20 μm, width 5 cm", "厚度 15 毫米，膜厚 20 微米，宽度 5 厘米"),
        ("Torque 85 ±5 N·m, force 38 kN", "扭矩 85 ±5 牛·米，载荷 38 千牛"),
        ("Torque 85 ±5 N·m, mass 3.45 kg", "扭矩 85 ±5 牛米，重量 3.45 公斤"),
        ("Yield >= 750 MPa, drop <= 100 kPa, -40 °C", "屈服 >= 750 兆帕，压降 <= 100 千帕，-40 摄氏度"),
        ("Current <5A, voltage -5V, freq 3.0 Hz, pressure 3.5 bar", "电流 <5 安培，电压 -5 伏特，频率 3.0 赫兹，气压 3.5 bar"),
        ("Pressure 15\nMPa", "压力 15 兆帕"),
        ("Tolerance + 0.1 mm", "公差 +0.1 mm"),
        ("Endurance >= 300,000 cycles @ ±12 kN", "±12 kN 耐久 >= 300,000 次"),
        ("Push-out >= 38.0 kN at 23 °C", "23 °C 压出力 >= 38.0 kN"),
        ("Axial play <= 0.15 mm under 500 N", "500 N 下轴向间隙 <= 0.15 mm"),
        ("4,0 mm minimum; human + 2D DataMatrix", "最小 4,0 mm；明码 + 二维码"),
        ("Part + 3D Ref View", "零件 + 三维参考图"),
        ("Länge 3,750 mm, Toleranz ±0,125 mm und 12,500 mm", "长度 3.750 mm，公差 ±0.125 mm 与 12.500 mm"),
        ("Offset 0,125 mm, pitch 3,750 mm", "偏置 0.125 mm，距 3.750 mm"),
        ("Already redacted [[COMPANY_1]] spec", "已脱敏 [[COMPANY_1]] 规范"),
    ):
        qa_r = gqa.run_semantic_qa(s, s, tgt, tgt, {}, [], eng, target_lang="zh")
        assert qa_r["status"] == "pass", f"v1.4 QA false failure for {s!r} -> {tgt!r}: {qa_r}"
    for s, tgt in (
        ("Length 10 mm", "长度 10 cm"),
        ("Load 12 kN", "载荷 12 N"),
        ("Salt spray 720 hrs", "盐雾 720 分钟"),
        ("A 10 mm，B 20 mm", "A 20 mm, B 10 mm"),
        ("Width 10 mm, height 10 cm", "宽 10 cm，高 10 mm"),
        ("Preload 500 N, peak 12 kN", "预载 12 kN，峰值 500 N"),
        ("Width 10 mm, Height 20 mm at 23 °C", "23 °C 宽 20 mm，高 10 mm"),
        ("Current <5A", "电流 >5A"),
        ("Voltage -5V", "电压 5V"),
        ("Voltage -\n5V", "电压 5V"),
        ("Current 5\nA", "Current 5\nV"),
        ("Current 5\nA max", "电流 5\nV max"),
        ("Signal <5X", "信号 >5X"),
        ("Pressure 15\nMPa", "压力 15\nkPa"),
        ("Tolerance + 0.1 mm", "公差 0.1 mm"),
        ("Strength 1,200 MPa", "抗拉强度 1.200 MPa"),
        ("Strength 1,200 MPa, life 300,000 cycles", "强度 1.200 MPa，寿命 300,000 次"),
        ("Endurance >= 300,000 cycles", "耐久 >= 300.000 次"),
        ("Width 0.5 mm, strength 1,200 MPa", "宽 0.5 mm，强度 1.200 MPa"),
        ("Länge 3,750 mm", "长度 3.570 mm"),
        ("ACME Chassis Systems", "[[COMPANY_1]] 底盘系统"),
        ("ACME Chassis Systems", "[[COMPANY_\n1]] 底盘系统"),
    ):
        qa_b = gqa.run_semantic_qa(s, s, tgt, tgt, {}, [], eng, target_lang="zh")
        assert qa_b["status"] == "failed", f"v1.4 QA MUST block {s!r} -> {tgt!r}, got {qa_b}"

    # P2-12: Word / Excel / Image 适配器均透传 target_lang 启用 EN->ZH 双向术语命中
    d_en = vdir / "en_sample.docx"
    with zipfile.ZipFile(d_en, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        zf.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Front Lower Control Arm with Rubber Bushing</w:t></w:r></w:p></w:body></w:document>')
    db_den = vdir / "en_docx.sqlite"
    ad.extract_docx(d_en, db_den, ALL_PACKS, target_lang="zh")
    cd = mf.open_db(db_den)
    mt_d = json.loads(cd.execute("SELECT matched_terms_json FROM items WHERE translatable=1").fetchone()[0])
    cd.close()
    assert any(m.get("direction") == "en2zh" and m.get("zh") == "前下控制臂" for m in mt_d), f"adapter_docx EN->ZH missing: {mt_d}"

    x_en = vdir / "en_sample.xlsx"
    with zipfile.ZipFile(x_en, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/></Types>')
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Front Lower Control Arm</t></is></c></row></sheetData></worksheet>')
    db_xen = vdir / "en_xlsx.sqlite"
    ax.extract_xlsx(x_en, db_xen, ALL_PACKS, "zh", {})
    cx = mf.open_db(db_xen)
    mt_x = json.loads(cx.execute("SELECT matched_terms_json FROM items WHERE translatable=1").fetchone()[0])
    cx.close()
    assert any(m.get("direction") == "en2zh" and m.get("zh") == "前下控制臂" for m in mt_x), f"adapter_xlsx EN->ZH missing: {mt_x}"

    im_en = vdir / "en_img.png"
    import base64 as _b64_img
    im_en.write_bytes(_b64_img.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR4nGNgGAWjAAAABQABfM1w7wAAAABJRU5ErkJggg=="))
    ocr_en = vdir / "en_ocr.json"
    ocr_en.write_text(json.dumps({"boxes": [{"bbox": [0, 0, 4, 4], "text": "Front Lower Control Arm"}]}), encoding="utf-8")
    db_ien = vdir / "en_img.sqlite"
    ai.extract_image(im_en, db_ien, ALL_PACKS, target_lang="zh", ocr_json=ocr_en)
    ci = mf.open_db(db_ien)
    mt_i = json.loads(ci.execute("SELECT matched_terms_json FROM items WHERE translatable=1").fetchone()[0])
    ci.close()
    assert any(m.get("direction") == "en2zh" and m.get("zh") == "前下控制臂" for m in mt_i), f"adapter_image EN->ZH missing: {mt_i}"

    # 3. probe.py VERSIONS + <=150 页全页扫描检出第 17 页纯图与横向页
    assert pr.VERSIONS["build_version"] == "1.4.0" and pr.VERSIONS["glossary_version"] == "1.2.0" and pr.VERSIONS["template_version"] == "1.3.0"

    # 4. adapter_pdf.py 升级项（双向 BabelDOC 词表、凭据按服务隔离且零命令行明文、run_babeldoc 译后 QA 门禁、旋转页/涂黑批注 P1-07、allow_image_overlay、splice-pages 链接与书签）
    csv_zh = vdir / "babeldoc_en2zh.csv"
    gl_zh = apdf.export_babeldoc_glossary(ALL_PACKS, csv_zh, target_lang="zh", lang_in="en")
    with csv_zh.open("r", encoding="utf-8") as f:
        zh_rows = {r[0]: r[1] for r in _csv.reader(f)}
    assert gl_zh["entries"] >= 200 and zh_rows.get("Control Arm") == "控制臂" and zh_rows.get("E-Coat") == "阴极电泳"
    assert "PA" not in zh_rows, "Ambiguous 2-char acronym PA must not pollute BabelDOC glossary"

    # P1-01(Round1): BabelDOC argv 零明文 API key，凭据通过 env 隔离传递且不跨服务串用
    saved_env = {k: os.environ.get(k) for k in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_COMPATIBLE_API_KEY", "OPENAI_COMPATIBLE_BASE_URL", "OPENAI_COMPATIBLE_MODEL", "PDF2ZH_OPENAI_API_KEY", "PDF2ZH_OPENAI_COMPATIBLE_API_KEY")}
    try:
        for k in saved_env: os.environ.pop(k, None)
        os.environ["OPENAI_API_KEY"] = "native-openai-secret"
        os.environ["OPENAI_COMPATIBLE_API_KEY"] = "compat-secret-token"
        b_args, b_env, b_key = apdf._build_babeldoc_args(
            vdir / "in.pdf", vdir / "out", "en", "zh", "openaicompatible", "1-16", str(csv_zh),
            openai_base_url="https://api.example.com/v1", openai_model="demo-model",
        )
        for must in ("--openaicompatible", "--no-dual", "--ignore-cache", "--translate-table-text", "--no-auto-extract-glossary",
                     "--min-text-length", "2", "--pool-max-workers", "4", "--primary-font-family", "sans-serif",
                     "--watermark-output-mode", "no_watermark", "--openai-compatible-base-url", "--openai-compatible-model"):
            assert must in b_args, f"Missing expected BabelDOC arg {must!r} in {b_args}"
        assert "--openai-compatible-api-key" not in b_args and "--openai-api-key" not in b_args
        assert "compat-secret-token" not in " ".join(b_args) and "native-openai-secret" not in " ".join(b_args)
        assert b_key == "compat-secret-token" and b_env.get("PDF2ZH_OPENAI_COMPATIBLE_API_KEY") == "compat-secret-token"
        assert "PDF2ZH_OPENAI_API_KEY" not in b_env and "OPENAI_API_KEY" not in b_env
        assert "--ocr-workaround" not in b_args and "--auto-enable-ocr-workaround" not in b_args
        os.environ.pop("OPENAI_API_KEY", None)
        o_args, o_env, o_key = apdf._build_babeldoc_args(vdir / "in.pdf", vdir / "out", "en", "zh", "openai", "", "")
        assert "--openai" in o_args and "--openai-api-key" not in o_args and o_key == ""
        assert "PDF2ZH_OPENAI_API_KEY" not in o_env and "PDF2ZH_OPENAI_COMPATIBLE_API_KEY" not in o_env and "OPENAI_COMPATIBLE_API_KEY" not in o_env
        b_dual, _, _ = apdf._build_babeldoc_args(vdir / "in.pdf", vdir / "out", "en", "zh", "openaicompatible", "", "", dual=True)
        assert "--no-dual" not in b_dual
    finally:
        for k, v in saved_env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    if env["unlocked"]["L2_pdf_pymupdf"]:
        import pymupdf  # type: ignore
        # 3b. 17 页混合 PDF（前 16 页横向文字 + 第 17 页纯图）全页探查
        mix17 = vdir / "mix17.pdf"
        d17 = pymupdf.open()
        for pno in range(1, 17):
            pg = d17.new_page(width=842, height=595)
            pg.insert_textbox(pymupdf.Rect(50, 50, 780, 120), f"Page {pno}: Front Lower Control Arm spec per DIN EN 10204 3.1, -40 °C", fontsize=11)
        p17 = d17.new_page(width=842, height=595)
        if env["python_libs"].get("PIL"):
            from PIL import Image  # type: ignore
            import io as _io
            buf = _io.BytesIO()
            Image.new("RGB", (400, 280), (235, 240, 248)).save(buf, format="PNG")
            p17.insert_image(pymupdf.Rect(20, 20, 822, 575), stream=buf.getvalue())
        else:
            p17.draw_rect(pymupdf.Rect(20, 20, 822, 575), color=(0, 0, 0), width=1)
            for k in range(12): p17.draw_line((40, 40 + k * 20), (700, 40 + k * 20))
        d17.save(str(mix17)); d17.close()
        pr17 = pr.inspect_pdf(mix17, env)
        assert pr17["full_scan"] is True and pr17["needs_ocr_pages"] == [17] and len(pr17["landscape_pages"]) == 17 and len(pr17["vector_text_pages"]) == 16
        assert "splice-pages" in pr17["recommended"]

        # 4a/b/c. P1-07 单字锁定 "3" + "3D Ref View -> 三维参考图" 不再误杀；--allow-image-overlay 透明叠字
        qpdf = vdir / "quote_p107.pdf"
        qd = pymupdf.open()
        qp = qd.new_page(width=842, height=595)
        if env["python_libs"].get("PIL"):
            from PIL import Image  # type: ignore
            import io as _io
            buf2 = _io.BytesIO()
            Image.new("RGB", (300, 140), (210, 225, 245)).save(buf2, format="PNG")
            qp.insert_image(pymupdf.Rect(420, 60, 740, 200), stream=buf2.getvalue())
        qp.insert_text((60, 100), "3", fontsize=11, fontname="helv")
        qp.insert_text((140, 100), "Front Lower Control Arm", fontsize=11, fontname="helv")
        qp.insert_text((450, 120), "3D Ref View", fontsize=11, fontname="helv")
        qd.save(str(qpdf)); qd.close()
        qdb = vdir / "quote_p107.sqlite"
        apdf.extract_pdf(qpdf, qdb, ALL_PACKS, pages_spec="all", target_lang="zh")
        conn_q = mf.open_db(qdb)
        mt_arm = json.loads(conn_q.execute("SELECT matched_terms_json FROM items WHERE src_text='Front Lower Control Arm'").fetchone()[0])
        conn_q.close()
        assert any(m.get("direction") == "en2zh" and m.get("zh") == "前下控制臂" for m in mt_arm), f"extract_pdf EN->ZH terms missing: {mt_arm}"
        bq = mf.next_batch(qdb, 20, None)
        qmap = {"Front Lower Control Arm": "前下控制臂", "3D Ref View": "三维参考图"}
        qj = vdir / "qout.json"
        qj.write_text(json.dumps(_batch_payload(bq, [{"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": qmap[u["src_masked"]]} for u in bq["units"]]), ensure_ascii=False), encoding="utf-8")
        assert mf.commit_batch(qdb, qj)["failed"] == 0
        # 默认关闭 allow_image_overlay -> 保护插图叠字，且绝不触发 P1-07 假崩溃
        q_out_def = vdir / "quote_def.pdf"
        r_def = apdf.apply_pdf(qpdf, qdb, q_out_def)
        assert r_def["locked_verified"] >= 1 and r_def["blocks_applied"] >= 1
        if env["python_libs"].get("PIL"):
            assert r_def["blocks_preserved_protected"] >= 1
            q_out_ov = vdir / "quote_ov.pdf"
            r_ov = apdf.apply_pdf(qpdf, qdb, q_out_ov, allow_image_overlay=True)
            assert r_ov["blocks_applied"] == 2 and r_ov["blocks_preserved_protected"] == 0
            with pymupdf.open(str(q_out_ov)) as chk_ov:
                t_ov = chk_ov[0].get_text("text")
                assert "三维参考图" in t_ov and "3" in t_ov and len(chk_ov[0].get_images()) == 1

        # 4d. splice_pdf_pages 替换第 17 页 + 跨页链接与精确书签定位坐标无损保留 + P0-01 防覆写
        rep17 = vdir / "rep17.pdf"
        rd = pymupdf.open()
        rd.new_page(width=842, height=595).insert_textbox(pymupdf.Rect(50, 50, 780, 120), "第 17 页视觉原版式保护译文", fontsize=12)
        rd.save(str(rep17)); rd.close()
        merged17 = vdir / "merged17.pdf"
        sp_res = apdf.splice_pdf_pages(mix17, {17: rep17}, merged17)
        assert sp_res["pages_total"] == 17 and sp_res["replaced_pages"] == [17]
        with pymupdf.open(str(merged17)) as mdoc:
            assert len(mdoc) == 17 and "Page 1:" in mdoc[0].get_text("text") and "17" in mdoc[16].get_text("text")
        _assert_raises(RuntimeError, lambda: apdf.splice_pdf_pages(mix17, {17: rep17}, mix17), "splice_pdf_pages must reject overwriting base_pdf")

        # P1-11(Round1) + Round2-#5 + Round3-#2: splice_pdf_pages 完整保留旋转首页视觉链接坐标、被替换页指向旋转首页的回链 to=(722,50) 与精确书签纵坐标
        lk_base, lk_rep, lk_out = vdir / "lk_base.pdf", vdir / "lk_rep.pdf", vdir / "lk_out.pdf"
        lbd = pymupdf.open()
        for idx_p in range(3): lbd.new_page(width=595, height=842).insert_text((50, 100), f"Orig P{idx_p + 1}", fontsize=12)
        lbd[0].set_rotation(90)
        lbd[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(50, 200, 160, 220), "page": 1, "to": pymupdf.Point(50, 300)})
        lbd[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(50, 240, 160, 260), "page": 2, "to": pymupdf.Point(50, 400)})
        # 第 2 页回链指向已旋转 90° 的首页视觉坐标 to=(722, 50)
        lbd[1].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(60, 180, 180, 200), "page": 0, "to": pymupdf.Point(722, 50) * lbd[0].derotation_matrix})
        lbd.set_toc([
            [1, "Sec 1", 1, {"kind": pymupdf.LINK_GOTO, "page": 0, "to": pymupdf.Point(50, 120.0), "zoom": 0.0}],
            [1, "Sec 2", 2, {"kind": pymupdf.LINK_GOTO, "page": 1, "to": pymupdf.Point(50, 345.5), "zoom": 0.0}],
            [1, "Sec 3", 3, {"kind": pymupdf.LINK_GOTO, "page": 2, "to": pymupdf.Point(50, 512.0), "zoom": 0.0}],
        ])
        lbd.save(str(lk_base)); lbd.close()
        with pymupdf.open(str(lk_base)) as lb_ref:
            orig_p0_froms = sorted((round(lk["from"].x0, 2), round(lk["from"].y0, 2), lk["page"]) for lk in lb_ref[0].get_links())
            orig_p1_to = lb_ref[1].get_links()[0]["to"]
            assert abs(orig_p1_to.x - 722.0) < 0.5 and abs(orig_p1_to.y - 50.0) < 0.5, f"Setup rotated backlink failed: {orig_p1_to}"
        lrd = pymupdf.open(); lrd.new_page(width=595, height=842).insert_text((50, 345), "Replaced P2", fontsize=12)
        lrd.save(str(lk_rep)); lrd.close()
        sp_lk = apdf.splice_pdf_pages(lk_base, {2: lk_rep}, lk_out)
        assert sp_lk["links_verified"] == 3 and sp_lk["toc_verified"] == 3
        with pymupdf.open(str(lk_out)) as lchk:
            lks_p0 = lchk[0].get_links()
            after_p0_froms = sorted((round(lk["from"].x0, 2), round(lk["from"].y0, 2), lk["page"]) for lk in lks_p0)
            assert after_p0_froms == orig_p0_froms, f"Rotated P1 link rects drifted: orig={orig_p0_froms} after={after_p0_froms}"
            lks_p1 = lchk[1].get_links()
            assert len(lks_p1) == 1 and lks_p1[0]["page"] == 0 and abs(lks_p1[0]["to"].x - 722.0) < 0.5 and abs(lks_p1[0]["to"].y - 50.0) < 0.5, f"Replaced P2 backlink to rotated P1 drifted: {lks_p1}"
            toc_after = lchk.get_toc(simple=False)
            assert len(toc_after) == 3 and abs(toc_after[1][3]["to"].y - 345.5) < 0.5 and abs(toc_after[2][3]["to"].y - 512.0) < 0.5

        # P1-10(Round1) + Round2-#4 + P2-13: 旋转页/未旋转页锁定数字校验 + 完整保留原有未应用 REDACT 批注 + PURE_CODE_RE 不误锁 E-COAT
        for rot_deg, tag in ((90, "rot90"), (0, "rot0")):
            rot_pdf = vdir / f"{tag}_redact.pdf"
            rtd = pymupdf.open()
            rtp = rtd.new_page(width=595, height=842)
            rtp.insert_text((100, 750), "12345", fontsize=12, fontname="helv")
            rtp.insert_text((100, 700), "Control Arm", fontsize=12, fontname="helv")
            rtp.insert_text((100, 650), "E-COAT", fontsize=12, fontname="helv")
            rtp.insert_text((100, 600), "DEMO-CA-001", fontsize=12, fontname="helv")
            if rot_deg: rtp.set_rotation(rot_deg)
            rtd.save(str(rot_pdf)); rtd.close()
            rtd2 = pymupdf.open(str(rot_pdf)); pg2 = rtd2[0]
            b_12345 = [b["bbox"] for b in pg2.get_text("dict")["blocks"] if "12345" in "".join(sp["text"] for ln in b.get("lines", []) for sp in ln.get("spans", []))][0]
            an0 = pg2.add_redact_annot(pymupdf.Rect(b_12345), fill=(1, 0, 0))
            an0.set_info(title="Reviewer", content="Preserve annot")
            rot_pdf_red = vdir / f"{tag}_with_redact.pdf"
            rtd2.save(str(rot_pdf_red)); rtd2.close()
            rot_db = vdir / f"{tag}.sqlite"
            apdf.extract_pdf(rot_pdf_red, rot_db, ALL_PACKS, pages_spec="all", target_lang="zh")
            crot = mf.open_db(rot_db)
            rot_rows = {r["src_text"]: r["translatable"] for r in crot.execute("SELECT src_text, translatable FROM items").fetchall()}
            crot.close()
            assert rot_rows.get("E-COAT") == 1 and rot_rows.get("DEMO-CA-001") == 0 and rot_rows.get("12345") == 0, f"PURE_CODE_RE check failed: {rot_rows}"
            brot = mf.next_batch(rot_db, 20, None)
            rmap = {"Control Arm": "控制臂", "E-COAT": "电泳涂层"}
            rj = vdir / f"{tag}_out.json"
            rj.write_text(json.dumps(_batch_payload(brot, [{"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": rmap[u["src_masked"]]} for u in brot["units"]]), ensure_ascii=False), encoding="utf-8")
            assert mf.commit_batch(rot_db, rj)["failed"] == 0
            rot_applied = vdir / f"{tag}_applied.pdf"
            r_rot = apdf.apply_pdf(rot_pdf_red, rot_db, rot_applied)
            assert r_rot["locked_verified"] >= 2 and r_rot["blocks_applied"] == 2
            with pymupdf.open(str(rot_applied)) as rchk:
                pchk = rchk[0]; rtxt = pchk.get_text("text")
                red_annots = [a for a in (pchk.annots() or []) if a.type and a.type[0] == pymupdf.PDF_ANNOT_REDACT]
                assert "12345" in rtxt and "DEMO-CA-001" in rtxt and "控制臂" in rtxt and "电泳涂层" in rtxt
                assert len(red_annots) == 1 and red_annots[0].info.get("title") == "Reviewer", f"{tag} pre-existing redact annot lost: {red_annots}"

        # P1-07/08/09(Round1) + Round2-#2: 页级 QA 严拦异常且双向支持术语数字抵消（100% Inspection <-> 全检）
        def _mk_pdf(p: Path, blocks: list[tuple[tuple[float, float, float, float], str]]) -> None:
            d = pymupdf.open(); pg = d.new_page(width=595, height=400)
            for rect, txt in blocks:
                esc = txt.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")
                pg.insert_htmlbox(pymupdf.Rect(*rect), f"<div style='font-size:10.5pt;font-family:sans-serif;line-height:1.15'>{esc}</div>")
            d.save(str(p)); d.close()

        aud_src, aud_ok = vdir / "aud_src.pdf", vdir / "aud_ok.pdf"
        _mk_pdf(aud_src, [((40, 40, 540, 120), "Per DIN EN 10204 3.1, part ABC-123, Ra 0,8, width 10 mm, height 20 mm, qty 10, temp -40 °C, salt spray 720 hrs")])
        _mk_pdf(aud_ok, [((40, 40, 540, 120), "按 DIN EN 10204 3.1，件号 ABC-123，Ra 0,8，宽 10 mm，高 20 mm，数量 10，温度 -40 °C，盐雾 720 小时")])
        assert gqa.audit_translated_pdf_pages(aud_src, aud_ok, eng)["status"] == "pass"

        # Round2-#2 + Round3-#1: 双向术语数字抵消（100% Inspection <-> 全检）放行 + 跨行单字母单位(5\nA max -> 5\nV max)页级拦截
        t100_en, t100_zh = vdir / "t100_en.pdf", vdir / "t100_zh.pdf"
        _mk_pdf(t100_en, [((40, 40, 540, 100), "Perform 100% Inspection on Front Lower Control Arm, torque 85 ±5 N·m")])
        _mk_pdf(t100_zh, [((40, 40, 540, 100), "对前下控制臂执行全检，扭矩 85 ±5 N·m")])
        assert gqa.audit_translated_pdf_pages(t100_en, t100_zh, eng)["status"] == "pass"
        assert gqa.audit_translated_pdf_pages(t100_zh, t100_en, eng)["status"] == "pass"
        nl_src, nl_bad = vdir / "nl_unit_src.pdf", vdir / "nl_unit_bad.pdf"
        _mk_pdf(nl_src, [((40, 40, 540, 70), "Current 5"), ((40, 80, 540, 110), "A max")])
        _mk_pdf(nl_bad, [((40, 40, 540, 70), "电流 5"), ((40, 80, 540, 110), "V max")])
        nl_aud = gqa.audit_translated_pdf_pages(nl_src, nl_bad, eng)
        assert nl_aud["status"] == "failed" and any("tech_quant_mismatch" in b for b in nl_aud["page_reports"][0]["blockers"]), f"Cross-line A max -> V max must fail: {nl_aud}"

        for tag, blks, expect_sub in (
            ("split_pg", [((40, 40, 540, 90), "按 DIN EN 10204 3.1，件号 ABC-123，Ra 0,8，宽 10 mm，高 20 mm，数量 10，温度 -40 °C，盐雾 720 小时 [[COMPANY_"), ((40, 100, 540, 140), "1]]")], "pasteguard_placeholder_leaked"),
            ("dnt_suffix", [((40, 40, 540, 120), "按 DIN EN 10204 3.1，件号 ABC-1234，Ra 0,85，宽 10 mm，高 20 mm，数量 10，温度 -40 °C，盐雾 720 小时")], "dnt_mismatch"),
            ("extra_q", [((40, 40, 540, 120), "按 DIN EN 10204 3.1，件号 ABC-123，Ra 0,8，宽 10 mm，高 20 mm，额外 50 mm，数量 10，温度 -40 °C，盐雾 720 小时")], "tech_quant_mismatch"),
            ("swap_q", [((40, 40, 540, 120), "按 DIN EN 10204 3.1，件号 ABC-123，Ra 0,8，宽 20 mm，高 10 mm，数量 10，温度 -40 °C，盐雾 720 小时")], "tech_param_order_swapped"),
            ("plain_num", [((40, 40, 540, 120), "按 DIN EN 10204 3.1，件号 ABC-123，Ra 0,8，宽 10 mm，高 20 mm，数量 11，温度 -40 °C，盐雾 720 小时")], "plain_number_mismatch"),
        ):
            bp = vdir / f"aud_{tag}.pdf"; _mk_pdf(bp, blks)
            br = gqa.audit_translated_pdf_pages(aud_src, bp, eng)
            assert br["status"] == "failed" and any(expect_sub in b for b in br["page_reports"][0]["blockers"]), f"audit {tag} expected {expect_sub}, got {br}"

        # P1-02(Round1): run_babeldoc 自动执行译后页级 QA，合格放行带 qa_report，失败拒绝交付抛 RuntimeError
        orig_run_cli = apdf._run_cli
        try:
            def _fake_ok(_n, _h, cmd, redact="", env=None):
                od = Path(cmd[cmd.index("--output") + 1])
                _shutil.copy2(aud_ok, od / "aud_src.zh.mono.pdf")
            apdf._run_cli = _fake_ok
            rb_ok = apdf.run_babeldoc(aud_src, vdir / "bd_ok", ALL_PACKS, lang_in="en", lang_out="zh")
            assert rb_ok["qa_report"]["status"] == "pass" and Path(rb_ok["translated_pdf"]).name == "aud_src.zh.mono.pdf"

            def _fake_bad(_n, _h, cmd, redact="", env=None):
                od = Path(cmd[cmd.index("--output") + 1])
                _shutil.copy2(vdir / "aud_plain_num.pdf", od / "aud_src.zh.mono.pdf")
            apdf._run_cli = _fake_bad
            _assert_raises(RuntimeError, lambda: apdf.run_babeldoc(aud_src, vdir / "bd_bad", ALL_PACKS, lang_in="en", lang_out="zh"), "run_babeldoc must refuse delivery on QA failure")
        finally:
            apdf._run_cli = orig_run_cli

        # V1.5-升级①: 窄格软换行归一化（ASME\nY14.5-2018 / DIN EN\n10204 3.1 / >= 38.0\nkN / 20-\n30 μm / 并列双栏）放行，真实篡改全拦
        sw_src, sw_tgt = vdir / "softwrap_src.pdf", vdir / "softwrap_tgt.pdf"
        _mk_pdf(sw_src, [
            ((20, 42, 180, 62), "Surface Finish 20-30 μm"),
            ((360, 40, 540, 60), "Plate thickness 3,5 mm"),
            ((20, 90, 130, 140), "Per ASME\nY14.5-2018"),
            ((160, 90, 270, 140), "Check ASME Y14.5-\n2018"),
            ((20, 160, 90, 174), "DIN EN"),
            ((20, 176, 95, 190), "10204 3.1"),
            ((220, 161, 340, 176), "Column 3 Notes"),
            ((20, 210, 120, 250), "Push-out >= 38.0\nkN"),
            ((160, 210, 260, 250), "Coating 20-\n30 μm, 720 hrs"),
            ((300, 210, 420, 250), "100% Inspection"),
        ])
        _mk_pdf(sw_tgt, [
            ((20, 40, 220, 62), "表面处理 20-30 μm"),
            ((360, 42, 540, 62), "加强板厚度 3,5 mm"),
            ((20, 90, 130, 140), "按 ASME Y14.5-2018"),
            ((160, 90, 270, 140), "核验 ASME\nY14.5-2018"),
            ((20, 160, 130, 190), "DIN EN 10204 3.1"),
            ((220, 161, 340, 176), "第 3 列说明"),
            ((20, 210, 120, 250), "压出力 >=\n38.0 kN"),
            ((160, 210, 260, 260), "涂层 20-30\nμm，720\n小时"),
            ((300, 210, 420, 260), "全\n检"),
        ])
        sw_ok = gqa.audit_translated_pdf_pages(sw_src, sw_tgt, eng)
        assert sw_ok["status"] == "pass" and sw_ok["total_blockers"] == 0, f"Soft-wrap QA false positive: {sw_ok}"

        for tag, s_blks, t_blks, exp_sub in (
            ("year_tamper", [((40, 40, 200, 90), "Per ASME\nY14.5-2018")], [((40, 40, 200, 90), "按 ASME\nY14.5-2009")], "dnt_mismatch"),
            ("unit_tamper", [((40, 40, 200, 90), "Force >= 38.0\nkN")], [((40, 40, 200, 90), "力 >= 38.0\nN")], "tech_quant_mismatch"),
            ("en_thousand", [((40, 40, 260, 90), "Strength 1,200 MPa")], [((40, 40, 260, 90), "强度 1.200 MPa")], "tech_quant_mismatch"),
            ("sign_drop", [((40, 40, 200, 90), "Voltage -\n5V")], [((40, 40, 200, 90), "电压 5V")], "tech_quant_mismatch"),
            ("pg_leak", [((40, 40, 260, 90), "ACME Chassis 10 mm")], [((40, 40, 260, 90), "[[COMPANY_\n1]] 底盘 10 mm")], "pasteguard_placeholder_leaked"),
            ("ratio_tamper", [((40, 40, 260, 90), "Taper Bore 1:10")], [((40, 40, 260, 90), "锥孔 1:20")], "tech_quant_mismatch"),
            ("ratio_invert", [((40, 40, 260, 90), "Taper Bore 1:10")], [((40, 40, 260, 90), "锥孔 10:1")], "tech_quant_mismatch"),
        ):
            sp_f, tp_f = vdir / f"sw_{tag}_s.pdf", vdir / f"sw_{tag}_t.pdf"
            _mk_pdf(sp_f, s_blks); _mk_pdf(tp_f, t_blks)
            r_f = gqa.audit_translated_pdf_pages(sp_f, tp_f, eng)
            assert r_f["status"] == "failed" and any(exp_sub in b for b in r_f["page_reports"][0]["blockers"]), f"Soft-wrap tamper {tag} escaped: {r_f}"

        # V1.5-Codex-P1-#1: 双栏常规行距 (40,50)/(40,69) 与紧凑行距 10pt/11pt (40,50)/(40,61) + 右栏 (240,46) 先同栏合并再跨栏排序（6 组对抗全拦）
        def _mk_twocol(p: Path, items_xy: list[tuple[float, float, str]]) -> None:
            d = pymupdf.open(); pg = d.new_page(width=500, height=300)
            for x, y, txt in items_xy: pg.insert_text((x, y), txt, fontsize=10)
            d.save(str(p)); d.close()
        for y2 in (69, 61):
            for tag, s_xy, t_xy, exp_sub in (
                (f"2c_unit_{y2}", [(40, 50, "Current 5"), (240, 46, "Tolerance:"), (40, y2, "A")], [(40, 50, "Current 5"), (240, 46, "Tolerance:"), (40, y2, "V")], "tech_quant_mismatch"),
                (f"2c_sign_{y2}", [(40, 50, "Voltage -"), (240, 46, "Tolerance:"), (40, y2, "5 V")], [(40, 50, "Voltage"), (240, 46, "Tolerance:"), (40, y2, "5 V")], "tech_quant_mismatch"),
                (f"2c_pg_{y2}", [(40, 50, "Company 1"), (240, 46, "Tolerance:")], [(40, 50, "[[COMPANY_"), (240, 46, "Tolerance:"), (40, y2, "1]]")], "pasteguard_placeholder_leaked"),
            ):
                s2c, t2c = vdir / f"{tag}_s.pdf", vdir / f"{tag}_t.pdf"
                _mk_twocol(s2c, s_xy); _mk_twocol(t2c, t_xy)
                r2c = gqa.audit_translated_pdf_pages(s2c, t2c, eng)
                assert r2c["status"] == "failed" and any(exp_sub in b for b in r2c["page_reports"][0]["blockers"]), f"Two-col {tag} escaped: {r2c}"

        # V1.5-Codex-P1-#2: 指定 pages 越界或过滤后 0 页必须显式 failed（绝不 0 页返回 pass）
        for bad_pages in ([2], [1, 2], []):
            r_oob = gqa.audit_translated_pdf_pages(aud_src, aud_ok, eng, pages=bad_pages)
            assert r_oob["status"] == "failed" and r_oob["pages_checked"] == 0 and r_oob["total_blockers"] >= 1, f"Out-of-range pages={bad_pages} must fail: {r_oob}"

        # V1.5-Codex-P1-#4: 锥度/比例 1:10 块级放行 + 句末句点/比较符/后接单位边界严格拦截
        assert gqa.run_semantic_qa("Taper Bore 1:10., Scale >=1:2", "Taper Bore 1:10., Scale >=1:2", "锥孔 1:10.，比例 ≥1:2", "锥孔 1:10.，比例 ≥1:2", {}, [], eng, "zh")["status"] == "pass"
        for src_rt, bad_rt in (
            ("Taper Bore 1:10", "锥孔 1:20"), ("Taper Bore 1:10", "锥孔 10:1"),
            ("Taper Bore 1:10.", "锥孔 10:1."), ("Taper >=1:10", "锥度 <=1:10"),
            ("Note 1:10 mm", "注 1:10 cm"),
        ):
            assert gqa.run_semantic_qa(src_rt, src_rt, bad_rt, bad_rt, {}, [], eng, "zh")["status"] == "failed", f"Ratio boundary escaped: {src_rt} -> {bad_rt}"

        # V1.5-升级②: 90°/270° 旋转 CAD 矢量标注提取、QA 拦篡改、源指纹与实时原文防旧贴新、零白膏药回填及旋转页兼容
        rcad_src = vdir / "rot_cad_src.pdf"
        rd = pymupdf.open()
        rd.new_page(width=600, height=420); rd.new_page(width=600, height=420)
        rp0, rp1 = rd[0], rd[1]
        rp0.draw_rect(pymupdf.Rect(160, 80, 440, 340), color=(0.1, 0.1, 0.1), width=1.2)
        rp0.draw_line((160, 210), (440, 210), color=(0.2, 0.2, 0.2), width=0.8)
        rp0.draw_line((300, 80), (300, 340), color=(0.2, 0.2, 0.2), width=0.8)
        rp0.insert_text((240, 50), "Section A-A", fontsize=11, color=(0, 0, 0))
        rp0.insert_text((90, 320), "Ball Joint Pin A356-T6", fontsize=10, color=(0.784, 0.063, 0.180), rotate=90)
        rp0.insert_text((130, 310), "Taper Bore 1:10", fontsize=10, color=(0, 0, 0), rotate=90)
        rp0.insert_text((480, 110), "Mounting Span 142,8 mm", fontsize=10, color=(0.114, 0.306, 0.847), rotate=270)
        rp0.insert_text((520, 300), "285.0 ±5", fontsize=10, color=(0, 0, 0), rotate=90)
        rp0.insert_text((555, 300), "已译竖排标注", fontsize=10, fontname="china-s", color=(0, 0, 0), rotate=90)
        rp0.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(20, 20, 80, 40), "page": 1})
        keep_r = rp0.add_redact_annot(pymupdf.Rect(20, 360, 100, 390), fill=(1, 1, 1))
        keep_r.set_info(title="keep_rot_redact")
        rp1.insert_text((40, 60), "Page 2 Ref", fontsize=10)
        rd.set_toc([[1, "CAD Sheet 1", 1], [1, "Ref Sheet 2", 2]])
        drawings_before = len(rp0.get_drawings())
        rd.save(str(rcad_src)); rd.close()

        rot_items = aprot.extract_rotated_cad_items(rcad_src, eng, target_lang="zh")
        assert len(rot_items) == 3 and all(it.get("source_sha256") for it in rot_items), f"Expected 3 rotated CAD items with sha256: {rot_items}"
        by_src = {it["src_text"]: it for it in rot_items}
        assert by_src["Ball Joint Pin A356-T6"]["angle"] == 90 and by_src["Ball Joint Pin A356-T6"]["color"] == "#c8102e"
        assert "A356-T6" in by_src["Ball Joint Pin A356-T6"]["dnt_map"].values()
        assert any(t["zh"] == "球头销" for t in by_src["Ball Joint Pin A356-T6"]["matched_terms"])
        assert by_src["Taper Bore 1:10"]["angle"] == 90
        assert by_src["Mounting Span 142,8 mm"]["angle"] == 270 and by_src["Mounting Span 142,8 mm"]["color"] == "#1d4ed8"

        # P0-01 不可覆写原件 + QA 拦截篡改（含锥度 1:10->1:20/10:1 与省略 dnt_map 的精简字典）
        _assert_raises(RuntimeError, lambda: aprot.apply_rotated_cad_translations(rcad_src, [], rcad_src, eng), "rotated apply must reject overwriting source")
        bad_rot_out = vdir / "rot_cad_bad.pdf"
        bad_res = aprot.apply_rotated_cad_translations(rcad_src, [
            {**by_src["Mounting Span 142,8 mm"], "tgt_text": "安装跨距 148,2 mm", "tgt_masked": "安装跨距 148,2 mm"},
            {"id": "simple_dnt", "page": 1, "bbox": by_src["Ball Joint Pin A356-T6"]["bbox"], "angle": 90, "src_text": "Ball Joint Pin A356-T6", "tgt_text": "球头销 A356-T4"},
            {**by_src["Taper Bore 1:10"], "tgt_text": "锥孔 1:20", "tgt_masked": "锥孔 1:20"},
            {**by_src["Taper Bore 1:10"], "id": "ratio_inv", "tgt_text": "锥孔 10:1", "tgt_masked": "锥孔 10:1"},
        ], bad_rot_out, eng, target_lang="zh")
        assert bad_res["applied"] == 0 and len(bad_res["rejected_qa"]) == 4, f"Tampered rotated items must be rejected: {bad_res}"

        # V1.5-Codex-P1-#3: 旧版图纸 JSON 回填新版同位图纸（有 sha256 抛错；去 sha256 按实时原文拒收入 rejected_stale）
        rcad_v2 = vdir / "rot_cad_v2.pdf"
        rd2 = pymupdf.open(); r2p = rd2.new_page(width=600, height=420)
        r2p.insert_text((480, 110), "Mounting Span 172,8 mm", fontsize=10, color=(0.114, 0.306, 0.847), rotate=270)
        rd2.save(str(rcad_v2)); rd2.close()
        old_item_with_sha = {**by_src["Mounting Span 142,8 mm"], "tgt_text": "安装跨距 142,8 mm", "tgt_masked": "安装跨距 142,8 mm"}
        _assert_raises(RuntimeError, lambda: aprot.apply_rotated_cad_translations(rcad_v2, [old_item_with_sha], vdir / "stale_sha_out.pdf", eng), "Stale source_sha256 must raise")
        old_item_no_sha = {k: v for k, v in old_item_with_sha.items() if k != "source_sha256"}
        stale_res = aprot.apply_rotated_cad_translations(rcad_v2, [old_item_no_sha], vdir / "stale_live_out.pdf", eng)
        assert stale_res["applied"] == 0 and len(stale_res["rejected_stale"]) == 1, f"Stale stripped-sha item must be rejected: {stale_res}"
        with pymupdf.open(str(vdir / "stale_live_out.pdf")) as schk:
            assert "172,8 mm" in schk[0].get_text("text") and "142,8" not in schk[0].get_text("text")

        # 正常透明回填 + 回读校验 CAD 线段/原有涂黑批注/链接/书签/竖排方向
        tr_map = {"Ball Joint Pin A356-T6": "球头销 A356-T6", "Taper Bore 1:10": "锥孔 1:10", "Mounting Span 142,8 mm": "安装跨距 142,8 mm"}
        good_items = []
        for it in rot_items:
            t_txt = tr_map[it["src_text"]]; t_m = t_txt
            for k, v in sorted(it["dnt_map"].items(), key=lambda kv: len(kv[1]), reverse=True): t_m = t_m.replace(v, f'<x id="{k}"/>', 1)
            good_items.append({**it, "tgt_text": t_txt, "tgt_masked": t_m})
        rcad_out = vdir / "rot_cad_out.pdf"
        r_rot = aprot.apply_rotated_cad_translations(rcad_src, good_items, rcad_out, eng, target_lang="zh")
        assert r_rot["applied"] == 3 and not r_rot["rejected_qa"] and r_rot["links_after"] == 1 and r_rot["toc_after"] == 2, f"Rotated apply failed: {r_rot}"
        with pymupdf.open(str(rcad_out)) as rchk:
            cp0 = rchk[0]
            assert len(cp0.get_drawings()) == drawings_before, f"CAD vector drawings altered: {len(cp0.get_drawings())} vs {drawings_before}"
            red_titles = [a.info.get("title") for a in (cp0.annots() or []) if a.type and a.type[0] == pymupdf.PDF_ANNOT_REDACT]
            assert "keep_rot_redact" in red_titles, f"Pre-existing redact lost: {red_titles}"
            all_txt = cp0.get_text("text")
            for keep_s in ("Section A-A", "285.0", "已译竖排标注"): assert keep_s in all_txt
            line_dirs = {("".join(s["text"] for s in ln["spans"]).strip()): ln["dir"] for b in cp0.get_text("dict")["blocks"] if b.get("type") == 0 for ln in b.get("lines", [])}
            assert any("球头销" in k and d[1] < -0.85 for k, d in line_dirs.items()), f"90deg Chinese missing: {line_dirs}"
            assert any("锥孔" in k and d[1] < -0.85 for k, d in line_dirs.items()), f"90deg Taper missing: {line_dirs}"
            assert any("安装跨距" in k and d[1] > 0.85 for k, d in line_dirs.items()), f"270deg Chinese missing: {line_dirs}"

        # 旋转页 (page.rotation=90) 视觉竖排提取与回填方向校验
        rpage_src, rpage_out = vdir / "rot_page90_src.pdf", vdir / "rot_page90_out.pdf"
        rpd = pymupdf.open(); rpp = rpd.new_page(width=420, height=600); rpp.set_rotation(90)
        rpp.insert_text((100, 120), "Visually Horizontal", fontsize=10, rotate=90)   # visual_dir=(1,0) -> NOT vertical
        rpp.insert_text((260, 220), "Taper Bore 1:10", fontsize=10, rotate=180)      # visual_dir=(0,-1) -> visual 90deg!
        rpd.save(str(rpage_src)); rpd.close()
        rp_items = aprot.extract_rotated_cad_items(rpage_src, eng, target_lang="zh")
        assert len(rp_items) == 1 and rp_items[0]["src_text"] == "Taper Bore 1:10" and rp_items[0]["angle"] == 90, f"Rotated page extract error: {rp_items}"
        rp_res = aprot.apply_rotated_cad_translations(rpage_src, [{**rp_items[0], "tgt_text": "锥孔 1:10", "tgt_masked": "锥孔 1:10"}], rpage_out, eng, target_lang="zh")
        assert rp_res["applied"] == 1
        with pymupdf.open(str(rpage_out)) as rpchk:
            pgc = rpchk[0]; rm = pgc.rotation_matrix
            vdirs = [(("".join(s["text"] for s in ln["spans"]).strip()), rm.b * ln["dir"][0] + rm.d * ln["dir"][1]) for b in pgc.get_text("dict")["blocks"] if b.get("type") == 0 for ln in b.get("lines", [])]
            assert any("锥孔" in k and vdy < -0.85 for k, vdy in vdirs), f"Rotated page visual 90deg writeback wrong: {vdirs}"

    # 5. render_preserve_layout.py: 自动横向 A4 + 安全 #rrggbb 字色与加粗透传 + table_cell 防腰斩
    land_img = vdir / "land_scan.png"
    if env["python_libs"].get("PIL"):
        from PIL import Image  # type: ignore
        Image.new("RGB", (1200, 800), (255, 255, 255)).save(land_img)
    else:
        import base64 as _b64
        land_img.write_bytes(_b64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAADElEQVR4nGNgGAWjAAAABQABfM1w7wAAAABJRU5ErkJggg=="))
    land_spec = vdir / "land_spec.json"
    land_spec.write_text(json.dumps({
        "schema": "preserve_layout_v1", "title": "横向图纸保护测试", "source_lang": "en", "target_lang": "zh",
        "pages": [{"page": 1, "text_regions": [
            {"id": "red_rev", "bbox": [40, 40, 500, 100], "src": "Rev 04", "tgt": "第 04 版修订", "role": "body", "color": "#c8102e", "bold": True},
            {"id": "blue_dim", "bbox": [40, 120, 500, 180], "src": "Critical", "tgt": "关键尺寸", "role": "table_cell", "color": "#1d4ed8", "bold": False},
            {"id": "evil_col", "bbox": [40, 200, 500, 260], "src": "Safe", "tgt": "防注入色", "role": "table_cell", "color": "red;background:url(x)"},
        ], "protected_regions": []}],
    }, ensure_ascii=False), encoding="utf-8")
    r_land = rpl.render_preserve_layout(land_img, land_spec, vdir / "land_out.html", mode="inline-footer")
    lhtml = Path(r_land["html"]).read_text(encoding="utf-8")
    assert "color:#c8102e;" in lhtml and "font-weight:700;" in lhtml and "color:#1d4ed8;" in lhtml and "font-weight:400;" in lhtml
    assert "background:url(x)" not in lhtml and "data-min-pt='4.8'" in lhtml and "fs - 0.25" in lhtml
    if env["python_libs"].get("PIL"):
        assert 'data-orient="landscape"' in lhtml and "size: A4 landscape;" in lhtml
        if env["unlocked"]["L1_browser_beautify"] and env["unlocked"]["L2_pdf_pymupdf"]:
            import pymupdf  # type: ignore
            lpdf = vdir / "land_out.pdf"
            rpl.render_preserve_layout(land_img, land_spec, lpdf, mode="inline-footer")
            with pymupdf.open(str(lpdf)) as ld:
                assert ld[0].rect.width > ld[0].rect.height, f"Landscape preserve PDF became portrait: {ld[0].rect}"


def test_all_regressions() -> None:
    run_all()


if __name__ == "__main__":
    run_all()
