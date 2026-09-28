#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T2 OCR 基建：用 MiMo vision 把 text_length=-1 的图片/损坏 PDF 转成正文写回 reports.db。

纪律（T2 任务卡）：
- 只处理 text_length=-1 的行；UPDATE 语句带 AND text_length=-1 双保险
- API key 只从环境变量读取（默认 MIMO_API_KEY_2），绝不打印、绝不落日志
- 光栅化用 poppler pdftoppm -r 150 -png（环境无 fitz/pdf2image），临时文件用完即删
- mimo-v2.5 是 reasoning 模型：max_completion_tokens 必须 >= 6000（思考 token 计入
  completion，1600 会得到空 content —— T3 校准已踩过此坑）
- 单页失败重试 1 次，仍败记 failed_pages 继续；部分页成功仍写回；整份全败保持 -1
- 写库：busy_timeout 30000（2026 pipeline 可能仍在写），短事务单行 UPDATE
- sidecar：每份一行 JSONL 到 rag_data/t2_ocr/ocr_log.jsonl（审计用）
- 401/402/429 连续 5 次熔断优雅退出（QuotaGuard，复用 T3 思路）
- 断点续传天然成立：成功的行离开 -1 池，重跑同命令即续接

用法：
    # 校准（10 份，2025 池优先）
    python3 rag_system/ocr_extract.py --year 2025 --limit 10

    # 全量（2700 份左右；中断后重跑同命令即续接）
    python3 rag_system/ocr_extract.py --year all --concurrency 16
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed

import requests
from requests.adapters import HTTPAdapter

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from rag_system.config import (  # noqa: E402
    DB_PATH,
    MIMO_BASE_URL,
    MIMO_MODEL_CHEAP,
)

OUT_DIR = os.path.join(_ROOT, "rag_data", "t2_ocr")
SIDECAR_PATH = os.path.join(OUT_DIR, "ocr_log.jsonl")

QUOTA_HTTP_STATUSES = (401, 402, 429)

OCR_PROMPT = (
    "逐字转录这一页图片中的全部文字，严格保持原始阅读顺序（从上到下、"
    "多栏时先左栏后右栏）。表格用制表符（Tab）分隔单元格、用换行分隔行。"
    "数字、代码、标点原样保留。只输出转录出的文本本身，"
    "不要任何解释、评论、翻译或格式说明。如果页面完全没有文字，输出空行。"
)


class QuotaTripped(RuntimeError):
    pass


# ------------------------------------------------------------------
# API key（只从 env 读；绝不打印）
# ------------------------------------------------------------------

_API_KEY_ENV = "MIMO_API_KEY_2"


def _get_api_key() -> str:
    key = os.environ.get(_API_KEY_ENV, "")
    if not key:
        raise ValueError(
            f"环境变量 {_API_KEY_ENV} 未设置，无法调用 API（先 source key 文件）")
    return key


# ------------------------------------------------------------------
# HTTP session（共享连接池）
# ------------------------------------------------------------------

_session: requests.Session | None = None
_session_lock = threading.Lock()


def _init_session(pool_size: int = 32) -> requests.Session:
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


# ------------------------------------------------------------------
# QuotaGuard（复用 T3 structured_extract.py 思路）
# ------------------------------------------------------------------

class QuotaGuard:
    """401/402/429 连续计数器；连续 strikes 次即熔断。任一成功调用清零。"""

    def __init__(self, strikes: int = 5):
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


# ------------------------------------------------------------------
# Vision OCR 调用
# ------------------------------------------------------------------

def ocr_page(png_path: str, model: str, max_tokens: int,
             quota_guard: QuotaGuard) -> tuple[str, int, int, float, str | None]:
    """单页 OCR。返回 (text, tokens_in, tokens_out, elapsed_s, finish_reason)。
    失败抛异常（由调用侧决定重试）。"""
    if quota_guard.tripped.is_set():
        raise QuotaTripped("配额熔断已触发")
    with open(png_path, "rb") as fh:
        b64 = base64.b64encode(fh.read()).decode("ascii")
    api_key = _get_api_key()
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": OCR_PROMPT},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        ],
        "max_completion_tokens": max_tokens,
        "temperature": 0.0,
    }
    headers = {
        "Content-Type": "application/json",
        "api-key": api_key,
        "Authorization": f"Bearer {api_key}",
    }
    url = f"{MIMO_BASE_URL}/chat/completions"
    t0 = time.time()
    resp = _get_session().post(url, json=payload, headers=headers, timeout=300.0)
    if resp.status_code in QUOTA_HTTP_STATUSES:
        quota_guard.record_error(resp.status_code)
    resp.raise_for_status()
    quota_guard.record_success()
    elapsed = time.time() - t0
    data = resp.json()
    usage = data.get("usage") or {}
    choice = data["choices"][0]
    content = choice["message"].get("content") or ""
    finish_reason = choice.get("finish_reason")
    return (content, usage.get("prompt_tokens") or 0,
            usage.get("completion_tokens") or 0, elapsed, finish_reason)


# ------------------------------------------------------------------
# 光栅化（poppler pdftoppm）
# ------------------------------------------------------------------

def rasterize(pdf_path: str, tmpdir: str, dpi: int = 150,
              timeout_s: int = 300) -> list[str]:
    """pdftoppm -r <dpi> -png -> tmpdir/pg-NN.png，返回排序后的页面文件列表。"""
    prefix = os.path.join(tmpdir, "pg")
    proc = subprocess.run(
        ["pdftoppm", "-r", str(dpi), "-png", pdf_path, prefix],
        capture_output=True, timeout=timeout_s)
    pages = sorted(glob.glob(prefix + "-*.png"))
    if not pages and proc.returncode != 0:
        stderr = (proc.stderr or b"").decode("utf-8", "replace")[:300]
        raise RuntimeError(f"pdftoppm 失败 rc={proc.returncode}: {stderr}")
    return pages


# ------------------------------------------------------------------
# 写库（短事务单行 UPDATE，双保险 AND text_length=-1）
# ------------------------------------------------------------------

def write_back(report_id: int, full_text: str, page_count: int) -> bool:
    """写回一行。仅当该行仍是 text_length=-1 时生效；返回是否更新。"""
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        cur = conn.execute(
            """
            UPDATE reports
            SET full_text = ?, text_length = ?, page_count = ?,
                is_image_pdf = 1, processed_at = datetime('now')
            WHERE id = ? AND text_length = -1
            """,
            (full_text, len(full_text), page_count, report_id))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


# ------------------------------------------------------------------
# 取池（只读）
# ------------------------------------------------------------------

def _ro_query(sql: str, params: tuple = ()) -> list[tuple]:
    last_err: Exception | None = None
    for _ in range(5):
        try:
            conn = sqlite3.connect(
                "file:" + os.path.abspath(DB_PATH) + "?mode=ro", uri=True)
            try:
                return conn.execute(sql, params).fetchall()
            finally:
                conn.close()
        except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
            msg = str(e).lower()
            if "locked" in msg or "busy" in msg or "malformed" in msg:
                last_err = e
                time.sleep(3)
                continue
            raise
    raise RuntimeError(f"DB 只读查询重试 5 次仍失败: {last_err}")


def pool_reports(year: str, limit: int) -> list[dict]:
    """池子 = text_length=-1；year 可选 2025|2026|all（all 时 2025 优先）。"""
    base = ("SELECT id, filepath, filename, year FROM reports "
            "WHERE text_length = -1")
    if year == "all":
        rows = _ro_query(base + " ORDER BY year ASC, id ASC")
    else:
        rows = _ro_query(base + " AND year = ? ORDER BY id ASC", (year,))
    reports = [{"id": r[0], "filepath": r[1], "filename": r[2], "year": r[3]}
               for r in rows]
    if limit > 0:
        reports = reports[:limit]
    return reports


# ------------------------------------------------------------------
# sidecar JSONL
# ------------------------------------------------------------------

_sidecar_lock = threading.Lock()


def sidecar_append(record: dict) -> None:
    with _sidecar_lock:
        with open(SIDECAR_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()


# ------------------------------------------------------------------
# 单份处理
# ------------------------------------------------------------------

def process_report(report: dict, model: str, max_tokens: int, dpi: int,
                   max_pages: int, quota_guard: QuotaGuard,
                   stop_event: threading.Event) -> dict:
    rid = report["id"]
    result = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "report_id": rid,
        "filename": report["filename"],
        "year": report["year"],
        "pages": 0,
        "pages_ok": 0,
        "failed_pages": [],
        "pages_skipped": 0,
        "chars": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "elapsed_s": 0.0,
        "page_elapsed_s": [],
        "status": "",
        "db_updated": False,
    }
    if stop_event.is_set():
        result["status"] = "stopped"
        return result
    pdf_path = report["filepath"]
    if not os.path.exists(pdf_path):
        result["status"] = "file_missing"
        return result

    t_start = time.time()
    tmpdir = tempfile.mkdtemp(prefix=f"t2ocr_{rid}_")
    try:
        try:
            pages = rasterize(pdf_path, tmpdir, dpi=dpi)
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
            result["status"] = "raster_failed"
            result["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            return result
        if not pages:
            result["status"] = "raster_zero_pages"
            return result
        total_pages = len(pages)
        if total_pages > max_pages:
            result["pages_skipped"] = total_pages - max_pages
            pages = pages[:max_pages]
        result["pages"] = total_pages

        page_texts: list[str] = []
        for idx, png in enumerate(pages, start=1):
            if stop_event.is_set() or quota_guard.tripped.is_set():
                result["status"] = "stopped_midway"
                return result
            text: str | None = None
            for attempt in range(2):  # 首次 + 重试 1 次
                try:
                    content, tin, tout, elapsed, finish = ocr_page(
                        png, model, max_tokens, quota_guard)
                    result["tokens_in"] += tin
                    result["tokens_out"] += tout
                    result["page_elapsed_s"].append(round(elapsed, 1))
                    if content.strip() or finish == "stop":
                        # 空 content 且 finish!=stop 视为思考耗尽/异常 → 可重试
                        text = content
                        break
                except QuotaTripped:
                    result["status"] = "stopped_midway"
                    return result
                except requests.HTTPError as e:
                    st = e.response.status_code if e.response is not None else None
                    if st in QUOTA_HTTP_STATUSES:
                        time.sleep(5)
                    if attempt == 1:
                        break
                except requests.RequestException:
                    if attempt == 1:
                        break
                    time.sleep(2)
            if text is None:
                result["failed_pages"].append(idx)
            else:
                page_texts.append(text.strip())
                result["pages_ok"] += 1

        result["elapsed_s"] = round(time.time() - t_start, 1)
        if result["pages_ok"] == 0:
            result["status"] = "all_pages_failed"  # 保持 -1，不写库
            return result

        full_text = "\n\n".join(t for t in page_texts if t)
        result["chars"] = len(full_text)
        if not full_text.strip():
            result["status"] = "empty_ocr"  # 全部页面无文字，保持 -1
            return result

        updated = write_back(rid, full_text, total_pages)
        result["db_updated"] = updated
        result["status"] = "ok" if updated else "row_left_pool"
        return result
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        result["elapsed_s"] = result["elapsed_s"] or round(time.time() - t_start, 1)


# ------------------------------------------------------------------
# 主流程
# ------------------------------------------------------------------

def main() -> int:
    global _API_KEY_ENV
    ap = argparse.ArgumentParser(description="T2 OCR：-1 池 MiMo vision 转正文")
    ap.add_argument("--year", default="all", choices=["2025", "2026", "all"],
                    help="池子年份（all = 2025 优先再 2026）")
    ap.add_argument("--limit", type=int, default=0,
                    help="最多处理 N 份（0 = 整个池子；校准用 10）")
    ap.add_argument("--concurrency", type=int, default=16, help="并发份数")
    ap.add_argument("--api-key-env", default="MIMO_API_KEY_2",
                    help="API key 环境变量名（默认 MIMO_API_KEY_2）")
    ap.add_argument("--model", default=MIMO_MODEL_CHEAP,
                    help="vision 模型（默认 mimo-v2.5）")
    ap.add_argument("--max-tokens", type=int, default=8000,
                    help="单页 completion 预算（reasoning 模型必须 >= 6000）")
    ap.add_argument("--dpi", type=int, default=150, help="光栅化分辨率")
    ap.add_argument("--max-pages", type=int, default=80,
                    help="单份最多 OCR 页数（超出记 pages_skipped）")
    ap.add_argument("--quota-strikes", type=int, default=5,
                    help="401/402/429 连续多少次熔断退出")
    args = ap.parse_args()

    if args.max_tokens < 6000:
        print(f"拒绝启动：--max-tokens {args.max_tokens} < 6000。"
              "mimo-v2.5 是 reasoning 模型，思考 token 计入 completion，"
              "低预算会得到空 content（T3 校准实证）。")
        return 2

    _API_KEY_ENV = args.api_key_env
    _get_api_key()  # 先验 key 存在（不打印值）
    _init_session(pool_size=max(args.concurrency, 8))
    os.makedirs(OUT_DIR, exist_ok=True)

    reports = pool_reports(args.year, args.limit)
    if not reports:
        print("池子为空（没有 text_length=-1 的行），无事可做")
        return 0
    print(f"目标集: {len(reports)} 份 (year={args.year}, limit={args.limit or '全部'}, "
          f"model={args.model}, concurrency={args.concurrency})", flush=True)

    quota_guard = QuotaGuard(args.quota_strikes)
    stop_event = threading.Event()
    done = ok = 0
    cum_tin = cum_tout = cum_pages_ok = 0
    finished: list[dict] = []
    t_start = time.time()

    def _progress() -> None:
        mins = (time.time() - t_start) / 60
        rate = done / mins if mins > 0 else 0.0
        eta = (len(reports) - done) / rate if rate > 0 else float("inf")
        print(f"  进度 {done}/{len(reports)} ok={ok} 页ok={cum_pages_ok} "
              f"tokens={cum_tin}+{cum_tout} 速率={rate:.1f}份/分 "
              f"已用={mins:.1f}分 ETA≈{eta:.0f}分", flush=True)

    with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futures = {
            ex.submit(process_report, rep, args.model, args.max_tokens,
                      args.dpi, args.max_pages, quota_guard, stop_event): rep
            for rep in reports
        }
        try:
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                except CancelledError:
                    continue
                except Exception as e:  # worker 兜底，不杀全局
                    rep = futures[fut]
                    res = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                           "report_id": rep["id"], "filename": rep["filename"],
                           "year": rep["year"], "status": "worker_error",
                           "error": f"{type(e).__name__}: {str(e)[:200]}",
                           "pages": 0, "pages_ok": 0, "failed_pages": [],
                           "chars": 0, "tokens_in": 0, "tokens_out": 0,
                           "elapsed_s": 0.0, "db_updated": False}
                if res["status"] in ("stopped", "stopped_midway"):
                    continue
                done += 1
                sidecar_append(res)
                finished.append(res)
                cum_tin += res.get("tokens_in", 0)
                cum_tout += res.get("tokens_out", 0)
                cum_pages_ok += res.get("pages_ok", 0)
                if res["status"] == "ok":
                    ok += 1
                print(f"  [{done}/{len(reports)}] id={res['report_id']} "
                      f"{res['status']} 页={res.get('pages_ok', 0)}/{res.get('pages', 0)} "
                      f"字={res.get('chars', 0)} "
                      f"tok={res.get('tokens_in', 0)}+{res.get('tokens_out', 0)} "
                      f"{res.get('elapsed_s', 0)}s", flush=True)
                if quota_guard.tripped.is_set() and not stop_event.is_set():
                    print(f"\n=== 配额熔断: HTTP {quota_guard.last_status} "
                          f"连续 {args.quota_strikes} 次，优雅退出 ===", flush=True)
                    stop_event.set()
                    for f in futures:
                        f.cancel()
                if done % 25 == 0:
                    _progress()
        except KeyboardInterrupt:
            print("\n手动中断，优雅退出（已完成的行已写库/写 sidecar）", flush=True)
            stop_event.set()
            ex.shutdown(wait=False, cancel_futures=True)

    _progress()

    # ---- 汇总 ----
    ok_recs = [r for r in finished if r["status"] == "ok"]
    page_secs = [s for r in ok_recs for s in r.get("page_elapsed_s", [])]
    pages_ok_total = sum(r["pages_ok"] for r in ok_recs)
    stats = {
        "n_attempted": done,
        "n_ok": len(ok_recs),
        "n_failed": done - len(ok_recs),
        "status_counts": {},
        "pages_per_report_mean": (statistics.mean([r["pages"] for r in ok_recs])
                                  if ok_recs else None),
        "page_seconds_mean": (statistics.mean(page_secs) if page_secs else None),
        "page_seconds_median": (statistics.median(page_secs) if page_secs else None),
        "tokens_in_per_page": (sum(r["tokens_in"] for r in ok_recs) / pages_ok_total
                               if pages_ok_total else None),
        "tokens_out_per_page": (sum(r["tokens_out"] for r in ok_recs) / pages_ok_total
                                if pages_ok_total else None),
        "chars_mean": (statistics.mean([r["chars"] for r in ok_recs])
                       if ok_recs else None),
        "cum_tokens_in": cum_tin,
        "cum_tokens_out": cum_tout,
        "wall_clock_s": round(time.time() - t_start, 1),
        "sidecar": SIDECAR_PATH,
    }
    for r in finished:
        stats["status_counts"][r["status"]] = \
            stats["status_counts"].get(r["status"], 0) + 1
    print("\n===T2_OCR_STATS===")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if quota_guard.tripped.is_set():
        print("\n提前停止原因: 配额熔断。续跑同命令即可（成功行已离开 -1 池）。")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
