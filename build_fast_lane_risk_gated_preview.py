#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build risk-gated fast-lane approval preview packages.

This derived workflow reads the fast-lane approved decisions preview and the
semantic risk audit, then splits decisions into low/medium/high risk packages.
Only the low-risk package gets import dry-run and P2 preview artifacts. Nothing
is applied to the review queue, classification rules, formal JSONL, PDFs, or
the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import import_review_decisions as review_import
import plan_p2_rule_updates as p2_plan


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
QUEUE_CSV = OUTPUT_DIR / "rule_candidates" / "rule_candidate_review_queue.csv"
DECISIONS_CSV = OUTPUT_DIR / "fast_lane_approval_preview" / "fast_lane_approved_decisions_preview.csv"
RISK_AUDIT_CSV = OUTPUT_DIR / "fast_lane_risk_audit" / "fast_lane_risk_audit.csv"
RISK_READINESS_JSON = OUTPUT_DIR / "fast_lane_risk_audit" / "fast_lane_risk_audit_readiness.json"
REVIEW_SUMMARY_CSV = OUTPUT_DIR / "rule_candidates" / "rule_review_summary.csv"
PREVIEW_DIR = OUTPUT_DIR / "fast_lane_risk_gated_preview"

READINESS_FILENAME = "risk_gated_readiness.json"
INDEX_FILENAME = "risk_gated_index.csv"
REPORT_FILENAME = "risk_gated_preview.md"
HTML_FILENAME = "risk_gated_preview.html"
ALL_WITH_RISK_FILENAME = "all_decisions_with_risk.csv"
LOW_DECISIONS_FILENAME = "low_risk_decisions_preview.csv"
MEDIUM_DECISIONS_FILENAME = "medium_risk_spot_check_decisions.csv"
HIGH_DECISIONS_FILENAME = "high_risk_review_first_decisions.csv"
GATE_PLAN_FILENAME = "risk_gate_plan.csv"
LOW_IMPORT_DIRNAME = "low_risk_import_plan"
LOW_P2_DIRNAME = "low_risk_p2_actions"

RISK_FIELDS = [
    "risk_level",
    "risk_score",
    "risk_flags",
    "review_recommendation",
    "risk_rank",
]

GATE_FIELDS = [
    "gate_order",
    "gate_id",
    "risk_level",
    "recommendation",
    "rows",
    "impact_count",
    "decision_file",
    "import_status",
    "import_ready_rows",
    "import_issue_rows",
    "p2_status",
    "p2_action_rows",
    "p2_needs_details",
    "next_step",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build risk-gated fast-lane approval preview packages.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned packages without writing files.")
    parser.add_argument("--decisions", type=Path, default=DECISIONS_CSV, help="Fast-lane decisions preview CSV.")
    parser.add_argument("--risk-audit", type=Path, default=RISK_AUDIT_CSV, help="Fast-lane risk audit CSV.")
    parser.add_argument("--output-dir", type=Path, default=PREVIEW_DIR, help="Risk-gated output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    decisions_path = resolve_workspace_path(args.decisions)
    risk_audit_path = resolve_workspace_path(args.risk_audit)
    output_dir = resolve_workspace_path(args.output_dir)
    low_import_dir = output_dir / LOW_IMPORT_DIRNAME
    low_p2_dir = output_dir / LOW_P2_DIRNAME

    decision_rows = read_csv(decisions_path)
    risk_rows = read_csv(risk_audit_path)
    risk_by_id = {row.get("review_id", ""): row for row in risk_rows if row.get("review_id")}
    joined_rows = join_risk(decision_rows, risk_by_id)
    grouped = {
        "low": [row for row in joined_rows if row.get("risk_level") == "low"],
        "medium": [row for row in joined_rows if row.get("risk_level") == "medium"],
        "high": [row for row in joined_rows if row.get("risk_level") == "high"],
    }

    queue_rows = read_csv(QUEUE_CSV)
    low_decisions_path = output_dir / LOW_DECISIONS_FILENAME
    low_import = review_import.build_import_plan(queue_rows, grouped["low"], QUEUE_CSV, low_decisions_path, low_import_dir)
    low_actions = p2_plan.build_actions(grouped["low"])
    low_p2_readiness = p2_plan.build_readiness(
        low_p2_dir,
        low_decisions_path,
        grouped["low"],
        read_csv(REVIEW_SUMMARY_CSV),
        low_actions,
    )
    low_p2_index = p2_plan.build_index(low_p2_dir, low_actions, low_p2_readiness)
    risk_readiness = read_json(RISK_READINESS_JSON)
    gate_rows = build_gate_rows(output_dir, grouped, low_import["readiness"], low_p2_readiness)
    readiness = build_readiness(output_dir, decisions_path, risk_audit_path, risk_readiness, grouped, low_import["readiness"], low_p2_readiness)
    index_rows = build_index(output_dir, readiness)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "risk_gated="
            f"total={readiness['decision_rows']} "
            f"low={readiness['low_risk_rows']} "
            f"medium={readiness['medium_risk_rows']} "
            f"high={readiness['high_risk_rows']} "
            f"low_import_ready={readiness['low_import_ready_rows']} "
            f"low_p2_actions={readiness['low_p2_action_rows']}"
        )
        for row in gate_rows:
            print(f"  - {row['gate_id']} rows={row['rows']} next={row['next_step']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    low_import_dir.mkdir(parents=True, exist_ok=True)
    low_p2_dir.mkdir(parents=True, exist_ok=True)
    fieldnames = decision_fields(joined_rows)
    write_csv(output_dir / ALL_WITH_RISK_FILENAME, joined_rows, fieldnames)
    write_csv(output_dir / LOW_DECISIONS_FILENAME, grouped["low"], fieldnames)
    write_csv(output_dir / MEDIUM_DECISIONS_FILENAME, grouped["medium"], fieldnames)
    write_csv(output_dir / HIGH_DECISIONS_FILENAME, grouped["high"], fieldnames)
    write_csv(output_dir / GATE_PLAN_FILENAME, gate_rows, GATE_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_report(output_dir / REPORT_FILENAME, readiness, gate_rows)
    write_html(output_dir / HTML_FILENAME, readiness, gate_rows, joined_rows)
    review_import.write_plan_artifacts(low_import_dir, low_import)
    p2_plan.write_csv(low_p2_dir / p2_plan.ACTIONS_FILENAME, low_actions, p2_plan.action_fields())
    p2_plan.write_csv(low_p2_dir / p2_plan.INDEX_FILENAME, low_p2_index, ["file", "rows", "description"])
    p2_plan.write_json(low_p2_dir / p2_plan.READINESS_FILENAME, low_p2_readiness)
    p2_plan.write_markdown(low_p2_dir / p2_plan.PLAN_MARKDOWN_FILENAME, low_p2_readiness, low_actions, low_p2_index)

    print(f"wrote {output_dir}")
    print(
        "risk_gated="
        f"total={readiness['decision_rows']} "
        f"low={readiness['low_risk_rows']} "
        f"medium={readiness['medium_risk_rows']} "
        f"high={readiness['high_risk_rows']} "
        f"low_import_ready={readiness['low_import_ready_rows']} "
        f"low_p2_actions={readiness['low_p2_action_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else BASE_DIR / path


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"error": str(exc)}


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def join_risk(decision_rows: list[dict], risk_by_id: dict[str, dict]) -> list[dict]:
    rows = []
    for row in decision_rows:
        next_row = dict(row)
        risk = risk_by_id.get(row.get("review_id", ""), {})
        for field in RISK_FIELDS:
            next_row[field] = clean(risk.get(field))
        if not next_row.get("risk_level"):
            next_row["risk_level"] = "unknown"
            next_row["review_recommendation"] = "review_before_apply"
        rows.append(next_row)
    return rows


def decision_fields(rows: list[dict]) -> list[str]:
    preferred = list(rows[0].keys()) if rows else []
    for field in RISK_FIELDS:
        if field not in preferred:
            preferred.append(field)
    return preferred


def build_gate_rows(output_dir: Path, grouped: dict[str, list[dict]], low_import_readiness: dict, low_p2_readiness: dict) -> list[dict]:
    relative = output_dir.relative_to(OUTPUT_DIR).as_posix()
    gate_specs = [
        (
            1,
            "low_risk_apply_candidate",
            "low",
            "ok_after_sample_check",
            LOW_DECISIONS_FILENAME,
            "低风险候选；抽查样本后可作为首批 apply 确认对象。",
        ),
        (
            2,
            "medium_risk_spot_check",
            "medium",
            "spot_check_before_apply",
            MEDIUM_DECISIONS_FILENAME,
            "中风险候选；先抽查 flags 和样本，再决定是否纳入下一批。",
        ),
        (
            3,
            "high_risk_review_first",
            "high",
            "review_before_apply",
            HIGH_DECISIONS_FILENAME,
            "高风险候选；先人工处理，不进入自动批量确认。",
        ),
    ]
    rows = []
    for order, gate_id, level, recommendation, filename, next_step in gate_specs:
        subset = grouped[level]
        rows.append(
            {
                "gate_order": order,
                "gate_id": gate_id,
                "risk_level": level,
                "recommendation": recommendation,
                "rows": len(subset),
                "impact_count": sum(to_int(row.get("impact_count")) for row in subset),
                "decision_file": f"{relative}/{filename}",
                "import_status": low_import_readiness.get("status", "") if level == "low" else "",
                "import_ready_rows": low_import_readiness.get("ready_rows", "") if level == "low" else "",
                "import_issue_rows": low_import_readiness.get("validation_issue_rows", "") if level == "low" else "",
                "p2_status": low_p2_readiness.get("status", "") if level == "low" else "",
                "p2_action_rows": low_p2_readiness.get("action_rows", "") if level == "low" else "",
                "p2_needs_details": low_p2_readiness.get("actions_needing_details", "") if level == "low" else "",
                "next_step": next_step,
            }
        )
    return rows


def build_readiness(
    output_dir: Path,
    decisions_path: Path,
    risk_audit_path: Path,
    risk_readiness: dict,
    grouped: dict[str, list[dict]],
    low_import_readiness: dict,
    low_p2_readiness: dict,
) -> dict:
    relative = output_dir.relative_to(OUTPUT_DIR).as_posix()
    total = sum(len(rows) for rows in grouped.values())
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "low_risk_ready_for_human_confirmation" if grouped["low"] else "blocked_no_low_risk_rows",
        "ready": bool(grouped["low"]),
        "decision_rows": total,
        "low_risk_rows": len(grouped["low"]),
        "medium_risk_rows": len(grouped["medium"]),
        "high_risk_rows": len(grouped["high"]),
        "risk_audit_status": clean(risk_readiness.get("status")),
        "risk_review_first_rows": int(risk_readiness.get("review_first_rows") or 0),
        "low_import_status": clean(low_import_readiness.get("status")),
        "low_import_apply_ready": bool(low_import_readiness.get("apply_ready")),
        "low_import_ready_rows": int(low_import_readiness.get("ready_rows") or 0),
        "low_import_issue_rows": int(low_import_readiness.get("validation_issue_rows") or 0),
        "low_p2_status": clean(low_p2_readiness.get("status")),
        "low_p2_ready": bool(low_p2_readiness.get("ready")),
        "low_p2_action_rows": int(low_p2_readiness.get("action_rows") or 0),
        "low_p2_needs_details": int(low_p2_readiness.get("actions_needing_details") or 0),
        "source_decisions_file": decisions_path.relative_to(OUTPUT_DIR).as_posix() if decisions_path.is_relative_to(OUTPUT_DIR) else str(decisions_path),
        "source_risk_audit_file": risk_audit_path.relative_to(OUTPUT_DIR).as_posix() if risk_audit_path.is_relative_to(OUTPUT_DIR) else str(risk_audit_path),
        "output_dir": relative,
        "all_with_risk_file": f"{relative}/{ALL_WITH_RISK_FILENAME}",
        "low_decisions_file": f"{relative}/{LOW_DECISIONS_FILENAME}",
        "medium_decisions_file": f"{relative}/{MEDIUM_DECISIONS_FILENAME}",
        "high_decisions_file": f"{relative}/{HIGH_DECISIONS_FILENAME}",
        "gate_plan_file": f"{relative}/{GATE_PLAN_FILENAME}",
        "index_file": f"{relative}/{INDEX_FILENAME}",
        "report_file": f"{relative}/{REPORT_FILENAME}",
        "html_file": f"{relative}/{HTML_FILENAME}",
        "readiness_file": f"{relative}/{READINESS_FILENAME}",
        "low_import_readiness_file": f"{relative}/{LOW_IMPORT_DIRNAME}/{review_import.READINESS_FILENAME}",
        "low_import_plan_file": f"{relative}/{LOW_IMPORT_DIRNAME}/{review_import.PLAN_FILENAME}",
        "low_import_issues_file": f"{relative}/{LOW_IMPORT_DIRNAME}/{review_import.VALIDATION_FILENAME}",
        "low_p2_readiness_file": f"{relative}/{LOW_P2_DIRNAME}/{p2_plan.READINESS_FILENAME}",
        "low_p2_actions_file": f"{relative}/{LOW_P2_DIRNAME}/{p2_plan.ACTIONS_FILENAME}",
        "low_p2_plan_file": f"{relative}/{LOW_P2_DIRNAME}/{p2_plan.PLAN_MARKDOWN_FILENAME}",
    }


def build_index(output_dir: Path, readiness: dict) -> list[dict]:
    files = [
        (READINESS_FILENAME, 1, "Machine-readable risk-gated preview readiness."),
        (GATE_PLAN_FILENAME, 3, "Human decision gate order and next steps."),
        (ALL_WITH_RISK_FILENAME, readiness["decision_rows"], "All decisions joined with semantic risk fields."),
        (LOW_DECISIONS_FILENAME, readiness["low_risk_rows"], "Low-risk decisions; first confirmation candidate."),
        (MEDIUM_DECISIONS_FILENAME, readiness["medium_risk_rows"], "Medium-risk decisions for spot check."),
        (HIGH_DECISIONS_FILENAME, readiness["high_risk_rows"], "High-risk decisions to review before apply."),
        (REPORT_FILENAME, 1, "Human-readable risk-gated plan."),
        (HTML_FILENAME, 1, "Local static risk-gated dashboard."),
        (f"{LOW_IMPORT_DIRNAME}/{review_import.READINESS_FILENAME}", 1, "Low-risk import dry-run readiness."),
        (f"{LOW_IMPORT_DIRNAME}/{review_import.PLAN_FILENAME}", readiness["low_import_ready_rows"], "Low-risk import merge plan."),
        (f"{LOW_P2_DIRNAME}/{p2_plan.ACTIONS_FILENAME}", readiness["low_p2_action_rows"], "Low-risk P2 actions preview."),
        (f"{LOW_P2_DIRNAME}/{p2_plan.PLAN_MARKDOWN_FILENAME}", 1, "Low-risk P2 plan."),
    ]
    return [{"file": file, "rows": rows, "description": desc} for file, rows, desc in files]


def write_report(path: Path, readiness: dict, gate_rows: list[dict]) -> None:
    lines = [
        "# Fast lane risk-gated preview",
        "",
        f"- status: `{readiness['status']}`",
        f"- decisions: {readiness['decision_rows']}",
        f"- low / medium / high: {readiness['low_risk_rows']} / {readiness['medium_risk_rows']} / {readiness['high_risk_rows']}",
        f"- low import: `{readiness['low_import_status']}` ready_rows={readiness['low_import_ready_rows']} issues={readiness['low_import_issue_rows']}",
        f"- low P2: `{readiness['low_p2_status']}` actions={readiness['low_p2_action_rows']} needs_details={readiness['low_p2_needs_details']}",
        "",
        "This is a derived preview. It does not apply decisions or edit source data.",
        "",
        "## Gate Plan",
        "",
        "| Order | Gate | Rows | Next step |",
        "|---:|---|---:|---|",
    ]
    for row in gate_rows:
        lines.append(f"| {row['gate_order']} | {row['gate_id']} | {row['rows']} | {row['next_step']} |")
    lines.extend(
        [
            "",
            "## Suggested commands after human confirmation",
            "",
            "```bash",
            f"python3 import_review_decisions.py --decisions {readiness['low_decisions_file']}",
            f"python3 import_review_decisions.py --decisions {readiness['low_decisions_file']} --write-plan",
            f"python3 import_review_decisions.py --decisions {readiness['low_decisions_file']} --apply",
            "python3 build_rule_candidates.py",
            "python3 plan_p2_rule_updates.py",
            "python3 refresh_research_library.py --write",
            "```",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, gate_rows: list[dict], rows: list[dict]) -> None:
    payload = {
        "readiness": readiness,
        "gates": gate_rows,
        "rows": rows,
    }
    html = HTML_TEMPLATE.replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    path.write_text(html, encoding="utf-8")


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or 0))
    except ValueError:
        return 0


HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>Risk Gated Fast Lane Preview</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f7f5;
      --panel: #fff;
      --line: #dbe1da;
      --text: #17202a;
      --muted: #647084;
      --accent: #0f766e;
      --warn: #a16207;
      --danger: #be123c;
      --soft: #eef7f4;
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: var(--text); font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    header { padding: 18px 22px 14px; background: var(--panel); border-bottom: 1px solid var(--line); }
    h1 { margin: 0 0 6px; font-size: 21px; letter-spacing: 0; }
    .sub { color: var(--muted); }
    .wrap { padding: 14px 22px 24px; display: grid; gap: 12px; }
    .stats, .gates { display: grid; grid-template-columns: repeat(4, minmax(130px, 1fr)); gap: 10px; }
    .stat, .gate, .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; }
    .stat, .gate { padding: 10px 12px; }
    .stat span, .gate span { display: block; color: var(--muted); font-size: 12px; font-weight: 720; }
    .stat strong, .gate strong { display: block; margin-top: 4px; font-size: 24px; }
    .toolbar { display: grid; grid-template-columns: minmax(220px, 1fr) 180px 180px auto; gap: 10px; align-items: end; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 10px; }
    label { display: block; color: var(--muted); font-size: 12px; font-weight: 740; margin-bottom: 5px; }
    input, select { width: 100%; min-height: 34px; border: 1px solid var(--line); border-radius: 7px; padding: 7px 9px; background: #fff; color: var(--text); font: inherit; }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .button { display: inline-flex; align-items: center; min-height: 32px; padding: 6px 10px; border: 1px solid var(--line); border-radius: 7px; background: #fff; color: #075985; font-weight: 760; text-decoration: none; }
    .layout { display: grid; grid-template-columns: minmax(380px, 0.9fr) minmax(420px, 1.1fr); gap: 12px; align-items: start; }
    .panel-head { display: flex; justify-content: space-between; gap: 12px; padding: 10px 12px; border-bottom: 1px solid var(--line); color: var(--muted); font-weight: 780; }
    .list { max-height: 72vh; overflow: auto; }
    .row { padding: 10px 12px; border-bottom: 1px solid var(--line); cursor: pointer; }
    .row.active { background: var(--soft); }
    .row-title { display: flex; justify-content: space-between; gap: 12px; font-weight: 820; }
    .meta { margin-top: 4px; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
    .badge { display: inline-flex; align-items: center; min-height: 22px; padding: 2px 7px; border-radius: 999px; border: 1px solid var(--line); background: #fff; font-size: 12px; font-weight: 760; margin: 0 5px 5px 0; }
    .badge.high { color: var(--danger); border-color: rgba(190, 18, 60, 0.28); background: #fff1f2; }
    .badge.medium { color: var(--warn); border-color: rgba(161, 98, 7, 0.32); background: #fffbeb; }
    .badge.low { color: var(--accent); border-color: rgba(15, 118, 110, 0.28); background: #ecfdf5; }
    .detail { padding: 12px; }
    .detail h2 { margin: 0 0 8px; font-size: 22px; }
    .kv { display: grid; grid-template-columns: 150px 1fr; gap: 8px 10px; margin-top: 10px; }
    .k { color: var(--muted); font-weight: 760; }
    .v { overflow-wrap: anywhere; }
    .sample { border: 1px solid var(--line); border-radius: 8px; padding: 9px; background: #fbfcfb; margin-top: 8px; }
    .empty { padding: 20px; color: var(--muted); }
    @media (max-width: 980px) {
      .stats, .gates { grid-template-columns: repeat(2, minmax(130px, 1fr)); }
      .toolbar, .layout { grid-template-columns: 1fr; }
      .list { max-height: none; }
    }
    @media (max-width: 560px) {
      header, .wrap { padding-left: 12px; padding-right: 12px; }
      .stats, .gates { grid-template-columns: 1fr; }
      .kv { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Risk Gated Fast Lane Preview</h1>
    <div class="sub" id="scope"></div>
  </header>
  <div class="wrap">
    <section class="stats">
      <div class="stat"><span>Total</span><strong id="totalCount">0</strong></div>
      <div class="stat"><span>Low</span><strong id="lowCount">0</strong></div>
      <div class="stat"><span>Medium</span><strong id="mediumCount">0</strong></div>
      <div class="stat"><span>High</span><strong id="highCount">0</strong></div>
    </section>
    <section class="gates" id="gates"></section>
    <section class="toolbar">
      <div>
        <label for="search">搜索</label>
        <input id="search" type="search" placeholder="review_id / ticker / canonical / risk flag">
      </div>
      <div>
        <label for="riskFilter">风险</label>
        <select id="riskFilter">
          <option value="">全部</option>
          <option value="low">low</option>
          <option value="medium">medium</option>
          <option value="high">high</option>
        </select>
      </div>
      <div>
        <label for="recFilter">建议</label>
        <select id="recFilter"></select>
      </div>
      <div class="actions">
        <a class="button" href="low_risk_decisions_preview.csv" download>low_decisions</a>
        <a class="button" href="medium_risk_spot_check_decisions.csv" download>medium_decisions</a>
        <a class="button" href="high_risk_review_first_decisions.csv" download>high_decisions</a>
        <a class="button" href="risk_gate_plan.csv" download>gate_plan</a>
      </div>
    </section>
    <section class="layout">
      <div class="panel">
        <div class="panel-head"><span>Decisions</span><span id="listScope"></span></div>
        <div class="list" id="rows"></div>
      </div>
      <div class="panel">
        <div class="panel-head"><span>详情</span><span id="detailScope"></span></div>
        <div class="detail" id="detail"></div>
      </div>
    </section>
  </div>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const PAYLOAD = JSON.parse(document.getElementById("payload").textContent);
    const READINESS = PAYLOAD.readiness;
    const GATES = PAYLOAD.gates;
    const ROWS = PAYLOAD.rows;
    const state = { query: "", risk: "", rec: "", selected: "" };
    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    function esc(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      })[char]);
    }
    function unique(field) {
      return [...new Set(ROWS.map((row) => row[field]).filter(Boolean))].sort();
    }
    function filteredRows() {
      const query = state.query.toLowerCase();
      return ROWS.filter((row) => {
        if (state.risk && row.risk_level !== state.risk) return false;
        if (state.rec && row.review_recommendation !== state.rec) return false;
        const haystack = [
          row.review_id, row.candidate_key, row.canonical_value, row.risk_level,
          row.risk_flags, row.review_recommendation, row.aliases, row.sample_topics,
          row.sample_paths
        ].join(" ").toLowerCase();
        return !query || haystack.includes(query);
      });
    }
    function renderStats(rows) {
      $("scope").textContent = `${READINESS.status} · low import ${READINESS.low_import_status} · low P2 ${READINESS.low_p2_status}`;
      $("totalCount").textContent = fmt(READINESS.decision_rows);
      $("lowCount").textContent = fmt(READINESS.low_risk_rows);
      $("mediumCount").textContent = fmt(READINESS.medium_risk_rows);
      $("highCount").textContent = fmt(READINESS.high_risk_rows);
      $("listScope").textContent = `${fmt(rows.length)} / ${fmt(ROWS.length)}`;
    }
    function renderGates() {
      $("gates").innerHTML = GATES.map((gate) => `
        <div class="gate">
          <span>${esc(gate.gate_id)}</span>
          <strong>${fmt(gate.rows)}</strong>
          <div class="meta">${esc(gate.next_step)}</div>
          ${gate.risk_level === "low" ? `<div class="meta">import ${esc(gate.import_status)} · P2 ${esc(gate.p2_status)}</div>` : ""}
        </div>
      `).join("");
    }
    function renderFilters() {
      $("recFilter").innerHTML = `<option value="">全部</option>` + unique("review_recommendation").map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
    }
    function renderRows(rows) {
      if (!rows.length) {
        $("rows").innerHTML = `<div class="empty">没有匹配项</div>`;
        return;
      }
      $("rows").innerHTML = rows.map((row) => {
        const active = row.review_id === state.selected ? " active" : "";
        return `
          <div class="row${active}" data-review-id="${esc(row.review_id)}">
            <div class="row-title"><strong>${esc(row.candidate_key)} -> ${esc(row.canonical_value)}</strong><span>${esc(row.impact_count)}</span></div>
            <div class="meta"><span class="badge ${esc(row.risk_level)}">${esc(row.risk_level)}</span>${esc(row.review_id)} · ${esc(row.review_recommendation)}</div>
            <div class="meta">${esc(row.risk_flags || "none")}</div>
          </div>
        `;
      }).join("");
      document.querySelectorAll("[data-review-id]").forEach((node) => {
        node.addEventListener("click", () => {
          state.selected = node.dataset.reviewId;
          render();
        });
      });
    }
    function renderDetail(row) {
      if (!row) {
        $("detailScope").textContent = "";
        $("detail").innerHTML = `<div class="empty">选择一行</div>`;
        return;
      }
      $("detailScope").textContent = `${row.review_id} · impact ${fmt(row.impact_count)}`;
      $("detail").innerHTML = `
        <h2>${esc(row.candidate_key)} -> ${esc(row.canonical_value)}</h2>
        <div><span class="badge ${esc(row.risk_level)}">${esc(row.risk_level)}</span><span class="badge">${esc(row.review_recommendation)}</span><span class="badge">${esc(row.candidate_set)}</span></div>
        <div class="kv">
          <div class="k">risk_score</div><div class="v">${esc(row.risk_score)}</div>
          <div class="k">risk_flags</div><div class="v">${esc(row.risk_flags || "-")}</div>
          <div class="k">approved_action</div><div class="v">${esc(row.approved_action)}</div>
          <div class="k">confidence</div><div class="v">${esc(row.confidence)}</div>
          <div class="k">aliases</div><div class="v">${esc(row.aliases || "-")}</div>
          <div class="k">industries</div><div class="v">${esc(row.industries || "-")}</div>
        </div>
        <div class="sample"><strong>samples</strong><div class="meta">${esc(row.sample_topics || "-")}</div><div class="meta">${esc(row.sample_paths || "")}</div></div>
      `;
    }
    function render() {
      const rows = filteredRows();
      if (!state.selected || !rows.some((row) => row.review_id === state.selected)) {
        state.selected = rows[0]?.review_id || "";
      }
      renderStats(rows);
      renderRows(rows);
      renderDetail(ROWS.find((row) => row.review_id === state.selected));
    }
    function init() {
      renderGates();
      renderFilters();
      $("search").addEventListener("input", (event) => { state.query = event.target.value.trim(); render(); });
      $("riskFilter").addEventListener("change", (event) => { state.risk = event.target.value; render(); });
      $("recFilter").addEventListener("change", (event) => { state.rec = event.target.value; render(); });
      render();
    }
    init();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
