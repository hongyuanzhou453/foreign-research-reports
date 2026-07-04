#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a preview package for approving all current fast-lane review candidates.

This is a derived-artifact workflow. It converts output/review_evidence/
review_fast_lane.csv into a proposed decisions CSV with review_status=approved,
then runs the same import-plan and P2-action planning logic used by the formal
workflow. It does not update the review queue, classification rules, formal
JSONL metadata, PDFs, or the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime
from pathlib import Path

import import_review_decisions as review_import
import plan_p2_rule_updates as p2_plan


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
RULE_QUEUE = OUTPUT_DIR / "rule_candidates" / "rule_candidate_review_queue.csv"
FAST_LANE_CSV = OUTPUT_DIR / "review_evidence" / "review_fast_lane.csv"
PREVIEW_DIR = OUTPUT_DIR / "fast_lane_approval_preview"

DECISIONS_FILENAME = "fast_lane_approved_decisions_preview.csv"
READINESS_FILENAME = "fast_lane_approval_readiness.json"
INDEX_FILENAME = "fast_lane_approval_index.csv"
REPORT_FILENAME = "fast_lane_approval_preview.md"
HTML_FILENAME = "fast_lane_approval_review.html"
IMPORT_DIRNAME = "import_plan"
P2_DIRNAME = "p2_actions"

DECISION_FIELDS = [
    "review_id",
    "review_status",
    "decision",
    "approved_action",
    "canonical_value",
    "target_industry_l1",
    "target_industry_l2",
    "review_notes",
    "reviewer",
    "reviewed_at",
    "candidate_set",
    "candidate_key",
    "confidence",
    "impact_count",
    "fast_lane_rank",
    "suggestion_basis",
    "risk_flags",
    "evidence_count",
    "years",
    "brokers",
    "industries",
    "aliases",
    "review_question",
    "review_hint",
    "sample_topics",
    "sample_paths",
    "source_file",
    "p2_source",
]

INDEX_FIELDS = ["priority", "file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build fast-lane approval preview artifacts.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned artifacts without writing files.")
    parser.add_argument("--fast-lane", type=Path, default=FAST_LANE_CSV, help="Fast-lane CSV to consume.")
    parser.add_argument("--queue", type=Path, default=RULE_QUEUE, help="Review queue CSV for samples/context.")
    parser.add_argument("--output-dir", type=Path, default=PREVIEW_DIR, help="Preview output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    fast_lane_path = resolve_workspace_path(args.fast_lane)
    queue_path = resolve_workspace_path(args.queue)
    output_dir = resolve_workspace_path(args.output_dir)
    decisions_path = output_dir / DECISIONS_FILENAME
    import_dir = output_dir / IMPORT_DIRNAME
    p2_dir = output_dir / P2_DIRNAME

    fast_lane_rows = read_csv(fast_lane_path)
    queue_rows = read_csv(queue_path)
    decision_rows = build_decision_rows(fast_lane_rows, queue_rows)

    import_result = review_import.build_import_plan(
        queue_rows,
        decision_rows,
        queue_path,
        decisions_path,
        import_dir,
    )
    p2_actions = p2_plan.build_actions(decision_rows)
    p2_readiness = p2_plan.build_readiness(
        p2_dir,
        decisions_path,
        decision_rows,
        read_csv(OUTPUT_DIR / "rule_candidates" / "rule_review_summary.csv"),
        p2_actions,
    )
    p2_index = p2_plan.build_index(p2_dir, p2_actions, p2_readiness)
    readiness = build_readiness(
        output_dir,
        fast_lane_path,
        queue_path,
        decisions_path,
        import_result["readiness"],
        p2_readiness,
        fast_lane_rows,
        decision_rows,
    )
    index_rows = build_index(readiness, import_result["readiness"], p2_readiness, p2_actions)

    if args.dry_run:
        print("dry-run: no files written")
        print(f"fast_lane: {fast_lane_path}")
        print(f"queue: {queue_path}")
        print(f"output_dir: {output_dir}")
        print(
            "preview="
            f"status={readiness['status']} "
            f"decisions={readiness['decision_rows']:,} "
            f"import_ready={readiness['import_ready_rows']:,} "
            f"issues={readiness['validation_issue_rows']:,} "
            f"p2_actions={readiness['p2_action_rows']:,}"
        )
        for row in decision_rows[:5]:
            print(f"  - {row['review_id']} {row['candidate_set']} {row['candidate_key']} -> approved")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    import_dir.mkdir(parents=True, exist_ok=True)
    p2_dir.mkdir(parents=True, exist_ok=True)
    write_csv(decisions_path, decision_rows, DECISION_FIELDS)
    review_import.write_plan_artifacts(import_dir, import_result)
    p2_plan.write_csv(p2_dir / p2_plan.ACTIONS_FILENAME, p2_actions, p2_plan.action_fields())
    p2_plan.write_csv(p2_dir / p2_plan.INDEX_FILENAME, p2_index, ["file", "rows", "description"])
    p2_plan.write_json(p2_dir / p2_plan.READINESS_FILENAME, p2_readiness)
    p2_plan.write_markdown(p2_dir / p2_plan.PLAN_MARKDOWN_FILENAME, p2_readiness, p2_actions, p2_index)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_markdown(output_dir / REPORT_FILENAME, readiness, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, decision_rows, import_result["plan_rows"], p2_actions)

    print(f"wrote {output_dir}")
    print(
        "preview="
        f"status={readiness['status']} "
        f"decisions={readiness['decision_rows']:,} "
        f"import_ready={readiness['import_ready_rows']:,} "
        f"issues={readiness['validation_issue_rows']:,} "
        f"p2_actions={readiness['p2_action_rows']:,}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_decision_rows(fast_lane_rows: list[dict], queue_rows: list[dict]) -> list[dict]:
    queue_by_id = {row.get("review_id", ""): row for row in queue_rows if row.get("review_id")}
    rows = []
    for fast_lane in fast_lane_rows:
        review_id = clean(fast_lane.get("review_id"))
        queue = queue_by_id.get(review_id, {})
        row = {
            **queue,
            **fast_lane,
            "review_id": review_id,
            "review_status": "approved",
            "decision": "approve_fast_lane_preview",
            "review_notes": append_note(
                fast_lane.get("review_notes") or queue.get("review_notes"),
                "fast lane approval preview; inspect samples before apply",
            ),
            "reviewer": clean(fast_lane.get("reviewer")),
            "reviewed_at": clean(fast_lane.get("reviewed_at")),
            "p2_source": "fast_lane_approval_preview",
        }
        rows.append({field: clean(row.get(field)) for field in DECISION_FIELDS})
    rows.sort(key=lambda row: (to_int(row.get("fast_lane_rank")) or 999_999, row.get("review_id", "")))
    return rows


def append_note(existing: object, note: str) -> str:
    text = clean(existing)
    if note in text:
        return text
    return "; ".join(part for part in [text, note] if part)


def build_readiness(
    output_dir: Path,
    fast_lane_path: Path,
    queue_path: Path,
    decisions_path: Path,
    import_readiness: dict,
    p2_readiness: dict,
    fast_lane_rows: list[dict],
    decision_rows: list[dict],
) -> dict:
    import_ready = bool(import_readiness.get("apply_ready"))
    p2_ready = bool(p2_readiness.get("ready"))
    issue_rows = int(import_readiness.get("validation_issue_rows") or 0)
    if not decision_rows:
        status = "missing_fast_lane"
        ready = False
        reason = "没有 fast lane rows 可生成批准预览。"
    elif issue_rows:
        status = "needs_review"
        ready = False
        reason = "导入 dry-run 存在 validation issues；先查看 import_plan/validation_issues.csv。"
    elif not import_ready or not p2_ready:
        status = "blocked"
        ready = False
        reason = "预览 decisions 尚未同时通过导入 dry-run 与 P2 action planning。"
    else:
        status = "ready_to_apply_preview"
        ready = True
        reason = "fast lane 批量批准预览已通过导入 dry-run 和 P2 actions 预览；仍需人工确认后再 apply。"

    relative_output_dir = rel_to_output(output_dir)
    import_dir = f"{relative_output_dir}/{IMPORT_DIRNAME}"
    p2_dir = f"{relative_output_dir}/{P2_DIRNAME}"
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "ready": ready,
        "reason": reason,
        "fast_lane_rows": len(fast_lane_rows),
        "decision_rows": len(decision_rows),
        "unique_review_ids": len({row.get("review_id") for row in decision_rows if row.get("review_id")}),
        "approved_decision_rows": sum(1 for row in decision_rows if row.get("review_status") == "approved"),
        "import_status": clean(import_readiness.get("status")),
        "import_apply_ready": import_ready,
        "import_changed_rows": int(import_readiness.get("changed_rows") or 0),
        "import_ready_rows": int(import_readiness.get("ready_rows") or 0),
        "validation_issue_rows": issue_rows,
        "p2_status": clean(p2_readiness.get("status")),
        "p2_ready": p2_ready,
        "p2_action_rows": int(p2_readiness.get("action_rows") or 0),
        "p2_ready_actions": int(p2_readiness.get("ready_actions") or 0),
        "p2_actions_needing_details": int(p2_readiness.get("actions_needing_details") or 0),
        "fast_lane_file": rel_or_abs(fast_lane_path),
        "queue_file": rel_or_abs(queue_path),
        "decisions_file": f"{relative_output_dir}/{DECISIONS_FILENAME}",
        "review_html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "import_readiness_file": f"{import_dir}/{review_import.READINESS_FILENAME}",
        "import_plan_file": f"{import_dir}/{review_import.PLAN_FILENAME}",
        "import_validation_issues_file": f"{import_dir}/{review_import.VALIDATION_FILENAME}",
        "import_report_file": f"{import_dir}/{review_import.REPORT_FILENAME}",
        "p2_readiness_file": f"{p2_dir}/{p2_plan.READINESS_FILENAME}",
        "p2_actions_file": f"{p2_dir}/{p2_plan.ACTIONS_FILENAME}",
        "p2_plan_file": f"{p2_dir}/{p2_plan.PLAN_MARKDOWN_FILENAME}",
        "p2_index_file": f"{p2_dir}/{p2_plan.INDEX_FILENAME}",
        "apply_command": f"python3 import_review_decisions.py --decisions {relative_output_dir}/{DECISIONS_FILENAME} --write-plan",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "config.py",
            "classify_reports.py",
            "output/rule_candidates/rule_candidate_review_queue.csv",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def build_index(readiness: dict, import_readiness: dict, p2_readiness: dict, p2_actions: list[dict]) -> list[dict]:
    return [
        {
            "priority": 1,
            "file": DECISIONS_FILENAME,
            "rows": readiness["decision_rows"],
            "description": "Proposed fast-lane decisions CSV with review_status=approved; preview only.",
        },
        {
            "priority": 2,
            "file": HTML_FILENAME,
            "rows": 1,
            "description": "Static review page combining proposed decisions, import dry-run, P2 actions, and evidence snippets.",
        },
        {
            "priority": 3,
            "file": REPORT_FILENAME,
            "rows": 1,
            "description": "Human-readable status, constraints, and next commands.",
        },
        {
            "priority": 4,
            "file": READINESS_FILENAME,
            "rows": 1,
            "description": "Machine-readable fast-lane approval preview readiness.",
        },
        {
            "priority": 5,
            "file": f"{IMPORT_DIRNAME}/{review_import.PLAN_FILENAME}",
            "rows": int(import_readiness.get("queue_rows") or 0),
            "description": "Dry-run merge plan for importing the preview decisions into the derived review queue.",
        },
        {
            "priority": 6,
            "file": f"{IMPORT_DIRNAME}/{review_import.VALIDATION_FILENAME}",
            "rows": int(import_readiness.get("validation_issue_rows") or 0),
            "description": "Validation issues from import dry-run.",
        },
        {
            "priority": 7,
            "file": f"{P2_DIRNAME}/{p2_plan.ACTIONS_FILENAME}",
            "rows": len(p2_actions),
            "description": "P2 manual rule-edit actions that would follow if this preview is applied.",
        },
        {
            "priority": 8,
            "file": f"{P2_DIRNAME}/{p2_plan.PLAN_MARKDOWN_FILENAME}",
            "rows": 1,
            "description": "Human-readable P2 action preview.",
        },
        {
            "priority": 9,
            "file": INDEX_FILENAME,
            "rows": 9,
            "description": "Index for fast-lane approval preview artifacts.",
        },
    ]


def write_markdown(path: Path, readiness: dict, index_rows: list[dict]) -> None:
    lines = [
        "# Fast Lane Approval Preview",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- ready: {readiness['ready']}",
        f"- reason: {readiness['reason']}",
        f"- decisions: {readiness['decision_rows']:,}",
        f"- import ready rows: {readiness['import_ready_rows']:,}",
        f"- validation issues: {readiness['validation_issue_rows']:,}",
        f"- P2 actions: {readiness['p2_action_rows']:,}",
        "",
        "## Guardrails",
        "",
        "- This package is a preview; it does not approve or apply anything by itself.",
        "- It does not edit PDFs, formal JSONL, classification rules, or the RAG database.",
        "- Applying the decisions updates only the derived review queue after writing a backup.",
        "- Inspect samples and the import plan before running any apply command.",
        "",
        "## Files",
        "",
        "| Priority | File | Rows | Description |",
        "|---:|---|---:|---|",
    ]
    for row in index_rows:
        lines.append(f"| {row['priority']} | `{row['file']}` | {row['rows']} | {row['description']} |")
    lines.extend(
        [
            "",
            "## Next Commands",
            "",
            "```bash",
            f"python3 import_review_decisions.py --decisions {readiness['decisions_file']}",
            f"python3 import_review_decisions.py --decisions {readiness['decisions_file']} --write-plan",
            f"python3 import_review_decisions.py --decisions {readiness['decisions_file']} --apply",
            "python3 build_rule_candidates.py",
            "python3 plan_p2_rule_updates.py",
            "python3 refresh_research_library.py --write",
            "```",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, decision_rows: list[dict], plan_rows: list[dict], p2_actions: list[dict]) -> None:
    rows = html_rows(decision_rows, plan_rows, p2_actions)
    html = (
        HTML_TEMPLATE.replace("__READINESS__", json.dumps(readiness, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
        .replace("__ROWS__", json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    )
    path.write_text(html, encoding="utf-8")


def html_rows(decision_rows: list[dict], plan_rows: list[dict], p2_actions: list[dict]) -> list[dict]:
    plan_by_id = {row.get("review_id", ""): row for row in plan_rows if row.get("review_id")}
    action_by_id = {row.get("review_id", ""): row for row in p2_actions if row.get("review_id")}
    rows = []
    for row in decision_rows:
        review_id = row.get("review_id", "")
        plan = plan_by_id.get(review_id, {})
        action = action_by_id.get(review_id, {})
        rows.append(
            {
                "review_id": review_id,
                "rank": row.get("fast_lane_rank", ""),
                "candidate_set": row.get("candidate_set", ""),
                "candidate_key": row.get("candidate_key", ""),
                "impact_count": row.get("impact_count", ""),
                "approved_action": row.get("approved_action", ""),
                "canonical_value": row.get("canonical_value", ""),
                "confidence": row.get("confidence", ""),
                "review_status": row.get("review_status", ""),
                "plan_status": plan.get("plan_status", ""),
                "new_review_status": plan.get("new_review_status", ""),
                "missing_required": plan.get("missing_required", ""),
                "p2_status": action.get("status", ""),
                "target_file": action.get("target_file", ""),
                "target_symbol": action.get("target_symbol", ""),
                "review_notes": row.get("review_notes", ""),
                "suggestion_basis": row.get("suggestion_basis", ""),
                "risk_flags": row.get("risk_flags", ""),
                "evidence_count": row.get("evidence_count", ""),
                "years": row.get("years", ""),
                "brokers": row.get("brokers", ""),
                "industries": row.get("industries", ""),
                "aliases": row.get("aliases", ""),
                "review_question": row.get("review_question", ""),
                "review_hint": row.get("review_hint", ""),
                "sample_topics": row.get("sample_topics", ""),
                "sample_paths": row.get("sample_paths", ""),
            }
        )
    return rows


def rel_to_output(path: Path) -> str:
    path = path.resolve()
    return path.relative_to(OUTPUT_DIR).as_posix() if path.is_relative_to(OUTPUT_DIR) else str(path)


def rel_or_abs(path: Path) -> str:
    path = path.resolve()
    return path.relative_to(OUTPUT_DIR).as_posix() if path.is_relative_to(OUTPUT_DIR) else str(path)


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>Fast Lane Approval Review</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f7f8fa;
      --panel: #ffffff;
      --line: #d9dee7;
      --text: #17202a;
      --muted: #667085;
      --accent: #175cd3;
      --ok: #067647;
      --warn: #b54708;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    header {
      padding: 18px 22px 14px;
      background: var(--panel);
      border-bottom: 1px solid var(--line);
      position: sticky;
      top: 0;
      z-index: 4;
    }
    h1 { margin: 0 0 4px; font-size: 20px; letter-spacing: 0; }
    .sub { color: var(--muted); }
    .wrap { padding: 16px 22px 24px; }
    .stats {
      display: grid;
      grid-template-columns: repeat(5, minmax(130px, 1fr));
      gap: 10px;
      margin-bottom: 12px;
    }
    .stat {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px 12px;
      min-width: 0;
    }
    .stat span { color: var(--muted); display: block; font-size: 12px; }
    .stat strong { display: block; font-size: 22px; margin-top: 4px; }
    .toolbar {
      display: grid;
      grid-template-columns: minmax(220px, 2fr) minmax(150px, 1fr) minmax(150px, 1fr) minmax(150px, 1fr);
      gap: 10px;
      align-items: end;
      margin-bottom: 12px;
    }
    label { display: block; color: var(--muted); font-size: 12px; margin-bottom: 4px; }
    input, select {
      width: 100%;
      height: 36px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #fff;
      color: var(--text);
      padding: 0 10px;
      font: inherit;
    }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
    a.button {
      display: inline-flex;
      align-items: center;
      height: 32px;
      padding: 0 10px;
      border-radius: 6px;
      border: 1px solid var(--line);
      background: #fff;
      color: var(--accent);
      text-decoration: none;
      white-space: nowrap;
    }
    .layout {
      display: grid;
      grid-template-columns: minmax(0, 1.15fr) minmax(360px, .85fr);
      gap: 12px;
      align-items: start;
    }
    .panel {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      overflow: hidden;
      min-width: 0;
    }
    .panel-head {
      display: flex;
      justify-content: space-between;
      gap: 10px;
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
      color: var(--muted);
    }
    table { width: 100%; border-collapse: collapse; table-layout: fixed; }
    th, td {
      padding: 9px 10px;
      border-bottom: 1px solid var(--line);
      vertical-align: top;
      text-align: left;
      overflow-wrap: anywhere;
    }
    th { color: var(--muted); font-size: 12px; font-weight: 600; background: #fbfcfe; }
    tr { cursor: pointer; }
    tr.active td { background: #eef4ff; }
    .badge {
      display: inline-block;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 2px 7px;
      font-size: 12px;
      color: var(--muted);
      margin: 0 4px 4px 0;
      white-space: nowrap;
    }
    .badge.ok { border-color: #abefc6; color: var(--ok); background: #ecfdf3; }
    .badge.warn { border-color: #fedf89; color: var(--warn); background: #fffaeb; }
    .detail { padding: 12px; }
    .detail h2 { margin: 0 0 8px; font-size: 18px; }
    .kv {
      display: grid;
      grid-template-columns: 130px minmax(0, 1fr);
      gap: 6px 10px;
      border-top: 1px solid var(--line);
      padding-top: 10px;
      margin-top: 10px;
    }
    .k { color: var(--muted); }
    .v { overflow-wrap: anywhere; }
    .samples { margin-top: 10px; }
    .sample {
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 8px;
      margin-bottom: 8px;
      background: #fbfcfe;
    }
    .empty { padding: 18px; color: var(--muted); }
    @media (max-width: 980px) {
      .stats { grid-template-columns: repeat(2, minmax(130px, 1fr)); }
      .toolbar { grid-template-columns: 1fr 1fr; }
      .layout { grid-template-columns: 1fr; }
    }
    @media (max-width: 560px) {
      header, .wrap { padding-left: 12px; padding-right: 12px; }
      .stats, .toolbar { grid-template-columns: 1fr; }
      th:nth-child(3), td:nth-child(3), th:nth-child(5), td:nth-child(5), th:nth-child(6), td:nth-child(6) { display: none; }
      th:nth-child(1), td:nth-child(1) { width: 46px !important; }
      th:nth-child(2), td:nth-child(2) { width: 88px !important; }
      th, td { padding: 8px 6px; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Fast Lane Approval Review</h1>
    <div class="sub" id="scope"></div>
  </header>
  <div class="wrap">
    <section class="stats">
      <div class="stat"><span>Decisions</span><strong id="decisionCount">0</strong></div>
      <div class="stat"><span>Import Ready</span><strong id="importReadyCount">0</strong></div>
      <div class="stat"><span>Issues</span><strong id="issueCount">0</strong></div>
      <div class="stat"><span>P2 Actions</span><strong id="p2ActionCount">0</strong></div>
      <div class="stat"><span>Visible</span><strong id="visibleCount">0</strong></div>
    </section>
    <section class="toolbar">
      <div>
        <label for="search">搜索</label>
        <input id="search" type="search" placeholder="review_id / ticker / canonical / sample">
      </div>
      <div>
        <label for="setFilter">候选类型</label>
        <select id="setFilter"></select>
      </div>
      <div>
        <label for="actionFilter">动作</label>
        <select id="actionFilter"></select>
      </div>
      <div>
        <label for="statusFilter">状态</label>
        <select id="statusFilter">
          <option value="">全部</option>
          <option value="ready">ready</option>
          <option value="needs_attention">needs attention</option>
        </select>
      </div>
    </section>
    <section class="actions">
      <a class="button" href="fast_lane_approved_decisions_preview.csv" download>decisions_csv</a>
      <a class="button" href="import_plan/merge_plan.csv" download>import_plan</a>
      <a class="button" href="import_plan/validation_issues.csv" download>validation_issues</a>
      <a class="button" href="p2_actions/approved_rule_actions.csv" download>p2_actions</a>
      <a class="button" href="p2_actions/p2_rule_plan.md" target="_blank" rel="noreferrer">p2_plan</a>
      <a class="button" href="fast_lane_approval_readiness.json" target="_blank" rel="noreferrer">readiness_json</a>
    </section>
    <section class="layout">
      <div class="panel">
        <div class="panel-head"><span>候选</span><span id="listScope"></span></div>
        <div style="overflow:auto; max-height: 70vh;">
          <table>
            <thead>
              <tr>
                <th style="width:72px;">Rank</th>
                <th style="width:112px;">Review</th>
                <th style="width:135px;">Type</th>
                <th>Candidate</th>
                <th>Canonical</th>
                <th style="width:120px;">Status</th>
              </tr>
            </thead>
            <tbody id="rows"></tbody>
          </table>
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><span>详情</span><span id="detailScope"></span></div>
        <div class="detail" id="detail"></div>
      </div>
    </section>
  </div>
  <script id="readiness-data" type="application/json">__READINESS__</script>
  <script id="row-data" type="application/json">__ROWS__</script>
  <script>
    const READINESS = JSON.parse(document.getElementById("readiness-data").textContent);
    const ROWS = JSON.parse(document.getElementById("row-data").textContent);
    const state = { query: "", set: "", action: "", status: "", selected: "" };
    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    function esc(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      })[char]);
    }
    function splitMulti(value) {
      return String(value || "").split(/\\s+\\|\\s+|\\n+/).map((item) => item.trim()).filter(Boolean);
    }
    function uniqueValues(field) {
      return [...new Set(ROWS.map((row) => row[field]).filter(Boolean))].sort();
    }
    function readyRow(row) {
      return row.plan_status === "ready" && row.p2_status === "ready_for_manual_edit" && !row.missing_required;
    }
    function filteredRows() {
      const query = state.query.toLowerCase();
      return ROWS.filter((row) => {
        if (state.set && row.candidate_set !== state.set) return false;
        if (state.action && row.approved_action !== state.action) return false;
        if (state.status === "ready" && !readyRow(row)) return false;
        if (state.status === "needs_attention" && readyRow(row)) return false;
        const haystack = [
          row.review_id, row.candidate_set, row.candidate_key, row.approved_action,
          row.canonical_value, row.aliases, row.industries, row.sample_topics,
          row.sample_paths, row.target_symbol
        ].join(" ").toLowerCase();
        return !query || haystack.includes(query);
      });
    }
    function renderFilters() {
      $("setFilter").innerHTML = `<option value="">全部</option>` + uniqueValues("candidate_set").map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
      $("actionFilter").innerHTML = `<option value="">全部</option>` + uniqueValues("approved_action").map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
    }
    function renderStats(rows) {
      $("scope").textContent = `${READINESS.status || ""} · ${READINESS.reason || ""}`;
      $("decisionCount").textContent = fmt(READINESS.decision_rows);
      $("importReadyCount").textContent = fmt(READINESS.import_ready_rows);
      $("issueCount").textContent = fmt(READINESS.validation_issue_rows);
      $("p2ActionCount").textContent = fmt(READINESS.p2_action_rows);
      $("visibleCount").textContent = fmt(rows.length);
      $("listScope").textContent = `${fmt(rows.length)} / ${fmt(ROWS.length)}`;
    }
    function renderRows(rows) {
      if (!rows.length) {
        $("rows").innerHTML = `<tr><td colspan="6"><div class="empty">没有匹配项</div></td></tr>`;
        return;
      }
      $("rows").innerHTML = rows.map((row) => {
        const cls = row.review_id === state.selected ? " class='active'" : "";
        const status = readyRow(row) ? `<span class="badge ok">ready</span>` : `<span class="badge warn">check</span>`;
        return `
          <tr${cls} data-review-id="${esc(row.review_id)}">
            <td>${esc(row.rank)}</td>
            <td>${esc(row.review_id)}</td>
            <td>${esc(row.candidate_set)}</td>
            <td><strong>${esc(row.candidate_key)}</strong><div class="sub">${esc(row.approved_action)}</div></td>
            <td>${esc(row.canonical_value)}</td>
            <td>${status}</td>
          </tr>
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
      const samples = splitMulti(row.sample_topics).slice(0, 8);
      const paths = splitMulti(row.sample_paths);
      $("detail").innerHTML = `
        <h2>${esc(row.candidate_key)}</h2>
        <div>
          <span class="badge ok">${esc(row.review_status)}</span>
          <span class="badge">${esc(row.candidate_set)}</span>
          <span class="badge">${esc(row.confidence)}</span>
          ${readyRow(row) ? `<span class="badge ok">import + P2 ready</span>` : `<span class="badge warn">needs attention</span>`}
        </div>
        <div class="kv">
          <div class="k">approved_action</div><div class="v">${esc(row.approved_action)}</div>
          <div class="k">canonical_value</div><div class="v">${esc(row.canonical_value || "-")}</div>
          <div class="k">import_plan</div><div class="v">${esc(row.plan_status)} → ${esc(row.new_review_status)}</div>
          <div class="k">p2_target</div><div class="v">${esc(row.target_file)} :: ${esc(row.target_symbol)}</div>
          <div class="k">basis</div><div class="v">${esc(row.suggestion_basis || "-")}</div>
          <div class="k">aliases</div><div class="v">${esc(row.aliases || "-")}</div>
          <div class="k">industries</div><div class="v">${esc(row.industries || "-")}</div>
          <div class="k">brokers</div><div class="v">${esc(row.brokers || "-")}</div>
          <div class="k">notes</div><div class="v">${esc(row.review_notes || "-")}</div>
        </div>
        <div class="samples">
          ${samples.map((sample, index) => `
            <div class="sample">
              <strong>#${index + 1}</strong>
              <div>${esc(sample)}</div>
              <div class="sub">${esc(paths[index] || "")}</div>
            </div>
          `).join("")}
        </div>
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
      renderFilters();
      $("search").addEventListener("input", (event) => { state.query = event.target.value.trim(); render(); });
      $("setFilter").addEventListener("change", (event) => { state.set = event.target.value; render(); });
      $("actionFilter").addEventListener("change", (event) => { state.action = event.target.value; render(); });
      $("statusFilter").addEventListener("change", (event) => { state.status = event.target.value; render(); });
      render();
    }
    init();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
