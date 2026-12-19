#!/usr/bin/env python3
"""
纯 Python 标准库术语匹配、禁译掩码与分级语义 QA 引擎（零编译依赖，本机与云电脑通用）。
覆盖：
  1. 多层 JSON 词库合并（本次指定 > 行业包 > L0 工业底座）与首字索引最长覆盖匹配（支持快照字典加载）；
  2. <x id="P1"/> 禁译实体掩码/还原 + XML 合法性与 <r id>/<x id> 归属绑定校验；
  3. 严格分级语义 QA：先剥离 <r> 标签并还原 XML 转义（如 &lt;5 mm），统一数学负号（−/–）与符号空白，
     拦截空标签壳译文、正负号变动、严格 </>/≥/≤ 反转、基准值±公差篡改、参数互换与标准缩窄。
"""
from __future__ import annotations

import argparse, hashlib, html, json, re, sys
from collections import Counter
import xml.etree.ElementTree as ET
from pathlib import Path

DIAMETER_CHARS = "Ø∅Φφø"
COMP_MAP = {"≥": ">=", "≧": ">=", ">=": ">=", "≤": "<=", "≦": "<=", "<=": "<=", "<": "<", ">": ">", "±": "±", "+/-": "±"}
UNIT_ALPHA = r"(?:N·m|N\.m|Nm|mm|μm|um|cm|m|kN|N|MPa|GPa|kPa|Pa|HRC|HBW|HV|hrs?|h|kg|g|rpm)(?![A-Za-z])"
UNIT_PATTERN = rf"(?:°C|℃|°|%|{UNIT_ALPHA})"
NUM_BODY = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
QUANT_RE = re.compile(
    rf"(?P<comp>>=|<=|≥|≤|≧|≦|±|\+/-|<|>)?"
    rf"(?:\s*(?P<diam>[{DIAMETER_CHARS}]))?\s*"
    rf"(?P<sign>(?<![A-Za-z0-9.])[+\-](?=[ \t]*\d))?[ \t]*(?P<num>{NUM_BODY})"
    rf"(?:\s*(?:±|\+/-)\s*(?P<tol>\d+(?:\.\d+)?)|\s*[~\-–]\s*(?P<hi_sign>[+\-])?[ \t]*(?P<hi>\d+(?:\.\d+)?))?"
    rf"\s*(?P<unit>{UNIT_PATTERN})?"
)
XML_TAG_RE = re.compile(r"</?[rx]\b[^>]*>")
UNICODE_MINUS_TRANS = str.maketrans({"\u2212": "-", "\ufe63": "-", "\uff0d": "-"})
LEADING_ENDASH_RE = re.compile(r"(?<![A-Za-z0-9.])[\u2013\u2014](?=[ \t]*\d)")
ORDINAL_ZH_RE = re.compile(r"第[一二三四五六七八九十百0-9]+")
ORDINAL_EN_RE = re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class GlossaryEngine:
    def __init__(
        self,
        pack_paths: list[Path] | None = None,
        extra_terms: dict[str, str] | None = None,
        pack_dicts: list[dict] | None = None,
    ):
        self.dnt_rules: list[tuple[str, re.Pattern]] = []
        self.narrowing_guards: list[dict] = []
        self.entries_by_src: dict[str, dict] = {}
        self.by_first: dict[str, list[str]] = {}
        self.pack_versions: list[str] = []

        loaded: list[tuple[str, dict]] = (
            [(str(d.get("pack_id", f"pack_{i}")), d) for i, d in enumerate(pack_dicts)]
            if pack_dicts is not None
            else [(p.stem, json.loads(p.read_text(encoding="utf-8"))) for p in (pack_paths or [])]
        )
        for fallback_id, data in loaded:
            self.pack_versions.append(f"{data.get('pack_id', fallback_id)}@{data.get('version', '0')}")
            for rule in data.get("dnt_regex_rules", []):
                self.dnt_rules.append((rule["id"], re.compile(rule["pattern"])))
            self.narrowing_guards.extend(data.get("narrowing_guards", []))
            for entry in data.get("entries", []):
                canonical, aliases = entry["zh"], list(entry.get("aliases", []))
                rec = {
                    "id": entry.get("id", canonical), "zh": canonical, "aliases": aliases, "en": entry["en"],
                    "safe_short": entry.get("safe_short", ""), "forbidden": entry.get("forbidden", []),
                    "mandatory": bool(entry.get("mandatory", False)), "layer": data.get("layer", "L1_domain"),
                }
                self.entries_by_src[canonical] = rec
                for alias in aliases:
                    self.entries_by_src[alias] = rec

        if extra_terms:
            norm = json.dumps(sorted((str(k), str(v)) for k, v in extra_terms.items()), ensure_ascii=False)
            sig = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]
            self.pack_versions.append(f"task_override@{sig}")
            for k, v in extra_terms.items():
                self.entries_by_src[k] = {
                    "id": f"OVR-{k}", "zh": k, "aliases": [], "en": v,
                    "safe_short": "", "forbidden": [], "mandatory": True, "layer": "L3_override",
                }

        for src in self.entries_by_src:
            if src:
                self.by_first.setdefault(src[0], []).append(src)
        for ch in self.by_first:
            self.by_first[ch].sort(key=len, reverse=True)

    @property
    def version_tag(self) -> str:
        return "+".join(self.pack_versions) or "none"

    def match_terms(self, text: str) -> list[dict]:
        """纯 Python 首字索引最长覆盖优先匹配（记录同一术语命中的所有词形与别名）。"""
        hits: list[dict] = []
        by_canon: dict[str, dict] = {}
        i, n = 0, len(text)
        while i < n:
            cands = self.by_first.get(text[i])
            matched = False
            if cands:
                for term in cands:
                    if text.startswith(term, i):
                        rec = self.entries_by_src[term]
                        if rec["zh"] not in by_canon:
                            hit = {"matched_surface": term, "matched_surfaces": [term], **rec}
                            by_canon[rec["zh"]] = hit
                            hits.append(hit)
                        elif term not in by_canon[rec["zh"]]["matched_surfaces"]:
                            by_canon[rec["zh"]]["matched_surfaces"].append(term)
                        i += len(term); matched = True; break
            if not matched:
                i += 1
        return hits

    def mask_dnt(self, text: str) -> tuple[str, dict[str, str]]:
        spans = [(m.start(), m.end(), m.group(0)) for _rid, pat in self.dnt_rules for m in pat.finditer(text)]
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
        kept, last_end = [], -1
        for st, ed, val in spans:
            if st >= last_end:
                kept.append((st, ed, val)); last_end = ed
        if not kept:
            return text, {}
        parts, mapping, cur = [], {}, 0
        for idx, (st, ed, val) in enumerate(kept, 1):
            pid = f"P{idx}"
            parts.extend((text[cur:st], f'<x id="{pid}"/>'))
            mapping[pid] = val; cur = ed
        parts.append(text[cur:])
        return "".join(parts), mapping

    def restore_dnt(self, text: str, mapping: dict[str, str]) -> str:
        out = text
        for pid, val in mapping.items():
            out = re.sub(rf"<\s*x\s+id\s*=\s*['\"]{re.escape(pid)}['\"]\s*/\s*>", val, out)
        return out


def _normalize_xml_bindings(text: str) -> tuple[bool, list[tuple[str, str]]]:
    """校验 <r id="..."> 与 <x id="..."/> XML 合法性，并返回 (所属 r_id, x_id) 绑定序列。"""
    if "<x " not in text and "<r " not in text and "</r>" not in text:
        return True, []
    try:
        root = ET.fromstring(f"<seg>{text}</seg>")
    except ET.ParseError:
        return False, []
    bindings: list[tuple[str, str]] = []

    def walk(node: ET.Element, cur_r: str) -> None:
        next_r = node.attrib.get("id", "") if node.tag == "r" else cur_r
        if node.tag == "x":
            bindings.append((cur_r, node.attrib.get("id", "")))
        for ch in node:
            walk(ch, next_r)

    walk(root, "")
    return True, bindings


def extract_visible_text(text: str) -> str:
    """剥离 <r>/<x> 内联样式标签并还原 XML 转义（如 &lt;5 mm -> <5 mm），供可见文本判空与工程量核对。"""
    if not text:
        return ""
    if "<r " in text or "</r>" in text or "<x " in text:
        try:
            root = ET.fromstring(f"<seg>{text}</seg>")
            return "".join(root.itertext())
        except ET.ParseError:
            return html.unescape(XML_TAG_RE.sub("", text))
    return text


def _normalize_quant_text(text: str) -> str:
    vis = extract_visible_text(text).translate(UNICODE_MINUS_TRANS)
    vis = LEADING_ENDASH_RE.sub("-", vis)
    return ORDINAL_ZH_RE.sub(" ", ORDINAL_EN_RE.sub(" ", vis))


def extract_technical_quants(text: str) -> list[dict]:
    """提取带正负号（含数学负号与符号空白）、严格/非严格比较符、直径符、基准±公差、范围或工程单位的技术量。"""
    clean = _normalize_quant_text(text)
    out = []
    for m in QUANT_RE.finditer(clean):
        comp_raw, diam_raw, sign_raw = m.group("comp") or "", m.group("diam") or "", m.group("sign") or ""
        tol, hi, hi_sign = m.group("tol") or "", m.group("hi") or "", m.group("hi_sign") or ""
        unit = (m.group("unit") or "").replace("℃", "°C").replace("N.m", "N·m").replace("Nm", "N·m").replace("um", "μm")
        if not (comp_raw or diam_raw or sign_raw or tol or hi or unit):
            continue
        out.append({
            "comp": COMP_MAP.get(comp_raw, comp_raw), "diam": "Ø" if diam_raw else "",
            "num": sign_raw + m.group("num").replace(",", ""), "tol": tol,
            "hi": (hi_sign + hi) if hi else "", "unit": unit,
        })
    return out


def extract_plain_numbers(text: str) -> list[str]:
    clean = _normalize_quant_text(text)
    return [m.group(0).replace(",", "") for m in re.finditer(NUM_BODY, clean)]


def _neutralize_term_num_diffs(src_raw: str, tgt_restored: str, matched_terms: list[dict]) -> tuple[str, str]:
    src_eff, tgt_eff = src_raw, tgt_restored
    for term in matched_terms:
        surfaces = sorted(
            {s for s in ([term.get("matched_surface", ""), term.get("zh", "")] + list(term.get("matched_surfaces", [])) + list(term.get("aliases", []))) if s},
            key=len, reverse=True,
        )
        if not surfaces:
            continue
        surf_pat = re.compile("|".join(re.escape(s) for s in surfaces))
        src_hits = list(surf_pat.finditer(src_eff))
        budget = len(src_hits)
        if budget <= 0:
            continue
        ref_surf = src_hits[0].group(0)
        sq = Counter(json.dumps(x, sort_keys=True) for x in extract_technical_quants(ref_surf))
        sn = Counter(extract_plain_numbers(ref_surf))
        for v in sorted({v for v in (term.get("en", ""), term.get("safe_short", "")) if v}, key=len, reverse=True):
            if budget <= 0:
                break
            vq = Counter(json.dumps(x, sort_keys=True) for x in extract_technical_quants(v))
            vn = Counter(extract_plain_numbers(v))
            if vq == sq and vn == sn:
                continue
            pat = (r"(?<![A-Za-z0-9])" if v[0].isalnum() else "") + re.escape(v) + (r"(?![A-Za-z0-9])" if v[-1].isalnum() else "")
            tgt_eff, hits = re.subn(pat, " ", tgt_eff, count=budget, flags=re.IGNORECASE)
            if hits > 0:
                src_eff = surf_pat.sub(" ", src_eff, count=hits)
                budget -= hits
    return src_eff, tgt_eff


def _guard_triggered(guard: dict, src_vis: str) -> bool:
    if guard.get("source_must_match_regex"):
        return bool(re.search(guard["source_must_match_regex"], src_vis))
    must = guard.get("source_must_contain", "")
    if not must:
        return False
    flex = re.sub(r"\s+", r"\\s*", re.escape(must))
    return bool(re.search(rf"(?<![A-Za-z0-9]){flex}(?![A-Za-z0-9])", src_vis))


def run_semantic_qa(
    src_raw: str, src_masked: str, tgt_masked: str, tgt_restored: str,
    dnt_map: dict[str, str], matched_terms: list[dict], engine: GlossaryEngine, target_lang: str = "en",
) -> dict:
    if not isinstance(tgt_masked, str) or not tgt_masked.strip() or not isinstance(tgt_restored, str) or not tgt_restored.strip():
        return {"status": "failed", "blockers": ["empty_translation: 译文为空或仅含空白字符"], "warnings": []}

    blockers: list[str] = []
    warnings: list[str] = []

    # 1. 占位符 XML 合法性、数量与 <r>/<x> 归属绑定检查
    s_ok, s_bind = _normalize_xml_bindings(src_masked)
    t_ok, t_bind = _normalize_xml_bindings(tgt_masked)
    if not t_ok:
        blockers.append("placeholder_xml_malformed: 译文占位符或样式标签 XML 结构损坏")
    elif s_ok:
        s_ids, t_ids = sorted(x for _, x in s_bind), sorted(x for _, x in t_bind)
        if s_ids != t_ids:
            blockers.append(f"placeholder_mismatch: 原文={s_ids}, 译文={t_ids}")
        elif sorted(s_bind) != sorted(t_bind):
            blockers.append(f"placeholder_style_binding_swapped: 原文绑定={s_bind}, 译文绑定={t_bind}")

    if re.search(r"<\s*x\s+id\s*=", tgt_restored):
        blockers.append("placeholder_unrestored: 译文仍残留未还原占位符")

    # P1-12: 剥离样式标签并还原占位符后，对实际可见文字再次判空（拦截 <r id="1"></r> 空壳译文）
    src_vis, tgt_vis = extract_visible_text(src_raw), extract_visible_text(tgt_restored)
    if src_vis.strip() and not tgt_vis.strip():
        blockers.append("empty_translation: 剥离样式标签后译文可见内容为空")

    for pid, orig_val in dnt_map.items():
        if re.sub(f"[{DIAMETER_CHARS}]", "Ø", orig_val) not in re.sub(f"[{DIAMETER_CHARS}]", "Ø", tgt_vis):
            blockers.append(f"dnt_missing({pid}): 缺失受保护编码 '{orig_val}'")

    # 2. 技术参数/正负号/公差/比较符/单位顺序联合核对（已剥离样式标签并还原 XML 转义）
    src_eff, tgt_eff = _neutralize_term_num_diffs(src_vis, tgt_vis, matched_terms)
    src_q, tgt_q = extract_technical_quants(src_eff), extract_technical_quants(tgt_eff)
    if src_q != tgt_q:
        if sorted(json.dumps(x, sort_keys=True) for x in src_q) == sorted(json.dumps(x, sort_keys=True) for x in tgt_q):
            blockers.append(f"tech_param_order_swapped: 技术参数先后归属疑似互换 src={src_q} tgt={tgt_q}")
        else:
            blockers.append(f"tech_quant_mismatch: 数值/符号/公差/单位不一致 src={src_q} tgt={tgt_q}")

    # 3. 普通数字集合告警检查
    if not blockers:
        sn, tn = sorted(extract_plain_numbers(src_eff)), sorted(extract_plain_numbers(tgt_eff))
        if sn != tn:
            warnings.append(f"plain_number_diff: 普通数值集合差异 src={sn} tgt={tn}")

    # 4. 技术标准防擅自缩小（兼容 ISO 9227 / ISO9227）
    for guard in engine.narrowing_guards:
        if _guard_triggered(guard, src_vis) and not any(tok in src_vis for tok in guard.get("source_must_not_contain_any", [])):
            if re.search(guard["target_forbidden_regex"], tgt_vis):
                blockers.append(f"standard_narrowed({guard['id']}): {guard['reason']}")

    # 5. 术语遵循与禁用词检查
    low_tgt = tgt_vis.lower()
    for term in matched_terms:
        for bad in term.get("forbidden", []):
            if bad and re.search(rf"(?<![A-Za-z0-9]){re.escape(bad.lower())}(?![A-Za-z0-9])", low_tgt):
                blockers.append(f"forbidden_term: 命中禁用译法 '{bad}'（应为 '{term['en']}'）")
        expected = [term["en"].lower()] + ([term["safe_short"].lower()] if term.get("safe_short") else [])
        if not any(exp in low_tgt for exp in expected if exp):
            msg = f"term_deviation: '{term['matched_surface']}' 建议使用 '{term['en']}'"
            (blockers if term.get("mandatory") else warnings).append(("mandatory_" + msg) if term.get("mandatory") else msg)

    # 6. 目标为非中文时检测残余汉字
    if not target_lang.lower().startswith("zh") and CJK_RE.search(tgt_vis):
        warnings.append("residual_cjk: 译文含残余中文字符，请核对是否漏翻")

    return {"status": "failed" if blockers else ("warn" if warnings else "pass"), "blockers": blockers, "warnings": warnings}


def _run_self_test(pack_paths: list[Path]) -> int:
    eng = GlossaryEngine(pack_paths)
    # Q01 + P1-09 + P1-12（含 Word <r> XML 转义、数学负号 −、负号空白 - 40 °C、空样式壳 <r id="1"></r>）
    for s_raw, s_m, t_m, t_r in (
        ("A 10 mm，B 20 mm", "A 10 mm，B 20 mm", "A 20 mm, B 10 mm", "A 20 mm, B 10 mm"),
        ("厚度 ≥5 mm", "厚度 ≥5 mm", "Thickness ≤5 mm", "Thickness ≤5 mm"),
        ("厚度 <5 mm", "厚度 <5 mm", "Thickness >5 mm", "Thickness >5 mm"),
        ('厚度 <r id="1">&lt;5 mm</r>', '厚度 <r id="1">&lt;5 mm</r>', 'Thickness <r id="1">&gt;5 mm</r>', 'Thickness <r id="1">&gt;5 mm</r>'),
        ("温度 -40 °C", "温度 -40 °C", "Temperature 40 °C", "Temperature 40 °C"),
        ("温度 \u221240 °C", "温度 \u221240 °C", "Temperature 40 °C", "Temperature 40 °C"),
        ("温度 - 40 °C", "温度 - 40 °C", "Temperature 40 °C", "Temperature 40 °C"),
        ("扭矩 85 ±5 N·m", "扭矩 85 ±5 N·m", "Torque 58 ±5 N·m", "Torque 58 ±5 N·m"),
        ("警示", "警示", "   ", "   "),
        ('注意事项<r id="1">危险</r>', '注意事项<r id="1">危险</r>', '<r id="1"></r>', '<r id="1"></r>'),
        ("A", '<r id="1"><x id="P1"/></r><x id="P2"/>', '<r id="1"><x id="P2"/></r><x id="P1"/>', "A"),
    ):
        res = run_semantic_qa(s_raw, s_m, t_m, t_r, {}, [], eng)
        assert res["status"] == "failed", f"Expected blocker for {s_raw!r} -> {t_r!r}, got {res}"
    # 正向通过：数学负号/带空白负号正确译为 -40 °C、Word XML 转义正确保留 <5 mm
    assert run_semantic_qa("温度 \u221240 °C", "温度 \u221240 °C", "Temp -40 °C", "Temp -40 °C", {}, [], eng)["status"] == "pass"
    assert run_semantic_qa("温度 - 40 °C", "温度 - 40 °C", "Temp -40 °C", "Temp -40 °C", {}, [], eng)["status"] == "pass"
    assert run_semantic_qa('厚度 <r id="1">&lt;5 mm</r>', '厚度 <r id="1">&lt;5 mm</r>',
                           'Thickness <r id="1">&lt;5 mm</r>', 'Thickness <r id="1">&lt;5 mm</r>', {}, [], eng)["status"] == "pass"
    # P1-10 + P1-11 + Q02/Q03
    if eng.dnt_rules:
        m_epdm, d_epdm = eng.mask_dnt("选用EPDM材料")
        assert "EPDM" in d_epdm.values() and run_semantic_qa("选用EPDM材料", m_epdm, "Use NBR rubber", "Use NBR rubber", d_epdm, [], eng)["status"] == "failed"
        m_iso, d_iso = eng.mask_dnt("按ISO9227试验")
        assert "ISO9227" in d_iso.values() and run_semantic_qa("按ISO9227试验", m_iso, f"NSS per {m_iso}", "NSS per ISO9227", d_iso, [], eng)["status"] == "failed"
    assert GlossaryEngine(pack_paths, {"发黑": "Black"}).version_tag != GlossaryEngine(pack_paths, {"发黑": "Black Oxide"}).version_tag
    assert run_semantic_qa("第一项：长度 1,000 mm，材质 A356-T6", '第一项：长度 1,000 mm，材质 <x id="P1"/>',
                           '1st item: length 1000 mm, material <x id="P1"/>', '1st item: length 1000 mm, material A356-T6',
                           {"P1": "A356-T6"}, [], eng)["status"] == "pass"
    t_full = eng.match_terms("全检及百分百检验") or [
        {"matched_surface": "全检", "matched_surfaces": ["全检", "百分百检验"], "zh": "全检", "aliases": ["百分百检验"],
         "en": "100% Inspection", "safe_short": "100% Insp.", "forbidden": [], "mandatory": False}
    ]
    assert run_semantic_qa("全检及百分百检验", "全检及百分百检验", "100% Inspection and 100% Inspection",
                           "100% Inspection and 100% Inspection", {}, t_full, eng)["status"] == "pass"
    assert run_semantic_qa("全检，摆角 ≥28°", "全检，摆角 ≥28°", "100% Inspection, angle ≤28°",
                           "100% Inspection, angle ≤28°", {}, t_full, eng)["status"] == "failed"
    print("OK glossary_qa self-test passed (Q01/Q02/Q03/P1-09..12 R2 verified)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="术语匹配与语义 QA 引擎")
    ap.add_argument("--packs", default="", help="逗号分隔的 JSON 词库路径")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    packs = [Path(p) for p in args.packs.split(",") if p.strip()]
    return _run_self_test(packs) if args.self_test else (ap.print_help() or 0)


if __name__ == "__main__":
    sys.exit(main())
