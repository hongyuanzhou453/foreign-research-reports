#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Validate generated static HTML views without browser dependencies.

This complements Playwright screenshots when Playwright is unavailable. It reads
HTML/JSON/CSV artifacts under output/, parses embedded JSON payloads, checks key
Dashboard/RAG execution state, and verifies output-relative links. It does not
modify PDFs, metadata JSONL, or rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import html
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from lib.generation import current_generation_id, inspect_dashboard_generation, payload_generation_id
from lib.integrity import protected_summary_stats
from lib.io_utils import read_json, to_int, write_csv, write_json
from lib.paths import BASE_DIR, DB_PATH, OUTPUT_DIR

VALIDATION_DIR = OUTPUT_DIR / "static_view_validation"
READINESS_JSON = VALIDATION_DIR / "static_view_validation_readiness.json"
CHECKS_CSV = VALIDATION_DIR / "static_view_validation_checks.csv"
REPORT_MD = VALIDATION_DIR / "static_view_validation_report.md"
INDEX_CSV = VALIDATION_DIR / "static_view_validation_index.csv"

DASHBOARD_HTML = OUTPUT_DIR / "research_dashboard.html"
HEALTH_JSON = OUTPUT_DIR / "health" / "library_health.json"
MANIFEST_JSON = OUTPUT_DIR / "manifest" / "artifact_manifest.json"
RAG_EXECUTION_HTML = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_packet.html"
RAG_EXECUTION_READINESS = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_packet_readiness.json"
RAG_EXTRACT_PREFLIGHT_HTML = OUTPUT_DIR / "rag_extract_preflight" / "rag_extract_preflight.html"
RAG_EXTRACT_PREFLIGHT_READINESS = OUTPUT_DIR / "rag_extract_preflight" / "rag_extract_preflight_readiness.json"
NEXT_ACTIONS_HTML = OUTPUT_DIR / "next_actions" / "next_actions.html"
NEXT_ACTIONS_READINESS = OUTPUT_DIR / "next_actions" / "next_actions_readiness.json"
CONFIRMATION_IMPACT_HTML = OUTPUT_DIR / "confirmation_impact" / "confirmation_impact.html"
CONFIRMATION_IMPACT_READINESS = OUTPUT_DIR / "confirmation_impact" / "confirmation_impact_readiness.json"
REDLINE_ACTIONS_HTML = OUTPUT_DIR / "redline_actions" / "redline_actions.html"
REDLINE_ACTIONS_READINESS = OUTPUT_DIR / "redline_actions" / "redline_actions_readiness.json"
PROJECT_STATUS_HTML = OUTPUT_DIR / "project_status" / "project_status.html"
PROJECT_STATUS_READINESS = OUTPUT_DIR / "project_status" / "project_status_readiness.json"
SCRIPT_CONSOLIDATION_HTML = OUTPUT_DIR / "script_consolidation" / "script_consolidation.html"
SCRIPT_CONSOLIDATION_READINESS = OUTPUT_DIR / "script_consolidation" / "script_consolidation_readiness.json"
MANUAL_REVIEW_HTML = OUTPUT_DIR / "manual_review_worklist" / "manual_review.html"
MANUAL_REVIEW_READINESS = OUTPUT_DIR / "manual_review_worklist" / "manual_review_readiness.json"
CATALOGUE_AUDIT_READINESS = OUTPUT_DIR / "catalogue_audit" / "catalogue_audit_readiness.json"
CATALOGUE_AUDIT_HTML = OUTPUT_DIR / "catalogue_audit" / "catalogue_audit.html"
CATALOGUE_SYNC_READINESS = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_preflight_readiness.json"
CATALOGUE_SYNC_HTML = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_preflight.html"

CHECK_FIELDS = ["name", "status", "detail", "source"]
INDEX_FIELDS = ["file", "rows", "description"]
CHECKABLE_SUFFIXES = {".csv", ".json", ".md", ".html"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate generated static HTML views.")
    parser.add_argument("--dry-run", action="store_true", help="Print validation summary without writing files.")
    parser.add_argument(
        "--allow-incomplete-generation",
        action="store_true",
        help="Downgrade generation mismatch to warn for an intermediate refresh pass.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    checks: list[dict] = []
    context: dict[str, Any] = {}

    health = read_json(HEALTH_JSON)
    manifest = read_json(MANIFEST_JSON)
    execution_readiness = read_json(RAG_EXECUTION_READINESS)
    preflight_readiness = read_json(RAG_EXTRACT_PREFLIGHT_READINESS)
    next_actions_readiness = read_json(NEXT_ACTIONS_READINESS)
    confirmation_impact_readiness = read_json(CONFIRMATION_IMPACT_READINESS)
    redline_actions_readiness = read_json(REDLINE_ACTIONS_READINESS)
    project_status_readiness = read_json(PROJECT_STATUS_READINESS)
    script_consolidation_readiness = read_json(SCRIPT_CONSOLIDATION_READINESS)
    manual_review_readiness = read_json(MANUAL_REVIEW_READINESS)
    catalogue_audit_readiness = read_json(CATALOGUE_AUDIT_READINESS)
    catalogue_sync_readiness = read_json(CATALOGUE_SYNC_READINESS)

    expected_generation = current_generation_id()
    source_generation_ids = {
        "health": payload_generation_id(health),
        "manifest": payload_generation_id(manifest),
        "rag_execution": payload_generation_id(execution_readiness),
        "project_status": payload_generation_id(project_status_readiness),
    }
    dashboard_generation = inspect_dashboard_generation(DASHBOARD_HTML)
    generation_mismatches = [
        name for name, generation_id in source_generation_ids.items()
        if expected_generation and generation_id != expected_generation
    ]
    if expected_generation and dashboard_generation.get("generation_id") != expected_generation:
        generation_mismatches.append("dashboard")
    generation_status = "ok" if not generation_mismatches else (
        "warn" if args.allow_incomplete_generation else "fail"
    )
    add_check(
        checks,
        "generation_consistency",
        generation_status,
        f"expected={expected_generation or 'not_active'} mismatched={','.join(generation_mismatches)}",
        "output/* status JSON + research_dashboard.html",
    )

    validate_manifest_html(checks, manifest)
    dashboard_payload = validate_dashboard(
        checks,
        health,
        execution_readiness,
        project_status_readiness,
        confirmation_impact_readiness,
        redline_actions_readiness,
        manual_review_readiness,
        catalogue_audit_readiness,
        catalogue_sync_readiness,
        allow_incomplete_generation=args.allow_incomplete_generation,
    )
    execution_payload = validate_rag_execution_packet(checks, execution_readiness)
    preflight_payload = validate_rag_extract_preflight(checks, preflight_readiness)
    next_actions_payload = validate_next_actions(checks, next_actions_readiness)
    confirmation_impact_payload = validate_confirmation_impact(checks, confirmation_impact_readiness)
    redline_actions_payload = validate_redline_actions(checks, redline_actions_readiness)
    project_status_payload = validate_project_status(checks, project_status_readiness)
    script_consolidation_payload = validate_script_consolidation(checks, script_consolidation_readiness)
    manual_review_payload = validate_manual_review_worklist(checks, manual_review_readiness)
    catalogue_payload = validate_catalogue_audit(checks, catalogue_audit_readiness)
    catalogue_sync_payload = validate_catalogue_sync(checks, catalogue_sync_readiness)
    validate_output_references(
        checks,
        {
            "dashboard": dashboard_payload,
            "rag_execution_packet": execution_payload,
            "rag_extract_preflight": preflight_payload,
            "next_actions": next_actions_payload,
            "confirmation_impact": confirmation_impact_payload,
            "redline_actions": redline_actions_payload,
            "project_status": project_status_payload,
            "script_consolidation": script_consolidation_payload,
            "manual_review_worklist": manual_review_payload,
            "catalogue_audit": catalogue_payload,
            "catalogue_sync": catalogue_sync_payload,
        },
    )

    statuses = Counter(row["status"] for row in checks)
    readiness = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ok" if statuses.get("fail", 0) == 0 else "failed",
        "ready": statuses.get("fail", 0) == 0,
        "check_rows": len(checks),
        "ok_rows": statuses.get("ok", 0),
        "warn_rows": statuses.get("warn", 0),
        "fail_rows": statuses.get("fail", 0),
        "source_generation_ids": source_generation_ids,
        "dashboard_generation_id": dashboard_generation.get("generation_id", ""),
        "dashboard_html": "research_dashboard.html",
        "rag_execution_html": "rag_execution_packet/rag_execution_packet.html",
        "rag_extract_preflight_html": "rag_extract_preflight/rag_extract_preflight.html",
        "next_actions_html": "next_actions/next_actions.html",
        "confirmation_impact_html": "confirmation_impact/confirmation_impact.html",
        "redline_actions_html": "redline_actions/redline_actions.html",
        "project_status_html": "project_status/project_status.html",
        "script_consolidation_html": "script_consolidation/script_consolidation.html",
        "manual_review_html": "manual_review_worklist/manual_review.html",
        "catalogue_audit_html": "catalogue_audit/catalogue_audit.html",
        "catalogue_sync_html": "catalogue_sync_preflight/catalogue_sync_preflight.html",
        "readiness_file": "static_view_validation/static_view_validation_readiness.json",
        "checks_file": "static_view_validation/static_view_validation_checks.csv",
        "report_file": "static_view_validation/static_view_validation_report.md",
        "index_file": "static_view_validation/static_view_validation_index.csv",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }
    index_rows = build_index(checks)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "static_view_validation="
            f"status={readiness['status']} "
            f"checks={readiness['check_rows']} "
            f"ok={readiness['ok_rows']} "
            f"warn={readiness['warn_rows']} "
            f"fail={readiness['fail_rows']}"
        )
        for row in checks:
            if row["status"] != "ok":
                print(f"{row['status'].upper()} {row['name']}: {row['detail']}")
        if readiness["fail_rows"] > 0:
            raise SystemExit(1)
        return

    VALIDATION_DIR.mkdir(parents=True, exist_ok=True)
    write_json(READINESS_JSON, readiness)
    write_csv(CHECKS_CSV, checks, CHECK_FIELDS)
    write_csv(INDEX_CSV, index_rows, INDEX_FIELDS)
    write_report(REPORT_MD, readiness, checks, index_rows)

    print(f"wrote {VALIDATION_DIR}")
    print(
        "static_view_validation="
        f"status={readiness['status']} "
        f"checks={readiness['check_rows']} "
        f"ok={readiness['ok_rows']} "
        f"warn={readiness['warn_rows']} "
        f"fail={readiness['fail_rows']}"
    )
    for row in checks:
        if row["status"] != "ok":
            print(f"{row['status'].upper()} {row['name']}: {row['detail']}")
    if readiness["fail_rows"] > 0:
        raise SystemExit(1)


def validate_manifest_html(checks: list[dict], manifest: dict) -> None:
    artifacts = manifest.get("artifacts") or []
    html_rows = [row for row in artifacts if str(row.get("relative_path", "")).endswith(".html")]
    add_check(
        checks,
        "manifest_html_artifacts_present",
        "ok" if html_rows else "fail",
        f"html_artifacts={len(html_rows)}",
        "output/manifest/artifact_manifest.json",
    )
    missing = []
    too_small = []
    for row in html_rows:
        rel = str(row.get("relative_path", ""))
        path = OUTPUT_DIR / rel
        if not path.exists():
            missing.append(rel)
        elif path.stat().st_size < 1000:
            too_small.append(rel)
    add_check(
        checks,
        "manifest_html_files_exist",
        "ok" if not missing else "fail",
        f"missing={len(missing)} sample={'; '.join(missing[:5])}",
        "output/manifest/artifact_manifest.json",
    )
    add_check(
        checks,
        "manifest_html_files_nonempty",
        "ok" if not too_small else "warn",
        f"too_small={len(too_small)} sample={'; '.join(too_small[:5])}",
        "output/manifest/artifact_manifest.json",
    )


def validate_dashboard(
    checks: list[dict],
    health: dict,
    execution_readiness: dict,
    project_status_readiness: dict,
    confirmation_impact_readiness: dict,
    redline_actions_readiness: dict,
    manual_review_readiness: dict,
    catalogue_audit_readiness: dict,
    catalogue_sync_readiness: dict,
    allow_incomplete_generation: bool = False,
) -> dict:
    text = read_text(DASHBOARD_HTML)
    add_check(
        checks,
        "dashboard_html_exists",
        "ok" if DASHBOARD_HTML.exists() and len(text) > 100000 else "fail",
        f"exists={DASHBOARD_HTML.exists()} bytes={len(text)}",
        "output/research_dashboard.html",
    )
    required_markers = [
        "healthOverview",
        "Protected SHA",
        "protectedShaAudit",
        "Lib adoption",
        "lib_adoption",
        "RAG execution",
        "rag_execution_packet.html",
        "ragExecutionPacket",
        "project_status",
        "project_status.html",
        "projectStatus",
        "confirmation_impact",
        "confirmation_impact.html",
        "confirmationImpact",
        "redline_actions",
        "redline_actions.html",
        "redlineActions",
        "Redline actions",
        "manual_review_worklist",
        "manual_review.html",
        "manualReviewWorklist",
        "catalogue_audit",
        "catalogue_audit.html",
        "catalogueAudit",
        "catalogue_sync_preflight",
        "catalogue_sync_preflight.html",
        "catalogueSyncPreflight",
    ]
    missing_markers = [marker for marker in required_markers if marker not in text]
    add_check(
        checks,
        "dashboard_required_markers",
        "ok" if not missing_markers else "fail",
        f"missing={','.join(missing_markers)}",
        "output/research_dashboard.html",
    )

    payload = extract_json_script(text, "build-data")
    add_check(
        checks,
        "dashboard_build_json_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/research_dashboard.html#build-data",
    )
    if not payload:
        return {}

    health_counts = health.get("pdf_counts") or {}
    total_matches = int(payload.get("total") or 0) == int(health_counts.get("total") or 0)
    health_pending = allow_incomplete_generation and not health
    add_check(
        checks,
        "dashboard_total_matches_health",
        "ok" if total_matches else ("warn" if health_pending else "fail"),
        f"dashboard_total={payload.get('total')} health_pdf_total={health_counts.get('total')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_health = payload.get("health") or {}
    add_check(
        checks,
        "dashboard_embeds_current_health",
        "ok" if embedded_health.get("generated_at") == health.get("generated_at") else "warn",
        f"dashboard={embedded_health.get('generated_at')} health={health.get('generated_at')}",
        "output/research_dashboard.html#build-data",
    )
    health_summary_present = all(
        key in embedded_health for key in ("checkRows", "ok", "warn", "fail")
    ) and all(key in health for key in ("check_rows", "ok_rows", "warn_rows", "fail_rows"))
    health_summary_matches = (
        embedded_health.get("checkRows") == health.get("check_rows")
        and embedded_health.get("ok") == health.get("ok_rows")
        and embedded_health.get("warn") == health.get("warn_rows")
        and embedded_health.get("fail") == health.get("fail_rows")
    )
    add_check(
        checks,
        "dashboard_embeds_health_summary",
        "ok" if health_summary_present and health_summary_matches else ("warn" if not health_summary_present else "fail"),
        "dashboard="
        f"{embedded_health.get('ok')}/{embedded_health.get('warn')}/{embedded_health.get('fail')}/{embedded_health.get('checkRows')} "
        "health="
        f"{health.get('ok_rows')}/{health.get('warn_rows')}/{health.get('fail_rows')}/{health.get('check_rows')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_lib = embedded_health.get("lib_adoption") or {}
    health_lib = health.get("lib_adoption") or {}
    lib_adoption_matches = (
        embedded_lib.get("violation_count") == health_lib.get("violation_count")
        and embedded_lib.get("allowed_local_helper_count") == health_lib.get("allowed_local_helper_count")
        and embedded_lib.get("missing_required_count") == health_lib.get("missing_required_count")
        and embedded_lib.get("parse_error_count") == health_lib.get("parse_error_count")
    )
    add_check(
        checks,
        "dashboard_embeds_lib_adoption",
        "ok"
        if embedded_lib
        and lib_adoption_matches
        and to_int(embedded_lib.get("violation_count")) == 0
        and to_int(embedded_lib.get("missing_required_count")) == 0
        and to_int(embedded_lib.get("parse_error_count")) == 0
        else ("warn" if health_pending and embedded_lib else "fail"),
        "dashboard="
        f"violations={embedded_lib.get('violation_count')} "
        f"allowed={embedded_lib.get('allowed_local_helper_count')} "
        f"missing_required={embedded_lib.get('missing_required_count')} "
        f"parse_errors={embedded_lib.get('parse_error_count')} "
        "health="
        f"violations={health_lib.get('violation_count')} "
        f"allowed={health_lib.get('allowed_local_helper_count')} "
        f"missing_required={health_lib.get('missing_required_count')} "
        f"parse_errors={health_lib.get('parse_error_count')}",
        "output/research_dashboard.html#build-data",
    )
    refresh_payload = (embedded_health.get("refresh") or {}).get("payload") or {}
    refresh_commands = refresh_payload.get("commands") or []
    refresh_fail_rows = sum(1 for row in refresh_commands if row.get("returncode") != 0)
    refresh_summary_present = all(key in refresh_payload for key in ("command_count", "command_ok_rows", "command_fail_rows"))
    refresh_summary_matches = (
        refresh_payload.get("command_count") == len(refresh_commands)
        and refresh_payload.get("command_ok_rows") == len(refresh_commands) - refresh_fail_rows
        and refresh_payload.get("command_fail_rows") == refresh_fail_rows
    )
    add_check(
        checks,
        "dashboard_embeds_refresh_command_summary",
        "ok"
        if refresh_summary_present and refresh_summary_matches and refresh_payload.get("command_fail_rows") == 0
        else ("warn" if not refresh_summary_present else "fail"),
        "commands="
        f"{refresh_payload.get('command_count')}/{len(refresh_commands)} "
        f"fail={refresh_payload.get('command_fail_rows')}/{refresh_fail_rows}",
        "output/research_dashboard.html#build-data",
    )
    protected_stats = protected_summary_stats((embedded_health.get("refresh") or {}).get("payload") or {})
    add_check(
        checks,
        "dashboard_embeds_protected_sha_audit",
        "ok"
        if protected_stats["rows"] > 0
        and protected_stats["same_rows"] == protected_stats["rows"]
        and protected_stats["exists_rows"] == protected_stats["rows"]
        and protected_stats["sha256_rows"] == protected_stats["rows"]
        and "Protected SHA" in text
        else "fail",
        "protected_files="
        f"{protected_stats['rows']} "
        f"same={protected_stats['same_rows']} "
        f"exists={protected_stats['exists_rows']} "
        f"sha256={protected_stats['sha256_rows']}",
        "output/research_dashboard.html#build-data",
    )
    embedded_execution = payload.get("ragExecutionPacket") or {}
    add_check(
        checks,
        "dashboard_embeds_rag_execution_packet",
        "ok"
        if embedded_execution.get("status") == execution_readiness.get("status")
        and embedded_execution.get("ready") == execution_readiness.get("ready")
        and embedded_execution.get("guardFailRows") == execution_readiness.get("guard_fail_rows")
        else "fail",
        "dashboard_status="
        f"{embedded_execution.get('status')} readiness_status={execution_readiness.get('status')} "
        f"dashboard_guard_fail={embedded_execution.get('guardFailRows')} readiness_guard_fail={execution_readiness.get('guard_fail_rows')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_project_status = payload.get("projectStatus") or {}
    add_check(
        checks,
        "dashboard_embeds_project_status",
        "ok"
        if embedded_project_status.get("status") == project_status_readiness.get("status")
        and embedded_project_status.get("ready") == project_status_readiness.get("ready")
        and embedded_project_status.get("scorecardRows") == project_status_readiness.get("scorecard_rows")
        and embedded_project_status.get("confirmationRows") == project_status_readiness.get("confirmation_rows")
        else "fail",
        "dashboard_status="
        f"{embedded_project_status.get('status')} readiness_status={project_status_readiness.get('status')} "
        f"dashboard_scorecard={embedded_project_status.get('scorecardRows')} readiness_scorecard={project_status_readiness.get('scorecard_rows')} "
        f"dashboard_confirm={embedded_project_status.get('confirmationRows')} readiness_confirm={project_status_readiness.get('confirmation_rows')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_confirmation = payload.get("confirmationImpact") or {}
    add_check(
        checks,
        "dashboard_embeds_confirmation_impact",
        "ok"
        if embedded_confirmation.get("status") == confirmation_impact_readiness.get("status")
        and embedded_confirmation.get("ready") == confirmation_impact_readiness.get("ready")
        and embedded_confirmation.get("actionRows") == confirmation_impact_readiness.get("action_rows")
        and embedded_confirmation.get("guardFailRows") == confirmation_impact_readiness.get("guard_fail_rows")
        else "fail",
        "dashboard_status="
        f"{embedded_confirmation.get('status')} readiness_status={confirmation_impact_readiness.get('status')} "
        f"dashboard_actions={embedded_confirmation.get('actionRows')} readiness_actions={confirmation_impact_readiness.get('action_rows')} "
        f"dashboard_guard_fail={embedded_confirmation.get('guardFailRows')} readiness_guard_fail={confirmation_impact_readiness.get('guard_fail_rows')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_redline = payload.get("redlineActions") or {}
    add_check(
        checks,
        "dashboard_embeds_redline_actions",
        "ok"
        if embedded_redline.get("status") == redline_actions_readiness.get("status")
        and embedded_redline.get("ready") == redline_actions_readiness.get("ready")
        and embedded_redline.get("actionRows") == redline_actions_readiness.get("action_rows")
        and embedded_redline.get("readyToConfirmRows") == redline_actions_readiness.get("ready_to_confirm_rows")
        and embedded_redline.get("guardFailRows") == redline_actions_readiness.get("guard_fail_rows")
        else "fail",
        "dashboard_status="
        f"{embedded_redline.get('status')} readiness_status={redline_actions_readiness.get('status')} "
        f"dashboard_actions={embedded_redline.get('actionRows')} readiness_actions={redline_actions_readiness.get('action_rows')} "
        f"dashboard_ready={embedded_redline.get('readyToConfirmRows')} readiness_ready={redline_actions_readiness.get('ready_to_confirm_rows')} "
        f"dashboard_guard_fail={embedded_redline.get('guardFailRows')} readiness_guard_fail={redline_actions_readiness.get('guard_fail_rows')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_manual_review = payload.get("manualReviewWorklist") or {}
    add_check(
        checks,
        "dashboard_embeds_manual_review_worklist",
        "ok"
        if embedded_manual_review.get("status") == manual_review_readiness.get("status")
        and embedded_manual_review.get("ready") == manual_review_readiness.get("ready")
        and embedded_manual_review.get("worklistRows") == manual_review_readiness.get("worklist_rows")
        and embedded_manual_review.get("uniqueReviewIds") == manual_review_readiness.get("unique_review_ids")
        else "fail",
        "dashboard_status="
        f"{embedded_manual_review.get('status')} readiness_status={manual_review_readiness.get('status')} "
        f"dashboard_worklist={embedded_manual_review.get('worklistRows')} readiness_worklist={manual_review_readiness.get('worklist_rows')} "
        f"dashboard_unique={embedded_manual_review.get('uniqueReviewIds')} readiness_unique={manual_review_readiness.get('unique_review_ids')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_catalogue = payload.get("catalogueAudit") or {}
    add_check(
        checks,
        "dashboard_embeds_catalogue_audit",
        "ok"
        if embedded_catalogue.get("status") == catalogue_audit_readiness.get("status")
        and embedded_catalogue.get("missingLinks") == catalogue_audit_readiness.get("missing_links")
        and embedded_catalogue.get("conflictLinks") == catalogue_audit_readiness.get("conflict_links")
        else "fail",
        "dashboard_status="
        f"{embedded_catalogue.get('status')} readiness_status={catalogue_audit_readiness.get('status')} "
        f"dashboard_missing={embedded_catalogue.get('missingLinks')} readiness_missing={catalogue_audit_readiness.get('missing_links')}",
        "output/research_dashboard.html#build-data",
    )
    embedded_catalogue_sync = payload.get("catalogueSyncPreflight") or {}
    add_check(
        checks,
        "dashboard_embeds_catalogue_sync_preflight",
        "ok"
        if embedded_catalogue_sync.get("status") == catalogue_sync_readiness.get("status")
        and embedded_catalogue_sync.get("plannedLinkRows") == catalogue_sync_readiness.get("planned_link_rows")
        and embedded_catalogue_sync.get("guardFailRows") == catalogue_sync_readiness.get("guard_fail_rows")
        else "fail",
        "dashboard_status="
        f"{embedded_catalogue_sync.get('status')} readiness_status={catalogue_sync_readiness.get('status')} "
        f"dashboard_planned={embedded_catalogue_sync.get('plannedLinkRows')} readiness_planned={catalogue_sync_readiness.get('planned_link_rows')}",
        "output/research_dashboard.html#build-data",
    )
    return payload


def validate_rag_execution_packet(checks: list[dict], readiness: dict) -> dict:
    text = read_text(RAG_EXECUTION_HTML)
    add_check(
        checks,
        "rag_execution_html_exists",
        "ok" if RAG_EXECUTION_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={RAG_EXECUTION_HTML.exists()} bytes={len(text)}",
        "output/rag_execution_packet/rag_execution_packet.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "rag_execution_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/rag_execution_packet/rag_execution_packet.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    add_check(
        checks,
        "rag_execution_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/rag_execution_packet/rag_execution_packet.html#payload",
    )
    execute_rows = [row for row in payload.get("commands", []) if row.get("stage") == "execute_extraction"]
    execute = execute_rows[0] if execute_rows else {}
    safe_runtime_block = is_safe_rag_runtime_block(readiness, "blocked_by_execution_guardrails")
    normal_guarded_command = (
        execute.get("writes_db") == "yes"
        and execute.get("requires_confirmation") == "yes"
        and "--max-files 100" in str(execute.get("command", ""))
    )
    safely_suppressed_command = (
        safe_runtime_block
        and execute.get("writes_db") == "yes"
        and execute.get("requires_confirmation") == "yes"
        and not str(execute.get("command", "")).strip()
    )
    add_check(
        checks,
        "rag_execution_command_guarded",
        "ok" if normal_guarded_command or safely_suppressed_command else "fail",
        f"writes_db={execute.get('writes_db')} requires_confirmation={execute.get('requires_confirmation')} command={execute.get('command')}",
        "output/rag_execution_packet/rag_execution_commands.csv",
    )
    fail_rows = [row for row in payload.get("checklist", []) if row.get("status") == "fail"]
    runtime_block_fail_names = {
        "preflight_ready",
        "preflight_guard_fail_zero",
        "preflight_python_ready",
        "rag_python_imports_ready",
        "default_command_uses_verified_python",
        "default_command_has_hard_cap",
    }
    safe_runtime_fail_rows = (
        safe_runtime_block
        and bool(fail_rows)
        and {str(row.get("name", "")) for row in fail_rows}.issubset(runtime_block_fail_names)
        and any(row.get("name") == "rag_python_imports_ready" for row in fail_rows)
    )
    add_check(
        checks,
        "rag_execution_checklist_no_fail",
        "ok" if not fail_rows or safe_runtime_fail_rows else "fail",
        f"fail_rows={len(fail_rows)} sample={'; '.join(row.get('name', '') for row in fail_rows[:5])}",
        "output/rag_execution_packet/rag_execution_checklist.csv",
    )
    current_mtime = int(DB_PATH.stat().st_mtime) if DB_PATH.exists() else None
    add_check(
        checks,
        "rag_execution_db_mtime_current",
        "ok" if embedded.get("db_mtime_baseline") == current_mtime else "fail",
        f"baseline={embedded.get('db_mtime_baseline')} current={current_mtime}",
        "rag_data/reports.db",
    )
    return payload


def validate_rag_extract_preflight(checks: list[dict], readiness: dict) -> dict:
    text = read_text(RAG_EXTRACT_PREFLIGHT_HTML)
    add_check(
        checks,
        "rag_preflight_html_exists",
        "ok" if RAG_EXTRACT_PREFLIGHT_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={RAG_EXTRACT_PREFLIGHT_HTML.exists()} bytes={len(text)}",
        "output/rag_extract_preflight/rag_extract_preflight.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "rag_preflight_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/rag_extract_preflight/rag_extract_preflight.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    batches = payload.get("batches") or {}
    add_check(
        checks,
        "rag_preflight_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/rag_extract_preflight/rag_extract_preflight.html#payload",
    )
    add_check(
        checks,
        "rag_preflight_ready_no_fail",
        "ok"
        if (
            embedded.get("ready") is True
            and int(embedded.get("issue_rows") or 0) == 0
            and int(embedded.get("guard_fail_rows") or 0) == 0
        )
        or (
            is_safe_rag_runtime_block(readiness, "blocked_by_preflight_guardrails")
            and not str(embedded.get("default_command", "")).strip()
            and int(embedded.get("issue_rows") or 0) == 0
        )
        else "fail",
        f"ready={embedded.get('ready')} issues={embedded.get('issue_rows')} guard_fail={embedded.get('guard_fail_rows')}",
        "output/rag_extract_preflight/rag_extract_preflight_readiness.json",
    )
    batch_counts = {name: len(rows) for name, rows in batches.items()}
    add_check(
        checks,
        "rag_preflight_batch_counts",
        "ok"
        if batch_counts.get("preflight_next_2026_100.csv") == 100
        and batch_counts.get("preflight_next_2026_500.csv") == 500
        and batch_counts.get("preflight_next_2025_100.csv") == 100
        and batch_counts.get("preflight_next_2025_500.csv") == 500
        else "fail",
        str(batch_counts),
        "output/rag_extract_preflight/rag_extract_preflight.html#payload",
    )
    return payload


def validate_next_actions(checks: list[dict], readiness: dict) -> dict:
    text = read_text(NEXT_ACTIONS_HTML)
    add_check(
        checks,
        "next_actions_html_exists",
        "ok" if NEXT_ACTIONS_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={NEXT_ACTIONS_HTML.exists()} bytes={len(text)}",
        "output/next_actions/next_actions.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "next_actions_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/next_actions/next_actions.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    actions = payload.get("actions") or []
    confirm_rows = [row for row in actions if row.get("requires_confirmation") == "yes"]
    add_check(
        checks,
        "next_actions_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/next_actions/next_actions.html#payload",
    )
    add_check(
        checks,
        "next_actions_action_counts",
        "ok"
        if len(actions) == to_int(readiness.get("action_rows"))
        and len(confirm_rows) == to_int(readiness.get("requires_confirmation_rows"))
        and len(actions) >= 6
        else "fail",
        f"html_actions={len(actions)} json_actions={readiness.get('action_rows')} confirm={len(confirm_rows)}",
        "output/next_actions/next_actions.html#payload",
    )
    add_check(
        checks,
        "next_actions_has_critical_items",
        "ok"
        if {"RAG_STEP2_2026_100", "LOW_RISK_REVIEW_APPLY_63"}.issubset({row.get("action_id") for row in actions})
        and any(str(row.get("action_id", "")).startswith("CATALOGUE_SYNC_") for row in actions)
        else "fail",
        "critical_actions="
        + ",".join(row.get("action_id", "") for row in actions if row.get("requires_confirmation") == "yes"),
        "output/next_actions/next_actions.csv",
    )
    return payload


def validate_confirmation_impact(checks: list[dict], readiness: dict) -> dict:
    text = read_text(CONFIRMATION_IMPACT_HTML)
    add_check(
        checks,
        "confirmation_impact_html_exists",
        "ok" if CONFIRMATION_IMPACT_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={CONFIRMATION_IMPACT_HTML.exists()} bytes={len(text)}",
        "output/confirmation_impact/confirmation_impact.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "confirmation_impact_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/confirmation_impact/confirmation_impact.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    actions = payload.get("actions") or []
    guardrails = payload.get("guardrails") or []
    commands = payload.get("commands") or []
    execute_commands = [row for row in commands if row.get("requires_confirmation") == "yes"]
    guard_state_consistent = (
        to_int(readiness.get("guard_fail_rows")) == 0
        or (
            readiness.get("ready") is False
            and readiness.get("status") == "blocked_by_confirmation_guardrails"
        )
    )
    add_check(
        checks,
        "confirmation_impact_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/confirmation_impact/confirmation_impact.html#payload",
    )
    add_check(
        checks,
        "confirmation_impact_row_counts",
        "ok"
        if len(actions) == to_int(readiness.get("action_rows"))
        and len(actions) == to_int(readiness.get("confirmation_rows"))
        and len(guardrails) == to_int(readiness.get("guardrail_rows"))
        and len(commands) == to_int(readiness.get("command_rows"))
        and len(execute_commands) == to_int(readiness.get("execute_command_rows"))
        and guard_state_consistent
        else "fail",
        "actions="
        f"{len(actions)}/{readiness.get('action_rows')} "
        f"guardrails={len(guardrails)}/{readiness.get('guardrail_rows')} "
        f"commands={len(commands)}/{readiness.get('command_rows')} "
        f"execute={len(execute_commands)}/{readiness.get('execute_command_rows')} "
        f"guard_fail={readiness.get('guard_fail_rows')}",
        "output/confirmation_impact/confirmation_impact.html#payload",
    )
    add_check(
        checks,
        "confirmation_impact_has_critical_actions",
        "ok"
        if {"RAG_STEP2_2026_100", "LOW_RISK_REVIEW_APPLY_63", "CATALOGUE_SYNC_4203"}
        == {row.get("action_id") for row in actions}
        else "fail",
        "actions=" + ",".join(row.get("action_id", "") for row in actions),
        "output/confirmation_impact/confirmation_actions.csv",
    )
    return payload


def validate_redline_actions(checks: list[dict], readiness: dict) -> dict:
    text = read_text(REDLINE_ACTIONS_HTML)
    add_check(
        checks,
        "redline_actions_html_exists",
        "ok" if REDLINE_ACTIONS_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={REDLINE_ACTIONS_HTML.exists()} bytes={len(text)}",
        "output/redline_actions/redline_actions.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "redline_actions_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/redline_actions/redline_actions.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    actions = payload.get("actions") or []
    commands = payload.get("commands") or []
    guardrails = payload.get("guardrails") or []
    write_commands = [
        row for row in commands
        if row.get("requires_confirmation") == "yes"
        or row.get("writes_target") not in {"", "no", "none"}
    ]
    guard_state_consistent = (
        (
            to_int(readiness.get("guard_fail_rows")) == 0
            and to_int(readiness.get("ready_to_confirm_rows")) == len(actions)
        )
        or (
            readiness.get("ready") is False
            and readiness.get("status") == "needs_review"
            and to_int(readiness.get("blocked_rows")) > 0
        )
    )
    add_check(
        checks,
        "redline_actions_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/redline_actions/redline_actions.html#payload",
    )
    add_check(
        checks,
        "redline_actions_row_counts",
        "ok"
        if len(actions) == to_int(readiness.get("action_rows"))
        and len(commands) == to_int(readiness.get("command_rows"))
        and len(guardrails) == (
            to_int(readiness.get("guard_ok_rows"))
            + to_int(readiness.get("guard_warn_rows"))
            + to_int(readiness.get("guard_fail_rows"))
        )
        and len(write_commands) == to_int(readiness.get("write_command_rows"))
        and guard_state_consistent
        else "fail",
        "actions="
        f"{len(actions)}/{readiness.get('action_rows')} "
        f"commands={len(commands)}/{readiness.get('command_rows')} "
        f"write={len(write_commands)}/{readiness.get('write_command_rows')} "
        f"guardrails={len(guardrails)} "
        f"ready={readiness.get('ready_to_confirm_rows')} "
        f"guard_fail={readiness.get('guard_fail_rows')}",
        "output/redline_actions/redline_actions.html#payload",
    )
    add_check(
        checks,
        "redline_actions_has_critical_actions",
        "ok"
        if {"RAG_STEP2_2026_100", "LOW_RISK_REVIEW_APPLY_63", "CATALOGUE_SYNC_4203"}
        == {row.get("action_id") for row in actions}
        else "fail",
        "actions=" + ",".join(row.get("action_id", "") for row in actions),
        "output/redline_actions/redline_actions.csv",
    )
    return payload


def validate_project_status(checks: list[dict], readiness: dict) -> dict:
    text = read_text(PROJECT_STATUS_HTML)
    add_check(
        checks,
        "project_status_html_exists",
        "ok" if PROJECT_STATUS_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={PROJECT_STATUS_HTML.exists()} bytes={len(text)}",
        "output/project_status/project_status.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "project_status_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/project_status/project_status.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    scorecard = payload.get("scorecard") or []
    roadmap = payload.get("roadmap") or []
    confirmations = payload.get("confirmations") or []
    fail_state_consistent = (
        to_int(readiness.get("fail_rows")) == 0
        or (
            readiness.get("ready") is False
            and readiness.get("status") == "blocked"
        )
    )
    add_check(
        checks,
        "project_status_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/project_status/project_status.html#payload",
    )
    add_check(
        checks,
        "project_status_row_counts",
        "ok"
        if len(scorecard) == to_int(readiness.get("scorecard_rows"))
        and len(roadmap) == to_int(readiness.get("roadmap_rows"))
        and len(confirmations) == to_int(readiness.get("confirmation_rows"))
        and fail_state_consistent
        else "fail",
        "scorecard="
        f"{len(scorecard)}/{readiness.get('scorecard_rows')} "
        f"roadmap={len(roadmap)}/{readiness.get('roadmap_rows')} "
        f"confirm={len(confirmations)}/{readiness.get('confirmation_rows')} "
        f"fail={readiness.get('fail_rows')}",
        "output/project_status/project_status.html#payload",
    )
    add_check(
        checks,
        "project_status_links_present",
        "ok"
        if embedded.get("html_file") == "project_status/project_status.html"
        and embedded.get("scorecard_file") == "project_status/project_status_scorecard.csv"
        and embedded.get("roadmap_file") == "project_status/project_status_roadmap.csv"
        and embedded.get("confirmations_file") == "project_status/project_status_confirmations.csv"
        else "fail",
        f"html={embedded.get('html_file')} scorecard={embedded.get('scorecard_file')} roadmap={embedded.get('roadmap_file')}",
        "output/project_status/project_status_readiness.json",
    )
    return payload


def validate_script_consolidation(checks: list[dict], readiness: dict) -> dict:
    text = read_text(SCRIPT_CONSOLIDATION_HTML)
    add_check(
        checks,
        "script_consolidation_html_exists",
        "ok" if SCRIPT_CONSOLIDATION_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={SCRIPT_CONSOLIDATION_HTML.exists()} bytes={len(text)}",
        "output/script_consolidation/script_consolidation.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "script_consolidation_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/script_consolidation/script_consolidation.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    families = payload.get("families") or []
    candidates = payload.get("candidates") or []
    probes = payload.get("probes") or []
    recommended_probe = readiness.get("recommended_probe_command")
    probe_ready_rows = to_int(readiness.get("probe_ready_rows"))
    recommendation_valid = (
        recommended_probe
        and any(row.get("write_probe_command") == recommended_probe for row in probes)
    ) if probe_ready_rows else (
        not recommended_probe
        and readiness.get("status") == "phase3_wrapper_pass_ready_for_shims"
    )
    add_check(
        checks,
        "script_consolidation_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/script_consolidation/script_consolidation.html#payload",
    )
    add_check(
        checks,
        "script_consolidation_row_counts",
        "ok"
        if len(families) == to_int(readiness.get("family_rows"))
        and len(candidates) == to_int(readiness.get("candidate_rows"))
        and len(probes) == to_int(readiness.get("probe_rows"))
        and to_int(readiness.get("fail_rows")) == 0
        else "fail",
        "families="
        f"{len(families)}/{readiness.get('family_rows')} "
        f"candidates={len(candidates)}/{readiness.get('candidate_rows')} "
        f"probes={len(probes)}/{readiness.get('probe_rows')} "
        f"fail={readiness.get('fail_rows')}",
        "output/script_consolidation/script_consolidation.html#payload",
    )
    add_check(
        checks,
        "script_consolidation_recommended_probe_present",
        "ok" if recommendation_valid else "fail",
        f"recommended={recommended_probe} probe_ready={probe_ready_rows} status={readiness.get('status')}",
        "output/script_consolidation/script_consolidation_probes.csv",
    )
    return payload


def validate_manual_review_worklist(checks: list[dict], readiness: dict) -> dict:
    text = read_text(MANUAL_REVIEW_HTML)
    add_check(
        checks,
        "manual_review_html_exists",
        "ok" if MANUAL_REVIEW_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={MANUAL_REVIEW_HTML.exists()} bytes={len(text)}",
        "output/manual_review_worklist/manual_review.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "manual_review_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/manual_review_worklist/manual_review.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    actions = payload.get("actions") or []
    worklist = payload.get("worklist") or []
    summary = payload.get("summary") or []
    fail_state_consistent = (
        to_int(readiness.get("fail_rows")) == 0
        or (
            readiness.get("ready") is False
            and readiness.get("status") == "blocked_by_manual_review_inputs"
        )
    )
    add_check(
        checks,
        "manual_review_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/manual_review_worklist/manual_review.html#payload",
    )
    add_check(
        checks,
        "manual_review_row_counts",
        "ok"
        if len(actions) == to_int(readiness.get("manual_action_rows"))
        and len(worklist) == to_int(readiness.get("worklist_rows"))
        and len(summary) == to_int(readiness.get("summary_rows"))
        and fail_state_consistent
        else "fail",
        "actions="
        f"{len(actions)}/{readiness.get('manual_action_rows')} "
        f"worklist={len(worklist)}/{readiness.get('worklist_rows')} "
        f"summary={len(summary)}/{readiness.get('summary_rows')} "
        f"fail={readiness.get('fail_rows')}",
        "output/manual_review_worklist/manual_review.html#payload",
    )
    add_check(
        checks,
        "manual_review_has_critical_actions",
        "ok"
        if {"NON_LOW_MANUAL_REVIEW_18", "RULE_REVIEW_QUEUE_200"} == {row.get("action_id") for row in actions}
        and {"non_low_fast_lane", "rule_candidate_queue"}.issubset({row.get("worklist_source") for row in worklist})
        else "fail",
        "actions="
        + ",".join(row.get("action_id", "") for row in actions)
        + " sources="
        + ",".join(sorted({row.get("worklist_source", "") for row in worklist})),
        "output/manual_review_worklist/manual_review_worklist.csv",
    )
    return payload


def validate_catalogue_audit(checks: list[dict], readiness: dict) -> dict:
    text = read_text(CATALOGUE_AUDIT_HTML)
    add_check(
        checks,
        "catalogue_audit_html_exists",
        "ok" if CATALOGUE_AUDIT_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={CATALOGUE_AUDIT_HTML.exists()} bytes={len(text)}",
        "output/catalogue_audit/catalogue_audit.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "catalogue_audit_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/catalogue_audit/catalogue_audit.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    missing_rows = payload.get("missingRows") or []
    conflict_rows = payload.get("conflictRows") or []
    add_check(
        checks,
        "catalogue_audit_status_matches_json",
        "ok"
        if embedded.get("status") == readiness.get("status")
        and embedded.get("ready") == readiness.get("ready")
        else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/catalogue_audit/catalogue_audit.html#payload",
    )
    add_check(
        checks,
        "catalogue_audit_row_counts",
        "ok"
        if len(missing_rows) == to_int(readiness.get("missing_links"))
        and len(conflict_rows) == to_int(readiness.get("conflict_links"))
        and to_int(readiness.get("source_missing_rows")) == 0
        else "fail",
        "missing_html="
        f"{len(missing_rows)} missing_json={readiness.get('missing_links')} "
        f"conflict_html={len(conflict_rows)} conflict_json={readiness.get('conflict_links')} "
        f"source_missing={readiness.get('source_missing_rows')}",
        "output/catalogue_audit/catalogue_audit.html#payload",
    )
    return payload


def validate_catalogue_sync(checks: list[dict], readiness: dict) -> dict:
    text = read_text(CATALOGUE_SYNC_HTML)
    add_check(
        checks,
        "catalogue_sync_html_exists",
        "ok" if CATALOGUE_SYNC_HTML.exists() and len(text) > 5000 else "fail",
        f"exists={CATALOGUE_SYNC_HTML.exists()} bytes={len(text)}",
        "output/catalogue_sync_preflight/catalogue_sync_preflight.html",
    )
    payload = extract_json_script(text, "payload")
    add_check(
        checks,
        "catalogue_sync_payload_parse",
        "ok" if payload else "fail",
        f"keys={len(payload) if isinstance(payload, dict) else 0}",
        "output/catalogue_sync_preflight/catalogue_sync_preflight.html#payload",
    )
    if not payload:
        return {}

    embedded = payload.get("readiness") or {}
    commands = payload.get("commands") or []
    checklist = payload.get("checklist") or []
    plan_rows = payload.get("planRows") or []
    execute_rows = [row for row in commands if row.get("stage") == "execute_catalogue_sync"]
    execute = execute_rows[0] if execute_rows else {}
    add_check(
        checks,
        "catalogue_sync_status_matches_json",
        "ok" if embedded.get("status") == readiness.get("status") and embedded.get("ready") == readiness.get("ready") else "fail",
        f"html={embedded.get('status')} json={readiness.get('status')}",
        "output/catalogue_sync_preflight/catalogue_sync_preflight.html#payload",
    )
    add_check(
        checks,
        "catalogue_sync_command_guarded",
        "ok"
        if execute.get("writes_catalogue") == "yes"
        and execute.get("requires_confirmation") == "yes"
        and execute.get("command") == readiness.get("default_command")
        else "fail",
        f"writes={execute.get('writes_catalogue')} confirm={execute.get('requires_confirmation')} command={execute.get('command')}",
        "output/catalogue_sync_preflight/catalogue_sync_commands.csv",
    )
    add_check(
        checks,
        "catalogue_sync_checklist_no_fail",
        "ok" if not [row for row in checklist if row.get("status") == "fail"] and readiness.get("guard_fail_rows") == 0 else "fail",
        f"html_fail={sum(1 for row in checklist if row.get('status') == 'fail')} json_fail={readiness.get('guard_fail_rows')}",
        "output/catalogue_sync_preflight/catalogue_sync_checklist.csv",
    )
    add_check(
        checks,
        "catalogue_sync_plan_preview_present",
        "ok" if len(plan_rows) == min(1000, to_int(readiness.get("planned_link_rows"))) else "fail",
        f"preview={len(plan_rows)} planned={readiness.get('planned_link_rows')}",
        "output/catalogue_sync_preflight/catalogue_sync_plan.csv",
    )
    return payload


def is_safe_rag_runtime_block(readiness: dict, expected_status: str) -> bool:
    """Accept a deliberately suppressed RAG command when its interpreter probe failed."""
    return (
        readiness.get("status") == expected_status
        and readiness.get("ready") is False
        and readiness.get("python_ready") is False
        and to_int(readiness.get("python_probe_returncode")) != 0
        and bool(str(readiness.get("python_probe_detail", "")).strip())
        and not str(readiness.get("default_command", "")).strip()
    )


def validate_output_references(checks: list[dict], payloads: dict[str, Any]) -> None:
    references = sorted(collect_references(payloads))
    missing = []
    for ref in references:
        path = resolve_reference(ref)
        if path and not path.exists():
            missing.append(ref)
    add_check(
        checks,
        "embedded_output_references_exist",
        "ok" if not missing else "fail",
        f"references={len(references)} missing={len(missing)} sample={'; '.join(missing[:8])}",
        "embedded JSON payloads",
    )


def collect_references(value: Any) -> set[str]:
    refs: set[str] = set()
    if isinstance(value, dict):
        for child in value.values():
            refs.update(collect_references(child))
    elif isinstance(value, list):
        for child in value:
            refs.update(collect_references(child))
    elif isinstance(value, str):
        text = value.strip()
        if should_check_reference(text):
            refs.add(text)
    return refs


def should_check_reference(text: str) -> bool:
    if not text or text.startswith(("http://", "https://", "data:", "#")):
        return False
    if any(ch.isspace() for ch in text):
        return False
    if any(ch in text for ch in "*[]{}"):
        return False
    suffix = Path(text.split("?", 1)[0]).suffix.lower()
    if suffix not in CHECKABLE_SUFFIXES:
        return False
    return "/" in text or text.startswith("output/")


def resolve_reference(ref: str) -> Path | None:
    ref = ref.split("?", 1)[0]
    path = Path(ref)
    if path.is_absolute():
        return path
    if ref.startswith("output/"):
        return BASE_DIR / ref
    return OUTPUT_DIR / ref


def extract_json_script(text: str, script_id: str) -> dict:
    pattern = re.compile(
        rf'<script[^>]*id=["\']{re.escape(script_id)}["\'][^>]*>(.*?)</script>',
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        return {}
    raw = html.unescape(match.group(1).strip())
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def read_text(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def build_index(checks: list[dict]) -> list[dict]:
    rows = [
        {"file": "static_view_validation_readiness.json", "rows": 1, "description": "Machine-readable static view validation status."},
        {"file": "static_view_validation_checks.csv", "rows": len(checks), "description": "All static view validation checks."},
        {"file": "static_view_validation_report.md", "rows": 1, "description": "Human-readable static view validation report."},
    ]
    rows.append({"file": "static_view_validation_index.csv", "rows": len(rows) + 1, "description": "Index for static view validation artifacts."})
    return rows


def write_report(path: Path, readiness: dict, checks: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# Static View Validation",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- generation_id: {readiness.get('generation_id', '')}",
        f"- status: {readiness['status']}",
        f"- checks: {readiness['check_rows']:,}",
        f"- ok/warn/fail: {readiness['ok_rows']:,}/{readiness['warn_rows']:,}/{readiness['fail_rows']:,}",
        "",
        "## Checks",
        "",
        "| Check | Status | Detail | Source |",
        "|---|---|---|---|",
    ]
    for row in checks:
        lines.append(f"| `{row['name']}` | `{row['status']}` | {row['detail']} | {row['source']} |")
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def add_check(checks: list[dict], name: str, status: str, detail: str, source: str) -> None:
    checks.append({"name": name, "status": status, "detail": detail, "source": source})


if __name__ == "__main__":
    main()
