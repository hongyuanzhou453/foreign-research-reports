#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only manual review worklist.

The worklist consolidates non-low-risk fast-lane reviews and the broader rule
candidate review queue into one static packet. It writes only under
output/manual_review_worklist/ and does not apply review decisions.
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
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "manual_review_worklist"

READINESS_FILENAME = "manual_review_readiness.json"
ACTIONS_FILENAME = "manual_review_actions.csv"
WORKLIST_FILENAME = "manual_review_worklist.csv"
SUMMARY_FILENAME = "manual_review_summary.csv"
INDEX_FILENAME = "manual_review_index.csv"
REPORT_FILENAME = "manual_review.md"
HTML_FILENAME = "manual_review.html"

NEXT_ACTIONS_JSON = OUTPUT_DIR / "next_actions" / "next_actions_readiness.json"
NEXT_ACTIONS_CSV = OUTPUT_DIR / "next_actions" / "next_actions.csv"
NON_LOW_READINESS_JSON = OUTPUT_DIR / "fast_lane_non_low_review" / "non_low_review_readiness.json"
NON_LOW_ALL = OUTPUT_DIR / "fast_lane_non_low_review" / "non_low_review_all.csv"
REVIEW_PACKET_READINESS_JSON = OUTPUT_DIR / "review_packets" / "review_packet_readiness.json"
RULE_REVIEW_QUEUE = OUTPUT_DIR / "rule_candidates" / "rule_candidate_review_queue.csv"
REVIEW_EVIDENCE_READINESS_JSON = OUTPUT_DIR / "review_evidence" / "review_evidence_readiness.json"
REVIEW_EVIDENCE_SUMMARY = OUTPUT_DIR / "review_evidence" / "review_evidence_summary.csv"
REVIEW_PREFILL_HINTS = OUTPUT_DIR / "review_evidence" / "review_prefill_hints.csv"

ACTION_FIELDS = [
    "priority",
    "action_id",
    "lane",
    "status",
    "title",
    "risk_level",
    "impact_count",
    "primary_file",
    "secondary_file",
    "next_step",
]
WORKLIST_FIELDS = [
    "worklist_rank",
    "manual_action_id",
    "worklist_source",
    "review_id",
    "review_status",
    "candidate_set",
    "candidate_key",
    "risk_level",
    "risk_score",
    "review_recommendation",
    "recommended_disposition",
    "confidence",
    "impact_count",
    "evidence_count",
    "sample_missing_count",
    "suggested_action",
    "suggested_approved_action",
    "suggested_canonical_value",
    "risk_flags",
    "years",
    "brokers",
    "industries",
    "sample_topics",
    "sample_paths",
    "source_file",
]
SUMMARY_FIELDS = ["summary_type", "key", "rows", "unique_review_ids", "impact_count", "sample_missing_count"]
INDEX_FIELDS = ["file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only manual review worklist.")
    parser.add_argument("--dry-run", action="store_true", help="Print summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    sources = load_sources()
    actions = build_actions(sources)
    worklist = build_worklist(sources)
    summary = build_summary(worklist)
    readiness = build_readiness(output_dir, sources, actions, worklist, summary)
    index_rows = build_index(actions, worklist, summary)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "manual_review_worklist="
            f"status={readiness['status']} "
            f"actions={readiness['manual_action_rows']} "
            f"worklist={readiness['worklist_rows']} "
            f"unique={readiness['unique_review_ids']} "
            f"fail={readiness['fail_rows']}"
        )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / ACTIONS_FILENAME, actions, ACTION_FIELDS)
    write_csv(output_dir / WORKLIST_FILENAME, worklist, WORKLIST_FIELDS)
    write_csv(output_dir / SUMMARY_FILENAME, summary, SUMMARY_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, actions, worklist, summary, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, actions, worklist, summary)

    print(f"wrote {output_dir}")
    print(
        "manual_review_worklist="
        f"status={readiness['status']} "
        f"actions={readiness['manual_action_rows']} "
        f"worklist={readiness['worklist_rows']} "
        f"unique={readiness['unique_review_ids']} "
        f"fail={readiness['fail_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def load_sources() -> dict[str, Any]:
    return {
        "next_actions": read_json(NEXT_ACTIONS_JSON),
        "next_action_rows": read_csv_rows(NEXT_ACTIONS_CSV),
        "non_low": read_json(NON_LOW_READINESS_JSON),
        "non_low_rows": read_csv_rows(NON_LOW_ALL),
        "review_packets": read_json(REVIEW_PACKET_READINESS_JSON),
        "rule_queue_rows": read_csv_rows(RULE_REVIEW_QUEUE),
        "review_evidence": read_json(REVIEW_EVIDENCE_READINESS_JSON),
        "evidence_rows": read_csv_rows(REVIEW_EVIDENCE_SUMMARY),
        "prefill_rows": read_csv_rows(REVIEW_PREFILL_HINTS),
    }


def build_actions(sources: dict[str, Any]) -> list[dict]:
    rows = [row for row in sources["next_action_rows"] if row.get("status") == "manual_review"]
    rows.sort(key=lambda row: to_int(row.get("priority")))
    return [{field: clean(row.get(field)) for field in ACTION_FIELDS} for row in rows]


def build_worklist(sources: dict[str, Any]) -> list[dict]:
    rows: list[dict] = []
    rank = 1
    for source_row in sorted(sources["non_low_rows"], key=lambda row: to_int(row.get("review_order"))):
        rows.append(non_low_worklist_row(rank, source_row))
        rank += 1

    evidence_by_id = {row.get("review_id"): row for row in sources["evidence_rows"]}
    prefill_ids = {row.get("review_id") for row in sources["prefill_rows"]}
    for source_row in sorted(sources["rule_queue_rows"], key=lambda row: to_int(row.get("source_priority"))):
        evidence = evidence_by_id.get(source_row.get("review_id"), {})
        rows.append(rule_queue_worklist_row(rank, source_row, evidence, source_row.get("review_id") in prefill_ids))
        rank += 1
    return rows


def non_low_worklist_row(rank: int, row: dict) -> dict:
    return {
        "worklist_rank": rank,
        "manual_action_id": "NON_LOW_MANUAL_REVIEW_18",
        "worklist_source": "non_low_fast_lane",
        "review_id": clean(row.get("review_id")),
        "review_status": "pending",
        "candidate_set": clean(row.get("candidate_set")),
        "candidate_key": clean(row.get("candidate_key")),
        "risk_level": clean(row.get("risk_level")),
        "risk_score": clean(row.get("risk_score")),
        "review_recommendation": clean(row.get("review_recommendation")),
        "recommended_disposition": clean(row.get("recommended_disposition")),
        "confidence": clean(row.get("confidence")),
        "impact_count": to_int(row.get("impact_count")),
        "evidence_count": to_int(row.get("evidence_count")),
        "sample_missing_count": to_int(row.get("sample_missing_count")),
        "suggested_action": clean(row.get("review_hint")) or clean(row.get("review_question")),
        "suggested_approved_action": clean(row.get("approved_action")),
        "suggested_canonical_value": clean(row.get("canonical_value")),
        "risk_flags": clean(row.get("risk_flags")),
        "years": "",
        "brokers": clean(row.get("brokers")),
        "industries": clean(row.get("industries")),
        "sample_topics": clean(row.get("sample_topics")),
        "sample_paths": clean(row.get("sample_paths")),
        "source_file": clean(row.get("source_file")),
    }


def rule_queue_worklist_row(rank: int, row: dict, evidence: dict, has_prefill: bool) -> dict:
    return {
        "worklist_rank": rank,
        "manual_action_id": "RULE_REVIEW_QUEUE_200",
        "worklist_source": "rule_candidate_queue",
        "review_id": clean(row.get("review_id")),
        "review_status": clean(row.get("review_status")),
        "candidate_set": clean(row.get("candidate_set")),
        "candidate_key": clean(row.get("candidate_key")),
        "risk_level": "prefill_hint" if has_prefill else clean(evidence.get("confidence")) or clean(row.get("confidence")),
        "risk_score": "",
        "review_recommendation": clean(row.get("review_target")),
        "recommended_disposition": clean(row.get("suggested_action")),
        "confidence": clean(row.get("confidence")) or clean(evidence.get("confidence")),
        "impact_count": to_int(row.get("impact_count")),
        "evidence_count": to_int(evidence.get("evidence_count")),
        "sample_missing_count": to_int(evidence.get("sample_paths_missing")),
        "suggested_action": clean(row.get("suggested_action")),
        "suggested_approved_action": clean(evidence.get("suggested_approved_action")) or clean(row.get("approved_action")),
        "suggested_canonical_value": clean(evidence.get("suggested_canonical_value")) or clean(row.get("canonical_value")),
        "risk_flags": clean(evidence.get("risk_flags")),
        "years": clean(row.get("years")),
        "brokers": clean(row.get("brokers")),
        "industries": clean(row.get("industries")),
        "sample_topics": clean(row.get("sample_topics")),
        "sample_paths": clean(row.get("sample_paths")),
        "source_file": clean(row.get("source_file")),
    }


def build_summary(worklist: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for field in ["manual_action_id", "worklist_source", "candidate_set", "risk_level", "recommended_disposition"]:
        counters: dict[str, list[dict]] = {}
        for row in worklist:
            key = clean(row.get(field)) or "(blank)"
            counters.setdefault(key, []).append(row)
        for key, group in sorted(counters.items(), key=lambda item: (-len(item[1]), item[0])):
            rows.append(summary_row(field, key, group))
    return rows


def summary_row(summary_type: str, key: str, group: list[dict]) -> dict:
    return {
        "summary_type": summary_type,
        "key": key,
        "rows": len(group),
        "unique_review_ids": len({row.get("review_id") for row in group if row.get("review_id")}),
        "impact_count": sum(to_int(row.get("impact_count")) for row in group),
        "sample_missing_count": sum(to_int(row.get("sample_missing_count")) for row in group),
    }


def build_readiness(
    output_dir: Path,
    sources: dict[str, Any],
    actions: list[dict],
    worklist: list[dict],
    summary: list[dict],
) -> dict:
    next_actions = sources["next_actions"]
    non_low = sources["non_low"]
    review_packets = sources["review_packets"]
    evidence = sources["review_evidence"]
    source_counts = Counter(row.get("worklist_source") for row in worklist)
    unique_ids = {row.get("review_id") for row in worklist if row.get("review_id")}
    duplicate_ids = len(worklist) - len(unique_ids)
    fail_rows = 0
    if to_int(next_actions.get("manual_review_rows")) != len(actions):
        fail_rows += 1
    if source_counts.get("non_low_fast_lane", 0) != to_int(non_low.get("review_rows")):
        fail_rows += 1
    if source_counts.get("rule_candidate_queue", 0) != to_int(review_packets.get("queue_rows")):
        fail_rows += 1
    if to_int(non_low.get("guard_fail_rows")) != 0:
        fail_rows += 1
    relative_output_dir = relative_to_output(output_dir)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_manual_review" if fail_rows == 0 else "blocked_by_manual_review_inputs",
        "ready": fail_rows == 0,
        "manual_action_rows": len(actions),
        "worklist_rows": len(worklist),
        "unique_review_ids": len(unique_ids),
        "duplicate_review_id_rows": duplicate_ids,
        "non_low_rows": source_counts.get("non_low_fast_lane", 0),
        "rule_queue_rows": source_counts.get("rule_candidate_queue", 0),
        "high_risk_rows": sum(row.get("risk_level") == "high" for row in worklist),
        "medium_risk_rows": sum(row.get("risk_level") == "medium" for row in worklist),
        "prefill_hint_rows": to_int(evidence.get("prefill_hint_rows")),
        "sample_missing_rows": sum(to_int(row.get("sample_missing_count")) for row in worklist),
        "summary_rows": len(summary),
        "fail_rows": fail_rows,
        "non_low_status": clean(non_low.get("status")),
        "review_packet_status": "ready" if review_packets.get("queue_rows") else "missing",
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "actions_file": f"{relative_output_dir}/{ACTIONS_FILENAME}",
        "worklist_file": f"{relative_output_dir}/{WORKLIST_FILENAME}",
        "summary_file": f"{relative_output_dir}/{SUMMARY_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "config.py",
            "classify_reports.py",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def build_index(actions: list[dict], worklist: list[dict], summary: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable manual review worklist readiness."},
        {"file": ACTIONS_FILENAME, "rows": len(actions), "description": "Manual-review next actions."},
        {"file": WORKLIST_FILENAME, "rows": len(worklist), "description": "Combined manual review worklist."},
        {"file": SUMMARY_FILENAME, "rows": len(summary), "description": "Manual review worklist summary."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable manual review report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static manual review worklist dashboard."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for manual review worklist artifacts."})
    return rows


def write_report(
    path: Path,
    readiness: dict,
    actions: list[dict],
    worklist: list[dict],
    summary: list[dict],
    index_rows: list[dict],
) -> None:
    lines = [
        "# Manual Review Worklist",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- manual_actions: {readiness['manual_action_rows']:,}",
        f"- worklist_rows: {readiness['worklist_rows']:,}",
        f"- unique_review_ids: {readiness['unique_review_ids']:,}",
        f"- duplicate_review_id_rows: {readiness['duplicate_review_id_rows']:,}",
        "",
        "## Actions",
        "",
        "| P | Action | Status | Risk | Impact | File |",
        "|---:|---|---|---|---:|---|",
    ]
    for row in actions:
        lines.append(
            f"| {row['priority']} | `{row['action_id']}` {row['title']} | `{row['status']}` | "
            f"{row['risk_level']} | {to_int(row['impact_count']):,} | `{row['primary_file']}` |"
        )
    lines.extend(["", "## Worklist Preview", "", "| Rank | Source | Review ID | Candidate | Risk | Impact | Suggested |", "|---:|---|---|---|---|---:|---|"])
    for row in worklist[:60]:
        lines.append(
            f"| {row['worklist_rank']} | `{row['worklist_source']}` | `{row['review_id']}` | "
            f"{row['candidate_set']} `{row['candidate_key']}` | {row['risk_level']} | "
            f"{to_int(row['impact_count']):,} | {row['suggested_action']} |"
        )
    lines.extend(["", "## Summary", "", "| Type | Key | Rows | Unique IDs | Impact | Missing Samples |", "|---|---|---:|---:|---:|---:|"])
    for row in summary:
        lines.append(
            f"| `{row['summary_type']}` | {row['key']} | {to_int(row['rows']):,} | "
            f"{to_int(row['unique_review_ids']):,} | {to_int(row['impact_count']):,} | "
            f"{to_int(row['sample_missing_count']):,} |"
        )
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, actions: list[dict], worklist: list[dict], summary: list[dict]) -> None:
    payload_json = json.dumps(
        {"readiness": readiness, "actions": actions, "worklist": worklist, "summary": summary},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Manual Review Worklist</title>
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
    .wide { min-width:1160px; }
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
    <h1>Manual Review Worklist</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <section class="stats" id="stats"></section>
    <section class="panel">
      <div class="panel-head"><h2>Manual Actions</h2><span class="meta" id="actionScope"></span></div>
      <div class="table-wrap"><table id="actions" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Worklist</h2><span class="meta" id="worklistScope"></span></div>
      <div class="table-wrap"><table id="worklist" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Summary</h2><span class="meta" id="summaryScope"></span></div>
      <div class="table-wrap"><table id="summary" class="wide"></table></div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const badgeClass = (status) => status === "ready_for_manual_review" || status === "pending" || status === "prefill_hint" ? "ok" : (status === "high" || status === "blocked_by_manual_review_inputs" ? "fail" : "warn");
    const hrefFor = (path) => path && !path.startsWith("../") && !path.startsWith("/") ? `../${path}` : path;
    const link = (path) => path ? `<a href="${esc(hrefFor(path))}" target="_blank" rel="noreferrer">${esc(path)}</a>` : "";
    document.getElementById("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    document.getElementById("stats").innerHTML = [
      ["Status", r.status],
      ["Worklist", r.worklist_rows],
      ["Unique IDs", r.unique_review_ids],
      ["Non-low", r.non_low_rows],
      ["Rule queue", r.rule_queue_rows],
    ].map(([label,value]) => `<div class="stat"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join("");
    document.getElementById("actionScope").textContent = `${fmt((DATA.actions || []).length)} rows`;
    document.getElementById("actions").innerHTML = `<thead><tr><th>P</th><th>Action</th><th>Status</th><th>Risk</th><th>Impact</th><th>File</th><th>Next</th></tr></thead><tbody>${(DATA.actions || []).map((row) => `<tr><td>${esc(row.priority)}</td><td><code>${esc(row.action_id)}</code><div>${esc(row.title)}</div></td><td><span class="badge ${badgeClass(row.status)}">${esc(row.status)}</span></td><td>${esc(row.risk_level)}</td><td>${fmt(row.impact_count)}</td><td>${link(row.primary_file)}</td><td>${esc(row.next_step)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("worklistScope").textContent = `${fmt((DATA.worklist || []).length)} rows`;
    document.getElementById("worklist").innerHTML = `<thead><tr><th>Rank</th><th>Source</th><th>Review</th><th>Candidate</th><th>Risk</th><th>Impact</th><th>Suggested</th><th>Samples</th></tr></thead><tbody>${(DATA.worklist || []).map((row) => `<tr><td>${esc(row.worklist_rank)}</td><td><code>${esc(row.worklist_source)}</code></td><td><code>${esc(row.review_id)}</code><div>${esc(row.review_status)}</div></td><td>${esc(row.candidate_set)} <code>${esc(row.candidate_key)}</code></td><td><span class="badge ${badgeClass(row.risk_level)}">${esc(row.risk_level)}</span><div>${esc(row.risk_flags)}</div></td><td>${fmt(row.impact_count)}</td><td>${esc(row.suggested_action)}<div><code>${esc(row.suggested_approved_action)}</code> ${esc(row.suggested_canonical_value)}</div></td><td>${esc(row.sample_topics)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("summaryScope").textContent = `${fmt((DATA.summary || []).length)} rows`;
    document.getElementById("summary").innerHTML = `<thead><tr><th>Type</th><th>Key</th><th>Rows</th><th>Unique IDs</th><th>Impact</th><th>Missing Samples</th></tr></thead><tbody>${(DATA.summary || []).map((row) => `<tr><td><code>${esc(row.summary_type)}</code></td><td>${esc(row.key)}</td><td>${fmt(row.rows)}</td><td>${fmt(row.unique_review_ids)}</td><td>${fmt(row.impact_count)}</td><td>${fmt(row.sample_missing_count)}</td></tr>`).join("")}</tbody>`;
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


if __name__ == "__main__":
    main()
