#!/usr/bin/env python3
"""Word (.docx) 安全原样直翻适配器：extract 100% 标准库；apply 必须 lxml（同路径拒写/原子替换/保 mc:Ignorable/媒体/域/超链接/书签/SDT/Fallback）。"""
from __future__ import annotations

import argparse, copy, hashlib, json, os, re, shutil, subprocess, sys, tempfile, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import glossary_qa as gqa, manifest as mf, probe as pr  # noqa: E402

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
PURE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/.]{2,}$")
VERBAL_RE = re.compile(r"[A-Za-z\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff]")
INLINE_CONTAINERS = {"hyperlink", "ins", "smartTag"}
BARRIER_TAGS = {"fldSimple", "del", "drawing", "pict", "AlternateContent", "br", "tab", "cr", "sym", "object", "footnoteReference", "endnoteReference"}
SKIP_RPR_TAGS = {"rPrChange", "noProof", "lang"}
NOISE_TAGS = {"pPr", "proofErr", "permStart", "permEnd", "lastRenderedPageBreak", "commentRangeStart", "commentRangeEnd", "sdtPr", "sdtEndPr"}

_local = lambda t: (t.split("}", 1)[-1] if "}" in t else t) if isinstance(t, str) else ""
_attr = lambda el, n, d="": next((v for k, v in el.attrib.items() if _local(k) == n), d)
_xml_esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
_run_text = lambda r: "".join(c.text or "" for c in r if _local(c.tag) == "t")
_p_style = lambda p: next((_attr(s, "val") for c in p if _local(c.tag) == "pPr" for s in c if _local(s.tag) == "pStyle"), "")
_target_parts = lambda names: (["word/document.xml"] if "word/document.xml" in names else []) + sorted(
    n for n in names if re.fullmatch(r"word/(?:header|footer)\d*\.xml", n))

def _strip_tags(s: str) -> str:
    if "<r " not in s and "</r>" not in s: return s
    try: return "".join(ET.fromstring(f"<seg>{s}</seg>").itertext())
    except ET.ParseError: return re.sub(r"</?r[^>]*>", "", s)

def _norm_rpr(r_el) -> str:
    rpr = next((c for c in r_el if _local(c.tag) == "rPr"), None)
    return "" if rpr is None else json.dumps(sorted(
        (_local(c.tag), tuple(sorted((_local(k), v) for k, v in c.attrib.items())))
        for c in rpr if _local(c.tag) not in SKIP_RPR_TAGS), ensure_ascii=False)

def _analyze_paragraph(p_el, fld_state: list[int] | None = None) -> list[dict]:
    """按屏障切分子段：跨段持续追踪 fld_state，支持混合 Run（w:t 与 w:br/w:tab 共存）与行内 w:sdt 隔离。"""
    if fld_state is None: fld_state = [0]
    subsegs_raw, cur, bm, cid = [], [], [], [0]
    def flush() -> None:
        nonlocal cur
        if cur: subsegs_raw.append(cur); cur = []
    def walk(node, ckey: str, top_ref) -> None:
        for ch in node:
            lt, tref = _local(ch.tag), (ch if top_ref is None else top_ref)
            if lt in NOISE_TAGS: continue
            if lt == "bookmarkStart": bm.append(_attr(ch, "id", str(len(bm))))
            elif lt == "bookmarkEnd":
                bid = _attr(ch, "id")
                if bid in bm: bm.remove(bid)
                elif bm: bm.pop()
            elif lt in BARRIER_TAGS: flush()
            elif lt == "sdt":
                flush(); cid[0] += 1; sdt_key = f"sdt:{cid[0]}"
                for sc in ch:
                    if _local(sc.tag) == "sdtContent": walk(sc, sdt_key, tref)
                flush()
            elif lt in INLINE_CONTAINERS:
                cid[0] += 1; walk(ch, f"{lt}:{cid[0]}", tref)
            elif lt == "r":
                skey, bkey = _norm_rpr(ch), tuple(bm)
                for sc in ch:
                    slt = _local(sc.tag)
                    if slt == "rPr": continue
                    if slt == "fldChar":
                        ft = _attr(sc, "fldCharType")
                        if ft == "begin":
                            if fld_state[0] == 0: flush()
                            fld_state[0] += 1
                        elif ft == "end":
                            fld_state[0] = max(0, fld_state[0] - 1)
                            if fld_state[0] == 0: flush()
                        continue
                    if fld_state[0] > 0: continue
                    if slt == "t":
                        if cur and (cur[-1]["container"], cur[-1]["style"], cur[-1]["bm"]) == (ckey, skey, bkey):
                            cur[-1]["t_nodes"].append(sc)
                        else:
                            cur.append({"container": ckey, "style": skey, "bm": bkey, "t_nodes": [sc], "first_run": ch, "top_child": tref})
                    else:
                        flush()
    walk(p_el, "p", None); flush()
    analyzed = []
    for groups in subsegs_raw:
        for g in groups: g["text"] = "".join(t.text or "" for t in g["t_nodes"])
        if not "".join(g["text"] for g in groups).strip(): continue
        if len(groups) == 1:
            rpr = next((c for c in groups[0]["first_run"] if _local(c.tag) == "rPr"), None)
            analyzed.append({"groups": groups, "tagged_ids": [], "base_style": groups[0]["style"], "base_rpr": rpr})
            continue
        slen: dict[str, int] = {}
        for g in groups:
            if g["container"] == "p" and g["bm"] == ():
                slen[g["style"]] = slen.get(g["style"], 0) + len(g["text"].strip())
        base_style = max(slen, key=lambda k: (slen[k], k == "")) if slen else None
        base_rpr, tagged_ids, rid_n, prev_un = None, [], 0, False
        for g in groups:
            if base_style is not None and g["container"] == "p" and g["bm"] == () and g["style"] == base_style and not prev_un:
                g["tag_id"], prev_un = None, True
                base_rpr = base_rpr if base_rpr is not None else next((c for c in g["first_run"] if _local(c.tag) == "rPr"), None)
            else:
                rid_n += 1; g["tag_id"], prev_un = str(rid_n), False; tagged_ids.append(g["tag_id"])
        analyzed.append({"groups": groups, "tagged_ids": tagged_ids, "base_style": base_style, "base_rpr": base_rpr})
    return analyzed

def _iter_part_paragraphs(root, part_stem: str, include_textbox: bool):
    """遍历正文、嵌套表格、独立路径 w:sdt、页眉页脚与可选文本框（mc:AlternateContent 严禁进入 Fallback）。"""
    txbx_uid = [0]
    def walk_txbx(node, owner_loc: str):
        tb_i = [0]
        def rec(el):
            for ch in el:
                lt = _local(ch.tag)
                if lt == "Fallback": continue
                if lt == "txbxContent":
                    tb_i[0] += 1; txbx_uid[0] += 1
                    yield from walk_box(ch, f"{owner_loc}/txbx{tb_i[0]}", "textbox", "textbox", True, f"txbx:{txbx_uid[0]}")
                else:
                    yield from rec(ch)
        yield from rec(node)

    def walk_box(box, prefix: str, hctx: str, role: str, is_txbx: bool, story_id: str):
        p_i = tbl_i = sdt_i = 0
        for ch in box:
            lt = _local(ch.tag)
            if lt == "p":
                p_i += 1
                loc, ps = (f"{prefix}/p{p_i}" if prefix else f"{part_stem}#p{p_i}"), _p_style(ch)
                yield (loc, hctx or ps or part_stem, role or ps or "paragraph", ch, is_txbx, story_id)
                if include_textbox: yield from walk_txbx(ch, loc)
            elif lt == "sdt":
                sdt_i += 1
                s_pre = f"{prefix}/sdt{sdt_i}" if prefix else f"{part_stem}#sdt{sdt_i}"
                for sc in ch:
                    if _local(sc.tag) == "sdtContent":
                        yield from walk_box(sc, s_pre, hctx or "sdt", role or "sdt", is_txbx, story_id)
            elif lt == "tbl":
                tbl_i += 1
                tpre, col_h = (f"{prefix}/tbl{tbl_i}" if prefix else f"{part_stem}#tbl{tbl_i}"), {}
                for r_i, tr in enumerate((x for x in ch if _local(x.tag) == "tr"), 1):
                    for c_i, tc in enumerate((x for x in tr if _local(x.tag) == "tc"), 1):
                        if r_i == 1:
                            ht = " ".join("".join(_run_text(r) for r in p if _local(r.tag) == "r")
                                          for p in tc if _local(p.tag) == "p").strip()
                            if ht: col_h[c_i] = ht
                        yield from walk_box(tc, f"{tpre}/r{r_i}/c{c_i}", col_h.get(c_i, f"tbl_col_{c_i}"),
                                            "table_header" if r_i == 1 else "table_cell", is_txbx, story_id)
            elif lt in ("body", "hdr", "ftr"):
                yield from walk_box(ch, prefix, hctx, role, is_txbx, story_id)
    yield from walk_box(root, "", "", "", False, "main")

def _build_subseg_texts(sub: dict, engine: gqa.GlossaryEngine, translatable: bool) -> tuple[str, str, str, dict[str, str]]:
    plain = "".join(g["text"] for g in sub["groups"])
    if not sub["tagged_ids"]:
        masked, dnt = engine.mask_dnt(plain) if translatable else (plain, {})
        return plain, plain, masked, dnt
    dnt, pid, raw_p, msk_p = {}, 0, [], []
    for g in sub["groups"]:
        esc_raw = _xml_esc(g["text"])
        if translatable:
            cm, cmap = engine.mask_dnt(g["text"]); parts = []
            for tok in re.split(r'(<x id="P\d+"/>)', cm):
                if (m := re.fullmatch(r'<x id="(P\d+)"/>', tok)):
                    pid += 1; dnt[f"P{pid}"] = cmap[m.group(1)]; parts.append(f'<x id="P{pid}"/>')
                else: parts.append(_xml_esc(tok))
            esc_msk = "".join(parts)
        else: esc_msk = esc_raw
        tid = g.get("tag_id")
        raw_p.append(f'<r id="{tid}">{esc_raw}</r>' if tid else esc_raw)
        msk_p.append(f'<r id="{tid}">{esc_msk}</r>' if tid else esc_msk)
    return plain, "".join(raw_p), "".join(msk_p), dnt

def extract_docx(
    docx_path: Path, db_path: Path, pack_paths: list[Path],
    target_lang: str = "en", extra_terms: dict[str, str] | None = None, include_textbox: bool = False,
) -> dict:
    extra_terms, src_abs = extra_terms or {}, str(docx_path.resolve())
    engine, fhash, ts = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms), pr.sha256_file(docx_path), mf.now_iso()
    conn = mf.open_db(db_path, init=True)
    mf.assert_single_source(conn, fhash, src_abs)
    mf.store_glossary_snapshot(conn, pack_paths, extra_terms)
    mf.invalidate_on_glossary_change(conn, engine.version_tag)
    node_map, seen_locs = {}, set()
    stats = {"extracted": 0, "translatable": 0, "preserved_locked": 0, "textbox_items": 0, "styled_items": 0}
    with zipfile.ZipFile(docx_path, "r") as zf:
        for part in _target_parts(set(zf.namelist())):
            root, fld_states = ET.fromstring(zf.read(part)), {}
            for p_loc, hctx, role, p_el, is_txbx, story_id in _iter_part_paragraphs(root, Path(part).stem, include_textbox):
                subsegs = _analyze_paragraph(p_el, fld_states.setdefault(story_id, [0]))
                for s_i, sub in enumerate(subsegs, 1):
                    loc = f"{p_loc}/s{s_i}" if len(subsegs) > 1 else p_loc
                    if loc in seen_locs:
                        conn.close(); raise RuntimeError(f"发现重复定位符 {loc}，拒绝写入以防串段！")
                    seen_locs.add(loc)
                    plain = "".join(g["text"] for g in sub["groups"]); st = plain.strip()
                    tr, reason = ((0, "pure_code_locked") if PURE_CODE_RE.match(st) else
                                  (0, "non_verbal_locked") if not VERBAL_RE.search(st) else (1, ""))
                    _, src_text, src_masked, dnt = _build_subseg_texts(sub, engine, bool(tr))
                    if tr and dnt and not VERBAL_RE.search(re.sub(r'<x id="P\d+"/>|</?r[^>]*>', "", src_masked)):
                        tr, reason = 0, "dnt_only_locked"
                    matched = engine.match_terms(plain, target_lang=target_lang) if tr else []
                    ckey = mf.make_cache_key(src_text, target_lang, hctx, role, engine.version_tag)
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
                        (f"{docx_path.name}#{loc}", src_abs, fhash, loc, hctx, role, src_text, src_masked,
                         json.dumps(dnt, ensure_ascii=False), json.dumps(matched, ensure_ascii=False),
                         tr, reason, ckey, engine.version_tag, "pending" if tr else "preserved", ts),
                    )
                    node_map[loc] = {"part": part, "tagged_ids": sub["tagged_ids"], "groups": len(sub["groups"]), "textbox": is_txbx}
                    stats["extracted"] += 1; stats["translatable" if tr else "preserved_locked"] += 1
                    stats["textbox_items"] += int(is_txbx); stats["styled_items"] += int(bool(sub["tagged_ids"]))
    mf.set_meta(conn, {
        "source_file": src_abs, "source_sha256": fhash, "target_lang": target_lang,
        "glossary_version": engine.version_tag, "pack_paths": ",".join(str(p) for p in pack_paths),
        "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False),
        "include_textbox": "1" if include_textbox else "0", "docx_node_map": json.dumps(node_map, ensure_ascii=False),
    })
    conn.close()
    return stats

def _set_group_text(t_nodes: list, text: str) -> None:
    for idx, ch in enumerate(t_nodes):
        ch.text = text if idx == 0 else ""
        if idx == 0 and text and (text != text.strip() or "  " in text):
            ch.set(XML_SPACE, "preserve")

def _apply_subseg(p_el, sub: dict, tgt_text: str, src_masked: str, tgt_masked: str, dnt_vals: list[str], etree) -> tuple[bool, str]:
    groups, tagged_ids = sub["groups"], sub["tagged_ids"]
    orig_vis = gqa.strip_invisible("".join(g["text"] for g in groups))
    if not tagged_ids:
        if "<r " in tgt_text or "</r>" in tgt_text: return False, "unexpected_r_tag_in_plain_paragraph"
        if orig_vis and not gqa.strip_invisible(tgt_text): return False, "empty_visible_translation"
        if gqa.has_translatable_body(src_masked, dnt_vals) and not (
            (gqa.has_translatable_body(tgt_masked, dnt_vals) if "<x " in src_masked else True)
            and gqa.has_translatable_body(tgt_text, dnt_vals)
        ):
            return False, "missing_translatable_body"
        _set_group_text(groups[0]["t_nodes"], tgt_text)
        return True, ""
    s_ok, s_bind = gqa._normalize_xml_bindings(src_masked)
    t_ok, t_bind = gqa._normalize_xml_bindings(tgt_masked)
    if not t_ok or (s_ok and sorted(s_bind) != sorted(t_bind)): return False, "r_x_binding_validation_failed"
    try: seg_root = ET.fromstring(f"<seg>{tgt_text}</seg>")
    except ET.ParseError: return False, "tgt_r_tag_xml_malformed"
    if orig_vis and not gqa.strip_invisible("".join(seg_root.itertext())): return False, "empty_visible_translation"
    if gqa.has_translatable_body(src_masked, dnt_vals) and not (
        (gqa.has_translatable_body(tgt_masked, dnt_vals) if "<x " in src_masked else True)
        and gqa.has_translatable_body(tgt_text, dnt_vals)
    ):
        return False, "missing_translatable_body"
    children = list(seg_root)
    if any(ch.tag != "r" or len(ch) > 0 for ch in children): return False, "unexpected_or_nested_tag_in_tgt"
    got_ids = [ch.attrib.get("id", "") for ch in children]
    if got_ids != tagged_ids: return False, f"r_id_sequence_mismatch(expected={tagged_ids},got={got_ids})"
    tpos = [i for i, g in enumerate(groups) if g.get("tag_id") is not None]
    slots = [seg_root.text or ""] + [ch.tail or "" for ch in children]
    writes, inserts = [(groups[gi]["t_nodes"], ch.text or "") for gi, ch in zip(tpos, children)], []
    for s_i, stxt in enumerate(slots):
        pgi, ngi = (tpos[s_i - 1] if s_i > 0 else -1), (tpos[s_i] if s_i < len(tpos) else len(groups))
        un = [gi for gi in range(pgi + 1, ngi) if groups[gi].get("tag_id") is None]
        if un: writes.append((groups[un[0]]["t_nodes"], stxt))
        elif stxt:
            if sub["base_style"] is not None:
                if pgi >= 0 and ngi < len(groups) and groups[pgi]["top_child"] is groups[ngi]["top_child"]:
                    anc = groups[ngi]["first_run"]; inserts.append((anc.getparent(), anc, True, stxt))
                else:
                    inserts.append((p_el, groups[ngi]["top_child"] if ngi < len(groups) else groups[pgi]["top_child"], ngi < len(groups), stxt))
            elif stxt.isspace():
                ti = max(0, s_i - 1)
                writes[ti] = (writes[ti][0], (stxt + writes[ti][1]) if s_i == 0 else (writes[ti][1] + stxt))
            else: return False, "stray_text_without_base_style"
    for t_nodes, txt in writes: _set_group_text(t_nodes, txt)
    for parent, anchor, before, txt in reversed(inserts):
        nr = etree.Element(f"{{{W_NS}}}r")
        if sub["base_rpr"] is not None: nr.append(copy.deepcopy(sub["base_rpr"]))
        te = etree.SubElement(nr, f"{{{W_NS}}}t")
        if txt and (txt != txt.strip() or "  " in txt): te.set(XML_SPACE, "preserve")
        te.text = txt
        parent.insert(list(parent).index(anchor) + (0 if before else 1), nr)
    return True, ""

_norm_ws = lambda s: re.sub(r"\s+", " ", s).strip()

def _sync_fallbacks(root, applied_choice: dict, choice_orig_texts: dict, etree) -> tuple[int, list[dict]]:
    """严格 1-to-1 核对全文本框每段原文与保护编码位置一致后再同步 Choice→Fallback；任一段错位即整框保留并告警。"""
    synced, warnings = 0, []
    for ac in (el for el in root.iter() if _local(el.tag) == "AlternateContent"):
        ch_el = next((c for c in ac if _local(c.tag) == "Choice"), None)
        fb_el = next((c for c in ac if _local(c.tag) == "Fallback"), None)
        if ch_el is None or fb_el is None: continue
        ch_ps = [p for tb in ch_el.iter() if _local(tb.tag) == "txbxContent" for p in tb.iter() if _local(p.tag) == "p"]
        fb_ps = [p for tb in fb_el.iter() if _local(tb.tag) == "txbxContent" for p in tb.iter() if _local(p.tag) == "p"]
        if not any(cp in applied_choice for cp in ch_ps): continue
        if len(ch_ps) != len(fb_ps):
            warnings.append({"reason": "fallback_paragraph_count_mismatch", "choice_ps": len(ch_ps), "fallback_ps": len(fb_ps)})
            continue
        fb_fld, fb_subs_all, mismatch = [0], [], None
        for idx, (cp, fp) in enumerate(zip(ch_ps, fb_ps), 1):
            fb_subs = _analyze_paragraph(fp, fb_fld)
            fb_subs_all.append(fb_subs)
            ch_orig = choice_orig_texts.get(cp, [])
            fb_orig = [_norm_ws("".join(g["text"] for g in s["groups"])) for s in fb_subs]
            if ch_orig != fb_orig:
                mismatch = {"reason": "fallback_content_mismatch", "paragraph_index": idx, "choice_orig": ch_orig, "fallback_orig": fb_orig}
                break
        if mismatch is not None:
            warnings.append(mismatch)
            continue
        for cp, fp, fb_subs in zip(ch_ps, fb_ps, fb_subs_all):
            info = applied_choice.get(cp)
            if not info: continue
            ok_all = True
            for s_i, entry in info["by_idx"].items():
                fb_sub = fb_subs[s_i - 1]
                if fb_sub["tagged_ids"]:
                    ok, rsn = _apply_subseg(fp, fb_sub, *entry, etree)
                    if not ok: ok_all = False; warnings.append({"reason": f"fallback_apply_failed:{rsn}", "subseg": s_i})
                else:
                    vis = _strip_tags(entry[0])
                    if not gqa.strip_invisible(vis) or (gqa.has_translatable_body(entry[1], entry[3]) and not gqa.has_translatable_body(vis, entry[3])):
                        ok_all = False; warnings.append({"reason": "fallback_empty_or_missing_body", "subseg": s_i})
                    else: _set_group_text(fb_sub["groups"][0]["t_nodes"], vis)
            if ok_all: synced += 1
    return synced, warnings

def _snapshot_invariants(docx_path: Path, etree) -> dict:
    instrs, media, links, bms, ign = {}, {}, {}, {}, {}
    with zipfile.ZipFile(docx_path, "r") as zf:
        targets = set(_target_parts(set(zf.namelist())))
        for name in sorted(zf.namelist()):
            data = zf.read(name)
            if name.startswith("word/media/"): media[name] = hashlib.sha256(data).hexdigest()
            elif name.endswith((".xml", ".rels")):
                root = etree.fromstring(data)
                if name in targets:
                    instrs[name] = [el.text or "" for el in root.iter() if _local(el.tag) == "instrText"]
                    links[name] = [tuple(sorted(el.attrib.items())) for el in root.iter() if _local(el.tag) == "hyperlink"]
                    bms[name] = [tuple(sorted(el.attrib.items())) for el in root.iter() if _local(el.tag) == "bookmarkStart"]
                    if (iv := root.attrib.get(f"{{{MC_NS}}}Ignorable")):
                        ign[name] = (iv, sorted(p for p in iv.split() if p in (root.nsmap or {})))
    return {"instrs": instrs, "media": media, "links": links, "bms": bms, "ignorable": ign}

def _verify_libreoffice(docx_path: Path) -> dict:
    soffice = shutil.which("soffice") or shutil.which("libreoffice") or ("/opt/homebrew/bin/soffice" if Path("/opt/homebrew/bin/soffice").exists() else None)
    if not soffice: return {"status": "skipped_no_soffice"}
    tmp = Path(tempfile.mkdtemp(prefix="idt_lo_", dir="/tmp"))
    try:
        out_dir = tmp / "pdf"; out_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run([soffice, f"-env:UserInstallation=file://{tmp / 'profile'}", "--headless", "--norestore",
                               "--convert-to", "pdf", "--outdir", str(out_dir), str(docx_path)],
                              capture_output=True, text=True, timeout=60)
        pdf = out_dir / f"{docx_path.stem}.pdf"
        if proc.returncode != 0 or not pdf.exists() or pdf.stat().st_size == 0:
            raise RuntimeError(f"LibreOffice 转 PDF 校验失败 rc={proc.returncode}: {proc.stderr.strip()}")
        return {"status": "ok", "pdf_bytes": pdf.stat().st_size}
    finally: shutil.rmtree(tmp, ignore_errors=True)

def apply_docx(docx_path: Path, db_path: Path, out_path: Path, verify_libreoffice: bool = False) -> dict:
    try: from lxml import etree  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 lxml，严禁使用标准库 ElementTree 回写 Word（会丢失 mc:Ignorable 命名空间）。") from exc
    mf.assert_safe_output_path(docx_path, out_path)
    fhash = pr.sha256_file(docx_path)
    conn = mf.open_db(db_path); meta = mf.get_meta(conn)
    if meta.get("source_sha256") != fhash:
        conn.close(); raise RuntimeError("输入 Word 文件指纹与建单时不一致，拒绝回填！")
    ph, gver = ",".join("?" for _ in mf.DELIVERABLE_STATUSES), meta.get("glossary_version", "")
    rows = conn.execute(
        f"SELECT locator, src_masked, tgt_masked, tgt_text, dnt_map_json FROM items WHERE file_hash=? AND translatable=1 AND status IN ({ph}) AND (glossary_version='' OR glossary_version=?)",
        (fhash, *mf.DELIVERABLE_STATUSES, gver),
    ).fetchall()
    conn.close()
    trans = {r["locator"]: (r["tgt_text"], r["src_masked"], r["tgt_masked"] or "", list(json.loads(r["dnt_map_json"] or "{}").values()))
             for r in rows if r["tgt_text"] is not None}
    inc_txbx, before_inv = meta.get("include_textbox") == "1", _snapshot_invariants(docx_path, etree)
    applied, fb_synced, fb_warnings, skipped, modified = 0, 0, [], [], {}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".idt_docx_", suffix=".docx", dir=str(out_path.parent)); os.close(fd); tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(docx_path, "r") as zin:
            for part in _target_parts(set(zin.namelist())):
                root, changed, choice_ps, choice_orig, fld_states = etree.fromstring(zin.read(part)), False, {}, {}, {}
                for p_loc, _h, _r, p_el, is_txbx, story_id in _iter_part_paragraphs(root, Path(part).stem, inc_txbx):
                    subsegs = _analyze_paragraph(p_el, fld_states.setdefault(story_id, [0]))
                    if is_txbx:
                        choice_orig[p_el] = [_norm_ws("".join(g["text"] for g in s["groups"])) for s in subsegs]
                    p_by_idx: dict[int, tuple] = {}
                    for s_i, sub in enumerate(subsegs, 1):
                        loc = f"{p_loc}/s{s_i}" if len(subsegs) > 1 else p_loc
                        if loc not in trans: continue
                        ok, reason = _apply_subseg(p_el, sub, *trans[loc], etree)
                        if ok:
                            applied, changed = applied + 1, True
                            if is_txbx: p_by_idx[s_i] = trans[loc]
                        else: skipped.append({"locator": loc, "reason": reason})
                    if is_txbx and p_by_idx:
                        choice_ps[p_el] = {"total_subs": len(subsegs), "by_idx": p_by_idx}
                if inc_txbx and choice_ps:
                    s_cnt, s_warn = _sync_fallbacks(root, choice_ps, choice_orig, etree)
                    fb_synced += s_cnt; fb_warnings.extend(s_warn)
                if changed: modified[part] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist(): zout.writestr(item, modified.get(item.filename, zin.read(item.filename)))
        after_inv = _snapshot_invariants(tmp_path, etree)
        for k, lbl in [("instrs", "域代码 instrText"), ("media", "word/media"), ("links", "超链接"), ("bms", "书签"), ("ignorable", "mc:Ignorable")]:
            if before_inv[k] != after_inv[k]: raise RuntimeError(f"写后强验收失败：{lbl} 被意外修改！")
        lo_res = _verify_libreoffice(tmp_path) if verify_libreoffice else None
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True); raise
    res = {"out": str(out_path), "segments_applied": applied, "skipped": skipped, "textbox_fallbacks_synced": fb_synced,
           "textbox_fallback_warnings": fb_warnings, "fields_verified": sum(len(v) for v in after_inv["instrs"].values()),
           "media_verified": len(after_inv["media"]), "mc_ignorable_parts_verified": len(after_inv["ignorable"])}
    if lo_res is not None: res["libreoffice_verify"] = lo_res
    return res

def main() -> int:
    ap = argparse.ArgumentParser(description="Word (.docx) 安全抽取与手术级回填适配器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pe = sub.add_parser("extract")
    for a, kw in [("docx", {}), ("--db", {"required": True}), ("--packs", {"default": ""}),
                  ("--target-lang", {"default": "en"}), ("--extra-terms", {"default": "{}"}), ("--include-textbox", {"action": "store_true"})]:
        pe.add_argument(a, **kw)
    pa = sub.add_parser("apply")
    for a, kw in [("docx", {}), ("--db", {"required": True}), ("--out", {"required": True}), ("--verify-libreoffice", {"action": "store_true"})]:
        pa.add_argument(a, **kw)
    args = ap.parse_args()
    res = (extract_docx(Path(args.docx), Path(args.db), [Path(p) for p in args.packs.split(",") if p.strip()],
                        args.target_lang, json.loads(args.extra_terms), include_textbox=args.include_textbox)
           if args.cmd == "extract" else apply_docx(Path(args.docx), Path(args.db), Path(args.out), verify_libreoffice=args.verify_libreoffice))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(main())
