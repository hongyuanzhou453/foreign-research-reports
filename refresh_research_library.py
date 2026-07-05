#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Refresh the derived research-library workflow in a safe, repeatable order.

Default mode is dry-run: it runs syntax checks and child dry-runs without
writing output. Use --write to refresh derived artifacts under output/. This
script does not edit PDFs, formal JSONL metadata, classification rules, or the
RAG database.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from lib.io_utils import count_pdfs, write_json
from lib.paths import BASE_DIR, DB_PATH, OUTPUT_DIR, YEARS

REFRESH_DIR = OUTPUT_DIR / "refresh"
SUMMARY_JSON = REFRESH_DIR / "last_refresh.json"
SUMMARY_MD = REFRESH_DIR / "last_refresh.md"
POST_SUMMARY_JSON = REFRESH_DIR / "post_summary_commands.json"
POST_SUMMARY_MD = REFRESH_DIR / "post_summary_commands.md"
PROTECTED_FILES = [
    BASE_DIR / "config.py",
    BASE_DIR / "config" / "brokers.yaml",
    BASE_DIR / "config" / "classification_rules.yaml",
    BASE_DIR / "config" / "entities.yaml",
    BASE_DIR / "classify_reports.py",
    OUTPUT_DIR / "2025_report_meta.jsonl",
    OUTPUT_DIR / "2026_report_meta.jsonl",
    DB_PATH,
]

PYTHON_FILES = [
    "lib/__init__.py",
    "lib/paths.py",
    "lib/io_utils.py",
    "lib/integrity.py",
    "lib/config_loader.py",
    "build_artifact_manifest.py",
    "build_architecture_audit.py",
    "build_catalogue_audit.py",
    "build_catalogue_sync_preflight.py",
    "build_confirmation_impact.py",
    "build_dashboard.py",
    "build_fast_lane_approval_preview.py",
    "build_fast_lane_risk_audit.py",
    "build_fast_lane_risk_gated_preview.py",
    "build_fast_lane_low_risk_spot_check.py",
    "build_fast_lane_low_risk_apply_preflight.py",
    "build_fast_lane_non_low_review.py",
    "build_manual_review_worklist.py",
    "build_next_actions.py",
    "build_project_status.py",
    "build_rag_execution_packet.py",
    "build_rag_extract_plan.py",
    "build_rag_extract_preflight.py",
    "build_rag_text_coverage.py",
    "build_redline_actions.py",
    "build_rule_candidates.py",
    "build_review_evidence.py",
    "build_review_packets.py",
    "formalize_p2_output.py",
    "import_review_decisions.py",
    "plan_p2_rule_updates.py",
    "refresh_research_library.py",
    "validate_static_views.py",
    "validate_config_contracts.py",
    "validate_rag_pipeline_limits.py",
    "validate_library.py",
    "rag_system/sync_metadata.py",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Refresh safe derived artifacts for the research library.")
    parser.add_argument(
        "--write",
        action="store_true",
        help="Refresh output/ derived artifacts. Without this flag, run dry-run checks only.",
    )
    parser.add_argument(
        "--decisions",
        type=Path,
        default=OUTPUT_DIR / "review_packets" / "review_decisions_template.csv",
        help="Review decisions CSV to use for import planning.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    started_at = datetime.now().isoformat(timespec="seconds")
    before = snapshot_state()
    commands = write_commands(args.decisions) if args.write else dry_run_commands(args.decisions)
    results = []

    for item in commands:
        result = run_command(item["label"], item["cmd"])
        results.append(result)
        if result["returncode"] != 0:
            summary = build_summary(started_at, args.write, args.decisions, before, snapshot_state(), results, "failed")
            if args.write:
                write_summary(summary)
            print_summary(summary)
            raise SystemExit(result["returncode"])

    after = snapshot_state()
    status = "written" if args.write else "dry_run_ok"
    summary = build_summary(started_at, args.write, args.decisions, before, after, results, status)
    if args.write:
        write_summary(summary)
        post_results = []
        for item in post_summary_commands():
            result = run_command(item["label"], item["cmd"])
            post_results.append(result)
            if result["returncode"] != 0:
                write_post_summary(started_at, summary, post_results, "failed")
                raise SystemExit(result["returncode"])
            write_post_summary(started_at, summary, post_results, "running")
        write_post_summary(started_at, summary, post_results, "ok")
        for item in final_consistency_commands():
            result = run_command(item["label"], item["cmd"])
            if result["returncode"] != 0:
                raise SystemExit(result["returncode"])
    print_summary(summary)


def dry_run_commands(decisions: Path) -> list[dict]:
    return [
        {"label": "py_compile", "cmd": [sys.executable, "-m", "py_compile", *PYTHON_FILES]},
        {"label": "rag_pipeline_limit_check", "cmd": [sys.executable, "validate_rag_pipeline_limits.py"]},
        {"label": "config_contracts_dry_run", "cmd": [sys.executable, "validate_config_contracts.py", "--dry-run"]},
        {"label": "dashboard_dry_run", "cmd": [sys.executable, "build_dashboard.py", "--dry-run"]},
        {"label": "rule_candidates_dry_run", "cmd": [sys.executable, "build_rule_candidates.py", "--dry-run"]},
        {"label": "review_evidence_dry_run", "cmd": [sys.executable, "build_review_evidence.py", "--dry-run"]},
        {
            "label": "fast_lane_approval_preview_dry_run",
            "cmd": [sys.executable, "build_fast_lane_approval_preview.py", "--dry-run"],
        },
        {
            "label": "fast_lane_risk_audit_dry_run",
            "cmd": [sys.executable, "build_fast_lane_risk_audit.py", "--dry-run"],
        },
        {
            "label": "fast_lane_risk_gated_preview_dry_run",
            "cmd": [sys.executable, "build_fast_lane_risk_gated_preview.py", "--dry-run"],
        },
        {
            "label": "fast_lane_low_risk_spot_check_dry_run",
            "cmd": [sys.executable, "build_fast_lane_low_risk_spot_check.py", "--dry-run"],
        },
        {
            "label": "fast_lane_low_risk_apply_preflight_dry_run",
            "cmd": [sys.executable, "build_fast_lane_low_risk_apply_preflight.py", "--dry-run"],
        },
        {
            "label": "fast_lane_non_low_review_dry_run",
            "cmd": [sys.executable, "build_fast_lane_non_low_review.py", "--dry-run"],
        },
        {"label": "manual_review_worklist_dry_run", "cmd": [sys.executable, "build_manual_review_worklist.py", "--dry-run"]},
        {"label": "rag_text_coverage_dry_run", "cmd": [sys.executable, "build_rag_text_coverage.py", "--dry-run"]},
        {"label": "rag_extract_plan_dry_run", "cmd": [sys.executable, "build_rag_extract_plan.py", "--dry-run"]},
        {"label": "rag_extract_preflight_dry_run", "cmd": [sys.executable, "build_rag_extract_preflight.py", "--dry-run"]},
        {"label": "rag_execution_packet_dry_run", "cmd": [sys.executable, "build_rag_execution_packet.py", "--dry-run"]},
        {
            "label": "p2_formalize_plan_check",
            "cmd": [sys.executable, "formalize_p2_output.py", "--no-write-plan"],
        },
        {
            "label": "rag_sync_plan_check",
            "cmd": [sys.executable, "rag_system/sync_metadata.py", "--no-write-plan"],
        },
        {
            "label": "p2_fast_lane_preview_dry_run",
            "cmd": [
                sys.executable,
                "plan_p2_rule_updates.py",
                "--approved-file",
                "output/review_evidence/review_fast_lane.csv",
                "--output-dir",
                "output/p2_fast_lane_preview",
                "--dry-run",
            ],
        },
        {"label": "review_packets_dry_run", "cmd": [sys.executable, "build_review_packets.py", "--dry-run"]},
        {
            "label": "review_import_dry_run",
            "cmd": [sys.executable, "import_review_decisions.py", "--decisions", str(decisions)],
        },
        {"label": "p2_rule_plan_dry_run", "cmd": [sys.executable, "plan_p2_rule_updates.py", "--dry-run"]},
        {"label": "catalogue_audit_dry_run", "cmd": [sys.executable, "build_catalogue_audit.py", "--dry-run"]},
        {"label": "catalogue_sync_preflight_dry_run", "cmd": [sys.executable, "build_catalogue_sync_preflight.py", "--dry-run"]},
        {"label": "architecture_audit_dry_run", "cmd": [sys.executable, "build_architecture_audit.py", "--dry-run"]},
        {"label": "next_actions_dry_run", "cmd": [sys.executable, "build_next_actions.py", "--dry-run"]},
        {"label": "confirmation_impact_dry_run", "cmd": [sys.executable, "build_confirmation_impact.py", "--dry-run"]},
        {"label": "redline_actions_dry_run", "cmd": [sys.executable, "build_redline_actions.py", "--dry-run"]},
        {"label": "project_status_dry_run", "cmd": [sys.executable, "build_project_status.py", "--dry-run"]},
        {"label": "artifact_manifest_dry_run", "cmd": [sys.executable, "build_artifact_manifest.py", "--dry-run"]},
        {"label": "static_view_validation_dry_run", "cmd": [sys.executable, "validate_static_views.py", "--dry-run"]},
        {"label": "health_dry_run", "cmd": [sys.executable, "validate_library.py", "--dry-run"]},
    ]


def write_commands(decisions: Path) -> list[dict]:
    return [
        {"label": "py_compile", "cmd": [sys.executable, "-m", "py_compile", *PYTHON_FILES]},
        {"label": "rag_pipeline_limit_check", "cmd": [sys.executable, "validate_rag_pipeline_limits.py"]},
        {"label": "config_contracts", "cmd": [sys.executable, "validate_config_contracts.py"]},
        # First dashboard pass refreshes diagnostics CSVs from current formal JSONL.
        {"label": "dashboard_pass_1", "cmd": [sys.executable, "build_dashboard.py"]},
        {"label": "rule_candidates", "cmd": [sys.executable, "build_rule_candidates.py"]},
        {"label": "review_evidence", "cmd": [sys.executable, "build_review_evidence.py"]},
        {"label": "fast_lane_approval_preview", "cmd": [sys.executable, "build_fast_lane_approval_preview.py"]},
        {"label": "fast_lane_risk_audit", "cmd": [sys.executable, "build_fast_lane_risk_audit.py"]},
        {"label": "fast_lane_risk_gated_preview", "cmd": [sys.executable, "build_fast_lane_risk_gated_preview.py"]},
        {"label": "fast_lane_low_risk_spot_check", "cmd": [sys.executable, "build_fast_lane_low_risk_spot_check.py"]},
        {"label": "fast_lane_low_risk_apply_preflight", "cmd": [sys.executable, "build_fast_lane_low_risk_apply_preflight.py"]},
        {"label": "fast_lane_non_low_review", "cmd": [sys.executable, "build_fast_lane_non_low_review.py"]},
        {"label": "manual_review_worklist", "cmd": [sys.executable, "build_manual_review_worklist.py"]},
        {"label": "rag_text_coverage", "cmd": [sys.executable, "build_rag_text_coverage.py"]},
        {"label": "rag_extract_plan", "cmd": [sys.executable, "build_rag_extract_plan.py"]},
        {"label": "rag_extract_preflight", "cmd": [sys.executable, "build_rag_extract_preflight.py"]},
        {"label": "rag_execution_packet", "cmd": [sys.executable, "build_rag_execution_packet.py"]},
        {"label": "p2_formalize_plan", "cmd": [sys.executable, "formalize_p2_output.py"]},
        {"label": "rag_sync_plan", "cmd": [sys.executable, "rag_system/sync_metadata.py"]},
        {
            "label": "p2_fast_lane_preview",
            "cmd": [
                sys.executable,
                "plan_p2_rule_updates.py",
                "--approved-file",
                "output/review_evidence/review_fast_lane.csv",
                "--output-dir",
                "output/p2_fast_lane_preview",
            ],
        },
        {"label": "review_packets", "cmd": [sys.executable, "build_review_packets.py"]},
        {
            "label": "review_import_plan",
            "cmd": [
                sys.executable,
                "import_review_decisions.py",
                "--decisions",
                str(decisions),
                "--write-plan",
            ],
        },
        {"label": "p2_rule_plan", "cmd": [sys.executable, "plan_p2_rule_updates.py"]},
        {"label": "catalogue_audit", "cmd": [sys.executable, "build_catalogue_audit.py"]},
        {"label": "catalogue_sync_preflight", "cmd": [sys.executable, "build_catalogue_sync_preflight.py"]},
        {"label": "architecture_audit", "cmd": [sys.executable, "build_architecture_audit.py"]},
        {"label": "next_actions", "cmd": [sys.executable, "build_next_actions.py"]},
        {"label": "confirmation_impact", "cmd": [sys.executable, "build_confirmation_impact.py"]},
        {"label": "redline_actions", "cmd": [sys.executable, "build_redline_actions.py"]},
        {"label": "project_status", "cmd": [sys.executable, "build_project_status.py"]},
        {"label": "artifact_manifest", "cmd": [sys.executable, "build_artifact_manifest.py"]},
        # Second dashboard pass embeds refreshed candidates/import/P2 state.
        {"label": "dashboard_pass_2", "cmd": [sys.executable, "build_dashboard.py"]},
        {"label": "static_view_validation", "cmd": [sys.executable, "validate_static_views.py"]},
        {"label": "manual_review_worklist_after_static_validation", "cmd": [sys.executable, "build_manual_review_worklist.py"]},
        {"label": "confirmation_impact_after_static_validation", "cmd": [sys.executable, "build_confirmation_impact.py"]},
        {"label": "redline_actions_after_static_validation", "cmd": [sys.executable, "build_redline_actions.py"]},
        {"label": "project_status_after_static_validation", "cmd": [sys.executable, "build_project_status.py"]},
        {"label": "dashboard_pass_3", "cmd": [sys.executable, "build_dashboard.py"]},
    ]


def post_summary_commands() -> list[dict]:
    return [
        {"label": "manual_review_worklist_after_refresh_summary", "cmd": [sys.executable, "build_manual_review_worklist.py"]},
        {"label": "confirmation_impact_after_refresh_summary", "cmd": [sys.executable, "build_confirmation_impact.py"]},
        {"label": "redline_actions_after_refresh_summary", "cmd": [sys.executable, "build_redline_actions.py"]},
        {"label": "architecture_audit_after_refresh_summary", "cmd": [sys.executable, "build_architecture_audit.py"]},
        {"label": "next_actions_after_refresh_summary", "cmd": [sys.executable, "build_next_actions.py"]},
        {"label": "project_status_after_refresh_summary", "cmd": [sys.executable, "build_project_status.py"]},
        {"label": "artifact_manifest_after_post_summary", "cmd": [sys.executable, "build_artifact_manifest.py"]},
    ]


def final_consistency_commands() -> list[dict]:
    return [
        {"label": "health_after_post_summary", "cmd": [sys.executable, "validate_library.py"]},
        {"label": "dashboard_after_post_summary", "cmd": [sys.executable, "build_dashboard.py"]},
        {"label": "static_view_validation_after_post_summary", "cmd": [sys.executable, "validate_static_views.py"]},
    ]


def run_command(label: str, cmd: list[str]) -> dict:
    print(f"== {label}: {' '.join(cmd)}")
    completed = subprocess.run(
        cmd,
        cwd=BASE_DIR,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    output = completed.stdout.strip()
    if output:
        print(output)
    return {
        "label": label,
        "cmd": cmd,
        "returncode": completed.returncode,
        "output_tail": output[-4000:],
    }


def snapshot_state() -> dict:
    return {
        "pdf_counts": pdf_counts(),
        "metadata_counts": metadata_counts(),
        "db_mtime_ns": file_mtime_ns(DB_PATH),
        "protected_files": protected_file_stats(),
        "dashboard_bytes": file_size(OUTPUT_DIR / "research_dashboard.html"),
        "health_bytes": file_size(OUTPUT_DIR / "health" / "library_health.json"),
    }


def protected_file_stats() -> dict:
    return {relative_path(path): file_fingerprint(path) for path in PROTECTED_FILES}


def pdf_counts() -> dict:
    counts = {year: count_pdfs(BASE_DIR / f"{year}年") for year in YEARS}
    counts["total"] = sum(counts.values())
    return counts


def metadata_counts() -> dict:
    counts = {}
    for year in YEARS:
        path = OUTPUT_DIR / f"{year}_report_meta.jsonl"
        if not path.exists():
            counts[year] = 0
            continue
        with path.open(encoding="utf-8", errors="replace") as handle:
            counts[year] = sum(1 for line in handle if line.strip())
    counts["total"] = sum(counts.values())
    return counts


def file_mtime_ns(path: Path) -> int | None:
    return path.stat().st_mtime_ns if path.exists() else None


def file_size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def file_fingerprint(path: Path) -> dict:
    if not path.exists():
        return {"exists": False, "size": 0, "mtime_ns": None, "sha256": None}
    stat = path.stat()
    return {"exists": True, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": sha256_file(path)}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def relative_path(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_DIR))
    except ValueError:
        return str(path)


def build_summary(
    started_at: str,
    write_mode: bool,
    decisions: Path,
    before: dict,
    after: dict,
    results: list[dict],
    status: str,
) -> dict:
    command_count = len(results)
    command_ok_rows = sum(1 for result in results if result.get("returncode") == 0)
    command_fail_rows = command_count - command_ok_rows
    post_commands = post_summary_commands() if write_mode else []
    final_commands = final_consistency_commands() if write_mode else []
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "started_at": started_at,
        "status": status,
        "write_mode": write_mode,
        "decisions_file": str(decisions),
        "command_count": command_count,
        "command_ok_rows": command_ok_rows,
        "command_fail_rows": command_fail_rows,
        "post_summary_command_count": len(post_commands),
        "post_summary_command_labels": [item["label"] for item in post_commands],
        "post_summary_commands_file": relative_path(POST_SUMMARY_JSON) if write_mode else "",
        "post_summary_report_file": relative_path(POST_SUMMARY_MD) if write_mode else "",
        "final_consistency_command_count": len(final_commands),
        "final_consistency_command_labels": [item["label"] for item in final_commands],
        "before": before,
        "after": after,
        "db_mtime_changed": before.get("db_mtime_ns") != after.get("db_mtime_ns"),
        "pdf_count_changed": before.get("pdf_counts") != after.get("pdf_counts"),
        "metadata_count_changed": before.get("metadata_counts") != after.get("metadata_counts"),
        "protected_file_changed": before.get("protected_files") != after.get("protected_files"),
        "commands": results,
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "config.py",
            "config/brokers.yaml",
            "config/classification_rules.yaml",
            "config/entities.yaml",
            "classify_reports.py",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "整理后/",
            "rag_data/reports.db",
        ],
    }


def write_post_summary(started_at: str, refresh_summary: dict, results: list[dict], status: str) -> None:
    command_count = len(results)
    command_ok_rows = sum(1 for result in results if result.get("returncode") == 0)
    command_fail_rows = command_count - command_ok_rows
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "started_at": started_at,
        "status": status,
        "main_summary_file": relative_path(SUMMARY_JSON),
        "main_summary_status": refresh_summary.get("status"),
        "command_count": command_count,
        "command_ok_rows": command_ok_rows,
        "command_fail_rows": command_fail_rows,
        "commands": results,
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "config.py",
            "config/brokers.yaml",
            "config/classification_rules.yaml",
            "config/entities.yaml",
            "classify_reports.py",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "整理后/",
            "rag_data/reports.db",
        ],
    }
    write_json(POST_SUMMARY_JSON, payload)
    lines = [
        "# Post-Summary Commands",
        "",
        f"- generated_at: {payload['generated_at']}",
        f"- status: {payload['status']}",
        f"- main_summary_file: {payload['main_summary_file']}",
        f"- commands: {command_ok_rows:,}/{command_count:,} ok / {command_fail_rows:,} fail",
        "",
        "| Step | Return code |",
        "|---|---:|",
    ]
    for result in results:
        lines.append(f"| {result['label']} | {result['returncode']} |")
    POST_SUMMARY_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_summary(summary: dict) -> None:
    REFRESH_DIR.mkdir(parents=True, exist_ok=True)
    write_json(SUMMARY_JSON, summary)
    lines = [
        "# Research Library Refresh",
        "",
        f"- generated_at: {summary['generated_at']}",
        f"- status: {summary['status']}",
        f"- write_mode: {summary['write_mode']}",
        f"- decisions_file: {summary['decisions_file']}",
        f"- commands: {summary.get('command_ok_rows', 0):,}/{summary.get('command_count', len(summary.get('commands', []))):,} ok / {summary.get('command_fail_rows', 0):,} fail",
        f"- post_summary_commands: {summary.get('post_summary_command_count', 0):,}",
        f"- post_summary_commands_file: {summary.get('post_summary_commands_file', '')}",
        f"- final_consistency_commands: {summary.get('final_consistency_command_count', 0):,}",
        f"- db_mtime_changed: {summary['db_mtime_changed']}",
        f"- pdf_count_changed: {summary['pdf_count_changed']}",
        f"- metadata_count_changed: {summary['metadata_count_changed']}",
        f"- protected_file_changed: {summary['protected_file_changed']}",
        "",
        "## Protected Files",
        "",
        "| Path | Exists | Size | SHA-256 before | SHA-256 after | Same |",
        "|---|---:|---:|---|---|---:|",
    ]
    before_files = summary.get("before", {}).get("protected_files", {})
    after_files = summary.get("after", {}).get("protected_files", {})
    for path in sorted(set(before_files) | set(after_files)):
        before = before_files.get(path, {})
        after = after_files.get(path, {})
        lines.append(
            "| "
            f"{path} | "
            f"{bool(before.get('exists'))}/{bool(after.get('exists'))} | "
            f"{before.get('size', 0)}/{after.get('size', 0)} | "
            f"{short_hash(before.get('sha256'))} | "
            f"{short_hash(after.get('sha256'))} | "
            f"{before == after} |"
        )
    lines.extend(
        [
            "",
        "## Commands",
        "",
        "| Step | Return code |",
        "|---|---:|",
        ]
    )
    for result in summary["commands"]:
        lines.append(f"| {result['label']} | {result['returncode']} |")
    SUMMARY_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def short_hash(value: object) -> str:
    text = str(value or "")
    return text[:12] if text else ""


def print_summary(summary: dict) -> None:
    print(
        "refresh="
        f"status={summary['status']} "
        f"write={summary['write_mode']} "
        f"commands={summary.get('command_count', len(summary['commands']))} "
        f"command_fail={summary.get('command_fail_rows', 0)} "
        f"post_summary_commands={summary.get('post_summary_command_count', 0)} "
        f"final_consistency_commands={summary.get('final_consistency_command_count', 0)} "
        f"db_mtime_changed={summary['db_mtime_changed']} "
        f"pdf_count_changed={summary['pdf_count_changed']} "
        f"metadata_count_changed={summary['metadata_count_changed']} "
        f"protected_file_changed={summary['protected_file_changed']}"
    )
    if summary["write_mode"]:
        print(f"summary={SUMMARY_JSON}")


if __name__ == "__main__":
    main()
