#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Formalize output/p2_tmp into the official output metadata files.

Default mode writes an auditable plan under output/p2_formalize/ and does not
touch official metadata, PDFs, or the RAG database. Apply mode backs up the
current official output files, then copies the reviewed p2_tmp files into
output/.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_SOURCE_DIR = OUTPUT_DIR / "p2_tmp"
DEFAULT_TARGET_DIR = OUTPUT_DIR
DEFAULT_PLAN_DIR = OUTPUT_DIR / "p2_formalize"
DB_PATH = BASE_DIR / "rag_data" / "reports.db"

YEARS = ("2025", "2026")
FILES = [
    "2025_report_meta.jsonl",
    "2026_report_meta.jsonl",
    "2025_report_index.md",
    "2026_report_index.md",
]
META_FILES = {
    "2025": "2025_report_meta.jsonl",
    "2026": "2026_report_meta.jsonl",
}
COMPARE_FIELDS = [
    "filename",
    "year",
    "broker",
    "broker_raw",
    "date",
    "topic",
    "company_name",
    "stock_code",
    "industry_l1",
    "industry_l2",
    "is_industry_report",
    "rating",
    "rating_action",
]

READINESS_FILENAME = "formalize_readiness.json"
SUMMARY_FILENAME = "formalize_summary.csv"
FILE_PLAN_FILENAME = "formalize_file_plan.csv"
CHANGED_FILENAME = "formalize_changed_records.csv"
FIELD_CHANGES_FILENAME = "formalize_field_changes.csv"
INDEX_FILENAME = "formalize_index.csv"
REPORT_FILENAME = "formalize_report.md"
APPLY_RESULT_FILENAME = "formalize_apply_result.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Promote output/p2_tmp report metadata and indexes into output/."
    )
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
    parser.add_argument("--target-dir", type=Path, default=DEFAULT_TARGET_DIR)
    parser.add_argument("--plan-dir", type=Path, default=DEFAULT_PLAN_DIR)
    parser.add_argument("--apply", action="store_true", help="Backup and overwrite official output files.")
    parser.add_argument(
        "--no-write-plan",
        action="store_true",
        help="Do not write plan artifacts. Useful for refresh dry-run checks.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    source_dir = args.source_dir.resolve()
    target_dir = args.target_dir.resolve()
    plan_dir = args.plan_dir.resolve()

    source_rows, target_rows, duplicate_issues = load_all_metadata(source_dir, target_dir)
    file_plan = build_file_plan(source_dir, target_dir)
    comparisons = compare_metadata(source_rows, target_rows)
    db_comparison = compare_source_to_db(source_rows)
    readiness = build_readiness(
        source_dir,
        target_dir,
        plan_dir,
        file_plan,
        comparisons,
        duplicate_issues,
        db_comparison,
    )

    if not args.no_write_plan:
        write_plan(plan_dir, readiness, file_plan, comparisons)

    print(
        "formalize_plan "
        f"status={readiness['status']} "
        f"source={readiness['source_records']:,} "
        f"target={readiness['target_records']:,} "
        f"changed={readiness['changed_records']:,} "
        f"classification_changes={readiness['classification_change_records']:,} "
        f"source_vs_db_mismatches={readiness['source_vs_db_mismatches']:,}"
    )
    print(f"plan_dir={plan_dir}")
    if args.no_write_plan:
        print("no-write-plan: no plan artifacts written")

    if not args.apply:
        print("dry-run only; official output files were not modified")
        return

    if readiness["apply_blocked"]:
        raise SystemExit(f"apply blocked: {readiness['apply_block_reason']}")

    result = apply_formalization(source_dir, target_dir, plan_dir, file_plan, readiness)
    if not args.no_write_plan:
        (plan_dir / APPLY_RESULT_FILENAME).write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


def load_all_metadata(source_dir: Path, target_dir: Path) -> tuple[dict, dict, list[dict]]:
    source_rows: dict[str, dict] = {}
    target_rows: dict[str, dict] = {}
    duplicate_issues: list[dict] = []

    for year, filename in META_FILES.items():
        source_path = source_dir / filename
        target_path = target_dir / filename
        source_year_rows, source_duplicates = load_metadata(source_path, year, "source")
        target_year_rows, target_duplicates = load_metadata(target_path, year, "target")
        duplicate_issues.extend(source_duplicates)
        duplicate_issues.extend(target_duplicates)
        source_rows.update(source_year_rows)
        target_rows.update(target_year_rows)
    return source_rows, target_rows, duplicate_issues


def load_metadata(path: Path, year: str, scope: str) -> tuple[dict[str, dict], list[dict]]:
    rows: dict[str, dict] = {}
    duplicates: list[dict] = []
    if not path.exists():
        return rows, [{"scope": scope, "year": year, "file": str(path), "issue": "missing_file"}]
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            raw = json.loads(line)
            row = normalize_meta(raw, year)
            filepath = row["filepath"]
            if filepath in rows:
                duplicates.append(
                    {
                        "scope": scope,
                        "year": year,
                        "file": str(path),
                        "line": line_no,
                        "filepath": filepath,
                        "issue": "duplicate_filepath",
                    }
                )
            rows[filepath] = row
    return rows, duplicates


def normalize_meta(raw: dict, year: str) -> dict:
    return {
        "filepath": raw.get("filepath", ""),
        "filename": raw.get("filename", ""),
        "year": str(raw.get("year") or year),
        "broker": raw.get("broker", ""),
        "broker_raw": raw.get("broker_raw", ""),
        "date": raw.get("date", ""),
        "topic": raw.get("topic", ""),
        "company_name": raw.get("company_name", ""),
        "stock_code": raw.get("stock_code", ""),
        "industry_l1": raw.get("industry_l1", ""),
        "industry_l2": raw.get("industry_l2", ""),
        "is_industry_report": 1 if raw.get("is_industry_report") else 0,
        "rating": raw.get("rating", ""),
        "rating_action": raw.get("rating_action", ""),
    }


def build_file_plan(source_dir: Path, target_dir: Path) -> list[dict]:
    rows = []
    for filename in FILES:
        source_path = source_dir / filename
        target_path = target_dir / filename
        source_info = file_info(source_path)
        target_info = file_info(target_path)
        same_hash = bool(source_info["exists"] and target_info["exists"] and source_info["sha256"] == target_info["sha256"])
        rows.append(
            {
                "file": filename,
                "source_path": str(source_path),
                "target_path": str(target_path),
                "source_exists": source_info["exists"],
                "target_exists": target_info["exists"],
                "source_bytes": source_info["bytes"],
                "target_bytes": target_info["bytes"],
                "source_lines": source_info["lines"],
                "target_lines": target_info["lines"],
                "source_sha256": source_info["sha256"],
                "target_sha256": target_info["sha256"],
                "same_hash": same_hash,
                "action_on_apply": "none" if same_hash else "backup_target_then_copy_source",
            }
        )
    return rows


def file_info(path: Path) -> dict:
    if not path.exists():
        return {"exists": False, "bytes": 0, "lines": 0, "sha256": ""}
    data = path.read_bytes()
    return {
        "exists": True,
        "bytes": len(data),
        "lines": data.count(b"\n"),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def compare_metadata(source_rows: dict[str, dict], target_rows: dict[str, dict]) -> dict:
    missing_in_target = sorted(set(source_rows) - set(target_rows))
    extra_in_target = sorted(set(target_rows) - set(source_rows))
    changed_rows = []
    classification_changes = 0
    field_changes: Counter[str] = Counter()

    for filepath in sorted(set(source_rows) & set(target_rows)):
        source = source_rows[filepath]
        target = target_rows[filepath]
        changed_fields = [field for field in COMPARE_FIELDS if source.get(field, "") != target.get(field, "")]
        if not changed_fields:
            continue
        field_changes.update(changed_fields)
        if "industry_l1" in changed_fields or "industry_l2" in changed_fields:
            classification_changes += 1
        changed_rows.append(
            {
                "year": source["year"],
                "filename": source["filename"],
                "changed_fields": "|".join(changed_fields),
                "old_industry_l1": target.get("industry_l1", ""),
                "new_industry_l1": source.get("industry_l1", ""),
                "old_industry_l2": target.get("industry_l2", ""),
                "new_industry_l2": source.get("industry_l2", ""),
                "old_company": target.get("company_name", ""),
                "new_company": source.get("company_name", ""),
                "old_ticker": target.get("stock_code", ""),
                "new_ticker": source.get("stock_code", ""),
                "filepath": filepath,
            }
        )

    return {
        "missing_in_target": missing_in_target,
        "extra_in_target": extra_in_target,
        "changed_rows": changed_rows,
        "classification_changes": classification_changes,
        "field_changes": field_changes,
    }


def compare_source_to_db(source_rows: dict[str, dict]) -> dict:
    if not DB_PATH.exists():
        return {"available": False, "mismatches": 0, "missing": len(source_rows), "extra": 0}
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        db_rows = {row["filepath"]: dict(row) for row in conn.execute("SELECT * FROM reports")}
    finally:
        conn.close()
    mismatches = 0
    for filepath, source in source_rows.items():
        db_row = db_rows.get(filepath)
        if db_row is None:
            mismatches += 1
            continue
        for field in COMPARE_FIELDS:
            db_value = db_row.get(field, "")
            if db_value is None:
                db_value = ""
            if field == "is_industry_report":
                db_value = 1 if db_value else 0
            if source.get(field, "") != db_value:
                mismatches += 1
                break
    return {
        "available": True,
        "mismatches": mismatches,
        "missing": len(set(source_rows) - set(db_rows)),
        "extra": len(set(db_rows) - set(source_rows)),
    }


def build_readiness(
    source_dir: Path,
    target_dir: Path,
    plan_dir: Path,
    file_plan: list[dict],
    comparisons: dict,
    duplicate_issues: list[dict],
    db_comparison: dict,
) -> dict:
    source_missing_files = [row["file"] for row in file_plan if not row["source_exists"]]
    changed_files = [row["file"] for row in file_plan if not row["same_hash"]]
    apply_blocked = bool(source_missing_files or duplicate_issues or db_comparison.get("mismatches", 0))
    block_reasons = []
    if source_missing_files:
        block_reasons.append(f"missing source files: {', '.join(source_missing_files)}")
    if duplicate_issues:
        block_reasons.append(f"metadata duplicate/missing issues: {len(duplicate_issues)}")
    if db_comparison.get("mismatches", 0):
        block_reasons.append(f"source metadata differs from DB: {db_comparison['mismatches']} mismatches")

    changed_records = len(comparisons["changed_rows"])
    status = "blocked" if apply_blocked else "ready_to_apply"
    if not apply_blocked and not changed_files and changed_records == 0:
        status = "in_sync"

    relative_plan_dir = (
        plan_dir.relative_to(OUTPUT_DIR).as_posix() if plan_dir.is_relative_to(OUTPUT_DIR) else str(plan_dir)
    )
    by_year = Counter(row["year"] for row in source_rows_from_changed(comparisons))
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "source_dir": str(source_dir),
        "target_dir": str(target_dir),
        "output_dir": relative_plan_dir,
        "source_records": sum(row["source_lines"] for row in file_plan if row["file"].endswith(".jsonl")),
        "target_records": sum(row["target_lines"] for row in file_plan if row["file"].endswith(".jsonl")),
        "changed_files": len(changed_files),
        "changed_file_names": changed_files,
        "changed_records": changed_records,
        "changed_records_2025": by_year.get("2025", 0),
        "changed_records_2026": by_year.get("2026", 0),
        "classification_change_records": comparisons["classification_changes"],
        "missing_in_target": len(comparisons["missing_in_target"]),
        "extra_in_target": len(comparisons["extra_in_target"]),
        "field_changes": dict(comparisons["field_changes"].most_common()),
        "source_vs_db_available": db_comparison["available"],
        "source_vs_db_mismatches": db_comparison["mismatches"],
        "source_vs_db_missing": db_comparison["missing"],
        "source_vs_db_extra": db_comparison["extra"],
        "apply_blocked": apply_blocked,
        "apply_block_reason": "; ".join(block_reasons),
        "safe_apply_command": "python3 formalize_p2_output.py --apply",
        "readiness_file": f"{relative_plan_dir}/{READINESS_FILENAME}",
        "summary_file": f"{relative_plan_dir}/{SUMMARY_FILENAME}",
        "file_plan_file": f"{relative_plan_dir}/{FILE_PLAN_FILENAME}",
        "changed_records_file": f"{relative_plan_dir}/{CHANGED_FILENAME}",
        "field_changes_file": f"{relative_plan_dir}/{FIELD_CHANGES_FILENAME}",
        "index_file": f"{relative_plan_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_plan_dir}/{REPORT_FILENAME}",
        "apply_result_file": f"{relative_plan_dir}/{APPLY_RESULT_FILENAME}",
        "no_write_targets_in_dry_run": [
            "2025年/",
            "2026年/",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "output/2025_report_index.md",
            "output/2026_report_index.md",
            "rag_data/reports.db",
        ],
        "no_write_targets_on_apply": ["2025年/", "2026年/", "rag_data/reports.db"],
    }


def source_rows_from_changed(comparisons: dict) -> list[dict]:
    return [{"year": row["year"]} for row in comparisons["changed_rows"]]


def write_plan(plan_dir: Path, readiness: dict, file_plan: list[dict], comparisons: dict) -> None:
    plan_dir.mkdir(parents=True, exist_ok=True)
    write_csv(plan_dir / FILE_PLAN_FILENAME, file_plan, list(file_plan[0].keys()))
    write_csv(plan_dir / SUMMARY_FILENAME, build_summary_rows(readiness), ["scope", "total", "2025", "2026"])
    write_csv(
        plan_dir / CHANGED_FILENAME,
        comparisons["changed_rows"],
        [
            "year",
            "filename",
            "changed_fields",
            "old_industry_l1",
            "new_industry_l1",
            "old_industry_l2",
            "new_industry_l2",
            "old_company",
            "new_company",
            "old_ticker",
            "new_ticker",
            "filepath",
        ],
    )
    write_csv(
        plan_dir / FIELD_CHANGES_FILENAME,
        [{"field": field, "count": count} for field, count in readiness["field_changes"].items()],
        ["field", "count"],
    )
    index_rows = build_index(readiness)
    write_csv(plan_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    (plan_dir / READINESS_FILENAME).write_text(
        json.dumps(readiness, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_report(plan_dir / REPORT_FILENAME, readiness, index_rows)


def build_summary_rows(readiness: dict) -> list[dict]:
    return [
        {"scope": "source", "total": readiness["source_records"], "2025": "", "2026": ""},
        {"scope": "target", "total": readiness["target_records"], "2025": "", "2026": ""},
        {
            "scope": "changed_records",
            "total": readiness["changed_records"],
            "2025": readiness["changed_records_2025"],
            "2026": readiness["changed_records_2026"],
        },
        {
            "scope": "classification_changes",
            "total": readiness["classification_change_records"],
            "2025": "",
            "2026": "",
        },
        {"scope": "missing_in_target", "total": readiness["missing_in_target"], "2025": "", "2026": ""},
        {"scope": "extra_in_target", "total": readiness["extra_in_target"], "2025": "", "2026": ""},
        {
            "scope": "source_vs_db_mismatches",
            "total": readiness["source_vs_db_mismatches"],
            "2025": "",
            "2026": "",
        },
    ]


def build_index(readiness: dict) -> list[dict]:
    return [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable formalization status."},
        {"file": SUMMARY_FILENAME, "rows": 7, "description": "Formalization count summary."},
        {"file": FILE_PLAN_FILENAME, "rows": len(FILES), "description": "Source-target file hashes and copy plan."},
        {
            "file": CHANGED_FILENAME,
            "rows": readiness["changed_records"],
            "description": "Record-level metadata differences between official output and p2_tmp.",
        },
        {
            "file": FIELD_CHANGES_FILENAME,
            "rows": len(readiness["field_changes"]),
            "description": "Field-level change counts across changed records.",
        },
        {"file": INDEX_FILENAME, "rows": 7, "description": "Index for p2 formalization artifacts."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable formalization report."},
        {
            "file": APPLY_RESULT_FILENAME,
            "rows": 1,
            "description": "Created only after --apply; records backup path and verification.",
        },
    ]


def write_report(path: Path, readiness: dict, index_rows: list[dict]) -> None:
    lines = [
        "# P2 Output Formalization Plan",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- source_dir: `{readiness['source_dir']}`",
        f"- target_dir: `{readiness['target_dir']}`",
        f"- source_records: {readiness['source_records']:,}",
        f"- target_records: {readiness['target_records']:,}",
        f"- changed_files: {readiness['changed_files']:,}",
        f"- changed_records: {readiness['changed_records']:,}",
        f"- classification_change_records: {readiness['classification_change_records']:,}",
        f"- source_vs_db_mismatches: {readiness['source_vs_db_mismatches']:,}",
        f"- apply_blocked: {readiness['apply_blocked']}",
        "",
        "## Safe Workflow",
        "",
        "```bash",
        "python3 formalize_p2_output.py",
        "python3 formalize_p2_output.py --apply",
        "python3 rag_system/sync_metadata.py --no-write-plan",
        "python3 validate_library.py",
        "```",
        "",
        "Default mode only writes this plan. `--apply` backs up the current official output files and then copies p2_tmp files into output/.",
        "",
        "## Field Changes",
        "",
        "| Field | Count |",
        "|---|---:|",
    ]
    for field, count in readiness["field_changes"].items():
        lines.append(f"| {field} | {count:,} |")
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {row['rows']:,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def apply_formalization(
    source_dir: Path,
    target_dir: Path,
    plan_dir: Path,
    file_plan: list[dict],
    readiness: dict,
) -> dict:
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = plan_dir / "backups" / run_id
    backup_dir.mkdir(parents=True, exist_ok=True)

    copied = []
    for row in file_plan:
        source_path = Path(row["source_path"])
        target_path = Path(row["target_path"])
        backup_path = backup_dir / row["file"]
        if target_path.exists():
            shutil.copy2(target_path, backup_path)
        shutil.copy2(source_path, target_path)
        copied.append(
            {
                "file": row["file"],
                "source": str(source_path),
                "target": str(target_path),
                "backup": str(backup_path) if target_path.exists() else "",
            }
        )

    post_file_plan = build_file_plan(source_dir, target_dir)
    verification = {
        "files_match_source": all(row["same_hash"] for row in post_file_plan),
        "target_source_hashes": [
            {"file": row["file"], "same_hash": row["same_hash"]} for row in post_file_plan
        ],
    }
    return {
        "applied_at": datetime.now().isoformat(timespec="seconds"),
        "run_id": run_id,
        "source_dir": str(source_dir),
        "target_dir": str(target_dir),
        "backup_dir": str(backup_dir),
        "copied_files": copied,
        "changed_records_before_apply": readiness["changed_records"],
        "classification_change_records_before_apply": readiness["classification_change_records"],
        **verification,
        "no_write_targets": ["2025年/", "2026年/", "rag_data/reports.db"],
    }


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
