#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dry-run and optionally merge review decisions into the rule-candidate review queue.

Default mode is dry-run and writes nothing. Use --write-plan to write derived
planning artifacts under output/review_decision_import/. Use --apply only after
inspecting the plan; apply writes a timestamped backup and then updates the
derived review queue CSV. This script never touches PDFs, formal JSONL,
classification rules, or the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_QUEUE = OUTPUT_DIR / "rule_candidates" / "rule_candidate_review_queue.csv"
DEFAULT_DECISIONS = OUTPUT_DIR / "review_packets" / "review_decisions_template.csv"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "review_decision_import"

READINESS_FILENAME = "import_readiness.json"
PLAN_FILENAME = "merge_plan.csv"
VALIDATION_FILENAME = "validation_issues.csv"
REPORT_FILENAME = "import_report.md"
BACKUP_DIRNAME = "backups"

REVIEW_FIELDS = [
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
REVIEW_STATUS_VALUES = {"pending", "approved", "needs_info", "rejected"}
REQUIRED_FOR_APPROVAL = {
    "company_alias": ("approved_action", "canonical_value"),
    "ticker_without_company": ("approved_action", "canonical_value"),
    "unclassified_keyword": ("approved_action",),
    "short_title": ("approved_action",),
    "company_noise": ("approved_action",),
    "date_out_of_year": ("approved_action",),
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dry-run or merge review decisions into the review queue.")
    parser.add_argument("--decisions", type=Path, default=DEFAULT_DECISIONS, help="Decisions CSV exported from review_workbench.html.")
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE, help="Review queue CSV to merge into.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Directory for import plan artifacts.")
    parser.add_argument("--write-plan", action="store_true", help="Write import plan artifacts without updating the queue.")
    parser.add_argument("--apply", action="store_true", help="Apply validated decisions to the review queue after writing a backup.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    queue_rows = read_csv(args.queue)
    decision_rows = read_csv(args.decisions)
    result = build_import_plan(queue_rows, decision_rows, args.queue, args.decisions, args.output_dir)

    if args.apply and not result["readiness"]["apply_ready"]:
        print_summary(result, "apply-blocked")
        raise SystemExit("apply blocked: inspect validation issues first")

    if args.write_plan or args.apply:
        write_plan_artifacts(args.output_dir, result)

    if args.apply:
        backup_path = backup_queue(args.queue, args.output_dir)
        write_csv(args.queue, result["merged_rows"], list(queue_rows[0].keys()) if queue_rows else [])
        result["readiness"]["applied"] = True
        result["readiness"]["backup_file"] = str(backup_path)
        write_plan_artifacts(args.output_dir, result)
        print_summary(result, "applied")
        print(f"backup={backup_path}")
        return

    mode = "plan-written" if args.write_plan else "dry-run"
    print_summary(result, mode)
    if not args.write_plan:
        print("dry-run: no files written")


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    if not fieldnames:
        fieldnames = sorted({field for row in rows for field in row})
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_import_plan(
    queue_rows: list[dict],
    decision_rows: list[dict],
    queue_path: Path,
    decisions_path: Path,
    output_dir: Path,
) -> dict:
    queue_by_id = {row.get("review_id", ""): row for row in queue_rows if row.get("review_id")}
    decisions_by_id: dict[str, list[dict]] = defaultdict(list)
    for row in decision_rows:
        decisions_by_id[row.get("review_id", "")].append(row)

    duplicate_ids = sorted(review_id for review_id, rows in decisions_by_id.items() if review_id and len(rows) > 1)
    unknown_ids = sorted(review_id for review_id in decisions_by_id if review_id and review_id not in queue_by_id)

    merged_rows = []
    plan_rows = []
    issue_rows = []
    changed_ids = set()

    for queue_row in queue_rows:
        review_id = queue_row.get("review_id", "")
        decision_row = decisions_by_id.get(review_id, [{}])[0]
        meaningful = is_meaningful_decision(decision_row)
        merged = dict(queue_row)
        changed_fields = []
        missing_required = []
        issue_status = ""

        if meaningful:
            for field in REVIEW_FIELDS:
                value = clean(decision_row.get(field))
                if field == "review_status":
                    value = normalize_status(value or queue_row.get(field) or "pending")
                if value and value != clean(queue_row.get(field)):
                    merged[field] = value
                    changed_fields.append(field)

            status = normalize_status(merged.get("review_status"))
            if status not in REVIEW_STATUS_VALUES:
                issue_status = "invalid_status"
            elif status == "approved":
                missing_required = [
                    field for field in REQUIRED_FOR_APPROVAL.get(merged.get("candidate_set", ""), ("approved_action",))
                    if not clean(merged.get(field))
                ]
                if merged.get("candidate_set") == "unclassified_keyword" and not (
                    clean(merged.get("target_industry_l1")) or clean(merged.get("canonical_value"))
                ):
                    missing_required.append("target_industry_l1_or_canonical_value")
            elif status in {"needs_info", "rejected"} and not clean(merged.get("review_notes")):
                issue_status = "notes_recommended"

        plan_status = "no_change"
        if meaningful and changed_fields:
            plan_status = "ready"
            changed_ids.add(review_id)
        if missing_required:
            plan_status = "needs_details"
        if issue_status == "invalid_status":
            plan_status = "invalid"

        plan_row = {
            "review_id": review_id,
            "plan_status": plan_status,
            "issue_status": issue_status,
            "candidate_set": queue_row.get("candidate_set", ""),
            "candidate_key": queue_row.get("candidate_key", ""),
            "impact_count": queue_row.get("impact_count", ""),
            "old_review_status": queue_row.get("review_status", ""),
            "new_review_status": merged.get("review_status", ""),
            "approved_action": merged.get("approved_action", ""),
            "canonical_value": merged.get("canonical_value", ""),
            "target_industry_l1": merged.get("target_industry_l1", ""),
            "target_industry_l2": merged.get("target_industry_l2", ""),
            "changed_fields": " | ".join(changed_fields),
            "missing_required": " | ".join(missing_required),
            "reviewer": merged.get("reviewer", ""),
            "reviewed_at": merged.get("reviewed_at", ""),
            "review_notes": merged.get("review_notes", ""),
        }
        plan_rows.append(plan_row)
        if plan_status in {"needs_details", "invalid"} or issue_status == "notes_recommended":
            issue_rows.append(plan_row)
        merged_rows.append(merged)

    for review_id in duplicate_ids:
        issue_rows.append({"review_id": review_id, "plan_status": "duplicate_decision", "issue_status": "duplicate_decision"})
    for review_id in unknown_ids:
        row = decisions_by_id[review_id][0]
        issue_rows.append(
            {
                "review_id": review_id,
                "plan_status": "unknown_review_id",
                "issue_status": "unknown_review_id",
                "candidate_set": row.get("candidate_set", ""),
                "candidate_key": row.get("candidate_key", ""),
            }
        )

    status_counts = Counter(row["plan_status"] for row in plan_rows)
    hard_issue_count = sum(1 for row in issue_rows if row.get("plan_status") in {"needs_details", "invalid", "duplicate_decision", "unknown_review_id"})
    apply_ready = bool(changed_ids) and hard_issue_count == 0 and not duplicate_ids and not unknown_ids
    status = "ready_to_apply" if apply_ready else "no_changes" if not changed_ids and not hard_issue_count else "needs_review"
    relative_output_dir = output_dir.relative_to(OUTPUT_DIR).as_posix() if output_dir.is_relative_to(OUTPUT_DIR) else str(output_dir)

    readiness = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "apply_ready": apply_ready,
        "applied": False,
        "queue_rows": len(queue_rows),
        "decision_rows": len(decision_rows),
        "changed_rows": len(changed_ids),
        "ready_rows": status_counts.get("ready", 0),
        "no_change_rows": status_counts.get("no_change", 0),
        "needs_details_rows": status_counts.get("needs_details", 0),
        "invalid_rows": status_counts.get("invalid", 0),
        "validation_issue_rows": len(issue_rows),
        "duplicate_review_ids": duplicate_ids,
        "unknown_review_ids": unknown_ids,
        "queue_file": str(queue_path),
        "decisions_file": str(decisions_path),
        "output_dir": relative_output_dir,
        "merge_plan_file": f"{relative_output_dir}/{PLAN_FILENAME}",
        "validation_issues_file": f"{relative_output_dir}/{VALIDATION_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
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

    return {
        "readiness": readiness,
        "plan_rows": plan_rows,
        "issue_rows": issue_rows,
        "merged_rows": merged_rows,
    }


def is_meaningful_decision(row: dict) -> bool:
    if not row:
        return False
    status = normalize_status(row.get("review_status"))
    if status in {"approved", "needs_info", "rejected"}:
        return True
    for field in REVIEW_FIELDS:
        if field == "review_status":
            continue
        if clean(row.get(field)):
            return True
    return False


def normalize_status(value: object) -> str:
    text = clean(value).lower().replace("-", "_").replace(" ", "_")
    if text in {"", "pending", "todo"}:
        return "pending"
    if text in {"approve", "approved"}:
        return "approved"
    if text in {"reject", "rejected"}:
        return "rejected"
    if text in {"needs_info", "need_info", "needs_more_info", "more_info"}:
        return "needs_info"
    return text


def write_plan_artifacts(output_dir: Path, result: dict) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, result["readiness"])
    write_csv(output_dir / PLAN_FILENAME, result["plan_rows"], plan_fields())
    write_csv(output_dir / VALIDATION_FILENAME, result["issue_rows"], plan_fields())
    write_report(output_dir / REPORT_FILENAME, result["readiness"])


def write_report(path: Path, readiness: dict) -> None:
    lines = [
        "# Review Decisions Import Plan",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- apply_ready: {readiness['apply_ready']}",
        f"- queue_rows: {readiness['queue_rows']:,}",
        f"- decision_rows: {readiness['decision_rows']:,}",
        f"- changed_rows: {readiness['changed_rows']:,}",
        f"- ready_rows: {readiness['ready_rows']:,}",
        f"- needs_details_rows: {readiness['needs_details_rows']:,}",
        f"- validation_issue_rows: {readiness['validation_issue_rows']:,}",
        "",
        "## Safe Workflow",
        "",
        "```bash",
        "python3 import_review_decisions.py --decisions output/review_packets/review_decisions_template.csv",
        "python3 import_review_decisions.py --decisions <exported_decisions.csv> --write-plan",
        "python3 import_review_decisions.py --decisions <exported_decisions.csv> --apply",
        "python3 build_rule_candidates.py",
        "python3 plan_p2_rule_updates.py",
        "```",
        "",
        "## Guardrails",
        "",
        "- Default mode writes nothing.",
        "- `--write-plan` writes only derived plan artifacts.",
        "- `--apply` writes a backup before updating the derived review queue.",
        "- This script does not touch PDFs, formal JSONL, classification rules, or RAG DB.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def backup_queue(queue_path: Path, output_dir: Path) -> Path:
    backup_dir = output_dir / BACKUP_DIRNAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"{queue_path.stem}_before_import_{timestamp}.csv"
    backup_path.write_bytes(queue_path.read_bytes())
    return backup_path


def print_summary(result: dict, mode: str) -> None:
    readiness = result["readiness"]
    print(
        f"{mode}: status={readiness['status']} "
        f"apply_ready={readiness['apply_ready']} "
        f"decisions={readiness['decision_rows']:,} "
        f"changed={readiness['changed_rows']:,} "
        f"ready={readiness['ready_rows']:,} "
        f"needs_details={readiness['needs_details_rows']:,} "
        f"issues={readiness['validation_issue_rows']:,}"
    )
    for row in result["plan_rows"]:
        if row["plan_status"] == "ready":
            print(f"  ready {row['review_id']} {row['candidate_set']} {row['candidate_key']} -> {row['new_review_status']}")
            break


def plan_fields() -> list[str]:
    return [
        "review_id",
        "plan_status",
        "issue_status",
        "candidate_set",
        "candidate_key",
        "impact_count",
        "old_review_status",
        "new_review_status",
        "approved_action",
        "canonical_value",
        "target_industry_l1",
        "target_industry_l2",
        "changed_fields",
        "missing_required",
        "reviewer",
        "reviewed_at",
        "review_notes",
    ]


def clean(value: object) -> str:
    return str(value or "").strip()


if __name__ == "__main__":
    main()
