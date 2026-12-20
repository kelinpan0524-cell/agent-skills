#!/usr/bin/env python3
"""
纯 Python 标准库术语匹配、禁译掩码与分级语义 QA 引擎（零编译依赖，本机与云电脑通用）。
覆盖：
  1. 多层 JSON 词库合并（本次指定 > 行业包 > L0 工业底座）与首字索引最长覆盖匹配（支持快照字典加载）；
  2. <x id="P1"/> 禁译实体掩码/还原 + XML 合法性与 <r id>/<x id> 归属绑定校验；
  3. 严格分级语义 QA：剥离 <r> 标签并还原 XML 转义、统一 Unicode 空白与数学负号、过滤不可见控制字符（Cf），
     拦截空壳/零宽空译文、仅剩编码缺正文、正负号变动、严格 </>/≥/≤ 反转、基准±公差篡改与标准缩窄。
"""
from __future__ import annotations

import argparse, hashlib, html, json, re, sys, unicodedata
from collections import Counter
import xml.etree.ElementTree as ET
from pathlib import Path

DIAMETER_CHARS = "Ø∅Φφø"
COMP_MAP = {"≥": ">=", "≧": ">=", ">=": ">=", "≤": "<=", "≦": "<=", "<=": "<=", "<": "<", ">": ">", "±": "±", "+/-": "±"}
UNIT_ALPHA = r"(?:N·m|N\.m|Nm|mm|μm|um|cm|m|kN|N|MPa|GPa|kPa|Pa|HRC|HBW|HV|hrs?|h|kg|g|rpm)(?![A-Za-z])"
UNIT_PATTERN = rf"(?:°C|℃|°|%|{UNIT_ALPHA})"
THOUSANDS_RE = re.compile(r"^[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$")
NUM_BODY = r"(?<![\d,])[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?(?![\d,])|(?<![\d,])0,\d+(?![\d,])|(?<![\d,])\d+,\d{1,2}(?![\d,])|\d+(?:\.\d+)?"
SIMPLE_NUM = r"0,\d+(?![\d,])|\d+,\d{1,2}(?![\d,])|\d+(?:\.\d+)?"
QUANT_RE = re.compile(
    rf"(?P<comp>>=|<=|≥|≤|≧|≦|±|\+/-|<|>)?"
    rf"(?:\s*(?P<diam>[{DIAMETER_CHARS}]))?\s*"
    rf"(?P<sign>(?<![A-Za-z0-9.])[+\-](?=[ \t]*\d))?[ \t]*(?P<num>{NUM_BODY})"
    rf"(?:\s*(?:±|\+/-)\s*(?P<tol>{SIMPLE_NUM})|\s*[~\-–]\s*(?P<hi_sign>[+\-])?[ \t]*(?P<hi>{SIMPLE_NUM}))?"
    rf"\s*(?P<unit>{UNIT_PATTERN})?"
)
INVISIBLE_FILLERS = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180e\u2800\u3164\uffa0")
UNIT_BODY_EXTRA = r"(?:毫米|微米|厘米|米|牛·?米|牛米|千牛|牛|兆帕|千帕|帕|小时|分钟|秒|千克|公斤|克|摄氏度|安|伏|瓦|欧|巴|升|毫升|件|个|套|мм|см|м|Н·м|кН|Н|МПа|кПа|Па|ч|мин|с|кг|г|Std\.?|hours?|minutes?|seconds?|millimet(?:er|re)s?|centimet(?:er|re)s?|met(?:er|re)s?|kilograms?|grams?|min|ms|s|bar|psi|dB|kHz|Hz|mV|V|mA|A|kW|W|mL|L|µm|°F|pcs|pc|sets?|ea|шт\.?|Stk\.?)"
BODY_QUANT_RE = re.compile(
    rf"(?P<comp>>=|<=|≥|≤|≧|≦|±|\+/-|<|>)?"
    rf"(?:\s*(?P<diam>[{DIAMETER_CHARS}]))?\s*"
    rf"(?P<sign>(?<![A-Za-z0-9.])[+\-](?=[ \t]*\d))?[ \t]*(?P<num>{NUM_BODY})"
    rf"(?:\s*(?:±|\+/-)\s*(?P<tol>{SIMPLE_NUM})|\s*[~\-–]\s*(?P<hi_sign>[+\-])?[ \t]*(?P<hi>{SIMPLE_NUM}))?"
    rf"\s*(?:{UNIT_PATTERN}|{UNIT_BODY_EXTRA}(?![A-Za-z\u0400-\u04ff]))(?:\s*/\s*(?:{UNIT_ALPHA}|{UNIT_BODY_EXTRA}(?![A-Za-z\u0400-\u04ff])))?"
)
XML_TAG_RE = re.compile(r"</?[rx]\b[^>]*>")
X_PLACEHOLDER_RE = re.compile(r"<\s*x\s+id\s*=\s*['\"][^'\"]+['\"]\s*/\s*>")
R_TAG_HINT_RE = re.compile(r"<r(?:\s|>|/)|</r\b")
X_TAG_HINT_RE = re.compile(r"<x(?:\s|>|/)|</x\b")
BARE_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)")
NON_X_LT_RE = re.compile(r"<(?!(?:/?x(?=[\s/>]|$)))")
UNICODE_WS_RE = re.compile(r"[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\t]+")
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


def _escape_plain_x_xml(text: str) -> str:
    """对不含 <r> 样式标签的纯文本+占位符串，仅转义非 <x/> 占位符的裸 '&' 与 '<'（如 <= 0.15 mm、Q&T）。"""
    return NON_X_LT_RE.sub("&lt;", BARE_AMP_RE.sub("&amp;", text))


def _normalize_xml_bindings(text: str) -> tuple[bool, list[tuple[str, str]]]:
    """校验 <r id="..."> 与 <x id="..."/> XML 合法性，并返回 (所属 r_id, x_id) 绑定序列。"""
    has_r = bool(R_TAG_HINT_RE.search(text))
    has_x = bool(X_TAG_HINT_RE.search(text))
    if not has_r and not has_x:
        return True, []
    xml_text = text if has_r else _escape_plain_x_xml(text)
    try:
        root = ET.fromstring(f"<seg>{xml_text}</seg>")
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
    """剥离 <r>/<x> 内联样式标签并还原 XML 转义（如 &lt;5 mm -> <5 mm）。"""
    if not text:
        return ""
    has_r = bool(R_TAG_HINT_RE.search(text))
    has_x = bool(X_TAG_HINT_RE.search(text))
    if has_r or has_x:
        xml_text = text if has_r else _escape_plain_x_xml(text)
        try:
            return "".join(ET.fromstring(f"<seg>{xml_text}</seg>").itertext())
        except ET.ParseError:
            return html.unescape(XML_TAG_RE.sub("", text))
    return text


def strip_invisible(text: str) -> str:
    """P1-12: 剔除空白、Unicode 控制/格式字符（Cf/Cc）及不可见占位填充符（如 U+3164/U+2800/U+FFA0）。"""
    if not text:
        return ""
    return "".join(
        ch for ch in text
        if not ch.isspace() and ch not in INVISIBLE_FILLERS and unicodedata.category(ch) not in ("Cf", "Cc")
    )


def has_translatable_body(masked_text: str, dnt_values: list[str] | None = None) -> bool:
    """P1-12: 剥离 <r> 标签、<x id/> 占位符、受保护编码、数值+工程单位及不可见填充符后，检查是否仍有真实字母/汉字正文。"""
    if not masked_text:
        return False
    body = extract_visible_text(X_PLACEHOLDER_RE.sub(" ", masked_text))
    for val in sorted((v for v in (dnt_values or []) if v), key=len, reverse=True):
        body = body.replace(val, " ")
    body = LEADING_ENDASH_RE.sub("-", UNICODE_WS_RE.sub(" ", body).translate(UNICODE_MINUS_TRANS))
    body = BODY_QUANT_RE.sub(" ", body)
    return any(ch.isalpha() for ch in strip_invisible(body))


def _normalize_quant_text(text: str) -> str:
    vis = UNICODE_WS_RE.sub(" ", extract_visible_text(text)).translate(UNICODE_MINUS_TRANS)
    vis = LEADING_ENDASH_RE.sub("-", vis)
    return ORDINAL_ZH_RE.sub(" ", ORDINAL_EN_RE.sub(" ", vis))


def _norm_num(raw: str) -> str:
    """统一英文千分位逗号（1,000 -> 1000）与欧式/德语小数逗号（0,15 / 0,125 / 12,5 -> 0.15 / 0.125 / 12.5）。"""
    if THOUSANDS_RE.fullmatch(raw):
        return raw.replace(",", "")
    return raw.replace(",", ".")


def extract_technical_quants(text: str) -> list[dict]:
    """提取带正负号（含 Unicode 空白与数学负号）、严格/非严格比较符、直径符、基准±公差、范围或工程单位的技术量。"""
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
            "num": sign_raw + _norm_num(m.group("num")), "tol": _norm_num(tol) if tol else "",
            "hi": (hi_sign + _norm_num(hi)) if hi else "", "unit": unit,
        })
    return out


def extract_plain_numbers(text: str) -> list[str]:
    return [_norm_num(m.group(0)) for m in re.finditer(NUM_BODY, _normalize_quant_text(text))]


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
    if not isinstance(tgt_masked, str) or not strip_invisible(tgt_masked) or not isinstance(tgt_restored, str) or not strip_invisible(tgt_restored):
        return {"status": "failed", "blockers": ["empty_translation: 译文为空或仅含空白/不可见字符"], "warnings": []}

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

    # P1-12: 剥离样式标签并剔除 Cf 不可见字符后判空，并检查原文含可翻译正文时译文是否只剩受保护编码
    src_vis, tgt_vis = extract_visible_text(src_raw), extract_visible_text(tgt_restored)
    if strip_invisible(src_vis) and not strip_invisible(tgt_vis):
        blockers.append("empty_translation: 剥离样式标签与不可见字符后译文可见内容为空")
    elif has_translatable_body(src_masked, list(dnt_map.values())) and not has_translatable_body(tgt_masked, list(dnt_map.values())):
        blockers.append("missing_translatable_body: 原文含可翻译正文，译文剔除受保护编码后无任何实际文字")

    for pid, orig_val in dnt_map.items():
        if re.sub(f"[{DIAMETER_CHARS}]", "Ø", orig_val) not in re.sub(f"[{DIAMETER_CHARS}]", "Ø", tgt_vis):
            blockers.append(f"dnt_missing({pid}): 缺失受保护编码 '{orig_val}'")

    # 2. 技术参数/正负号/公差/比较符/单位顺序联合核对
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
    # Q01 + P1-09（含 NBSP U+00A0 / NNBSP U+202F + 数学负号）+ P1-12（含 U+200B 与仅剩保护编码）
    for s_raw, s_m, t_m, t_r, dnt in (
        ("A 10 mm，B 20 mm", "A 10 mm，B 20 mm", "A 20 mm, B 10 mm", "A 20 mm, B 10 mm", {}),
        ("厚度 ≥5 mm", "厚度 ≥5 mm", "Thickness ≤5 mm", "Thickness ≤5 mm", {}),
        ("厚度 <5 mm", "厚度 <5 mm", "Thickness >5 mm", "Thickness >5 mm", {}),
        ('厚度 <r id="1">&lt;5 mm</r>', '厚度 <r id="1">&lt;5 mm</r>', 'Thickness <r id="1">&gt;5 mm</r>', 'Thickness <r id="1">&gt;5 mm</r>', {}),
        ("温度 -40 °C", "温度 -40 °C", "Temperature 40 °C", "Temperature 40 °C", {}),
        ("温度 \u2212\u00a040 °C", "温度 \u2212\u00a040 °C", "Temperature 40 °C", "Temperature 40 °C", {}),
        ("温度 \u2212\u202f40 °C", "温度 \u2212\u202f40 °C", "Temperature 40 °C", "Temperature 40 °C", {}),
        ("扭矩 85 ±5 N·m", "扭矩 85 ±5 N·m", "Torque 58 ±5 N·m", "Torque 58 ±5 N·m", {}),
        ("警示", "警示", "   ", "   ", {}),
        ('注意事项<r id="1">危险</r>', '注意事项<r id="1">危险</r>', '<r id="1">\u200b</r>', '<r id="1">\u200b</r>', {}),
        ("禁止使用 EPDM", '禁止使用 <x id="P1"/>', '<x id="P1"/>', "EPDM", {"P1": "EPDM"}),
        ("A", '<r id="1"><x id="P1"/></r><x id="P2"/>', '<r id="1"><x id="P2"/></r><x id="P1"/>', "A", {}),
    ):
        res = run_semantic_qa(s_raw, s_m, t_m, t_r, dnt, [], eng)
        assert res["status"] == "failed", f"Expected blocker for {s_raw!r} -> {t_r!r}, got {res}"
    assert run_semantic_qa("温度 \u2212\u00a040 °C", "温度 \u2212\u00a040 °C", "Temp -40 °C", "Temp -40 °C", {}, [], eng)["status"] == "pass"
    assert run_semantic_qa("禁止使用 EPDM", '禁止使用 <x id="P1"/>', 'Do not use <x id="P1"/>', "Do not use EPDM", {"P1": "EPDM"}, [], eng)["status"] == "pass"
    assert run_semantic_qa('厚度 <r id="1">&lt;5 mm</r>', '厚度 <r id="1">&lt;5 mm</r>', 'Thickness <r id="1">&lt;5 mm</r>', 'Thickness <r id="1">&lt;5 mm</r>', {}, [], eng)["status"] == "pass"
    if eng.dnt_rules:
        m_epdm, d_epdm = eng.mask_dnt("选用EPDM材料")
        assert "EPDM" in d_epdm.values() and run_semantic_qa("选用EPDM材料", m_epdm, "Use NBR rubber", "Use NBR rubber", d_epdm, [], eng)["status"] == "failed"
        m_iso, d_iso = eng.mask_dnt("按ISO9227试验")
        assert "ISO9227" in d_iso.values() and run_semantic_qa("按ISO9227试验", m_iso, f"NSS per {m_iso}", "NSS per ISO9227", d_iso, [], eng)["status"] == "failed"
    assert GlossaryEngine(pack_paths, {"发黑": "Black"}).version_tag != GlossaryEngine(pack_paths, {"发黑": "Black Oxide"}).version_tag
    assert run_semantic_qa("第一项：长度 1,000 mm，材质 A356-T6", '第一项：长度 1,000 mm，材质 <x id="P1"/>',
                           '1st item: length 1000 mm, material <x id="P1"/>', '1st item: length 1000 mm, material A356-T6', {"P1": "A356-T6"}, [], eng)["status"] == "pass"
    t_full = eng.match_terms("全检及百分百检验") or [
        {"matched_surface": "全检", "matched_surfaces": ["全检", "百分百检验"], "zh": "全检", "aliases": ["百分百检验"],
         "en": "100% Inspection", "safe_short": "100% Insp.", "forbidden": [], "mandatory": False}
    ]
    assert run_semantic_qa("全检及百分百检验", "全检及百分百检验", "100% Inspection and 100% Inspection", "100% Inspection and 100% Inspection", {}, t_full, eng)["status"] == "pass"
    assert run_semantic_qa("全检，摆角 ≥28°", "全检，摆角 ≥28°", "100% Inspection, angle ≤28°", "100% Inspection, angle ≤28°", {}, t_full, eng)["status"] == "failed"
    # 纯文本 <x/> 与裸 <= / < / & 共存（非 <r>）放行；残缺 <x> 与 <r> 裸 < 仍阻断；德语小数逗号归一；ZFN/ZF-Norm/IEC 保护
    assert run_semantic_qa("EPDM, Q&T, <= 0,15 mm, < 5 mm", '<x id="P1"/>, Q&T, <= 0,15 mm, < 5 mm',
                           '<x id="P1"/> Q&T <= 0.15 mm <5 mm', "EPDM Q&T <= 0.15 mm <5 mm", {"P1": "EPDM"}, [], eng, "zh")["status"] == "pass"
    for s_m, t_m, t_r, dnt in (
        ('<x id="P1"/> <= 0,15 mm', '<x id="P1"> <= 0.15 mm', 'EPDM <= 0.15 mm', {"P1": "EPDM"}),
        ('<x id="P1"/> <= 0,15 mm', '<x id="P1"/></x> <= 0.15 mm', 'EPDM</x> <= 0.15 mm', {"P1": "EPDM"}),
        ('厚度 <r id="1">&lt;5 mm</r>', 'Thickness <r id="1"><5 mm</r>', 'Thickness <r id="1"><5 mm</r>', {}),
        ("Spiel <= 0,15 mm", "间隙 <= 0.51 mm", "间隙 <= 0.51 mm", {}),
        ("Drehmoment 85 ±0,5 N·m", "扭矩 85 ±5 N·m", "扭矩 85 ±5 N·m", {}),
    ):
        assert run_semantic_qa(s_m, s_m, t_m, t_r, dnt, [], eng, "zh")["status"] == "failed"
    assert run_semantic_qa("Temp -40,5 °C bis +120,5 °C, 85 ±0,5 N·m, 0,125 mm, 0,5~2,5 mm",
                           "Temp -40,5 °C bis +120,5 °C, 85 ±0,5 N·m, 0,125 mm, 0,5~2,5 mm",
                           "温度 -40.5 °C 至 +120.5 °C，85 ±0.5 N·m，0.125 mm，0.5~2.5 mm",
                           "温度 -40.5 °C 至 +120.5 °C，85 ±0.5 N·m，0.125 mm，0.5~2.5 mm", {}, [], eng, "zh")["status"] == "pass"
    assert run_semantic_qa("步骤 1,2,3 长度 5 mm", "步骤 1,2,3 长度 5 mm", "Steps 1, 2, 3 length 5 mm", "Steps 1, 2, 3 length 5 mm", {}, [], eng)["status"] == "pass"
    if eng.dnt_rules:
        m_zf, d_zf = eng.mask_dnt("Nach ZFN 13001-2, ZF-Norm 5032, ZF-NORM 100 und IEC 60529")
        assert set(d_zf.values()) == {"ZFN 13001-2", "ZF-Norm 5032", "ZF-NORM 100", "IEC 60529"}
    print("OK glossary_qa self-test passed (Q01/Q02/Q03/P1-09..12 + DE-decimal/XML-lt/ZF-STD verified)")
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
