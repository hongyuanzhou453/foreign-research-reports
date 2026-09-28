#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T4 多实体结构化抽取：宏观 / 行业 / 策略 / 多公司研报（stock_code='' 池）。

池子定义：text_length>0 AND stock_code=''。
【禁用 is_industry_report 字段 —— 该字段语义是反的，绝不参与筛选。】

纪律（继承 T3 structured_extract.py）：
- reports.db 只读连接（mode=ro，绝不加 immutable=1），locked/malformed 3 秒重试最多 5 次
- API key 只从环境变量 MIMO_API_KEY（或 config.MIMO_API_KEY）读取，绝不打印/落日志
- LLM 调用硬顶预算（--budget），超顶优雅停止并打印续跑命令
- 不写 reports.db，任何模式下不打开写连接
- 断点续传默认开启：输出 JSONL 中 json_ok=true 的 report_id 跳过，false 重做
- 并发 ThreadPoolExecutor（默认 24），JSONL 单消费者写入 + 锁，逐行 append + flush

复用来源：rag_system/structured_extract.py（import，不修改）：
    LLMCaller（max_tokens 默认 6000，reasoning 模型思考 token 教训）/ QuotaGuard /
    parse_json_object（三层健壮解析）/ db_query（只读重试）/ fetch_report /
    load_existing_records（断点续传）/ match_quote_mode + _collapse_ws（evidence 分层匹配）/
    BudgetExceeded / QUOTA_HTTP_STATUSES

用法：
    # 校准（15 份，seed=42，写 burn_t4.jsonl，后续全量烧自动跳过这 15 份）
    python3 rag_system/t4_multi_entity_extract.py --limit 15

    # 全量烧（--limit 0 = 整个池子；中断后重跑同命令即续接）
    python3 rag_system/t4_multi_entity_extract.py --limit 0 --concurrency 24 --budget 40000
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shlex
import sqlite3
import statistics
import sys
import threading
import time
from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from rag_system.config import DB_PATH, MIMO_MODEL_CHEAP  # noqa: E402
from rag_system.structured_extract import (  # noqa: E402
    BudgetExceeded,
    LLMCaller,
    QuotaGuard,
    _collapse_ws,
    _get_api_key,
    _init_session,
    load_existing_records,
    match_quote_mode,
    parse_json_object,
)

SCHEMA_VERSION = "t4-v0.1"
OUT_DIR = os.path.join(_ROOT, "rag_data", "t4_structured")
DEFAULT_OUT = os.path.join(OUT_DIR, "burn_t4.jsonl")

SLICE_CHARS = 8000
MAX_ENTITIES = 12
MAX_MACRO_CALLS = 6

REPORT_SCOPES = {"macro", "industry", "strategy", "multi_company", "unknown"}
STANCES = {"bullish", "bearish", "neutral", "mentioned"}
DIRECTIONS = {"positive", "negative", "neutral"}

SYSTEM_PROMPT = (
    "你是金融研报多实体结构化抽取引擎。你只输出一个 JSON 对象，"
    "不输出任何解释文字，不使用 markdown 代码块。"
)

EXTRACTION_INSTRUCTIONS = """下面是一篇宏观/行业/策略类研报的文本片段。提取多实体结构化字段，严格输出如下 JSON（未提及的字段用 null，数组字段无内容用 []）：

{
  "report_scope": "macro | industry | strategy | multi_company | unknown 五选一",
  "primary_theme": "研报主线主题，不超过60字",
  "entities": [
    {
      "name": "被讨论的实体名（公司/行业/指数/商品/国家等，原文用词）",
      "ticker": "该实体的证券代码，仅当代码在文本中原文出现时填写（原样复制），否则 null，禁止凭知识臆造",
      "stance": "bullish | bearish | neutral | mentioned 四选一（mentioned=仅提及无明确观点）",
      "evidence_quote": "支持该实体判断的原文证据，必须是输入文本的逐字子串，原样复制，禁止改写、禁止加省略号"
    }
  ],
  "macro_calls": [
    {
      "topic": "宏观判断主题（如 利率/通胀/GDP/汇率/政策）",
      "direction": "positive | negative | neutral 三选一",
      "horizon_hint": "时间范围提示（原文用词，如 2025下半年/未来12个月）或 null"
    }
  ],
  "key_thesis": "全文核心论点，不超过200字"
}

规则：
1. 只依据给出的文本片段，不得使用外部知识补全。
2. entities 最多 12 个，按重要性排序；macro_calls 最多 6 个。
3. 每个 entity 的 evidence_quote 必须能在输入文本中逐字找到（复制粘贴级别一致）。
4. ticker 只在原文出现代码时填，否则 null。
5. 只输出 JSON 对象本身。

【研报文本片段】
"""


# ------------------------------------------------------------------
# 只读 DB（最小复制自 structured_extract.py 的 _ro_connect/db_query/fetch_report，
# 差异：busy_timeout 60s + 重试 8 次×5s。原因：pipeline.py 常驻写库（WAL 2GB+），
# T3 的 5s busy timeout × 5 次在 NAS 上实测不够，出现 database is locked。
# 不修改 structured_extract.py（T3 冻结），故在本文件收紧只读补丁。
# ------------------------------------------------------------------

def _ro_connect() -> sqlite3.Connection:
    # 关键：mode=ro 且绝不加 immutable=1（pipeline 正在写库，immutable 会读到假 malformed）
    conn = sqlite3.connect(
        "file:" + os.path.abspath(DB_PATH) + "?mode=ro", uri=True, timeout=60.0)
    conn.execute("PRAGMA busy_timeout=60000")
    return conn


def db_query(sql: str, params: tuple = ()) -> list[tuple]:
    """每次调用独立建连（线程安全），locked/malformed/busy 5 秒重试最多 8 次。"""
    last_err: Exception | None = None
    for _attempt in range(8):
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
                time.sleep(5)
                continue
            raise
    raise RuntimeError(f"DB 只读查询重试 8 次仍失败: {last_err}")


def fetch_report(report_id) -> dict | None:
    """最小复制自 structured_extract.fetch_report（改用本文件的 patient db_query）。"""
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
# 取数（池子与 T3 不同：stock_code='' 的宏观/行业/策略报告）
# ------------------------------------------------------------------

def pool_report_ids(year: str) -> list:
    """池子 = text_length>0 AND stock_code=''；--year 2025|2026|all。
    不使用 is_industry_report（字段语义相反，禁用）。"""
    base = "text_length>0 AND stock_code=''"
    if year == "all":
        rows = db_query(f"SELECT id FROM reports WHERE {base} ORDER BY id")
    else:
        rows = db_query(
            f"SELECT id FROM reports WHERE year=? AND {base} ORDER BY id",
            (year,))
    return [r[0] for r in rows]


def select_target_ids(year: str, limit: int, seed: int) -> tuple[list, int]:
    """返回 (目标 id 列表, 池子总大小)。limit<=0 = 全池。"""
    ids = pool_report_ids(year)
    if limit <= 0 or limit >= len(ids):
        return ids, len(ids)
    return random.Random(seed).sample(ids, limit), len(ids)


# ------------------------------------------------------------------
# 校验（evidence 分层匹配复用 T3：exact → 折叠空白 normalized）
# ------------------------------------------------------------------

def validate_extraction(obj: dict | None, slice_text: str) -> dict:
    if obj is None:
        return {
            "json_ok": False,
            "scope_ok": False,
            "n_entities": 0,
            "n_entities_evidence_hit": 0,
            "entity_evidence_modes": [],
            "evidence_ok": False,
            "n_macro_calls": 0,
            "n_invalid_stance": 0,
            "n_invalid_direction": 0,
            "entities_over_limit": False,
            "macro_calls_over_limit": False,
        }
    slice_norm = _collapse_ws(slice_text)

    entities = obj.get("entities")
    entities = entities if isinstance(entities, list) else []
    macro_calls = obj.get("macro_calls")
    macro_calls = macro_calls if isinstance(macro_calls, list) else []

    modes: list[str] = []
    n_invalid_stance = 0
    for ent in entities:
        if not isinstance(ent, dict):
            modes.append("none")
            n_invalid_stance += 1
            continue
        modes.append(match_quote_mode(ent.get("evidence_quote"), slice_text, slice_norm))
        if ent.get("stance") not in STANCES:
            n_invalid_stance += 1

    n_invalid_direction = sum(
        1 for mc in macro_calls
        if not isinstance(mc, dict) or mc.get("direction") not in DIRECTIONS)

    n_hit = sum(1 for m in modes if m != "none")
    # evidence_ok：所有 entity 的 evidence_quote 都命中（无 entity 时空真）
    evidence_ok = n_hit == len(modes)
    return {
        "json_ok": True,
        "scope_ok": obj.get("report_scope") in REPORT_SCOPES,
        "n_entities": len(entities),
        "n_entities_evidence_hit": n_hit,
        "entity_evidence_modes": modes,
        "evidence_ok": evidence_ok,
        "n_macro_calls": len(macro_calls),
        "n_invalid_stance": n_invalid_stance,
        "n_invalid_direction": n_invalid_direction,
        "entities_over_limit": len(entities) > MAX_ENTITIES,
        "macro_calls_over_limit": len(macro_calls) > MAX_MACRO_CALLS,
    }


# ------------------------------------------------------------------
# 单份抽取（结构复用 T3 extract_one：首次 + 解析失败严令重试 1 次）
# ------------------------------------------------------------------

def extract_one(caller: LLMCaller, report: dict) -> dict:
    slice_text = report["full_text"][:SLICE_CHARS]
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
    for attempt in range(2):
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
    validation = validate_extraction(obj, slice_text)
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
    """worker 包装：任何单份失败只返回状态，绝不向上抛（不杀全局）。"""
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
# 统计
# ------------------------------------------------------------------

def summarize(records: list[dict], pool_size: int, concurrency: int) -> dict:
    n = len(records)
    if n == 0:
        return {"n": 0}
    v = [r["validation"] for r in records]
    json_ok = sum(1 for x in v if x["json_ok"])
    scope_ok = sum(1 for x in v if x.get("scope_ok"))
    evidence_ok = sum(1 for x in v if x["evidence_ok"])
    n_quotes = sum(x.get("n_entities", 0) for x in v)
    n_quote_hit = sum(x.get("n_entities_evidence_hit", 0) for x in v)
    entity_counts = [x.get("n_entities", 0) for x in v]
    quote_mode_dist = Counter(
        m for x in v for m in x.get("entity_evidence_modes", []))
    scope_dist = Counter(
        (r["extraction"].get("report_scope")
         if isinstance(r["extraction"], dict) else None)
        for r in records)

    totals = [r["tokens_in"] + r["tokens_out"] for r in records]
    lats = [r["_elapsed_s"] for r in records if r.get("_elapsed_s") is not None]
    mean_total = statistics.mean(totals)
    mean_lat = statistics.mean(lats) if lats else 0.0
    return {
        "n": n,
        "rate_json_ok": json_ok / n,
        "rate_scope_ok": scope_ok / n,
        "rate_evidence_ok_record": evidence_ok / n,
        "rate_evidence_quote_hit": (n_quote_hit / n_quotes) if n_quotes else None,
        "n_entity_quotes": n_quotes,
        "entity_count_min_median_max": [
            min(entity_counts),
            statistics.median(entity_counts),
            max(entity_counts)],
        "entity_count_distribution": dict(Counter(entity_counts)),
        "quote_mode_distribution": dict(quote_mode_dist),
        "report_scope_distribution": {str(k): c for k, c in scope_dist.items()},
        "n_macro_calls_total": sum(x.get("n_macro_calls", 0) for x in v),
        "tokens_in_median": statistics.median(
            [r["tokens_in"] for r in records]),
        "tokens_out_median": statistics.median(
            [r["tokens_out"] for r in records]),
        "tokens_total_mean": mean_total,
        "tokens_total_median": statistics.median(totals),
        "latency_mean_s": mean_lat,
        "latency_median_s": statistics.median(lats) if lats else None,
        "extrapolate_pool_docs": pool_size,
        "extrapolate_total_tokens": int(mean_total * pool_size),
        "extrapolate_wall_clock_hours_at_c": round(
            mean_lat * pool_size / concurrency / 3600, 2) if concurrency else None,
        "extrapolate_concurrency": concurrency,
    }


def build_resume_command(args, out_path: str) -> str:
    parts = [
        sys.executable or "python3", "rag_system/t4_multi_entity_extract.py",
        "--year", str(args.year),
        "--limit", str(args.limit),
        "--seed", str(args.seed),
        "--budget", str(args.budget),
        "--concurrency", str(args.concurrency),
        "--quota-strikes", str(args.quota_strikes),
        "--out", out_path,
    ]
    return " ".join(shlex.quote(p) for p in parts)


# ------------------------------------------------------------------
# 主流程（循环结构复制自 structured_extract.py main，池子/schema 为 T4）
# ------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        description="T4 多实体结构化抽取（宏观/行业/策略研报，stock_code='' 池）")
    ap.add_argument("--year", default="all", choices=["2025", "2026", "all"],
                    help="池子年份（默认 all）")
    ap.add_argument("--limit", type=int, default=0,
                    help="抽样文档数；0 = 整个池子（全量烧）")
    ap.add_argument("--seed", type=int, default=42, help="随机种子（仅抽样模式生效）")
    ap.add_argument("--budget", type=int, default=40000, help="LLM 调用硬顶")
    ap.add_argument("--concurrency", type=int, default=24, help="并发数")
    ap.add_argument("--quota-strikes", type=int, default=5,
                    help="401/402/429 连续多少次判定配额耗尽并优雅退出")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出 JSONL 路径")
    args = ap.parse_args()

    out_path = args.out
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # 先验 key（不打印值）；预热共享连接池
    _get_api_key()
    _init_session(pool_size=max(args.concurrency, 10))

    random.seed(args.seed)
    target_ids, pool_size = select_target_ids(args.year, args.limit, args.seed)
    mode_desc = "全量" if args.limit <= 0 else f"抽样 seed={args.seed}"
    print(f"目标集: {len(target_ids)} 份 / 池子 {pool_size} 份 "
          f"(year={args.year}, {mode_desc})")

    # ---- 断点续传（默认开启）：json_ok=true 跳过，false 重做 ----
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
            pool_size, args.concurrency)
        stats.update({"llm_calls_used": 0, "model": MIMO_MODEL_CHEAP,
                      "jsonl_path": out_path})
        print("\n===T4_STATS===")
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
                        with write_lock:
                            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            fh.flush()
                        rec["_elapsed_s"] = elapsed
                        records_by_id[rec["report_id"]] = rec
                        cum_tokens += rec["tokens_in"] + rec["tokens_out"]
                        ok_count += 1
                        v = rec["validation"]
                        print(
                            f"  [{done_count}/{total}] id={rec['report_id']} "
                            f"json={v['json_ok']} scope_ok={v['scope_ok']} "
                            f"ents={v['n_entities']} "
                            f"evid_hit={v['n_entities_evidence_hit']}/{v['n_entities']} "
                            f"macro={v['n_macro_calls']} "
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
    stats = summarize(summary_records, pool_size, args.concurrency)
    stats["llm_calls_used"] = caller.calls
    stats["model"] = caller.model
    stats["jsonl_path"] = out_path
    print("\n===T4_STATS===")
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
