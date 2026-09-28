#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate that an unready RAG interpreter cannot reach confirmation."""

from __future__ import annotations

from pathlib import Path

import build_rag_execution_packet as execution
import build_rag_extract_preflight as preflight
from lib.paths import OUTPUT_DIR


BAD_PYTHON = "/missing/rag-python"
GOOD_PYTHON = "/verified/rag-python"


def main() -> None:
    checks = [
        validate_preflight_suppresses_unready_command(),
        validate_execution_suppresses_stale_command(),
        validate_execution_preserves_verified_command(),
    ]
    failures = [name for name, ok in checks if not ok]
    if failures:
        raise SystemExit(f"failed: {', '.join(failures)}")
    print(f"rag_execution_guard=ok checks={len(checks)} workspace_writes=0")


def runtime(executable: str, ready: bool) -> dict:
    return {
        "ready": ready,
        "executable": executable,
        "source": "test",
        "required_imports": ["pypdf", "requests", "rag_system.pipeline"],
        "returncode": 0 if ready else 1,
        "detail": "ok" if ready else "ModuleNotFoundError: No module named 'pypdf'",
    }


def preflight_summary(command: str) -> list[dict]:
    return [
        {
            "batch_id": "next_2026_100",
            "candidate_rows": 100,
            "recommended_command": command,
        }
    ]


def validate_preflight_suppresses_unready_command() -> tuple[str, bool]:
    command = f"{BAD_PYTHON} rag_system/pipeline.py --year 2026 --step 2 --max-files 100"
    readiness = preflight.build_readiness(
        OUTPUT_DIR / "rag_extract_preflight",
        Path("rag_data/reports.db"),
        {"db_mtime": 1, "records": 1, "has_text": 0, "has_summary": 0, "chunks": 0},
        preflight_summary(command),
        [{"status": "fail"}],
        [],
        runtime(BAD_PYTHON, False),
    )
    ok = (
        readiness["status"] == "blocked_by_preflight_guardrails"
        and readiness["ready"] is False
        and readiness["default_command"] == ""
    )
    print(f"preflight_unready_command_suppressed={'ok' if ok else 'fail'}")
    return "preflight_unready_command_suppressed", ok


def execution_inputs(executable: str) -> tuple[dict, list[dict], list[dict], dict, dict, dict]:
    command = f"{executable} rag_system/pipeline.py --year 2026 --step 2 --max-files 100"
    source_preflight = {
        "status": "ready_for_explicit_extraction_confirmation",
        "ready": True,
        "issue_rows": 0,
        "guard_fail_rows": 0,
        "default_command": command,
        "default_batch_id": "next_2026_100",
        "default_batch_rows": 100,
        "python_ready": True,
        "python_executable": executable,
        "db_mtime_baseline": 1,
    }
    summary = [{"batch_id": f"batch-{index}"} for index in range(4)]
    guardrails = [{"status": "ok"}]
    db_snapshot = {
        "exists": True,
        "integrity_check": "ok",
        "path": "rag_data/reports.db",
        "mtime": 1,
        "mtime_ns": 1,
        "records": 1,
        "has_text": 0,
        "has_summary": 0,
        "chunks": 0,
    }
    counts = {"total": 1}
    return source_preflight, summary, guardrails, db_snapshot, counts, counts.copy()


def build_execution(executable: str, interpreter_ready: bool) -> tuple[dict, list[dict]]:
    source_preflight, summary, guardrails, db_snapshot, pdf_counts, metadata_counts = execution_inputs(executable)
    rag_runtime = runtime(executable, interpreter_ready)
    checklist = execution.build_checklist(
        source_preflight,
        summary,
        guardrails,
        db_snapshot,
        pdf_counts,
        metadata_counts,
        rag_runtime,
    )
    commands = execution.build_commands(source_preflight, checklist, rag_runtime)
    readiness = execution.build_readiness(
        OUTPUT_DIR / "rag_execution_packet",
        source_preflight,
        checklist,
        commands,
        db_snapshot,
        pdf_counts,
        metadata_counts,
        rag_runtime,
    )
    return readiness, commands


def validate_execution_suppresses_stale_command() -> tuple[str, bool]:
    readiness, commands = build_execution(BAD_PYTHON, False)
    execute = next(row for row in commands if row["stage"] == "execute_extraction")
    ok = (
        readiness["status"] == "blocked_by_execution_guardrails"
        and readiness["ready"] is False
        and readiness["default_command"] == ""
        and readiness["confirmation_prompt"] == ""
        and execute["command"] == ""
    )
    print(f"stale_preflight_command_suppressed={'ok' if ok else 'fail'}")
    return "stale_preflight_command_suppressed", ok


def validate_execution_preserves_verified_command() -> tuple[str, bool]:
    readiness, commands = build_execution(GOOD_PYTHON, True)
    execute = next(row for row in commands if row["stage"] == "execute_extraction")
    ok = (
        readiness["status"] == "ready_for_user_confirmation"
        and readiness["ready"] is True
        and readiness["default_command"] == execute["command"]
        and bool(readiness["confirmation_prompt"])
        and execute["command"].startswith(GOOD_PYTHON)
    )
    print(f"verified_command_preserved={'ok' if ok else 'fail'}")
    return "verified_command_preserved", ok


if __name__ == "__main__":
    main()
