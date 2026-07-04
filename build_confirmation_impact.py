#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only confirmation impact package.

The package consolidates the actions that require explicit user confirmation
before any write to rag_data/reports.db, output review queues, or 整理后/.
It writes only under output/confirmation_impact/.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "confirmation_impact"

READINESS_FILENAME = "confirmation_impact_readiness.json"
ACTIONS_FILENAME = "confirmation_actions.csv"
GUARDRAILS_FILENAME = "confirmation_guardrails.csv"
COMMANDS_FILENAME = "confirmation_commands.csv"
INDEX_FILENAME = "confirmation_impact_index.csv"
REPORT_FILENAME = "confirmation_impact.md"
HTML_FILENAME = "confirmation_impact.html"

NEXT_ACTIONS_JSON = OUTPUT_DIR / "next_actions" / "next_actions_readiness.json"
NEXT_ACTIONS_CSV = OUTPUT_DIR / "next_actions" / "next_actions.csv"
RAG_EXECUTION_JSON = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_packet_readiness.json"
RAG_EXECUTION_COMMANDS = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_commands.csv"
RAG_EXECUTION_CHECKLIST = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_checklist.csv"
LOW_RISK_JSON = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight" / "low_risk_apply_preflight_readiness.json"
LOW_RISK_GUARDRAILS = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight" / "low_risk_apply_guardrails.csv"
CATALOGUE_SYNC_JSON = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_preflight_readiness.json"
CATALOGUE_SYNC_COMMANDS = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_commands.csv"
CATALOGUE_SYNC_CHECKLIST = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_checklist.csv"

ACTION_FIELDS = [
    "priority",
    "action_id",
    "lane",
    "status",
    "title",
    "risk_level",
    "impact_count",
    "writes_target",
    "command",
    "source_status",
    "source_ready",
    "source_applied",
    "requires_explicit_confirmation",
    "guard_ok_rows",
    "guard_warn_rows",
    "guard_fail_rows",
    "expected_effect",
    "baseline",
    "expected_after",
    "confirmation_prompt",
    "abort_if",
    "primary_file",
    "secondary_file",
]
GUARDRAIL_FIELDS = ["action_id", "check", "status", "detail", "source"]
COMMAND_FIELDS = ["action_id", "stage", "command", "writes_target", "requires_confirmation", "run_when", "expected_effect"]
INDEX_FIELDS = ["file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only confirmation impact package.")
    parser.add_argument("--dry-run", action="store_true", help="Print summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    sources = load_sources()
    actions = build_actions(sources)
    guardrails = build_guardrails(sources)
    commands = build_commands(sources)
    readiness = build_readiness(output_dir, sources, actions, guardrails, commands)
    index_rows = build_index(actions, guardrails, commands)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "confirmation_impact="
            f"status={readiness['status']} "
            f"actions={readiness['action_rows']} "
            f"confirm={readiness['confirmation_rows']} "
            f"guard_fail={readiness['guard_fail_rows']} "
            f"fail={readiness['fail_rows']}"
        )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / ACTIONS_FILENAME, actions, ACTION_FIELDS)
    write_csv(output_dir / GUARDRAILS_FILENAME, guardrails, GUARDRAIL_FIELDS)
    write_csv(output_dir / COMMANDS_FILENAME, commands, COMMAND_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, actions, guardrails, commands, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, actions, guardrails, commands)

    print(f"wrote {output_dir}")
    print(
        "confirmation_impact="
        f"status={readiness['status']} "
        f"actions={readiness['action_rows']} "
        f"confirm={readiness['confirmation_rows']} "
        f"guard_fail={readiness['guard_fail_rows']} "
        f"fail={readiness['fail_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def load_sources() -> dict[str, Any]:
    return {
        "next_actions": read_json(NEXT_ACTIONS_JSON),
        "next_action_rows": read_csv_rows(NEXT_ACTIONS_CSV),
        "rag": read_json(RAG_EXECUTION_JSON),
        "rag_commands": read_csv_rows(RAG_EXECUTION_COMMANDS),
        "rag_guardrails": read_csv_rows(RAG_EXECUTION_CHECKLIST),
        "low_risk": read_json(LOW_RISK_JSON),
        "low_risk_guardrails": read_csv_rows(LOW_RISK_GUARDRAILS),
        "catalogue": read_json(CATALOGUE_SYNC_JSON),
        "catalogue_commands": read_csv_rows(CATALOGUE_SYNC_COMMANDS),
        "catalogue_guardrails": read_csv_rows(CATALOGUE_SYNC_CHECKLIST),
    }


def build_actions(sources: dict[str, Any]) -> list[dict]:
    by_id = {row.get("action_id"): row for row in sources["next_action_rows"]}
    rows = [
        build_rag_action(by_id.get("RAG_STEP2_2026_100", {}), sources["rag"]),
        build_low_risk_action(by_id.get("LOW_RISK_REVIEW_APPLY_63", {}), sources["low_risk"]),
        build_catalogue_action(by_id.get("CATALOGUE_SYNC_4203", {}), sources["catalogue"]),
    ]
    return [row for row in rows if row.get("action_id")]


def base_action(action: dict, source: dict) -> dict:
    return {
        "priority": clean(action.get("priority")),
        "action_id": clean(action.get("action_id")),
        "lane": clean(action.get("lane")),
        "status": clean(action.get("status")),
        "title": clean(action.get("title")),
        "risk_level": clean(action.get("risk_level")),
        "impact_count": to_int(action.get("impact_count")),
        "writes_target": clean(action.get("writes_target")),
        "command": clean(action.get("command")),
        "source_status": clean(source.get("status")),
        "source_ready": yes_no(source.get("ready") is True),
        "source_applied": yes_no(source.get("applied") is True),
        "requires_explicit_confirmation": yes_no(source.get("requires_explicit_confirmation") is True),
        "guard_ok_rows": to_int(source.get("guard_ok_rows")),
        "guard_warn_rows": to_int(source.get("guard_warn_rows")),
        "guard_fail_rows": to_int(source.get("guard_fail_rows")),
        "primary_file": clean(action.get("primary_file")),
        "secondary_file": clean(action.get("secondary_file")),
    }


def build_rag_action(action: dict, source: dict) -> dict:
    row = base_action(action, source)
    row.update(
        {
            "expected_effect": f"attempt up to {to_int(source.get('expected_attempt_rows'))} PDFs and write extracted text/chunks",
            "baseline": (
                f"db_records={source.get('db_records', 0)} "
                f"with_text={source.get('db_has_text', 0)} "
                f"chunks={source.get('db_chunks', 0)} "
                f"db_mtime={source.get('db_mtime_baseline', '')}"
            ),
            "expected_after": (
                f"with_text between {source.get('expected_text_rows_after_min', '')} "
                f"and {source.get('expected_text_rows_after_max', '')}; DB mtime should change"
            ),
            "confirmation_prompt": clean(source.get("confirmation_prompt")),
            "abort_if": " | ".join(source.get("abort_if") or []),
        }
    )
    return row


def build_low_risk_action(action: dict, source: dict) -> dict:
    row = base_action(action, source)
    row.update(
        {
            "expected_effect": f"mark {to_int(source.get('changed_rows'))} review queue rows as approved",
            "baseline": (
                f"decision_rows={source.get('decision_rows', 0)} "
                f"no_change_rows={source.get('no_change_rows', 0)} "
                f"import_status={source.get('import_status', '')}"
            ),
            "expected_after": "approved review decisions become available to P2 rule planning",
            "confirmation_prompt": (
                "确认导入 63 条低风险 fast lane 审阅决策，允许更新 output/rule_candidates/*.csv 派生审阅队列。"
            ),
            "abort_if": (
                "low_risk_apply_preflight_readiness.status is not ready_for_explicit_apply_confirmation | "
                "guard_fail_rows > 0 | import_issue_rows > 0 | decisions are not low risk"
            ),
        }
    )
    return row


def build_catalogue_action(action: dict, source: dict) -> dict:
    row = base_action(action, source)
    row.update(
        {
            "expected_effect": f"create {to_int(source.get('planned_link_rows'))} missing symlinks under 整理后/",
            "baseline": (
                f"expected={source.get('expected_links', 0)} "
                f"existing={source.get('existing_correct_links', 0)} "
                f"missing={source.get('planned_link_rows', 0)} "
                f"conflicts={source.get('conflict_rows', 0)}"
            ),
            "expected_after": "catalogue audit missing_links should drop and source files remain unchanged",
            "confirmation_prompt": clean(source.get("confirmation_prompt")),
            "abort_if": (
                "catalogue_sync_preflight_readiness.status is not ready_for_explicit_catalogue_confirmation | "
                "guard_fail_rows > 0 | source_missing_rows > 0 | dry-run output differs from plan"
            ),
        }
    )
    return row


def build_guardrails(sources: dict[str, Any]) -> list[dict]:
    rows: list[dict] = []
    append_guardrails(rows, "RAG_STEP2_2026_100", sources["rag_guardrails"], "name")
    append_guardrails(rows, "LOW_RISK_REVIEW_APPLY_63", sources["low_risk_guardrails"], "check")
    append_guardrails(rows, "CATALOGUE_SYNC_4203", sources["catalogue_guardrails"], "name")
    return rows


def append_guardrails(rows: list[dict], action_id: str, source_rows: list[dict], name_field: str) -> None:
    for row in source_rows:
        rows.append(
            {
                "action_id": action_id,
                "check": clean(row.get(name_field)),
                "status": clean(row.get("status")),
                "detail": clean(row.get("detail")),
                "source": clean(row.get("source")),
            }
        )


def build_commands(sources: dict[str, Any]) -> list[dict]:
    rows: list[dict] = []
    append_commands(rows, "RAG_STEP2_2026_100", sources["rag_commands"], "writes_db")
    rows.extend(low_risk_commands(sources["low_risk"]))
    append_commands(rows, "CATALOGUE_SYNC_4203", sources["catalogue_commands"], "writes_catalogue")
    return rows


def append_commands(rows: list[dict], action_id: str, source_rows: list[dict], writes_field: str) -> None:
    for row in source_rows:
        rows.append(
            {
                "action_id": action_id,
                "stage": clean(row.get("stage")),
                "command": clean(row.get("command")),
                "writes_target": clean(row.get(writes_field)),
                "requires_confirmation": clean(row.get("requires_confirmation")),
                "run_when": clean(row.get("run_when")),
                "expected_effect": clean(row.get("expected_effect")),
            }
        )


def low_risk_commands(source: dict) -> list[dict]:
    return [
        {
            "action_id": "LOW_RISK_REVIEW_APPLY_63",
            "stage": "dry_run_import",
            "command": clean(source.get("apply_dry_run_command")),
            "writes_target": "no",
            "requires_confirmation": "no",
            "run_when": "before explicit apply confirmation",
            "expected_effect": "Recalculate merge plan without writing review queue.",
        },
        {
            "action_id": "LOW_RISK_REVIEW_APPLY_63",
            "stage": "write_import_plan",
            "command": clean(source.get("apply_plan_command")),
            "writes_target": "output/review_decision_import/",
            "requires_confirmation": "no",
            "run_when": "before explicit apply confirmation",
            "expected_effect": "Refresh derived import plan artifacts only.",
        },
        {
            "action_id": "LOW_RISK_REVIEW_APPLY_63",
            "stage": "apply_review_decisions",
            "command": clean(source.get("apply_command_requires_confirmation")),
            "writes_target": "output/rule_candidates/*.csv",
            "requires_confirmation": "yes",
            "run_when": "only after explicit user confirmation",
            "expected_effect": "Update review queue decisions for low-risk rows.",
        },
    ]


def build_readiness(
    output_dir: Path,
    sources: dict[str, Any],
    actions: list[dict],
    guardrails: list[dict],
    commands: list[dict],
) -> dict:
    guard_statuses = Counter(row["status"] for row in guardrails)
    action_failures = [
        row
        for row in actions
        if row.get("status") != "waiting_confirmation"
        or row.get("source_ready") != "yes"
        or row.get("source_applied") != "no"
        or row.get("requires_explicit_confirmation") != "yes"
        or to_int(row.get("guard_fail_rows")) != 0
    ]
    execute_commands = [row for row in commands if row.get("requires_confirmation") == "yes"]
    next_actions = sources["next_actions"]
    confirmation_rows = to_int(next_actions.get("requires_confirmation_rows"))
    ready = (
        len(actions) == confirmation_rows
        and confirmation_rows == 3
        and not action_failures
        and guard_statuses.get("fail", 0) == 0
        and len(execute_commands) == confirmation_rows
    )
    relative_output_dir = relative_to_output(output_dir)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_confirmation_review" if ready else "blocked_by_confirmation_guardrails",
        "ready": ready,
        "action_rows": len(actions),
        "confirmation_rows": confirmation_rows,
        "guardrail_rows": len(guardrails),
        "command_rows": len(commands),
        "execute_command_rows": len(execute_commands),
        "guard_ok_rows": guard_statuses.get("ok", 0),
        "guard_warn_rows": guard_statuses.get("warn", 0),
        "guard_fail_rows": guard_statuses.get("fail", 0),
        "fail_rows": len(action_failures) + guard_statuses.get("fail", 0),
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "actions_file": f"{relative_output_dir}/{ACTIONS_FILENAME}",
        "guardrails_file": f"{relative_output_dir}/{GUARDRAILS_FILENAME}",
        "commands_file": f"{relative_output_dir}/{COMMANDS_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "整理后/",
            "rag_data/reports.db",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
        ],
    }


def build_index(actions: list[dict], guardrails: list[dict], commands: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable confirmation impact readiness."},
        {"file": ACTIONS_FILENAME, "rows": len(actions), "description": "Confirmation-gated action impact summary."},
        {"file": GUARDRAILS_FILENAME, "rows": len(guardrails), "description": "Flattened guardrails across confirmation actions."},
        {"file": COMMANDS_FILENAME, "rows": len(commands), "description": "Precheck, execute, and post-run commands."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable confirmation impact report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static confirmation impact dashboard."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for confirmation impact artifacts."})
    return rows


def write_report(
    path: Path,
    readiness: dict,
    actions: list[dict],
    guardrails: list[dict],
    commands: list[dict],
    index_rows: list[dict],
) -> None:
    lines = [
        "# Confirmation Impact",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- actions: {readiness['action_rows']:,}",
        f"- guardrails: {readiness['guardrail_rows']:,}",
        f"- guard warn/fail: {readiness['guard_warn_rows']:,}/{readiness['guard_fail_rows']:,}",
        "",
        "## Actions",
        "",
        "| P | Action | Status | Risk | Impact | Writes | Guard | File |",
        "|---:|---|---|---|---:|---|---|---|",
    ]
    for row in actions:
        guard = f"{row['guard_ok_rows']}/{row['guard_warn_rows']}/{row['guard_fail_rows']}"
        lines.append(
            f"| {row['priority']} | `{row['action_id']}` {row['title']} | `{row['source_status']}` | "
            f"{row['risk_level']} | {to_int(row['impact_count']):,} | `{row['writes_target']}` | {guard} | `{row['primary_file']}` |"
        )
    lines.extend(["", "## Commands Requiring Confirmation", "", "| Action | Command | Writes |", "|---|---|---|"])
    for row in commands:
        if row.get("requires_confirmation") == "yes":
            lines.append(f"| `{row['action_id']}` | `{row['command']}` | `{row['writes_target']}` |")
    lines.extend(["", "## Guardrails", "", "| Action | Check | Status | Detail |", "|---|---|---|---|"])
    for row in guardrails:
        lines.append(f"| `{row['action_id']}` | `{row['check']}` | `{row['status']}` | {row['detail']} |")
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, actions: list[dict], guardrails: list[dict], commands: list[dict]) -> None:
    payload_json = json.dumps(
        {"readiness": readiness, "actions": actions, "guardrails": guardrails, "commands": commands},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Confirmation Impact</title>
  <style>
    :root { color-scheme: light; --bg:#f7f8f5; --panel:#fff; --border:#d7ded5; --text:#182131; --muted:#5f6d83; --accent:#12685f; --warn:#a15c00; --danger:#a02535; --line:#1f2937; }
    * { box-sizing:border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; line-height:1.45; letter-spacing:0; }
    header { padding:20px 22px 15px; border-bottom:2px solid var(--line); background:#fbfcfa; }
    h1 { margin:0; font-size:24px; line-height:1.15; }
    h2 { margin:0; font-size:15px; }
    main { padding:16px 22px 24px; }
    a { color:#0f5d55; font-weight:800; text-decoration:none; }
    .meta { color:var(--muted); font-size:13px; margin-top:6px; }
    .stats { display:grid; grid-template-columns:repeat(5,minmax(130px,1fr)); gap:10px; margin-bottom:12px; }
    .stat,.panel { background:var(--panel); border:1px solid var(--border); border-radius:8px; }
    .stat { min-height:78px; padding:12px; }
    .stat span { display:block; color:var(--muted); font-size:12px; font-weight:800; }
    .stat strong { display:block; margin-top:6px; font-size:24px; line-height:1; font-variant-numeric:tabular-nums; }
    .panel { margin-bottom:12px; overflow:hidden; }
    .panel-head { padding:12px; border-bottom:1px solid var(--border); background:#fbfcfa; display:flex; justify-content:space-between; gap:8px; align-items:center; }
    .table-wrap { overflow:auto; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    .wide { min-width:1120px; }
    th,td { padding:8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }
    th { color:var(--muted); background:#fbfcfa; position:sticky; top:0; z-index:1; }
    .badge { display:inline-flex; border:1px solid var(--border); border-radius:999px; padding:2px 8px; font-size:12px; font-weight:850; white-space:nowrap; }
    .ok { color:var(--accent); background:#eef8f3; border-color:#b9d7c8; }
    .warn { color:var(--warn); background:#fff8ed; border-color:#edc993; }
    .fail { color:var(--danger); background:#fff0f2; border-color:#efbbc1; }
    code { font-family:"SFMono-Regular",Consolas,monospace; font-size:12px; overflow-wrap:anywhere; }
    @media (max-width:900px) { main { padding:12px; } header { padding:16px 12px; } .stats { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <header>
    <h1>Confirmation Impact</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <section class="stats" id="stats"></section>
    <section class="panel">
      <div class="panel-head"><h2>Actions</h2><span class="meta" id="actionScope"></span></div>
      <div class="table-wrap"><table id="actions" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Commands Requiring Confirmation</h2><span class="meta" id="commandScope"></span></div>
      <div class="table-wrap"><table id="commands" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Guardrails</h2><span class="meta" id="guardScope"></span></div>
      <div class="table-wrap"><table id="guardrails" class="wide"></table></div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const badgeClass = (status) => status === "ok" || status === "ready_for_confirmation_review" || status === "yes" ? "ok" : (status === "fail" || status === "blocked_by_confirmation_guardrails" ? "fail" : "warn");
    const hrefFor = (path) => path && !path.startsWith("../") && !path.startsWith("/") ? `../${path}` : path;
    const link = (path) => path ? `<a href="${esc(hrefFor(path))}" target="_blank" rel="noreferrer">${esc(path)}</a>` : "";
    document.getElementById("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    document.getElementById("stats").innerHTML = [
      ["Status", r.status],
      ["Actions", r.action_rows],
      ["Confirm", r.confirmation_rows],
      ["Guard warn", r.guard_warn_rows],
      ["Guard fail", r.guard_fail_rows],
    ].map(([label,value]) => `<div class="stat"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join("");
    document.getElementById("actionScope").textContent = `${fmt((DATA.actions || []).length)} rows`;
    document.getElementById("actions").innerHTML = `<thead><tr><th>P</th><th>Status</th><th>Action</th><th>Risk</th><th>Impact</th><th>Writes</th><th>Guard</th><th>File</th><th>Abort If</th></tr></thead><tbody>${(DATA.actions || []).map((row) => `<tr><td>${esc(row.priority)}</td><td><span class="badge ${badgeClass(row.source_status)}">${esc(row.source_status)}</span></td><td><code>${esc(row.action_id)}</code><div>${esc(row.title)}</div><code>${esc(row.command)}</code></td><td>${esc(row.risk_level)}</td><td>${fmt(row.impact_count)}</td><td>${esc(row.writes_target)}</td><td>${esc(row.guard_ok_rows)}/${esc(row.guard_warn_rows)}/${esc(row.guard_fail_rows)}</td><td>${link(row.primary_file)}</td><td>${esc(row.abort_if)}</td></tr>`).join("")}</tbody>`;
    const confirmCommands = (DATA.commands || []).filter((row) => row.requires_confirmation === "yes");
    document.getElementById("commandScope").textContent = `${fmt(confirmCommands.length)} rows`;
    document.getElementById("commands").innerHTML = `<thead><tr><th>Action</th><th>Stage</th><th>Command</th><th>Writes</th><th>Effect</th></tr></thead><tbody>${confirmCommands.map((row) => `<tr><td><code>${esc(row.action_id)}</code></td><td>${esc(row.stage)}</td><td><code>${esc(row.command)}</code></td><td>${esc(row.writes_target)}</td><td>${esc(row.expected_effect)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("guardScope").textContent = `${fmt((DATA.guardrails || []).length)} rows`;
    document.getElementById("guardrails").innerHTML = `<thead><tr><th>Action</th><th>Status</th><th>Check</th><th>Detail</th><th>Source</th></tr></thead><tbody>${(DATA.guardrails || []).map((row) => `<tr><td><code>${esc(row.action_id)}</code></td><td><span class="badge ${badgeClass(row.status)}">${esc(row.status)}</span></td><td>${esc(row.check)}</td><td>${esc(row.detail)}</td><td>${esc(row.source)}</td></tr>`).join("")}</tbody>`;
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def read_csv_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def relative_to_output(path: Path) -> str:
    try:
        return path.relative_to(OUTPUT_DIR).as_posix()
    except ValueError:
        return str(path)


def clean(value: object) -> str:
    return "" if value is None else str(value).strip()


def to_int(value: object) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def yes_no(value: bool) -> str:
    return "yes" if value else "no"


if __name__ == "__main__":
    main()
