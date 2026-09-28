#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T3 结构化抽取：校准 + 全量烧（burn-ready 版）。
从研报库中取文档，用 LLM 提取评级/目标价等结构化字段，输出 JSONL（逐行 append + flush）。

纪律：
- reports.db 只读连接（mode=ro，绝不加 immutable=1），locked/malformed 等 3 秒重试最多 5 次
- API key 只从环境变量 MIMO_API_KEY（或 config.MIMO_API_KEY）读取，绝不打印/落日志
- LLM 调用硬顶预算（--budget），超顶优雅停止并打印续跑命令
- 不写 reports.db，任何模式下都不打开写连接
- 拒绝写入受保护的校准产物（v1/v2 JSONL）

烧前加固（2026-07-16，T3）：
1. evidence 验证器分层匹配：exact 不中则两侧折叠空白（含全角空格 　）后再匹配；
   记录 evidence_match_mode: exact|normalized|none；evidence_ok = 任一层命中（旧字段语义不变）。
2. 断点续传默认开启：启动时读输出 JSONL 已有行，json_ok=true 的 report_id 跳过，
   json_ok=false 的重做（新行追加，读取时同 id 后行覆盖前行）；半截行（进程被杀）自动忽略并重做。
3. 并发：ThreadPoolExecutor --concurrency 默认 32；JSONL 单线程消费者写入 + 锁；
   每 50 份打印进度（done/total、累计 tokens、速率）；单份失败不杀全局。
4. 收尾语义：401/402/429 连续 --quota-strikes 次 → 优雅退出并打印续跑命令；
   --year 支持 2025|2026|all（池子 = text_length>0 AND stock_code!=''）。

v1 → v2 校准返工（2026-07-16）：
- 根因A（15/30 提前退出）：解析失败重试吃光预算 40。
- 根因B（60% 解析失败）：mimo-v2.5 reasoning 模型隐藏思考 token 耗尽 max_completion_tokens=1600。
- 修复：max_completion_tokens 1600→6000；解析器三层健壮；记录 finish_reason 与每篇调用数。

用法：
    # 校准（默认 30 份 seed=42，输出 *_v3.jsonl，绝不覆盖 v1/v2）
    python3 rag_system/structured_extract.py --n 30 --seed 42

    # 全量烧（--n 0 = 整个池子；输出 burn_{year}.jsonl；中断后重跑同命令即续接）
    python3 rag_system/structured_extract.py --year 2025 --n 0 --budget 15000 --concurrency 32

    # 离线复验（零 LLM 调用）：对已有 JSONL 用新验证器重算 evidence
    python3 rag_system/structured_extract.py --reverify rag_data/t3_structured/calibration_2025_seed42_v2.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shlex
import sqlite3
import statistics
import sys
import threading
import time
from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed

import requests
from requests.adapters import HTTPAdapter

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from rag_system.config import (  # noqa: E402
    DB_PATH,
    MIMO_API_KEY,
    MIMO_BASE_URL,
    MIMO_MODEL_CHEAP,
)

SCHEMA_VERSION = "t3-v0.2"
OUT_DIR = os.path.join(_ROOT, "rag_data", "t3_structured")

# 校准产物冻结：本脚本任何模式都不得写入这两个文件
PROTECTED_BASENAMES = {
    "calibration_2025_seed42.jsonl",
    "calibration_2025_seed42_v2.jsonl",
}

QUOTA_HTTP_STATUSES = (401, 402, 429)

RATING_KEYWORDS = [
    "买入", "增持", "中性", "减持", "卖出",
    "overweight", "underweight", "buy", "sell",
    "outperform", "neutral", "rating",
]

SLICE_PRIMARY = 4000
SLICE_EXTENDED = 8000

SYSTEM_PROMPT = (
    "你是金融研报结构化抽取引擎。你只输出一个 JSON 对象，"
    "不输出任何解释文字，不使用 markdown 代码块。"
)

EXTRACTION_INSTRUCTIONS = """从下面的研报文本片段中提取结构化字段，严格输出如下 JSON（未提及的字段用 null，数组字段无内容用 []）：

{
  "ticker": "文本中出现的股票代码（原样，如 002475 / 9660.HK / BIIB；未提及则 null）",
  "rating_current": "当前评级（如 买入/增持/中性/减持/卖出/Buy/Overweight 等，原文用词）",
  "rating_prior": "此前评级（若文本明确提到评级变动前的评级，否则 null）",
  "rating_action": "upgrade | downgrade | maintain | initiate | unknown 五选一",
  "target_price": {"value": 数字或null, "currency": "货币（如 CNY/HKD/USD，人民币写CNY）或null", "prior_value": 数字或null},
  "bull_target": 乐观情景目标价数字或null,
  "bear_target": 悲观情景目标价数字或null,
  "horizon_months": 目标价对应的时间跨度（月数，整数）或null,
  "analysts": ["分析师姓名", ...],
  "key_thesis": "核心论点，不超过200字",
  "evidence_quotes": ["支持评级/目标价结论的原文证据，必须是输入文本的逐字子串，原样复制，禁止改写、禁止加省略号", ...]
}

规则：
1. 只依据给出的文本片段，不得使用外部知识补全。
2. evidence_quotes 每条必须能在输入文本中逐字找到（复制粘贴级别一致）。
3. rating_action 判定：文本明确说上调/下调评级用 upgrade/downgrade；明确说维持用 maintain；明确说首次覆盖用 initiate；否则 unknown。
4. 只输出 JSON 对象本身。

【研报文本片段】
"""


class BudgetExceeded(RuntimeError):
    pass


# ------------------------------------------------------------------
# 只读 DB
# ------------------------------------------------------------------

def _ro_connect() -> sqlite3.Connection:
    # 关键：mode=ro 且绝不加 immutable=1（pipeline 可能正在写库，immutable 会读到假 malformed）
    return sqlite3.connect("file:" + os.path.abspath(DB_PATH) + "?mode=ro", uri=True)


def db_query(sql: str, params: tuple = ()) -> list[tuple]:
    """每次调用独立建连（线程安全），locked/malformed/busy 3 秒重试最多 5 次。"""
    last_err: Exception | None = None
    for _attempt in range(5):
        try:
            conn = _ro_connect()
            try:
                return conn.execute(sql, params).fetchall()
            finally:
                conn.close()
        except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
            msg = str(e).lower()
            if "locked" in msg or "malformed" in msg or "busy" in msg:
                last_err = e
                time.sleep(3)
                continue
            raise
    raise RuntimeError(f"DB 只读查询重试 5 次仍失败: {last_err}")


# ------------------------------------------------------------------
# LLM 调用（直连，捕获 usage；不改 mimo_client.py）
# ------------------------------------------------------------------

_session: requests.Session | None = None
_session_lock = threading.Lock()


def _init_session(pool_size: int = 64) -> requests.Session:
    """初始化共享 Session；连接池按并发数放大，避免 32 并发下反复建连。"""
    global _session
    with _session_lock:
        if _session is None:
            s = requests.Session()
            s.trust_env = False
            adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
            _session = s
    return _session


def _get_session() -> requests.Session:
    return _session if _session is not None else _init_session()


def _get_api_key() -> str:
    key = os.environ.get("MIMO_API_KEY", "") or MIMO_API_KEY
    if not key:
        raise ValueError("MIMO_API_KEY 未设置（env 或 config），无法调用 API")
    return key


class QuotaGuard:
    """401/402/429 连续计数器；连续 strikes 次即熔断（tripped）。任一成功调用清零。"""

    def __init__(self, strikes: int):
        self.strikes = max(1, strikes)
        self._lock = threading.Lock()
        self.consecutive = 0
        self.last_status: int | None = None
        self.tripped = threading.Event()

    def record_error(self, status: int) -> None:
        with self._lock:
            self.consecutive += 1
            self.last_status = status
            if self.consecutive >= self.strikes:
                self.tripped.set()

    def record_success(self) -> None:
        with self._lock:
            self.consecutive = 0


class LLMCaller:
    def __init__(self, model: str, budget: int, quota_guard: QuotaGuard | None = None):
        self.model = model
        self.budget = budget
        self.calls = 0
        self.quota_guard = quota_guard
        self._budget_lock = threading.Lock()

    def call(self, messages: list[dict], max_tokens: int = 6000,
             temperature: float = 0.0
             ) -> tuple[str, int | None, int | None, str | None, float]:
        """返回 (content, prompt_tokens, completion_tokens, finish_reason, elapsed_seconds)。

        max_tokens 默认 6000：mimo-v2.5 是 reasoning 模型，completion 预算含隐藏思考
        token；v1 的 1600 被思考耗尽导致 content 空串/截断（校准失败根因B）。
        """
        with self._budget_lock:
            if self.calls >= self.budget:
                raise BudgetExceeded(f"LLM 调用达到预算硬顶 {self.budget}")
            self.calls += 1
        api_key = _get_api_key()
        payload = {
            "model": self.model,
            "messages": messages,
            "max_completion_tokens": max_tokens,
            "temperature": temperature,
        }
        headers = {
            "Content-Type": "application/json",
            "api-key": api_key,
            "Authorization": f"Bearer {api_key}",
        }
        url = f"{MIMO_BASE_URL}/chat/completions"
        t0 = time.time()
        resp = _get_session().post(url, json=payload, headers=headers, timeout=180.0)
        if self.quota_guard is not None and resp.status_code in QUOTA_HTTP_STATUSES:
            self.quota_guard.record_error(resp.status_code)
        resp.raise_for_status()
        if self.quota_guard is not None:
            self.quota_guard.record_success()
        elapsed = time.time() - t0
        data = resp.json()
        usage = data.get("usage") or {}
        choice = data["choices"][0]
        content = (choice["message"].get("content") or "").strip()
        return (content, usage.get("prompt_tokens"), usage.get("completion_tokens"),
                choice.get("finish_reason"), elapsed)


# ------------------------------------------------------------------
# 解析与校验
# ------------------------------------------------------------------

def parse_json_object(text: str) -> dict | None:
    """三层健壮解析：
    层1 剥 markdown 代码围栏（含前后缀说明文字包裹的 ```json ... ``` 块）；
    层2 直接 json.loads；
    层3 取首个 { 到末个 } 的子串再 json.loads。
    （层4 = 调用侧解析失败后的严令重试，见 extract_one）
    """
    t = (text or "").strip()
    if not t:
        return None
    # 层1：剥围栏。围栏可能出现在任意位置（前后带解释文字）
    fence = re.search(r"```[a-zA-Z]*\s*(.*?)```", t, re.S)
    if fence and "{" in fence.group(1):
        t = fence.group(1).strip()
    elif t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t).strip()
    # 层2：直接解析
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            return obj
    except (json.JSONDecodeError, ValueError):
        pass
    # 层3：首个 { 到末个 } 的子串
    start, end = t.find("{"), t.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(t[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            return None
    return None


def _norm_ticker(s: str) -> str:
    """归一化股票代码：取字母数字核心，数字段去前导零。"""
    core = re.sub(r"[^A-Za-z0-9]", "", (s or "").upper())
    return re.sub(r"^0+(\d)", r"\1", core)


def ticker_matches(extracted: str | None, stock_code: str) -> bool:
    if not extracted:
        return False
    a = _norm_ticker(extracted)
    # 库内代码去掉交易所后缀（9660.HK -> 9660, BIIB.NSDQ -> BIIB）再比
    b_full = _norm_ticker(stock_code)
    b_base = _norm_ticker(stock_code.split(".")[0])
    if not a:
        return False
    return a in (b_full, b_base) or b_base in (a,) or a.startswith(b_base) or b_base.startswith(a)


# 折叠空白：\s 已含 unicode 空白，显式并入 　（全角空格）自文档化
_WS_RE = re.compile(r"[\s　]+")


def _collapse_ws(s: str) -> str:
    return _WS_RE.sub(" ", s)


def match_quote_mode(quote, slice_text: str, slice_norm: str) -> str:
    """单条 evidence 分层匹配：
    exact      — 逐字子串命中原始切片；
    normalized — 两侧折叠空白（PDF 换行 vs 模型空格）后命中；
    none       — 两层都不中。
    """
    if not isinstance(quote, str) or not quote.strip():
        return "none"
    if quote in slice_text:
        return "exact"
    q_norm = _collapse_ws(quote).strip()
    if q_norm and q_norm in slice_norm:
        return "normalized"
    return "none"


def evaluate_evidence(quotes, slice_text: str) -> tuple[bool, str, list[str]]:
    """返回 (evidence_ok, record 级 evidence_match_mode, 每条 quote 的 mode 列表)。

    evidence_ok 旧语义不变：quotes 非空且每条都命中（现在命中 = 任一层命中）。
    record 级 mode：全 exact → exact；全命中但有 normalized → normalized；有 miss/无 quotes → none。
    """
    if not isinstance(quotes, list) or not quotes:
        return False, "none", []
    slice_norm = _collapse_ws(slice_text)
    modes = [match_quote_mode(q, slice_text, slice_norm) for q in quotes]
    ok = all(m != "none" for m in modes)
    if not ok:
        return False, "none", modes
    return True, ("exact" if all(m == "exact" for m in modes) else "normalized"), modes


def validate_extraction(obj: dict | None, slice_text: str,
                        stock_code: str) -> dict:
    if obj is None:
        return {
            "json_ok": False, "evidence_ok": False, "ticker_match": False,
            "evidence_match_mode": "none", "evidence_quote_modes": [],
        }
    evidence_ok, mode, quote_modes = evaluate_evidence(
        obj.get("evidence_quotes"), slice_text)
    return {
        "json_ok": True,
        "evidence_ok": evidence_ok,
        "ticker_match": ticker_matches(obj.get("ticker"), stock_code),
        "evidence_match_mode": mode,
        "evidence_quote_modes": quote_modes,
    }


def make_slice(full_text: str) -> str:
    s = full_text[:SLICE_PRIMARY]
    low = s.lower()
    if not any(kw in low for kw in RATING_KEYWORDS):
        s = full_text[:SLICE_EXTENDED]
    return s


# ------------------------------------------------------------------
# 取数
# ------------------------------------------------------------------

def pool_report_ids(year: str) -> list:
    """池子 = text_length>0 AND stock_code!=''；--year 2025|2026|all。"""
    base = "text_length>0 AND stock_code!=''"
    if year == "all":
        rows = db_query(f"SELECT id FROM reports WHERE {base} ORDER BY id")
    else:
        rows = db_query(
            f"SELECT id FROM reports WHERE year=? AND {base} ORDER BY id",
            (year,))
    return [r[0] for r in rows]


def select_target_ids(year: str, n: int, seed: int) -> list:
    ids = pool_report_ids(year)
    if n <= 0:
        return ids  # 全量烧
    if len(ids) < n:
        raise RuntimeError(f"池子只有 {len(ids)} 条，小于抽样数 {n}")
    return random.Random(seed).sample(ids, n)


def fetch_report(report_id) -> dict | None:
    rows = db_query(
        "SELECT id, filepath, filename, broker, date, stock_code, "
        "company_name, full_text FROM reports WHERE id=?",
        (report_id,),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "id": r[0], "filepath": r[1], "filename": r[2], "broker": r[3],
        "date": r[4], "stock_code": r[5], "company_name": r[6],
        "full_text": r[7] or "",
    }


# ------------------------------------------------------------------
# 单份抽取
# ------------------------------------------------------------------

def extract_one(caller: LLMCaller, report: dict) -> dict:
    slice_text = make_slice(report["full_text"])
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": EXTRACTION_INSTRUCTIONS + slice_text},
    ]
    tokens_in = tokens_out = 0
    elapsed_total = 0.0
    obj = None
    raw = ""
    calls_used = 0
    finish_reasons: list[str | None] = []
    for attempt in range(2):  # 首次 + 解析失败重试 1 次
        raw, tin, tout, finish_reason, elapsed = caller.call(messages)
        calls_used += 1
        finish_reasons.append(finish_reason)
        tokens_in += tin or 0
        tokens_out += tout or 0
        elapsed_total += elapsed
        obj = parse_json_object(raw)
        if obj is not None:
            break
        if attempt == 0:
            messages = messages + [
                {"role": "assistant", "content": raw[:2000] or "(空输出)"},
                {"role": "user", "content": (
                    "上面的输出不是合法 JSON。重新输出：只输出 JSON 对象本身，"
                    "禁止代码围栏、禁止任何解释文字。"
                )},
            ]
    validation = validate_extraction(obj, slice_text, report["stock_code"])
    return {
        "schema_version": SCHEMA_VERSION,
        "report_id": report["id"],
        "filename": report["filename"],
        "filepath": report["filepath"],
        "broker": report["broker"],
        "date": report["date"],
        "stock_code": report["stock_code"],
        "company_name": report["company_name"],
        "model": caller.model,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "llm_calls": calls_used,
        "finish_reasons": finish_reasons,
        "slice_chars": len(slice_text),
        "extraction": obj if obj is not None else {"_raw_unparsed": raw[:500]},
        "validation": validation,
        "_elapsed_s": round(elapsed_total, 2),
    }


def process_one(caller: LLMCaller, report_id, stop_event: threading.Event) -> dict:
    """worker 包装：任何单份失败都只返回状态，绝不向上抛（不杀全局）。"""
    if stop_event.is_set():
        return {"status": "stopped", "report_id": report_id}
    try:
        report = fetch_report(report_id)
    except Exception as e:
        return {"status": "db_error", "report_id": report_id,
                "error": f"{type(e).__name__}: {e}"}
    if report is None or not report["full_text"]:
        return {"status": "no_text", "report_id": report_id}
    try:
        rec = extract_one(caller, report)
        return {"status": "ok", "report_id": report_id, "record": rec}
    except BudgetExceeded as e:
        return {"status": "budget", "report_id": report_id, "error": str(e)}
    except requests.HTTPError as e:
        status = e.response.status_code if e.response is not None else None
        return {"status": "http_error", "report_id": report_id, "http_status": status}
    except requests.RequestException as e:
        return {"status": "net_error", "report_id": report_id,
                "error": type(e).__name__}
    except Exception as e:
        return {"status": "error", "report_id": report_id,
                "error": f"{type(e).__name__}: {e}"}


# ------------------------------------------------------------------
# 断点续传
# ------------------------------------------------------------------

def load_existing_records(out_path: str) -> dict:
    """读输出 JSONL 已有行，返回 {report_id: record}（同 id 后行覆盖前行）。
    半截行（进程被杀时可能出现）解析失败即忽略 → 该 id 自动重做。"""
    records_by_id: dict = {}
    if not os.path.exists(out_path):
        return records_by_id
    with open(out_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = rec.get("report_id")
            if rid is None:
                continue
            rec.setdefault("_elapsed_s", None)
            records_by_id[rid] = rec
    return records_by_id


def build_resume_command(args, out_path: str) -> str:
    parts = [
        sys.executable or "python3", "rag_system/structured_extract.py",
        "--year", str(args.year),
        "--n", str(args.n),
        "--seed", str(args.seed),
        "--budget", str(args.budget),
        "--concurrency", str(args.concurrency),
        "--quota-strikes", str(args.quota_strikes),
        "--out", out_path,
    ]
    return " ".join(shlex.quote(p) for p in parts)


# ------------------------------------------------------------------
# 统计
# ------------------------------------------------------------------

def summarize(records: list[dict], fleet_size: int, concurrency: int) -> dict:
    n = len(records)
    if n == 0:
        return {"n": 0}
    json_ok = sum(1 for r in records if r["validation"]["json_ok"])
    evidence_ok = sum(1 for r in records if r["validation"]["evidence_ok"])
    ticker_match = sum(1 for r in records if r["validation"]["ticker_match"])
    mode_dist = Counter(
        r["validation"].get("evidence_match_mode", "legacy") for r in records)

    def _rating_nonempty(r):
        e = r["extraction"]
        return bool(isinstance(e, dict) and e.get("rating_current"))

    def _tp_nonempty(r):
        e = r["extraction"]
        tp = e.get("target_price") if isinstance(e, dict) else None
        return bool(isinstance(tp, dict) and tp.get("value") is not None)

    rating_ok = sum(1 for r in records if _rating_nonempty(r))
    tp_ok = sum(1 for r in records if _tp_nonempty(r))

    totals = [r["tokens_in"] + r["tokens_out"] for r in records]
    tins = [r["tokens_in"] for r in records]
    touts = [r["tokens_out"] for r in records]
    # resume 时旧记录无 _elapsed_s，延迟统计只基于有实测延迟的记录
    lats = [r["_elapsed_s"] for r in records if r.get("_elapsed_s") is not None]
    mean_total = statistics.mean(totals)
    mean_lat = statistics.mean(lats) if lats else 0.0
    return {
        "n": n,
        "n_latency_samples": len(lats),
        "rate_json_ok": json_ok / n,
        "rate_evidence_ok": evidence_ok / n,
        "evidence_mode_distribution": dict(mode_dist),
        "rate_rating_nonempty": rating_ok / n,
        "rate_target_price_nonempty": tp_ok / n,
        "rate_ticker_match": ticker_match / n,
        "tokens_in_mean": statistics.mean(tins),
        "tokens_in_median": statistics.median(tins),
        "tokens_out_mean": statistics.mean(touts),
        "tokens_out_median": statistics.median(touts),
        "tokens_total_mean": mean_total,
        "tokens_total_median": statistics.median(totals),
        "latency_mean_s": mean_lat,
        "latency_median_s": statistics.median(lats) if lats else None,
        "extrapolate_docs": fleet_size,
        "extrapolate_total_tokens": int(mean_total * fleet_size),
        "extrapolate_wall_clock_hours_at_c": round(mean_lat * fleet_size / concurrency / 3600, 2),
        "extrapolate_concurrency": concurrency,
    }


# ------------------------------------------------------------------
# 离线复验（零 LLM 调用）
# ------------------------------------------------------------------

def run_reverify(jsonl_path: str, report_out: str | None) -> int:
    """对已有 JSONL 记录重算 evidence（分层匹配），不调 LLM，不改原文件。"""
    records = list(load_existing_records(jsonl_path).values())
    if not records:
        print(f"复验失败：{jsonl_path} 无有效记录")
        return 1
    per_record = []
    rec_mode_dist: Counter = Counter()
    quote_mode_dist: Counter = Counter()
    n_old_ok = n_new_ok = 0
    n_missing = n_slice_mismatch = 0
    n_quotes_ws_strip_rescue = 0  # 诊断：折叠空白仍不中、但去掉全部空白能中的 quote 数
    for rec in records:
        rid = rec["report_id"]
        report = fetch_report(rid)
        if report is None or not report["full_text"]:
            n_missing += 1
            per_record.append({"report_id": rid, "error": "report_missing_or_empty"})
            continue
        slice_text = make_slice(report["full_text"])
        if rec.get("slice_chars") is not None and rec["slice_chars"] != len(slice_text):
            n_slice_mismatch += 1
        extraction = rec.get("extraction")
        quotes = extraction.get("evidence_quotes") if isinstance(extraction, dict) else None
        new_ok, mode, quote_modes = evaluate_evidence(quotes, slice_text)
        # 诊断层（只报告，不影响 evidence_ok）：去除全部空白后的命中
        slice_stripped = _WS_RE.sub("", slice_text)
        for q, m in zip(quotes or [], quote_modes):
            if m == "none" and isinstance(q, str):
                q_stripped = _WS_RE.sub("", q)
                if q_stripped and q_stripped in slice_stripped:
                    n_quotes_ws_strip_rescue += 1
        old_ok = bool(rec.get("validation", {}).get("evidence_ok"))
        n_old_ok += old_ok
        n_new_ok += new_ok
        rec_mode_dist[mode] += 1
        quote_mode_dist.update(quote_modes)
        per_record.append({
            "report_id": rid,
            "stock_code": rec.get("stock_code"),
            "n_quotes": len(quotes) if isinstance(quotes, list) else 0,
            "old_evidence_ok": old_ok,
            "new_evidence_ok": new_ok,
            "evidence_match_mode": mode,
            "evidence_quote_modes": quote_modes,
            "slice_chars_recorded": rec.get("slice_chars"),
            "slice_chars_recomputed": len(slice_text),
        })
    n = len(records)
    summary = {
        "source_jsonl": jsonl_path,
        "n_records": n,
        "n_report_missing": n_missing,
        "n_slice_mismatch": n_slice_mismatch,
        "old_rate_evidence_ok": n_old_ok / n,
        "new_rate_evidence_ok": n_new_ok / n,
        "record_mode_distribution": dict(rec_mode_dist),
        "quote_mode_distribution": dict(quote_mode_dist),
        "diagnostic_quotes_only_match_when_all_ws_stripped": n_quotes_ws_strip_rescue,
        "llm_calls_used": 0,
    }
    print("\n===REVERIFY_SUMMARY===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if report_out:
        os.makedirs(os.path.dirname(report_out), exist_ok=True)
        with open(report_out, "w", encoding="utf-8") as fh:
            json.dump({"summary": summary, "records": per_record},
                      fh, ensure_ascii=False, indent=2)
        print(f"复验报告已写入: {report_out}")
    return 0


# ------------------------------------------------------------------
# 主流程
# ------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="T3 结构化抽取（校准 + 全量烧）")
    ap.add_argument("--year", default="2025", choices=["2025", "2026", "all"],
                    help="池子年份（all = 不限年份）")
    ap.add_argument("--n", type=int, default=30,
                    help="抽样文档数；0 = 整个池子（全量烧）")
    ap.add_argument("--seed", type=int, default=42, help="随机种子（仅抽样模式生效）")
    ap.add_argument("--budget", type=int, default=75, help="LLM 调用硬顶")
    ap.add_argument("--fleet", type=int, default=9890, help="外推的全量文档数")
    ap.add_argument("--concurrency", type=int, default=32, help="并发数")
    ap.add_argument("--quota-strikes", type=int, default=5,
                    help="401/402/429 连续多少次判定配额耗尽并优雅退出")
    ap.add_argument("--out", default=None, help="输出 JSONL 路径")
    ap.add_argument("--resume", action="store_true",
                    help="兼容参数：断点续传现在默认开启，此开关无额外作用")
    ap.add_argument("--reverify", default=None, metavar="JSONL",
                    help="离线复验模式：对已有 JSONL 重算 evidence（零 LLM 调用）后退出")
    ap.add_argument("--reverify-out", default=None,
                    help="复验报告输出路径（默认 t3_structured/reverify_<源文件名>.json）")
    args = ap.parse_args()

    # ---- 离线复验模式（零 token，不需要 API key）----
    if args.reverify:
        report_out = args.reverify_out
        if report_out is None:
            base = os.path.splitext(os.path.basename(args.reverify))[0]
            report_out = os.path.join(OUT_DIR, f"reverify_{base}.json")
        return run_reverify(args.reverify, report_out)

    # ---- 输出路径（绝不触碰 v1/v2 校准产物）----
    if args.out:
        out_path = args.out
    elif args.n <= 0:
        out_path = os.path.join(OUT_DIR, f"burn_{args.year}.jsonl")
    else:
        out_path = os.path.join(
            OUT_DIR, f"calibration_{args.year}_seed{args.seed}_v3.jsonl")
    if os.path.basename(out_path) in PROTECTED_BASENAMES:
        print(f"拒绝写入受保护的校准产物: {out_path}")
        return 2
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # 先验 key（不打印值）；预热共享连接池
    _get_api_key()
    _init_session(pool_size=max(args.concurrency, 10))

    target_ids = select_target_ids(args.year, args.n, args.seed)
    mode_desc = "全量" if args.n <= 0 else f"抽样 seed={args.seed}"
    print(f"目标集: {len(target_ids)} 份 (year={args.year}, {mode_desc})")

    # ---- 断点续传（默认开启）：json_ok=true 跳过，json_ok=false 重做 ----
    records_by_id = load_existing_records(out_path)
    done_ok_ids = {
        rid for rid, rec in records_by_id.items()
        if rec.get("validation", {}).get("json_ok")
    }
    pending = [rid for rid in target_ids if rid not in done_ok_ids]
    n_redo = sum(1 for rid in pending if rid in records_by_id)
    if records_by_id:
        print(f"resume: 输出已有 {len(records_by_id)} 条 "
              f"(json_ok 跳过 {len(target_ids) - len(pending)}, "
              f"json_ok=false 重做 {n_redo}), 本轮待跑 {len(pending)} 条")

    if not pending:
        print("目标集全部完成，无需调用 LLM")
        stats = summarize(
            [records_by_id[rid] for rid in target_ids if rid in records_by_id],
            args.fleet, args.concurrency)
        stats.update({"llm_calls_used": 0, "model": MIMO_MODEL_CHEAP,
                      "jsonl_path": out_path})
        print("\n===CALIBRATION_STATS===")
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    quota_guard = QuotaGuard(args.quota_strikes)
    caller = LLMCaller(MIMO_MODEL_CHEAP, args.budget, quota_guard)
    stop_event = threading.Event()
    write_lock = threading.Lock()
    stop_reason: str | None = None

    total = len(pending)
    done_count = ok_count = 0
    cum_tokens = 0
    t_start = time.time()

    def _progress() -> None:
        elapsed_min = (time.time() - t_start) / 60
        rate = done_count / elapsed_min if elapsed_min > 0 else 0.0
        eta_min = (total - done_count) / rate if rate > 0 else float("inf")
        print(f"  进度 {done_count}/{total} ok={ok_count} "
              f"累计tokens={cum_tokens} 速率={rate:.1f}份/分钟 "
              f"已用时={elapsed_min:.1f}分钟 ETA≈{eta_min:.0f}分钟", flush=True)

    with open(out_path, "a", encoding="utf-8") as fh:
        with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            futures = {ex.submit(process_one, caller, rid, stop_event): rid
                       for rid in pending}
            try:
                for fut in as_completed(futures):
                    try:
                        res = fut.result()
                    except CancelledError:
                        continue
                    if res["status"] == "stopped":
                        continue
                    done_count += 1
                    st = res["status"]
                    if st == "ok":
                        rec = res["record"]
                        elapsed = rec.pop("_elapsed_s")
                        with write_lock:  # 单消费者 + 锁，双保险保证行完整
                            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            fh.flush()
                        rec["_elapsed_s"] = elapsed
                        records_by_id[rec["report_id"]] = rec
                        cum_tokens += rec["tokens_in"] + rec["tokens_out"]
                        ok_count += 1
                        v = rec["validation"]
                        print(
                            f"  [{done_count}/{total}] id={rec['report_id']} "
                            f"{rec['stock_code']} json={v['json_ok']} "
                            f"evid={v['evidence_ok']}({v['evidence_match_mode']}) "
                            f"tick={v['ticker_match']} "
                            f"tok={rec['tokens_in']}+{rec['tokens_out']} {elapsed}s",
                            flush=True)
                    elif st == "budget":
                        if stop_reason is None:
                            stop_reason = f"预算耗尽（硬顶 {args.budget} 次 LLM 调用）"
                        stop_event.set()
                    elif st == "no_text":
                        print(f"  [{done_count}/{total}] id={res['report_id']} "
                              f"无正文，跳过", flush=True)
                    else:
                        detail = res.get("http_status") or res.get("error", "")
                        print(f"  [{done_count}/{total}] id={res['report_id']} "
                              f"{st} {detail} — 本轮跳过，续跑时重做", flush=True)
                    if quota_guard.tripped.is_set() and stop_reason is None:
                        stop_reason = (
                            f"配额耗尽（HTTP {quota_guard.last_status} "
                            f"连续 {args.quota_strikes} 次）")
                    if stop_reason is not None and not stop_event.is_set():
                        stop_event.set()
                    if stop_event.is_set():
                        for f in futures:
                            f.cancel()
                    if done_count % 50 == 0:
                        _progress()
            except KeyboardInterrupt:
                stop_reason = "手动中断 (Ctrl-C)"
                stop_event.set()
                ex.shutdown(wait=False, cancel_futures=True)

    _progress()

    summary_records = [records_by_id[rid] for rid in target_ids
                       if rid in records_by_id]
    stats = summarize(summary_records, args.fleet, args.concurrency)
    stats["llm_calls_used"] = caller.calls
    stats["model"] = caller.model
    stats["jsonl_path"] = out_path
    print("\n===CALIBRATION_STATS===")
    print(json.dumps(stats, ensure_ascii=False, indent=2))

    if stop_reason is not None:
        remaining = len([rid for rid in target_ids
                         if not records_by_id.get(rid, {})
                         .get("validation", {}).get("json_ok")])
        print("\n=== 提前停止 ===")
        print(f"原因: {stop_reason}")
        print(f"目标集剩余未完成: {remaining} 条（含 json_ok=false 待重做）")
        print("续跑命令（断点续传默认开启，json_ok=true 自动跳过）:")
        print(f"  cd {shlex.quote(_ROOT)} && {build_resume_command(args, out_path)}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
