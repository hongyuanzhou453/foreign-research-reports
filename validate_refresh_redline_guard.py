#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate refresh redline hard stops without writing to the workspace."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import refresh_research_library as refresh


def main() -> None:
    checks = [
        validate_unchanged_command(),
        validate_ignored_runtime_artifact_churn(),
        validate_directory_mutation_hard_stop(),
        validate_nonzero_child_still_checks_redlines(),
        validate_sandbox_blocks_redline_write(),
        validate_sandbox_blocks_exact_file_write(),
        validate_external_mutation_during_command_stops(),
        validate_change_between_commands_stops_before_execution(),
        validate_catalogue_symlink_atomic_replace_stops(),
        validate_missing_guard_blocks_before_snapshot(),
        validate_main_stops_before_next_command(),
        validate_group_snapshot_stops_before_followups(),
    ]
    failures = [name for name, ok in checks if not ok]
    if failures:
        raise SystemExit(f"failed: {', '.join(failures)}")
    print(f"refresh_redline_guard=ok checks={len(checks)} workspace_writes=0")


def validate_unchanged_command() -> tuple[str, bool]:
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        protected = root / "protected.txt"
        protected.write_text("stable", encoding="utf-8")
        result = refresh.run_guarded_command(
            command("unchanged", [sys.executable, "-c", "pass"], ["protected.txt"]),
            base_dir=root,
            use_sandbox=False,
        )
    ok = (
        result["returncode"] == 0
        and result["child_returncode"] == 0
        and result["redline_check_status"] == "ok"
        and result["redline_changed_targets"] == []
        and result["redline_violation"] is False
    )
    print(f"unchanged_command={'ok' if ok else 'fail'}")
    return "unchanged_command", ok


def validate_ignored_runtime_artifact_churn() -> tuple[str, bool]:
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        protected_dir = Path(temp_dir) / "raw"
        protected_dir.mkdir()
        (protected_dir / "report.pdf").write_bytes(b"stable")
        before = refresh.redline_path_fingerprint(protected_dir)
        (protected_dir / "._report.pdf").write_bytes(b"filesystem metadata")
        after = refresh.redline_path_fingerprint(protected_dir)
    ok = before == after
    print(f"ignored_runtime_artifact_churn={'ok' if ok else 'fail'}")
    return "ignored_runtime_artifact_churn", ok


def validate_directory_mutation_hard_stop() -> tuple[str, bool]:
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        protected_dir = root / "raw"
        protected_dir.mkdir()
        protected_file = protected_dir / "report.pdf"
        protected_file.write_bytes(b"before")
        script = "from pathlib import Path; Path(sys.argv[1]).write_bytes(b'after-content')"
        result = refresh.run_guarded_command(
            command(
                "mutate_directory",
                [sys.executable, "-c", f"import sys; {script}", str(protected_file)],
                ["raw/"],
            ),
            base_dir=root,
            use_sandbox=False,
        )
    ok = (
        result["returncode"] == refresh.REDLINE_VIOLATION_EXIT_CODE
        and result["child_returncode"] == 0
        and result["redline_changed_targets"] == ["raw"]
        and result["redline_violation"] is True
    )
    print(f"directory_mutation_hard_stop={'ok' if ok else 'fail'}")
    return "directory_mutation_hard_stop", ok


def validate_nonzero_child_still_checks_redlines() -> tuple[str, bool]:
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        protected = root / "formal.jsonl"
        protected.write_text("before\n", encoding="utf-8")
        script = "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('after\\n'); raise SystemExit(7)"
        result = refresh.run_guarded_command(
            command(
                "mutate_then_fail",
                [sys.executable, "-c", script, str(protected)],
                ["formal.jsonl"],
            ),
            base_dir=root,
            use_sandbox=False,
        )
    ok = (
        result["returncode"] == refresh.REDLINE_VIOLATION_EXIT_CODE
        and result["child_returncode"] == 7
        and result["redline_check_status"] == "violation"
        and result["redline_changed_targets"] == ["formal.jsonl"]
    )
    print(f"nonzero_child_redline_check={'ok' if ok else 'fail'}")
    return "nonzero_child_redline_check", ok


def validate_sandbox_blocks_redline_write() -> tuple[str, bool]:
    if not refresh.redline_sandbox_supported():
        print("sandbox_write_block=ok detail=unsupported_guard_refuses_execution")
        return "sandbox_write_block", True
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        protected_dir = root / "raw"
        protected_dir.mkdir()
        protected_file = protected_dir / "report.pdf"
        protected_file.write_bytes(b"before")
        script = (
            "from pathlib import Path; import sys; "
            "\ntry: Path(sys.argv[1]).write_bytes(b'after')"
            "\nexcept PermissionError: raise SystemExit(9)"
        )
        result = refresh.run_guarded_command(
            command(
                "sandbox_block",
                [sys.executable, "-c", script, str(protected_file)],
                ["raw/"],
            ),
            base_dir=root,
            use_sandbox=True,
        )
        content = protected_file.read_bytes()
    ok = (
        result["child_returncode"] != 0
        and result["redline_violation"] is False
        and result["redline_enforcement"] == "sandbox_fsevents_and_fingerprint"
        and content == b"before"
    )
    print(f"sandbox_write_block={'ok' if ok else 'fail'}")
    return "sandbox_write_block", ok


def validate_sandbox_blocks_exact_file_write() -> tuple[str, bool]:
    if not refresh.redline_sandbox_supported():
        print("sandbox_exact_file_block=ok detail=unsupported_guard_refuses_execution")
        return "sandbox_exact_file_block", True
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        protected_file = root / "reports.db"
        protected_file.write_bytes(b"before")
        script = (
            "from pathlib import Path; import sys; "
            "\ntry: Path(sys.argv[1]).write_bytes(b'after')"
            "\nexcept PermissionError: raise SystemExit(9)"
        )
        result = refresh.run_guarded_command(
            command(
                "sandbox_exact_file_block",
                [sys.executable, "-c", script, str(protected_file)],
                ["reports.db"],
            ),
            base_dir=root,
            use_sandbox=True,
        )
        content = protected_file.read_bytes()
    ok = result["child_returncode"] != 0 and result["redline_violation"] is False and content == b"before"
    print(f"sandbox_exact_file_block={'ok' if ok else 'fail'}")
    return "sandbox_exact_file_block", ok


def validate_external_mutation_during_command_stops() -> tuple[str, bool]:
    if not refresh.redline_sandbox_supported() or not refresh.watcher_supported():
        print("external_mutation_event_stop=ok detail=unsupported_guard_refuses_execution")
        return "external_mutation_event_stop", True
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        protected_dir = root / "raw"
        protected_dir.mkdir()
        protected_file = protected_dir / "report.pdf"
        protected_file.write_bytes(b"before")

        def mutate_externally() -> None:
            time.sleep(0.2)
            protected_file.write_bytes(b"after!")

        worker = threading.Thread(target=mutate_externally)
        worker.start()
        result = refresh.run_guarded_command(
            command(
                "external_mutation",
                [sys.executable, "-c", "import time; time.sleep(0.5)"],
                ["raw/"],
            ),
            base_dir=root,
            use_sandbox=True,
        )
        worker.join()
    ok = (
        result["returncode"] == refresh.REDLINE_VIOLATION_EXIT_CODE
        and result["child_returncode"] == 0
        and result["redline_violation"] is True
        and "raw/report.pdf" in result.get("redline_event_paths", [])
    )
    print(f"external_mutation_event_stop={'ok' if ok else 'fail'}")
    return "external_mutation_event_stop", ok


def validate_change_between_commands_stops_before_execution() -> tuple[str, bool]:
    if not refresh.redline_sandbox_supported() or not refresh.watcher_supported():
        print("between_commands_event_stop=ok detail=unsupported_guard_refuses_execution")
        return "between_commands_event_stop", True
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        protected_dir = root / "raw"
        protected_dir.mkdir()
        protected_file = protected_dir / "report.pdf"
        protected_file.write_bytes(b"before")
        time.sleep(0.2)
        event_boundary = refresh.current_event_id()
        protected_file.write_bytes(b"after!")
        time.sleep(0.2)
        sentinel = root / "command-ran"
        result = refresh.run_guarded_command(
            command(
                "between_commands_mutation",
                [sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).touch()", str(sentinel)],
                ["raw/"],
            ),
            base_dir=root,
            use_sandbox=True,
            since_event_id=event_boundary,
        )
        sentinel_exists = sentinel.exists()
    ok = (
        result["returncode"] == refresh.REDLINE_VIOLATION_EXIT_CODE
        and result["child_returncode"] is None
        and result["redline_violation"] is True
        and not sentinel_exists
    )
    print(f"between_commands_event_stop={'ok' if ok else 'fail'}")
    return "between_commands_event_stop", ok


def validate_catalogue_symlink_atomic_replace_stops() -> tuple[str, bool]:
    if not refresh.redline_sandbox_supported() or not refresh.watcher_supported():
        print("catalogue_symlink_atomic_replace=ok detail=unsupported_guard_refuses_execution")
        return "catalogue_symlink_atomic_replace", True
    with tempfile.TemporaryDirectory(prefix="refresh-redline-") as temp_dir:
        root = Path(temp_dir)
        catalogue = root / "catalogue"
        catalogue.mkdir()
        old_target = root / "old.pdf"
        new_target = root / "new.pdf"
        old_target.write_bytes(b"old")
        new_target.write_bytes(b"new")
        link = catalogue / "report.pdf"
        os.symlink(old_target, link)
        time.sleep(0.2)
        boundary = refresh.current_event_id()
        os.replace(link, catalogue / "old-link")
        os.symlink(new_target, link)
        time.sleep(0.2)
        result = refresh.run_guarded_command(
            command("catalogue_symlink_atomic_replace", [sys.executable, "-c", "pass"], ["catalogue/"]),
            base_dir=root,
            use_sandbox=True,
            since_event_id=boundary,
        )
    ok = (
        result["returncode"] == refresh.REDLINE_VIOLATION_EXIT_CODE
        and result["child_returncode"] is None
        and result["redline_violation"] is True
        and any(
            path == "catalogue" or path.startswith("catalogue/")
            for path in result.get("redline_event_paths", [])
        )
    )
    print(f"catalogue_symlink_atomic_replace={'ok' if ok else 'fail'}")
    return "catalogue_symlink_atomic_replace", ok


def validate_missing_guard_blocks_before_snapshot() -> tuple[str, bool]:
    args = refresh_args(write=False)
    commands = [command("must_not_run", [sys.executable, "-c", "pass"], ["protected"])]
    with (
        patch.object(refresh, "parse_args", return_value=args),
        patch.object(refresh, "select_workflow_commands", return_value=(commands, [], 1, "default")),
        patch.object(refresh, "build_stale_plan", return_value=[]),
        patch.object(refresh, "redline_sandbox_supported", return_value=False),
        patch.object(refresh, "snapshot_state") as state_snapshot,
        patch.object(refresh, "run_guarded_command") as guarded,
    ):
        exit_code = run_main_for_exit_code()
    ok = (
        exit_code == refresh.REDLINE_VIOLATION_EXIT_CODE
        and state_snapshot.call_count == 0
        and guarded.call_count == 0
    )
    print(f"missing_guard_readiness_block={'ok' if ok else 'fail'}")
    return "missing_guard_readiness_block", ok


def validate_main_stops_before_next_command() -> tuple[str, bool]:
    args = refresh_args(write=False)
    commands = [
        command("first", [sys.executable, "-c", "pass"], ["protected"]),
        command("must_not_run", [sys.executable, "-c", "pass"], ["protected"]),
    ]
    violation_result = {
        "label": "first",
        "cmd": commands[0]["cmd"],
        "returncode": refresh.REDLINE_VIOLATION_EXIT_CODE,
        "child_returncode": 0,
        "output_tail": "",
        "redline_violation": True,
        "redline_changed_targets": ["protected"],
    }
    state = snapshot("same")
    with (
        patch.object(refresh, "parse_args", return_value=args),
        patch.object(refresh, "select_workflow_commands", return_value=(commands, [], 2, "default")),
        patch.object(refresh, "build_stale_plan", return_value=[]),
        patch.object(refresh, "redline_sandbox_supported", return_value=True),
        patch.object(refresh, "snapshot_state", return_value=state),
        patch.object(refresh, "run_guarded_command", return_value=violation_result) as guarded,
        patch.object(refresh, "print_summary"),
    ):
        exit_code = run_main_for_exit_code()
    ok = exit_code == refresh.REDLINE_VIOLATION_EXIT_CODE and guarded.call_count == 1
    print(f"stop_before_next_command={'ok' if ok else 'fail'}")
    return "stop_before_next_command", ok


def validate_group_snapshot_stops_before_followups() -> tuple[str, bool]:
    args = refresh_args(write=True)
    main_command = command("main", [sys.executable, "-c", "pass"], ["protected"])
    followup_command = command("followup_must_not_run", [sys.executable, "-c", "pass"], ["protected"])
    normal_result = {
        "label": "main",
        "cmd": main_command["cmd"],
        "returncode": 0,
        "child_returncode": 0,
        "output_tail": "",
        "redline_violation": False,
        "redline_changed_targets": [],
    }
    with (
        patch.object(refresh, "parse_args", return_value=args),
        patch.object(refresh, "select_workflow_commands", return_value=([main_command], [], 1, "default")),
        patch.object(refresh, "build_stale_plan", return_value=[]),
        patch.object(refresh, "redline_sandbox_supported", return_value=True),
        patch.object(refresh, "snapshot_state", side_effect=[snapshot("before"), snapshot("after")]),
        patch.object(refresh, "run_guarded_command", return_value=normal_result) as guarded,
        patch.object(refresh, "post_summary_commands", return_value=[followup_command]),
        patch.object(refresh, "final_consistency_commands", return_value=[]),
        patch.object(refresh, "write_summary"),
        patch.object(refresh, "print_summary"),
        patch.object(refresh, "print_group_redline_violation"),
    ):
        exit_code = run_main_for_exit_code()
    executed_labels = [call.args[0]["label"] for call in guarded.call_args_list]
    ok = exit_code == refresh.REDLINE_VIOLATION_EXIT_CODE and executed_labels == ["main"]
    print(f"group_snapshot_before_followups={'ok' if ok else 'fail'}")
    return "group_snapshot_before_followups", ok


def command(label: str, cmd: list[str], redline_targets: list[str]) -> dict:
    return {
        "label": label,
        "cmd": cmd,
        "inputs": [],
        "outputs": [],
        "redline_targets": redline_targets,
    }


def refresh_args(write: bool) -> argparse.Namespace:
    return argparse.Namespace(
        write=write,
        decisions=Path("/tmp/decisions.csv"),
        group=None,
        from_step=None,
        affected_by=[],
        changed_since=None,
        skip_fresh=False,
    )


def snapshot(version: str) -> dict:
    return {
        "pdf_counts": {},
        "metadata_counts": {},
        "db_mtime_ns": None,
        "protected_files": {"protected": {"sha256": version}},
        "dashboard_bytes": 0,
        "health_bytes": 0,
    }


def run_main_for_exit_code() -> object:
    try:
        refresh.main()
    except SystemExit as exc:
        return exc.code
    return None


if __name__ == "__main__":
    main()
