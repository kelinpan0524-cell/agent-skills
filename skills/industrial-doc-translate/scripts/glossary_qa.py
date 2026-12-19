#!/usr/bin/env python3
"""
纯 Python 标准库术语匹配、禁译掩码与分级语义 QA 引擎（零编译依赖，本机与云电脑通用）。
覆盖：
  1. 多层 JSON 词库合并（本次指定 > 行业包 > L0 工业底座）与首字索引最长覆盖匹配；
  2. <x id="P1"/> 禁译实体掩码/还原 + XML 合法性与 <r id>/<x id> 归属绑定校验；
  3. 升级版分级语义 QA：拦截参数顺序互换、>=/<= 反转、单位跳变、标准号/件号损毁、未批准缩写篡改标准（如 ISO 9227 -> NSS），
     同时规范化千分位/序号避免误报。
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

DIAMETER_CHARS = "Ø∅Φφø"
COMP_MAP = {"≥": ">=", "≧": ">=", ">=": ">=", "≤": "<=", "≦": "<=", "<=": "<=", "±": "±", "+/-": "±"}
UNIT_PATTERN = r"(?:N·m|N\.m|Nm|mm|μm|um|cm|m|kN|N|MPa|GPa|kPa|Pa|HRC|HBW|HV|°C|℃|°|h|hrs?|kg|g|%|rpm)"
QUANT_RE = re.compile(
    rf"(?P<comp>≥|≤|>=|<=|≧|≦|±|\+/-)?\s*"
    rf"(?P<diam>[{DIAMETER_CHARS}])?"
    rf"(?P<num>\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    rf"(?:\s*[~\-]\s*(?P<hi>\d+(?:\.\d+)?))?"
    rf"\s*(?P<unit>{UNIT_PATTERN})?"
)
ORDINAL_ZH_RE = re.compile(r"第[一二三四五六七八九十百0-9]+")
ORDINAL_EN_RE = re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class GlossaryEngine:
    def __init__(self, pack_paths: list[Path], extra_terms: dict[str, str] | None = None):
        self.dnt_rules: list[tuple[str, re.Pattern]] = []
        self.narrowing_guards: list[dict] = []
        self.entries_by_src: dict[str, dict] = {}
        self.by_first: dict[str, list[str]] = {}
        self.pack_versions: list[str] = []

        for p in pack_paths:
            data = json.loads(p.read_text(encoding="utf-8"))
            self.pack_versions.append(f"{data.get('pack_id', p.stem)}@{data.get('version', '0')}")
            for rule in data.get("dnt_regex_rules", []):
                self.dnt_rules.append((rule["id"], re.compile(rule["pattern"])))
            self.narrowing_guards.extend(data.get("narrowing_guards", []))
            for entry in data.get("entries", []):
                canonical = entry["zh"]
                rec = {
                    "id": entry.get("id", canonical),
                    "zh": canonical,
                    "en": entry["en"],
                    "safe_short": entry.get("safe_short", ""),
                    "forbidden": entry.get("forbidden", []),
                    "mandatory": bool(entry.get("mandatory", False)),
                    "layer": data.get("layer", "L1_domain"),
                }
                self.entries_by_src[canonical] = rec
                for alias in entry.get("aliases", []):
                    self.entries_by_src[alias] = rec

        if extra_terms:
            self.pack_versions.append("task_override@1")
            for k, v in extra_terms.items():
                self.entries_by_src[k] = {
                    "id": f"OVR-{k}", "zh": k, "en": v,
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
        """纯 Python 首字索引最长覆盖优先匹配（不重叠，抑制子词打架）。"""
        hits: list[dict] = []
        seen: set[str] = set()
        i, n = 0, len(text)
        while i < n:
            cands = self.by_first.get(text[i])
            matched = False
            if cands:
                for term in cands:
                    if text.startswith(term, i):
                        rec = self.entries_by_src[term]
                        if rec["zh"] not in seen:
                            seen.add(rec["zh"])
                            hits.append({"matched_surface": term, **rec})
                        i += len(term)
                        matched = True
                        break
            if not matched:
                i += 1
        return hits

    def mask_dnt(self, text: str) -> tuple[str, dict[str, str]]:
        """对句内标准号/牌号/件号/GD&T 掩码为 <x id="P1"/>，按命中顺序防重叠。"""
        spans: list[tuple[int, int, str]] = []
        for _rid, pat in self.dnt_rules:
            for m in pat.finditer(text):
                spans.append((m.start(), m.end(), m.group(0)))
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
        kept: list[tuple[int, int, str]] = []
        last_end = -1
        for st, ed, val in spans:
            if st >= last_end:
                kept.append((st, ed, val))
                last_end = ed
        if not kept:
            return text, {}
        parts = []
        mapping: dict[str, str] = {}
        cur = 0
        for idx, (st, ed, val) in enumerate(kept, 1):
            pid = f"P{idx}"
            parts.append(text[cur:st])
            parts.append(f'<x id="{pid}"/>')
            mapping[pid] = val
            cur = ed
        parts.append(text[cur:])
        return "".join(parts), mapping

    def restore_dnt(self, text: str, mapping: dict[str, str]) -> str:
        out = text
        for pid, val in mapping.items():
            out = re.sub(rf"<\s*x\s+id\s*=\s*['\"]{re.escape(pid)}['\"]\s*/\s*>", val, out)
        return out


def _normalize_xml_bindings(text: str) -> tuple[bool, list[tuple[str, str]]]:
    """校验 <r id="..."> 与 <x id="..."/> XML 合法性，并返回 (所属 r_id, x_id) 绑定序列。"""
    if "<x " not in text and "<r " not in text:
        return True, []
    try:
        root = ET.fromstring(f"<seg>{text}</seg>")
    except ET.ParseError:
        return False, []
    bindings: list[tuple[str, str]] = []

    def walk(node: ET.Element, cur_r: str) -> None:
        tag = node.tag
        next_r = node.attrib.get("id", "") if tag == "r" else cur_r
        if tag == "x":
            bindings.append((cur_r, node.attrib.get("id", "")))
        for ch in node:
            walk(ch, next_r)

    walk(root, "")
    return True, bindings


def extract_technical_quants(text: str) -> list[dict]:
    """提取带工程比较符、直径符、公差或单位的关键技术量（排除纯序号与日期短噪）。"""
    clean = ORDINAL_ZH_RE.sub(" ", ORDINAL_EN_RE.sub(" ", text))
    out = []
    for m in QUANT_RE.finditer(clean):
        comp_raw = m.group("comp") or ""
        diam_raw = m.group("diam") or ""
        unit = (m.group("unit") or "").replace("℃", "°C").replace("N.m", "N·m").replace("Nm", "N·m").replace("um", "μm")
        hi = m.group("hi") or ""
        # 只把带比较符、直径符、范围或工程单位的量作为技术硬指标（避免把普通文字序号当硬公差）
        if not (comp_raw or diam_raw or unit or hi):
            continue
        num = m.group("num").replace(",", "")
        out.append({
            "comp": COMP_MAP.get(comp_raw, comp_raw),
            "diam": "Ø" if diam_raw else "",
            "num": num,
            "hi": hi,
            "unit": unit,
        })
    return out


def extract_plain_numbers(text: str) -> list[str]:
    clean = ORDINAL_ZH_RE.sub(" ", ORDINAL_EN_RE.sub(" ", text))
    return [m.group(0).replace(",", "") for m in re.finditer(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", clean)]


def _neutralize_term_num_diffs(src_raw: str, tgt_restored: str, matched_terms: list[dict]) -> tuple[str, str]:
    """抵消已命中官方术语自带的数值/单位差异（如 全检->100% Inspection、熏蒸木托盘->ISPM 15...），保留同句其他参数核对。"""
    src_eff, tgt_eff = src_raw, tgt_restored
    for term in matched_terms:
        src_surf = term.get("matched_surface") or term.get("zh", "")
        if not src_surf:
            continue
        budget = src_eff.count(src_surf)
        if budget <= 0:
            continue
        sq = Counter(json.dumps(x, sort_keys=True) for x in extract_technical_quants(src_surf))
        sn = Counter(extract_plain_numbers(src_surf))
        variants = sorted({v for v in (term.get("en", ""), term.get("safe_short", "")) if v}, key=len, reverse=True)
        for v in variants:
            if budget <= 0:
                break
            vq = Counter(json.dumps(x, sort_keys=True) for x in extract_technical_quants(v))
            vn = Counter(extract_plain_numbers(v))
            if vq == sq and vn == sn:
                continue
            pat = (r"\b" if v[0].isalnum() else "") + re.escape(v) + (r"\b" if v[-1].isalnum() else "")
            tgt_eff, hits = re.subn(pat, " ", tgt_eff, count=budget, flags=re.IGNORECASE)
            if hits > 0:
                src_eff = src_eff.replace(src_surf, " ", hits)
                budget -= hits
    return src_eff, tgt_eff


def run_semantic_qa(
    src_raw: str,
    src_masked: str,
    tgt_masked: str,
    tgt_restored: str,
    dnt_map: dict[str, str],
    matched_terms: list[dict],
    engine: GlossaryEngine,
    target_lang: str = "en",
) -> dict:
    blockers: list[str] = []
    warnings: list[str] = []

    # 1. 占位符 XML 合法性、数量与 <r>/<x> 归属绑定检查
    s_ok, s_bind = _normalize_xml_bindings(src_masked)
    t_ok, t_bind = _normalize_xml_bindings(tgt_masked)
    if not t_ok:
        blockers.append("placeholder_xml_malformed: 译文占位符或样式标签 XML 结构损坏")
    elif s_ok:
        s_ids = sorted(x for _, x in s_bind)
        t_ids = sorted(x for _, x in t_bind)
        if s_ids != t_ids:
            blockers.append(f"placeholder_mismatch: 原文={s_ids}, 译文={t_ids}")
        elif sorted(s_bind) != sorted(t_bind):
            blockers.append(f"placeholder_style_binding_swapped: 原文绑定={s_bind}, 译文绑定={t_bind}")

    # 还原后不得残留占位符，且所有 DNT 实体必须在译文中完整存在
    if re.search(r"<\s*x\s+id\s*=", tgt_restored):
        blockers.append("placeholder_unrestored: 译文仍残留未还原占位符")
    for pid, orig_val in dnt_map.items():
        norm_orig = re.sub(f"[{DIAMETER_CHARS}]", "Ø", orig_val)
        norm_tgt = re.sub(f"[{DIAMETER_CHARS}]", "Ø", tgt_restored)
        if norm_orig not in norm_tgt:
            blockers.append(f"dnt_missing({pid}): 缺失受保护编码 '{orig_val}'")

    # 2. 技术参数/公差/比较符/单位顺序联合核对（先抵消官方术语自带数值/单位差异，仍严格拦截同句其余参数篡改与互换）
    src_eff, tgt_eff = _neutralize_term_num_diffs(src_raw, tgt_restored, matched_terms)
    src_q = extract_technical_quants(src_eff)
    tgt_q = extract_technical_quants(tgt_eff)
    if src_q != tgt_q:
        # 区分顺序互换 vs 符号/数值/单位变动
        if sorted(json.dumps(x, sort_keys=True) for x in src_q) == sorted(json.dumps(x, sort_keys=True) for x in tgt_q):
            blockers.append(f"tech_param_order_swapped: 技术参数先后归属疑似互换 src={src_q} tgt={tgt_q}")
        else:
            blockers.append(f"tech_quant_mismatch: 数值/符号/公差/单位不一致 src={src_q} tgt={tgt_q}")

    # 3. 普通数字（已归一千分位、排除中英序号与官方术语自带数字）作为告警检查，防止误拦“第一->1st / 1,000->1000”
    if not blockers:
        sn = sorted(extract_plain_numbers(src_eff))
        tn = sorted(extract_plain_numbers(tgt_eff))
        if sn != tn:
            warnings.append(f"plain_number_diff: 普通数值集合差异 src={sn} tgt={tn}")

    # 4. 技术标准防擅自缩小（如 ISO 9227 未指定方法却缩成 NSS）
    for guard in engine.narrowing_guards:
        if guard["source_must_contain"] in src_raw:
            if not any(tok in src_raw for tok in guard.get("source_must_not_contain_any", [])):
                if re.search(guard["target_forbidden_regex"], tgt_restored):
                    blockers.append(f"standard_narrowed({guard['id']}): {guard['reason']}")

    # 5. 术语遵循与禁用词检查
    low_tgt = tgt_restored.lower()
    for term in matched_terms:
        for bad in term.get("forbidden", []):
            if bad and re.search(rf"\b{re.escape(bad.lower())}\b", low_tgt):
                blockers.append(f"forbidden_term: 命中禁用译法 '{bad}'（应为 '{term['en']}'）")
        expected = [term["en"].lower()] + ([term["safe_short"].lower()] if term.get("safe_short") else [])
        if not any(exp in low_tgt for exp in expected if exp):
            msg = f"term_deviation: '{term['matched_surface']}' 建议使用 '{term['en']}'"
            if term.get("mandatory"):
                blockers.append("mandatory_" + msg)
            else:
                warnings.append(msg)

    # 6. 目标为非中文时检测残余汉字
    if not target_lang.lower().startswith("zh") and CJK_RE.search(tgt_restored):
        warnings.append("residual_cjk: 译文含残余中文字符，请核对是否漏翻")

    status = "failed" if blockers else ("warn" if warnings else "pass")
    return {"status": status, "blockers": blockers, "warnings": warnings}


def _run_self_test(pack_paths: list[Path]) -> int:
    eng = GlossaryEngine(pack_paths)
    # Q01-a: 参数 A/B 互换必须阻断
    q_swap = run_semantic_qa("A 10 mm，B 20 mm", "A 10 mm，B 20 mm", "A 20 mm, B 10 mm", "A 20 mm, B 10 mm", {}, [], eng)
    assert q_swap["status"] == "failed", f"expected swap fail, got {q_swap}"
    # Q01-b: >=5 mm 翻成 <=5 mm 必须阻断
    q_flip = run_semantic_qa("厚度 ≥5 mm", "厚度 ≥5 mm", "Thickness ≤5 mm", "Thickness ≤5 mm", {}, [], eng)
    assert q_flip["status"] == "failed", f"expected flip fail, got {q_flip}"
    # Q01-c: ISO 9227 擅自缩成 NSS 必须阻断
    q_nss = run_semantic_qa("盐雾试验 720h（符合 ISO 9227）", "盐雾试验 720h（符合 <x id=\"P1\"/>）",
                            "720h NSS (<x id=\"P1\"/>)", "720h NSS (ISO 9227)", {"P1": "ISO 9227"}, [], eng)
    assert q_nss["status"] == "failed", f"expected NSS narrowing fail, got {q_nss}"
    # Q01-d: <r id="1"><x id="P1"/></r><x id="P2"/> 错绑必须阻断
    q_bind = run_semantic_qa("A", '<r id="1"><x id="P1"/></r><x id="P2"/>',
                             '<r id="1"><x id="P2"/></r><x id="P1"/>', "A", {}, [], eng)
    assert q_bind["status"] == "failed", f"expected binding swap fail, got {q_bind}"
    # Q02: “第一 -> 1st” 和 “1,000 mm -> 1000 mm” 不得误拦
    q_ok = run_semantic_qa("第一项：长度 1,000 mm，材质 A356-T6", "第一项：长度 1,000 mm，材质 <x id=\"P1\"/>",
                           "1st item: length 1000 mm, material <x id=\"P1\"/>",
                           "1st item: length 1000 mm, material A356-T6", {"P1": "A356-T6"}, [], eng)
    assert q_ok["status"] == "pass", f"expected Q02 pass, got {q_ok}"
    # Q03: 官方词库自带数值/标准不得误杀，但同句其他真实公差篡改仍必须阻断
    t_full = eng.match_terms("全检") or [{"matched_surface": "全检", "zh": "全检", "en": "100% Inspection", "safe_short": "100% Insp.", "forbidden": [], "mandatory": False}]
    q_full_ok = run_semantic_qa("全检", "全检", "100% Inspection", "100% Inspection", {}, t_full, eng)
    assert q_full_ok["status"] == "pass", f"expected 全检->100% Inspection pass, got {q_full_ok}"
    t_pal = eng.match_terms("熏蒸木托盘") or [{"matched_surface": "熏蒸木托盘", "zh": "熏蒸木托盘", "en": "ISPM 15 Heat-Treated Wooden Pallet", "safe_short": "ISPM 15 Pallet", "forbidden": [], "mandatory": False}]
    q_pal_ok = run_semantic_qa("熏蒸木托盘", "熏蒸木托盘", "ISPM 15 Heat-Treated Wooden Pallet", "ISPM 15 Heat-Treated Wooden Pallet", {}, t_pal, eng)
    assert q_pal_ok["status"] == "pass", f"expected 熏蒸木托盘->ISPM 15 pass, got {q_pal_ok}"
    q_full_bad = run_semantic_qa("全检，摆角 ≥28°", "全检，摆角 ≥28°", "100% Inspection, articulation angle ≤28°",
                                 "100% Inspection, articulation angle ≤28°", {}, t_full, eng)
    assert q_full_bad["status"] == "failed", f"expected 全检 + ≥28°->≤28° blocked, got {q_full_bad}"
    print("OK glossary_qa self-test passed (Q01/Q02/Q03 verified)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="术语匹配与语义 QA 引擎")
    ap.add_argument("--packs", default="", help="逗号分隔的 JSON 词库路径")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    packs = [Path(p) for p in args.packs.split(",") if p.strip()]
    if args.self_test:
        return _run_self_test(packs)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
