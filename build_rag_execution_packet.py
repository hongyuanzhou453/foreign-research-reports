#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only execution packet for the next RAG text extraction run.

The packet turns the current RAG extraction preflight into an auditable handoff:
exact command, DB baseline, guardrails, and post-run validation commands. It
does not extract PDFs, call APIs, write summaries, or modify rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import shlex
from collections import Counter
from datetime import datetime
from pathlib import Path

from lib.io_utils import read_csv_rows, read_json, to_int, write_csv, write_json
from lib.paths import (
    DB_PATH,
    OUTPUT_DIR,
    relative_to_output,
    resolve_workspace_path,
)
from lib.rag_planning import (
    count_metadata_rows_by_year,
    count_raw_pdfs_by_year,
    json_for_html,
    probe_rag_python,
    read_rag_db_snapshot,
)

PREFLIGHT_READINESS = OUTPUT_DIR / "rag_extract_preflight" / "rag_extract_preflight_readiness.json"
PREFLIGHT_SUMMARY = OUTPUT_DIR / "rag_extract_preflight" / "rag_extract_preflight_summary.csv"
PREFLIGHT_GUARDRAILS = OUTPUT_DIR / "rag_extract_preflight" / "rag_extract_preflight_guardrails.csv"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "rag_execution_packet"

READINESS_FILENAME = "rag_execution_packet_readiness.json"
COMMANDS_FILENAME = "rag_execution_commands.csv"
CHECKLIST_FILENAME = "rag_execution_checklist.csv"
INDEX_FILENAME = "rag_execution_packet_index.csv"
REPORT_FILENAME = "rag_execution_packet.md"
HTML_FILENAME = "rag_execution_packet.html"

COMMAND_FIELDS = ["stage", "command", "writes_db", "requires_confirmation", "run_when", "expected_effect"]
CHECKLIST_FIELDS = ["name", "status", "detail", "source"]
INDEX_FIELDS = ["file", "rows", "description"]

POST_RUN_COMMANDS = [
    (
        "post_validate_db",
        'sqlite3 rag_data/reports.db "PRAGMA integrity_check; SELECT COUNT(*), SUM(CASE WHEN text_length > 0 THEN 1 ELSE 0 END), SUM(CASE WHEN has_summary = 1 THEN 1 ELSE 0 END) FROM reports; SELECT COUNT(*) FROM chunks;"',
        "DB integrity and count check after extraction.",
    ),
    ("post_refresh_coverage", "python3 build_rag_text_coverage.py", "Refresh RAG text coverage artifacts."),
    ("post_refresh_plan", "python3 build_rag_extract_plan.py", "Refresh next extraction batch plan."),
    ("post_refresh_preflight", "python3 build_rag_extract_preflight.py", "Refresh extraction preflight against the new DB state."),
    ("post_refresh_packet", "python3 build_rag_execution_packet.py", "Refresh this execution packet after DB state changes."),
    ("post_validate_library", "python3 validate_library.py", "Refresh library health checks."),
    ("post_rebuild_dashboard", "python3 build_dashboard.py", "Embed refreshed state into the static dashboard."),
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only RAG execution packet.")
    parser.add_argument("--dry-run", action="store_true", help="Print packet summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    preflight = read_json(PREFLIGHT_READINESS)
    preflight_summary = read_csv_rows(PREFLIGHT_SUMMARY)
    preflight_guardrails = read_csv_rows(PREFLIGHT_GUARDRAILS)
    db_snapshot = read_db_snapshot(DB_PATH)
    pdf_counts = count_pdfs()
    metadata_counts = count_metadata()
    command_python = python_from_command(str(preflight.get("default_command") or ""))
    rag_runtime = probe_rag_python(command_python or str(preflight.get("python_executable") or "") or None)

    checklist = build_checklist(
        preflight,
        preflight_summary,
        preflight_guardrails,
        db_snapshot,
        pdf_counts,
        metadata_counts,
        rag_runtime,
    )
    commands = build_commands(preflight, checklist, rag_runtime)
    readiness = build_readiness(
        output_dir,
        preflight,
        checklist,
        commands,
        db_snapshot,
        pdf_counts,
        metadata_counts,
        rag_runtime,
    )
    index_rows = build_index(commands, checklist)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "rag_execution_packet="
            f"status={readiness['status']} "
            f"ready={readiness['ready']} "
            f"command={readiness['default_command']} "
            f"guard_fail={readiness['guard_fail_rows']} "
            f"expected_attempt_rows={readiness['expected_attempt_rows']}"
        )
        print(
            "rag_python="
            f"ready={readiness['python_ready']} "
            f"executable={readiness['python_executable']} "
            f"detail={readiness['python_probe_detail']}"
        )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / COMMANDS_FILENAME, commands, COMMAND_FIELDS)
    write_csv(output_dir / CHECKLIST_FILENAME, checklist, CHECKLIST_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, commands, checklist, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, commands, checklist)

    print(f"wrote {output_dir}")
    print(
        "rag_execution_packet="
        f"status={readiness['status']} "
        f"ready={readiness['ready']} "
        f"command={readiness['default_command']} "
        f"guard_fail={readiness['guard_fail_rows']} "
        f"expected_attempt_rows={readiness['expected_attempt_rows']}"
    )


def read_db_snapshot(db_path: Path) -> dict:
    return read_rag_db_snapshot(db_path, style="execution", missing_ok=True, immutable=True)


def count_pdfs() -> dict:
    return count_raw_pdfs_by_year()


def count_metadata() -> dict:
    return count_metadata_rows_by_year()


def build_checklist(
    preflight: dict,
    preflight_summary: list[dict],
    preflight_guardrails: list[dict],
    db_snapshot: dict,
    pdf_counts: dict,
    metadata_counts: dict,
    rag_runtime: dict | None = None,
) -> list[dict]:
    rows = []

    def add(name: str, status: str, detail: str, source: str) -> None:
        rows.append({"name": name, "status": status, "detail": detail, "source": source})

    default_rows = int(preflight.get("default_batch_rows") or 0)
    command = str(preflight.get("default_command") or "")
    command_python = python_from_command(command)
    rag_runtime = rag_runtime or probe_rag_python(
        command_python or str(preflight.get("python_executable") or "") or None
    )
    max_files = max_files_from_command(command)
    current_mtime = db_snapshot.get("mtime")
    preflight_mtime = preflight.get("db_mtime_baseline")
    preflight_fail_count = sum(1 for row in preflight_guardrails if row.get("status") == "fail")

    add(
        "preflight_ready",
        "ok" if preflight.get("ready") is True else "fail",
        f"status={preflight.get('status', 'missing')} ready={preflight.get('ready')}",
        "rag_extract_preflight_readiness.json",
    )
    add(
        "preflight_issue_rows_zero",
        "ok" if int(preflight.get("issue_rows") or 0) == 0 else "fail",
        f"issue_rows={preflight.get('issue_rows', 'missing')}",
        "rag_extract_preflight_issues.csv",
    )
    add(
        "preflight_guard_fail_zero",
        "ok" if int(preflight.get("guard_fail_rows") or 0) == 0 and preflight_fail_count == 0 else "fail",
        f"readiness_guard_fail={preflight.get('guard_fail_rows', 'missing')} guardrail_fail_rows={preflight_fail_count}",
        "rag_extract_preflight_guardrails.csv",
    )
    add(
        "preflight_python_ready",
        "ok"
        if preflight.get("python_ready") is True
        and preflight.get("python_executable") == rag_runtime.get("executable")
        else "fail",
        (
            f"preflight_ready={preflight.get('python_ready')} "
            f"preflight={preflight.get('python_executable', '')} "
            f"current={rag_runtime.get('executable', '')}"
        ),
        "rag_extract_preflight_readiness.json",
    )
    add(
        "rag_python_imports_ready",
        "ok" if rag_runtime.get("ready") else "fail",
        (
            f"executable={rag_runtime.get('executable', '')} "
            f"source={rag_runtime.get('source', '')} detail={rag_runtime.get('detail', '')}"
        ),
        "RAG interpreter import probe",
    )
    add(
        "default_command_uses_verified_python",
        "ok"
        if rag_runtime.get("ready") and command_python and command_python == rag_runtime.get("executable")
        else "fail",
        f"command_python={command_python} verified_python={rag_runtime.get('executable', '')}",
        "rag_extract_preflight_readiness.json",
    )
    add(
        "db_exists",
        "ok" if db_snapshot.get("exists") else "fail",
        str(db_snapshot.get("path", DB_PATH)),
        "rag_data/reports.db",
    )
    add(
        "db_integrity",
        "ok" if db_snapshot.get("integrity_check") == "ok" else "fail",
        str(db_snapshot.get("integrity_check", "missing")),
        "PRAGMA integrity_check",
    )
    add(
        "db_mtime_matches_preflight",
        "ok" if current_mtime == preflight_mtime else "fail",
        f"current={current_mtime} preflight_baseline={preflight_mtime}",
        "rag_data/reports.db",
    )
    add(
        "default_batch_present",
        "ok" if default_rows > 0 else "fail",
        f"default_batch_id={preflight.get('default_batch_id', '')} rows={default_rows}",
        "rag_extract_preflight_summary.csv",
    )
    add(
        "default_command_has_hard_cap",
        "ok" if max_files == default_rows and default_rows > 0 else "fail",
        f"max_files={max_files} default_batch_rows={default_rows}",
        "rag_system/pipeline.py",
    )
    add(
        "explicit_confirmation_required",
        "warn",
        "This command writes rag_data/reports.db and must wait for explicit user confirmation.",
        "AGENTS.md",
    )
    add(
        "no_write_performed_by_packet",
        "ok",
        f"packet only writes output/rag_execution_packet/; db_mtime={current_mtime}",
        "build_rag_execution_packet.py",
    )
    add(
        "post_run_validation_planned",
        "ok",
        f"commands={len(POST_RUN_COMMANDS)}",
        COMMANDS_FILENAME,
    )
    add(
        "raw_pdf_counts_baseline",
        "ok" if pdf_counts.get("total") == metadata_counts.get("total") else "fail",
        f"pdf={pdf_counts.get('total')} metadata={metadata_counts.get('total')}",
        "2025年/ 2026年/ output/*.jsonl",
    )
    add(
        "preflight_summary_present",
        "ok" if len(preflight_summary) >= 4 else "fail",
        f"summary_rows={len(preflight_summary)}",
        "rag_extract_preflight_summary.csv",
    )
    return rows


def build_commands(
    preflight: dict,
    checklist: list[dict] | None = None,
    rag_runtime: dict | None = None,
) -> list[dict]:
    candidate_command = str(preflight.get("default_command") or "")
    rag_runtime = rag_runtime or probe_rag_python(
        python_from_command(candidate_command) or str(preflight.get("python_executable") or "") or None
    )
    checklist = checklist or []
    command_verified = (
        preflight.get("ready") is True
        and preflight.get("python_ready") is True
        and rag_runtime.get("ready") is True
        and preflight.get("python_executable") == rag_runtime.get("executable")
        and python_from_command(candidate_command) == rag_runtime.get("executable")
        and not any(row.get("status") == "fail" for row in checklist)
    )
    default_command = candidate_command if command_verified else ""
    python_command = (
        shlex.quote(str(preflight.get("python_executable")))
        if preflight.get("python_ready") is True and preflight.get("python_executable")
        else "python3"
    )
    rows = [
        {
            "stage": "precheck_limits",
            "command": f"{python_command} validate_rag_pipeline_limits.py",
            "writes_db": "no",
            "requires_confirmation": "no",
            "run_when": "before any DB-writing extraction",
            "expected_effect": "Confirms --max-files is a hard cap without touching the DB.",
        },
        {
            "stage": "refresh_preflight",
            "command": (
                f"{python_command} build_rag_extract_plan.py && "
                f"{python_command} build_rag_extract_preflight.py"
            ),
            "writes_db": "no",
            "requires_confirmation": "no",
            "run_when": "immediately before asking for execution confirmation",
            "expected_effect": "Refreshes the batch plan and preflight from current DB state.",
        },
        {
            "stage": "execute_extraction",
            "command": default_command,
            "writes_db": "yes",
            "requires_confirmation": "yes",
            "run_when": "only after explicit user confirmation",
            "expected_effect": "Attempts up to the default batch row count and writes extracted text/chunks into rag_data/reports.db.",
        },
    ]
    for stage, command, effect in POST_RUN_COMMANDS:
        if command.startswith("python3 "):
            command = f"{python_command} {command.removeprefix('python3 ')}"
        rows.append(
            {
                "stage": stage,
                "command": command,
                "writes_db": "no",
                "requires_confirmation": "no",
                "run_when": "after execute_extraction completes",
                "expected_effect": effect,
            }
        )
    return rows


def build_readiness(
    output_dir: Path,
    preflight: dict,
    checklist: list[dict],
    commands: list[dict],
    db_snapshot: dict,
    pdf_counts: dict,
    metadata_counts: dict,
    rag_runtime: dict | None = None,
) -> dict:
    command = str(preflight.get("default_command") or "")
    rag_runtime = rag_runtime or probe_rag_python(
        python_from_command(command) or str(preflight.get("python_executable") or "") or None
    )
    statuses = Counter(row["status"] for row in checklist)
    relative_output_dir = relative_to_output(output_dir)
    expected_attempt_rows = int(preflight.get("default_batch_rows") or 0)
    command_verified = (
        rag_runtime.get("ready") is True
        and preflight.get("python_ready") is True
        and preflight.get("python_executable") == rag_runtime.get("executable")
        and python_from_command(command) == rag_runtime.get("executable")
    )
    ready = (
        statuses.get("fail", 0) == 0
        and bool(preflight.get("ready"))
        and expected_attempt_rows > 0
        and command_verified
    )
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_user_confirmation" if ready else "blocked_by_execution_guardrails",
        "ready": ready,
        "requires_explicit_confirmation": True,
        "applied": False,
        "guard_ok_rows": statuses.get("ok", 0),
        "guard_warn_rows": statuses.get("warn", 0),
        "guard_fail_rows": statuses.get("fail", 0),
        "default_command": command if ready else "",
        "default_batch_id": str(preflight.get("default_batch_id") or ""),
        "python_executable": rag_runtime.get("executable", ""),
        "python_source": rag_runtime.get("source", ""),
        "python_ready": bool(rag_runtime.get("ready")),
        "python_required_imports": rag_runtime.get("required_imports", []),
        "python_probe_returncode": rag_runtime.get("returncode"),
        "python_probe_detail": rag_runtime.get("detail", ""),
        "expected_attempt_rows": expected_attempt_rows,
        "expected_text_rows_before": db_snapshot.get("has_text"),
        "expected_text_rows_after_min": db_snapshot.get("has_text"),
        "expected_text_rows_after_max": (db_snapshot.get("has_text") or 0) + expected_attempt_rows,
        "db_path": str(DB_PATH),
        "db_mtime_baseline": db_snapshot.get("mtime"),
        "db_mtime_ns_baseline": db_snapshot.get("mtime_ns"),
        "db_records": db_snapshot.get("records"),
        "db_has_text": db_snapshot.get("has_text"),
        "db_has_summary": db_snapshot.get("has_summary"),
        "db_chunks": db_snapshot.get("chunks"),
        "pdf_counts": pdf_counts,
        "metadata_counts": metadata_counts,
        "preflight_readiness_file": "rag_extract_preflight/rag_extract_preflight_readiness.json",
        "preflight_summary_file": "rag_extract_preflight/rag_extract_preflight_summary.csv",
        "preflight_guardrails_file": "rag_extract_preflight/rag_extract_preflight_guardrails.csv",
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "commands_file": f"{relative_output_dir}/{COMMANDS_FILENAME}",
        "checklist_file": f"{relative_output_dir}/{CHECKLIST_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "command_rows": len(commands),
        "confirmation_prompt": (
            "确认执行 RAG Step2 正文抽取，使用 output/rag_execution_packet/"
            "rag_execution_packet_readiness.json 中 default_command，允许写入 rag_data/reports.db。"
            if ready
            else ""
        ),
        "abort_if": [
            "rag_execution_packet_readiness.status is not ready_for_user_confirmation",
            "rag_data/reports.db mtime differs from db_mtime_baseline before execution",
            "rag_extract_preflight has guard_fail_rows > 0 or issue_rows > 0",
            "the command interpreter cannot import all required RAG modules",
            "the requested command does not include the expected --max-files hard cap",
        ],
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def build_index(commands: list[dict], checklist: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable execution readiness and DB baseline."},
        {"file": COMMANDS_FILENAME, "rows": len(commands), "description": "Precheck, execution, and post-run validation commands."},
        {"file": CHECKLIST_FILENAME, "rows": len(checklist), "description": "Execution guardrails and confirmation checklist."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable execution packet."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static execution packet browser view."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for execution packet artifacts."})
    return rows


def max_files_from_command(command: str) -> int:
    try:
        parts = shlex.split(command)
    except ValueError:
        return 0
    for idx, part in enumerate(parts):
        if part == "--max-files" and idx + 1 < len(parts):
            return to_int(parts[idx + 1])
        if part.startswith("--max-files="):
            return to_int(part.split("=", 1)[1])
    return 0


def python_from_command(command: str) -> str:
    try:
        parts = shlex.split(command)
    except ValueError:
        return ""
    return parts[0] if parts else ""


def write_report(path: Path, readiness: dict, commands: list[dict], checklist: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# RAG Execution Packet",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- ready: {readiness['ready']}",
        f"- requires_explicit_confirmation: {readiness['requires_explicit_confirmation']}",
        f"- applied: {readiness['applied']}",
        f"- default_command: `{readiness['default_command']}`",
        f"- db_mtime_baseline: `{readiness['db_mtime_baseline']}`",
        f"- expected_attempt_rows: `{readiness['expected_attempt_rows']}`",
        "",
        "## Confirmation Text",
        "",
        f"`{readiness['confirmation_prompt']}`",
        "",
        "## Abort If",
        "",
    ]
    lines.extend(f"- {item}" for item in readiness["abort_if"])
    lines.extend(["", "## Commands", "", "| Stage | Writes DB | Requires confirmation | Command |", "|---|---|---|---|"])
    for row in commands:
        lines.append(
            f"| `{row['stage']}` | `{row['writes_db']}` | `{row['requires_confirmation']}` | `{row['command']}` |"
        )
    lines.extend(["", "## Checklist", "", "| Check | Status | Detail | Source |", "|---|---|---|---|"])
    for row in checklist:
        lines.append(f"| `{row['name']}` | `{row['status']}` | {row['detail']} | {row['source']} |")
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, commands: list[dict], checklist: list[dict]) -> None:
    payload_json = json_for_html({"readiness": readiness, "commands": commands, "checklist": checklist})
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>RAG Execution Packet</title>
  <style>
    :root { color-scheme: light; --bg:#f7f8f5; --panel:#fff; --border:#d7ded5; --text:#182131; --muted:#5f6d83; --accent:#12685f; --warn:#a15c00; --danger:#a02535; }
    * { box-sizing: border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; line-height:1.45; }
    header { padding:20px 22px 16px; border-bottom:1px solid var(--border); background:#fbfcfa; }
    h1 { margin:0 0 6px; font-size:22px; letter-spacing:0; }
    h2 { margin:0 0 10px; font-size:15px; }
    main { padding:14px 22px 24px; }
    .meta { color:var(--muted); font-size:13px; }
    .stats { display:grid; grid-template-columns:repeat(5,minmax(130px,1fr)); gap:10px; margin-bottom:12px; }
    .stat,.panel { background:var(--panel); border:1px solid var(--border); border-radius:8px; }
    .stat { padding:12px; min-height:72px; }
    .stat span { display:block; color:var(--muted); font-size:12px; font-weight:800; }
    .stat strong { display:block; margin-top:5px; font-size:24px; line-height:1; }
    .panel { margin-bottom:12px; overflow:hidden; }
    .panel-head { padding:12px; border-bottom:1px solid var(--border); background:#fbfcfa; display:flex; justify-content:space-between; gap:8px; align-items:center; }
    .panel-body { padding:12px; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    th,td { padding:7px 8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }
    th { color:var(--muted); background:#fbfcfa; }
    code { display:block; white-space:normal; word-break:break-word; background:#edf2ed; border:1px solid var(--border); border-radius:6px; padding:8px; font-family:"SFMono-Regular",Consolas,monospace; font-size:12px; }
    .badge { display:inline-flex; border-radius:999px; padding:2px 8px; font-size:12px; font-weight:800; border:1px solid var(--border); }
    .ok { color:var(--accent); background:#eef8f3; border-color:#b9d7c8; }
    .warn { color:var(--warn); background:#fff8ed; border-color:#edc993; }
    .fail { color:var(--danger); background:#fff0f2; border-color:#efbbc1; }
    .warning { border-left:4px solid var(--warn); background:#fff7ed; padding:10px 12px; border-radius:6px; color:#573000; font-size:13px; margin-bottom:12px; }
    @media (max-width:920px) { main { padding:10px; } header { padding:16px 12px; } .stats { grid-template-columns:repeat(2,minmax(0,1fr)); } }
  </style>
</head>
<body>
  <header>
    <h1>RAG Execution Packet</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <div class="stats">
      <div class="stat"><span>Status</span><strong id="status">-</strong></div>
      <div class="stat"><span>Attempt Cap</span><strong id="attempts">0</strong></div>
      <div class="stat"><span>Guard Fail</span><strong id="fail">0</strong></div>
      <div class="stat"><span>DB Text</span><strong id="text">0</strong></div>
      <div class="stat"><span>DB mtime</span><strong id="mtime">0</strong></div>
    </div>
    <div class="warning">This packet is read-only. The execution command writes <strong>rag_data/reports.db</strong> and must wait for explicit confirmation.</div>
    <section class="panel">
      <div class="panel-head"><h2>Confirmation</h2><span class="meta">copy this sentence into the thread before running</span></div>
      <div class="panel-body"><code id="confirm"></code></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Default Command</h2><span class="meta">DB-writing step</span></div>
      <div class="panel-body"><code id="command"></code></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Checklist</h2><span class="meta">must have zero fail rows</span></div>
      <div class="panel-body"><table id="checklist"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Commands</h2><span class="meta">precheck, execution, post-run validation</span></div>
      <div class="panel-body"><table id="commands"></table></div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const badge = (status) => `<span class="badge ${status === "ok" ? "ok" : status === "fail" ? "fail" : "warn"}">${esc(status)}</span>`;
    document.getElementById("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    document.getElementById("status").textContent = r.ready ? "ready" : "blocked";
    document.getElementById("attempts").textContent = fmt(r.expected_attempt_rows);
    document.getElementById("fail").textContent = fmt(r.guard_fail_rows);
    document.getElementById("text").textContent = fmt(r.db_has_text);
    document.getElementById("mtime").textContent = String(r.db_mtime_baseline || "");
    document.getElementById("confirm").textContent = r.confirmation_prompt || "";
    document.getElementById("command").textContent = r.default_command || "";
    document.getElementById("checklist").innerHTML = `<thead><tr><th>Check</th><th>Status</th><th>Detail</th><th>Source</th></tr></thead><tbody>${(DATA.checklist || []).map((row) => `<tr><td>${esc(row.name)}</td><td>${badge(row.status)}</td><td>${esc(row.detail)}</td><td>${esc(row.source)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("commands").innerHTML = `<thead><tr><th>Stage</th><th>Writes DB</th><th>Confirm</th><th>Command</th><th>Effect</th></tr></thead><tbody>${(DATA.commands || []).map((row) => `<tr><td>${esc(row.stage)}</td><td>${esc(row.writes_db)}</td><td>${esc(row.requires_confirmation)}</td><td><code>${esc(row.command)}</code></td><td>${esc(row.expected_effect)}</td></tr>`).join("")}</tbody>`;
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


if __name__ == "__main__":
    main()
