#!/usr/bin/env python3
"""
可选高速并发 OpenAI 兼容翻译执行器 + 确定性离线 Mock 执行器（零硬编码密钥，支持纯标准库运行）。
特性：
  1. 严格围绕 SQLite manifest.py 运转（主线程单写入 next-batch / commit，工作线程仅并发翻译）；
  2. 强制 JSON 输出 + 严格核对 item_id 集合（拒收缺项/重复/空串/非字符串，严禁原文冒充译文，P1-12）；
  3. 全局 429 Retry-After 退避（睡醒后循环复查最新截止时间）+ 退出前复核队列彻底清零（P1-13）；
  4. 经 manifest.py commit 自动跑语义 QA，对 QA 阻断失败项附精确 blocker 定向重试（最多 2 轮）。
"""
from __future__ import annotations

import argparse, email.utils, json, os, re, sys, tempfile, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import manifest as mf  # noqa: E402

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None  # type: ignore

TAG_SPLIT_RE = re.compile(r"(<x\s+id=[\"'][^\"']+[\"']\s*/>|<r\s+id=[\"'][^\"']+[\"']>|</r>)")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
MOCK_LEXICON = [
    ("技术规格书", "Technical Specification"), ("表面处理", "Surface Treatment"), ("盐雾试验", "Salt Spray Test"),
    ("零件名称", "Part Name"), ("虚拟件号", "Part Code"), ("计量单位", "Unit"), ("拧紧扭矩", "Tightening Torque"),
    ("防尘套", "Dust Boot"), ("控制臂", "Control Arm"), ("球头总成", "Ball Joint Assembly"), ("锁紧螺母", "Lock Nut"),
    ("液压衬套", "Hydro-bushing"), ("橡胶衬套", "Rubber Bushing"), ("产品目录", "Product Catalog"),
    ("技术要求", "Technical Requirements"), ("质量标准", "Quality Standard"), ("检查项目", "Inspection Item"),
    ("公差要求", "Tolerance Requirement"), ("安装说明", "Installation Guide"), ("材质", "Material"),
    ("符合", "per"), ("厚度", "Thickness"), ("长度", "Length"), ("宽度", "Width"), ("直径", "Diameter"),
    ("硬度", "Hardness"), ("装配", "Assembly"), ("检查", "Inspection"), ("要求", "Requirement"),
    ("标准", "Standard"), ("备注", "Remarks"), ("型号", "Model"), ("数量", "Qty"), ("规格", "Spec"),
    ("测试", "Test"), ("说明", "Note"), ("公差", "Tolerance"), ("目录", "Contents"), ("章节", "Section"),
    ("正文", "Body"), ("表格", "Table"), ("图示", "Figure"), ("及", " and "), ("与", " and "), ("件", "Pcs"),
    ("套", "Set"), ("的", " "), ("为", " is "), ("不得", " must not "), ("应", " shall "), ("见", " see "),
]
PUNCT_MAP = str.maketrans({"，": ", ", "。": ". ", "：": ": ", "；": "; ", "（": " (", "）": ") ", "、": ", ", "“": "\"", "”": "\""})
SYSTEM_PROMPT = (
    "You are an industrial manufacturing technical translator. Translate `units` into `target_lang`.\n"
    "1. Preserve every `<x id=\"...\"/>` and `<r id=\"...\">...</r>` verbatim with identical nesting.\n"
    "2. Keep all numbers, signs (+/-), tolerances, comparators (>=, <=, <, >, ±, Ø), and units in exact source order.\n"
    "3. Obey `matched_terms` strictly; never use `forbidden` terms; never narrow standards (e.g. ISO 9227 -> NSS).\n"
    "4. If `qa_blockers_to_fix` is present, fix EVERY listed blocker.\n"
    "5. Return ONLY valid JSON with EVERY requested item_id once and non-empty string `tgt_masked`: "
    "{\"units\": [{\"item_id\": \"...\", \"tgt_masked\": \"...\"}]}."
)


class RateLimiter:
    def __init__(self) -> None:
        self._lock, self._not_before = threading.Lock(), 0.0

    def wait(self) -> None:
        """睡醒后循环复查全局截止时间，防止被其他线程延长退避时提前抢跑。"""
        while True:
            with self._lock:
                delay = self._not_before - time.monotonic()
            if delay <= 0:
                return
            time.sleep(delay)

    def penalize(self, seconds: float) -> None:
        target = time.monotonic() + max(0.5, min(seconds, 120.0))
        with self._lock:
            self._not_before = max(self._not_before, target)


def _parse_retry_after(val: str | None, fallback: float) -> float:
    if not val:
        return fallback
    try:
        return max(0.5, min(float(val.strip()), 120.0))
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(val.strip())
            dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
            return max(0.5, min((dt - datetime.now(timezone.utc)).total_seconds(), 120.0))
        except Exception:
            return fallback


def _http_post_json(endpoint: str, headers: dict[str, str], body: dict, timeout: float) -> tuple[int, str, str | None]:
    if httpx is not None:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(endpoint, headers=headers, json=body)
            return r.status_code, r.text, r.headers.get("Retry-After")
    req = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8"), r.headers.get("Retry-After")
    except urllib.error.HTTPError as he:
        return he.code, he.read().decode("utf-8", errors="ignore"), (he.headers.get("Retry-After") if he.headers else None)


def _validate_api_units(raw_units: object, expected_ids: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """P1-12 严格核对返回 item_id 集合：拒收缺项、重复项、空字符串与非字符串，绝不用原文冒充译文。"""
    if not isinstance(raw_units, list):
        return {}, {iid: "invalid_api_units_not_list" for iid in expected_ids}
    seen: set[str] = set()
    dups: set[str] = set()
    valid: dict[str, str] = {}
    bad: dict[str, str] = {}
    for entry in raw_units:
        if not isinstance(entry, dict):
            continue
        iid = entry.get("item_id")
        if not isinstance(iid, str) or iid not in expected_ids:
            continue
        if iid in seen:
            dups.add(iid)
            valid.pop(iid, None)
            bad[iid] = "duplicate_item_id_in_api_response"
            continue
        seen.add(iid)
        tgt = entry.get("tgt_masked")
        if not isinstance(tgt, str) or not tgt.strip():
            bad[iid] = "empty_or_non_string_translation"
        else:
            valid[iid] = tgt
    for iid in expected_ids:
        if iid not in valid and iid not in bad:
            bad[iid] = "missing_item_id_in_api_response"
    return valid, bad


def _call_openai_compat(
    units: list[dict], target_lang: str, base_url: str, model: str, api_key: str, timeout: float, limiter: RateLimiter,
) -> tuple[dict[str, str], dict[str, str]]:
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    expected_ids = {u["item_id"] for u in units}
    body = {
        "model": model, "temperature": 0.1, "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({"target_lang": target_lang, "units": units}, ensure_ascii=False)},
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    last_err = ""
    for attempt in range(5):
        limiter.wait()
        try:
            code, text, retry_hdr = _http_post_json(endpoint, headers, body, timeout)
        except Exception as exc:
            last_err = f"network_error: {exc}"
            time.sleep(min(20.0, 1.5 * (2 ** attempt)))
            continue
        if code == 429:
            wait_s = _parse_retry_after(retry_hdr, fallback=min(60.0, 2.0 * (2 ** attempt)))
            limiter.penalize(wait_s)
            last_err = f"HTTP 429 (Retry-After={wait_s:.1f}s)"
            continue
        if code in (500, 502, 503, 504):
            time.sleep(min(30.0, 1.5 * (2 ** attempt)))
            last_err = f"HTTP {code}: {text[:200]}"
            continue
        if code != 200:
            raise RuntimeError(f"OpenAI 兼容接口错误 HTTP {code}: {text[:300]}")
        try:
            raw = json.loads(text)["choices"][0]["message"]["content"].strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
            obj = json.loads(raw)
        except Exception as exc:
            last_err = f"invalid_json_response: {exc}"
            time.sleep(1.0)
            continue
        valid, bad = _validate_api_units(obj.get("units"), expected_ids)
        if valid or attempt >= 2:
            return valid, bad
        last_err = f"all_units_invalid: {list(bad.values())[:3]}"
        time.sleep(1.0)
    raise RuntimeError(f"并发翻译多次退避仍失败：{last_err}")


def _ord_en(n_str: str) -> str:
    n = int(n_str)
    return f"{n}{'th' if 11 <= (n % 100) <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _mock_translate_text(src_masked: str, matched_terms: list[dict], target_lang: str) -> str:
    terms = sorted(matched_terms, key=lambda t: len(t.get("matched_surface", "")), reverse=True)
    out_parts: list[str] = []
    for part in TAG_SPLIT_RE.split(src_masked):
        if not part or TAG_SPLIT_RE.fullmatch(part):
            out_parts.append(part)
            continue
        seg = part
        if not target_lang.lower().startswith("zh"):
            seg = re.sub(r"第\s+(\d+)\s*页", r"Page \1:", seg)
            seg = re.sub(r"第(\d+)\s*页", lambda m: f"{_ord_en(m.group(1))} Page:", seg)
            seg = re.sub(r"第\s+(\d+)\s*[章节条项]", r"Section \1:", seg)
            seg = re.sub(r"第(\d+)\s*[章节条项]", lambda m: f"{_ord_en(m.group(1))} Section:", seg)
            seg = re.sub(r"第\s*[一二三四五六七八九十百]+\s*[章节条项]", "Section", seg)
            for t in terms:
                if t.get("matched_surface") and t.get("en"):
                    seg = seg.replace(t["matched_surface"], f" {t['en']} ")
            for zh, en in MOCK_LEXICON:
                if zh in seg:
                    seg = seg.replace(zh, f" {en} ")
            seg = CJK_RUN_RE.sub(" Term ", seg.translate(PUNCT_MAP))
            seg = re.sub(r":\s*:", ":", re.sub(r"\(\s+", "(", re.sub(r"\s+([,.;:)])", r"\1", re.sub(r"[ \t]{2,}", " ", seg))))
        out_parts.append(seg)
    return "".join(out_parts).strip()


def _mock_translate_batch(units: list[dict], target_lang: str, fail_once_ids: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    out: dict[str, str] = {}
    for u in units:
        iid = u["item_id"]
        clean = _mock_translate_text(u["src_masked"], u.get("matched_terms", []), target_lang)
        if iid in fail_once_ids and int(u["attempt_no"]) == 1 and not u.get("qa_blockers_to_fix"):
            if "<x id=" in clean:
                out[iid] = re.sub(r"<x\s+id=[\"']P1[\"']\s*/>", "DROPPED_TAG", clean, count=1)
            elif "≥" in clean or ">=" in clean:
                out[iid] = clean.replace("≥", "≤", 1).replace(">=", "<=", 1)
            elif any(t.get("forbidden") for t in u.get("matched_terms", [])):
                out[iid] = f"{clean} {next(t['forbidden'][0] for t in u['matched_terms'] if t.get('forbidden'))}"
            else:
                out[iid] = f"{clean} 99999 mm"
        else:
            out[iid] = clean
    return out, {}


def _queue_counts(db_path: Path) -> tuple[int, int]:
    conn = mf.open_db(db_path)
    src_hash = mf.get_meta(conn).get("source_sha256", "").strip()
    where_src = "file_hash=? AND " if src_hash else ""
    params = (src_hash,) if src_hash else ()
    pend = int(conn.execute(f"SELECT COUNT(*) FROM items WHERE {where_src}translatable=1 AND status IN ('pending', 'retry')", params).fetchone()[0])
    running = int(conn.execute(f"SELECT COUNT(*) FROM items WHERE {where_src}translatable=1 AND status='running'", params).fetchone()[0])
    conn.close()
    return pend, running


def _queue_failed_for_retry(db_path: Path, max_retries: int, retry_counts: dict[str, int]) -> dict[str, list[str]]:
    conn = mf.open_db(db_path)
    src_hash = mf.get_meta(conn).get("source_sha256", "").strip()
    where_src = "file_hash=? AND " if src_hash else ""
    rows = conn.execute(
        f"SELECT item_id, qa_json FROM items WHERE {where_src}translatable=1 AND status='failed'",
        (src_hash,) if src_hash else (),
    ).fetchall()
    feedback, ts = {}, mf.now_iso()
    for r in rows:
        iid = r["item_id"]
        if retry_counts.get(iid, 0) < max_retries:
            retry_counts[iid] = retry_counts.get(iid, 0) + 1
            feedback[iid] = json.loads(r["qa_json"] or "{}").get("blockers") or ["previous_qa_failed"]
            conn.execute("UPDATE items SET status='retry', active_batch_id='', updated_at=? WHERE item_id=? AND status='failed'", (ts, iid))
    conn.commit(); conn.close()
    return feedback


def run_translation(
    db_path: Path, batch_size: int = 20, concurrency: int = 4, max_batches: int = 0,
    max_retries: int = 2, timeout: float = 60.0, base_url: str = "", model: str = "",
    mock_translator: bool = False, mock_fail_once_ids: set[str] | None = None,
    mock_inject_qa_fail: int = 0, recover_running: bool = True,
) -> dict:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    resolved_base = (base_url or os.environ.get("OPENAI_BASE_URL", "") or "https://api.openai.com/v1").strip()
    resolved_model = (model or os.environ.get("OPENAI_MODEL", "") or "gpt-4o-mini").strip()
    if not mock_translator and not api_key:
        raise RuntimeError("未检测到环境变量 OPENAI_API_KEY；请设置环境变量，或使用 --mock-translator 离线模拟。")

    recovered = mf.recover_running(db_path)["recovered_running"] if recover_running else 0
    fail_ids: set[str] = set(mock_fail_once_ids or set())
    if mock_translator and mock_inject_qa_fail > 0:
        conn = mf.open_db(db_path)
        fail_ids.update(r["item_id"] for r in conn.execute(
            "SELECT item_id FROM items WHERE translatable=1 AND status IN ('pending', 'retry') ORDER BY rowid LIMIT ?", (mock_inject_qa_fail,)
        ).fetchall())
        conn.close()

    limiter = RateLimiter()
    batches_done = total_dispatched = total_committed = qa_retry_rounds = qa_retried_items = qa_fixed_on_retry = 0
    retried_ever: set[str] = set()
    retry_counts: dict[str, int] = {}
    blocker_cache: dict[str, list[str]] = {}

    def _run_batch(batch_payload: dict) -> tuple[dict, dict[str, str]]:
        units, tlang = batch_payload["units"], batch_payload["target_lang"]
        if mock_translator:
            valid_map, bad_map = _mock_translate_batch(units, tlang, fail_ids)
        else:
            valid_map, bad_map = _call_openai_compat(units, tlang, resolved_base, resolved_model, api_key, timeout, limiter)
        # P1-12: 严禁拿原文冒充缺项/空译文！并透传批次来源元数据供 manifest.commit_batch 核验
        commit_units = [
            {"item_id": u["item_id"], "attempt_no": u["attempt_no"], "batch_id": u.get("batch_id", batch_payload.get("batch_id", "")),
             "tgt_masked": valid_map.get(u["item_id"], "")}
            for u in units
        ]
        commit_doc = {
            "job_id": batch_payload.get("job_id", ""),
            "source_sha256": batch_payload.get("source_sha256", ""),
            "batch_id": batch_payload.get("batch_id", ""),
            "glossary_version": batch_payload.get("glossary_version", ""),
            "units": commit_units,
        }
        return commit_doc, bad_map

    with tempfile.TemporaryDirectory(prefix="tx_api_") as td:
        td_path = Path(td)
        while max_batches <= 0 or batches_done < max_batches:
            wave_limit = min(concurrency, max_batches - batches_done) if max_batches > 0 else concurrency
            wave_batches: list[dict] = []
            for _ in range(max(1, wave_limit)):
                b = mf.next_batch(db_path, batch_size, None)
                if not b["units"]:
                    if b.get("remaining_pending", 0) > 0:
                        continue
                    break
                retry_ids = [u["item_id"] for u in b["units"] if int(u["attempt_no"]) > 1]
                existing_b: dict[str, list[str]] = {}
                if retry_ids:
                    conn = mf.open_db(db_path)
                    rows = conn.execute(f"SELECT item_id, qa_json FROM items WHERE item_id IN ({','.join('?' for _ in retry_ids)})", retry_ids).fetchall()
                    conn.close()
                    existing_b = {r["item_id"]: qa["blockers"] for r in rows if (qa := json.loads(r["qa_json"] or "{}")).get("blockers")}
                for u in b["units"]:
                    if (blks := blocker_cache.get(u["item_id"]) or existing_b.get(u["item_id"])):
                        u["qa_blockers_to_fix"] = blks
                wave_batches.append(b)

            if not wave_batches:
                # P1-13 & P1-R02: 退出前复核 pending/retry；仅在 recover_running=True 时才恢复 running，绝不抢走外部正在执行的任务
                pend_left, run_left = _queue_counts(db_path)
                if pend_left > 0:
                    continue
                if run_left > 0 and recover_running:
                    recovered += mf.recover_running(db_path)["recovered_running"]
                    continue
                fb = _queue_failed_for_retry(db_path, max_retries, retry_counts)
                if not fb:
                    break
                qa_retry_rounds += 1
                qa_retried_items += len(fb)
                retried_ever.update(fb)
                blocker_cache.update(fb)
                continue

            with ThreadPoolExecutor(max_workers=min(concurrency, len(wave_batches))) as pool:
                for fut in as_completed([pool.submit(_run_batch, b) for b in wave_batches]):
                    commit_doc, bad_map = fut.result()
                    for iid, reason in bad_map.items():
                        blocker_cache[iid] = [f"api_response_invalid: {reason}"]
                    batches_done += 1
                    total_dispatched += len(commit_doc["units"])
                    out_file = td_path / f"commit_{batches_done}.json"
                    out_file.write_text(json.dumps(commit_doc, ensure_ascii=False), encoding="utf-8")
                    total_committed += int(mf.commit_batch(db_path, out_file)["committed"])

    if retried_ever:
        conn = mf.open_db(db_path)
        qmarks = ",".join("?" for _ in mf.DELIVERABLE_STATUSES)
        qa_fixed_on_retry = int(conn.execute(
            f"SELECT COUNT(*) FROM items WHERE item_id IN ({','.join('?' for _ in retried_ever)}) AND status IN ({qmarks})",
            [*retried_ever, *mf.DELIVERABLE_STATUSES],
        ).fetchone()[0])
        conn.close()

    _pend_final, run_final = _queue_counts(db_path)
    funnel = mf.status_funnel(db_path)["funnel"]
    return {
        "mode": "mock" if mock_translator else "openai_compat", "recovered_running": recovered,
        "remaining_running": run_final, "running_untouched": run_final if not recover_running else 0,
        "batches_processed": batches_done, "units_dispatched": total_dispatched, "units_committed": total_committed,
        "qa_retry_rounds": qa_retry_rounds, "qa_retried_items": qa_retried_items,
        "qa_fixed_on_retry": qa_fixed_on_retry, "still_failed": funnel["failed"], "funnel": funnel,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="并发 OpenAI 兼容翻译执行器（含离线 --mock-translator）")
    for flag, kw in (
        ("--db", {"required": True}), ("--batch-size", {"type": int, "default": 20}),
        ("--concurrency", {"type": int, "default": 4}), ("--max-batches", {"type": int, "default": 0}),
        ("--max-retries", {"type": int, "default": 2}), ("--timeout", {"type": float, "default": 60.0}),
        ("--base-url", {"default": ""}), ("--model", {"default": ""}),
        ("--mock-translator", {"action": "store_true"}), ("--mock-fail-once-ids", {"default": ""}),
        ("--mock-inject-qa-fail", {"type": int, "default": 0}), ("--no-recover-running", {"action": "store_true"}),
    ):
        ap.add_argument(flag, **kw)
    a = ap.parse_args()
    res = run_translation(
        Path(a.db), a.batch_size, a.concurrency, a.max_batches, a.max_retries, a.timeout,
        a.base_url, a.model, a.mock_translator, {s.strip() for s in a.mock_fail_once_ids.split(",") if s.strip()},
        a.mock_inject_qa_fail, not a.no_recover_running,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
