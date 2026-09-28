#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only project status snapshot for the research-library workflow.

The snapshot consolidates health, next actions, confirmation-gated operations,
catalogue/RAG status, manifest, and refresh safety into one local status page.
It writes only under output/project_status/ and does not modify PDFs, catalogue
symlinks, metadata JSONL, or rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from lib.generation import current_generation_id, payload_generation_id
from lib.io_utils import clean, read_csv_rows, read_json, to_int, write_csv, write_json
from lib.paths import DB_PATH, OUTPUT_DIR, relative_to_output, resolve_workspace_path


DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "project_status"

READINESS_FILENAME = "project_status_readiness.json"
SCORECARD_FILENAME = "project_status_scorecard.csv"
ROADMAP_FILENAME = "project_status_roadmap.csv"
CONFIRMATIONS_FILENAME = "project_status_confirmations.csv"
INDEX_FILENAME = "project_status_index.csv"
REPORT_FILENAME = "project_status.md"
HTML_FILENAME = "project_status.html"

HEALTH_JSON = OUTPUT_DIR / "health" / "library_health.json"
NEXT_ACTIONS_JSON = OUTPUT_DIR / "next_actions" / "next_actions_readiness.json"
NEXT_ACTIONS_CSV = OUTPUT_DIR / "next_actions" / "next_actions.csv"
CONFIRMATION_IMPACT_JSON = OUTPUT_DIR / "confirmation_impact" / "confirmation_impact_readiness.json"
REDLINE_ACTIONS_JSON = OUTPUT_DIR / "redline_actions" / "redline_actions_readiness.json"
MANUAL_REVIEW_JSON = OUTPUT_DIR / "manual_review_worklist" / "manual_review_readiness.json"
MANIFEST_JSON = OUTPUT_DIR / "manifest" / "artifact_manifest.json"
REFRESH_JSON = OUTPUT_DIR / "refresh" / "last_refresh.json"
STATIC_JSON = OUTPUT_DIR / "static_view_validation" / "static_view_validation_readiness.json"
CATALOGUE_AUDIT_JSON = OUTPUT_DIR / "catalogue_audit" / "catalogue_audit_readiness.json"
CATALOGUE_SYNC_JSON = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_preflight_readiness.json"
ARCHITECTURE_AUDIT_JSON = OUTPUT_DIR / "architecture_audit" / "architecture_audit_readiness.json"
SCRIPT_CONSOLIDATION_JSON = OUTPUT_DIR / "script_consolidation" / "script_consolidation_readiness.json"
RAG_COVERAGE_JSON = OUTPUT_DIR / "rag_text_coverage" / "rag_text_coverage_readiness.json"
RAG_EXECUTION_JSON = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_packet_readiness.json"
P2_PLAN_JSON = OUTPUT_DIR / "p2_rule_plan" / "p2_readiness.json"
P2_FAST_LANE_JSON = OUTPUT_DIR / "p2_fast_lane_preview" / "p2_readiness.json"
LOW_RISK_APPLY_JSON = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight" / "low_risk_apply_preflight_readiness.json"
NON_LOW_REVIEW_JSON = OUTPUT_DIR / "fast_lane_non_low_review" / "non_low_review_readiness.json"
DIAGNOSTICS_INDEX = OUTPUT_DIR / "diagnostics" / "diagnostics_index.csv"
RULE_REVIEW_SUMMARY = OUTPUT_DIR / "rule_candidates" / "rule_review_summary.csv"

GENERATION_SOURCE_KEYS = (
    "health",
    "next_actions",
    "confirmation_impact",
    "redline_actions",
    "manual_review",
    "manifest",
    "refresh",
    "static",
    "catalogue_audit",
    "catalogue_sync",
    "architecture_audit",
    "script_consolidation",
    "rag_coverage",
    "rag_execution",
    "p2_plan",
    "p2_fast_lane",
    "low_risk_apply",
    "non_low_review",
)

SCORECARD_FIELDS = ["area", "status", "metric", "value", "detail", "primary_file"]
ROADMAP_FIELDS = [
    "priority",
    "action_id",
    "lane",
    "status",
    "title",
    "requires_confirmation",
    "risk_level",
    "impact_count",
    "primary_file",
    "next_step",
]
INDEX_FIELDS = ["file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only project status snapshot.")
    parser.add_argument("--dry-run", action="store_true", help="Print snapshot summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    sources = load_sources()
    scorecard = build_scorecard(sources)
    roadmap = build_roadmap(sources)
    confirmations = [row for row in roadmap if row["requires_confirmation"] == "yes"]
    readiness = build_readiness(output_dir, sources, scorecard, roadmap, confirmations)
    index_rows = build_index(scorecard, roadmap, confirmations)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "project_status="
            f"status={readiness['status']} "
            f"scorecard={readiness['scorecard_rows']} "
            f"roadmap={readiness['roadmap_rows']} "
            f"confirmations={readiness['confirmation_rows']} "
            f"fail={readiness['fail_rows']}"
        )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / SCORECARD_FILENAME, scorecard, SCORECARD_FIELDS)
    write_csv(output_dir / ROADMAP_FILENAME, roadmap, ROADMAP_FIELDS)
    write_csv(output_dir / CONFIRMATIONS_FILENAME, confirmations, ROADMAP_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, scorecard, roadmap, confirmations, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, scorecard, roadmap, confirmations)

    print(f"wrote {output_dir}")
    print(
        "project_status="
        f"status={readiness['status']} "
        f"scorecard={readiness['scorecard_rows']} "
        f"roadmap={readiness['roadmap_rows']} "
        f"confirmations={readiness['confirmation_rows']} "
        f"fail={readiness['fail_rows']}"
    )


def load_sources() -> dict:
    return {
        "health": read_json(HEALTH_JSON),
        "next_actions": read_json(NEXT_ACTIONS_JSON),
        "next_action_rows": read_csv_rows(NEXT_ACTIONS_CSV),
        "confirmation_impact": read_json(CONFIRMATION_IMPACT_JSON),
        "redline_actions": read_json(REDLINE_ACTIONS_JSON),
        "manual_review": read_json(MANUAL_REVIEW_JSON),
        "manifest": read_json(MANIFEST_JSON),
        "refresh": read_json(REFRESH_JSON),
        "static": read_json(STATIC_JSON),
        "catalogue_audit": read_json(CATALOGUE_AUDIT_JSON),
        "catalogue_sync": read_json(CATALOGUE_SYNC_JSON),
        "architecture_audit": read_json(ARCHITECTURE_AUDIT_JSON),
        "script_consolidation": read_json(SCRIPT_CONSOLIDATION_JSON),
        "rag_coverage": read_json(RAG_COVERAGE_JSON),
        "rag_execution": read_json(RAG_EXECUTION_JSON),
        "p2_plan": read_json(P2_PLAN_JSON),
        "p2_fast_lane": read_json(P2_FAST_LANE_JSON),
        "low_risk_apply": read_json(LOW_RISK_APPLY_JSON),
        "non_low_review": read_json(NON_LOW_REVIEW_JSON),
        "diagnostics": read_csv_rows(DIAGNOSTICS_INDEX),
        "rule_review_summary": read_csv_rows(RULE_REVIEW_SUMMARY),
    }


def build_scorecard(sources: dict) -> list[dict]:
    health = sources["health"]
    checks = health.get("checks") or []
    check_statuses = Counter(row.get("status") for row in checks)
    lib_adoption = health.get("lib_adoption") or {}
    pdf_total = to_int((health.get("pdf_counts") or {}).get("total"))
    metadata_counts = health.get("metadata_counts") or {}
    metadata_total = sum(to_int(value) for value in metadata_counts.values())
    diagnostics_total = sum(to_int(row.get("report_count")) for row in sources["diagnostics"])
    rag = sources["rag_coverage"]
    catalogue = sources["catalogue_audit"]
    catalogue_sync = sources["catalogue_sync"]
    architecture = sources["architecture_audit"]
    script_consolidation = sources["script_consolidation"]
    next_actions = sources["next_actions"]
    confirmation = sources["confirmation_impact"]
    redline = sources["redline_actions"]
    manual_review = sources["manual_review"]
    manifest = sources["manifest"]
    refresh = sources["refresh"]
    static = sources["static"]
    p2_plan = sources["p2_plan"]
    low_risk = sources["low_risk_apply"]
    non_low = sources["non_low_review"]

    rows = []
    add_score(rows, "library", "ok" if pdf_total == metadata_total else "fail", "pdf_vs_metadata", f"{pdf_total}/{metadata_total}", "raw PDF count vs formal metadata rows", "health/library_health.json")
    add_score(
        rows,
        "architecture",
        "ok"
        if lib_adoption
        and to_int(lib_adoption.get("missing_required_count")) == 0
        and to_int(lib_adoption.get("violation_count")) == 0
        and to_int(lib_adoption.get("parse_error_count")) == 0
        else "fail",
        "lib_adoption",
        f"{to_int(lib_adoption.get('violation_count'))} violations",
        f"allowed_local={lib_adoption.get('allowed_local_helper_count', 0)} scanned={lib_adoption.get('scanned_root_python_files', 0)} missing_required={lib_adoption.get('missing_required_count', 0)} parse_errors={lib_adoption.get('parse_error_count', 0)}",
        "health/library_health.md",
    )
    add_score(
        rows,
        "architecture",
        "ok" if architecture.get("ready") and to_int(architecture.get("fail_rows")) == 0 else "warn",
        "phase2_3_readiness",
        architecture.get("status", "missing"),
        f"scripts={architecture.get('root_script_rows', 0)} config_candidates={architecture.get('config_externalization_candidates', 0)} refresh_commands={architecture.get('refresh_command_rows', 0)} recommendations={architecture.get('recommendation_rows', 0)}",
        architecture.get("html_file") or "architecture_audit/architecture_audit.html",
    )
    add_score(
        rows,
        "architecture",
        "ok"
        if script_consolidation.get("ready") and to_int(script_consolidation.get("fail_rows")) == 0
        else "warn",
        "script_consolidation_plan",
        script_consolidation.get("status", "missing"),
        f"families={script_consolidation.get('family_rows', 0)} probe_ready={script_consolidation.get('probe_ready_rows', 0)} recommended={script_consolidation.get('recommended_family_id', '')}",
        script_consolidation.get("html_file") or "script_consolidation/script_consolidation.html",
    )
    add_score(rows, "classification", "warn" if diagnostics_total else "ok", "diagnostic_report_refs", diagnostics_total, "P1 diagnostic references across issue types", "diagnostics/diagnostics_index.csv")
    add_score(rows, "catalogue", "warn" if to_int(catalogue.get("missing_links")) else "ok", "missing_symlinks", to_int(catalogue.get("missing_links")), f"conflicts={catalogue.get('conflict_links', 0)} source_missing={catalogue.get('source_missing_rows', 0)}", "catalogue_audit/catalogue_audit.html")
    add_score(rows, "catalogue", "ok" if catalogue_sync.get("ready") and to_int(catalogue_sync.get("guard_fail_rows")) == 0 else "warn", "sync_preflight", catalogue_sync.get("status", "missing"), f"planned={catalogue_sync.get('planned_link_rows', 0)} guard_fail={catalogue_sync.get('guard_fail_rows', 0)}", "catalogue_sync_preflight/catalogue_sync_preflight.html")
    add_score(rows, "rag", "warn" if to_int(rag.get("without_text")) else "ok", "without_text", to_int(rag.get("without_text")), f"with_text={rag.get('with_text', 0)} priority={rag.get('priority_queue_rows', 0)}", "rag_text_coverage/rag_text_coverage_report.md")
    add_score(rows, "rag", "ok" if sources["rag_execution"].get("ready") and to_int(sources["rag_execution"].get("guard_fail_rows")) == 0 else "warn", "execution_packet", sources["rag_execution"].get("status", "missing"), f"attempts={sources['rag_execution'].get('expected_attempt_rows', 0)}", "rag_execution_packet/rag_execution_packet.html")
    add_score(rows, "review", "warn" if to_int(low_risk.get("changed_rows")) else "ok", "low_risk_apply_waiting", to_int(low_risk.get("changed_rows")), f"ready={low_risk.get('ready')} guard_fail={low_risk.get('guard_fail_rows', 0)}", "fast_lane_low_risk_apply_preflight/low_risk_apply_preflight.html")
    add_score(rows, "review", "warn" if to_int(non_low.get("review_rows")) else "ok", "non_low_manual_review", to_int(non_low.get("review_rows")), f"medium={non_low.get('medium_rows', 0)} high={non_low.get('high_rows', 0)}", "fast_lane_non_low_review/non_low_review.html")
    add_score(rows, "p2", "warn" if not p2_plan.get("ready") else "ok", "p2_rule_plan", p2_plan.get("status", "missing"), f"approved={p2_plan.get('approved_rows', 0)} pending={p2_plan.get('pending_rows', 0)}", "p2_rule_plan/p2_rule_plan.md")
    add_score(rows, "workflow", "ok" if next_actions.get("ready") and to_int(next_actions.get("fail_rows")) == 0 else "warn", "next_actions", to_int(next_actions.get("action_rows")), f"confirm={next_actions.get('requires_confirmation_rows', 0)} manual={next_actions.get('manual_review_rows', 0)}", "next_actions/next_actions.html")
    add_score(rows, "workflow", "ok" if confirmation.get("ready") and to_int(confirmation.get("fail_rows")) == 0 else "warn", "confirmation_impact", to_int(confirmation.get("action_rows")), f"confirm={confirmation.get('confirmation_rows', 0)} guard_fail={confirmation.get('guard_fail_rows', 0)}", "confirmation_impact/confirmation_impact.html")
    add_score(rows, "workflow", "fail" if to_int(redline.get("guard_fail_rows")) or to_int(redline.get("blocked_rows")) else ("warn" if to_int(redline.get("action_rows")) else "ok"), "redline_actions", to_int(redline.get("action_rows")), f"ready={redline.get('ready_to_confirm_rows', 0)} write_cmds={redline.get('write_command_rows', 0)} guard_fail={redline.get('guard_fail_rows', 0)}", "redline_actions/redline_actions.html")
    add_score(rows, "workflow", "warn" if to_int(manual_review.get("worklist_rows")) else "ok", "manual_review_worklist", to_int(manual_review.get("worklist_rows")), f"unique={manual_review.get('unique_review_ids', 0)} actions={manual_review.get('manual_action_rows', 0)} fail={manual_review.get('fail_rows', 0)}", "manual_review_worklist/manual_review.html")
    add_score(rows, "artifacts", "ok" if to_int(manifest.get("missing_count")) == 0 else "warn", "manifest", f"{manifest.get('existing_count', 0)}/{manifest.get('artifact_count', 0)}", "generated artifact presence", "manifest/artifact_manifest.md")
    add_score(rows, "static", "ok" if static.get("ready") and to_int(static.get("fail_rows")) == 0 else "warn", "static_views", to_int(static.get("check_rows")), f"fail={static.get('fail_rows', 0)}", "static_view_validation/static_view_validation_report.md")
    add_score(rows, "refresh", "ok" if refresh_safe(refresh) else "warn", "last_refresh", refresh.get("status", "missing"), f"db_changed={refresh.get('db_mtime_changed')} pdf_changed={refresh.get('pdf_count_changed')} metadata_changed={refresh.get('metadata_count_changed')} protected_changed={refresh.get('protected_file_changed', False)}", "refresh/last_refresh.md")
    add_score(rows, "health", "warn" if check_statuses.get("warn") else ("fail" if check_statuses.get("fail") else "ok"), "health_checks", len(checks), f"ok={check_statuses.get('ok', 0)} warn={check_statuses.get('warn', 0)} fail={check_statuses.get('fail', 0)}", "health/library_health.md")
    expected_generation = current_generation_id()
    source_generations = source_generation_ids(sources)
    mismatched_sources = [
        name for name, generation_id in source_generations.items()
        if expected_generation and generation_id != expected_generation
    ]
    add_score(
        rows,
        "workflow",
        "fail" if mismatched_sources else ("ok" if expected_generation else "warn"),
        "generation_consistency",
        len(source_generations) - len(mismatched_sources),
        f"expected={expected_generation or 'not_active'} mismatched={','.join(mismatched_sources)}",
        "refresh/last_refresh.json",
    )
    return rows


def add_score(rows: list[dict], area: str, status: str, metric: str, value: object, detail: str, primary_file: str) -> None:
    rows.append(
        {
            "area": area,
            "status": status,
            "metric": metric,
            "value": value,
            "detail": detail,
            "primary_file": primary_file,
        }
    )


def build_roadmap(sources: dict) -> list[dict]:
    rows = []
    for row in sources["next_action_rows"]:
        rows.append({field: clean(row.get(field)) for field in ROADMAP_FIELDS})
    rows.sort(key=lambda row: to_int(row.get("priority")))
    return rows


def build_readiness(output_dir: Path, sources: dict, scorecard: list[dict], roadmap: list[dict], confirmations: list[dict]) -> dict:
    score_statuses = Counter(row["status"] for row in scorecard)
    relative_output_dir = relative_to_output(output_dir)
    health = sources["health"]
    refresh = sources["refresh"]
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready" if score_statuses.get("fail", 0) == 0 else "blocked",
        "ready": score_statuses.get("fail", 0) == 0,
        "scorecard_rows": len(scorecard),
        "roadmap_rows": len(roadmap),
        "confirmation_rows": len(confirmations),
        "ok_rows": score_statuses.get("ok", 0),
        "warn_rows": score_statuses.get("warn", 0),
        "fail_rows": score_statuses.get("fail", 0),
        "health_generated_at": health.get("generated_at"),
        "refresh_generated_at": refresh.get("generated_at"),
        "refresh_status": refresh.get("status"),
        "source_generation_ids": source_generation_ids(sources),
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "scorecard_file": f"{relative_output_dir}/{SCORECARD_FILENAME}",
        "roadmap_file": f"{relative_output_dir}/{ROADMAP_FILENAME}",
        "confirmations_file": f"{relative_output_dir}/{CONFIRMATIONS_FILENAME}",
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


def source_generation_ids(sources: dict) -> dict[str, str]:
    return {
        name: payload_generation_id(sources.get(name))
        for name in GENERATION_SOURCE_KEYS
    }


def build_index(scorecard: list[dict], roadmap: list[dict], confirmations: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable project status."},
        {"file": SCORECARD_FILENAME, "rows": len(scorecard), "description": "Current scorecard by project area."},
        {"file": ROADMAP_FILENAME, "rows": len(roadmap), "description": "Prioritized next-action roadmap snapshot."},
        {"file": CONFIRMATIONS_FILENAME, "rows": len(confirmations), "description": "Confirmation-gated operations only."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable project status report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static browser status page."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for project status artifacts."})
    return rows


def write_report(path: Path, readiness: dict, scorecard: list[dict], roadmap: list[dict], confirmations: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# Project Status",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- generation_id: {readiness.get('generation_id', '')}",
        f"- scorecard: {readiness['scorecard_rows']:,}",
        f"- roadmap: {readiness['roadmap_rows']:,}",
        f"- confirmations: {readiness['confirmation_rows']:,}",
        "",
        "## Scorecard",
        "",
        "| Area | Status | Metric | Value | Detail | File |",
        "|---|---|---|---:|---|---|",
    ]
    for row in scorecard:
        lines.append(
            f"| {row['area']} | `{row['status']}` | `{row['metric']}` | {row['value']} | {row['detail']} | `{row['primary_file']}` |"
        )
    lines.extend(["", "## Confirmation Queue", "", "| P | Action | Status | Risk | Impact | File |", "|---:|---|---|---|---:|---|"])
    for row in confirmations:
        lines.append(
            f"| {row['priority']} | `{row['action_id']}` {row['title']} | `{row['status']}` | {row['risk_level']} | {to_int(row['impact_count']):,} | `{row['primary_file']}` |"
        )
    lines.extend(["", "## Roadmap", "", "| P | Action | Lane | Status | Confirmation | Next step |", "|---:|---|---|---|---|---|"])
    for row in roadmap:
        lines.append(
            f"| {row['priority']} | `{row['action_id']}` {row['title']} | {row['lane']} | `{row['status']}` | `{row['requires_confirmation']}` | {row['next_step']} |"
        )
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, scorecard: list[dict], roadmap: list[dict], confirmations: list[dict]) -> None:
    payload_json = json.dumps(
        {"readiness": readiness, "scorecard": scorecard, "roadmap": roadmap, "confirmations": confirmations},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Project Status</title>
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
    .wide { min-width:1080px; }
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
    <h1>Project Status</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <section class="stats" id="stats"></section>
    <section class="panel">
      <div class="panel-head"><h2>Scorecard</h2><span class="meta" id="scoreScope"></span></div>
      <div class="table-wrap"><table id="scorecard" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Confirmation Queue</h2><span class="meta" id="confirmScope"></span></div>
      <div class="table-wrap"><table id="confirmations" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Roadmap</h2><span class="meta" id="roadmapScope"></span></div>
      <div class="table-wrap"><table id="roadmap" class="wide"></table></div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const badgeClass = (status) => status === "ok" || status === "ready" ? "ok" : (status === "fail" || status === "blocked" ? "fail" : "warn");
    const hrefFor = (path) => path && !path.startsWith("../") && !path.startsWith("/") ? `../${path}` : path;
    const link = (path) => path ? `<a href="${esc(hrefFor(path))}" target="_blank" rel="noreferrer">${esc(path)}</a>` : "";
    document.getElementById("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    document.getElementById("stats").innerHTML = [
      ["Status", r.status],
      ["Scorecard", r.scorecard_rows],
      ["Roadmap", r.roadmap_rows],
      ["Confirm", r.confirmation_rows],
      ["Fail", r.fail_rows],
    ].map(([label,value]) => `<div class="stat"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join("");
    document.getElementById("scoreScope").textContent = `${fmt((DATA.scorecard || []).length)} rows`;
    document.getElementById("scorecard").innerHTML = `<thead><tr><th>Area</th><th>Status</th><th>Metric</th><th>Value</th><th>Detail</th><th>File</th></tr></thead><tbody>${(DATA.scorecard || []).map((row) => `<tr><td>${esc(row.area)}</td><td><span class="badge ${badgeClass(row.status)}">${esc(row.status)}</span></td><td><code>${esc(row.metric)}</code></td><td>${esc(row.value)}</td><td>${esc(row.detail)}</td><td>${link(row.primary_file)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("confirmScope").textContent = `${fmt((DATA.confirmations || []).length)} rows`;
    document.getElementById("confirmations").innerHTML = tableForActions(DATA.confirmations || []);
    document.getElementById("roadmapScope").textContent = `${fmt((DATA.roadmap || []).length)} rows`;
    document.getElementById("roadmap").innerHTML = tableForActions(DATA.roadmap || []);
    function tableForActions(rows) {
      return `<thead><tr><th>P</th><th>Status</th><th>Action</th><th>Lane</th><th>Risk</th><th>Impact</th><th>File</th><th>Next</th></tr></thead><tbody>${rows.map((row) => `<tr><td>${esc(row.priority)}</td><td><span class="badge ${badgeClass(row.status)}">${esc(row.status)}</span></td><td><code>${esc(row.action_id)}</code><div>${esc(row.title)}</div></td><td>${esc(row.lane)}</td><td>${esc(row.risk_level)}</td><td>${fmt(row.impact_count)}</td><td>${link(row.primary_file)}</td><td>${esc(row.next_step)}</td></tr>`).join("")}</tbody>`;
    }
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


def refresh_safe(refresh: dict) -> bool:
    return (
        refresh.get("status") in {"written", "dry_run_ok"}
        and refresh.get("db_mtime_changed") is False
        and refresh.get("pdf_count_changed") is False
        and refresh.get("metadata_count_changed") is False
        and refresh.get("protected_file_changed", False) is False
    )


if __name__ == "__main__":
    main()
