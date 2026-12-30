#!/usr/bin/env python3
"""纯 Python 标准库双向术语匹配、禁译掩码、分级语义 QA 与 BabelDOC 译后页级体检引擎（零编译依赖）。"""
from __future__ import annotations

import argparse, hashlib, html, json, re, sys, unicodedata
from collections import Counter
import xml.etree.ElementTree as ET
from pathlib import Path

DIAMETER_CHARS = "Ø∅Φφø"
COMP_MAP = {"≥": ">=", "≧": ">=", ">=": ">=", "≤": "<=", "≦": "<=", "<=": "<=", "<": "<", ">": ">", "±": "±", "+/-": "±"}
UNIT_ALPHA_ML = (
    r"N·m|N\.m|Nm|mm|μm|µm|um|cm|ms|minutes?|mins?|min|kN|MPa|GPa|kPa|Pa|HRC|HBW|HV|"
    r"hours?|hrs?|hr|kg|rpm|seconds?|secs?|sec|mA|mV|kW|kHz|Hz|bar|psi|dB|mL|kJ|kΩ|MΩ|"
    r"°F|℉|(?:[A-Za-z-]+\s+){0,2}[Cc]ycles?|-?[Cc]ycles?|cyc"
)
UNIT_ALPHA_1N, UNIT_ALPHA_1 = r"[mNhgsVWLJΩ]", r"[mNhgsVWLJΩA]"
UNIT_A_QUAL = r"(?i:max|min|nom|rms|peak|dc|ac|typ|avg|rated|at|to|per|or|and)(?![A-Za-z0-9])"
UNIT_ZH = r"牛·?米|牛米|千牛|兆帕|千帕|毫米|微米|厘米|毫秒|小时|分钟|秒|千克|公斤|摄氏度|华氏度|毫安|安培|毫伏|伏特|千瓦|瓦特|千赫兹?|赫兹|分贝|毫升|千焦|焦耳|次循环|次|循环(?![\u4e00-\u9fff])"
UNIT_ML_PAT = rf"(?:°C|℃|°|%|(?:{UNIT_ALPHA_ML})(?![A-Za-z0-9]))"
UNIT_SL_PAT = rf"(?:{UNIT_ALPHA_1}(?![A-Za-z0-9\-])|{UNIT_ZH})"
UNIT_NL1_PAT = rf"(?:{UNIT_ALPHA_1N}(?![A-Za-z0-9\-])|A(?![A-Za-z0-9\-])(?=[ \t]+{UNIT_A_QUAL}|(?![ \t]+[a-z])))"
UNIT_NORM_MAP = {
    "℃": "°C", "摄氏度": "°C", "℉": "°F", "华氏度": "°F", "N.m": "N·m", "Nm": "N·m", "牛·米": "N·m", "牛米": "N·m",
    "um": "μm", "µm": "μm", "微米": "μm", "毫米": "mm", "厘米": "cm", "毫秒": "ms", "千牛": "kN", "兆帕": "MPa", "千帕": "kPa", "千克": "kg", "公斤": "kg",
    "毫安": "mA", "安培": "A", "毫伏": "mV", "伏特": "V", "千瓦": "kW", "瓦特": "W", "千赫兹": "kHz", "千赫": "kHz", "赫兹": "Hz", "分贝": "dB", "毫升": "mL", "千焦": "kJ", "焦耳": "J",
    "小时": "h", "hour": "h", "hours": "h", "hrs": "h", "hr": "h", "分钟": "min", "minute": "min", "minutes": "min", "mins": "min",
    "秒": "s", "second": "s", "seconds": "s", "secs": "s", "sec": "s", "次循环": "cycles", "次": "cycles", "循环": "cycles", "cycle": "cycles", "cycles": "cycles", "cyc": "cycles",
}
UNIT_DIM_MAP = {
    "mm": "len", "cm": "len", "m": "len", "μm": "len", "N": "force", "kN": "force", "Pa": "press", "kPa": "press", "MPa": "press", "GPa": "press", "bar": "press", "psi": "press",
    "ms": "time", "s": "time", "min": "time", "h": "time", "g": "mass", "kg": "mass", "N·m": "torque", "°C": "temp", "°F": "temp", "°": "angle", "HRC": "hard", "HBW": "hard", "HV": "hard",
    "mA": "curr", "A": "curr", "mV": "volt", "V": "volt", "W": "pwr", "kW": "pwr", "Hz": "freq", "kHz": "freq", "rpm": "freq", "Ω": "res", "kΩ": "res", "MΩ": "res",
    "J": "energy", "kJ": "energy", "L": "vol", "mL": "vol", "dB": "db", "%": "pct", "cycles": "cnt", "ratio_spec": "ratio", "": "none",
}
RATIO_SPEC_RE = re.compile(
    rf"(?P<comp>>=|<=|≥|≤|≧|≦|<|>)?[ \t]*(?<![A-Za-z0-9:.])(?P<a>\d+(?:[.,]\d+)?)(?::| : )(?P<b>\d+(?:[.,]\d+)?)"
    rf"(?![A-Za-z0-9:]|\.\d|\s*(?:{UNIT_ML_PAT}|{UNIT_ZH})|[ \t]*{UNIT_SL_PAT}|[ \t]*\r?\n[ \t]*{UNIT_NL1_PAT})"
)
THOUSANDS_RE, SINGLE_EU3_RE, EU3_IN_TEXT_RE = re.compile(r"^[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$"), re.compile(r"^[1-9]\d{0,2},\d{3}$"), re.compile(r"(?<![\d,])[1-9]\d{0,2},\d{3}(?![\d,])")
EU_DEC_CUE_RE, DOT_DEC_RE, MULTI_THOU_RE, ISO_DATE_RE = re.compile(r"(?<![\d,])(?:0,\d+|\d+,\d{1,2})(?![\d,])"), re.compile(r"\d+\.\d+"), re.compile(r"\d+,\d{3},\d{3}"), re.compile(r"(?<!\d)(?:19|20)\d{2}-\d{2}-\d{2}(?!\d)")
NUM_BODY = r"(?<![\d,])[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?(?![\d,])|(?<![\d,])0,\d+(?![\d,])|(?<![\d,])\d+,\d{1,2}(?![\d,])|\d+(?:\.\d+)?"
SIMPLE_NUM = r"0,\d+(?![\d,])|\d+,\d{1,2}(?![\d,])|\d+(?:\.\d+)?"
QUANT_RE = re.compile(
    rf"(?:(?P<comp>>=|<=|≥|≤|≧|≦|±|\+/-|<|>)(?:[ \t]*(?:[\u4e00-\u9fff]{{1,6}}的|(?:Grade|Class|Level)[ \t]+))?)?"
    rf"(?:[ \t]*(?P<diam>[{DIAMETER_CHARS}]))?[ \t]*"
    rf"(?:(?P<sign>(?<![A-Za-z0-9.])[+\-])[ \t]*(?:\r?\n[ \t]*)?(?=\d))?(?P<num>{NUM_BODY})"
    rf"(?:[ \t]*(?:±|\+/-)[ \t]*(?P<tol>{SIMPLE_NUM})|[ \t]*[~\-–][ \t]*(?P<hi_sign>[+\-])?[ \t]*(?P<hi>{SIMPLE_NUM}))?"
    rf"(?:(?:\s*|(?=-?[Cc]ycles?(?![A-Za-z0-9])))(?P<unit>{UNIT_ML_PAT})|[ \t]*(?P<unit_s>{UNIT_SL_PAT})|[ \t]*\r?\n[ \t]*(?P<unit_s2>{UNIT_NL1_PAT}))?"
)
DIM23_RE, PASTEGUARD_SPLIT_RE = re.compile(r"(?<![A-Za-z0-9])[23][Dd](?![A-Za-z0-9])"), re.compile(r"\[\[\s*[A-Za-z0-9_\-]{1,48}(?:\s+[A-Za-z0-9_\-]{1,48}){0,4}\s*\]\]")
INVISIBLE_FILLERS = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180e\u2800\u3164\uffa0")
UNIT_BODY_CORE = r"(?:N·m|N\.m|Nm|mm|μm|um|cm|m|kN|N|MPa|GPa|kPa|Pa|HRC|HBW|HV|hrs?|h|kg|g|rpm)(?![A-Za-z])"
UNIT_BODY_EXTRA = r"(?:毫米|微米|厘米|米|牛·?米|牛米|千牛|牛|兆帕|千帕|帕|小时|分钟|秒|千克|公斤|克|摄氏度|安|伏|瓦|欧|巴|升|毫升|件|个|套|мм|см|м|Н·м|кН|Н|МПа|кПа|Па|ч|мин|с|кг|г|Std\.?|hours?|minutes?|seconds?|millimet(?:er|re)s?|centimet(?:er|re)s?|met(?:er|re)s?|kilograms?|grams?|min|ms|s|bar|psi|dB|kHz|Hz|mV|V|mA|A|kW|W|mL|L|µm|°F|pcs|pc|sets?|ea|шт\.?|Stk\.?)(?![A-Za-z\u0400-\u04ff])"
BODY_QUANT_RE = re.compile(
    rf"(?P<comp>>=|<=|≥|≤|≧|≦|±|\+/-|<|>)?(?:\s*(?P<diam>[{DIAMETER_CHARS}]))?\s*"
    rf"(?P<sign>(?<![A-Za-z0-9.])[+\-](?=[ \t]*\d))?[ \t]*(?P<num>{NUM_BODY})"
    rf"(?:\s*(?:±|\+/-)\s*(?P<tol>{SIMPLE_NUM})|\s*[~\-–]\s*(?P<hi_sign>[+\-])?[ \t]*(?P<hi>{SIMPLE_NUM}))?"
    rf"\s*(?:°C|℃|°|%|{UNIT_BODY_CORE}|{UNIT_BODY_EXTRA})(?:\s*/\s*(?:{UNIT_BODY_CORE}|{UNIT_BODY_EXTRA}))?"
)
XML_TAG_RE = re.compile(r"</?[rx]\b[^>]*>")
X_PLACEHOLDER_RE = re.compile(r"<\s*x\s+id\s*=\s*['\"][^'\"]+['\"]\s*/\s*>")
R_TAG_HINT_RE, X_TAG_HINT_RE = re.compile(r"<r(?:\s|>|/)|</r\b"), re.compile(r"<x(?:\s|>|/)|</x\b")
BARE_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)")
NON_X_LT_RE = re.compile(r"<(?!(?:/?x(?=[\s/>]|$)))")
UNICODE_WS_RE = re.compile(r"[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\t]+")
UNICODE_MINUS_TRANS = str.maketrans({"\u2212": "-", "\ufe63": "-", "\uff0d": "-"})
LEADING_ENDASH_RE = re.compile(r"(?<![A-Za-z0-9.])[\u2013\u2014](?=[ \t]*\d)")
ORDINAL_ZH_RE, ORDINAL_EN_RE = re.compile(r"第[一二三四五六七八九十百0-9]+"), re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class GlossaryEngine:
    def __init__(self, pack_paths: list[Path] | None = None, extra_terms: dict[str, str] | None = None, pack_dicts: list[dict] | None = None):
        self.dnt_rules, self.narrowing_guards, self.entries_by_src, self.entries_by_en, self.by_first, self.pack_versions = [], [], {}, {}, {}, []
        loaded = ([(str(d.get("pack_id", f"pack_{i}")), d) for i, d in enumerate(pack_dicts)] if pack_dicts is not None
                  else [(p.stem, json.loads(p.read_text(encoding="utf-8"))) for p in (pack_paths or [])])
        all_recs: list[dict] = []
        for fallback_id, data in loaded:
            self.pack_versions.append(f"{data.get('pack_id', fallback_id)}@{data.get('version', '0')}")
            for rule in data.get("dnt_regex_rules", []): self.dnt_rules.append((rule["id"], re.compile(rule["pattern"])))
            self.narrowing_guards.extend(data.get("narrowing_guards", []))
            for entry in data.get("entries", []):
                canonical, aliases = entry["zh"], list(entry.get("aliases", []))
                rec = {"id": entry.get("id", canonical), "zh": canonical, "aliases": aliases, "en": entry["en"],
                       "safe_short": entry.get("safe_short", ""), "forbidden": entry.get("forbidden", []),
                       "mandatory": bool(entry.get("mandatory", False)), "layer": data.get("layer", "L1_domain")}
                all_recs.append(rec); self.entries_by_src[canonical] = rec
                for alias in aliases: self.entries_by_src[alias] = rec
        for rec in all_recs:
            if rec["en"]: self.entries_by_en[rec["en"].lower()] = (rec["en"], rec)
        for rec in all_recs:
            if (ss := rec.get("safe_short", "")): self.entries_by_en.setdefault(ss.lower(), (ss, rec))
        if extra_terms:
            norm = json.dumps(sorted((str(k), str(v)) for k, v in extra_terms.items()), ensure_ascii=False)
            self.pack_versions.append(f"task_override@{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:12]}")
            for k, v in extra_terms.items():
                rec = {"id": f"OVR-{k}", "zh": k, "aliases": [], "en": v, "safe_short": "", "forbidden": [], "mandatory": True, "layer": "L3_override"}
                self.entries_by_src[k] = rec
                if not CJK_RE.search(k) and CJK_RE.search(v): self.entries_by_en[k.lower()] = (k, {**rec, "zh": v, "en": k})
                elif v and not CJK_RE.search(v): self.entries_by_en[v.lower()] = (v, rec)
        for src in self.entries_by_src:
            if src: self.by_first.setdefault(src[0], []).append(src)
        for ch in self.by_first: self.by_first[ch].sort(key=len, reverse=True)
        en_keys = sorted(self.entries_by_en.keys(), key=lambda s: (-len(s), s))
        self._en_re = re.compile(rf"(?<![A-Za-z0-9])(?:{'|'.join(re.escape(k) for k in en_keys)})(?![A-Za-z0-9])", re.IGNORECASE) if en_keys else None

    @property
    def version_tag(self) -> str: return "+".join(self.pack_versions) or "none"
    def match_terms(self, text: str, target_lang: str = "en", reverse: bool | None = None) -> list[dict]:
        """双向术语最长覆盖优先匹配：默认 ZH→EN，target_lang 以 zh 开头或 reverse=True 时走 EN→ZH 词边界匹配。"""
        use_en = reverse if reverse is not None else target_lang.lower().startswith("zh")
        if use_en:
            if not self._en_re or not text: return []
            hits: list[dict] = []; by_canon: dict[str, dict] = {}
            for m in self._en_re.finditer(text):
                surf = m.group(0); orig_key, rec = self.entries_by_en[surf.lower()]
                if len(orig_key) <= 2 and orig_key.isalpha() and orig_key.isupper() and surf != orig_key: continue
                if rec["zh"] not in by_canon:
                    hit = {"direction": "en2zh", "matched_surface": surf, "matched_surfaces": [surf], **rec}
                    by_canon[rec["zh"]] = hit; hits.append(hit)
                elif surf not in by_canon[rec["zh"]]["matched_surfaces"]: by_canon[rec["zh"]]["matched_surfaces"].append(surf)
            return hits
        hits, by_canon, i, n = [], {}, 0, len(text)
        while i < n:
            cands, matched = self.by_first.get(text[i]), False
            if cands:
                for term in cands:
                    if text.startswith(term, i):
                        rec = self.entries_by_src[term]
                        if rec["zh"] not in by_canon:
                            hit = {"matched_surface": term, "matched_surfaces": [term], **rec}
                            by_canon[rec["zh"]] = hit; hits.append(hit)
                        elif term not in by_canon[rec["zh"]]["matched_surfaces"]: by_canon[rec["zh"]]["matched_surfaces"].append(term)
                        i += len(term); matched = True; break
            if not matched: i += 1
        return hits
    def mask_dnt(self, text: str) -> tuple[str, dict[str, str]]:
        spans = sorted(((m.start(), m.end(), m.group(0)) for _rid, pat in self.dnt_rules for m in pat.finditer(text)), key=lambda s: (s[0], -(s[1] - s[0])))
        kept, last_end = [], -1
        for st, ed, val in spans:
            if st >= last_end: kept.append((st, ed, val)); last_end = ed
        if not kept: return text, {}
        parts, mapping, cur = [], {}, 0
        for idx, (st, ed, val) in enumerate(kept, 1):
            pid = f"P{idx}"; parts.extend((text[cur:st], f'<x id="{pid}"/>')); mapping[pid] = val; cur = ed
        parts.append(text[cur:]); return "".join(parts), mapping
    def restore_dnt(self, text: str, mapping: dict[str, str]) -> str:
        out = text
        for pid, val in mapping.items(): out = re.sub(rf"<\s*x\s+id\s*=\s*['\"]{re.escape(pid)}['\"]\s*/\s*>", val, out)
        return out


def _escape_plain_x_xml(text: str) -> str: return NON_X_LT_RE.sub("&lt;", BARE_AMP_RE.sub("&amp;", text))
def _normalize_xml_bindings(text: str) -> tuple[bool, list[tuple[str, str]]]:
    has_r, has_x = bool(R_TAG_HINT_RE.search(text)), bool(X_TAG_HINT_RE.search(text))
    if not has_r and not has_x: return True, []
    try: root = ET.fromstring(f"<seg>{text if has_r else _escape_plain_x_xml(text)}</seg>")
    except ET.ParseError: return False, []
    bindings: list[tuple[str, str]] = []
    def walk(node: ET.Element, cur_r: str) -> None:
        nr = node.attrib.get("id", "") if node.tag == "r" else cur_r
        if node.tag == "x": bindings.append((cur_r, node.attrib.get("id", "")))
        for ch in node: walk(ch, nr)
    walk(root, ""); return True, bindings
def extract_visible_text(text: str) -> str:
    if not text: return ""
    has_r, has_x = bool(R_TAG_HINT_RE.search(text)), bool(X_TAG_HINT_RE.search(text))
    if has_r or has_x:
        try: return "".join(ET.fromstring(f"<seg>{text if has_r else _escape_plain_x_xml(text)}</seg>").itertext())
        except ET.ParseError: return html.unescape(XML_TAG_RE.sub("", text))
    return text
def strip_invisible(text: str) -> str:
    return "" if not text else "".join(ch for ch in text if not ch.isspace() and ch not in INVISIBLE_FILLERS and unicodedata.category(ch) not in ("Cf", "Cc"))
def has_translatable_body(masked_text: str, dnt_values: list[str] | None = None) -> bool:
    if not masked_text: return False
    body = extract_visible_text(X_PLACEHOLDER_RE.sub(" ", masked_text))
    for val in sorted((v for v in (dnt_values or []) if v), key=len, reverse=True): body = body.replace(val, " ")
    body = BODY_QUANT_RE.sub(" ", LEADING_ENDASH_RE.sub("-", UNICODE_WS_RE.sub(" ", body).translate(UNICODE_MINUS_TRANS)))
    return any(ch.isalpha() for ch in strip_invisible(body))
def _normalize_quant_text(text: str) -> str:
    return DIM23_RE.sub(" ", ORDINAL_ZH_RE.sub(" ", ORDINAL_EN_RE.sub(" ", LEADING_ENDASH_RE.sub("-", UNICODE_WS_RE.sub(" ", extract_visible_text(text)).translate(UNICODE_MINUS_TRANS)))))
def _norm_num(raw: str, eu_decimal: bool = False) -> str:
    return raw.replace(",", ".") if (eu_decimal and SINGLE_EU3_RE.fullmatch(raw)) else (raw.replace(",", "") if THOUSANDS_RE.fullmatch(raw) else raw.replace(",", "."))
def _is_eu_decimal_context(src: str) -> bool:
    return bool(EU3_IN_TEXT_RE.search(src) and EU_DEC_CUE_RE.search(src) and not DOT_DEC_RE.search(src) and not MULTI_THOU_RE.search(src))
def _find_leaked_pasteguard(src_text: str, tgt_text: str) -> list[str]:
    s_set = {re.sub(r"\s+", "", m.group(0)) for m in PASTEGUARD_SPLIT_RE.finditer(src_text)}
    return sorted({re.sub(r"\s+", "", m.group(0)) for m in PASTEGUARD_SPLIT_RE.finditer(tgt_text) if re.sub(r"\s+", "", m.group(0)) not in s_set})
def _norm_unit(raw: str) -> str:
    u = raw.strip().lstrip("-")
    if not u: return ""
    if u in UNIT_NORM_MAP: return UNIT_NORM_MAP[u]
    low = u.lower()
    return UNIT_NORM_MAP[low] if low in UNIT_NORM_MAP else ("cycles" if low.endswith(("cycle", "cycles")) else u)
def extract_technical_quants(text: str, eu_decimal: bool = False) -> list[dict]:
    clean, found, r_spans = ISO_DATE_RE.sub(" ", _normalize_quant_text(text)), [], []
    for rm in RATIO_SPEC_RE.finditer(clean):
        r_spans.append((rm.start(), rm.end())); rc = rm.group("comp") or ""
        found.append((rm.start(), {"comp": COMP_MAP.get(rc, rc), "diam": "", "num": f"{_norm_num(rm.group('a'), eu_decimal)}:{_norm_num(rm.group('b'), eu_decimal)}", "tol": "", "hi": "", "unit": "ratio_spec"}))
    for m in QUANT_RE.finditer(clean):
        if any(m.start() < re_ and m.end() > rs for rs, re_ in r_spans): continue
        comp_raw, diam_raw, sign_raw = m.group("comp") or "", m.group("diam") or "", m.group("sign") or ""
        tol, hi, hi_sign = m.group("tol") or "", m.group("hi") or "", m.group("hi_sign") or ""
        unit = _norm_unit(m.group("unit") or m.group("unit_s") or m.group("unit_s2") or "")
        if not (comp_raw or diam_raw or sign_raw or tol or hi or unit): continue
        found.append((m.start(), {"comp": COMP_MAP.get(comp_raw, comp_raw), "diam": "Ø" if diam_raw else "",
                      "num": sign_raw + _norm_num(m.group("num"), eu_decimal), "tol": _norm_num(tol, eu_decimal) if tol else "",
                      "hi": (hi_sign + _norm_num(hi, eu_decimal)) if hi else "", "unit": unit}))
    return [q for _, q in sorted(found, key=lambda x: x[0])]
def extract_plain_numbers(text: str, eu_decimal: bool = False) -> list[str]:
    return [_norm_num(m.group(0), eu_decimal) for m in re.finditer(NUM_BODY, _normalize_quant_text(text))]


def _neutralize_term_num_diffs(src_raw: str, tgt_restored: str, matched_terms: list[dict]) -> tuple[str, str]:
    src_eff, tgt_eff = src_raw, tgt_restored
    for term in matched_terms:
        is_en2zh = term.get("direction") == "en2zh"
        src_list = ([term.get("matched_surface", ""), term.get("en", ""), term.get("safe_short", "")] + list(term.get("matched_surfaces", []))) if is_en2zh else ([term.get("matched_surface", ""), term.get("zh", "")] + list(term.get("matched_surfaces", [])) + list(term.get("aliases", [])))
        tgt_list = ([term.get("zh", "")] + list(term.get("aliases", []))) if is_en2zh else [term.get("en", ""), term.get("safe_short", "")]
        surfaces = sorted({s for s in src_list if s}, key=len, reverse=True)
        if not surfaces: continue
        surf_pat = re.compile("|".join(re.escape(s) for s in surfaces), re.IGNORECASE if is_en2zh else 0)
        src_hits = list(surf_pat.finditer(src_eff))
        if (budget := len(src_hits)) <= 0: continue
        ref = src_hits[0].group(0)
        sq, sn = Counter(json.dumps(x, sort_keys=True) for x in extract_technical_quants(ref)), Counter(extract_plain_numbers(ref))
        for v in sorted({v for v in tgt_list if v}, key=len, reverse=True):
            if budget <= 0: break
            if Counter(json.dumps(x, sort_keys=True) for x in extract_technical_quants(v)) == sq and Counter(extract_plain_numbers(v)) == sn: continue
            pat = (r"(?<![A-Za-z0-9])" if (v[0].isascii() and v[0].isalnum()) else "") + re.escape(v) + (r"(?![A-Za-z0-9])" if (v[-1].isascii() and v[-1].isalnum()) else "")
            tgt_eff, hits = re.subn(pat, " ", tgt_eff, count=budget, flags=re.IGNORECASE)
            if hits > 0: src_eff = surf_pat.sub(" ", src_eff, count=hits); budget -= hits
    return src_eff, tgt_eff


def _quants_compatible(src_q: list[dict], tgt_q: list[dict]) -> tuple[bool, str]:
    if src_q == tgt_q: return True, ""
    if sorted(json.dumps(x, sort_keys=True) for x in src_q) == sorted(json.dumps(x, sort_keys=True) for x in tgt_q):
        dim = lambda q: UNIT_DIM_MAP.get(q["unit"], q["unit"])
        if all([x for x in src_q if dim(x) == d] == [x for x in tgt_q if dim(x) == d] for d in {dim(x) for x in src_q}):
            return True, ""
        return False, f"tech_param_order_swapped: 同物理量纲技术参数先后归属疑似互换 src={src_q} tgt={tgt_q}"
    return False, f"tech_quant_mismatch: 数值/符号/公差/单位不一致 src={src_q} tgt={tgt_q}"


def _guard_triggered(guard: dict, src_vis: str) -> bool:
    if guard.get("source_must_match_regex"): return bool(re.search(guard["source_must_match_regex"], src_vis))
    if not (must := guard.get("source_must_contain", "")): return False
    flex = re.sub(r"\s+", r"\\s*", re.escape(must))
    return bool(re.search(rf"(?<![A-Za-z0-9]){flex}(?![A-Za-z0-9])", src_vis))


def run_semantic_qa(
    src_raw: str, src_masked: str, tgt_masked: str, tgt_restored: str,
    dnt_map: dict[str, str], matched_terms: list[dict], engine: GlossaryEngine, target_lang: str = "en",
) -> dict:
    if not isinstance(tgt_masked, str) or not strip_invisible(tgt_masked) or not isinstance(tgt_restored, str) or not strip_invisible(tgt_restored):
        return {"status": "failed", "blockers": ["empty_translation: 译文为空或仅含空白/不可见字符"], "warnings": []}
    blockers: list[str] = []; warnings: list[str] = []

    # 1. 占位符 XML、归属绑定、PasteGuard [[...]] 残留、空壳与 DNT 校验
    s_ok, s_bind = _normalize_xml_bindings(src_masked)
    t_ok, t_bind = _normalize_xml_bindings(tgt_masked)
    if not t_ok: blockers.append("placeholder_xml_malformed: 译文占位符或样式标签 XML 结构损坏")
    elif s_ok:
        if (s_ids := sorted(x for _, x in s_bind)) != (t_ids := sorted(x for _, x in t_bind)):
            blockers.append(f"placeholder_mismatch: 原文={s_ids}, 译文={t_ids}")
        elif sorted(s_bind) != sorted(t_bind):
            blockers.append(f"placeholder_style_binding_swapped: 原文绑定={s_bind}, 译文绑定={t_bind}")
    if re.search(r"<\s*x\s+id\s*=", tgt_restored): blockers.append("placeholder_unrestored: 译文仍残留未还原占位符")

    src_vis, tgt_vis = extract_visible_text(src_raw), extract_visible_text(tgt_restored)
    if strip_invisible(src_vis) and not strip_invisible(tgt_vis):
        blockers.append("empty_translation: 剥离样式标签与不可见字符后译文可见内容为空")
    elif has_translatable_body(src_masked, list(dnt_map.values())) and not has_translatable_body(tgt_masked, list(dnt_map.values())):
        blockers.append("missing_translatable_body: 原文含可翻译正文，译文剔除受保护编码后无任何实际文字")
    for pid, orig_val in dnt_map.items():
        if re.sub(f"[{DIAMETER_CHARS}]", "Ø", orig_val) not in re.sub(f"[{DIAMETER_CHARS}]", "Ø", tgt_vis):
            blockers.append(f"dnt_missing({pid}): 缺失受保护编码 '{orig_val}'")
    if (leaked_pg := _find_leaked_pasteguard(src_vis, tgt_vis)):
        blockers.append(f"pasteguard_placeholder_leaked: 译文意外残留脱敏占位符 {leaked_pg[:5]}")

    # 2. 技术参数/正负号/公差/比较符/单位顺序联合核对（同物理量纲保序 + 严格欧式 3 位小数）
    src_eff, tgt_eff = _neutralize_term_num_diffs(src_vis, tgt_vis, matched_terms)
    ok_q, q_err = _quants_compatible(extract_technical_quants(src_eff), extract_technical_quants(tgt_eff))
    used_eu = False
    if not ok_q and _is_eu_decimal_context(src_eff):
        if _quants_compatible(extract_technical_quants(src_eff, True), extract_technical_quants(tgt_eff, True))[0]:
            ok_q, used_eu = True, True
    if not ok_q: blockers.append(q_err)

    # 3. 普通数字集合告警检查
    if not blockers:
        sn, tn = sorted(extract_plain_numbers(src_eff, used_eu)), sorted(extract_plain_numbers(tgt_eff, used_eu))
        if sn != tn and not (not used_eu and _is_eu_decimal_context(src_eff) and sorted(extract_plain_numbers(src_eff, True)) == sorted(extract_plain_numbers(tgt_eff, True))):
            warnings.append(f"plain_number_diff: 普通数值集合差异 src={sn} tgt={tn}")

    # 4. 技术标准防擅自缩小（兼容 ISO 9227 / ISO9227）
    for guard in engine.narrowing_guards:
        if _guard_triggered(guard, src_vis) and not any(tok in src_vis for tok in guard.get("source_must_not_contain_any", [])):
            if re.search(guard["target_forbidden_regex"], tgt_vis):
                blockers.append(f"standard_narrowed({guard['id']}): {guard['reason']}")

    # 5. 双向术语遵循与禁用词检查
    low_tgt = tgt_vis.lower()
    for term in matched_terms:
        if term.get("direction") == "en2zh":
            expected_zh = [x for x in ([term.get("zh", "")] + list(term.get("aliases", []))) if x]
            if expected_zh and not any(exp in tgt_vis for exp in expected_zh):
                msg = f"term_deviation: '{term['matched_surface']}' 建议使用 '{term['zh']}'"
                (blockers if term.get("mandatory") else warnings).append(("mandatory_" + msg) if term.get("mandatory") else msg)
            continue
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


SOFT_TAIL_RE = re.compile(r"(?:(?:DIN|EN|ISO|IEC|IATF|ASME|ASTM|SAE|JIS|VDA|GB/T|QC/T|JB/T|ZFN)|(?:>=|<=|≥|≤|<|>|±|\+/-)|[A-Za-z0-9.]-)$")
SOFT_HEAD_RE = re.compile(r"^(?:(?:kN|MPa|GPa|kPa|Pa|N·m|Nm|mm|μm|µm|um|cm|ms|min|hrs?|cycles?|°C|℃|°|%|小时|分钟|毫米|微米|厘米|牛·米|牛米|千牛|兆帕|千帕|千克|公斤|摄氏度|次)(?![A-Za-z0-9])|[YBJ]\d|\d{3,6}\b)")
COL_SIGN_TAIL_RE, COL_UNIT_HEAD_RE = re.compile(r"(?<![A-Za-z0-9.])[+\-\u2212\u2013\u2014]$"), re.compile(rf"^(?:{UNIT_ML_PAT}|{UNIT_NL1_PAT}|{UNIT_ZH})")
def _join_soft_lines(raw: str) -> str:
    out = ""
    for ln in (s.strip() for s in raw.splitlines() if s.strip()):
        if not out: out = ln
        elif ("\u4e00" <= out[-1] <= "\u9fff" and "\u4e00" <= ln[0] <= "\u9fff") or (len(out) >= 2 and out[-1] == "-" and (out[-2].isalnum() or out[-2] == ".") and ln[0].isalnum()): out += ln
        else: out += " " + ln
    return out

def audit_translated_pdf_pages(src_pdf: Path | str, tgt_pdf: Path | str, engine: GlossaryEngine | None = None, pages: list[int] | None = None) -> dict:
    """BabelDOC 译后页级体检：页数一致、同栏先合并再跨栏排序、精确禁译项、双向工程量/比例与同量纲顺序、裸数防篡改与跨行 [[...]] 零残留。"""
    import pymupdf  # type: ignore
    eng, sdoc, tdoc = engine or GlossaryEngine(), pymupdf.open(str(src_pdf)), pymupdf.open(str(tgt_pdf))
    try:
        sp, tp, audit_b = len(sdoc), len(tdoc), []
        if pages is not None:
            raw_req = [int(p) for p in pages]
            oob, sel = [p for p in raw_req if p < 1 or p > sp], sorted({p for p in raw_req if 1 <= p <= sp})
            if not sel or oob:
                pairs = []; audit_b.append(f"invalid_or_empty_pages_checked: requested={raw_req}, src_pages={sp}")
            elif tp == sp: pairs = [(p, p - 1, p - 1) for p in sel]
            elif tp == len(sel): pairs = [(p, p - 1, idx) for idx, p in enumerate(sel)]
            else: pairs = []; audit_b.append(f"page_count_mismatch: requested={len(sel)}, src_pages={sp}, tgt_pages={tp}")
        else:
            pairs = [(i + 1, i, i) for i in range(min(sp, tp))]
            if sp != tp or not pairs: audit_b.append(f"page_count_mismatch_or_empty: src_pages={sp}, tgt_pages={tp}")
        reports, leaked_all, failed_pages, tot_b, tot_w = [], [], [], len(audit_b), 0
        def _ptxt(pg) -> str:
            subs: list[list] = []
            for b in pg.get_text("dict").get("blocks", []):
                if b.get("type") != 0: continue
                cur = None
                for ln in b.get("lines", []):
                    t = "".join(s.get("text", "") for s in ln.get("spans", [])).strip()
                    if not t or not ln.get("bbox"): continue
                    x0, y0, x1, y1 = (float(v) for v in ln["bbox"])
                    if cur is not None and min(x1, cur[2]) - max(x0, cur[0]) > 0:
                        cur[0], cur[1], cur[2], cur[3], cur[5] = min(cur[0], x0), min(cur[1], y0), max(cur[2], x1), max(cur[3], y1), max(y1 - y0, 8.0); cur[4].append(t)
                    else:
                        if cur is not None: subs.append([*cur[:4], _join_soft_lines("\n".join(cur[4])), cur[5]])
                        cur = [x0, y0, x1, y1, [t], max(y1 - y0, 8.0)]
                if cur is not None: subs.append([*cur[:4], _join_soft_lines("\n".join(cur[4])), cur[5]])
            subs.sort(key=lambda b: (b[1], b[0])); merged: list[list] = []
            for x0, y0, x1, y1, txt, lh in subs:
                prev = next((g for g in reversed(merged) if min(x1, g[2]) - max(x0, g[0]) > 0 and (abs(x0 - g[0]) <= 18.0 or (x0 >= g[0] - 4.0 and x1 <= g[2] + 4.0) or (g[0] >= x0 - 4.0 and g[2] <= x1 + 4.0))), None)
                gap, min_gap = ((y0 - prev[3]), -max(3.5, prev[5] * 0.45)) if prev is not None else (999.0, -3.5)
                if prev is not None and y0 > prev[1] + 1.0 and min_gap <= gap <= min(6.0, prev[5] * 0.65) and (SOFT_TAIL_RE.search(prev[4]) or SOFT_HEAD_RE.search(txt)):
                    prev[:] = [min(prev[0], x0), min(prev[1], y0), max(prev[2], x1), max(prev[3], y1), _join_soft_lines(prev[4] + "\n" + txt), lh]
                elif prev is not None and y0 > prev[1] + 1.0 and min_gap <= gap <= max(18.0, prev[5] * 1.8) and (
                    ("[[" in prev[4] and "]]" not in prev[4][prev[4].rfind("[["):])
                    or (COL_SIGN_TAIL_RE.search(prev[4]) and txt[0].isdigit())
                    or (prev[4][-1].isdigit() and COL_UNIT_HEAD_RE.match(txt))
                ):
                    prev[:] = [min(prev[0], x0), min(prev[1], y0), max(prev[2], x1), max(prev[3], y1), prev[4] + "\n" + txt, lh]
                else: merged.append([x0, y0, x1, y1, txt, lh])
            merged.sort(key=lambda b: (b[1], b[0])); rows: list[list[list]] = []
            for it in merged: (rows[-1].append(it) if rows and abs(it[1] - rows[-1][0][1]) <= 5.0 else rows.append([it]))
            return "\n".join(it[4] for r in rows for it in sorted(r, key=lambda b: b[0])) or _join_soft_lines(pg.get_text("text") or "")
        _nd = lambda v: re.sub(r"\s+", "", re.sub(f"[{DIAMETER_CHARS}]", "Ø", v))
        for p_no, si, ti in pairs:
            stxt, ttxt = _ptxt(sdoc[si]), _ptxt(tdoc[ti]); pb, pw = [], []
            if (lk := _find_leaked_pasteguard(stxt, ttxt)): pb.append(f"pasteguard_placeholder_leaked: {lk[:5]}"); leaked_all.extend(lk)
            sm, sdmap = eng.mask_dnt(stxt); tm, tdmap = eng.mask_dnt(ttxt)
            sc, tc = Counter(_nd(v) for v in sdmap.values()), Counter(_nd(v) for v in tdmap.values())
            if sc != tc: pb.append(f"dnt_mismatch: missing={sorted((sc - tc).elements())[:6]} extra={sorted((tc - sc).elements())[:6]}")
            sm_eff, tm_eff = _neutralize_term_num_diffs(sm, tm, eng.match_terms(sm, target_lang="zh") + eng.match_terms(sm, target_lang="en"))
            ok_q, q_err = _quants_compatible(extract_technical_quants(sm_eff), extract_technical_quants(tm_eff)); used_eu = False
            if not ok_q and _is_eu_decimal_context(sm_eff) and _quants_compatible(extract_technical_quants(sm_eff, True), extract_technical_quants(tm_eff, True))[0]: ok_q, used_eu = True, True
            if not ok_q: pb.append(q_err)
            sn, tn = Counter(extract_plain_numbers(sm_eff, used_eu)), Counter(extract_plain_numbers(tm_eff, used_eu))
            if sn != tn: pb.append(f"plain_number_mismatch: missing={sorted((sn - tn).elements())[:6]} extra={sorted((tn - sn).elements())[:6]}")
            for guard in eng.narrowing_guards:
                if _guard_triggered(guard, stxt) and not any(tok in stxt for tok in guard.get("source_must_not_contain_any", [])) and re.search(guard["target_forbidden_regex"], ttxt): pb.append(f"standard_narrowed({guard['id']})")
            if pb: failed_pages.append(p_no)
            tot_b += len(pb); tot_w += len(pw)
            reports.append({"page": p_no, "status": "failed" if pb else ("warn" if pw else "pass"), "blockers": pb, "warnings": pw})
        return {"status": "failed" if tot_b else ("warn" if tot_w else "pass"), "src_pages": sp, "tgt_pages": tp, "pages_checked": len(pairs), "pages_failed": failed_pages, "total_blockers": tot_b, "total_warnings": tot_w, "blockers": audit_b, "leaked_placeholders": sorted(set(leaked_all)), "page_reports": reports}
    finally: sdoc.close(); tdoc.close()

def _run_self_test(pack_paths: list[Path]) -> int:
    eng = GlossaryEngine(pack_paths)
    for s_raw, s_m, t_m, t_r, dnt in (
        ("A 10 mm，B 20 mm", "A 10 mm，B 20 mm", "A 20 mm, B 10 mm", "A 20 mm, B 10 mm", {}), ("Width 10 mm, height 10 cm", "Width 10 mm, height 10 cm", "宽 10 cm，高 10 mm", "宽 10 cm，高 10 mm", {}),
        ("厚度 ≥5 mm", "厚度 ≥5 mm", "Thickness ≤5 mm", "Thickness ≤5 mm", {}), ("厚度 <5 mm", "厚度 <5 mm", "Thickness >5 mm", "Thickness >5 mm", {}),
        ('厚度 <r id="1">&lt;5 mm</r>', '厚度 <r id="1">&lt;5 mm</r>', 'Thickness <r id="1">&gt;5 mm</r>', 'Thickness <r id="1">&gt;5 mm</r>', {}),
        ("电流 <5A", "电流 <5A", "Current >5A", "Current >5A", {}), ("电压 -5V", "电压 -5V", "Voltage 5V", "Voltage 5V", {}),
        ("Voltage -\n5V", "Voltage -\n5V", "电压 5V", "电压 5V", {}), ("Current 5\nA", "Current 5\nA", "Current 5\nV", "Current 5\nV", {}),
        ("Current 5\nA max", "Current 5\nA max", "电流 5\nV max", "电流 5\nV max", {}), ("Pressure 15\nMPa", "Pressure 15\nMPa", "压力 15\nkPa", "压力 15\nkPa", {}),
        ("Tolerance + 0.1 mm", "Tolerance + 0.1 mm", "公差 0.1 mm", "公差 0.1 mm", {}), ("Taper Bore 1:10.", "Taper Bore 1:10.", "锥孔 10:1.", "锥孔 10:1.", {}),
        ("Taper >=1:10", "Taper >=1:10", "锥度 <=1:10", "锥度 <=1:10", {}), ("Note 1:10 mm", "Note 1:10 mm", "注 1:10 cm", "注 1:10 cm", {}),
        ("Taper Bore 1:10", "Taper Bore 1:10", "锥孔 1:20", "锥孔 1:20", {}), ("Strength 1,200 MPa, life 300,000 cycles", "Strength 1,200 MPa, life 300,000 cycles", "强度 1.200 MPa，寿命 300,000 次", "强度 1.200 MPa，寿命 300,000 次", {}),
        ("1,200 MPa", "1,200 MPa", "1.200 MPa", "1.200 MPa", {}), ("300,000 cycles", "300,000 cycles", "300.000 次", "300.000 次", {}),
        ("温度 \u2212\u00a040 °C", "温度 \u2212\u00a040 °C", "Temperature 40 °C", "Temperature 40 °C", {}), ("温度 \u2212\u202f40 °C", "温度 \u2212\u202f40 °C", "Temperature 40 °C", "Temperature 40 °C", {}),
        ("扭矩 85 ±5 N·m", "扭矩 85 ±5 N·m", "Torque 58 ±5 N·m", "Torque 58 ±5 N·m", {}), ("警示", "警示", "   ", "   ", {}), ('注意事项<r id="1">危险</r>', '注意事项<r id="1">危险</r>', '<r id="1">\u200b</r>', '<r id="1">\u200b</r>', {}),
        ("禁止使用 EPDM", '禁止使用 <x id="P1"/>', '<x id="P1"/>', "EPDM", {"P1": "EPDM"}), ("A", '<r id="1"><x id="P1"/></r><x id="P2"/>', '<r id="1"><x id="P2"/></r><x id="P1"/>', "A", {}),
        ("ACME Chassis", "ACME Chassis", "[[COMPANY_\n1]] 底盘", "[[COMPANY_\n1]] 底盘", {}), ("Length 10 mm", "Length 10 mm", "长度 10 cm", "长度 10 cm", {}),
        ('<x id="P1"/> <= 0,15 mm', '<x id="P1"/> <= 0,15 mm', '<x id="P1"> <= 0.15 mm', 'EPDM <= 0.15 mm', {"P1": "EPDM"}),
        ('厚度 <r id="1">&lt;5 mm</r>', '厚度 <r id="1">&lt;5 mm</r>', 'Thickness <r id="1"><5 mm</r>', 'Thickness <r id="1"><5 mm</r>', {}), ("Drehmoment 85 ±0,5 N·m", "Drehmoment 85 ±0,5 N·m", "扭矩 85 ±5 N·m", "扭矩 85 ±5 N·m", {}),
    ): assert run_semantic_qa(s_raw, s_m, t_m, t_r, dnt, [], eng, "zh")["status"] == "failed", f"Expected fail: {s_raw}->{t_r}"
    for s, t, tl in (
        ("温度 \u2212\u00a040 °C", "Temp -40 °C", "en"), ("720 hrs", "720 小时", "zh"), ("Push-out >= 38.0 kN at 23 °C", "23 °C 压出力 >= 38.0 kN", "zh"),
        ("4,0 mm minimum; human + 2D DataMatrix", "最小 4,0 mm；明码 + 二维码", "zh"), ("Länge 3,750 mm, Toleranz ±0,125 mm, 12,500 mm", "长度 3.750 mm，公差 ±0.125 mm，12.500 mm", "zh"),
        ("Temp -40,5 °C bis +120,5 °C, 85 ±0,5 N·m, 0,125 mm, 0,5~2,5 mm", "温度 -40.5 °C 至 +120.5 °C，85 ±0.5 N·m，0.125 mm，0.5~2.5 mm", "zh"),
        ("步骤 1,2,3 长度 5 mm", "Steps 1, 2, 3 length 5 mm", "en"), ("Taper Bore 1:10, Scale 1:2", "锥孔 1:10，比例 1:2", "zh"), ('厚度 <r id="1">&lt;5 mm</r>', 'Thickness <r id="1">&lt;5 mm</r>', "en"),
    ): assert run_semantic_qa(s, s, t, t, {}, [], eng, tl)["status"] == "pass", f"Expected pass: {s}->{t}"
    assert run_semantic_qa("禁止使用 EPDM", '禁止使用 <x id="P1"/>', 'Do not use <x id="P1"/>', "Do not use EPDM", {"P1": "EPDM"}, [], eng)["status"] == "pass"
    assert run_semantic_qa("第一项：长度 1,000 mm，材质 A356-T6", '第一项：长度 1,000 mm，材质 <x id="P1"/>', '1st item: length 1000 mm, material <x id="P1"/>', '1st item: length 1000 mm, material A356-T6', {"P1": "A356-T6"}, [], eng)["status"] == "pass"
    assert run_semantic_qa("EPDM, Q&T, <= 0,15 mm, < 5 mm", '<x id="P1"/>, Q&T, <= 0,15 mm, < 5 mm', '<x id="P1"/> Q&T <= 0.15 mm <5 mm', "EPDM Q&T <= 0.15 mm <5 mm", {"P1": "EPDM"}, [], eng, "zh")["status"] == "pass"
    if eng.dnt_rules:
        m_epdm, d_epdm = eng.mask_dnt("选用EPDM材料")
        assert "EPDM" in d_epdm.values() and run_semantic_qa("选用EPDM材料", m_epdm, "Use NBR rubber", "Use NBR rubber", d_epdm, [], eng)["status"] == "failed"
        m_iso, d_iso = eng.mask_dnt("按ISO9227试验")
        assert "ISO9227" in d_iso.values() and run_semantic_qa("按ISO9227试验", m_iso, f"NSS per {m_iso}", "NSS per ISO9227", d_iso, [], eng)["status"] == "failed"
        _, d_zf = eng.mask_dnt("Nach ZFN 13001-2, ZF-Norm 5032, ZF-NORM 100, DIN EN 10204, ASME Y14.5-2018 und E-COAT NO-PAINT")
        assert {"ZFN 13001-2", "ZF-Norm 5032", "ZF-NORM 100", "DIN EN 10204", "ASME Y14.5-2018"} <= set(d_zf.values()) and not ({"E-COAT", "NO-PAINT"} & set(d_zf.values()))
    assert GlossaryEngine(pack_paths, {"发黑": "Black"}).version_tag != GlossaryEngine(pack_paths, {"发黑": "Black Oxide"}).version_tag
    t_full = eng.match_terms("全检及百分百检验") or [{"matched_surface": "全检", "matched_surfaces": ["全检", "百分百检验"], "zh": "全检", "aliases": ["百分百检验"], "en": "100% Inspection", "safe_short": "100% Insp.", "forbidden": [], "mandatory": False}]
    assert run_semantic_qa("全检及百分百检验", "全检及百分百检验", "100% Inspection and 100% Inspection", "100% Inspection and 100% Inspection", {}, t_full, eng)["status"] == "pass"
    assert run_semantic_qa("全检，摆角 ≥28°", "全检，摆角 ≥28°", "100% Inspection, angle ≤28°", "100% Inspection, angle ≤28°", {}, t_full, eng)["status"] == "failed"
    print("OK glossary_qa self-test passed (v1.4.0 bidirectional + units + dims + EU3 + PasteGuard + Q01..03/P1-09..12 verified)"); return 0

def main() -> int:
    ap = argparse.ArgumentParser(description="双向术语匹配与语义 QA 引擎")
    ap.add_argument("--packs", default="", help="逗号分隔的 JSON 词库路径"); ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    return _run_self_test([Path(p) for p in args.packs.split(",") if p.strip()]) if args.self_test else (ap.print_help() or 0)

if __name__ == "__main__": sys.exit(main())
