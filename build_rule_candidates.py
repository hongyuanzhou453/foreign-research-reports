#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build reviewable rule-correction candidates from diagnostics CSVs.

This is a derived-artifact workflow: it reads output/diagnostics/*.csv and writes
ranked CSVs under output/rule_candidates/. It does not touch PDFs, formal JSONL,
classification rules, or the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DIAGNOSTICS_DIR = BASE_DIR / "output" / "diagnostics"
OUTPUT_DIR = BASE_DIR / "output" / "rule_candidates"

STOP_TERMS = {
    "about",
    "after",
    "ahead",
    "also",
    "analyst",
    "analysts",
    "and",
    "announces",
    "annual",
    "are",
    "around",
    "barclays",
    "before",
    "behind",
    "bmo",
    "bofa",
    "but",
    "call",
    "can",
    "close",
    "company",
    "could",
    "current",
    "daily",
    "data",
    "dec",
    "deutsche",
    "equity",
    "expectations",
    "flash",
    "focus",
    "for",
    "from",
    "global",
    "goldman",
    "growth",
    "group",
    "has",
    "into",
    "investor",
    "j.p.",
    "j.p",
    "jefferies",
    "jpmorgan",
    "key",
    "line",
    "market",
    "markets",
    "model",
    "month",
    "morgan",
    "morning",
    "new",
    "note",
    "notes",
    "notifications",
    "our",
    "pdf",
    "preview",
    "record",
    "report",
    "reports",
    "research",
    "result",
    "results",
    "review",
    "sachs",
    "slide",
    "snapshot",
    "stifel",
    "strategy",
    "takeaways",
    "that",
    "the",
    "this",
    "title",
    "unknown",
    "update",
    "updates",
    "was",
    "week",
    "weekly",
    "were",
    "with",
    "year",
}

GENERIC_TITLES = {"", "unknown title", "slide 1", "model update", "unspun"}
REVIEW_QUEUE_FILENAME = "rule_candidate_review_queue.csv"
APPROVED_CANDIDATES_FILENAME = "approved_rule_candidates.csv"
REVIEW_SUMMARY_FILENAME = "rule_review_summary.csv"
REVIEW_FIELDS = [
    "review_id",
    "review_status",
    "decision",
    "approved_action",
    "canonical_value",
    "target_industry_l1",
    "target_industry_l2",
    "review_notes",
    "reviewer",
    "reviewed_at",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build rule-correction candidate CSVs.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read diagnostics and print planned candidate files without writing output.",
    )
    parser.add_argument("--limit", type=int, default=200, help="Maximum rows per candidate file.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    data = {
        "unclassified": read_csv(DIAGNOSTICS_DIR / "unclassified.csv"),
        "ticker_without_company": read_csv(DIAGNOSTICS_DIR / "ticker_without_company.csv"),
        "ticker_aliases": read_csv(DIAGNOSTICS_DIR / "ticker_aliases.csv"),
        "company_noise": read_csv(DIAGNOSTICS_DIR / "company_noise.csv"),
        "short_title": read_csv(DIAGNOSTICS_DIR / "short_title.csv"),
        "date_out_of_year": read_csv(DIAGNOSTICS_DIR / "date_out_of_year.csv"),
    }
    outputs = build_outputs(data, limit=args.limit)

    if args.dry_run:
        print("dry-run: no files written")
        print(f"output_dir: {OUTPUT_DIR}")
        for filename, rows in outputs.items():
            print(f"{filename}: rows={len(rows):,}")
            for row in rows[:3]:
                print(f"  - {preview_row(row)}")
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for filename, rows in outputs.items():
        write_csv(OUTPUT_DIR / filename, rows)
    write_markdown(OUTPUT_DIR / "rule_candidates.md", outputs)

    print(f"wrote {OUTPUT_DIR}")
    for filename, rows in outputs.items():
        print(f"{filename}: rows={len(rows):,}")


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict]) -> None:
    fieldnames = sorted({field for row in rows for field in row})
    preferred = [
        *REVIEW_FIELDS,
        "ready_for_p2",
        "scope",
        "total",
        "pending",
        "approved",
        "rejected",
        "needs_info",
        "other",
        "approved_impact_count",
        "pending_impact_count",
        "source_priority",
        "priority",
        "candidate_set",
        "candidate_key",
        "impact_count",
        "review_target",
        "suggested_action",
        "confidence",
        "file",
        "detail_file",
        "years",
        "brokers",
        "industries",
        "tickers",
        "companies",
        "sample_topics",
        "sample_paths",
        "source_file",
        "p2_source",
    ]
    ordered = [field for field in preferred if field in fieldnames] + [
        field for field in fieldnames if field not in preferred
    ]
    if not ordered:
        ordered = preferred
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ordered, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def build_outputs(data: dict[str, list[dict]], limit: int) -> dict[str, list[dict]]:
    outputs = {
        "unclassified_keyword_candidates.csv": unclassified_keyword_candidates(
            data["unclassified"], limit
        ),
        "ticker_company_candidates.csv": ticker_company_candidates(
            data["ticker_without_company"], limit
        ),
        "company_alias_candidates.csv": company_alias_candidates(data["ticker_aliases"], limit),
        "company_noise_candidates.csv": company_noise_candidates(data["company_noise"], limit),
        "short_title_candidates.csv": short_title_candidates(data["short_title"], limit),
        "date_repair_candidates.csv": date_repair_candidates(data["date_out_of_year"], limit),
    }
    outputs["all_rule_candidates.csv"] = unified_candidates(outputs, limit)
    outputs[REVIEW_QUEUE_FILENAME] = review_queue(outputs["all_rule_candidates.csv"])
    outputs[APPROVED_CANDIDATES_FILENAME] = approved_candidates(outputs[REVIEW_QUEUE_FILENAME])
    outputs[REVIEW_SUMMARY_FILENAME] = review_summary(outputs[REVIEW_QUEUE_FILENAME])
    outputs["rule_candidates_index.csv"] = index_rows(outputs)
    return outputs


def unclassified_keyword_candidates(rows: list[dict], limit: int) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        text = best_title(row)
        tokens = tokenize(text)
        for phrase in phrases(tokens):
            buckets[phrase].append(row)

    candidates = []
    for phrase, bucket_rows in buckets.items():
        if len(bucket_rows) < 2:
            continue
        candidates.append(
            candidate_row(
                "unclassified_keyword",
                phrase,
                bucket_rows,
                "INDUSTRY_KEYWORDS / TICKER_INDUSTRY",
                "审阅该关键词是否可补行业关键词；若是公司名，则补 KNOWN_COMPANIES 或 TICKER_COMPANY_ALIASES。",
                confidence="medium" if len(bucket_rows) >= 5 else "low",
            )
        )
    return rank(candidates, limit)


def ticker_company_candidates(rows: list[dict], limit: int) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        ticker = normalize_key(row.get("ticker", ""))
        if ticker:
            buckets[ticker].append(row)

    candidates = []
    for ticker, bucket_rows in buckets.items():
        candidates.append(
            candidate_row(
                "ticker_without_company",
                ticker,
                bucket_rows,
                "KNOWN_COMPANIES / TICKER_COMPANY_ALIASES",
                "补 ticker -> 公司名映射；若 ticker 是泛词或指数符号，加入 NON_COMPANY_TICKERS。",
                confidence="high" if len(bucket_rows) >= 5 else "medium",
            )
        )
    return rank(candidates, limit)


def company_alias_candidates(rows: list[dict], limit: int) -> list[dict]:
    candidates = []
    for row in rows:
        report_count = to_int(row.get("report_count"))
        alias_count = to_int(row.get("alias_count"))
        if report_count < 2 or alias_count < 2:
            continue
        candidates.append(
            {
                "candidate_set": "company_alias",
                "candidate_key": normalize_key(row.get("ticker", "")),
                "impact_count": report_count,
                "alias_count": alias_count,
                "review_target": "COMPANY_ALIAS_CANONICAL / TICKER_COMPANY_ALIASES",
                "suggested_action": "选择 canonical 公司名，补别名归一规则；若行业分布冲突，同步检查 TICKER_INDUSTRY。",
                "confidence": "high" if report_count >= 5 or alias_count >= 3 else "medium",
                "primary_alias": row.get("primary_alias", ""),
                "aliases": row.get("aliases", ""),
                "industries": row.get("industries", ""),
                "brokers": row.get("brokers", ""),
                "years": row.get("years", ""),
                "sample_topics": row.get("sample_topics", ""),
                "sample_paths": row.get("sample_paths", ""),
            }
        )
    return rank(candidates, limit)


def company_noise_candidates(rows: list[dict], limit: int) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        company = normalize_space(row.get("company", ""))
        if not company:
            continue
        buckets[noise_signature(company)].append(row)

    candidates = []
    for signature, bucket_rows in buckets.items():
        candidates.append(
            candidate_row(
                "company_noise",
                signature,
                bucket_rows,
                "normalize_company_name / COMPANY_NOISE_PREFIXES",
                "确认该模式是标题片段还是公司名；标题片段加入清洗规则，真实公司名补 alias canonical。",
                confidence="medium" if len(bucket_rows) >= 3 else "low",
            )
        )
    return rank(candidates, limit)


def short_title_candidates(rows: list[dict], limit: int) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        topic = normalize_space(row.get("topic", ""))
        if topic.lower() in GENERIC_TITLES:
            key = topic or "blank"
        elif row.get("ticker"):
            key = f"ticker_title:{normalize_key(row.get('ticker', ''))}"
        elif row.get("company"):
            key = f"company_title:{normalize_space(row.get('company', ''))}"
        else:
            key = topic[:48] or "short_title"
        buckets[key].append(row)

    candidates = []
    for key, bucket_rows in buckets.items():
        candidates.append(
            candidate_row(
                "short_title",
                key,
                bucket_rows,
                "title parser / filename fallback",
                "若标题过短但文件名含公司或主题，优先修标题解析；若确为 ticker 标题，补公司名映射。",
                confidence="medium" if len(bucket_rows) >= 3 else "low",
            )
        )
    return rank(candidates, limit)


def date_repair_candidates(rows: list[dict], limit: int) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        source_year = row.get("year", "")
        parsed_year = (row.get("date", "") or "unknown")[:4]
        buckets[f"{source_year}->{parsed_year}"].append(row)

    candidates = []
    for key, bucket_rows in buckets.items():
        candidates.append(
            candidate_row(
                "date_out_of_year",
                key,
                bucket_rows,
                "date parser / source folder audit",
                "核查是文件夹年份错放、标题历史日期误识别，还是日期解析规则需调整。",
                confidence="medium" if len(bucket_rows) >= 3 else "low",
            )
        )
    return rank(candidates, limit)


def unified_candidates(outputs: dict[str, list[dict]], limit: int) -> list[dict]:
    rows = []
    source_file_by_set = {
        "unclassified_keyword": "unclassified_keyword_candidates.csv",
        "ticker_without_company": "ticker_company_candidates.csv",
        "company_alias": "company_alias_candidates.csv",
        "company_noise": "company_noise_candidates.csv",
        "short_title": "short_title_candidates.csv",
        "date_out_of_year": "date_repair_candidates.csv",
    }
    for filename, source_rows in outputs.items():
        if filename in {
            "all_rule_candidates.csv",
            REVIEW_QUEUE_FILENAME,
            APPROVED_CANDIDATES_FILENAME,
            REVIEW_SUMMARY_FILENAME,
            "rule_candidates_index.csv",
        }:
            continue
        for row in source_rows[: min(limit, 80)]:
            rows.append(
                {
                    "candidate_set": row.get("candidate_set", ""),
                    "candidate_key": row.get("candidate_key", ""),
                    "impact_count": row.get("impact_count", 0),
                    "review_target": row.get("review_target", ""),
                    "suggested_action": row.get("suggested_action", ""),
                    "confidence": row.get("confidence", ""),
                    "file": source_file_by_set.get(row.get("candidate_set", ""), filename),
                    "years": row.get("years", ""),
                    "brokers": row.get("brokers", ""),
                    "industries": row.get("industries", ""),
                    "sample_topics": row.get("sample_topics", ""),
                    "sample_paths": row.get("sample_paths", ""),
                }
            )
    return rank(rows, limit)


def index_rows(outputs: dict[str, list[dict]]) -> list[dict]:
    definitions = {
        "all_rule_candidates.csv": (
            "总候选队列",
            "跨诊断类型合并排序，用于下一轮分类规则修正排期。",
        ),
        REVIEW_QUEUE_FILENAME: (
            "人工审阅模板",
            "带 decision/status/notes 的可填写队列；后续规则修正只应消费人工确认行。",
        ),
        APPROVED_CANDIDATES_FILENAME: (
            "已确认规则候选",
            "只包含人工明确 approved 的行；P2 规则修正应以此文件为输入。",
        ),
        REVIEW_SUMMARY_FILENAME: (
            "审阅状态汇总",
            "按总体和候选类型统计 pending/approved/rejected/needs_info 状态。",
        ),
        "unclassified_keyword_candidates.csv": (
            "未分类关键词候选",
            "从未分类标题中抽取高频关键词/短语，辅助补行业关键词或公司映射。",
        ),
        "ticker_company_candidates.csv": (
            "ticker 缺公司名候选",
            "按 ticker 聚合缺公司名记录，辅助补 KNOWN_COMPANIES/TICKER_COMPANY_ALIASES。",
        ),
        "company_alias_candidates.csv": (
            "公司别名归一候选",
            "按同 ticker 多别名聚合，辅助补 COMPANY_ALIAS_CANONICAL。",
        ),
        "company_noise_candidates.csv": (
            "公司名噪声候选",
            "聚合疑似标题片段进入 company 字段的问题。",
        ),
        "short_title_candidates.csv": (
            "短标题修复候选",
            "聚合短标题/弱标题问题，辅助修标题解析或 fallback。",
        ),
        "date_repair_candidates.csv": (
            "日期越界修复候选",
            "聚合文件年份与解析日期不一致的问题。",
        ),
    }
    rows = []
    for priority, (filename, (label, description)) in enumerate(definitions.items(), 1):
        rows.append(
            {
                "priority": priority,
                "candidate_set": filename.replace(".csv", ""),
                "label": label,
                "impact_count": len(outputs.get(filename, [])),
                "file": filename,
                "description": description,
            }
        )
    return rows


def review_queue(rows: list[dict]) -> list[dict]:
    existing_rows = read_csv(OUTPUT_DIR / REVIEW_QUEUE_FILENAME)
    existing_by_key = {review_key(row): row for row in existing_rows if review_key(row)}
    id_counts = Counter(row.get("review_id", "") for row in existing_rows if row.get("review_id", ""))
    preserved_ids = {
        row.get("review_id", "")
        for row in existing_by_key.values()
        if row.get("review_id", "") and id_counts[row.get("review_id", "")] == 1
    }
    used_ids: set[str] = set()
    queue = []
    for idx, row in enumerate(rows, 1):
        existing = existing_by_key.get(review_key(row), {})
        review_id = assign_review_id(existing.get("review_id", ""), idx, used_ids, preserved_ids)
        used_ids.add(review_id)
        item = {
            "review_id": review_id,
            "review_status": existing.get("review_status") or "pending",
            "decision": existing.get("decision", ""),
            "approved_action": existing.get("approved_action", ""),
            "canonical_value": existing.get("canonical_value", ""),
            "target_industry_l1": existing.get("target_industry_l1", ""),
            "target_industry_l2": existing.get("target_industry_l2", ""),
            "review_notes": existing.get("review_notes", ""),
            "reviewer": existing.get("reviewer", ""),
            "reviewed_at": existing.get("reviewed_at", ""),
            "source_priority": row.get("priority", idx),
            "candidate_set": row.get("candidate_set", ""),
            "candidate_key": row.get("candidate_key", ""),
            "impact_count": row.get("impact_count", 0),
            "confidence": row.get("confidence", ""),
            "review_target": row.get("review_target", ""),
            "suggested_action": row.get("suggested_action", ""),
            "source_file": row.get("file", ""),
            "years": row.get("years", ""),
            "brokers": row.get("brokers", ""),
            "industries": row.get("industries", ""),
            "sample_topics": row.get("sample_topics", ""),
            "sample_paths": row.get("sample_paths", ""),
        }
        queue.append(item)
    return queue


def assign_review_id(existing_id: str, start_index: int, used_ids: set[str], preserved_ids: set[str]) -> str:
    if existing_id and existing_id in preserved_ids and existing_id not in used_ids:
        return existing_id

    index = max(1, start_index)
    while True:
        candidate = f"RC-{index:04d}"
        if candidate not in used_ids and candidate not in preserved_ids:
            return candidate
        index += 1


def approved_candidates(queue: list[dict]) -> list[dict]:
    rows = []
    for row in queue:
        if effective_review_status(row) != "approved":
            continue
        approved = dict(row)
        approved["ready_for_p2"] = "1"
        approved["p2_source"] = REVIEW_QUEUE_FILENAME
        rows.append(approved)
    return rows


def review_summary(queue: list[dict]) -> list[dict]:
    rows = [review_summary_row("overall", "", queue)]
    by_set: dict[str, list[dict]] = defaultdict(list)
    for row in queue:
        by_set[row.get("candidate_set", "")].append(row)
    for candidate_set, items in sorted(by_set.items()):
        rows.append(review_summary_row("candidate_set", candidate_set, items))
    return rows


def review_summary_row(scope: str, candidate_set: str, rows: list[dict]) -> dict:
    statuses = Counter(effective_review_status(row) for row in rows)
    approved_impact = sum(
        to_int(row.get("impact_count")) for row in rows if effective_review_status(row) == "approved"
    )
    pending_impact = sum(
        to_int(row.get("impact_count")) for row in rows if effective_review_status(row) == "pending"
    )
    known = {"pending", "approved", "rejected", "needs_info"}
    return {
        "scope": scope,
        "candidate_set": candidate_set,
        "total": len(rows),
        "pending": statuses.get("pending", 0),
        "approved": statuses.get("approved", 0),
        "rejected": statuses.get("rejected", 0),
        "needs_info": statuses.get("needs_info", 0),
        "other": sum(count for status, count in statuses.items() if status not in known),
        "approved_impact_count": approved_impact,
        "pending_impact_count": pending_impact,
        "source_file": REVIEW_QUEUE_FILENAME,
    }


def effective_review_status(row: dict) -> str:
    status = normalize_status(row.get("review_status", ""))
    decision = normalize_status(row.get("decision", ""))
    if status == "approved" or decision == "approved":
        return "approved"
    if status in {"pending", "rejected", "needs_info"}:
        return status
    if decision in {"pending", "rejected", "needs_info"}:
        return decision
    return status or decision or "pending"


def normalize_status(value: object) -> str:
    text = normalize_space(str(value or "")).lower().replace("-", "_").replace(" ", "_")
    if text in {"approve", "approved"}:
        return "approved"
    if text in {"reject", "rejected"}:
        return "rejected"
    if text in {"needs_info", "need_info", "needs_more_info", "more_info"}:
        return "needs_info"
    if text in {"", "pending", "todo"}:
        return "pending"
    return text


def review_key(row: dict) -> str:
    candidate_set = normalize_space(row.get("candidate_set", ""))
    candidate_key = normalize_space(row.get("candidate_key", ""))
    if not candidate_set or not candidate_key:
        return ""
    return f"{candidate_set}\t{candidate_key}"


def candidate_row(
    candidate_set: str,
    key: str,
    rows: list[dict],
    review_target: str,
    suggested_action: str,
    confidence: str,
) -> dict:
    return {
        "candidate_set": candidate_set,
        "candidate_key": key,
        "impact_count": len(rows),
        "review_target": review_target,
        "suggested_action": suggested_action,
        "confidence": confidence,
        "years": summarize_counter(row.get("year", "") for row in rows),
        "brokers": summarize_counter((row.get("broker", "") for row in rows), limit=8),
        "industries": summarize_counter(
            f"{row.get('industry_l1', '')}/{row.get('industry_l2', '')}".strip("/")
            for row in rows
            if row.get("industry_l1") or row.get("industry_l2")
        ),
        "tickers": summarize_counter((row.get("ticker", "") for row in rows), limit=8),
        "companies": summarize_counter((row.get("company", "") for row in rows), limit=8),
        "sample_topics": sample_values(rows, "topic"),
        "sample_paths": sample_values(rows, "path"),
    }


def rank(rows: list[dict], limit: int) -> list[dict]:
    ordered = sorted(
        rows,
        key=lambda row: (
            -to_int(row.get("impact_count")),
            -to_int(row.get("alias_count")),
            str(row.get("candidate_set", "")),
            str(row.get("candidate_key", "")),
        ),
    )[:limit]
    for idx, row in enumerate(ordered, 1):
        row["priority"] = idx
    return ordered


def best_title(row: dict) -> str:
    topic = normalize_space(row.get("topic", ""))
    if topic.lower() not in GENERIC_TITLES:
        return topic
    filename = Path(row.get("filename", "")).stem
    if re.search(r"\bunknown title\b|\bslide 1\b", filename, re.I):
        return ""
    filename = re.sub(r"^\d{4}[-_]\d{2}[-_]\d{2}[-_ ]*", "", filename)
    filename = re.sub(r"^\d{8}[-_ ]*", "", filename)
    filename = re.sub(r"[-_ ]?(BMO|Barclays|Goldman Sachs|JPMorgan|Morgan Stanley|UBS|Jefferies)[-_ ]", " ", filename, flags=re.I)
    return normalize_space(filename)


def tokenize(text: str) -> list[str]:
    raw_tokens = re.findall(r"[A-Za-z][A-Za-z0-9&+.-]{2,}|[\u4e00-\u9fff]{2,}", text)
    tokens = []
    for token in raw_tokens:
        token = token.strip("._- ").lower()
        token = token.removesuffix(".pdf")
        if not token:
            continue
        if token in STOP_TERMS:
            continue
        if re.fullmatch(r"\d+", token) or re.fullmatch(r"20\d{2}[a-z]?", token):
            continue
        if re.fullmatch(r"\d+q\d+|\d+h\d+|q\d+|h\d+", token):
            continue
        if len(token) < 3 and not re.fullmatch(r"[\u4e00-\u9fff]{2,}", token):
            continue
        tokens.append(token)
    return tokens[:14]


def phrases(tokens: list[str]) -> set[str]:
    result = set(tokens)
    for size in (2, 3):
        for index in range(0, max(0, len(tokens) - size + 1)):
            phrase_tokens = tokens[index : index + size]
            if any(token in STOP_TERMS for token in phrase_tokens):
                continue
            result.add(" ".join(phrase_tokens))
    return result


def noise_signature(company: str) -> str:
    text = normalize_space(company)
    if re.match(r"^[A-Z]{1,8}_", text):
        return "ticker_prefix:" + text.split("_", 1)[0]
    if len(text) > 42:
        return "long_company_field"
    if re.search(r"\b(is|are|and|or|with|from|for)\b", text, re.I):
        return "english_sentence_fragment"
    if any(mark in text for mark in ("：", "；", "，", "、")):
        return "chinese_sentence_fragment"
    return text[:64]


def normalize_key(value: str) -> str:
    return normalize_space(value).upper()


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def summarize_counter(values, limit: int = 6) -> str:
    counter = Counter(value for value in values if value)
    return " | ".join(f"{value}({count})" for value, count in counter.most_common(limit))


def sample_values(rows: list[dict], field: str, limit: int = 5) -> str:
    values = []
    seen = set()
    for row in rows:
        value = normalize_space(row.get(field, ""))
        if not value or value in seen:
            continue
        seen.add(value)
        values.append(value)
        if len(values) >= limit:
            break
    return " || ".join(values)


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def preview_row(row: dict) -> str:
    key = row.get("candidate_key") or row.get("label") or row.get("candidate_set")
    count = row.get("impact_count")
    return f"{key} ({count})"


def write_markdown(path: Path, outputs: dict[str, list[dict]]) -> None:
    generated_at = datetime.now().isoformat(timespec="seconds")
    lines = [
        "# 分类规则候选清单",
        "",
        f"- 生成时间: {generated_at}",
        f"- 输出目录: {OUTPUT_DIR}",
        "- 数据源: output/diagnostics/*.csv",
        "- 约束: 不修改 PDF、不修改正式 JSONL、不写 RAG DB",
        "",
        "## 文件",
        "",
        "| 文件 | 行数 | 用途 |",
        "|---|---:|---|",
    ]
    descriptions = {row["file"]: row["description"] for row in index_rows(outputs)}
    for filename, rows in outputs.items():
        if filename == "rule_candidates_index.csv":
            continue
        lines.append(f"| {filename} | {len(rows):,} | {descriptions.get(filename, '')} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
