#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build review evidence files for P2 rule-candidate decisions.

This is a derived-artifact workflow. It reads the current rule-candidate review
queue and source candidate CSVs, then writes evidence summaries under
output/review_evidence/. It does not approve candidates, edit rules, touch PDFs,
rewrite formal JSONL, or modify the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from datetime import datetime
from itertools import zip_longest
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
RULE_CANDIDATES_DIR = OUTPUT_DIR / "rule_candidates"
REVIEW_QUEUE = RULE_CANDIDATES_DIR / "rule_candidate_review_queue.csv"
EVIDENCE_DIR = OUTPUT_DIR / "review_evidence"

SUMMARY_CSV = EVIDENCE_DIR / "review_evidence_summary.csv"
SAMPLES_CSV = EVIDENCE_DIR / "review_evidence_samples.csv"
PREFILL_CSV = EVIDENCE_DIR / "review_prefill_hints.csv"
FAST_LANE_CSV = EVIDENCE_DIR / "review_fast_lane.csv"
FAST_LANE_DRAFT_CSV = EVIDENCE_DIR / "fast_lane_decisions_draft.csv"
INDEX_CSV = EVIDENCE_DIR / "review_evidence_index.csv"
READINESS_JSON = EVIDENCE_DIR / "review_evidence_readiness.json"
GUIDE_MD = EVIDENCE_DIR / "review_evidence_guide.md"
FAST_LANE_MD = EVIDENCE_DIR / "review_fast_lane.md"
FAST_LANE_DRAFT_MD = EVIDENCE_DIR / "fast_lane_decisions_draft.md"

SOURCE_FILES = [
    "company_alias_candidates.csv",
    "ticker_company_candidates.csv",
    "unclassified_keyword_candidates.csv",
    "company_noise_candidates.csv",
    "short_title_candidates.csv",
    "date_repair_candidates.csv",
]

SUMMARY_FIELDS = [
    "review_id",
    "review_priority",
    "candidate_set",
    "candidate_key",
    "impact_count",
    "confidence",
    "evidence_count",
    "sample_paths_missing",
    "suggested_approved_action",
    "suggested_canonical_value",
    "suggestion_basis",
    "risk_flags",
    "aliases",
    "primary_alias",
    "companies",
    "tickers",
    "years",
    "brokers",
    "industries",
    "review_target",
    "suggested_action",
    "source_file",
]

SAMPLE_FIELDS = [
    "review_id",
    "sample_rank",
    "candidate_set",
    "candidate_key",
    "topic",
    "path",
    "filename",
    "source_exists",
]

PREFILL_FIELDS = [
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
    "candidate_set",
    "candidate_key",
    "confidence",
    "impact_count",
    "suggestion_basis",
    "risk_flags",
]

FAST_LANE_FIELDS = [
    "fast_lane_rank",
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
    "candidate_set",
    "candidate_key",
    "confidence",
    "impact_count",
    "review_priority",
    "suggestion_basis",
    "risk_flags",
    "evidence_count",
    "years",
    "brokers",
    "industries",
    "aliases",
    "source_file",
]

FAST_LANE_DRAFT_FIELDS = [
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
    "candidate_set",
    "candidate_key",
    "confidence",
    "impact_count",
    "fast_lane_rank",
    "draft_status",
    "confirmation_required",
    "suggestion_basis",
    "risk_flags",
    "evidence_count",
    "years",
    "brokers",
    "industries",
    "aliases",
    "sample_file",
    "source_file",
]

INDEX_FIELDS = ["priority", "file", "rows", "description"]

COMPANY_BREAKERS = {
    "above",
    "acquisition",
    "ahead",
    "after",
    "around",
    "below",
    "buy",
    "call",
    "capex",
    "capital",
    "conference",
    "connecting",
    "coverage",
    "data",
    "day",
    "dots",
    "due",
    "early",
    "earnings",
    "first",
    "follow",
    "for",
    "guidance",
    "in-line",
    "inline",
    "investor",
    "just",
    "look",
    "maintained",
    "model",
    "new",
    "negative",
    "post",
    "preview",
    "q1",
    "q2",
    "q3",
    "q4",
    "quick",
    "raise",
    "rating",
    "reads",
    "remain",
    "results",
    "resuming",
    "review",
    "risk",
    "signs",
    "soft",
    "still",
    "take",
    "the",
    "thoughts",
    "to",
    "transition",
    "update",
    "waiting",
    "with",
}

GENERIC_KEYWORDS = {
    "asia",
    "blocks",
    "china",
    "daily",
    "global",
    "market",
    "markets",
    "preview",
    "quick",
    "report",
    "research",
    "strategy",
    "take",
    "top",
    "update",
    "weekly",
}

COMPANY_SUFFIXES = {
    "ab",
    "ag",
    "co",
    "co.",
    "corp",
    "corporation",
    "inc",
    "inc.",
    "limited",
    "ltd",
    "ltd.",
    "plc",
    "sa",
    "se",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build review evidence CSVs for rule-candidate review.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned outputs without writing files.")
    parser.add_argument("--queue", type=Path, default=REVIEW_QUEUE, help="Review queue CSV to consume.")
    parser.add_argument("--output-dir", type=Path, default=EVIDENCE_DIR, help="Evidence output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    queue_rows = read_csv(args.queue)
    source_rows = load_source_rows()
    summary_rows: list[dict] = []
    sample_rows: list[dict] = []

    for row in queue_rows:
        source = source_rows.get(candidate_key(row), {})
        samples = sample_evidence(row)
        summary = evidence_summary(row, source, samples)
        summary_rows.append(summary)
        sample_rows.extend(sample_rows_for(summary, samples))

    prefill_rows = prefill_hints(summary_rows)
    fast_lane_rows = fast_lane(prefill_rows, summary_rows)
    fast_lane_draft_rows = fast_lane_decision_draft(fast_lane_rows)
    index_rows = build_index(summary_rows, sample_rows, prefill_rows, fast_lane_rows, fast_lane_draft_rows)
    readiness = build_readiness(
        args.output_dir,
        queue_rows,
        summary_rows,
        sample_rows,
        prefill_rows,
        fast_lane_rows,
        fast_lane_draft_rows,
    )

    if args.dry_run:
        print("dry-run: no files written")
        print(f"queue: {args.queue}")
        print(f"output_dir: {args.output_dir}")
        print(
            "evidence="
            f"queue={len(queue_rows):,} "
            f"summary={len(summary_rows):,} "
            f"samples={len(sample_rows):,} "
            f"prefill_hints={len(prefill_rows):,} "
            f"fast_lane={len(fast_lane_rows):,} "
            f"fast_lane_draft={len(fast_lane_draft_rows):,}"
        )
        for row in summary_rows[:5]:
            print(
                "  - "
                f"{row['review_id']} {row['candidate_set']} {row['candidate_key']} "
                f"hint={row['suggested_canonical_value'] or row['suggested_approved_action'] or '-'} "
                f"risk={row['risk_flags'] or '-'}"
            )
        return

    args.output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.output_dir / SUMMARY_CSV.name, summary_rows, SUMMARY_FIELDS)
    write_csv(args.output_dir / SAMPLES_CSV.name, sample_rows, SAMPLE_FIELDS)
    write_csv(args.output_dir / PREFILL_CSV.name, prefill_rows, PREFILL_FIELDS)
    write_csv(args.output_dir / FAST_LANE_CSV.name, fast_lane_rows, FAST_LANE_FIELDS)
    write_csv(args.output_dir / FAST_LANE_DRAFT_CSV.name, fast_lane_draft_rows, FAST_LANE_DRAFT_FIELDS)
    write_csv(args.output_dir / INDEX_CSV.name, index_rows, INDEX_FIELDS)
    write_json(args.output_dir / READINESS_JSON.name, readiness)
    write_guide(args.output_dir / GUIDE_MD.name, readiness, index_rows)
    write_fast_lane_markdown(args.output_dir / FAST_LANE_MD.name, readiness, fast_lane_rows)
    write_fast_lane_draft_markdown(args.output_dir / FAST_LANE_DRAFT_MD.name, readiness, fast_lane_draft_rows)

    print(f"wrote {args.output_dir}")
    print(
        "evidence="
        f"queue={len(queue_rows):,} "
        f"summary={len(summary_rows):,} "
        f"samples={len(sample_rows):,} "
        f"prefill_hints={len(prefill_rows):,} "
        f"fast_lane={len(fast_lane_rows):,} "
        f"fast_lane_draft={len(fast_lane_draft_rows):,}"
    )


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_source_rows() -> dict[tuple[str, str], dict]:
    rows: dict[tuple[str, str], dict] = {}
    for filename in SOURCE_FILES:
        for row in read_csv(RULE_CANDIDATES_DIR / filename):
            row = dict(row)
            row["source_candidate_file"] = filename
            key = candidate_key(row)
            if key:
                rows[key] = row
    return rows


def evidence_summary(row: dict, source: dict, samples: list[dict]) -> dict:
    merged = {**source, **row}
    candidate_set = clean(row.get("candidate_set"))
    suggested_action, canonical_value, basis = review_hint(merged, samples)
    missing_paths = sum(1 for sample in samples if sample["path"] and not sample["source_exists"])
    risks = risk_flags(merged, samples, canonical_value, missing_paths)
    return {
        "review_id": clean(row.get("review_id")),
        "review_priority": clean(row.get("source_priority") or row.get("priority")),
        "candidate_set": candidate_set,
        "candidate_key": clean(row.get("candidate_key")),
        "impact_count": clean(row.get("impact_count")),
        "confidence": clean(row.get("confidence")),
        "evidence_count": len(samples),
        "sample_paths_missing": missing_paths,
        "suggested_approved_action": suggested_action,
        "suggested_canonical_value": canonical_value,
        "suggestion_basis": basis,
        "risk_flags": " | ".join(risks),
        "aliases": clean(source.get("aliases")),
        "primary_alias": clean(source.get("primary_alias")),
        "companies": clean(source.get("companies")),
        "tickers": clean(source.get("tickers")),
        "years": clean(merged.get("years")),
        "brokers": clean(merged.get("brokers")),
        "industries": clean(merged.get("industries")),
        "review_target": clean(row.get("review_target")),
        "suggested_action": clean(row.get("suggested_action")),
        "source_file": clean(row.get("source_file") or source.get("source_candidate_file")),
    }


def sample_evidence(row: dict) -> list[dict]:
    topics = split_multi(row.get("sample_topics"))
    paths = split_multi(row.get("sample_paths"))
    samples = []
    for idx, (topic, path_text) in enumerate(zip_longest(topics, paths, fillvalue=""), 1):
        path = Path(path_text) if path_text else None
        samples.append(
            {
                "sample_rank": idx,
                "topic": topic,
                "path": path_text,
                "filename": path.name if path else "",
                "source_exists": bool(path and path.exists()),
            }
        )
    return samples


def sample_rows_for(summary: dict, samples: list[dict]) -> list[dict]:
    rows = []
    for sample in samples:
        rows.append(
            {
                "review_id": summary["review_id"],
                "sample_rank": sample["sample_rank"],
                "candidate_set": summary["candidate_set"],
                "candidate_key": summary["candidate_key"],
                "topic": sample["topic"],
                "path": sample["path"],
                "filename": sample["filename"],
                "source_exists": "1" if sample["source_exists"] else "0",
            }
        )
    return rows


def review_hint(row: dict, samples: list[dict]) -> tuple[str, str, str]:
    candidate_set = clean(row.get("candidate_set"))
    if candidate_set == "company_alias":
        canonical = clean(row.get("primary_alias")) or first_count_item(row.get("aliases"))
        return ("alias_canonical", canonical, "primary_alias" if canonical else "")
    if candidate_set == "ticker_without_company":
        canonical = infer_company_from_samples(samples)
        if canonical:
            return ("ticker_company_alias", canonical, "repeated_leading_company_phrase")
        return ("", "", "")
    if candidate_set == "short_title":
        key = clean(row.get("candidate_key"))
        if key.startswith("ticker_title:"):
            return ("ticker_company_alias", key.split(":", 1)[1], "ticker_title_key")
        if key.startswith("company_title:"):
            return ("filename_fallback", key.split(":", 1)[1], "company_title_key")
        return ("filename_fallback", "", "short_title_group")
    if candidate_set == "company_noise":
        return ("normalize_company_name", "", "company_noise_signature")
    if candidate_set == "date_out_of_year":
        return ("source_folder_audit", "", "year_mismatch_group")
    return ("", "", "")


def prefill_hints(summary_rows: list[dict]) -> list[dict]:
    rows = []
    for row in summary_rows:
        candidate_set = row["candidate_set"]
        action = row["suggested_approved_action"]
        canonical = row["suggested_canonical_value"]
        flags = set(split_multi(row.get("risk_flags")))
        if candidate_set not in {"company_alias", "ticker_without_company"}:
            continue
        if not action or not canonical:
            continue
        if "suspicious_ticker_key" in flags or "sample_path_missing" in flags:
            continue
        if candidate_set == "ticker_without_company" and flags:
            continue
        rows.append(
            {
                "review_id": row["review_id"],
                "review_status": "pending",
                "decision": "",
                "approved_action": action,
                "canonical_value": canonical,
                "target_industry_l1": "",
                "target_industry_l2": "",
                "review_notes": "prefill hint only; verify samples before marking approved",
                "reviewer": "",
                "reviewed_at": "",
                "candidate_set": candidate_set,
                "candidate_key": row["candidate_key"],
                "confidence": row["confidence"],
                "impact_count": row["impact_count"],
                "suggestion_basis": row["suggestion_basis"],
                "risk_flags": row["risk_flags"],
            }
        )
    return rows


def fast_lane(prefill_rows: list[dict], summary_rows: list[dict]) -> list[dict]:
    summary_by_id = {row["review_id"]: row for row in summary_rows}
    rows = []
    for prefill in prefill_rows:
        summary = summary_by_id.get(prefill["review_id"], {})
        if prefill.get("risk_flags"):
            continue
        if prefill.get("confidence") != "high":
            continue
        if not prefill.get("approved_action") or not prefill.get("canonical_value"):
            continue
        rows.append(
            {
                "review_id": prefill.get("review_id", ""),
                "review_status": "pending",
                "decision": "",
                "approved_action": prefill.get("approved_action", ""),
                "canonical_value": prefill.get("canonical_value", ""),
                "target_industry_l1": "",
                "target_industry_l2": "",
                "review_notes": "fast lane hint only; verify samples before marking approved",
                "reviewer": "",
                "reviewed_at": "",
                "candidate_set": prefill.get("candidate_set", ""),
                "candidate_key": prefill.get("candidate_key", ""),
                "confidence": prefill.get("confidence", ""),
                "impact_count": prefill.get("impact_count", ""),
                "review_priority": summary.get("review_priority", ""),
                "suggestion_basis": prefill.get("suggestion_basis", ""),
                "risk_flags": prefill.get("risk_flags", ""),
                "evidence_count": summary.get("evidence_count", ""),
                "years": summary.get("years", ""),
                "brokers": summary.get("brokers", ""),
                "industries": summary.get("industries", ""),
                "aliases": summary.get("aliases", ""),
                "source_file": summary.get("source_file", ""),
            }
        )
    rows.sort(key=lambda row: (to_int(row.get("review_priority")) or 999_999, -to_int(row.get("impact_count"))))
    for rank, row in enumerate(rows, 1):
        row["fast_lane_rank"] = rank
    return rows


def fast_lane_decision_draft(fast_lane_rows: list[dict]) -> list[dict]:
    rows = []
    for row in fast_lane_rows:
        rows.append(
            {
                "review_id": row.get("review_id", ""),
                "review_status": "pending",
                "decision": "",
                "approved_action": row.get("approved_action", ""),
                "canonical_value": row.get("canonical_value", ""),
                "target_industry_l1": "",
                "target_industry_l2": "",
                "review_notes": "fast lane draft only; verify samples, then set review_status=approved if accepted",
                "reviewer": "",
                "reviewed_at": "",
                "candidate_set": row.get("candidate_set", ""),
                "candidate_key": row.get("candidate_key", ""),
                "confidence": row.get("confidence", ""),
                "impact_count": row.get("impact_count", ""),
                "fast_lane_rank": row.get("fast_lane_rank", ""),
                "draft_status": "needs_human_confirmation",
                "confirmation_required": "set review_status=approved manually after checking evidence",
                "suggestion_basis": row.get("suggestion_basis", ""),
                "risk_flags": row.get("risk_flags", ""),
                "evidence_count": row.get("evidence_count", ""),
                "years": row.get("years", ""),
                "brokers": row.get("brokers", ""),
                "industries": row.get("industries", ""),
                "aliases": row.get("aliases", ""),
                "sample_file": SAMPLES_CSV.name,
                "source_file": row.get("source_file", ""),
            }
        )
    return rows


def risk_flags(row: dict, samples: list[dict], canonical_value: str, missing_paths: int) -> list[str]:
    flags = []
    candidate_set = clean(row.get("candidate_set"))
    if not samples:
        flags.append("missing_samples")
    if missing_paths:
        flags.append("sample_path_missing")
    if clean(row.get("confidence")).lower() == "low":
        flags.append("low_confidence")
    if mixed_summary(row.get("industries")):
        flags.append("mixed_industry")
    if candidate_set == "company_alias" and not canonical_value:
        flags.append("missing_primary_alias")
    if candidate_set == "ticker_without_company" and not canonical_value:
        flags.append("no_canonical_hint")
    if candidate_set == "company_alias" and suspicious_ticker_key(row.get("candidate_key")):
        flags.append("suspicious_ticker_key")
    if candidate_set == "unclassified_keyword" and generic_keyword(row.get("candidate_key")):
        flags.append("generic_keyword")
    return flags


def build_index(
    summary_rows: list[dict],
    sample_rows: list[dict],
    prefill_rows: list[dict],
    fast_lane_rows: list[dict],
    fast_lane_draft_rows: list[dict],
) -> list[dict]:
    return [
        {
            "priority": 1,
            "file": SUMMARY_CSV.name,
            "rows": len(summary_rows),
            "description": "每个 review_id 一行，含 canonical/action 建议、风险标记和来源摘要。",
        },
        {
            "priority": 2,
            "file": SAMPLES_CSV.name,
            "rows": len(sample_rows),
            "description": "把 sample_topics/sample_paths 展开成逐样本明细，便于筛选和抽查。",
        },
        {
            "priority": 3,
            "file": PREFILL_CSV.name,
            "rows": len(prefill_rows),
            "description": "可复制参考的预填字段；review_status 保持 pending，不代表批准。",
        },
        {
            "priority": 4,
            "file": FAST_LANE_CSV.name,
            "rows": len(fast_lane_rows),
            "description": "高置信、无风险标记、可优先人工审阅的预填候选。",
        },
        {
            "priority": 5,
            "file": FAST_LANE_DRAFT_CSV.name,
            "rows": len(fast_lane_draft_rows),
            "description": "可作为 decisions CSV 起点的 fast lane 草稿；默认 pending，仍需人工确认。",
        },
        {
            "priority": 6,
            "file": FAST_LANE_DRAFT_MD.name,
            "rows": 1,
            "description": "fast lane decisions 草稿的安全使用说明。",
        },
        {
            "priority": 7,
            "file": READINESS_JSON.name,
            "rows": 1,
            "description": "机器可读 readiness 和输出文件路径。",
        },
        {
            "priority": 8,
            "file": GUIDE_MD.name,
            "rows": 1,
            "description": "人工审阅 evidence 包使用说明。",
        },
        {
            "priority": 9,
            "file": FAST_LANE_MD.name,
            "rows": 1,
            "description": "fast lane 审阅说明和 Top 样本。",
        },
    ]


def build_readiness(
    output_dir: Path,
    queue_rows: list[dict],
    summary_rows: list[dict],
    sample_rows: list[dict],
    prefill_rows: list[dict],
    fast_lane_rows: list[dict],
    fast_lane_draft_rows: list[dict],
) -> dict:
    relative_output_dir = output_dir.relative_to(OUTPUT_DIR).as_posix()
    risk_counter = Counter()
    set_counter = Counter(row["candidate_set"] for row in summary_rows)
    for row in summary_rows:
        for flag in split_multi(row.get("risk_flags")):
            risk_counter[flag] += 1
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "queue_rows": len(queue_rows),
        "summary_rows": len(summary_rows),
        "sample_rows": len(sample_rows),
        "prefill_hint_rows": len(prefill_rows),
        "fast_lane_rows": len(fast_lane_rows),
        "fast_lane_draft_rows": len(fast_lane_draft_rows),
        "candidate_sets": dict(sorted(set_counter.items())),
        "risk_flags": dict(sorted(risk_counter.items())),
        "output_dir": relative_output_dir,
        "summary_file": f"{relative_output_dir}/{SUMMARY_CSV.name}",
        "samples_file": f"{relative_output_dir}/{SAMPLES_CSV.name}",
        "prefill_file": f"{relative_output_dir}/{PREFILL_CSV.name}",
        "fast_lane_file": f"{relative_output_dir}/{FAST_LANE_CSV.name}",
        "fast_lane_md": f"{relative_output_dir}/{FAST_LANE_MD.name}",
        "fast_lane_decisions_draft_file": f"{relative_output_dir}/{FAST_LANE_DRAFT_CSV.name}",
        "fast_lane_decisions_draft_md": f"{relative_output_dir}/{FAST_LANE_DRAFT_MD.name}",
        "index_file": f"{relative_output_dir}/{INDEX_CSV.name}",
        "guide_file": f"{relative_output_dir}/{GUIDE_MD.name}",
        "readiness_file": f"{relative_output_dir}/{READINESS_JSON.name}",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "config.py",
            "classify_reports.py",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def write_guide(path: Path, readiness: dict, index_rows: list[dict]) -> None:
    lines = [
        "# Review Evidence Pack",
        "",
        f"- 生成时间: {readiness['generated_at']}",
        f"- 审阅队列: {readiness['queue_rows']:,}",
        f"- evidence summary: {readiness['summary_rows']:,}",
        f"- sample rows: {readiness['sample_rows']:,}",
        f"- prefill hints: {readiness['prefill_hint_rows']:,}",
        f"- fast lane: {readiness['fast_lane_rows']:,}",
        f"- fast lane decisions draft: {readiness['fast_lane_draft_rows']:,}",
        "",
        "## 用法",
        "",
        "1. 先看 `review_evidence_summary.csv`，按 `risk_flags` 和 `suggested_canonical_value` 判断是否能快速审。",
        "2. 对 company alias / ticker 缺公司名，`review_prefill_hints.csv` 只提供待核对的预填字段；它不会把任何行标记为 approved。",
        "3. `review_fast_lane.csv` 是高置信、无风险标记的优先审阅队列；它仍然不会自动批准。",
        "4. `fast_lane_decisions_draft.csv` 可作为 decisions CSV 起点；默认 `review_status=pending`，只预填 action/canonical。",
        "5. 需要抽样时打开 `review_evidence_samples.csv`，逐条查看 topic/path 是否支持该决策。",
        "6. 真正进入 P2 前，仍然必须由人工在 decisions CSV 或 review queue 中明确 `review_status=approved`。",
        "",
        "## 文件",
        "",
        "| 文件 | 行数 | 说明 |",
        "|---|---:|---|",
    ]
    for row in index_rows:
        lines.append(f"| {row['file']} | {row['rows']} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_fast_lane_markdown(path: Path, readiness: dict, fast_lane_rows: list[dict]) -> None:
    lines = [
        "# Review Fast Lane",
        "",
        f"- 生成时间: {readiness['generated_at']}",
        f"- fast lane rows: {len(fast_lane_rows):,}",
        "",
        "这些行满足：`confidence=high`、`risk_flags` 为空、存在 `approved_action` 与 `canonical_value`。",
        "它们适合优先人工审阅，但仍然不代表 approved。",
        f"如需批量审阅起点，先复制/编辑 `{FAST_LANE_DRAFT_CSV.name}`，确认后再改 `review_status=approved`。",
        "",
        "| Rank | Review ID | Type | Key | Canonical | Impact | Industry |",
        "|---:|---|---|---|---|---:|---|",
    ]
    for row in fast_lane_rows[:80]:
        lines.append(
            "| "
            f"{row['fast_lane_rank']} | "
            f"{row['review_id']} | "
            f"{row['candidate_set']} | "
            f"{row['candidate_key']} | "
            f"{row['canonical_value']} | "
            f"{row['impact_count']} | "
            f"{row['industries']} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_fast_lane_draft_markdown(path: Path, readiness: dict, draft_rows: list[dict]) -> None:
    lines = [
        "# Fast Lane Decisions Draft",
        "",
        f"- 生成时间: {readiness['generated_at']}",
        f"- draft rows: {len(draft_rows):,}",
        f"- source fast lane rows: {readiness['fast_lane_rows']:,}",
        "",
        "这个 CSV 是人工审阅起点，不是 approved 结果。",
        "每行默认 `review_status=pending`，只预填 `approved_action` 和 `canonical_value`。",
        "",
        "## Safe Workflow",
        "",
        "```bash",
        "python3 import_review_decisions.py --decisions output/review_evidence/fast_lane_decisions_draft.csv",
        "python3 import_review_decisions.py --decisions output/review_evidence/fast_lane_decisions_draft.csv --write-plan",
        "# 人工确认并把接受的行改成 review_status=approved 后，再考虑 --apply",
        "```",
        "",
        "## Top Draft Rows",
        "",
        "| Rank | Review ID | Type | Key | Canonical | Impact | Status |",
        "|---:|---|---|---|---|---:|---|",
    ]
    for row in draft_rows[:80]:
        lines.append(
            "| "
            f"{row['fast_lane_rank']} | "
            f"{row['review_id']} | "
            f"{row['candidate_set']} | "
            f"{row['candidate_key']} | "
            f"{row['canonical_value']} | "
            f"{row['impact_count']} | "
            f"{row['review_status']} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def infer_company_from_samples(samples: list[dict]) -> str:
    counter: Counter[str] = Counter()
    display_by_key: dict[str, str] = {}
    for sample in samples:
        for text in (sample.get("topic", ""), sample.get("filename", "")):
            phrase = leading_company_phrase(text)
            if not phrase or not valid_company_hint(phrase):
                continue
            key = normalize_company_key(phrase)
            if not key:
                continue
            counter[key] += 1
            display_by_key.setdefault(key, phrase)
    if not counter:
        return ""
    key, count = counter.most_common(1)[0]
    if count < 2:
        return ""
    return display_by_key.get(key, "")


def leading_company_phrase(text: str) -> str:
    text = re.sub(r"\.[Pp][Dd][Ff]$", "", clean(text))
    text = re.sub(r"[_:/,;，；：()（）\\[\\]{}]+", " ", text)
    text = re.sub(r"\b\d{4,8}\b", " ", text)
    tokens = re.findall(r"[A-Za-z][A-Za-z.'&-]*|\d+[A-Za-z]*", text)
    parts = []
    for token in tokens:
        simple = token.strip(".-_'")
        lower = simple.lower()
        if not simple:
            continue
        if lower in COMPANY_BREAKERS or re.search(r"\d", simple):
            break
        if len(parts) >= 4:
            break
        if lower in COMPANY_SUFFIXES and parts:
            parts.append(simple)
            break
        if is_name_token(simple) or (parts and lower in COMPANY_SUFFIXES):
            parts.append(simple)
            continue
        break
    while parts and parts[-1].lower() in COMPANY_BREAKERS:
        parts.pop()
    if not parts:
        return ""
    return " ".join(parts)


def valid_company_hint(value: str) -> bool:
    parts = [part.strip(".,;:-_") for part in clean(value).split() if part.strip(".,;:-_")]
    if len(parts) < 2:
        return False
    if len("".join(parts)) < 5:
        return False
    if len(parts[-1]) == 1:
        return False
    lowered = [part.lower() for part in parts]
    if any(part in COMPANY_BREAKERS for part in lowered):
        return False
    if lowered[-1] in {"a", "an", "and", "for", "from", "in", "of", "on", "the", "to", "with"}:
        return False
    return True


def is_name_token(token: str) -> bool:
    if token.isupper() and len(token) > 1:
        return True
    if token[0].isupper() and token.lower() not in COMPANY_BREAKERS:
        return True
    return bool(re.search(r"[a-z][A-Z]", token))


def normalize_company_key(value: str) -> str:
    parts = [part for part in clean(value).split() if part]
    while parts and parts[-1].lower() in COMPANY_SUFFIXES:
        parts.pop()
    return " ".join(part.lower().strip(".,") for part in parts)


def mixed_summary(value: object) -> bool:
    items = parse_count_summary(value)
    if len(items) < 2:
        return False
    total = sum(count for _, count in items)
    if not total:
        return False
    return items[1][1] >= 2 and (items[1][1] / total) >= 0.1


def parse_count_summary(value: object) -> list[tuple[str, int]]:
    items = []
    for part in split_multi(value):
        match = re.match(r"^(.*)\((\d+)\)$", part)
        if not match:
            continue
        items.append((match.group(1).strip(), int(match.group(2))))
    return items


def first_count_item(value: object) -> str:
    items = parse_count_summary(value)
    return items[0][0] if items else ""


def generic_keyword(value: object) -> bool:
    text = clean(value).lower()
    return len(text) <= 4 or text in GENERIC_KEYWORDS


def suspicious_ticker_key(value: object) -> bool:
    text = clean(value).upper()
    return bool(re.fullmatch(r"20\d{2}", text))


def candidate_key(row: dict) -> tuple[str, str]:
    candidate_set = clean(row.get("candidate_set"))
    key = clean(row.get("candidate_key"))
    return (candidate_set, key) if candidate_set and key else ("", "")


def split_multi(value: object) -> list[str]:
    text = clean(value)
    if not text:
        return []
    return [part.strip() for part in text.split(" || ") if part.strip()]


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
