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
import json
import os
import stat
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from lib.config_loader import refresh_workflow_config
from lib.generation import (
    GENERATION_ID_ENV,
    create_generation_id,
    current_generation_id,
    inspect_generation_contract,
)
from lib.io_utils import count_pdfs, write_json
from lib.paths import BASE_DIR, DB_PATH, OUTPUT_DIR, YEARS
from lib.redline_watch import RedlineWatcher, current_event_id, watcher_supported

REFRESH_DIR = OUTPUT_DIR / "refresh"
SUMMARY_JSON = REFRESH_DIR / "last_refresh.json"
SUMMARY_MD = REFRESH_DIR / "last_refresh.md"
POST_SUMMARY_JSON = REFRESH_DIR / "post_summary_commands.json"
POST_SUMMARY_MD = REFRESH_DIR / "post_summary_commands.md"
REFRESH_WORKFLOW_EXTERNALIZED = True
REFRESH_SELECTIVE_CONTROLS = True
REFRESH_AFFECTED_CONTROLS = True
REFRESH_STALE_OUTPUT_PLANNING = True
REDLINE_VIOLATION_EXIT_CODE = 86
GENERATION_CONTRACT_EXIT_CODE = 87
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
    parser.add_argument(
        "--generation-id",
        help="Reuse an explicit generation id for a confirmed write-run resume.",
    )
    args = parser.parse_args()
    group = selected_group(args)
    if args.group and group != "dry_run" and not args.write:
        parser.error("--group write/post_summary/final_consistency requires --write because those groups refresh output/")
    if args.group == "dry_run" and args.write:
        parser.error("--write cannot be combined with --group dry_run")
    if args.from_step and (args.affected_by or args.changed_since):
        parser.error("--from-step cannot be combined with --affected-by or --changed-since")
    if args.generation_id and not args.write:
        parser.error("--generation-id requires --write")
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
    if commands and (not redline_sandbox_supported() or not watcher_supported()):
        print("redline=blocked scope=group phase=readiness error=sandbox-exec or FSEvents unavailable")
        raise SystemExit(REDLINE_VIOLATION_EXIT_CODE)
    pending_resume = is_pending_generation_resume(args)
    run_default_followups = (
        args.write
        and args.group is None
        and (args.from_step is None or pending_resume)
        and not affected_selector_requested
        and not args.skip_fresh
    )
    if args.write:
        requested_generation_id = (
            getattr(args, "generation_id", None)
            or current_generation_id()
        ).strip()
        if not run_default_followups and not requested_generation_id:
            raise SystemExit(
                "error: partial write requires --generation-id and an already consistent generation"
            )
        generation_id = requested_generation_id or create_generation_id()
        os.environ[GENERATION_ID_ENV] = generation_id
        if not run_default_followups:
            contract = inspect_generation_contract(
                OUTPUT_DIR,
                expected_generation_id=generation_id,
            )
            if contract["status"] != "ok":
                print(
                    "generation=blocked phase=partial_preflight "
                    f"expected={generation_id} "
                    f"missing={contract['missing_generation_rows']} "
                    f"mismatched={contract['mismatched_generation_rows']} "
                    f"unreadable={contract['unreadable_rows']}"
                )
                raise SystemExit(GENERATION_CONTRACT_EXIT_CODE)
    started_at = datetime.now().isoformat(timespec="seconds")
    guarded_commands = list(commands)
    if run_default_followups:
        guarded_commands.extend(post_summary_commands())
        guarded_commands.extend(final_consistency_commands())
    group_redline_targets = command_redline_targets(guarded_commands)
    redline_event_boundary = current_event_id() if guarded_commands else None
    before = checked_group_snapshot(group_redline_targets, "before")
    results = []

    for item in commands:
        result = run_guarded_command(item, since_event_id=redline_event_boundary)
        results.append(result)
        if result.get("redline_event_boundary") is not None:
            redline_event_boundary = int(result["redline_event_boundary"])
        if result.get("redline_violation") or result["returncode"] != 0:
            failure_after = checked_group_snapshot(group_redline_targets, "command_failure")
            group_redline_violation = protected_files_changed(before, failure_after)
            redline_violation = bool(result.get("redline_violation") or group_redline_violation)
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
                failure_after,
                results,
                "redline_violation" if redline_violation else "failed",
            )
            if args.write:
                write_summary(summary)
            print_summary(summary)
            if group_redline_violation:
                print_group_redline_violation(before, failure_after)
            raise SystemExit(REDLINE_VIOLATION_EXIT_CODE if redline_violation else result["returncode"])

    after = checked_group_snapshot(group_redline_targets, "after")
    group_redline_violation = group_snapshots_changed(before, after)
    status = (
        "redline_violation"
        if group_redline_violation
        else refresh_status(args.write, group_name, args.from_step, selection_mode, len(commands))
    )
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
    if group_redline_violation:
        print_summary(summary)
        print_group_redline_violation(before, after)
        raise SystemExit(REDLINE_VIOLATION_EXIT_CODE)
    if run_default_followups:
        post_group_before = checked_group_snapshot(group_redline_targets, "post_before")
        post_results = []
        for item in post_summary_commands():
            result = run_guarded_command(item, since_event_id=redline_event_boundary)
            post_results.append(result)
            if result.get("redline_event_boundary") is not None:
                redline_event_boundary = int(result["redline_event_boundary"])
            if result.get("redline_violation") or result["returncode"] != 0:
                post_group_after = checked_group_snapshot(group_redline_targets, "post_failure")
                post_group_redline_violation = group_snapshots_changed(post_group_before, post_group_after)
                redline_violation = bool(result.get("redline_violation") or post_group_redline_violation)
                write_post_summary(
                    started_at,
                    summary,
                    post_results,
                    "redline_violation" if redline_violation else "failed",
                )
                if post_group_redline_violation:
                    print_group_redline_violation(post_group_before, post_group_after)
                raise SystemExit(REDLINE_VIOLATION_EXIT_CODE if redline_violation else result["returncode"])
            write_post_summary(started_at, summary, post_results, "running")
        write_post_summary(started_at, summary, post_results, "ok")
        post_group_after = checked_group_snapshot(group_redline_targets, "post_after")
        if group_snapshots_changed(post_group_before, post_group_after):
            write_post_summary(started_at, summary, post_results, "redline_violation")
            print_group_redline_violation(post_group_before, post_group_after)
            raise SystemExit(REDLINE_VIOLATION_EXIT_CODE)
        final_group_before = post_group_after
        for item in final_consistency_commands():
            result = run_guarded_command(item, since_event_id=redline_event_boundary)
            if result.get("redline_event_boundary") is not None:
                redline_event_boundary = int(result["redline_event_boundary"])
            if result.get("redline_violation") or result["returncode"] != 0:
                final_group_after = checked_group_snapshot(group_redline_targets, "final_failure")
                final_group_redline_violation = group_snapshots_changed(final_group_before, final_group_after)
                if final_group_redline_violation:
                    print_group_redline_violation(final_group_before, final_group_after)
                redline_violation = bool(result.get("redline_violation") or final_group_redline_violation)
                raise SystemExit(REDLINE_VIOLATION_EXIT_CODE if redline_violation else result["returncode"])
        final_group_after = checked_group_snapshot(group_redline_targets, "final_after")
        if group_snapshots_changed(final_group_before, final_group_after):
            print_group_redline_violation(final_group_before, final_group_after)
            raise SystemExit(REDLINE_VIOLATION_EXIT_CODE)
        summary["generation_closure_status"] = "complete"
        write_summary(summary)
    elif args.write:
        contract = inspect_generation_contract(
            OUTPUT_DIR,
            expected_generation_id=current_generation_id(),
        )
        if contract["status"] != "ok":
            print(
                "generation=violation phase=partial_acceptance "
                f"expected={current_generation_id()} "
                f"missing={contract['missing_generation_rows']} "
                f"mismatched={contract['mismatched_generation_rows']} "
                f"unreadable={contract['unreadable_rows']}"
            )
            raise SystemExit(GENERATION_CONTRACT_EXIT_CODE)
    print_summary(summary)


def is_pending_generation_resume(args: argparse.Namespace) -> bool:
    generation_id = str(getattr(args, "generation_id", None) or "").strip()
    if not (args.write and args.group is None and args.from_step and generation_id):
        return False
    try:
        payload = json.loads(SUMMARY_JSON.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return (
        isinstance(payload, dict)
        and str(payload.get("generation_id") or "") == generation_id
        and payload.get("generation_closure_status") == "pending"
        and payload.get("write_mode") is True
    )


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


def command_redline_targets(commands: list[dict]) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for command in commands:
        for value in command.get("redline_targets", []):
            target = str(value)
            if target not in seen:
                targets.append(target)
                seen.add(target)
    for path in PROTECTED_FILES:
        target = relative_path(path)
        if target not in seen:
            targets.append(target)
            seen.add(target)
    return targets


def run_guarded_command(
    command: dict,
    base_dir: Path | None = None,
    use_sandbox: bool | None = None,
    since_event_id: int | None = None,
) -> dict:
    """Run one command with sandbox, FSEvents, and fingerprint enforcement."""
    label = str(command["label"])
    cmd = list(command["cmd"])
    targets = list(command.get("redline_targets", []))
    if base_dir is None:
        for path in PROTECTED_FILES:
            target = relative_path(path)
            if target not in targets:
                targets.append(target)
    root = Path(base_dir) if base_dir is not None else BASE_DIR
    sandbox_enabled = redline_sandbox_supported() if use_sandbox is None else use_sandbox
    if use_sandbox is None and (not sandbox_enabled or not watcher_supported()):
        message = "sandbox-exec or FSEvents unavailable; refusing to run without both hard guards"
        print(f"redline=blocked label={label} phase=readiness error={message}")
        return redline_block_result(label, cmd, targets, message, "guard_unavailable")
    execution_cmd = redline_sandbox_command(cmd, targets, root) if sandbox_enabled else cmd
    recursive_directories = not sandbox_enabled

    if sandbox_enabled:
        try:
            with RedlineWatcher(targets, root, since_event_id=since_event_id) as watcher:
                return run_guarded_command_body(
                    label,
                    cmd,
                    execution_cmd,
                    targets,
                    root,
                    recursive_directories,
                    watcher,
                    reset_watcher=since_event_id is None,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            message = f"FSEvents redline guard failed for {label}: {exc}"
            print(f"redline=blocked label={label} phase=watcher error={exc}")
            return redline_block_result(label, cmd, targets, message, "watcher_error")

    return run_guarded_command_body(
        label,
        cmd,
        execution_cmd,
        targets,
        root,
        recursive_directories,
        watcher=None,
        reset_watcher=False,
    )


def run_guarded_command_body(
    label: str,
    cmd: list[str],
    execution_cmd: list[str],
    targets: list[str],
    root: Path,
    recursive_directories: bool,
    watcher: RedlineWatcher | None,
    reset_watcher: bool,
) -> dict:
    enforcement = "sandbox_fsevents_and_fingerprint" if watcher else "recursive_fingerprint"
    if watcher and not reset_watcher:
        raw_event_paths, _ = watcher.settled_snapshot()
        event_paths = redline_event_labels(raw_event_paths, root)
        if event_paths:
            message = "protected target changed before command execution"
            print(
                f"redline=violation label={label} phase=before "
                f"changed_count={len(event_paths)} sample={format_changed_path_sample(event_paths)}"
            )
            return redline_block_result(
                label,
                cmd,
                targets,
                message,
                "violation",
                changed_targets=event_paths,
                enforcement=enforcement,
            )

    try:
        before = snapshot_redline_targets(
            targets,
            base_dir=root,
            recursive_directories=recursive_directories,
        )
    except OSError as exc:
        message = f"redline snapshot failed before {label}: {exc}"
        print(f"redline=blocked label={label} phase=before error={exc}")
        return redline_block_result(label, cmd, targets, message, "snapshot_error", enforcement=enforcement)

    if watcher and reset_watcher:
        watcher.reset()

    result = run_command(label, execution_cmd)
    result["cmd"] = cmd
    if execution_cmd != cmd:
        result["execution_cmd"] = execution_cmd
    child_returncode = result["returncode"]
    try:
        after = snapshot_redline_targets(
            targets,
            base_dir=root,
            recursive_directories=recursive_directories,
        )
    except OSError as exc:
        message = f"redline snapshot failed after {label}: {exc}"
        print(f"redline=violation label={label} phase=after error={exc}")
        result.update(
            {
                "returncode": REDLINE_VIOLATION_EXIT_CODE,
                "child_returncode": child_returncode,
                "output_tail": f"{result.get('output_tail', '')}\n{message}"[-4000:],
                "redline_check_status": "snapshot_error",
                "redline_targets": targets,
                "redline_before": before,
                "redline_after": {},
                "redline_changed_targets": [],
                "redline_violation": True,
                "redline_error": str(exc),
                "redline_event_paths": [],
                "redline_enforcement": enforcement,
            }
        )
        return result

    event_boundary = None
    if watcher:
        raw_event_paths, event_boundary = watcher.settled_snapshot()
        observed_event_paths = redline_event_labels(raw_event_paths, root)
    else:
        observed_event_paths = []
    event_paths = [
        path
        for path in observed_event_paths
        if path not in before or before.get(path) != after.get(path)
    ]
    fingerprint_changed_targets = changed_fingerprint_paths(before, after)
    # sandbox-exec may emit a write event for a denied open/write attempt.  A
    # non-zero child with no fingerprint change is not itself a redline
    # mutation; real external changes still produce a fingerprint delta or a
    # zero-return child and are retained.
    if child_returncode != 0 and not fingerprint_changed_targets:
        event_paths = []
    changed_targets = sorted(set(fingerprint_changed_targets) | set(event_paths))
    violation = bool(changed_targets)
    if violation:
        print(
            f"redline=violation label={label} changed_count={len(changed_targets)} "
            f"sample={format_changed_path_sample(changed_targets)}"
        )
        result["returncode"] = REDLINE_VIOLATION_EXIT_CODE
    result.update(
        {
            "child_returncode": child_returncode,
            "redline_check_status": "violation" if violation else "ok",
            "redline_targets": targets,
            "redline_before": before,
            "redline_after": after,
            "redline_changed_targets": changed_targets,
            "redline_violation": violation,
            "redline_error": "",
            "redline_event_paths": event_paths,
            "redline_observed_event_paths": observed_event_paths,
            "redline_event_boundary": event_boundary,
            "redline_enforcement": enforcement,
        }
    )
    return result


def redline_block_result(
    label: str,
    cmd: list[str],
    targets: list[str],
    message: str,
    status: str,
    *,
    before: dict | None = None,
    after: dict | None = None,
    changed_targets: list[str] | None = None,
    enforcement: str = "unavailable",
) -> dict:
    changed_targets = changed_targets or []
    return {
        "label": label,
        "cmd": cmd,
        "returncode": REDLINE_VIOLATION_EXIT_CODE,
        "child_returncode": None,
        "output_tail": message[-4000:],
        "redline_check_status": status,
        "redline_targets": targets,
        "redline_before": before or {},
        "redline_after": after or {},
        "redline_changed_targets": changed_targets,
        "redline_violation": True,
        "redline_error": message,
        "redline_event_paths": changed_targets,
        "redline_enforcement": enforcement,
    }


def redline_event_labels(paths: list[str], base_dir: Path) -> list[str]:
    root = Path(os.path.realpath(base_dir))
    labels = []
    for value in paths:
        path = Path(value)
        try:
            label = path.relative_to(root).as_posix()
        except ValueError:
            label = path.as_posix()
        labels.append(label)
    return sorted(set(labels))


def format_changed_path_sample(paths: list[str], limit: int = 8) -> str:
    sample = paths[:limit]
    suffix = f",...(+{len(paths) - limit})" if len(paths) > limit else ""
    return ",".join(sample) + suffix


def redline_sandbox_supported() -> bool:
    sandbox_exec = Path("/usr/bin/sandbox-exec")
    return sys.platform == "darwin" and sandbox_exec.is_file() and os.access(sandbox_exec, os.X_OK)


def redline_sandbox_command(cmd: list[str], targets: list[str], base_dir: Path) -> list[str]:
    rules = ["(version 1)", "(allow default)"]
    for value in targets:
        path = Path(value)
        if not path.is_absolute():
            path = base_dir / path
        canonical = Path(os.path.realpath(path))
        path_filter = "subpath" if path.is_dir() or str(value).endswith("/") else "literal"
        rules.append(f"(deny file-write* ({path_filter} {sandbox_string(canonical.as_posix())}))")
    profile = " ".join(rules)
    return ["/usr/bin/sandbox-exec", "-p", profile, *cmd]


def sandbox_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def snapshot_redline_targets(
    targets: list[str],
    base_dir: Path | None = None,
    recursive_directories: bool = True,
) -> dict:
    root = Path(base_dir) if base_dir is not None else BASE_DIR
    snapshots: dict[str, dict] = {}
    for value in targets:
        path = Path(value)
        if not path.is_absolute():
            path = root / path
        key = redline_path_label(path, root)
        snapshots[key] = redline_path_fingerprint(path, recursive_directories=recursive_directories)
    return snapshots


def redline_path_label(path: Path, base_dir: Path) -> str:
    try:
        return path.relative_to(base_dir).as_posix()
    except ValueError:
        return path.as_posix()


def redline_path_fingerprint(path: Path, recursive_directories: bool = True) -> dict:
    try:
        path_stat = path.lstat()
    except FileNotFoundError:
        return {
            "exists": False,
            "type": "missing",
            "size": 0,
            "mtime_ns": None,
            "entry_count": 0,
            "sha256": None,
        }
    if stat.S_ISDIR(path_stat.st_mode):
        if recursive_directories:
            return redline_directory_fingerprint(path, path_stat)
        return {
            "exists": True,
            "type": "directory",
            "size": None,
            "mtime_ns": None,
            "mode": path_stat.st_mode,
            "entry_count": None,
            "sha256": None,
            "fingerprint_mode": "root_lstat_with_sandbox",
        }
    if stat.S_ISREG(path_stat.st_mode):
        return {
            "exists": True,
            "type": "file",
            "size": path_stat.st_size,
            "mtime_ns": path_stat.st_mtime_ns,
            "entry_count": 1,
            "sha256": None,
            "fingerprint_mode": "lstat_metadata",
        }
    if stat.S_ISLNK(path_stat.st_mode):
        target = os.readlink(path)
        return {
            "exists": True,
            "type": "symlink",
            "size": path_stat.st_size,
            "mtime_ns": path_stat.st_mtime_ns,
            "entry_count": 1,
            "sha256": hashlib.sha256(os.fsencode(target)).hexdigest(),
            "link_target": target,
        }
    return {
        "exists": True,
        "type": "other",
        "size": path_stat.st_size,
        "mtime_ns": path_stat.st_mtime_ns,
        "entry_count": 1,
        "sha256": None,
    }


def redline_directory_fingerprint(path: Path, root_stat: os.stat_result | None = None) -> dict:
    """Fingerprint a tree from lstat metadata without reading large PDF bodies."""
    root_stat = root_stat or path.lstat()
    digest = hashlib.sha256()
    entry_count = 0
    total_file_bytes = 0

    def visit(directory: Path, relative_dir: Path) -> None:
        nonlocal entry_count, total_file_bytes
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
        for entry in entries:
            if ignored_runtime_entry(entry.name):
                continue
            entry_path = Path(entry.path)
            relative_path_value = relative_dir / entry.name
            entry_stat = entry.stat(follow_symlinks=False)
            kind = redline_entry_kind(entry_stat.st_mode)
            link_target = os.readlink(entry_path) if kind == "symlink" else ""
            update_tree_digest(
                digest,
                (
                    relative_path_value.as_posix(),
                    kind,
                    entry_stat.st_mode,
                    entry_stat.st_size,
                    entry_stat.st_mtime_ns,
                    link_target,
                ),
            )
            entry_count += 1
            if kind == "file":
                total_file_bytes += entry_stat.st_size
            elif kind == "directory":
                visit(entry_path, relative_path_value)

    update_tree_digest(
        digest,
        (".", "directory", root_stat.st_mode, ""),
    )
    visit(path, Path())
    return {
        "exists": True,
        "type": "directory",
        "size": total_file_bytes,
        "mtime_ns": None,
        "mode": root_stat.st_mode,
        "entry_count": entry_count,
        "total_file_bytes": total_file_bytes,
        "sha256": digest.hexdigest(),
        "fingerprint_mode": "recursive_content_identity",
    }


def ignored_runtime_entry(name: str) -> bool:
    return name.startswith("._") or name in {
        ".DS_Store",
        "__pycache__",
        ".accelerate",
        ".workbuddy",
    }


def redline_entry_kind(mode: int) -> str:
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "other"


def update_tree_digest(digest: object, values: tuple[object, ...]) -> None:
    encoded = "\0".join(str(value) for value in values).encode("utf-8", errors="surrogateescape")
    digest.update(len(encoded).to_bytes(8, byteorder="big"))
    digest.update(encoded)


def changed_fingerprint_paths(before: dict, after: dict) -> list[str]:
    return [path for path in sorted(set(before) | set(after)) if before.get(path) != after.get(path)]


def protected_files_changed(before: dict, after: dict) -> bool:
    return bool(
        changed_fingerprint_paths(
            before.get("protected_files", {}),
            after.get("protected_files", {}),
        )
    )


def group_snapshots_changed(before: dict, after: dict) -> bool:
    return protected_files_changed(before, after) or bool(
        changed_fingerprint_paths(
            before.get("redline_targets", {}),
            after.get("redline_targets", {}),
        )
    )


def print_group_redline_violation(before: dict, after: dict) -> None:
    protected_changed = changed_fingerprint_paths(
        before.get("protected_files", {}),
        after.get("protected_files", {}),
    )
    target_changed = changed_fingerprint_paths(
        before.get("redline_targets", {}),
        after.get("redline_targets", {}),
    )
    changed = [*(f"protected:{path}" for path in protected_changed), *(f"target:{path}" for path in target_changed)]
    print(f"redline=violation scope=group changed={','.join(changed)}")


def snapshot_state() -> dict:
    return {
        "pdf_counts": pdf_counts(),
        "metadata_counts": metadata_counts(),
        "db_mtime_ns": file_mtime_ns(DB_PATH),
        "protected_files": protected_file_stats(),
        "dashboard_bytes": file_size(OUTPUT_DIR / "research_dashboard.html"),
        "health_bytes": file_size(OUTPUT_DIR / "health" / "library_health.json"),
    }


def checked_group_snapshot(targets: list[str], phase: str) -> dict:
    """Take the state and complete redline snapshot, mapping I/O loss to 86."""

    try:
        state = snapshot_state()
        state["redline_targets"] = snapshot_redline_targets(targets)
        return state
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"redline=violation scope=group phase={phase} error={exc}")
        raise SystemExit(REDLINE_VIOLATION_EXIT_CODE) from None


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
        "generation_id": current_generation_id(),
        "generation_closure_required": include_followup_commands,
        "generation_closure_status": "pending" if include_followup_commands else "partial",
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
        "redline_target_changed": before.get("redline_targets", {}) != after.get("redline_targets", {}),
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
        "generation_id": current_generation_id(),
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
        f"- generation_id: {payload.get('generation_id', '')}",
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
        f"- generation_id: {summary.get('generation_id', '')}",
        f"- generation_closure_status: {summary.get('generation_closure_status', '')}",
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
        f"- redline_target_changed: {summary.get('redline_target_changed', False)}",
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
        f"generation={summary.get('generation_id', '')} "
        f"closure={summary.get('generation_closure_status', '')} "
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
        f"protected_file_changed={summary['protected_file_changed']} "
        f"redline_target_changed={summary.get('redline_target_changed', False)}"
    )
    if summary.get("summary_file"):
        print(f"summary={BASE_DIR / summary['summary_file']}")


if __name__ == "__main__":
    main()
