#!/usr/bin/env python3
"""Excel (.xlsx) 安全适配器：extract 100% 标准库；apply 需 lxml（原子替换/公式与嵌图强验收）；export-bilingual-xlsx 需 openpyxl。"""
from __future__ import annotations

import argparse, hashlib, json, os, posixpath, re, sys, tempfile, unicodedata, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import glossary_qa as gqa, manifest as mf, probe as pr  # noqa: E402

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
STR_LIT_RE = re.compile(r'"(?:""|[^"])*"')
DYNAMIC_RE = re.compile(r"\b(?:INDIRECT|OFFSET)\s*\(|\[[^\]]+\]|#REF!", re.IGNORECASE)
_SH = r"(?:(?P<sh>'[^']+'|\w+)!)?"
MAX_EXCEL_COL, MAX_EXCEL_ROW = 16384, 1048576
CELL_REF_RE = re.compile(rf"(?<!\w){_SH}(?P<ac1>\$?)(?P<c1>[A-Z]{{1,3}})(?P<ar1>\$?)(?P<r1>\d+)(?::(?P<ac2>\$?)(?P<c2>[A-Z]{{1,3}})(?P<ar2>\$?)(?P<r2>\d+))?(?![\w(])", re.IGNORECASE)
WHOLE_COL_RE = re.compile(rf"(?<!\w){_SH}(?P<ac1>\$?)(?P<c1>[A-Z]{{1,3}}):(?P<ac2>\$?)(?P<c2>[A-Z]{{1,3}})(?!\w)", re.IGNORECASE)
WHOLE_ROW_RE = re.compile(rf"(?<!\w){_SH}(?P<ar1>\$?)(?P<r1>\d+):(?P<ar2>\$?)(?P<r2>\d+)(?!\w)")
QUAL_NAME_RE = re.compile(r"(?<!\w)(?P<sh>'[^']+'|\w+)!(?P<nm>[^\W\d][\w.]*)(?![\w(!$])")
CELL_LIKE_RE = re.compile(r"^([A-Za-z]{1,3})(\d+)$")
COL_LIKE_RE = re.compile(r"^[A-Za-z]{1,3}$")
COL_RANGE_TAIL_RE = re.compile(r":\$?([A-Za-z]{1,3})(?!\w)")
DISPIMG_RE = re.compile(r'DISPIMG\s*\(\s*"([^"]+)"')
PURE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/.]{2,}$")

_local = lambda t: (t.split("}", 1)[-1] if "}" in t else t) if isinstance(t, str) else ""
_is_valid_media = lambda v: bool(v) and not v.startswith(("MISSING_", "BROKEN_"))
_split_sh = lambda m, d: (m.group("sh") or "").strip("'") or d

def col_to_idx(col: str) -> int:
    val = 0
    for ch in col: val = val * 26 + (ord(ch.upper()) - ord("A") + 1)
    return val

def idx_to_col(idx: int) -> str:
    out = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26); out.append(chr(ord("A") + rem))
    return "".join(reversed(out))

def split_coord(coord: str) -> tuple[str, int]:
    m = re.match(r"^([A-Z]+)(\d+)$", coord)
    return (m.group(1), int(m.group(2))) if m else ("", 0)

def visual_width(text: str) -> float:
    return max(sum(2.0 if unicodedata.east_asian_width(c) in ("W", "F") else 1.0 for c in ln) for ln in (text.splitlines() or [""]))

def _is_valid_cell(tok: str) -> bool:
    m = CELL_LIKE_RE.fullmatch(tok)
    return bool(m) and 1 <= col_to_idx(m.group(1)) <= MAX_EXCEL_COL and 1 <= int(m.group(2)) <= MAX_EXCEL_ROW

def _is_valid_col(tok: str) -> bool:
    return bool(COL_LIKE_RE.fullmatch(tok)) and 1 <= col_to_idx(tok) <= MAX_EXCEL_COL

def _parse_formula_deps(
    formula: str, default_sheet: str, defined_names: list[tuple[str, str | None, str]],
    dep_cells: set, dep_cols: set, dep_rows: set, csh=(0, 0), rsh=(0, 0), visited: frozenset = frozenset(),
) -> bool:
    clean = STR_LIT_RE.sub('""', formula)
    if DYNAMIC_RE.search(clean): return True
    dc0, dc1 = csh; dr0, dr1 = rsh
    for m in CELL_REF_RE.finditer(clean):
        sh = _split_sh(m, default_sheet)
        c1i, r1i, ac1, ar1 = col_to_idx(m.group("c1")), int(m.group("r1")), bool(m.group("ac1")), bool(m.group("ar1"))
        if c1i > MAX_EXCEL_COL or not (1 <= r1i <= MAX_EXCEL_ROW): continue
        if m.group("c2") and m.group("r2"):
            c2i, r2i, ac2, ar2 = col_to_idx(m.group("c2")), int(m.group("r2")), bool(m.group("ac2")), bool(m.group("ar2"))
            if c2i > MAX_EXCEL_COL or not (1 <= r2i <= MAX_EXCEL_ROW): continue
            lc, hc = max(1, min(c1i + (0 if ac1 else dc0), c2i + (0 if ac2 else dc0))), max(1, max(c1i + (0 if ac1 else dc1), c2i + (0 if ac2 else dc1)))
            lr, hr = max(1, min(r1i + (0 if ar1 else dr0), r2i + (0 if ar2 else dr0))), max(1, max(r1i + (0 if ar1 else dr1), r2i + (0 if ar2 else dr1)))
        else:
            lc, hc = (c1i, c1i) if ac1 else (max(1, c1i + dc0), max(1, c1i + dc1))
            lr, hr = (r1i, r1i) if ar1 else (max(1, r1i + dr0), max(1, r1i + dr1))
        if (hc - lc + 1) * (hr - lr + 1) <= 5000:
            for ci in range(lc, hc + 1):
                cs = idx_to_col(ci)
                for ri in range(lr, hr + 1): dep_cells.add((sh, f"{cs}{ri}"))
        else: dep_cols.add((sh, lc, hc))
    for m in WHOLE_COL_RE.finditer(clean):
        sh, c1i, c2i = _split_sh(m, default_sheet), col_to_idx(m.group("c1")), col_to_idx(m.group("c2"))
        if c1i > MAX_EXCEL_COL or c2i > MAX_EXCEL_COL: continue
        dep_cols.add((sh, max(1, min(c1i + (0 if m.group("ac1") else dc0), c2i + (0 if m.group("ac2") else dc0))),
                      max(1, max(c1i + (0 if m.group("ac1") else dc1), c2i + (0 if m.group("ac2") else dc1)))))
    for m in WHOLE_ROW_RE.finditer(clean):
        sh, r1i, r2i = _split_sh(m, default_sheet), int(m.group("r1")), int(m.group("r2"))
        if not (1 <= r1i <= MAX_EXCEL_ROW and 1 <= r2i <= MAX_EXCEL_ROW): continue
        dep_rows.add((sh, max(1, min(r1i + (0 if m.group("ar1") else dr0), r2i + (0 if m.group("ar2") else dr0))),
                      max(1, max(r1i + (0 if m.group("ar1") else dr1), r2i + (0 if m.group("ar2") else dr1)))))
    # 跨表显式命名范围（支持俄/德/西/中/英 Unicode 名称如 Data!Статус / Data!Zug1；仅跳过合法 Excel 坐标）
    for m in QUAL_NAME_RE.finditer(clean):
        sh, nm = m.group("sh").strip("'"), m.group("nm")
        if _is_valid_cell(nm): continue
        if m.end() < len(clean) and clean[m.end()] == ":" and _is_valid_col(nm):
            rm = COL_RANGE_TAIL_RE.match(clean, m.end())
            if rm and _is_valid_col(rm.group(1)): continue
        nm_low, sh_low = nm.lower(), sh.lower()
        hit = next(((sc, e) for n, sc, e in defined_names if n == nm_low and sc is not None and sc.lower() == sh_low), None)
        if hit is None: hit = next(((sh, e) for n, sc, e in defined_names if n == nm_low and sc is None), None)
        if hit is None: return True
        hit_sh, hit_expr = hit
        key = (hit_sh.lower(), nm_low)
        if key not in visited and _parse_formula_deps(hit_expr, hit_sh, defined_names, dep_cells, dep_cols, dep_rows, visited=visited | {key}):
            return True
    # 非限定命名范围（本表局部名优先于全局名，跳过前带 ! 的跨表引用，支持全 Unicode 名称）
    vis_dn: dict[str, tuple[str, str]] = {}
    for dn_low, dn_scope, dn_expr in defined_names:
        if dn_scope is None and dn_low not in vis_dn: vis_dn[dn_low] = (default_sheet, dn_expr)
        elif dn_scope is not None and dn_scope.lower() == default_sheet.lower(): vis_dn[dn_low] = (dn_scope, dn_expr)
    for dn_low, (dn_sh, dn_expr) in vis_dn.items():
        key = (dn_sh.lower(), dn_low)
        if key in visited: continue
        if re.search(rf"(?<![\w.!]){re.escape(dn_low)}(?![\w(])", clean, re.IGNORECASE):
            if _parse_formula_deps(dn_expr, dn_sh, defined_names, dep_cells, dep_cols, dep_rows, visited=visited | {key}):
                return True
    return False

def expand_formula_refs(formula: str, default_sheet: str) -> set[tuple[str, str]]:
    cells, cols, rows = set(), set(), set()
    _parse_formula_deps(formula, default_sheet, [], cells, cols, rows)
    cells.update((sh, f"COL:{idx_to_col(c1)}:{idx_to_col(c2)}") for sh, c1, c2 in cols)
    cells.update((sh, f"ROW:{r1}:{r2}") for sh, r1, r2 in rows)
    return cells

def _read_workbook_meta(zf: zipfile.ZipFile) -> tuple[list[tuple[str, str]], list[tuple[str, str | None, str]]]:
    wb, rels = ET.fromstring(zf.read("xl/workbook.xml")), ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rmap = {el.attrib["Id"]: el.attrib["Target"] for el in rels.iter() if _local(el.tag) == "Relationship"}
    sheets = []
    for sh in wb.iter():
        if _local(sh.tag) == "sheet":
            rid = next((v for k, v in sh.attrib.items() if k.endswith("}id")), "")
            tgt = rmap.get(rid, "").lstrip("/")
            sheets.append((sh.attrib.get("name", ""), tgt if tgt.startswith("xl/") else f"xl/{tgt}"))
    dnames = []
    for dn in wb.iter():
        if _local(dn.tag) == "definedName" and dn.attrib.get("name") and (dn.text or "").strip():
            lsi = dn.attrib.get("localSheetId", "")
            dnames.append((dn.attrib["name"].lower(), sheets[int(lsi)][0] if lsi.isdigit() and int(lsi) < len(sheets) else None, dn.text.strip()))
    return sheets, dnames

_read_sheet_targets = lambda zf: _read_workbook_meta(zf)[0]

def _read_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist(): return []
    return ["".join(e.text or "" for e in si.iter() if _local(e.tag) == "t")
            for si in ET.fromstring(zf.read("xl/sharedStrings.xml")) if _local(si.tag) == "si"]

def _resolve_zip_media(base_dir: str, tgt: str, names: set[str]) -> str:
    if not tgt: return "MISSING_MEDIA"
    full = tgt.lstrip("/") if tgt.startswith("/") else posixpath.normpath(posixpath.join(base_dir, tgt))
    return (full[3:] if full.startswith("xl/") else full) if full in names else "MISSING_MEDIA"

def inspect_dispimg_ownership(xlsx_path: Path) -> dict[str, str]:
    """核验 WPS DISPIMG 归属：必须验证目标媒体真实存在于 ZIP 内，缺图记 MISSING_MEDIA。"""
    own: dict[str, str] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names, id_to_rid = set(zf.namelist()), {}
        if "xl/cellimages.xml" in names:
            for ci in (e for e in ET.fromstring(zf.read("xl/cellimages.xml")).iter() if _local(e.tag) == "cellImage"):
                nm, rid = None, None
                for sub in ci.iter():
                    st = _local(sub.tag)
                    if st == "cNvPr" and sub.attrib.get("name"): nm = sub.attrib["name"]
                    elif st == "blip": rid = next((v for k, v in sub.attrib.items() if k.endswith("}embed") or k == "embed"), rid)
                if nm and rid: id_to_rid[nm] = rid
        r2m = ({r.attrib.get("Id", ""): r.attrib.get("Target", "") for r in ET.fromstring(zf.read("xl/_rels/cellimages.xml.rels")).iter() if _local(r.tag) == "Relationship"}
               if "xl/_rels/cellimages.xml.rels" in names else {})
        for s_name, s_path in _read_sheet_targets(zf):
            if s_path not in names: continue
            for c in (e for e in ET.fromstring(zf.read(s_path)).iter() if _local(e.tag) == "c"):
                for ch in c:
                    if _local(ch.tag) == "f" and ch.text and (m := DISPIMG_RE.search(ch.text)):
                        own[f"{s_name}!{c.attrib.get('r', '')}"] = _resolve_zip_media("xl", r2m.get(id_to_rid.get(m.group(1), ""), ""), names)
    return own

def inspect_richdata_ownership(xlsx_path: Path) -> dict[str, str]:
    """核验 Excel 365 单元格嵌图归属：检测越界指针/缺失关系/缺失媒体，绝不静默跳过损坏引用。"""
    own: dict[str, str] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names = set(zf.namelist())
        if "xl/metadata.xml" not in names and not any(n.startswith("xl/richData/") for n in names): return own
        rich_t, fm_to_rv, vm_all, vm_rich = None, {}, {}, {}
        if "xl/metadata.xml" in names:
            mr = ET.fromstring(zf.read("xl/metadata.xml"))
            rich_t = next((str(i) for e in mr.iter() if _local(e.tag) == "metadataTypes"
                           for i, mt in enumerate((x for x in e if _local(x.tag) == "metadataType"), 1)
                           if mt.attrib.get("name") == "XLRICHVALUE"), None)
            for fm in (e for e in mr.iter() if _local(e.tag) == "futureMetadata" and e.attrib.get("name") == "XLRICHVALUE"):
                for i, bk in enumerate(x for x in fm if _local(x.tag) == "bk"):
                    rvbs = [el for el in bk.iter() if _local(el.tag) == "rvb"]
                    fm_to_rv[i] = int(rvbs[0].attrib["i"]) if (len(rvbs) == 1 and rvbs[0].attrib.get("i", "").isdigit()) else -1
            for ve in (e for e in mr.iter() if _local(e.tag) == "valueMetadata"):
                for vi, bk in enumerate((x for x in ve if _local(x.tag) == "bk"), 1):
                    rcs = [el for el in bk if _local(el.tag) == "rc"]; vm_all[vi] = rcs
                    rc = next((el for el in rcs if rich_t and el.attrib.get("t") == rich_t), None)
                    if rc is not None: vm_rich[vi] = int(rc.attrib["v"]) if rc.attrib.get("v", "").isdigit() else -1
        struct_img_k, n_structs = None, 0
        if "xl/richData/rdrichvaluestructure.xml" in names:
            s_list = [x for x in ET.fromstring(zf.read("xl/richData/rdrichvaluestructure.xml")) if _local(x.tag) == "s"]
            n_structs = len(s_list)
            struct_img_k = {si: ki for si, se in enumerate(s_list) for ki, ke in enumerate(x for x in se if _local(x.tag) == "k")
                            if ke.attrib.get("n", "").endswith("LocalImageIdentifier")}
        rv_list = ([x for x in ET.fromstring(zf.read("xl/richData/rdrichvalue.xml")) if _local(x.tag) == "rv"]
                   if "xl/richData/rdrichvalue.xml" in names else None)
        rel_rids = ([next((v for k, v in e.attrib.items() if k.endswith("}id") or k == "id"), "")
                     for e in ET.fromstring(zf.read("xl/richData/richValueRel.xml")) if _local(e.tag) == "rel"]
                    if "xl/richData/richValueRel.xml" in names else [])
        r2t = ({e.attrib.get("Id", ""): e.attrib.get("Target", "") for e in ET.fromstring(zf.read("xl/richData/_rels/richValueRel.xml.rels")).iter() if _local(e.tag) == "Relationship"}
               if "xl/richData/_rels/richValueRel.xml.rels" in names else {})
        for s_name, s_path in _read_sheet_targets(zf):
            if s_path not in names: continue
            for c in (e for e in ET.fromstring(zf.read(s_path)).iter() if _local(e.tag) == "c" and e.attrib.get("vm", "").isdigit()):
                loc, vi = f"{s_name}!{c.attrib.get('r', '')}", int(c.attrib["vm"])
                if vi not in vm_all: own[loc] = "BROKEN_VM_INDEX"; continue
                if vi not in vm_rich: continue
                fi = vm_rich[vi]
                if rv_list is None or fi not in fm_to_rv or not (0 <= fm_to_rv[fi] < len(rv_list)):
                    own[loc] = "BROKEN_RICHDATA_PTR"; continue
                rv = rv_list[fm_to_rv[fi]]
                si = int(rv.attrib.get("s", "0")) if rv.attrib.get("s", "0").isdigit() else -1
                if struct_img_k is not None:
                    if not (0 <= si < n_structs): own[loc] = "BROKEN_RICHDATA_PTR"; continue
                    if si not in struct_img_k: continue
                    ki = struct_img_k[si]
                else: ki = 0
                vs = [e for e in rv if _local(e.tag) == "v"]
                if ki >= len(vs) or not (vs[ki].text or "").isdigit(): own[loc] = "BROKEN_RICHDATA_PTR"; continue
                ri = int(vs[ki].text)
                own[loc] = _resolve_zip_media("xl/richData", r2t.get(rel_rids[ri], "") if 0 <= ri < len(rel_rids) else "", names)
    return own

def _media_hashes(xlsx_path: Path) -> dict[str, str]:
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        return {n: hashlib.sha256(zf.read(n)).hexdigest() for n in sorted(zf.namelist()) if n.startswith("xl/media/")}

def _scan_workbook_formulas(zf: zipfile.ZipFile):
    sheets, dnames = _read_workbook_meta(zf)
    dep_cells, dep_cols, dep_rows, sheet_xmls, dyn, names = set(), set(), set(), [], False, set(zf.namelist())
    for s_name, s_path in sheets:
        if s_path not in names: continue
        ws = ET.fromstring(zf.read(s_path)); sheet_xmls.append((s_name, s_path, ws))
        masters, followers = {}, {}
        for c in (e for e in ws.iter() if _local(e.tag) == "c"):
            f_el = next((ch for ch in c if _local(ch.tag) == "f"), None)
            if f_el is None: continue
            cl, rn = split_coord(c.attrib.get("r", "")); mc, mr = col_to_idx(cl), rn
            ft, si, ref_a, ftxt = f_el.attrib.get("t", ""), f_el.attrib.get("si", ""), f_el.attrib.get("ref", ""), (f_el.text or "").strip()
            if ft == "shared" and si:
                if ftxt:
                    masters[si] = (mc, mr, ftxt)
                    if ref_a and ":" in ref_a and mc and mr:
                        a, b = ref_a.split(":", 1); c1s, r1 = split_coord(a); c2s, r2 = split_coord(b)
                        if c1s and c2s:
                            dyn |= _parse_formula_deps(ftxt, s_name, dnames, dep_cells, dep_cols, dep_rows,
                                                       (col_to_idx(c1s) - mc, col_to_idx(c2s) - mc), (r1 - mr, r2 - mr))
                            continue
                elif mc and mr:
                    followers.setdefault(si, []).append((mc, mr)); continue
            if ftxt and "DISPIMG" not in ftxt:
                dyn |= _parse_formula_deps(ftxt, s_name, dnames, dep_cells, dep_cols, dep_rows)
        for si, (mc, mr, ftxt) in masters.items():
            foll = followers.get(si)
            if foll and "DISPIMG" not in ftxt:
                dcs, drs = [fc - mc for fc, _ in foll] + [0], [fr - mr for _, fr in foll] + [0]
                dyn |= _parse_formula_deps(ftxt, s_name, dnames, dep_cells, dep_cols, dep_rows, (min(dcs), max(dcs)), (min(drs), max(drs)))
    return sheet_xmls, dep_cells, dep_cols, dep_rows, dyn

def extract_xlsx(xlsx_path: Path, db_path: Path, pack_paths: list[Path], target_lang: str, extra_terms: dict[str, str]) -> dict:
    src_abs = str(xlsx_path.resolve())
    engine, fhash, ts = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms), pr.sha256_file(xlsx_path), mf.now_iso()
    conn = mf.open_db(db_path, init=True)
    mf.assert_single_source(conn, fhash, src_abs)
    mf.store_glossary_snapshot(conn, pack_paths, extra_terms)
    mf.invalidate_on_glossary_change(conn, engine.version_tag)
    dispimg_own, richdata_own = inspect_dispimg_ownership(xlsx_path), inspect_richdata_ownership(xlsx_path)
    stats = {"extracted": 0, "translatable": 0, "preserved_formula_dep": 0, "preserved_code_or_formula": 0}
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        sst = _read_shared_strings(zf)
        sheet_xmls, dep_cells, dep_cols, dep_rows, dyn = _scan_workbook_formulas(zf)
        dep_cells_l = {(ds.lower(), rc.upper()) for ds, rc in dep_cells}
        dep_cols_l = [(ds.lower(), c1, c2) for ds, c1, c2 in dep_cols]
        dep_rows_l = [(ds.lower(), r1, r2) for ds, r1, r2 in dep_rows]
        for s_name, _sp, ws in sheet_xmls:
            col_h, s_low = {}, s_name.lower()
            for row in (e for e in ws.iter() if _local(e.tag) == "row"):
                r_num = int(row.attrib.get("r", "0"))
                for c in (e for e in row if _local(e.tag) == "c"):
                    coord = c.attrib.get("r", ""); col_let, c_row = split_coord(coord)
                    col_i, eff_r, ctype = col_to_idx(col_let), c_row or r_num, c.attrib.get("t", "")
                    if any(_local(ch.tag) == "f" for ch in c) or f"{s_name}!{coord}" in richdata_own:
                        stats["preserved_code_or_formula"] += 1; continue
                    text = ""
                    if ctype == "s":
                        v = next((ch for ch in c if _local(ch.tag) == "v"), None)
                        if v is not None and v.text and v.text.isdigit() and int(v.text) < len(sst): text = sst[int(v.text)]
                    elif ctype == "inlineStr":
                        text = "".join(e.text or "" for e in c.iter() if _local(e.tag) == "t")
                    else: continue
                    if not text.strip(): continue
                    if eff_r == 1: col_h[col_let] = text.strip()
                    hdr = col_h.get(col_let, ""); role = "header" if eff_r == 1 else (hdr or f"col_{col_let}"); loc = f"{s_name}!{coord}"
                    in_dep = ((s_low, coord.upper()) in dep_cells_l
                              or any(ds == s_low and c1 <= col_i <= c2 for ds, c1, c2 in dep_cols_l)
                              or any(ds == s_low and r1 <= eff_r <= r2 for ds, r1, r2 in dep_rows_l))
                    if in_dep:
                        tr, reason = 0, "formula_dependency_protected"
                        stats["preserved_formula_dep"] += 1
                    elif PURE_CODE_RE.match(text.strip()):
                        tr, reason = 0, "pure_code_locked"; stats["preserved_code_or_formula"] += 1
                    else: tr, reason = 1, ""
                    s_msk, dnt = engine.mask_dnt(text) if tr else (text, {})
                    matched = engine.match_terms(text, target_lang=target_lang) if tr else []
                    ckey = mf.make_cache_key(text, target_lang, hdr, role, engine.version_tag)
                    conn.execute(
                        "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
                        "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,glossary_version,status,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                        "file_path=excluded.file_path,file_hash=excluded.file_hash,header_context=excluded.header_context,"
                        "column_role=excluded.column_role,src_text=excluded.src_text,src_masked=excluded.src_masked,"
                        "dnt_map_json=excluded.dnt_map_json,matched_terms_json=excluded.matched_terms_json,"
                        "translatable=excluded.translatable,preserve_reason=excluded.preserve_reason,cache_key=excluded.cache_key,"
                        "glossary_version=excluded.glossary_version,"
                        "tgt_masked=CASE WHEN items.cache_key=excluded.cache_key AND items.translatable=excluded.translatable AND items.status='done' THEN items.tgt_masked ELSE NULL END,"
                        "tgt_text=CASE WHEN items.cache_key=excluded.cache_key AND items.translatable=excluded.translatable AND items.status='done' THEN items.tgt_text ELSE NULL END,"
                        "qa_json=CASE WHEN items.cache_key=excluded.cache_key AND items.translatable=excluded.translatable AND items.status='done' THEN items.qa_json ELSE '{}' END,"
                        "active_batch_id=CASE WHEN items.cache_key=excluded.cache_key AND items.translatable=excluded.translatable AND items.status='done' THEN items.active_batch_id ELSE '' END,"
                        "qa_retry_count=CASE WHEN items.cache_key=excluded.cache_key AND items.translatable=excluded.translatable AND items.status='done' THEN items.qa_retry_count ELSE 0 END,"
                        "status=CASE WHEN items.cache_key=excluded.cache_key AND items.translatable=excluded.translatable AND items.status='done' THEN 'done' ELSE excluded.status END,"
                        "updated_at=excluded.updated_at",
                        (f"{xlsx_path.name}#{loc}", src_abs, fhash, loc, hdr, role, text, s_msk,
                         json.dumps(dnt, ensure_ascii=False), json.dumps(matched, ensure_ascii=False),
                         tr, reason, ckey, engine.version_tag, "pending" if tr else "preserved", ts),
                    )
                    stats["extracted"] += 1; stats["translatable"] += tr
    mf.set_meta(conn, {
        "source_file": src_abs, "source_sha256": fhash, "target_lang": target_lang,
        "glossary_version": engine.version_tag, "pack_paths": ",".join(str(p) for p in pack_paths),
        "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False), "unsafe_dynamic_formulas": "1" if dyn else "0",
    })
    conn.close()
    stats.update({
        "dispimg_ownership": dispimg_own, "richdata_ownership": richdata_own, "unsafe_dynamic_formulas": dyn,
        "broken_image_refs": {k: v for k, v in {**dispimg_own, **richdata_own}.items() if not _is_valid_media(v)},
    })
    return stats

def apply_xlsx(xlsx_path: Path, db_path: Path, out_path: Path) -> dict:
    """手术级 zipfile + lxml 回填：同路径拒写、原子替换、动态公式禁硬写、损坏嵌图绝不虚报验证。"""
    try: from lxml import etree  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 lxml，禁止冒险原位回填 Excel；请改用 export-html 或 export-bilingual-xlsx 交付。") from exc
    mf.assert_safe_output_path(xlsx_path, out_path)
    fhash = pr.sha256_file(xlsx_path)
    conn = mf.open_db(db_path); meta = mf.get_meta(conn)
    if meta.get("source_sha256") != fhash:
        conn.close(); raise RuntimeError("输入文件指纹与建单时不一致，拒绝回填以防写串格！")
    with zipfile.ZipFile(xlsx_path, "r") as zd: dyn_now = _scan_workbook_formulas(zd)[4]
    if meta.get("unsafe_dynamic_formulas") == "1" or dyn_now:
        conn.close(); raise RuntimeError("工作簿含 INDIRECT/OFFSET 动态引用公式，保守禁止原样回填，请改用 export-bilingual-xlsx 交付独立双语对照表！")
    ph, gver = ",".join("?" for _ in mf.DELIVERABLE_STATUSES), meta.get("glossary_version", "")
    rows = conn.execute(
        f"SELECT locator, src_text, tgt_text FROM items WHERE file_hash=? AND translatable=1 AND status IN ({ph}) AND (glossary_version='' OR glossary_version=?)",
        (fhash, *mf.DELIVERABLE_STATUSES, gver),
    ).fetchall()
    conn.close()
    trans = {tuple(r["locator"].rsplit("!", 1)): (r["src_text"], r["tgt_text"]) for r in rows if "!" in r["locator"] and r["tgt_text"] is not None}
    orig_disp, orig_rich, orig_media = inspect_dispimg_ownership(xlsx_path), inspect_richdata_ownership(xlsx_path), _media_hashes(xlsx_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".idt_xlsx_", suffix=".xlsx", dir=str(out_path.parent)); os.close(fd); tmp_path = Path(tmp_name)
    ns_map, applied, orig_f, overflows = {"m": MAIN_NS}, 0, {}, []
    try:
        with zipfile.ZipFile(xlsx_path, "r") as zin:
            names, p2s = set(zin.namelist()), {sp: sn for sn, sp in _read_sheet_targets(zin)}
            sst_root = etree.fromstring(zin.read("xl/sharedStrings.xml")) if "xl/sharedStrings.xml" in names else None
            sst_idx = len(sst_root.findall(f"{{{MAIN_NS}}}si")) if sst_root is not None else 0
            modified: dict[str, bytes] = {}
            for s_path, s_name in p2s.items():
                if s_path not in names: continue
                ws_root = etree.fromstring(zin.read(s_path))
                orig_f[s_path] = [el.text or "" for el in ws_root.xpath("//m:f", namespaces=ns_map)]
                changed = False
                for c in ws_root.xpath("//m:c", namespaces=ns_map):
                    coord = c.attrib.get("r", "")
                    if (s_name, coord) not in trans or c.find(f"{{{MAIN_NS}}}f") is not None or f"{s_name}!{coord}" in orig_rich: continue
                    src_t, new_t = trans[(s_name, coord)]; ctype = c.attrib.get("t", "")
                    if ctype == "s" and sst_root is not None:
                        t_el = etree.SubElement(etree.SubElement(sst_root, f"{{{MAIN_NS}}}si"), f"{{{MAIN_NS}}}t")
                        if new_t != new_t.strip(): t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                        t_el.text = new_t
                        v_el = c.find(f"{{{MAIN_NS}}}v")
                        (etree.SubElement(c, f"{{{MAIN_NS}}}v") if v_el is None else v_el).text = str(sst_idx)
                        sst_idx, changed, applied = sst_idx + 1, True, applied + 1
                    elif ctype == "inlineStr":
                        is_el = c.find(f"{{{MAIN_NS}}}is")
                        is_el = etree.SubElement(c, f"{{{MAIN_NS}}}is") if is_el is None else is_el
                        is_el.clear(); t_el = etree.SubElement(is_el, f"{{{MAIN_NS}}}t")
                        if new_t != new_t.strip(): t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                        t_el.text = new_t; changed, applied = True, applied + 1
                    else: continue
                    sw, tw = visual_width(src_t), visual_width(new_t)
                    if sw > 0 and tw > sw * 1.6:
                        overflows.append({"locator": f"{s_name}!{coord}", "src_width": round(sw, 1), "tgt_width": round(tw, 1), "ratio": round(tw / sw, 2)})
                if changed: modified[s_path] = etree.tostring(ws_root, xml_declaration=True, encoding="UTF-8", standalone=True)
            if sst_root is not None and applied > 0:
                sst_root.set("uniqueCount", str(sst_idx))
                oc = int(sst_root.attrib.get("count", "0")) if sst_root.attrib.get("count", "0").isdigit() else 0
                sst_root.set("count", str(max(oc, sst_idx)))
                modified["xl/sharedStrings.xml"] = etree.tostring(sst_root, xml_declaration=True, encoding="UTF-8", standalone=True)
            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist(): zout.writestr(item, modified.get(item.filename, zin.read(item.filename)))
        aft_disp, aft_rich, aft_media = inspect_dispimg_ownership(tmp_path), inspect_richdata_ownership(tmp_path), _media_hashes(tmp_path)
        if orig_disp != aft_disp: raise RuntimeError(f"DISPIMG 嵌图归属校验失败！原={orig_disp} 后={aft_disp}")
        if orig_rich != aft_rich or orig_media != aft_media: raise RuntimeError(f"Excel 365 richData/媒体校验失败！原={orig_rich} 后={aft_rich}")
        with zipfile.ZipFile(tmp_path, "r") as zchk:
            for sp, ef in orig_f.items():
                if [el.text or "" for el in etree.fromstring(zchk.read(sp)).xpath("//m:f", namespaces=ns_map)] != ef:
                    raise RuntimeError(f"公式完整性校验失败：{sp}")
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True); raise
    return {
        "out": str(out_path), "cells_applied": applied,
        "dispimg_verified": sum(1 for v in aft_disp.values() if _is_valid_media(v)),
        "richdata_verified": sum(1 for v in aft_rich.values() if _is_valid_media(v)),
        "broken_image_refs": {k: v for k, v in {**aft_disp, **aft_rich}.items() if not _is_valid_media(v)},
        "formulas_verified": sum(len(v) for v in orig_f.values()), "overflow_warnings": overflows,
    }

def export_bilingual_xlsx(xlsx_path: Path, db_path: Path, out_path: Path) -> dict:
    """用 openpyxl 生成干净独立的双语对照表（按 file_hash 与可交付白名单过滤，原子写入）。"""
    try:
        import openpyxl  # type: ignore
        from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 openpyxl，无法导出 .xlsx 双语对照表；请改用 manifest.py export-html。") from exc
    mf.assert_safe_output_path(xlsx_path, out_path)
    conn = mf.open_db(db_path); meta = mf.get_meta(conn)
    fhash = pr.sha256_file(xlsx_path) if xlsx_path.exists() else meta.get("source_sha256", "")
    if xlsx_path.exists() and meta.get("source_sha256") and meta["source_sha256"] != fhash:
        conn.close(); raise RuntimeError("输入文件指纹与任务库不一致，拒绝导出！")
    gver = meta.get("glossary_version", "")
    rows = conn.execute("SELECT * FROM items WHERE file_hash=? AND status!='stale' AND (glossary_version='' OR glossary_version=?) ORDER BY rowid", (fhash, gver)).fetchall(); conn.close()
    summary = mf.status_funnel(db_path)
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "双语对照"
    ws.append(["Sheet", "格号", "表头", "原文", "译文", "状态", "说明"])
    h_fill, h_font, wrap = PatternFill("solid", fgColor="1F2937"), Font(bold=True, color="FFFFFF"), Alignment(wrap_text=True, vertical="top")
    fills = {"failed": PatternFill("solid", fgColor="FEE2E2"), "needs_review": PatternFill("solid", fgColor="FEF3C7"), "preserved": PatternFill("solid", fgColor="F1F5F9")}
    for ci, w in enumerate([14, 10, 18, 36, 44, 14, 30], 1):
        c = ws.cell(1, ci); c.fill, c.font, c.alignment = h_fill, h_font, Alignment(vertical="center")
        ws.column_dimensions[idx_to_col(ci)].width = w
    for r_i, r in enumerate(rows, 2):
        sn, coord = r["locator"].rsplit("!", 1) if "!" in r["locator"] else ("", r["locator"])
        qa = json.loads(r["qa_json"] or "{}")
        note = "; ".join(qa.get("blockers", []) + qa.get("warnings", [])) or r["preserve_reason"]
        tgt = (r["tgt_text"] if (r["status"] in mf.DELIVERABLE_STATUSES and r["tgt_text"] is not None)
               else (r["src_text"] if not r["translatable"] else (f"[QA FAILED] {r['src_text']}" if r["status"] == "failed" else "")))
        ws.append([sn, coord, r["header_context"], r["src_text"], tgt, r["status"], note])
        rf = fills.get(r["status"])
        for ci in range(1, 8):
            c = ws.cell(r_i, ci); c.alignment = wrap
            if rf is not None: c.fill = rf
    ws.freeze_panes, ws.auto_filter.ref = "A2", f"A1:G{max(1, len(rows) + 1)}"
    ws2 = wb.create_sheet("汇总"); ws2.append(["项目", "值"])
    for ci, w in [(1, 24), (2, 42)]:
        ws2.cell(1, ci).fill, ws2.cell(1, ci).font = h_fill, h_font; ws2.column_dimensions[idx_to_col(ci)].width = w
    disp_ok = sum(1 for v in inspect_dispimg_ownership(xlsx_path).values() if _is_valid_media(v)) if xlsx_path.exists() else 0
    rich_ok = sum(1 for v in inspect_richdata_ownership(xlsx_path).values() if _is_valid_media(v)) if xlsx_path.exists() else 0
    for k, v in [("源文件", xlsx_path.name), ("目标语种", meta.get("target_lang", "en")), ("词库版本", meta.get("glossary_version", "none")),
                 ("DISPIMG 有效嵌图数", disp_ok), ("Excel 365 richData 有效图数", rich_ok), *summary["funnel"].items()]:
        ws2.append([k, v])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".idt_bi_", suffix=".xlsx", dir=str(out_path.parent)); os.close(fd); tmp_path = Path(tmp_name)
    try: wb.save(tmp_path); os.replace(tmp_path, out_path)
    except Exception: tmp_path.unlink(missing_ok=True); raise
    return {"out": str(out_path), "rows_exported": len(rows)}

def main() -> int:
    ap = argparse.ArgumentParser(description="Excel (.xlsx) 安全抽取、手术级回填与双语对照导出适配器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pe = sub.add_parser("extract")
    for a, kw in [("xlsx", {}), ("--db", {"required": True}), ("--packs", {"default": ""}), ("--target-lang", {"default": "en"}), ("--extra-terms", {"default": "{}"})]:
        pe.add_argument(a, **kw)
    for cmd in ("apply", "export-bilingual-xlsx"):
        ps = sub.add_parser(cmd)
        ps.add_argument("xlsx"); ps.add_argument("--db", required=True); ps.add_argument("--out", required=True)
    args = ap.parse_args()
    if args.cmd == "extract":
        res = extract_xlsx(Path(args.xlsx), Path(args.db), [Path(p) for p in args.packs.split(",") if p.strip()], args.target_lang, json.loads(args.extra_terms))
    elif args.cmd == "apply": res = apply_xlsx(Path(args.xlsx), Path(args.db), Path(args.out))
    else: res = export_bilingual_xlsx(Path(args.xlsx), Path(args.db), Path(args.out))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(main())
