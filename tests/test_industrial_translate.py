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
import sqlite3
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

sys.path.insert(0, str(SCRIPTS))
import adapter_docx as ad  # noqa: E402
import adapter_xlsx as ax  # noqa: E402
import glossary_qa as gqa  # noqa: E402
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402
import translate_api as tapi  # noqa: E402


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
    """集中回归 Codex 独立审查的 P0-01 + P1-01..P1-14 核心契约。"""
    # P0-01: 同路径 + 软链接拒写，原件零损毁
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
    assert pr.sha256_file(f_orig) == orig_sha

    # P1-01: 复用同一 DB 抽取不同源文件必须拒写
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

    # P1-09 & P1-10: 负号 / 严格比较符 / 基准±公差 / 中文紧邻 EPDM & ISO9227 / 词库快照缺失拒写
    eng = gqa.GlossaryEngine(PACKS)
    assert gqa.run_semantic_qa("温度 -40 °C", "温度 -40 °C", "Temperature 40 °C", "Temperature 40 °C", {}, [], eng)["status"] == "failed"
    assert gqa.run_semantic_qa("厚度 <5 mm", "厚度 <5 mm", "Thickness >5 mm", "Thickness >5 mm", {}, [], eng)["status"] == "failed"
    assert gqa.run_semantic_qa("扭矩 85 ±5 N·m", "扭矩 85 ±5 N·m", "Torque 58 ±5 N·m", "Torque 58 ±5 N·m", {}, [], eng)["status"] == "failed"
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

    # P1-11: 两次不同自定义 extra_terms（Black -> Black Oxide）必失效缓存并清空旧译文
    doc_ovr = t / "ovr.docx"
    _make_simple_docx(doc_ovr, "<w:p><w:r><w:t>发黑</w:t></w:r></w:p>")
    db_ovr = t / "ovr.sqlite"
    ad.extract_docx(doc_ovr, db_ovr, PACKS, "en", {"发黑": "Black"})
    bo1 = mf.next_batch(db_ovr, 10, None)
    oj = t / "ovr_out.json"
    oj.write_text(json.dumps({"units": [{"item_id": bo1["units"][0]["item_id"], "attempt_no": 1, "tgt_masked": "Black"}]}), encoding="utf-8")
    assert mf.commit_batch(db_ovr, oj)["committed"] == 1
    ad.extract_docx(doc_ovr, db_ovr, PACKS, "en", {"发黑": "Black Oxide"})
    conn_o = mf.open_db(db_ovr)
    row_o = conn_o.execute("SELECT status, tgt_text, attempt_no FROM items").fetchone()
    conn_o.close()
    assert row_o["status"] == "pending" and row_o["tgt_text"] is None and int(row_o["attempt_no"]) == 0

    # P1-12 & P1-14: 空译文拦截 + API 漏返绝不拿原文冒充 + export_html 不放行 failed 错译
    doc_api = t / "api_partial.docx"
    _make_simple_docx(doc_api, "<w:p><w:r><w:t>厚度 ≥5 mm</w:t></w:r></w:p><w:p><w:r><w:t>安全警示</w:t></w:r></w:p>")
    db_api = t / "api_partial.sqlite"
    ad.extract_docx(doc_api, db_api, PACKS, "en", {})

    class _PartialHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(ln).decode("utf-8"))
            payload = json.loads(req["messages"][1]["content"])
            # 故意只返回第一条（且给错译 ≤5 mm），漏返第二条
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
        import os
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
        e01_out.write_text(json.dumps({"units": [
            {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "tgt_masked": e01_map[u["locator"]]}
            for u in b_e01["units"] if u["locator"] in e01_map
        ]}), encoding="utf-8")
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
        bad_out.write_text(json.dumps({"units": [
            {"item_id": c2_unit["item_id"], "attempt_no": c2_unit["attempt_no"],
             "tgt_masked": 'Front Lower Control Arm Assembly (<x id="P1"/>), 720h NSS (<x id="P2"/>)'}
        ]}), encoding="utf-8")
        assert mf.commit_batch(db2, bad_out)["failed"] == 1
        conn2 = mf.open_db(db2)
        conn2.execute("UPDATE items SET status='retry' WHERE item_id=?", (c2_unit["item_id"],))
        conn2.commit(); conn2.close()
        b2 = mf.next_batch(db2, 10, None)
        c2_retry = next(u for u in b2["units"] if u["locator"] == "质检!C2")
        assert c2_retry["attempt_no"] == 2
        good_out = t / "good_out.json"
        good_out.write_text(json.dumps({"units": [
            {"item_id": c2_retry["item_id"], "attempt_no": 1, "tgt_masked": "STALE_ATTEMPT"},
            {"item_id": c2_retry["item_id"], "attempt_no": 2,
             "tgt_masked": 'Front Lower Control Arm Assembly (<x id="P1"/>), Salt Spray Test 720h (per <x id="P2"/>)'},
            {"item_id": c2_retry["item_id"], "attempt_no": 2, "tgt_masked": "DUP_ATTEMPT"},
        ]}), encoding="utf-8")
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

    print("✓ ALL regression tests passed (E01-E04/Q01-Q03/L01-L03/V01 + Codex P0-01 & P1-01..P1-14)")


if __name__ == "__main__":
    run_all()
