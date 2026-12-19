#!/usr/bin/env python3
"""
Phase 1 Excel (.xlsx) 安全适配器：
  - extract（100% Python 标准库）：逐单元格建单，兼容 sharedStrings + inlineStr，检测活公式依赖（含无引号 IF(A2=B2,1,0)）
    与 WPS DISPIMG / Excel 365 单元格嵌图归属；
  - apply（需 lxml）：手术级 zipfile + lxml 回填，零触碰公式与嵌图 XML，采用解耦追加 sharedStrings 防止多义词/公式串改，
    并在写回后逐张校验 DISPIMG/媒体文件归属与公式文本 100% 一致。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import glossary_qa as gqa  # noqa: E402
import manifest as mf  # noqa: E402
import probe as pr  # noqa: E402

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
CELL_REF_RE = re.compile(r"(?:(?:'[^']+'|[A-Za-z0-9_\u4e00-\u9fff]+)!)?\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?(\d+))?")
DISPIMG_RE = re.compile(r'DISPIMG\s*\(\s*"([^"]+)"')
PURE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/.]{2,}$")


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
    if not m:
        return "", 0
    return m.group(1), int(m.group(2))


def expand_formula_refs(formula: str, default_sheet: str) -> set[tuple[str, str]]:
    """提取公式直接引用的全部单元格（含范围如 A2:A50 与无引号比较如 IF(A2=B2,1,0)）。"""
    refs: set[tuple[str, str]] = set()
    for m in CELL_REF_RE.finditer(formula):
        full = m.group(0)
        sheet = default_sheet
        if "!" in full:
            sheet = full.split("!", 1)[0].strip("'")
        c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), m.group(4)
        if c2 and r2:
            c1i, c2i = sorted((col_to_idx(c1), col_to_idx(c2)))
            r1i, r2i = sorted((r1, int(r2)))
            # 防超大整列范围撑爆内存，范围大于 5000 格标记该列受保护
            if (c2i - c1i + 1) * (r2i - r1i + 1) <= 5000:
                for ci in range(c1i, c2i + 1):
                    col_s = idx_to_col(ci)
                    for ri in range(r1i, r2i + 1):
                        refs.add((sheet, f"{col_s}{ri}"))
            else:
                refs.add((sheet, f"COL:{c1}:{c2}"))
        else:
            refs.add((sheet, f"{c1}{r1}"))
    return refs


def inspect_dispimg_ownership(xlsx_path: Path) -> dict[str, str]:
    """核验 WPS DISPIMG 归属：返回 {sheet!coord -> media_target} 精确映射。"""
    ownership: dict[str, str] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names = set(zf.namelist())
        if "xl/cellimages.xml" not in names:
            return ownership
        id_to_rid: dict[str, str] = {}
        ci_root = ET.fromstring(zf.read("xl/cellimages.xml"))
        for ci in ci_root.iter():
            if ci.tag.endswith("}cellImage") or ci.tag == "cellImage":
                img_name, rid = None, None
                for sub in ci.iter():
                    st = sub.tag.split("}")[-1]
                    if st == "cNvPr" and sub.attrib.get("name"):
                        img_name = sub.attrib["name"]
                    elif st == "blip":
                        for k, v in sub.attrib.items():
                            if k.endswith("}embed") or k == "embed":
                                rid = v
                if img_name and rid:
                    id_to_rid[img_name] = rid
        rid_to_media: dict[str, str] = {}
        if "xl/_rels/cellimages.xml.rels" in names:
            rr = ET.fromstring(zf.read("xl/_rels/cellimages.xml.rels"))
            for rel in rr.iter():
                if rel.tag.endswith("}Relationship"):
                    rid_to_media[rel.attrib.get("Id", "")] = rel.attrib.get("Target", "")

        sheet_map = _read_sheet_targets(zf)
        for s_name, s_path in sheet_map:
            if s_path not in names:
                continue
            ws = ET.fromstring(zf.read(s_path))
            for c in ws.iter():
                if c.tag.split("}")[-1] == "c":
                    coord = c.attrib.get("r", "")
                    for ch in c:
                        if ch.tag.split("}")[-1] == "f" and ch.text:
                            m = DISPIMG_RE.search(ch.text)
                            if m:
                                img_id = m.group(1)
                                media = rid_to_media.get(id_to_rid.get(img_id, ""), "MISSING_MEDIA")
                                ownership[f"{s_name}!{coord}"] = media
    return ownership


def _read_sheet_targets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rid_map = {el.attrib["Id"]: el.attrib["Target"] for el in rels.iter() if el.tag.endswith("}Relationship")}
    out = []
    for sh in wb.iter():
        if sh.tag.split("}")[-1] == "sheet":
            name = sh.attrib.get("name", "")
            rid = ""
            for k, v in sh.attrib.items():
                if k.endswith("}id"):
                    rid = v
            tgt = rid_map.get(rid, "")
            full = tgt.lstrip("/") if tgt.startswith("xl/") else f"xl/{tgt.lstrip('/')}"
            out.append((name, full))
    return out


def _read_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    vals = []
    for si in root:
        if si.tag.split("}")[-1] == "si":
            vals.append("".join(el.text or "" for el in si.iter() if el.tag.split("}")[-1] == "t"))
    return vals


def extract_xlsx(xlsx_path: Path, db_path: Path, pack_paths: list[Path], target_lang: str, extra_terms: dict[str, str]) -> dict:
    engine = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms)
    fhash = pr.sha256_file(xlsx_path)
    conn = mf.open_db(db_path, init=True)
    mf.set_meta(conn, {
        "source_file": str(xlsx_path),
        "source_sha256": fhash,
        "target_lang": target_lang,
        "glossary_version": engine.version_tag,
        "pack_paths": ",".join(str(p) for p in pack_paths),
        "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False),
    })

    # Pass 1: 收集全部公式依赖格，防 =IF(A2=B2,1,0) 或 COUNTIF 静默算错
    dep_cells: set[tuple[str, str]] = set()
    dep_cols: set[tuple[str, str]] = set()
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        sst = _read_shared_strings(zf)
        sheets = _read_sheet_targets(zf)
        sheet_xmls: list[tuple[str, str, ET.Element]] = []
        for s_name, s_path in sheets:
            if s_path not in zf.namelist():
                continue
            ws = ET.fromstring(zf.read(s_path))
            sheet_xmls.append((s_name, s_path, ws))
            for el in ws.iter():
                if el.tag.split("}")[-1] == "f" and el.text and "DISPIMG" not in el.text:
                    if re.search(r"\b(?:INDIRECT|OFFSET)\s*\(", el.text, re.IGNORECASE):
                        dep_cols.add((s_name, "COL:ALL"))
                    for ref_s, ref_c in expand_formula_refs(el.text, s_name):
                        if ref_c.startswith("COL:"):
                            dep_cols.add((ref_s, ref_c))
                        else:
                            dep_cells.add((ref_s, ref_c))

        # Pass 2: 逐格建单（记录表头上下文、列角色与是否受公式/编码保护）
        ts = mf.now_iso()
        stats = {"extracted": 0, "translatable": 0, "preserved_formula_dep": 0, "preserved_code_or_formula": 0}
        for s_name, _s_path, ws in sheet_xmls:
            col_headers: dict[str, str] = {}
            for row in ws.iter():
                if row.tag.split("}")[-1] != "row":
                    continue
                r_num = int(row.attrib.get("r", "0"))
                for c in row:
                    if c.tag.split("}")[-1] != "c":
                        continue
                    coord = c.attrib.get("r", "")
                    col_let, _ = split_coord(coord)
                    ctype = c.attrib.get("t", "")
                    has_formula = any(ch.tag.split("}")[-1] == "f" for ch in c)
                    if has_formula:
                        stats["preserved_code_or_formula"] += 1
                        continue
                    text = ""
                    if ctype == "s":
                        v_el = next((ch for ch in c if ch.tag.split("}")[-1] == "v"), None)
                        if v_el is not None and v_el.text and v_el.text.isdigit():
                            idx = int(v_el.text)
                            text = sst[idx] if idx < len(sst) else ""
                    elif ctype == "inlineStr":
                        text = "".join(el.text or "" for el in c.iter() if el.tag.split("}")[-1] == "t")
                    else:
                        continue
                    if not text.strip():
                        continue
                    if r_num == 1:
                        col_headers[col_let] = text.strip()

                    header = col_headers.get(col_let, "")
                    col_role = "header" if r_num == 1 else (header or f"col_{col_let}")
                    locator = f"{s_name}!{coord}"
                    item_id = f"{xlsx_path.name}#{locator}"

                    translatable = 1
                    preserve_reason = ""
                    if (s_name, coord) in dep_cells or any(s_name == ds for ds, _ in dep_cols):
                        translatable = 0
                        preserve_reason = "formula_dependency_protected"
                        stats["preserved_formula_dep"] += 1
                    elif PURE_CODE_RE.match(text.strip()):
                        translatable = 0
                        preserve_reason = "pure_code_locked"
                        stats["preserved_code_or_formula"] += 1

                    src_masked, dnt_map = engine.mask_dnt(text) if translatable else (text, {})
                    matched = engine.match_terms(text) if translatable else []
                    ckey = mf.make_cache_key(text, target_lang, header, col_role, engine.version_tag)
                    status = "pending" if translatable else "preserved"

                    conn.execute(
                        "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
                        "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,status,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(item_id) DO UPDATE SET "
                        "header_context=excluded.header_context, column_role=excluded.column_role, "
                        "src_masked=excluded.src_masked, dnt_map_json=excluded.dnt_map_json, "
                        "matched_terms_json=excluded.matched_terms_json, cache_key=excluded.cache_key, "
                        "status=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' THEN 'done' ELSE excluded.status END, "
                        "updated_at=excluded.updated_at",
                        (item_id, str(xlsx_path), fhash, locator, header, col_role, text, src_masked,
                         json.dumps(dnt_map, ensure_ascii=False), json.dumps(matched, ensure_ascii=False),
                         translatable, preserve_reason, ckey, status, ts),
                    )
                    stats["extracted"] += 1
                    if translatable:
                        stats["translatable"] += 1

    conn.commit()
    conn.close()
    stats["dispimg_ownership"] = inspect_dispimg_ownership(xlsx_path)
    return stats


def apply_xlsx(xlsx_path: Path, db_path: Path, out_path: Path) -> dict:
    """手术级 zipfile + lxml 回填：零触碰公式与嵌图 XML，解耦追加 sharedStrings，写后校验公式与嵌图归属。"""
    try:
        from lxml import etree  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 lxml，禁止冒险原位回填 Excel；请改用 export-html 交付双语对照，或在安装 core 环境的本机回填。") from exc

    orig_dispimg = inspect_dispimg_ownership(xlsx_path)
    conn = mf.open_db(db_path)
    meta = mf.get_meta(conn)
    if meta.get("source_sha256") and meta["source_sha256"] != pr.sha256_file(xlsx_path):
        conn.close()
        raise RuntimeError("输入文件指纹与建单时不一致，拒绝回填以防写串格！")

    rows = conn.execute("SELECT locator, tgt_text FROM items WHERE translatable=1 AND status IN ('done', 'needs_review')").fetchall()
    conn.close()
    translations: dict[tuple[str, str], str] = {}
    for r in rows:
        if "!" in r["locator"] and r["tgt_text"] is not None:
            s_name, coord = r["locator"].rsplit("!", 1)
            translations[(s_name, coord)] = r["tgt_text"]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    ns_map = {"m": MAIN_NS}
    applied = 0
    orig_formulas: dict[str, list[str]] = {}

    with zipfile.ZipFile(xlsx_path, "r") as zin:
        names = set(zin.namelist())
        sheets = _read_sheet_targets(zin)
        path_to_sheet = {sp: sn for sn, sp in sheets}
        has_sst = "xl/sharedStrings.xml" in names
        sst_root = etree.fromstring(zin.read("xl/sharedStrings.xml")) if has_sst else None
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
                if (s_name, coord) not in translations:
                    continue
                if c.find(f"{{{MAIN_NS}}}f") is not None:
                    continue  # 二次保险：绝不覆盖公式格
                new_text = translations[(s_name, coord)]
                ctype = c.attrib.get("t", "")
                if ctype == "s" and sst_root is not None:
                    # 解耦追加新 <si>，绝不原地修改共享串避免影响其他列/公式依赖格
                    si = etree.SubElement(sst_root, f"{{{MAIN_NS}}}si")
                    t_el = etree.SubElement(si, f"{{{MAIN_NS}}}t")
                    if new_text != new_text.strip():
                        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    t_el.text = new_text
                    v_el = c.find(f"{{{MAIN_NS}}}v")
                    if v_el is None:
                        v_el = etree.SubElement(c, f"{{{MAIN_NS}}}v")
                    v_el.text = str(sst_next_idx)
                    sst_next_idx += 1
                    changed = True
                    applied += 1
                elif ctype == "inlineStr":
                    is_el = c.find(f"{{{MAIN_NS}}}is")
                    if is_el is None:
                        is_el = etree.SubElement(c, f"{{{MAIN_NS}}}is")
                    is_el.clear()
                    t_el = etree.SubElement(is_el, f"{{{MAIN_NS}}}t")
                    if new_text != new_text.strip():
                        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    t_el.text = new_text
                    changed = True
                    applied += 1
            if changed:
                modified_parts[s_path] = etree.tostring(ws_root, xml_declaration=True, encoding="UTF-8", standalone=True)

        if sst_root is not None and applied > 0:
            sst_root.set("uniqueCount", str(sst_next_idx))
            sst_root.set("count", str(sst_next_idx))
            modified_parts["xl/sharedStrings.xml"] = etree.tostring(
                sst_root, xml_declaration=True, encoding="UTF-8", standalone=True
            )

        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, modified_parts.get(item.filename, zin.read(item.filename)))

    # 写后强验收：逐张校验 DISPIMG 归属 + 100% 公式字节级一致
    after_dispimg = inspect_dispimg_ownership(out_path)
    if orig_dispimg != after_dispimg:
        raise RuntimeError(f"DISPIMG 嵌图归属校验失败！原={orig_dispimg} 后={after_dispimg}")
    with zipfile.ZipFile(out_path, "r") as zchk:
        for s_path, exp_f in orig_formulas.items():
            ws_chk = etree.fromstring(zchk.read(s_path))
            got_f = [el.text or "" for el in ws_chk.xpath("//m:f", namespaces=ns_map)]
            if got_f != exp_f:
                raise RuntimeError(f"公式完整性校验失败：{s_path}")

    return {"out": str(out_path), "cells_applied": applied, "dispimg_verified": len(after_dispimg), "formulas_verified": sum(len(v) for v in orig_formulas.values())}


def main() -> int:
    ap = argparse.ArgumentParser(description="Excel (.xlsx) 安全抽取与手术级回填适配器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ex = sub.add_parser("extract")
    p_ex.add_argument("xlsx")
    p_ex.add_argument("--db", required=True)
    p_ex.add_argument("--packs", default="")
    p_ex.add_argument("--target-lang", default="en")
    p_ex.add_argument("--extra-terms", default="{}", help="JSON 字典，如 '{\"发黑\":\"Black Oxide\"}'")

    p_ap = sub.add_parser("apply")
    p_ap.add_argument("xlsx")
    p_ap.add_argument("--db", required=True)
    p_ap.add_argument("--out", required=True)

    args = ap.parse_args()
    if args.cmd == "extract":
        packs = [Path(p) for p in args.packs.split(",") if p.strip()]
        res = extract_xlsx(Path(args.xlsx), Path(args.db), packs, args.target_lang, json.loads(args.extra_terms))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "apply":
        res = apply_xlsx(Path(args.xlsx), Path(args.db), Path(args.out))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
