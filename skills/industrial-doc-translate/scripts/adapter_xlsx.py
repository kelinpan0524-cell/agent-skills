#!/usr/bin/env python3
"""
Excel (.xlsx) 安全适配器：
  - extract（100% 标准库）：逐格建单，兼容 sharedStrings + inlineStr，保护活公式依赖（含无引号 IF(A2=B2,1,0)）
    并提取 WPS DISPIMG 与 Excel 365 richData 单元格嵌图逐张归属；
  - apply（需 lxml）：手术级 zipfile + lxml 回填，零触碰公式、styles.xml 与嵌图，解耦追加 sharedStrings，
    写后校验 DISPIMG + richData 归属与公式一致，并输出译文超 1.6x 视觉宽度的 overflow_warnings；
  - export-bilingual-xlsx（需 openpyxl）：生成干净独立的双语对照表，供含复杂活公式的工作簿安全交付。
"""
from __future__ import annotations

import argparse, hashlib, json, posixpath, re, sys, unicodedata, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import glossary_qa as gqa, manifest as mf, probe as pr  # noqa: E402

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
CELL_REF_RE = re.compile(r"(?:(?:'[^']+'|[A-Za-z0-9_\u4e00-\u9fff]+)!)?\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?(\d+))?")
DISPIMG_RE = re.compile(r'DISPIMG\s*\(\s*"([^"]+)"')
PURE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/.]{2,}$")

_local = lambda t: (t.split("}", 1)[-1] if "}" in t else t) if isinstance(t, str) else ""


def col_to_idx(col: str) -> int:
    val = 0
    for ch in col:
        val = val * 26 + (ord(ch.upper()) - ord("A") + 1)
    return val


def idx_to_col(idx: int) -> str:
    chars = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def split_coord(coord: str) -> tuple[str, int]:
    m = re.match(r"^([A-Z]+)(\d+)$", coord)
    return (m.group(1), int(m.group(2))) if m else ("", 0)


def visual_width(text: str) -> float:
    lines = text.splitlines() or [""]
    return max(sum(2.0 if unicodedata.east_asian_width(ch) in ("W", "F") else 1.0 for ch in ln) for ln in lines)


def expand_formula_refs(formula: str, default_sheet: str) -> set[tuple[str, str]]:
    """提取公式直接引用的全部单元格（含范围如 A2:A50 与无引号比较如 IF(A2=B2,1,0)）。"""
    refs: set[tuple[str, str]] = set()
    for m in CELL_REF_RE.finditer(formula):
        full = m.group(0)
        sheet = full.split("!", 1)[0].strip("'") if "!" in full else default_sheet
        c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), m.group(4)
        if c2 and r2:
            c1i, c2i = sorted((col_to_idx(c1), col_to_idx(c2)))
            r1i, r2i = sorted((r1, int(r2)))
            if (c2i - c1i + 1) * (r2i - r1i + 1) <= 5000:
                for ci in range(c1i, c2i + 1):
                    cs = idx_to_col(ci)
                    for ri in range(r1i, r2i + 1):
                        refs.add((sheet, f"{cs}{ri}"))
            else:
                refs.add((sheet, f"COL:{c1}:{c2}"))
        else:
            refs.add((sheet, f"{c1}{r1}"))
    return refs


def _read_sheet_targets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    wb, rels = ET.fromstring(zf.read("xl/workbook.xml")), ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rid_map = {el.attrib["Id"]: el.attrib["Target"] for el in rels.iter() if _local(el.tag) == "Relationship"}
    out = []
    for sh in wb.iter():
        if _local(sh.tag) == "sheet":
            rid = next((v for k, v in sh.attrib.items() if k.endswith("}id")), "")
            tgt = rid_map.get(rid, "").lstrip("/")
            out.append((sh.attrib.get("name", ""), tgt if tgt.startswith("xl/") else f"xl/{tgt}"))
    return out


def _read_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    return ["".join(el.text or "" for el in si.iter() if _local(el.tag) == "t") for si in root if _local(si.tag) == "si"]


def inspect_dispimg_ownership(xlsx_path: Path) -> dict[str, str]:
    """核验 WPS DISPIMG 归属：返回 {sheet!coord -> media_target} 精确映射。"""
    ownership: dict[str, str] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names = set(zf.namelist())
        if "xl/cellimages.xml" not in names:
            return ownership
        id_to_rid: dict[str, str] = {}
        for ci in ET.fromstring(zf.read("xl/cellimages.xml")).iter():
            if _local(ci.tag) == "cellImage":
                img_name, rid = None, None
                for sub in ci.iter():
                    st = _local(sub.tag)
                    if st == "cNvPr" and sub.attrib.get("name"):
                        img_name = sub.attrib["name"]
                    elif st == "blip":
                        rid = next((v for k, v in sub.attrib.items() if k.endswith("}embed") or k == "embed"), rid)
                if img_name and rid:
                    id_to_rid[img_name] = rid
        rid_to_media = (
            {r.attrib.get("Id", ""): r.attrib.get("Target", "")
             for r in ET.fromstring(zf.read("xl/_rels/cellimages.xml.rels")).iter() if _local(r.tag) == "Relationship"}
            if "xl/_rels/cellimages.xml.rels" in names else {}
        )
        for s_name, s_path in _read_sheet_targets(zf):
            if s_path not in names:
                continue
            for c in ET.fromstring(zf.read(s_path)).iter():
                if _local(c.tag) != "c":
                    continue
                coord = c.attrib.get("r", "")
                for ch in c:
                    if _local(ch.tag) == "f" and ch.text and (m := DISPIMG_RE.search(ch.text)):
                        ownership[f"{s_name}!{coord}"] = rid_to_media.get(id_to_rid.get(m.group(1), ""), "MISSING_MEDIA")
    return ownership


def inspect_richdata_ownership(xlsx_path: Path) -> dict[str, str]:
    """核验 Excel 365 单元格嵌图（xl/richData/ + xl/metadata.xml + vm="..."）逐张归属。"""
    ownership: dict[str, str] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names = set(zf.namelist())
        if "xl/metadata.xml" not in names or "xl/richData/rdrichvalue.xml" not in names:
            return ownership
        meta_root = ET.fromstring(zf.read("xl/metadata.xml"))
        rich_t = next((str(i) for mt_el in meta_root.iter() if _local(mt_el.tag) == "metadataTypes"
                       for i, mt in enumerate((x for x in mt_el if _local(x.tag) == "metadataType"), 1)
                       if mt.attrib.get("name") == "XLRICHVALUE"), "1")
        fm_to_rv: dict[int, int] = {}
        for fm in (e for e in meta_root.iter() if _local(e.tag) == "futureMetadata" and e.attrib.get("name") == "XLRICHVALUE"):
            for i, bk in enumerate(x for x in fm if _local(x.tag) == "bk"):
                rvb = next((el for el in bk.iter() if _local(el.tag) == "rvb" and el.attrib.get("i", "").isdigit()), None)
                fm_to_rv[i] = int(rvb.attrib["i"]) if rvb is not None else i
        vm_to_rv: dict[int, int] = {}
        for vm_el in (e for e in meta_root.iter() if _local(e.tag) == "valueMetadata"):
            for vm_i, bk in enumerate((x for x in vm_el if _local(x.tag) == "bk"), 1):
                rc = next((el for el in bk if _local(el.tag) == "rc" and el.attrib.get("t") == rich_t), None)
                if rc is not None and rc.attrib.get("v", "").isdigit():
                    vm_to_rv[vm_i] = fm_to_rv.get(int(rc.attrib["v"]), int(rc.attrib["v"]))

        struct_img_k: dict[int, int] | None = None
        if "xl/richData/rdrichvaluestructure.xml" in names:
            struct_img_k = {
                s_i: k_i for s_i, s_el in enumerate(x for x in ET.fromstring(zf.read("xl/richData/rdrichvaluestructure.xml")) if _local(x.tag) == "s")
                for k_i, k_el in enumerate(x for x in s_el if _local(x.tag) == "k")
                if k_el.attrib.get("n", "").endswith("LocalImageIdentifier")
            }
        rv_to_rel: dict[int, int] = {}
        for rv_i, rv in enumerate(x for x in ET.fromstring(zf.read("xl/richData/rdrichvalue.xml")) if _local(x.tag) == "rv"):
            s_i = int(rv.attrib.get("s", "0")) if rv.attrib.get("s", "0").isdigit() else 0
            if struct_img_k is not None and s_i not in struct_img_k:
                continue
            k_i, vs = (struct_img_k[s_i] if struct_img_k is not None else 0), [el for el in rv if _local(el.tag) == "v"]
            if k_i < len(vs) and (vs[k_i].text or "").isdigit():
                rv_to_rel[rv_i] = int(vs[k_i].text)

        rel_rids = ([next((v for k, v in el.attrib.items() if k.endswith("}id") or k == "id"), "")
                     for el in ET.fromstring(zf.read("xl/richData/richValueRel.xml")) if _local(el.tag) == "rel"]
                    if "xl/richData/richValueRel.xml" in names else [])
        rid_to_tgt = ({el.attrib.get("Id", ""): el.attrib.get("Target", "")
                       for el in ET.fromstring(zf.read("xl/richData/_rels/richValueRel.xml.rels")).iter() if _local(el.tag) == "Relationship"}
                      if "xl/richData/_rels/richValueRel.xml.rels" in names else {})
        for s_name, s_path in _read_sheet_targets(zf):
            if s_path not in names:
                continue
            for c in ET.fromstring(zf.read(s_path)).iter():
                if _local(c.tag) != "c" or not c.attrib.get("vm", "").isdigit():
                    continue
                vm_i = int(c.attrib["vm"])
                if vm_i not in vm_to_rv or vm_to_rv[vm_i] not in rv_to_rel:
                    continue
                rel_i = rv_to_rel[vm_to_rv[vm_i]]
                tgt = rid_to_tgt.get(rel_rids[rel_i], "") if rel_i < len(rel_rids) else ""
                full = tgt.lstrip("/") if tgt.startswith("/") else posixpath.normpath(posixpath.join("xl/richData", tgt))
                ownership[f"{s_name}!{c.attrib.get('r', '')}"] = (
                    full[3:] if (tgt and full in names and full.startswith("xl/")) else (full if (tgt and full in names) else "MISSING_MEDIA")
                )
    return ownership


def _media_hashes(xlsx_path: Path) -> dict[str, str]:
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        return {n: hashlib.sha256(zf.read(n)).hexdigest() for n in sorted(zf.namelist()) if n.startswith("xl/media/")}


def extract_xlsx(xlsx_path: Path, db_path: Path, pack_paths: list[Path], target_lang: str, extra_terms: dict[str, str]) -> dict:
    engine, fhash = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms), pr.sha256_file(xlsx_path)
    conn = mf.open_db(db_path, init=True)
    mf.set_meta(conn, {
        "source_file": str(xlsx_path), "source_sha256": fhash, "target_lang": target_lang,
        "glossary_version": engine.version_tag, "pack_paths": ",".join(str(p) for p in pack_paths),
        "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False),
    })
    richdata_own = inspect_richdata_ownership(xlsx_path)
    dep_cells, dep_cols = set(), set()
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        sst, sheets = _read_shared_strings(zf), _read_sheet_targets(zf)
        sheet_xmls = []
        for s_name, s_path in sheets:
            if s_path not in zf.namelist():
                continue
            ws = ET.fromstring(zf.read(s_path))
            sheet_xmls.append((s_name, s_path, ws))
            for el in ws.iter():
                if _local(el.tag) == "f" and el.text and "DISPIMG" not in el.text:
                    if re.search(r"\b(?:INDIRECT|OFFSET)\s*\(", el.text, re.IGNORECASE):
                        dep_cols.add((s_name, "COL:ALL"))
                    for ref_s, ref_c in expand_formula_refs(el.text, s_name):
                        (dep_cols if ref_c.startswith("COL:") else dep_cells).add((ref_s, ref_c))

        ts = mf.now_iso()
        stats = {"extracted": 0, "translatable": 0, "preserved_formula_dep": 0, "preserved_code_or_formula": 0}
        for s_name, _s_path, ws in sheet_xmls:
            col_headers: dict[str, str] = {}
            for row in ws.iter():
                if _local(row.tag) != "row":
                    continue
                r_num = int(row.attrib.get("r", "0"))
                for c in row:
                    if _local(c.tag) != "c":
                        continue
                    coord = c.attrib.get("r", "")
                    col_let, _ = split_coord(coord)
                    ctype = c.attrib.get("t", "")
                    if any(_local(ch.tag) == "f" for ch in c) or f"{s_name}!{coord}" in richdata_own:
                        stats["preserved_code_or_formula"] += 1
                        continue
                    text = ""
                    if ctype == "s":
                        v_el = next((ch for ch in c if _local(ch.tag) == "v"), None)
                        if v_el is not None and v_el.text and v_el.text.isdigit():
                            idx = int(v_el.text)
                            text = sst[idx] if idx < len(sst) else ""
                    elif ctype == "inlineStr":
                        text = "".join(el.text or "" for el in c.iter() if _local(el.tag) == "t")
                    else:
                        continue
                    if not text.strip():
                        continue
                    if r_num == 1:
                        col_headers[col_let] = text.strip()
                    header = col_headers.get(col_let, "")
                    col_role = "header" if r_num == 1 else (header or f"col_{col_let}")
                    locator = f"{s_name}!{coord}"
                    translatable, preserve_reason = 1, ""
                    if (s_name, coord) in dep_cells or any(s_name == ds for ds, _ in dep_cols):
                        translatable, preserve_reason = 0, "formula_dependency_protected"
                        stats["preserved_formula_dep"] += 1
                    elif PURE_CODE_RE.match(text.strip()):
                        translatable, preserve_reason = 0, "pure_code_locked"
                        stats["preserved_code_or_formula"] += 1
                    src_masked, dnt_map = engine.mask_dnt(text) if translatable else (text, {})
                    matched = engine.match_terms(text) if translatable else []
                    ckey = mf.make_cache_key(text, target_lang, header, col_role, engine.version_tag)
                    conn.execute(
                        "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
                        "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,status,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                        "header_context=excluded.header_context,column_role=excluded.column_role,src_masked=excluded.src_masked,"
                        "dnt_map_json=excluded.dnt_map_json,matched_terms_json=excluded.matched_terms_json,cache_key=excluded.cache_key,"
                        "status=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN 'done' ELSE excluded.status END,"
                        "updated_at=excluded.updated_at",
                        (f"{xlsx_path.name}#{locator}", str(xlsx_path), fhash, locator, header, col_role, text, src_masked,
                         json.dumps(dnt_map, ensure_ascii=False), json.dumps(matched, ensure_ascii=False),
                         translatable, preserve_reason, ckey, "pending" if translatable else "preserved", ts),
                    )
                    stats["extracted"] += 1
                    stats["translatable"] += translatable
    conn.commit(); conn.close()
    stats["dispimg_ownership"] = inspect_dispimg_ownership(xlsx_path)
    stats["richdata_ownership"] = richdata_own
    return stats


def apply_xlsx(xlsx_path: Path, db_path: Path, out_path: Path) -> dict:
    """手术级 zipfile + lxml 回填：保护公式/styles.xml/DISPIMG/richData，报告 >1.6x 视觉溢出格。"""
    try:
        from lxml import etree  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 lxml，禁止冒险原位回填 Excel；请改用 export-html 或 export-bilingual-xlsx 交付。") from exc

    orig_dispimg, orig_richdata, orig_media = inspect_dispimg_ownership(xlsx_path), inspect_richdata_ownership(xlsx_path), _media_hashes(xlsx_path)
    conn = mf.open_db(db_path); meta = mf.get_meta(conn)
    if meta.get("source_sha256") and meta["source_sha256"] != pr.sha256_file(xlsx_path):
        conn.close(); raise RuntimeError("输入文件指纹与建单时不一致，拒绝回填以防写串格！")
    rows = conn.execute("SELECT locator, src_text, tgt_text FROM items WHERE translatable=1 AND status IN ('done', 'needs_review')").fetchall()
    conn.close()
    translations = {tuple(r["locator"].rsplit("!", 1)): (r["src_text"], r["tgt_text"]) for r in rows if "!" in r["locator"] and r["tgt_text"] is not None}

    out_path.parent.mkdir(parents=True, exist_ok=True)
    ns_map, applied, orig_formulas, overflow_warnings = {"m": MAIN_NS}, 0, {}, []
    with zipfile.ZipFile(xlsx_path, "r") as zin:
        names = set(zin.namelist())
        path_to_sheet = {sp: sn for sn, sp in _read_sheet_targets(zin)}
        sst_root = etree.fromstring(zin.read("xl/sharedStrings.xml")) if "xl/sharedStrings.xml" in names else None
        sst_next_idx = len(sst_root.findall(f"{{{MAIN_NS}}}si")) if sst_root is not None else 0
        modified_parts: dict[str, bytes] = {}
        for s_path, s_name in path_to_sheet.items():
            if s_path not in names:
                continue
            ws_root = etree.fromstring(zin.read(s_path))
            orig_formulas[s_path] = [el.text or "" for el in ws_root.xpath("//m:f", namespaces=ns_map)]
            changed = False
            for c in ws_root.xpath("//m:c", namespaces=ns_map):
                coord = c.attrib.get("r", "")
                if (s_name, coord) not in translations or c.find(f"{{{MAIN_NS}}}f") is not None or f"{s_name}!{coord}" in orig_richdata:
                    continue
                src_text, new_text = translations[(s_name, coord)]
                ctype = c.attrib.get("t", "")
                if ctype == "s" and sst_root is not None:
                    t_el = etree.SubElement(etree.SubElement(sst_root, f"{{{MAIN_NS}}}si"), f"{{{MAIN_NS}}}t")
                    if new_text != new_text.strip():
                        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    t_el.text = new_text
                    v_el = c.find(f"{{{MAIN_NS}}}v")
                    v_el = etree.SubElement(c, f"{{{MAIN_NS}}}v") if v_el is None else v_el
                    v_el.text = str(sst_next_idx)
                    sst_next_idx, changed, applied = sst_next_idx + 1, True, applied + 1
                elif ctype == "inlineStr":
                    is_el = c.find(f"{{{MAIN_NS}}}is")
                    is_el = etree.SubElement(c, f"{{{MAIN_NS}}}is") if is_el is None else is_el
                    is_el.clear()
                    t_el = etree.SubElement(is_el, f"{{{MAIN_NS}}}t")
                    if new_text != new_text.strip():
                        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    t_el.text = new_text
                    changed, applied = True, applied + 1
                else:
                    continue
                sw, tw = visual_width(src_text), visual_width(new_text)
                if sw > 0 and tw > sw * 1.6:
                    overflow_warnings.append({"locator": f"{s_name}!{coord}", "src_width": round(sw, 1),
                                              "tgt_width": round(tw, 1), "ratio": round(tw / sw, 2)})
            if changed:
                modified_parts[s_path] = etree.tostring(ws_root, xml_declaration=True, encoding="UTF-8", standalone=True)
        if sst_root is not None and applied > 0:
            sst_root.set("uniqueCount", str(sst_next_idx))
            old_cnt = int(sst_root.attrib.get("count", "0")) if sst_root.attrib.get("count", "0").isdigit() else 0
            sst_root.set("count", str(max(old_cnt, sst_next_idx)))
            modified_parts["xl/sharedStrings.xml"] = etree.tostring(sst_root, xml_declaration=True, encoding="UTF-8", standalone=True)
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, modified_parts.get(item.filename, zin.read(item.filename)))

    after_dispimg, after_richdata, after_media = inspect_dispimg_ownership(out_path), inspect_richdata_ownership(out_path), _media_hashes(out_path)
    if orig_dispimg != after_dispimg:
        raise RuntimeError(f"DISPIMG 嵌图归属校验失败！原={orig_dispimg} 后={after_dispimg}")
    if orig_richdata != after_richdata or orig_media != after_media:
        raise RuntimeError(f"Excel 365 richData/媒体校验失败！原={orig_richdata} 后={after_richdata}")
    with zipfile.ZipFile(out_path, "r") as zchk:
        for s_path, exp_f in orig_formulas.items():
            got_f = [el.text or "" for el in etree.fromstring(zchk.read(s_path)).xpath("//m:f", namespaces=ns_map)]
            if got_f != exp_f:
                raise RuntimeError(f"公式完整性校验失败：{s_path}")
    return {
        "out": str(out_path), "cells_applied": applied, "dispimg_verified": len(after_dispimg),
        "richdata_verified": len(after_richdata), "formulas_verified": sum(len(v) for v in orig_formulas.values()),
        "overflow_warnings": overflow_warnings,
    }


def export_bilingual_xlsx(xlsx_path: Path, db_path: Path, out_path: Path) -> dict:
    """用 openpyxl 生成干净独立的双语对照表（零改动原表，供复杂活公式工作簿安全交付）。"""
    try:
        import openpyxl  # type: ignore
        from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 openpyxl，无法导出 .xlsx 双语对照表；请改用 manifest.py export-html。") from exc
    conn = mf.open_db(db_path); rows = conn.execute("SELECT * FROM items ORDER BY rowid").fetchall(); conn.close()
    summary = mf.status_funnel(db_path)
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "双语对照"
    ws.append(["Sheet", "格号", "表头", "原文", "译文", "状态", "说明"])
    h_fill, h_font, wrap = PatternFill("solid", fgColor="1F2937"), Font(bold=True, color="FFFFFF"), Alignment(wrap_text=True, vertical="top")
    fills = {"failed": PatternFill("solid", fgColor="FEE2E2"), "needs_review": PatternFill("solid", fgColor="FEF3C7"),
             "preserved": PatternFill("solid", fgColor="F1F5F9")}
    for ci, w in enumerate([14, 10, 18, 36, 44, 14, 30], 1):
        c = ws.cell(1, ci); c.fill, c.font, c.alignment = h_fill, h_font, Alignment(vertical="center")
        ws.column_dimensions[idx_to_col(ci)].width = w
    for r_i, r in enumerate(rows, 2):
        s_name, coord = r["locator"].rsplit("!", 1) if "!" in r["locator"] else ("", r["locator"])
        qa = json.loads(r["qa_json"] or "{}")
        note = "; ".join(qa.get("blockers", []) + qa.get("warnings", [])) or r["preserve_reason"]
        tgt = r["tgt_text"] if r["tgt_text"] is not None else (r["src_text"] if not r["translatable"] else "")
        ws.append([s_name, coord, r["header_context"], r["src_text"], tgt, r["status"], note])
        rf = fills.get(r["status"])
        for ci in range(1, 8):
            c = ws.cell(r_i, ci); c.alignment = wrap
            if rf is not None: c.fill = rf
    ws.freeze_panes, ws.auto_filter.ref = "A2", f"A1:G{max(1, len(rows) + 1)}"
    ws2 = wb.create_sheet("汇总"); ws2.append(["项目", "值"])
    for ci, w in [(1, 24), (2, 42)]:
        ws2.cell(1, ci).fill, ws2.cell(1, ci).font = h_fill, h_font
        ws2.column_dimensions[idx_to_col(ci)].width = w
    meta = summary["meta"]
    for k, v in [("源文件", xlsx_path.name), ("目标语种", meta.get("target_lang", "en")), ("词库版本", meta.get("glossary_version", "none")),
                 ("DISPIMG 嵌图数", len(inspect_dispimg_ownership(xlsx_path)) if xlsx_path.exists() else 0),
                 ("Excel 365 richData 图数", len(inspect_richdata_ownership(xlsx_path)) if xlsx_path.exists() else 0), *summary["funnel"].items()]:
        ws2.append([k, v])
    out_path.parent.mkdir(parents=True, exist_ok=True); wb.save(out_path)
    return {"out": str(out_path), "rows_exported": len(rows)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Excel (.xlsx) 安全抽取、手术级回填与双语对照导出适配器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_ex = sub.add_parser("extract")
    p_ex.add_argument("xlsx"); p_ex.add_argument("--db", required=True); p_ex.add_argument("--packs", default="")
    p_ex.add_argument("--target-lang", default="en"); p_ex.add_argument("--extra-terms", default="{}")
    p_ap = sub.add_parser("apply")
    p_ap.add_argument("xlsx"); p_ap.add_argument("--db", required=True); p_ap.add_argument("--out", required=True)
    p_bi = sub.add_parser("export-bilingual-xlsx")
    p_bi.add_argument("xlsx"); p_bi.add_argument("--db", required=True); p_bi.add_argument("--out", required=True)
    args = ap.parse_args()
    if args.cmd == "extract":
        packs = [Path(p) for p in args.packs.split(",") if p.strip()]
        res = extract_xlsx(Path(args.xlsx), Path(args.db), packs, args.target_lang, json.loads(args.extra_terms))
    elif args.cmd == "apply":
        res = apply_xlsx(Path(args.xlsx), Path(args.db), Path(args.out))
    else:
        res = export_bilingual_xlsx(Path(args.xlsx), Path(args.db), Path(args.out))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
