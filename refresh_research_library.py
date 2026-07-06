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
from collections import Counter
from datetime import datetime
from pathlib import Path

from lib.config_loader import refresh_workflow_config
from lib.io_utils import count_pdfs, write_json
from lib.paths import BASE_DIR, DB_PATH, OUTPUT_DIR, YEARS

REFRESH_DIR = OUTPUT_DIR / "refresh"
SUMMARY_JSON = REFRESH_DIR / "last_refresh.json"
SUMMARY_MD = REFRESH_DIR / "last_refresh.md"
POST_SUMMARY_JSON = REFRESH_DIR / "post_summary_commands.json"
POST_SUMMARY_MD = REFRESH_DIR / "post_summary_commands.md"
REFRESH_WORKFLOW_EXTERNALIZED = True
REFRESH_SELECTIVE_CONTROLS = True
REFRESH_AFFECTED_CONTROLS = True
REFRESH_STALE_OUTPUT_PLANNING = True
WORKFLOW_GROUPS = ("dry_run", "write", "post_summary", "final_consistency")
PROTECTED_FILES = [
    BASE_DIR / "config.py",
    BASE_DIR / "config" / "brokers.yaml",
    BASE_DIR / "config" / "classification_rules.yaml",
    BASE_DIR / "config" / "entities.yaml",
    BASE_DIR / "config" / "refresh_workflow.yaml",
    BASE_DIR / "classify_reports.py",
    OUTPUT_DIR / "2025_report_meta.jsonl",
    OUTPUT_DIR / "2026_report_meta.jsonl",
    DB_PATH,
]

PYTHON_FILES = refresh_workflow_config().python_files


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
    parser.add_argument(
        "--group",
        choices=WORKFLOW_GROUPS,
        help="Run one manifest group only. Defaults to dry_run, or write when --write is set.",
    )
    parser.add_argument(
        "--from-step",
        help="Start at this command label within the selected group, useful for safe resume after a failed step.",
    )
    parser.add_argument(
        "--affected-by",
        action="append",
        default=[],
        metavar="PATH",
        help="Start at the first command whose manifest inputs/outputs match PATH. Repeat for multiple paths.",
    )
    parser.add_argument(
        "--changed-since",
        metavar="GIT_REF",
        help="Use git diff --name-only GIT_REF as affected paths and start at the first matching command.",
    )
    parser.add_argument(
        "--skip-fresh",
        action="store_true",
        help="Skip leading selected commands whose declared outputs are newer than their declared inputs.",
    )
    args = parser.parse_args()
    group = selected_group(args)
    if args.group and group != "dry_run" and not args.write:
        parser.error("--group write/post_summary/final_consistency requires --write because those groups refresh output/")
    if args.group == "dry_run" and args.write:
        parser.error("--write cannot be combined with --group dry_run")
    if args.from_step and (args.affected_by or args.changed_since):
        parser.error("--from-step cannot be combined with --affected-by or --changed-since")
    return args


def main() -> None:
    args = parse_args()
    group_name = selected_group(args)
    affected_paths = collect_affected_paths(args)
    affected_selector_requested = bool(args.affected_by or args.changed_since)
    try:
        commands, skipped_command_labels, available_command_count, selection_mode = select_workflow_commands(
            group_name,
            args.decisions,
            args.from_step,
            affected_paths,
            affected_selector_requested,
        )
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None
    stale_plan = build_stale_plan(commands)
    stale_skipped_command_labels: list[str] = []
    if args.skip_fresh:
        commands, stale_skipped_command_labels, stale_plan = select_stale_commands(commands, stale_plan)
        skipped_command_labels = skipped_command_labels + stale_skipped_command_labels
    run_default_followups = (
        args.write
        and args.group is None
        and args.from_step is None
        and not affected_selector_requested
        and not args.skip_fresh
    )
    started_at = datetime.now().isoformat(timespec="seconds")
    before = snapshot_state()
    results = []

    for item in commands:
        result = run_command(item["label"], item["cmd"])
        results.append(result)
        if result["returncode"] != 0:
            summary = build_summary(
                started_at,
                args.write,
                args.decisions,
                group_name,
                args.from_step,
                selection_mode,
                affected_paths,
                args.changed_since,
                args.skip_fresh,
                stale_plan,
                stale_skipped_command_labels,
                available_command_count,
                skipped_command_labels,
                run_default_followups,
                before,
                snapshot_state(),
                results,
                "failed",
            )
            if args.write:
                write_summary(summary)
            print_summary(summary)
            raise SystemExit(result["returncode"])

    after = snapshot_state()
    status = refresh_status(args.write, group_name, args.from_step, selection_mode, len(commands))
    summary = build_summary(
        started_at,
        args.write,
        args.decisions,
        group_name,
        args.from_step,
        selection_mode,
        affected_paths,
        args.changed_since,
        args.skip_fresh,
        stale_plan,
        stale_skipped_command_labels,
        available_command_count,
        skipped_command_labels,
        run_default_followups,
        before,
        after,
        results,
        status,
    )
    if args.write and results:
        write_summary(summary)
    if run_default_followups:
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


def selected_group(args: argparse.Namespace) -> str:
    if args.group:
        return args.group
    return "write" if args.write else "dry_run"


def collect_affected_paths(args: argparse.Namespace) -> list[str]:
    affected_paths = list(args.affected_by or [])
    if args.changed_since:
        affected_paths.extend(changed_paths_since(args.changed_since))
    return normalize_affected_paths(affected_paths)


def changed_paths_since(ref: str) -> list[str]:
    completed = subprocess.run(
        ["git", "diff", "--name-only", ref, "--"],
        cwd=BASE_DIR,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if completed.returncode != 0:
        raise ValueError(f"Unable to read git diff for --changed-since {ref}: {completed.stdout.strip()}")
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def normalize_affected_paths(paths: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for value in paths:
        text = normalize_workflow_path(value)
        if text and text not in seen:
            normalized.append(text)
            seen.add(text)
    return normalized


def select_workflow_commands(
    group_name: str,
    decisions: Path,
    from_step: str | None,
    affected_paths: list[str] | None = None,
    affected_selector_requested: bool = False,
) -> tuple[list[dict], list[str], int, str]:
    commands = workflow_commands(group_name, decisions)
    if not from_step:
        affected_paths = affected_paths or []
        if affected_selector_requested and not affected_paths:
            return [], [command["label"] for command in commands], len(commands), "affected"
        if affected_paths:
            index = first_affected_command_index(commands, affected_paths)
            if index is None:
                paths = ", ".join(affected_paths)
                raise ValueError(f"No commands in group {group_name} match affected paths: {paths}")
            return commands[index:], [command["label"] for command in commands[:index]], len(commands), "affected"
        return commands, [], len(commands), "default"

    for index, item in enumerate(commands):
        if item["label"] == from_step:
            return commands[index:], [command["label"] for command in commands[:index]], len(commands), "from_step"
    labels = ", ".join(command["label"] for command in commands)
    raise ValueError(f"Unknown --from-step for group {group_name}: {from_step}. Available labels: {labels}")


def first_affected_command_index(commands: list[dict], affected_paths: list[str]) -> int | None:
    for index, command in enumerate(commands):
        metadata_paths = list(command.get("outputs", []))
        if any(workflow_path_matches(metadata_path, affected_path) for metadata_path in metadata_paths for affected_path in affected_paths):
            return index
    for index, command in enumerate(commands):
        metadata_paths = list(command.get("inputs", []))
        if any(workflow_path_matches(metadata_path, affected_path) for metadata_path in metadata_paths for affected_path in affected_paths):
            return index
    return None


def build_stale_plan(commands: list[dict]) -> list[dict]:
    return [stale_plan_row(command) for command in commands]


def select_stale_commands(commands: list[dict], stale_plan: list[dict] | None = None) -> tuple[list[dict], list[str], list[dict]]:
    plan = stale_plan or build_stale_plan(commands)
    selected: list[dict] = []
    skipped: list[str] = []
    force_downstream = False
    planned_rows: list[dict] = []
    for command, row in zip(commands, plan, strict=True):
        row = dict(row)
        if row["status"] == "fresh" and not force_downstream:
            row["action"] = "skip_fresh"
            skipped.append(str(command["label"]))
        else:
            row["action"] = "run"
            if force_downstream and row["status"] == "fresh":
                row["reason"] = "upstream_scheduled"
            selected.append(command)
            if row["status"] in {"stale", "missing_output", "missing_input"}:
                force_downstream = True
        planned_rows.append(row)
    return selected, skipped, planned_rows


def stale_plan_row(command: dict) -> dict:
    input_paths = resolve_workflow_paths(command.get("inputs", []))
    output_paths = resolve_workflow_paths(command.get("outputs", []))
    input_stats = [workflow_path_stat(path) for path in input_paths]
    output_stats = [workflow_path_stat(path) for path in output_paths]
    missing_inputs = [stat["path"] for stat in input_stats if not stat["exists"]]
    missing_outputs = [stat["path"] for stat in output_stats if not stat["exists"]]
    existing_input_mtimes = [stat["newest_mtime_ns"] for stat in input_stats if stat["newest_mtime_ns"] is not None]
    existing_output_oldest_mtimes = [stat["oldest_mtime_ns"] for stat in output_stats if stat["oldest_mtime_ns"] is not None]
    existing_output_newest_mtimes = [stat["newest_mtime_ns"] for stat in output_stats if stat["newest_mtime_ns"] is not None]
    newest_input = max(existing_input_mtimes) if existing_input_mtimes else None
    oldest_output = min(existing_output_oldest_mtimes) if existing_output_oldest_mtimes else None
    newest_output = max(existing_output_newest_mtimes) if existing_output_newest_mtimes else None
    status = "fresh"
    reason = "outputs_current"
    if not output_paths:
        status = "no_outputs"
        reason = "no_declared_outputs"
    elif missing_inputs:
        status = "missing_input"
        reason = "missing_declared_inputs"
    elif missing_outputs:
        status = "missing_output"
        reason = "missing_declared_outputs"
    elif newest_input is not None and newest_output is not None and newest_input > newest_output:
        status = "stale"
        reason = "newer_declared_input"
    return {
        "label": str(command.get("label", "")),
        "status": status,
        "reason": reason,
        "action": "run",
        "input_count": len(input_paths),
        "output_count": len(output_paths),
        "missing_inputs": missing_inputs,
        "missing_outputs": missing_outputs,
        "newest_input_mtime_ns": newest_input,
        "newest_output_mtime_ns": newest_output,
        "oldest_output_mtime_ns": oldest_output,
    }


def resolve_workflow_paths(values: list[str]) -> list[Path]:
    paths: list[Path] = []
    for value in values:
        text = normalize_workflow_path(str(value))
        if not text:
            continue
        if text == "{python_files}":
            paths.extend(BASE_DIR / normalize_workflow_path(path) for path in PYTHON_FILES)
            continue
        path = Path(text)
        paths.append(path if path.is_absolute() else BASE_DIR / path)
    return paths


def workflow_path_stat(path: Path) -> dict:
    if not path.exists():
        return {"path": relative_path(path), "exists": False, "newest_mtime_ns": None, "oldest_mtime_ns": None}
    mtimes = workflow_path_mtimes(path)
    return {
        "path": relative_path(path),
        "exists": True,
        "newest_mtime_ns": max(mtimes) if mtimes else path.stat().st_mtime_ns,
        "oldest_mtime_ns": min(mtimes) if mtimes else path.stat().st_mtime_ns,
    }


def workflow_path_mtimes(path: Path) -> list[int]:
    if path.is_file():
        return [path.stat().st_mtime_ns]
    if path.is_dir():
        mtimes: list[int] = []
        for child in path.rglob("*"):
            if child.name == ".DS_Store" or child.name.startswith("._"):
                continue
            try:
                if child.is_file():
                    mtimes.append(child.stat().st_mtime_ns)
            except OSError:
                continue
        return mtimes or [path.stat().st_mtime_ns]
    return [path.stat().st_mtime_ns]


def workflow_path_matches(metadata_path: str, affected_path: str) -> bool:
    metadata = normalize_workflow_path(metadata_path)
    affected = normalize_workflow_path(affected_path)
    if not metadata or not affected:
        return False
    if metadata == "{python_files}":
        return any(normalize_workflow_path(path) == affected for path in PYTHON_FILES)
    if metadata == affected:
        return True
    metadata_dir = metadata if metadata.endswith("/") else f"{metadata}/"
    affected_dir = affected if affected.endswith("/") else f"{affected}/"
    return affected.startswith(metadata_dir) or metadata.startswith(affected_dir)


def normalize_workflow_path(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("{") and text.endswith("}"):
        return text
    path = Path(text)
    if path.is_absolute():
        try:
            text = path.resolve().relative_to(BASE_DIR).as_posix()
        except ValueError:
            text = path.as_posix()
    else:
        text = path.as_posix()
    if text.startswith("./"):
        text = text[2:]
    return text


def refresh_status(write_mode: bool, group_name: str, from_step: str | None, selection_mode: str, command_count: int) -> str:
    if command_count == 0:
        return "no_changes"
    if group_name == "dry_run":
        return "dry_run_ok" if selection_mode == "default" else "partial_dry_run_ok"
    if group_name == "write" and not from_step and selection_mode == "default":
        return "written"
    return "partial_written" if write_mode else "partial_dry_run_ok"



def dry_run_commands(decisions: Path) -> list[dict]:
    return workflow_commands("dry_run", decisions)


def write_commands(decisions: Path) -> list[dict]:
    return workflow_commands("write", decisions)


def post_summary_commands() -> list[dict]:
    return workflow_commands("post_summary")


def final_consistency_commands() -> list[dict]:
    return workflow_commands("final_consistency")


def workflow_commands(group_name: str, decisions: Path | None = None) -> list[dict]:
    workflow = refresh_workflow_config()
    try:
        templates = workflow.command_groups[group_name]
    except KeyError as exc:
        raise ValueError(f"Unknown refresh workflow group: {group_name}") from exc
    return [
        {
            "label": str(template["label"]),
            "cmd": expand_command_template(template["cmd"], workflow.python_files, decisions),
            "inputs": expand_metadata_template(template.get("inputs", []), decisions),
            "outputs": list(template.get("outputs", [])),
            "redline_targets": list(template.get("redline_targets", [])),
        }
        for template in templates
    ]


def expand_command_template(cmd_template: object, python_files: list[str], decisions: Path | None = None) -> list[str]:
    if not isinstance(cmd_template, list):
        raise ValueError("Refresh workflow command template must be a list")
    expanded: list[str] = []
    for part in cmd_template:
        if part == "{python}":
            expanded.append(sys.executable)
        elif part == "{python_files}":
            expanded.extend(python_files)
        elif part == "{decisions}":
            if decisions is None:
                raise ValueError("Refresh workflow command uses {decisions} without a decisions path")
            expanded.append(str(decisions))
        else:
            expanded.append(str(part))
    return expanded


def expand_metadata_template(values: object, decisions: Path | None = None) -> list[str]:
    if not isinstance(values, list):
        raise ValueError("Refresh workflow metadata template must be a list")
    expanded: list[str] = []
    for value in values:
        if value == "{decisions}":
            if decisions is None:
                raise ValueError("Refresh workflow metadata uses {decisions} without a decisions path")
            expanded.append(str(decisions))
        else:
            expanded.append(str(value))
    return expanded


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
    selected_command_group: str,
    from_step: str | None,
    selection_mode: str,
    affected_paths: list[str],
    changed_since: str | None,
    skip_fresh: bool,
    stale_plan: list[dict],
    stale_skipped_command_labels: list[str],
    available_command_count: int,
    skipped_command_labels: list[str],
    include_followup_commands: bool,
    before: dict,
    after: dict,
    results: list[dict],
    status: str,
) -> dict:
    command_count = len(results)
    command_ok_rows = sum(1 for result in results if result.get("returncode") == 0)
    command_fail_rows = command_count - command_ok_rows
    stale_status_counts = Counter(row.get("status", "") for row in stale_plan)
    stale_action_counts = Counter(row.get("action", "") for row in stale_plan)
    post_commands = post_summary_commands() if include_followup_commands else []
    final_commands = final_consistency_commands() if include_followup_commands else []
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "started_at": started_at,
        "status": status,
        "write_mode": write_mode,
        "decisions_file": str(decisions),
        "selected_command_group": selected_command_group,
        "from_step": from_step or "",
        "selection_mode": selection_mode,
        "affected_paths": affected_paths,
        "changed_since": changed_since or "",
        "skip_fresh": skip_fresh,
        "stale_plan_count": len(stale_plan),
        "stale_status_counts": dict(stale_status_counts),
        "stale_action_counts": dict(stale_action_counts),
        "stale_skipped_command_count": len(stale_skipped_command_labels),
        "stale_skipped_command_labels": stale_skipped_command_labels,
        "summary_written": bool(write_mode and command_count),
        "summary_file": relative_path(SUMMARY_JSON) if write_mode and command_count else "",
        "available_command_count": available_command_count,
        "skipped_command_count": len(skipped_command_labels),
        "skipped_command_labels": skipped_command_labels,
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
        "stale_plan": stale_plan,
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "config.py",
            "config/brokers.yaml",
            "config/classification_rules.yaml",
            "config/entities.yaml",
            "config/refresh_workflow.yaml",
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
            "config/refresh_workflow.yaml",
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
        f"- selected_command_group: {summary.get('selected_command_group', '')}",
        f"- from_step: {summary.get('from_step', '')}",
        f"- selection_mode: {summary.get('selection_mode', '')}",
        f"- changed_since: {summary.get('changed_since', '')}",
        f"- affected_paths: {len(summary.get('affected_paths', [])):,}",
        f"- skip_fresh: {summary.get('skip_fresh', False)}",
        f"- stale_skipped_commands: {summary.get('stale_skipped_command_count', 0):,}",
        f"- summary_written: {summary.get('summary_written', False)}",
        f"- skipped_commands: {summary.get('skipped_command_count', 0):,}/{summary.get('available_command_count', summary.get('command_count', 0)):,}",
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
    if summary.get("stale_plan"):
        lines.extend(
            [
                "",
                "## Stale Plan",
                "",
                "| Step | Status | Action | Reason |",
                "|---|---|---|---|",
            ]
        )
        for row in summary["stale_plan"]:
            lines.append(f"| {row['label']} | {row['status']} | {row['action']} | {row['reason']} |")
    SUMMARY_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def short_hash(value: object) -> str:
    text = str(value or "")
    return text[:12] if text else ""


def print_summary(summary: dict) -> None:
    print(
        "refresh="
        f"status={summary['status']} "
        f"write={summary['write_mode']} "
        f"group={summary.get('selected_command_group', '')} "
        f"selection={summary.get('selection_mode', '')} "
        f"from_step={summary.get('from_step', '')} "
        f"affected={len(summary.get('affected_paths', []))} "
        f"skip_fresh={summary.get('skip_fresh', False)} "
        f"stale_skipped={summary.get('stale_skipped_command_count', 0)} "
        f"skipped={summary.get('skipped_command_count', 0)} "
        f"commands={summary.get('command_count', len(summary['commands']))} "
        f"command_fail={summary.get('command_fail_rows', 0)} "
        f"post_summary_commands={summary.get('post_summary_command_count', 0)} "
        f"final_consistency_commands={summary.get('final_consistency_command_count', 0)} "
        f"db_mtime_changed={summary['db_mtime_changed']} "
        f"pdf_count_changed={summary['pdf_count_changed']} "
        f"metadata_count_changed={summary['metadata_count_changed']} "
        f"protected_file_changed={summary['protected_file_changed']}"
    )
    if summary.get("summary_file"):
        print(f"summary={BASE_DIR / summary['summary_file']}")


if __name__ == "__main__":
    main()
