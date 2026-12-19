#!/usr/bin/env python3
"""Word (.docx) 安全原样直翻适配器：extract 100% 标准库；apply 必须 lxml（保 mc:Ignorable/媒体/域/超链接/书签/Fallback）。"""
from __future__ import annotations

import argparse, copy, hashlib, json, re, shutil, subprocess, sys, tempfile, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import glossary_qa as gqa, manifest as mf, probe as pr  # noqa: E402

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
PURE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-_/.]{2,}$")
VERBAL_RE = re.compile(r"[A-Za-z\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff]")
INLINE_CONTAINERS = {"hyperlink", "ins", "smartTag", "sdt", "sdtContent"}
BARRIER_TAGS = {"fldSimple", "del", "drawing", "pict", "AlternateContent", "br", "tab", "cr", "sym", "object", "footnoteReference", "endnoteReference"}
SKIP_RPR_TAGS = {"rPrChange", "noProof", "lang"}
NOISE_TAGS = {"pPr", "proofErr", "permStart", "permEnd", "lastRenderedPageBreak", "commentRangeStart", "commentRangeEnd"}

_local = lambda t: (t.split("}", 1)[-1] if "}" in t else t) if isinstance(t, str) else ""
_attr = lambda el, n, d="": next((v for k, v in el.attrib.items() if _local(k) == n), d)
_xml_esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
_run_text = lambda r: "".join(c.text or "" for c in r if _local(c.tag) == "t")
_p_style = lambda p: next((_attr(s, "val") for c in p if _local(c.tag) == "pPr" for s in c if _local(s.tag) == "pStyle"), "")
_target_parts = lambda names: (["word/document.xml"] if "word/document.xml" in names else []) + sorted(
    n for n in names if re.fullmatch(r"word/(?:header|footer)\d*\.xml", n))

def _strip_tags(s: str) -> str:
    if "<r " not in s and "</r>" not in s:
        return s
    try: return "".join(ET.fromstring(f"<seg>{s}</seg>").itertext())
    except ET.ParseError: return re.sub(r"</?r[^>]*>", "", s)

def _norm_rpr(r_el) -> str:
    rpr = next((c for c in r_el if _local(c.tag) == "rPr"), None)
    return "" if rpr is None else json.dumps(sorted(
        (_local(c.tag), tuple(sorted((_local(k), v) for k, v in c.attrib.items())))
        for c in rpr if _local(c.tag) not in SKIP_RPR_TAGS), ensure_ascii=False)

def _analyze_paragraph(p_el) -> list[dict]:
    """按屏障切分子段，合并等价碎片 Run 并为跨样式/超链接/书签/修订分配 <r id>。"""
    subsegs_raw, cur, fld, bm, cid = [], [], 0, [], [0]
    def flush() -> None:
        nonlocal cur
        if cur:
            subsegs_raw.append(cur); cur = []
    def walk(node, ckey: str, top_ref) -> None:
        nonlocal fld
        for ch in node:
            lt, tref = _local(ch.tag), (ch if top_ref is None else top_ref)
            if lt in NOISE_TAGS: continue
            if lt == "bookmarkStart": bm.append(_attr(ch, "id", str(len(bm))))
            elif lt == "bookmarkEnd":
                bid = _attr(ch, "id")
                if bid in bm: bm.remove(bid)
                elif bm: bm.pop()
            elif lt in BARRIER_TAGS: flush()
            elif lt in INLINE_CONTAINERS:
                if fld == 0:
                    cid[0] += 1
                    walk(ch, ckey if lt in ("sdt", "sdtContent") else f"{lt}:{cid[0]}", tref)
            elif lt == "r":
                r_tags = {_local(sc.tag) for sc in ch}
                for sc in ch:
                    if _local(sc.tag) == "fldChar":
                        ft = _attr(sc, "fldCharType")
                        if ft == "begin":
                            if fld == 0: flush()
                            fld += 1
                        elif ft == "end": fld = max(0, fld - 1)
                if fld > 0: continue
                if r_tags - {"rPr", "t"}: flush(); continue
                if "t" not in r_tags: continue
                skey, bkey = _norm_rpr(ch), tuple(bm)
                if cur and (cur[-1]["container"], cur[-1]["style"], cur[-1]["bm"]) == (ckey, skey, bkey):
                    cur[-1]["runs"].append(ch)
                else:
                    cur.append({"container": ckey, "style": skey, "bm": bkey, "runs": [ch], "top_child": tref})
    walk(p_el, "p", None); flush()
    analyzed = []
    for groups in subsegs_raw:
        for g in groups:
            g["text"] = "".join(_run_text(r) for r in g["runs"])
        if not "".join(g["text"] for g in groups).strip():
            continue
        if len(groups) == 1:
            rpr = next((c for c in groups[0]["runs"][0] if _local(c.tag) == "rPr"), None)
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
                base_rpr = base_rpr if base_rpr is not None else next((c for c in g["runs"][0] if _local(c.tag) == "rPr"), None)
            else:
                rid_n += 1; g["tag_id"], prev_un = str(rid_n), False; tagged_ids.append(g["tag_id"])
        analyzed.append({"groups": groups, "tagged_ids": tagged_ids, "base_style": base_style, "base_rpr": base_rpr})
    return analyzed

def _iter_part_paragraphs(root, part_stem: str, include_textbox: bool):
    """遍历正文、嵌套表格、页眉页脚与可选文本框（mc:AlternateContent 严禁进入 Fallback）。"""
    def walk_txbx(node, owner_loc: str):
        tb_i = [0]
        def rec(el):
            for ch in el:
                lt = _local(ch.tag)
                if lt == "Fallback":
                    continue
                if lt == "txbxContent":
                    tb_i[0] += 1
                    yield from walk_box(ch, f"{owner_loc}/txbx{tb_i[0]}", "textbox", "textbox", True)
                else:
                    yield from rec(ch)
        yield from rec(node)

    def walk_box(box, prefix: str, hctx: str, role: str, is_txbx: bool):
        p_i = tbl_i = 0
        for ch in box:
            lt = _local(ch.tag)
            if lt == "p":
                p_i += 1
                loc, ps = (f"{prefix}/p{p_i}" if prefix else f"{part_stem}#p{p_i}"), _p_style(ch)
                yield (loc, hctx or ps or part_stem, role or ps or "paragraph", ch, is_txbx)
                if include_textbox:
                    yield from walk_txbx(ch, loc)
            elif lt == "tbl":
                tbl_i += 1
                tpre, col_h = (f"{prefix}/tbl{tbl_i}" if prefix else f"{part_stem}#tbl{tbl_i}"), {}
                for r_i, tr in enumerate((x for x in ch if _local(x.tag) == "tr"), 1):
                    for c_i, tc in enumerate((x for x in tr if _local(x.tag) == "tc"), 1):
                        if r_i == 1:
                            ht = " ".join("".join(_run_text(r) for r in p if _local(r.tag) == "r")
                                          for p in tc if _local(p.tag) == "p").strip()
                            if ht:
                                col_h[c_i] = ht
                        yield from walk_box(tc, f"{tpre}/r{r_i}/c{c_i}", col_h.get(c_i, f"tbl_col_{c_i}"),
                                            "table_header" if r_i == 1 else "table_cell", is_txbx)
            elif lt in ("body", "hdr", "ftr", "sdt", "sdtContent"):
                yield from walk_box(ch, prefix, hctx, role, is_txbx)
    yield from walk_box(root, "", "", "", False)

def _build_subseg_texts(sub: dict, engine: gqa.GlossaryEngine, translatable: bool) -> tuple[str, str, str, dict[str, str]]:
    plain = "".join(g["text"] for g in sub["groups"])
    if not sub["tagged_ids"]:
        masked, dnt = engine.mask_dnt(plain) if translatable else (plain, {})
        return plain, plain, masked, dnt
    dnt, pid, raw_p, msk_p = {}, 0, [], []
    for g in sub["groups"]:
        esc_raw = _xml_esc(g["text"])
        if translatable:
            cm, cmap = engine.mask_dnt(g["text"])
            parts = []
            for tok in re.split(r'(<x id="P\d+"/>)', cm):
                if (m := re.fullmatch(r'<x id="(P\d+)"/>', tok)):
                    pid += 1; dnt[f"P{pid}"] = cmap[m.group(1)]; parts.append(f'<x id="P{pid}"/>')
                else:
                    parts.append(_xml_esc(tok))
            esc_msk = "".join(parts)
        else:
            esc_msk = esc_raw
        tid = g.get("tag_id")
        raw_p.append(f'<r id="{tid}">{esc_raw}</r>' if tid else esc_raw)
        msk_p.append(f'<r id="{tid}">{esc_msk}</r>' if tid else esc_msk)
    return plain, "".join(raw_p), "".join(msk_p), dnt

def extract_docx(
    docx_path: Path, db_path: Path, pack_paths: list[Path],
    target_lang: str = "en", extra_terms: dict[str, str] | None = None, include_textbox: bool = False,
) -> dict:
    extra_terms = extra_terms or {}
    engine, fhash, ts = gqa.GlossaryEngine(pack_paths, extra_terms=extra_terms), pr.sha256_file(docx_path), mf.now_iso()
    conn = mf.open_db(db_path, init=True)
    node_map, stats = {}, {"extracted": 0, "translatable": 0, "preserved_locked": 0, "textbox_items": 0, "styled_items": 0}
    with zipfile.ZipFile(docx_path, "r") as zf:
        for part in _target_parts(set(zf.namelist())):
            root = ET.fromstring(zf.read(part))
            for p_loc, hctx, role, p_el, is_txbx in _iter_part_paragraphs(root, Path(part).stem, include_textbox):
                subsegs = _analyze_paragraph(p_el)
                for s_i, sub in enumerate(subsegs, 1):
                    loc = f"{p_loc}/s{s_i}" if len(subsegs) > 1 else p_loc
                    plain = "".join(g["text"] for g in sub["groups"])
                    st = plain.strip()
                    tr, reason = ((0, "pure_code_locked") if PURE_CODE_RE.match(st) else
                                  (0, "non_verbal_locked") if not VERBAL_RE.search(st) else (1, ""))
                    _, src_text, src_masked, dnt = _build_subseg_texts(sub, engine, bool(tr))
                    if tr and dnt and not VERBAL_RE.search(re.sub(r'<x id="P\d+"/>|</?r[^>]*>', "", src_masked)):
                        tr, reason = 0, "dnt_only_locked"
                    matched = engine.match_terms(plain) if tr else []
                    ckey = mf.make_cache_key(src_text, target_lang, hctx, role, engine.version_tag)
                    conn.execute(
                        "INSERT INTO items(item_id,file_path,file_hash,locator,header_context,column_role,src_text,src_masked,"
                        "dnt_map_json,matched_terms_json,translatable,preserve_reason,cache_key,status,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                        "header_context=excluded.header_context,column_role=excluded.column_role,src_text=excluded.src_text,"
                        "src_masked=excluded.src_masked,dnt_map_json=excluded.dnt_map_json,matched_terms_json=excluded.matched_terms_json,"
                        "cache_key=excluded.cache_key,status=CASE WHEN items.cache_key=excluded.cache_key AND items.status='done' "
                        "THEN 'done' ELSE excluded.status END,updated_at=excluded.updated_at",
                        (f"{docx_path.name}#{loc}", str(docx_path), fhash, loc, hctx, role, src_text, src_masked,
                         json.dumps(dnt, ensure_ascii=False), json.dumps(matched, ensure_ascii=False),
                         tr, reason, ckey, "pending" if tr else "preserved", ts),
                    )
                    node_map[loc] = {"part": part, "tagged_ids": sub["tagged_ids"], "groups": len(sub["groups"]), "textbox": is_txbx}
                    stats["extracted"] += 1; stats["translatable" if tr else "preserved_locked"] += 1
                    stats["textbox_items"] += int(is_txbx); stats["styled_items"] += int(bool(sub["tagged_ids"]))
    mf.set_meta(conn, {
        "source_file": str(docx_path), "source_sha256": fhash, "target_lang": target_lang,
        "glossary_version": engine.version_tag, "pack_paths": ",".join(str(p) for p in pack_paths),
        "extra_terms_json": json.dumps(extra_terms, ensure_ascii=False),
        "include_textbox": "1" if include_textbox else "0", "docx_node_map": json.dumps(node_map, ensure_ascii=False),
    })
    conn.close()
    return stats

def _set_group_text(runs: list, text: str) -> None:
    done = False
    for r in runs:
        for ch in r:
            if _local(ch.tag) == "t":
                ch.text = text if not done else ""
                if not done and text and (text != text.strip() or "  " in text):
                    ch.set(XML_SPACE, "preserve")
                done = True

def _apply_subseg(p_el, sub: dict, tgt_text: str, src_masked: str, tgt_masked: str, etree) -> tuple[bool, str]:
    groups, tagged_ids = sub["groups"], sub["tagged_ids"]
    if not tagged_ids:
        if "<r " in tgt_text or "</r>" in tgt_text:
            return False, "unexpected_r_tag_in_plain_paragraph"
        _set_group_text(groups[0]["runs"], tgt_text)
        return True, ""
    s_ok, s_bind = gqa._normalize_xml_bindings(src_masked)
    t_ok, t_bind = gqa._normalize_xml_bindings(tgt_masked)
    if not t_ok or (s_ok and sorted(s_bind) != sorted(t_bind)):
        return False, "r_x_binding_validation_failed"
    try: seg_root = ET.fromstring(f"<seg>{tgt_text}</seg>")
    except ET.ParseError: return False, "tgt_r_tag_xml_malformed"
    children = list(seg_root)
    if any(ch.tag != "r" or len(ch) > 0 for ch in children):
        return False, "unexpected_or_nested_tag_in_tgt"
    got_ids = [ch.attrib.get("id", "") for ch in children]
    if got_ids != tagged_ids:
        return False, f"r_id_sequence_mismatch(expected={tagged_ids},got={got_ids})"
    tpos = [i for i, g in enumerate(groups) if g.get("tag_id") is not None]
    slots = [seg_root.text or ""] + [ch.tail or "" for ch in children]
    writes, inserts = [(groups[gi]["runs"], ch.text or "") for gi, ch in zip(tpos, children)], []
    for s_i, stxt in enumerate(slots):
        pgi, ngi = (tpos[s_i - 1] if s_i > 0 else -1), (tpos[s_i] if s_i < len(tpos) else len(groups))
        un = [gi for gi in range(pgi + 1, ngi) if groups[gi].get("tag_id") is None]
        if un:
            writes.append((groups[un[0]]["runs"], stxt))
        elif stxt:
            if sub["base_style"] is not None:
                if pgi >= 0 and ngi < len(groups) and groups[pgi]["top_child"] is groups[ngi]["top_child"]:
                    anc = groups[ngi]["runs"][0]
                    inserts.append((anc.getparent(), anc, True, stxt))
                else:
                    inserts.append((p_el, groups[ngi]["top_child"] if ngi < len(groups) else groups[pgi]["top_child"], ngi < len(groups), stxt))
            elif stxt.isspace():
                ti = max(0, s_i - 1)
                writes[ti] = (writes[ti][0], (stxt + writes[ti][1]) if s_i == 0 else (writes[ti][1] + stxt))
            else:
                return False, "stray_text_without_base_style"
    for runs, txt in writes:
        _set_group_text(runs, txt)
    for parent, anchor, before, txt in reversed(inserts):
        nr = etree.Element(f"{{{W_NS}}}r")
        if sub["base_rpr"] is not None:
            nr.append(copy.deepcopy(sub["base_rpr"]))
        te = etree.SubElement(nr, f"{{{W_NS}}}t")
        if txt and (txt != txt.strip() or "  " in txt):
            te.set(XML_SPACE, "preserve")
        te.text = txt
        parent.insert(list(parent).index(anchor) + (0 if before else 1), nr)
    return True, ""

def _sync_fallbacks(root, applied_choice: dict, etree) -> int:
    synced = 0
    for ac in (el for el in root.iter() if _local(el.tag) == "AlternateContent"):
        ch_el = next((c for c in ac if _local(c.tag) == "Choice"), None)
        fb_el = next((c for c in ac if _local(c.tag) == "Fallback"), None)
        if ch_el is None or fb_el is None:
            continue
        ch_ps = [p for tb in ch_el.iter() if _local(tb.tag) == "txbxContent" for p in tb.iter() if _local(p.tag) == "p"]
        fb_ps = [p for tb in fb_el.iter() if _local(tb.tag) == "txbxContent" for p in tb.iter() if _local(p.tag) == "p"]
        for cp, fp in zip(ch_ps, fb_ps):
            entries = applied_choice.get(cp)
            if not entries:
                continue
            fb_subs = _analyze_paragraph(fp)
            if len(fb_subs) == len(entries) and all(
                (_apply_subseg(fp, s, *e, etree)[0] if s["tagged_ids"] else (_set_group_text(s["groups"][0]["runs"], _strip_tags(e[0])) or True))
                for s, e in zip(fb_subs, entries)
            ):
                synced += 1
            elif (safe_runs := [r for s in fb_subs for g in s["groups"] for r in g["runs"]]):
                _set_group_text(safe_runs, "".join(_strip_tags(e[0]) for e in entries)); synced += 1
    return synced

def _snapshot_invariants(docx_path: Path, etree) -> dict:
    instrs, media, links, bms, ign = {}, {}, {}, {}, {}
    with zipfile.ZipFile(docx_path, "r") as zf:
        targets = set(_target_parts(set(zf.namelist())))
        for name in sorted(zf.namelist()):
            data = zf.read(name)
            if name.startswith("word/media/"):
                media[name] = hashlib.sha256(data).hexdigest()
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
    soffice = shutil.which("soffice") or shutil.which("libreoffice") or (
        "/opt/homebrew/bin/soffice" if Path("/opt/homebrew/bin/soffice").exists() else None)
    if not soffice:
        return {"status": "skipped_no_soffice"}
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
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def apply_docx(docx_path: Path, db_path: Path, out_path: Path, verify_libreoffice: bool = False) -> dict:
    try: from lxml import etree  # type: ignore
    except ImportError as exc:
        raise RuntimeError("当前环境缺少 lxml，严禁使用标准库 ElementTree 回写 Word（会丢失 mc:Ignorable 命名空间）。") from exc
    conn = mf.open_db(db_path); meta = mf.get_meta(conn)
    if meta.get("source_sha256") and meta["source_sha256"] != pr.sha256_file(docx_path):
        conn.close(); raise RuntimeError("输入 Word 文件指纹与建单时不一致，拒绝回填！")
    rows = conn.execute("SELECT locator, src_masked, tgt_masked, tgt_text FROM items WHERE translatable=1 AND status IN ('done', 'needs_review')").fetchall()
    conn.close()
    trans = {r["locator"]: (r["tgt_text"], r["src_masked"], r["tgt_masked"] or "") for r in rows if r["tgt_text"] is not None}
    inc_txbx, before_inv = meta.get("include_textbox") == "1", _snapshot_invariants(docx_path, etree)
    applied, fb_synced, skipped, modified = 0, 0, [], {}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(docx_path, "r") as zin:
        for part in _target_parts(set(zin.namelist())):
            root, changed, choice_ps = etree.fromstring(zin.read(part)), False, {}
            for p_loc, _h, _r, p_el, is_txbx in _iter_part_paragraphs(root, Path(part).stem, inc_txbx):
                subsegs, p_ent = _analyze_paragraph(p_el), []
                for s_i, sub in enumerate(subsegs, 1):
                    loc = f"{p_loc}/s{s_i}" if len(subsegs) > 1 else p_loc
                    if loc not in trans:
                        continue
                    ok, reason = _apply_subseg(p_el, sub, *trans[loc], etree)
                    if ok:
                        applied, changed = applied + 1, True
                        if is_txbx:
                            p_ent.append(trans[loc])
                    else:
                        skipped.append({"locator": loc, "reason": reason})
                if is_txbx and p_ent:
                    choice_ps[p_el] = p_ent
            if inc_txbx and choice_ps:
                fb_synced += _sync_fallbacks(root, choice_ps, etree)
            if changed:
                modified[part] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, modified.get(item.filename, zin.read(item.filename)))
    after_inv = _snapshot_invariants(out_path, etree)
    for k, lbl in [("instrs", "域代码 instrText"), ("media", "word/media"), ("links", "超链接"), ("bms", "书签"), ("ignorable", "mc:Ignorable")]:
        if before_inv[k] != after_inv[k]:
            raise RuntimeError(f"写后强验收失败：{lbl} 被意外修改！")
    res = {"out": str(out_path), "segments_applied": applied, "skipped": skipped, "textbox_fallbacks_synced": fb_synced,
           "fields_verified": sum(len(v) for v in after_inv["instrs"].values()),
           "media_verified": len(after_inv["media"]), "mc_ignorable_parts_verified": len(after_inv["ignorable"])}
    if verify_libreoffice:
        res["libreoffice_verify"] = _verify_libreoffice(out_path)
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
