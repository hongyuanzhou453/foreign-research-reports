#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a dry-run handoff plan for P2 classification-rule updates.

This script consumes only human-approved rows from
output/rule_candidates/approved_rule_candidates.csv and writes derived planning
artifacts under output/p2_rule_plan/. It does not edit config.py,
classify_reports.py, formal JSONL metadata, PDFs, or the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
RULE_CANDIDATES_DIR = OUTPUT_DIR / "rule_candidates"
APPROVED_CANDIDATES = RULE_CANDIDATES_DIR / "approved_rule_candidates.csv"
REVIEW_SUMMARY = RULE_CANDIDATES_DIR / "rule_review_summary.csv"
PLAN_DIR = OUTPUT_DIR / "p2_rule_plan"

READINESS_FILENAME = "p2_readiness.json"
ACTIONS_FILENAME = "approved_rule_actions.csv"
INDEX_FILENAME = "p2_rule_plan_index.csv"
PLAN_MARKDOWN_FILENAME = "p2_rule_plan.md"

ACTION_TARGETS = {
    "unclassified_keyword": {
        "target_file": "config.py",
        "target_symbol": "INDUSTRY_KEYWORDS / TICKER_INDUSTRY / KNOWN_COMPANIES",
        "required_fields": ("approved_action",),
    },
    "ticker_without_company": {
        "target_file": "config.py",
        "target_symbol": "KNOWN_COMPANIES / TICKER_COMPANY_ALIASES / NON_COMPANY_TICKERS",
        "required_fields": ("approved_action", "canonical_value"),
    },
    "company_alias": {
        "target_file": "config.py",
        "target_symbol": "COMPANY_ALIAS_CANONICAL / TICKER_COMPANY_ALIASES",
        "required_fields": ("approved_action", "canonical_value"),
    },
    "company_noise": {
        "target_file": "classify_reports.py",
        "target_symbol": "normalize_company_name / COMPANY_NOISE_PREFIXES",
        "required_fields": ("approved_action",),
    },
    "short_title": {
        "target_file": "classify_reports.py",
        "target_symbol": "parse_report_filename / title fallback",
        "required_fields": ("approved_action",),
    },
    "date_out_of_year": {
        "target_file": "classify_reports.py",
        "target_symbol": "date parser / source folder audit",
        "required_fields": ("approved_action",),
    },
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build P2 approved-rule update planning artifacts.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read approved candidates and print planned outputs without writing files.",
    )
    parser.add_argument(
        "--approved-file",
        type=Path,
        default=APPROVED_CANDIDATES,
        help="Approved candidate CSV to consume.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PLAN_DIR,
        help="Directory for derived P2 planning artifacts.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    args.approved_file = resolve_workspace_path(args.approved_file)
    args.output_dir = resolve_workspace_path(args.output_dir)
    approved_rows = read_csv(args.approved_file)
    review_summary = read_csv(REVIEW_SUMMARY)
    actions = build_actions(approved_rows)
    readiness = build_readiness(args.output_dir, args.approved_file, approved_rows, review_summary, actions)
    index_rows = build_index(args.output_dir, actions, readiness)

    if args.dry_run:
        print("dry-run: no files written")
        print(f"approved_file: {args.approved_file}")
        print(f"output_dir: {args.output_dir}")
        print(
            "readiness="
            f"ready={readiness['ready']} "
            f"status={readiness['status']} "
            f"approved={readiness['approved_rows']} "
            f"actions={readiness['action_rows']} "
            f"needs_details={readiness['actions_needing_details']}"
        )
        for row in actions[:5]:
            print(f"  - {row['plan_id']} {row['candidate_set']} {row['candidate_key']} -> {row['target_symbol']} [{row['status']}]")
        return

    args.output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.output_dir / ACTIONS_FILENAME, actions, action_fields())
    write_csv(args.output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(args.output_dir / READINESS_FILENAME, readiness)
    write_markdown(args.output_dir / PLAN_MARKDOWN_FILENAME, readiness, actions, index_rows)

    print(f"wrote {args.output_dir}")
    print(
        "readiness="
        f"ready={readiness['ready']} "
        f"status={readiness['status']} "
        f"approved={readiness['approved_rows']} "
        f"actions={readiness['action_rows']} "
        f"needs_details={readiness['actions_needing_details']}"
    )


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_actions(approved_rows: list[dict]) -> list[dict]:
    actions = []
    for index, row in enumerate(approved_rows, 1):
        candidate_set = clean(row.get("candidate_set"))
        target = ACTION_TARGETS.get(candidate_set, {})
        missing_fields = [
            field
            for field in target.get("required_fields", ("approved_action",))
            if not clean(row.get(field))
        ]
        actions.append(
            {
                "plan_id": f"P2A-{index:04d}",
                "review_id": clean(row.get("review_id")),
                "status": "ready_for_manual_edit" if not missing_fields else "needs_review_details",
                "missing_fields": " | ".join(missing_fields),
                "candidate_set": candidate_set,
                "candidate_key": clean(row.get("candidate_key")),
                "impact_count": clean(row.get("impact_count")),
                "approved_action": clean(row.get("approved_action")),
                "canonical_value": clean(row.get("canonical_value")),
                "target_industry_l1": clean(row.get("target_industry_l1")),
                "target_industry_l2": clean(row.get("target_industry_l2")),
                "target_file": target.get("target_file", "config.py / classify_reports.py"),
                "target_symbol": target.get("target_symbol", clean(row.get("review_target"))),
                "confidence": clean(row.get("confidence")),
                "review_notes": clean(row.get("review_notes")),
                "source_file": clean(row.get("p2_source")) or "approved_rule_candidates.csv",
                "sample_topics": clean(row.get("sample_topics")),
                "sample_paths": clean(row.get("sample_paths")),
            }
        )
    return actions


def build_readiness(
    output_dir: Path,
    approved_file: Path,
    approved_rows: list[dict],
    review_summary: list[dict],
    actions: list[dict],
) -> dict:
    summary = first_overall_summary(review_summary)
    needs_details = sum(1 for row in actions if row["status"] == "needs_review_details")
    ready_actions = sum(1 for row in actions if row["status"] == "ready_for_manual_edit")
    if not approved_rows:
        ready = False
        status = "blocked_by_review"
        reason = "还没有 approved 行；先继续审阅 rule_candidate_review_queue.csv。"
    elif needs_details:
        ready = False
        status = "needs_review_details"
        reason = "部分 approved 行缺少 approved_action 或 canonical 等必要字段。"
    else:
        ready = True
        status = "ready_for_manual_edit"
        reason = "approved 行已经可以转成 config.py / classify_reports.py 的人工规则修正。"

    relative_output_dir = output_dir.relative_to(OUTPUT_DIR).as_posix()
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "ready": ready,
        "status": status,
        "reason": reason,
        "approved_rows": len(approved_rows),
        "action_rows": len(actions),
        "ready_actions": ready_actions,
        "actions_needing_details": needs_details,
        "pending_rows": to_int(summary.get("pending")),
        "rejected_rows": to_int(summary.get("rejected")),
        "needs_info_rows": to_int(summary.get("needs_info")),
        "approved_file": approved_file.relative_to(OUTPUT_DIR).as_posix()
        if approved_file.is_relative_to(OUTPUT_DIR)
        else str(approved_file),
        "output_dir": relative_output_dir,
        "actions_file": f"{relative_output_dir}/{ACTIONS_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "plan_file": f"{relative_output_dir}/{PLAN_MARKDOWN_FILENAME}",
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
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


def first_overall_summary(rows: list[dict]) -> dict:
    for row in rows:
        if clean(row.get("scope")) == "overall":
            return row
    return rows[0] if rows else {}


def build_index(output_dir: Path, actions: list[dict], readiness: dict) -> list[dict]:
    return [
        {
            "file": READINESS_FILENAME,
            "rows": 1,
            "description": "Machine-readable P2 readiness status and output links.",
        },
        {
            "file": ACTIONS_FILENAME,
            "rows": len(actions),
            "description": "Approved review rows normalized into manual rule-edit action items.",
        },
        {
            "file": PLAN_MARKDOWN_FILENAME,
            "rows": 1,
            "description": "Human-readable handoff plan, constraints, and next commands.",
        },
        {
            "file": INDEX_FILENAME,
            "rows": 4,
            "description": f"Index for {output_dir.relative_to(OUTPUT_DIR).as_posix()} generated artifacts.",
        },
    ]


def write_markdown(path: Path, readiness: dict, actions: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# P2 分类规则修正计划",
        "",
        f"- 生成时间: {readiness['generated_at']}",
        f"- 状态: {readiness['status']}",
        f"- ready: {readiness['ready']}",
        f"- 原因: {readiness['reason']}",
        f"- approved rows: {readiness['approved_rows']:,}",
        f"- pending rows: {readiness['pending_rows']:,}",
        f"- actions needing details: {readiness['actions_needing_details']:,}",
        "",
        "## 约束",
        "",
        "- 本计划只消费 `output/rule_candidates/approved_rule_candidates.csv`。",
        "- 本计划不修改 `config.py`、`classify_reports.py`、正式 JSONL、PDF 或 RAG DB。",
        "- P2 真正改规则前，应先人工确认 approved 行的 `approved_action`、`canonical_value`、行业字段。",
        "",
        "## 文件",
        "",
        "| 文件 | 行数 | 用途 |",
        "|---|---:|---|",
    ]
    for row in index_rows:
        lines.append(f"| {row['file']} | {row['rows']} | {row['description']} |")

    lines.extend(
        [
            "",
            "## 下一步命令",
            "",
            "```bash",
            "python3 plan_p2_rule_updates.py --dry-run",
            "python3 plan_p2_rule_updates.py",
            "```",
        ]
    )

    if actions:
        lines.extend(["", "## Top Approved Actions", "", "| Plan | Candidate | Target | Status |", "|---|---|---|---|"])
        for row in actions[:20]:
            candidate = f"{row['candidate_set']}:{row['candidate_key']}"
            target = f"{row['target_file']}::{row['target_symbol']}"
            lines.append(f"| {row['plan_id']} | {candidate} | {target} | {row['status']} |")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def action_fields() -> list[str]:
    return [
        "plan_id",
        "review_id",
        "status",
        "missing_fields",
        "candidate_set",
        "candidate_key",
        "impact_count",
        "approved_action",
        "canonical_value",
        "target_industry_l1",
        "target_industry_l2",
        "target_file",
        "target_symbol",
        "confidence",
        "review_notes",
        "source_file",
        "sample_topics",
        "sample_paths",
    ]


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
