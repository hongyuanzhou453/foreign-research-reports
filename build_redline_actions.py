#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only redline action hub.

This package consolidates actions that must not be executed without explicit
user confirmation. It does not apply review decisions, create symlinks, extract
PDF text, edit metadata, or write to the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "redline_actions"

READINESS_FILENAME = "redline_actions_readiness.json"
ACTIONS_FILENAME = "redline_actions.csv"
COMMANDS_FILENAME = "redline_commands.csv"
GUARDRAILS_FILENAME = "redline_guardrails.csv"
INDEX_FILENAME = "redline_actions_index.csv"
REPORT_FILENAME = "redline_actions.md"
HTML_FILENAME = "redline_actions.html"

CONFIRMATION_READINESS = OUTPUT_DIR / "confirmation_impact" / "confirmation_impact_readiness.json"
CONFIRMATION_ACTIONS = OUTPUT_DIR / "confirmation_impact" / "confirmation_actions.csv"
CONFIRMATION_COMMANDS = OUTPUT_DIR / "confirmation_impact" / "confirmation_commands.csv"
CONFIRMATION_GUARDRAILS = OUTPUT_DIR / "confirmation_impact" / "confirmation_guardrails.csv"
NEXT_ACTIONS_READINESS = OUTPUT_DIR / "next_actions" / "next_actions_readiness.json"

ACTION_FIELDS = [
    "priority",
    "action_id",
    "lane",
    "status",
    "redline_status",
    "title",
    "risk_level",
    "impact_count",
    "writes_target",
    "command",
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
COMMAND_FIELDS = [
    "action_id",
    "stage",
    "command",
    "writes_target",
    "requires_confirmation",
    "run_when",
    "expected_effect",
]
GUARDRAIL_FIELDS = ["action_id", "check", "status", "detail", "source"]
INDEX_FIELDS = ["file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only redline action hub.")
    parser.add_argument("--dry-run", action="store_true", help="Print summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    sources = load_sources()
    actions = build_actions(sources)
    commands = build_commands(sources, actions)
    guardrails = build_guardrails(sources, actions)
    readiness = build_readiness(output_dir, sources, actions, commands, guardrails)
    index_rows = build_index(actions, commands, guardrails)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "redline_actions="
            f"status={readiness['status']} "
            f"actions={readiness['action_rows']} "
            f"ready={readiness['ready_to_confirm_rows']} "
            f"guard_fail={readiness['guard_fail_rows']} "
            f"write_commands={readiness['write_command_rows']}"
        )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / ACTIONS_FILENAME, actions, ACTION_FIELDS)
    write_csv(output_dir / COMMANDS_FILENAME, commands, COMMAND_FIELDS)
    write_csv(output_dir / GUARDRAILS_FILENAME, guardrails, GUARDRAIL_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, actions, commands, guardrails, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, actions, commands, guardrails)

    print(f"wrote {output_dir}")
    print(
        "redline_actions="
        f"status={readiness['status']} "
        f"actions={readiness['action_rows']} "
        f"ready={readiness['ready_to_confirm_rows']} "
        f"guard_fail={readiness['guard_fail_rows']} "
        f"write_commands={readiness['write_command_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def load_sources() -> dict:
    return {
        "confirmation": read_json(CONFIRMATION_READINESS),
        "next_actions": read_json(NEXT_ACTIONS_READINESS),
        "actions": read_csv_rows(CONFIRMATION_ACTIONS),
        "commands": read_csv_rows(CONFIRMATION_COMMANDS),
        "guardrails": read_csv_rows(CONFIRMATION_GUARDRAILS),
    }


def build_actions(sources: dict) -> list[dict]:
    rows = []
    for row in sources["actions"]:
        requires = clean(row.get("requires_explicit_confirmation")) == "yes"
        guard_fail = to_int(row.get("guard_fail_rows"))
        status = clean(row.get("status"))
        redline_status = "ready_to_confirm" if requires and status == "waiting_confirmation" and guard_fail == 0 else "blocked"
        rows.append(
            {
                **{field: clean(row.get(field)) for field in ACTION_FIELDS},
                "priority": to_int(row.get("priority")),
                "impact_count": to_int(row.get("impact_count")),
                "guard_ok_rows": to_int(row.get("guard_ok_rows")),
                "guard_warn_rows": to_int(row.get("guard_warn_rows")),
                "guard_fail_rows": guard_fail,
                "redline_status": redline_status,
            }
        )
    return sorted(rows, key=lambda item: (to_int(item.get("priority")), clean(item.get("action_id"))))


def build_commands(sources: dict, actions: list[dict]) -> list[dict]:
    action_ids = {row["action_id"] for row in actions}
    return [
        {field: clean(row.get(field)) for field in COMMAND_FIELDS}
        for row in sources["commands"]
        if clean(row.get("action_id")) in action_ids
    ]


def build_guardrails(sources: dict, actions: list[dict]) -> list[dict]:
    action_ids = {row["action_id"] for row in actions}
    return [
        {field: clean(row.get(field)) for field in GUARDRAIL_FIELDS}
        for row in sources["guardrails"]
        if clean(row.get("action_id")) in action_ids
    ]


def build_readiness(output_dir: Path, sources: dict, actions: list[dict], commands: list[dict], guardrails: list[dict]) -> dict:
    action_statuses = Counter(clean(row.get("redline_status")) for row in actions)
    risk_levels = Counter(clean(row.get("risk_level")) for row in actions)
    guard_statuses = Counter(clean(row.get("status")) for row in guardrails)
    write_commands = [
        row for row in commands
        if clean(row.get("requires_confirmation")) == "yes"
        or clean(row.get("writes_target")) not in {"", "no", "none"}
    ]
    ready = (
        bool(actions)
        and action_statuses.get("ready_to_confirm", 0) == len(actions)
        and guard_statuses.get("fail", 0) == 0
        and all(clean(row.get("requires_explicit_confirmation")) == "yes" for row in actions)
    )
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_redline_confirmation" if ready else "needs_review",
        "ready": ready,
        "action_rows": len(actions),
        "ready_to_confirm_rows": action_statuses.get("ready_to_confirm", 0),
        "blocked_rows": action_statuses.get("blocked", 0),
        "high_risk_rows": risk_levels.get("high", 0),
        "medium_risk_rows": risk_levels.get("medium", 0),
        "guard_ok_rows": guard_statuses.get("ok", 0),
        "guard_warn_rows": guard_statuses.get("warn", 0),
        "guard_fail_rows": guard_statuses.get("fail", 0),
        "command_rows": len(commands),
        "write_command_rows": len(write_commands),
        "confirmation_status": clean(sources["confirmation"].get("status")),
        "next_actions_status": clean(sources["next_actions"].get("status")),
        "output_dir": rel(output_dir),
        "readiness_file": rel(output_dir / READINESS_FILENAME),
        "actions_file": rel(output_dir / ACTIONS_FILENAME),
        "commands_file": rel(output_dir / COMMANDS_FILENAME),
        "guardrails_file": rel(output_dir / GUARDRAILS_FILENAME),
        "index_file": rel(output_dir / INDEX_FILENAME),
        "report_file": rel(output_dir / REPORT_FILENAME),
        "html_file": rel(output_dir / HTML_FILENAME),
        "no_write_targets": ["2025年/", "2026年/", "rag_data/reports.db", "整理后/", "output/rule_candidates/*.csv"],
    }


def build_index(actions: list[dict], commands: list[dict], guardrails: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable redline action status."},
        {"file": ACTIONS_FILENAME, "rows": len(actions), "description": "Actions requiring explicit confirmation."},
        {"file": COMMANDS_FILENAME, "rows": len(commands), "description": "Precheck, execution, and post-run commands."},
        {"file": GUARDRAILS_FILENAME, "rows": len(guardrails), "description": "Guardrail checks copied from confirmation impact."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable redline summary."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static redline action page."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for redline action artifacts."})
    return rows


def write_report(path: Path, readiness: dict, actions: list[dict], commands: list[dict], guardrails: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# Redline Actions",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- actions: {readiness['action_rows']:,}",
        f"- ready_to_confirm: {readiness['ready_to_confirm_rows']:,}",
        f"- guard_warn/fail: {readiness['guard_warn_rows']:,}/{readiness['guard_fail_rows']:,}",
        f"- write_commands: {readiness['write_command_rows']:,}",
        "",
        "## Actions",
        "",
        "| Priority | Action | Risk | Writes | Guard fail | Command |",
        "|---:|---|---|---|---:|---|",
    ]
    for row in actions:
        lines.append(
            f"| {row['priority']} | `{row['action_id']}` {row['title']} | "
            f"{row['risk_level']} | `{row['writes_target']}` | {row['guard_fail_rows']} | `{row['command']}` |"
        )
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    lines.extend(["", "## Guardrail Summary", "", f"- rows: {len(guardrails):,}", f"- commands: {len(commands):,}"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, actions: list[dict], commands: list[dict], guardrails: list[dict]) -> None:
    payload = json.dumps({"readiness": readiness, "actions": actions, "commands": commands, "guardrails": guardrails}, ensure_ascii=False)
    html = f"""<!doctype html>
<html lang=\"zh-CN\">
<head>
  <meta charset=\"utf-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
  <title>Redline Actions</title>
  <style>
    body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, \"Segoe UI\", sans-serif; color: #1f2933; background: #f7f8fa; }}
    header {{ padding: 24px 28px 12px; background: #ffffff; border-bottom: 1px solid #dde2e8; }}
    h1 {{ margin: 0 0 8px; font-size: 24px; }}
    main {{ padding: 20px 28px 32px; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; margin-bottom: 18px; }}
    .metric, .panel {{ background: #ffffff; border: 1px solid #dde2e8; border-radius: 8px; padding: 14px; }}
    .label {{ color: #667085; font-size: 12px; text-transform: uppercase; }}
    .value {{ font-size: 22px; font-weight: 700; margin-top: 4px; }}
    table {{ width: 100%; border-collapse: collapse; background: #ffffff; border: 1px solid #dde2e8; }}
    th, td {{ padding: 10px; border-bottom: 1px solid #edf0f3; text-align: left; vertical-align: top; font-size: 13px; }}
    th {{ color: #52606d; background: #f3f5f7; }}
    code {{ background: #eef2f6; padding: 2px 4px; border-radius: 4px; }}
    .risk-high {{ color: #b42318; font-weight: 700; }}
    .risk-medium {{ color: #b54708; font-weight: 700; }}
  </style>
</head>
<body>
  <header>
    <h1>Redline Actions</h1>
    <div id=\"subtitle\"></div>
  </header>
  <main>
    <section class=\"grid\" id=\"metrics\"></section>
    <section class=\"panel\">
      <table>
        <thead><tr><th>Action</th><th>Risk</th><th>Writes</th><th>Guards</th><th>Command</th><th>Prompt</th></tr></thead>
        <tbody id=\"actions\"></tbody>
      </table>
    </section>
  </main>
  <script id=\"payload\" type=\"application/json\">{payload}</script>
  <script>
    const data = JSON.parse(document.getElementById("payload").textContent);
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({{"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;","'":"&#39;"}}[ch]));
    const fmt = (value) => Number(value || 0).toLocaleString();
    const readiness = data.readiness || {{}};
    document.getElementById("subtitle").textContent = `${{readiness.status || "missing"}} · generated ${{readiness.generated_at || ""}}`;
    document.getElementById("metrics").innerHTML = [
      ["Actions", readiness.action_rows],
      ["Ready", readiness.ready_to_confirm_rows],
      ["High risk", readiness.high_risk_rows],
      ["Guard fail", readiness.guard_fail_rows],
      ["Write commands", readiness.write_command_rows],
    ].map(([label, value]) => `<div class=\"metric\"><div class=\"label\">${{esc(label)}}</div><div class=\"value\">${{fmt(value)}}</div></div>`).join("");
    document.getElementById("actions").innerHTML = (data.actions || []).map((row) => `
      <tr>
        <td><strong>${{esc(row.action_id)}}</strong><br>${{esc(row.title)}}<br><small>${{esc(row.expected_effect)}}</small></td>
        <td class=\"risk-${{esc(row.risk_level)}}\">${{esc(row.risk_level)}}</td>
        <td><code>${{esc(row.writes_target)}}</code></td>
        <td>${{fmt(row.guard_ok_rows)}} ok / ${{fmt(row.guard_warn_rows)}} warn / ${{fmt(row.guard_fail_rows)}} fail</td>
        <td><code>${{esc(row.command)}}</code></td>
        <td>${{esc(row.confirmation_prompt)}}<br><small>${{esc(row.abort_if)}}</small></td>
      </tr>
    `).join("");
  </script>
</body>
</html>
"""
    path.write_text(html, encoding="utf-8")


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def read_csv_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def rel(path: Path) -> str:
    try:
        return path.relative_to(OUTPUT_DIR).as_posix()
    except ValueError:
        return path.as_posix()


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
