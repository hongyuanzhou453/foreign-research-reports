#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
外资研报库健康检查。

只读检查 raw PDF、正式 JSONL、Dashboard、诊断 CSV、RAG DB 与
output-vs-DB 元数据一致性。报告写入 output/health/，不修改 PDF 或 DB。
"""

from __future__ import annotations

import argparse
import ast
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path

from lib.generation import current_generation_id, inspect_generation_contract
from lib.integrity import protected_summary_stats
from lib.io_utils import count_pdfs as count_pdfs_under
from lib.io_utils import read_csv_rows, write_csv, write_json
from lib.paths import BASE_DIR, DB_PATH, OUTPUT_DIR, YEARS

HEALTH_DIR = OUTPUT_DIR / "health"
RULE_CANDIDATES_INDEX = OUTPUT_DIR / "rule_candidates" / "rule_candidates_index.csv"
RULE_REVIEW_QUEUE = OUTPUT_DIR / "rule_candidates" / "rule_candidate_review_queue.csv"
APPROVED_RULE_CANDIDATES = OUTPUT_DIR / "rule_candidates" / "approved_rule_candidates.csv"
RULE_REVIEW_SUMMARY = OUTPUT_DIR / "rule_candidates" / "rule_review_summary.csv"
P2_RULE_PLAN_DIR = OUTPUT_DIR / "p2_rule_plan"
P2_READINESS_JSON = P2_RULE_PLAN_DIR / "p2_readiness.json"
P2_ACTIONS_CSV = P2_RULE_PLAN_DIR / "approved_rule_actions.csv"
P2_FAST_LANE_DIR = OUTPUT_DIR / "p2_fast_lane_preview"
P2_FAST_LANE_READINESS = P2_FAST_LANE_DIR / "p2_readiness.json"
P2_FAST_LANE_ACTIONS = P2_FAST_LANE_DIR / "approved_rule_actions.csv"
FAST_LANE_APPROVAL_DIR = OUTPUT_DIR / "fast_lane_approval_preview"
FAST_LANE_APPROVAL_READINESS = FAST_LANE_APPROVAL_DIR / "fast_lane_approval_readiness.json"
FAST_LANE_APPROVAL_DECISIONS = FAST_LANE_APPROVAL_DIR / "fast_lane_approved_decisions_preview.csv"
FAST_LANE_APPROVAL_INDEX = FAST_LANE_APPROVAL_DIR / "fast_lane_approval_index.csv"
FAST_LANE_APPROVAL_REPORT = FAST_LANE_APPROVAL_DIR / "fast_lane_approval_preview.md"
FAST_LANE_APPROVAL_HTML = FAST_LANE_APPROVAL_DIR / "fast_lane_approval_review.html"
FAST_LANE_APPROVAL_IMPORT_READINESS = FAST_LANE_APPROVAL_DIR / "import_plan" / "import_readiness.json"
FAST_LANE_APPROVAL_IMPORT_PLAN = FAST_LANE_APPROVAL_DIR / "import_plan" / "merge_plan.csv"
FAST_LANE_APPROVAL_IMPORT_ISSUES = FAST_LANE_APPROVAL_DIR / "import_plan" / "validation_issues.csv"
FAST_LANE_APPROVAL_P2_READINESS = FAST_LANE_APPROVAL_DIR / "p2_actions" / "p2_readiness.json"
FAST_LANE_APPROVAL_P2_ACTIONS = FAST_LANE_APPROVAL_DIR / "p2_actions" / "approved_rule_actions.csv"
FAST_LANE_APPROVAL_P2_PLAN = FAST_LANE_APPROVAL_DIR / "p2_actions" / "p2_rule_plan.md"
FAST_LANE_RISK_DIR = OUTPUT_DIR / "fast_lane_risk_audit"
FAST_LANE_RISK_READINESS = FAST_LANE_RISK_DIR / "fast_lane_risk_audit_readiness.json"
FAST_LANE_RISK_AUDIT = FAST_LANE_RISK_DIR / "fast_lane_risk_audit.csv"
FAST_LANE_RISK_SUMMARY = FAST_LANE_RISK_DIR / "fast_lane_risk_summary.csv"
FAST_LANE_RISK_REPORT = FAST_LANE_RISK_DIR / "fast_lane_risk_audit.md"
FAST_LANE_RISK_HTML = FAST_LANE_RISK_DIR / "fast_lane_risk_audit.html"
FAST_LANE_RISK_GATED_DIR = OUTPUT_DIR / "fast_lane_risk_gated_preview"
FAST_LANE_RISK_GATED_READINESS = FAST_LANE_RISK_GATED_DIR / "risk_gated_readiness.json"
FAST_LANE_RISK_GATED_INDEX = FAST_LANE_RISK_GATED_DIR / "risk_gated_index.csv"
FAST_LANE_RISK_GATED_REPORT = FAST_LANE_RISK_GATED_DIR / "risk_gated_preview.md"
FAST_LANE_RISK_GATED_HTML = FAST_LANE_RISK_GATED_DIR / "risk_gated_preview.html"
FAST_LANE_RISK_GATED_ALL = FAST_LANE_RISK_GATED_DIR / "all_decisions_with_risk.csv"
FAST_LANE_RISK_GATED_LOW = FAST_LANE_RISK_GATED_DIR / "low_risk_decisions_preview.csv"
FAST_LANE_RISK_GATED_MEDIUM = FAST_LANE_RISK_GATED_DIR / "medium_risk_spot_check_decisions.csv"
FAST_LANE_RISK_GATED_HIGH = FAST_LANE_RISK_GATED_DIR / "high_risk_review_first_decisions.csv"
FAST_LANE_RISK_GATED_PLAN = FAST_LANE_RISK_GATED_DIR / "risk_gate_plan.csv"
FAST_LANE_RISK_GATED_LOW_IMPORT_READINESS = FAST_LANE_RISK_GATED_DIR / "low_risk_import_plan" / "import_readiness.json"
FAST_LANE_RISK_GATED_LOW_IMPORT_PLAN = FAST_LANE_RISK_GATED_DIR / "low_risk_import_plan" / "merge_plan.csv"
FAST_LANE_RISK_GATED_LOW_IMPORT_ISSUES = FAST_LANE_RISK_GATED_DIR / "low_risk_import_plan" / "validation_issues.csv"
FAST_LANE_RISK_GATED_LOW_P2_READINESS = FAST_LANE_RISK_GATED_DIR / "low_risk_p2_actions" / "p2_readiness.json"
FAST_LANE_RISK_GATED_LOW_P2_ACTIONS = FAST_LANE_RISK_GATED_DIR / "low_risk_p2_actions" / "approved_rule_actions.csv"
FAST_LANE_RISK_GATED_LOW_P2_PLAN = FAST_LANE_RISK_GATED_DIR / "low_risk_p2_actions" / "p2_rule_plan.md"
FAST_LANE_LOW_RISK_SPOT_DIR = OUTPUT_DIR / "fast_lane_low_risk_spot_check"
FAST_LANE_LOW_RISK_SPOT_READINESS = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check_readiness.json"
FAST_LANE_LOW_RISK_SPOT_INDEX = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check_index.csv"
FAST_LANE_LOW_RISK_SPOT_ALL = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check_all.csv"
FAST_LANE_LOW_RISK_SPOT_SAMPLE = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check_sample.csv"
FAST_LANE_LOW_RISK_SPOT_SUMMARY = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check_summary.csv"
FAST_LANE_LOW_RISK_SPOT_REPORT = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check.md"
FAST_LANE_LOW_RISK_SPOT_HTML = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check.html"
FAST_LANE_LOW_RISK_APPLY_DIR = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight"
FAST_LANE_LOW_RISK_APPLY_READINESS = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_preflight_readiness.json"
FAST_LANE_LOW_RISK_APPLY_INDEX = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_preflight_index.csv"
FAST_LANE_LOW_RISK_APPLY_READY_ROWS = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_ready_rows.csv"
FAST_LANE_LOW_RISK_APPLY_NO_CHANGE_ROWS = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_no_change_rows.csv"
FAST_LANE_LOW_RISK_APPLY_GUARDRAILS = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_guardrails.csv"
FAST_LANE_LOW_RISK_APPLY_REPORT = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_preflight.md"
FAST_LANE_LOW_RISK_APPLY_HTML = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_preflight.html"
FAST_LANE_LOW_RISK_APPLY_IMPORT_READINESS = FAST_LANE_LOW_RISK_APPLY_DIR / "import_plan" / "import_readiness.json"
FAST_LANE_LOW_RISK_APPLY_IMPORT_PLAN = FAST_LANE_LOW_RISK_APPLY_DIR / "import_plan" / "merge_plan.csv"
FAST_LANE_LOW_RISK_APPLY_IMPORT_ISSUES = FAST_LANE_LOW_RISK_APPLY_DIR / "import_plan" / "validation_issues.csv"
FAST_LANE_NON_LOW_DIR = OUTPUT_DIR / "fast_lane_non_low_review"
FAST_LANE_NON_LOW_READINESS = FAST_LANE_NON_LOW_DIR / "non_low_review_readiness.json"
FAST_LANE_NON_LOW_INDEX = FAST_LANE_NON_LOW_DIR / "non_low_review_index.csv"
FAST_LANE_NON_LOW_ALL = FAST_LANE_NON_LOW_DIR / "non_low_review_all.csv"
FAST_LANE_NON_LOW_MEDIUM = FAST_LANE_NON_LOW_DIR / "medium_risk_review.csv"
FAST_LANE_NON_LOW_HIGH = FAST_LANE_NON_LOW_DIR / "high_risk_review.csv"
FAST_LANE_NON_LOW_TEMPLATE = FAST_LANE_NON_LOW_DIR / "non_low_review_decisions_template.csv"
FAST_LANE_NON_LOW_SUMMARY = FAST_LANE_NON_LOW_DIR / "non_low_review_summary.csv"
FAST_LANE_NON_LOW_GUARDRAILS = FAST_LANE_NON_LOW_DIR / "non_low_review_guardrails.csv"
FAST_LANE_NON_LOW_REPORT = FAST_LANE_NON_LOW_DIR / "non_low_review.md"
FAST_LANE_NON_LOW_HTML = FAST_LANE_NON_LOW_DIR / "non_low_review.html"
MANUAL_REVIEW_DIR = OUTPUT_DIR / "manual_review_worklist"
MANUAL_REVIEW_READINESS = MANUAL_REVIEW_DIR / "manual_review_readiness.json"
MANUAL_REVIEW_ACTIONS = MANUAL_REVIEW_DIR / "manual_review_actions.csv"
MANUAL_REVIEW_WORKLIST = MANUAL_REVIEW_DIR / "manual_review_worklist.csv"
MANUAL_REVIEW_SUMMARY = MANUAL_REVIEW_DIR / "manual_review_summary.csv"
MANUAL_REVIEW_INDEX = MANUAL_REVIEW_DIR / "manual_review_index.csv"
MANUAL_REVIEW_REPORT = MANUAL_REVIEW_DIR / "manual_review.md"
MANUAL_REVIEW_HTML = MANUAL_REVIEW_DIR / "manual_review.html"
REVIEW_PACKETS_DIR = OUTPUT_DIR / "review_packets"
REVIEW_PACKET_INDEX = REVIEW_PACKETS_DIR / "review_packet_index.csv"
REVIEW_PACKET_READINESS = REVIEW_PACKETS_DIR / "review_packet_readiness.json"
REVIEW_WORKBENCH = REVIEW_PACKETS_DIR / "review_workbench.html"
REVIEW_DECISIONS_TEMPLATE = REVIEW_PACKETS_DIR / "review_decisions_template.csv"
REVIEW_EVIDENCE_DIR = OUTPUT_DIR / "review_evidence"
REVIEW_EVIDENCE_INDEX = REVIEW_EVIDENCE_DIR / "review_evidence_index.csv"
REVIEW_EVIDENCE_READINESS = REVIEW_EVIDENCE_DIR / "review_evidence_readiness.json"
REVIEW_EVIDENCE_SUMMARY = REVIEW_EVIDENCE_DIR / "review_evidence_summary.csv"
REVIEW_EVIDENCE_SAMPLES = REVIEW_EVIDENCE_DIR / "review_evidence_samples.csv"
REVIEW_PREFILL_HINTS = REVIEW_EVIDENCE_DIR / "review_prefill_hints.csv"
REVIEW_FAST_LANE = REVIEW_EVIDENCE_DIR / "review_fast_lane.csv"
REVIEW_FAST_LANE_MD = REVIEW_EVIDENCE_DIR / "review_fast_lane.md"
REVIEW_FAST_LANE_DRAFT = REVIEW_EVIDENCE_DIR / "fast_lane_decisions_draft.csv"
REVIEW_FAST_LANE_DRAFT_MD = REVIEW_EVIDENCE_DIR / "fast_lane_decisions_draft.md"
REVIEW_IMPORT_DIR = OUTPUT_DIR / "review_decision_import"
REVIEW_IMPORT_READINESS = REVIEW_IMPORT_DIR / "import_readiness.json"
REVIEW_IMPORT_PLAN = REVIEW_IMPORT_DIR / "merge_plan.csv"
REFRESH_SUMMARY_JSON = OUTPUT_DIR / "refresh" / "last_refresh.json"
POST_SUMMARY_JSON = OUTPUT_DIR / "refresh" / "post_summary_commands.json"
POST_SUMMARY_MD = OUTPUT_DIR / "refresh" / "post_summary_commands.md"
ARTIFACT_MANIFEST_JSON = OUTPUT_DIR / "manifest" / "artifact_manifest.json"
ARTIFACT_MANIFEST_CSV = OUTPUT_DIR / "manifest" / "artifact_manifest.csv"
STATIC_VIEW_DIR = OUTPUT_DIR / "static_view_validation"
STATIC_VIEW_READINESS = STATIC_VIEW_DIR / "static_view_validation_readiness.json"
STATIC_VIEW_CHECKS = STATIC_VIEW_DIR / "static_view_validation_checks.csv"
STATIC_VIEW_REPORT = STATIC_VIEW_DIR / "static_view_validation_report.md"
STATIC_VIEW_INDEX = STATIC_VIEW_DIR / "static_view_validation_index.csv"
PROJECT_STATUS_DIR = OUTPUT_DIR / "project_status"
PROJECT_STATUS_READINESS = PROJECT_STATUS_DIR / "project_status_readiness.json"
PROJECT_STATUS_HTML = PROJECT_STATUS_DIR / "project_status.html"
PROJECT_STATUS_REPORT = PROJECT_STATUS_DIR / "project_status.md"
PROJECT_STATUS_SCORECARD = PROJECT_STATUS_DIR / "project_status_scorecard.csv"
PROJECT_STATUS_ROADMAP = PROJECT_STATUS_DIR / "project_status_roadmap.csv"
PROJECT_STATUS_CONFIRMATIONS = PROJECT_STATUS_DIR / "project_status_confirmations.csv"
PROJECT_STATUS_INDEX = PROJECT_STATUS_DIR / "project_status_index.csv"
ARCHITECTURE_AUDIT_DIR = OUTPUT_DIR / "architecture_audit"
ARCHITECTURE_AUDIT_READINESS = ARCHITECTURE_AUDIT_DIR / "architecture_audit_readiness.json"
ARCHITECTURE_AUDIT_PHASES = ARCHITECTURE_AUDIT_DIR / "architecture_phase_readiness.csv"
ARCHITECTURE_AUDIT_SCRIPTS = ARCHITECTURE_AUDIT_DIR / "architecture_script_inventory.csv"
ARCHITECTURE_AUDIT_CONFIG = ARCHITECTURE_AUDIT_DIR / "architecture_config_inventory.csv"
ARCHITECTURE_AUDIT_CONFIG_TARGETS = ARCHITECTURE_AUDIT_DIR / "architecture_config_targets.csv"
ARCHITECTURE_AUDIT_REFRESH = ARCHITECTURE_AUDIT_DIR / "architecture_refresh_commands.csv"
ARCHITECTURE_AUDIT_RECOMMENDATIONS = ARCHITECTURE_AUDIT_DIR / "architecture_recommendations.csv"
ARCHITECTURE_AUDIT_INDEX = ARCHITECTURE_AUDIT_DIR / "architecture_audit_index.csv"
ARCHITECTURE_AUDIT_REPORT = ARCHITECTURE_AUDIT_DIR / "architecture_audit.md"
ARCHITECTURE_AUDIT_HTML = ARCHITECTURE_AUDIT_DIR / "architecture_audit.html"
CONFIG_CONTRACTS_DIR = OUTPUT_DIR / "config_contracts"
CONFIG_CONTRACTS_READINESS = CONFIG_CONTRACTS_DIR / "config_contracts_readiness.json"
CONFIG_CONTRACT_CHECKS = CONFIG_CONTRACTS_DIR / "config_contract_checks.csv"
CONFIG_CONTRACT_SHAPES = CONFIG_CONTRACTS_DIR / "config_runtime_shapes.csv"
CONFIG_CONTRACT_GOLDEN = CONFIG_CONTRACTS_DIR / "classification_golden_samples.csv"
CONFIG_CONTRACT_INDEX = CONFIG_CONTRACTS_DIR / "config_contracts_index.csv"
CONFIG_CONTRACT_REPORT = CONFIG_CONTRACTS_DIR / "config_contracts.md"
CONFIRMATION_IMPACT_DIR = OUTPUT_DIR / "confirmation_impact"
CONFIRMATION_IMPACT_READINESS = CONFIRMATION_IMPACT_DIR / "confirmation_impact_readiness.json"
CONFIRMATION_IMPACT_HTML = CONFIRMATION_IMPACT_DIR / "confirmation_impact.html"
CONFIRMATION_IMPACT_REPORT = CONFIRMATION_IMPACT_DIR / "confirmation_impact.md"
CONFIRMATION_ACTIONS = CONFIRMATION_IMPACT_DIR / "confirmation_actions.csv"
CONFIRMATION_GUARDRAILS = CONFIRMATION_IMPACT_DIR / "confirmation_guardrails.csv"
CONFIRMATION_COMMANDS = CONFIRMATION_IMPACT_DIR / "confirmation_commands.csv"
CONFIRMATION_IMPACT_INDEX = CONFIRMATION_IMPACT_DIR / "confirmation_impact_index.csv"
REDLINE_DIR = OUTPUT_DIR / "redline_actions"
REDLINE_READINESS = REDLINE_DIR / "redline_actions_readiness.json"
REDLINE_ACTIONS = REDLINE_DIR / "redline_actions.csv"
REDLINE_COMMANDS = REDLINE_DIR / "redline_commands.csv"
REDLINE_GUARDRAILS = REDLINE_DIR / "redline_guardrails.csv"
REDLINE_REPORT = REDLINE_DIR / "redline_actions.md"
REDLINE_HTML = REDLINE_DIR / "redline_actions.html"
REDLINE_INDEX = REDLINE_DIR / "redline_actions_index.csv"
NEXT_ACTIONS_DIR = OUTPUT_DIR / "next_actions"
NEXT_ACTIONS_READINESS = NEXT_ACTIONS_DIR / "next_actions_readiness.json"
NEXT_ACTIONS_CSV = NEXT_ACTIONS_DIR / "next_actions.csv"
NEXT_ACTIONS_CHECKS = NEXT_ACTIONS_DIR / "next_actions_checks.csv"
NEXT_ACTIONS_INDEX = NEXT_ACTIONS_DIR / "next_actions_index.csv"
NEXT_ACTIONS_REPORT = NEXT_ACTIONS_DIR / "next_actions.md"
NEXT_ACTIONS_HTML = NEXT_ACTIONS_DIR / "next_actions.html"
CATALOGUE_AUDIT_DIR = OUTPUT_DIR / "catalogue_audit"
CATALOGUE_AUDIT_READINESS = CATALOGUE_AUDIT_DIR / "catalogue_audit_readiness.json"
CATALOGUE_AUDIT_EXPECTED = CATALOGUE_AUDIT_DIR / "catalogue_expected_links.csv"
CATALOGUE_AUDIT_MISSING = CATALOGUE_AUDIT_DIR / "catalogue_missing_links.csv"
CATALOGUE_AUDIT_CONFLICTS = CATALOGUE_AUDIT_DIR / "catalogue_conflicts.csv"
CATALOGUE_AUDIT_SUMMARY = CATALOGUE_AUDIT_DIR / "catalogue_summary_by_year_industry.csv"
CATALOGUE_AUDIT_CHECKS = CATALOGUE_AUDIT_DIR / "catalogue_audit_checks.csv"
CATALOGUE_AUDIT_INDEX = CATALOGUE_AUDIT_DIR / "catalogue_audit_index.csv"
CATALOGUE_AUDIT_REPORT = CATALOGUE_AUDIT_DIR / "catalogue_audit.md"
CATALOGUE_AUDIT_HTML = CATALOGUE_AUDIT_DIR / "catalogue_audit.html"
CATALOGUE_SYNC_DIR = OUTPUT_DIR / "catalogue_sync_preflight"
CATALOGUE_SYNC_READINESS = CATALOGUE_SYNC_DIR / "catalogue_sync_preflight_readiness.json"
CATALOGUE_SYNC_COMMANDS = CATALOGUE_SYNC_DIR / "catalogue_sync_commands.csv"
CATALOGUE_SYNC_CHECKLIST = CATALOGUE_SYNC_DIR / "catalogue_sync_checklist.csv"
CATALOGUE_SYNC_PLAN = CATALOGUE_SYNC_DIR / "catalogue_sync_plan.csv"
CATALOGUE_SYNC_INDEX = CATALOGUE_SYNC_DIR / "catalogue_sync_preflight_index.csv"
CATALOGUE_SYNC_REPORT = CATALOGUE_SYNC_DIR / "catalogue_sync_preflight.md"
CATALOGUE_SYNC_HTML = CATALOGUE_SYNC_DIR / "catalogue_sync_preflight.html"
RAG_SYNC_DIR = OUTPUT_DIR / "rag_sync_plan"
RAG_SYNC_READINESS = RAG_SYNC_DIR / "sync_metadata_readiness.json"
RAG_SYNC_INDEX = RAG_SYNC_DIR / "sync_metadata_index.csv"
RAG_SYNC_REPORT = RAG_SYNC_DIR / "sync_metadata_report.md"
RAG_SYNC_SUMMARY = RAG_SYNC_DIR / "sync_metadata_summary.csv"
RAG_SYNC_UPDATES = RAG_SYNC_DIR / "sync_metadata_updates.csv"
RAG_SYNC_CLASSIFICATION_CHANGES = RAG_SYNC_DIR / "sync_metadata_classification_changes.csv"
RAG_SYNC_FIELD_CHANGES = RAG_SYNC_DIR / "sync_metadata_field_changes.csv"
RAG_SYNC_MISSING = RAG_SYNC_DIR / "sync_metadata_missing_in_db.csv"
RAG_TEXT_COVERAGE_DIR = OUTPUT_DIR / "rag_text_coverage"
RAG_TEXT_COVERAGE_READINESS = RAG_TEXT_COVERAGE_DIR / "rag_text_coverage_readiness.json"
RAG_TEXT_COVERAGE_INDEX = RAG_TEXT_COVERAGE_DIR / "rag_text_coverage_index.csv"
RAG_TEXT_COVERAGE_REPORT = RAG_TEXT_COVERAGE_DIR / "rag_text_coverage_report.md"
RAG_TEXT_MISSING = RAG_TEXT_COVERAGE_DIR / "rag_text_missing.csv"
RAG_TEXT_EXISTING = RAG_TEXT_COVERAGE_DIR / "rag_text_existing.csv"
RAG_TEXT_PRIORITY = RAG_TEXT_COVERAGE_DIR / "rag_text_priority_queue.csv"
RAG_TEXT_IMAGE = RAG_TEXT_COVERAGE_DIR / "rag_text_image_pdf.csv"
RAG_TEXT_BY_YEAR = RAG_TEXT_COVERAGE_DIR / "rag_text_coverage_by_year.csv"
RAG_TEXT_BY_INDUSTRY = RAG_TEXT_COVERAGE_DIR / "rag_text_coverage_by_industry.csv"
RAG_TEXT_BY_BROKER = RAG_TEXT_COVERAGE_DIR / "rag_text_coverage_by_broker.csv"
RAG_EXTRACT_DIR = OUTPUT_DIR / "rag_extract_plan"
RAG_EXTRACT_READINESS = RAG_EXTRACT_DIR / "rag_extract_plan_readiness.json"
RAG_EXTRACT_INDEX = RAG_EXTRACT_DIR / "rag_extract_plan_index.csv"
RAG_EXTRACT_REPORT = RAG_EXTRACT_DIR / "rag_extract_plan_report.md"
RAG_EXTRACT_REVIEW_HTML = RAG_EXTRACT_DIR / "rag_extract_review.html"
RAG_EXTRACT_NEXT_2026_100 = RAG_EXTRACT_DIR / "extract_next_2026_100.csv"
RAG_EXTRACT_NEXT_2026_500 = RAG_EXTRACT_DIR / "extract_next_2026_500.csv"
RAG_EXTRACT_NEXT_2025_100 = RAG_EXTRACT_DIR / "extract_next_2025_100.csv"
RAG_EXTRACT_NEXT_2025_500 = RAG_EXTRACT_DIR / "extract_next_2025_500.csv"
RAG_EXTRACT_PRIORITY = RAG_EXTRACT_DIR / "extract_priority_top1000.csv"
RAG_EXTRACT_YEAR_COMMANDS = RAG_EXTRACT_DIR / "extract_year_commands.csv"
RAG_EXTRACT_INDUSTRY = RAG_EXTRACT_DIR / "extract_industry_backlog.csv"
RAG_EXTRACT_PREFLIGHT_DIR = OUTPUT_DIR / "rag_extract_preflight"
RAG_EXTRACT_PREFLIGHT_READINESS = RAG_EXTRACT_PREFLIGHT_DIR / "rag_extract_preflight_readiness.json"
RAG_EXTRACT_PREFLIGHT_INDEX = RAG_EXTRACT_PREFLIGHT_DIR / "rag_extract_preflight_index.csv"
RAG_EXTRACT_PREFLIGHT_REPORT = RAG_EXTRACT_PREFLIGHT_DIR / "rag_extract_preflight_report.md"
RAG_EXTRACT_PREFLIGHT_HTML = RAG_EXTRACT_PREFLIGHT_DIR / "rag_extract_preflight.html"
RAG_EXTRACT_PREFLIGHT_SUMMARY = RAG_EXTRACT_PREFLIGHT_DIR / "rag_extract_preflight_summary.csv"
RAG_EXTRACT_PREFLIGHT_GUARDRAILS = RAG_EXTRACT_PREFLIGHT_DIR / "rag_extract_preflight_guardrails.csv"
RAG_EXTRACT_PREFLIGHT_ISSUES = RAG_EXTRACT_PREFLIGHT_DIR / "rag_extract_preflight_issues.csv"
RAG_EXTRACT_PREFLIGHT_2026_100 = RAG_EXTRACT_PREFLIGHT_DIR / "preflight_next_2026_100.csv"
RAG_EXTRACT_PREFLIGHT_2026_500 = RAG_EXTRACT_PREFLIGHT_DIR / "preflight_next_2026_500.csv"
RAG_EXTRACT_PREFLIGHT_2025_100 = RAG_EXTRACT_PREFLIGHT_DIR / "preflight_next_2025_100.csv"
RAG_EXTRACT_PREFLIGHT_2025_500 = RAG_EXTRACT_PREFLIGHT_DIR / "preflight_next_2025_500.csv"
RAG_EXECUTION_DIR = OUTPUT_DIR / "rag_execution_packet"
RAG_EXECUTION_READINESS = RAG_EXECUTION_DIR / "rag_execution_packet_readiness.json"
RAG_EXECUTION_COMMANDS = RAG_EXECUTION_DIR / "rag_execution_commands.csv"
RAG_EXECUTION_CHECKLIST = RAG_EXECUTION_DIR / "rag_execution_checklist.csv"
RAG_EXECUTION_INDEX = RAG_EXECUTION_DIR / "rag_execution_packet_index.csv"
RAG_EXECUTION_REPORT = RAG_EXECUTION_DIR / "rag_execution_packet.md"
RAG_EXECUTION_HTML = RAG_EXECUTION_DIR / "rag_execution_packet.html"
META_FIELDS = [
    "filename",
    "year",
    "broker",
    "broker_raw",
    "date",
    "topic",
    "company_name",
    "stock_code",
    "industry_l1",
    "industry_l2",
    "is_industry_report",
    "rating",
    "rating_action",
]
LIB_ADOPTION_HELPER_NAMES = {
    "clean",
    "count_pdfs",
    "load_meta_jsonl",
    "protected_summary_stats",
    "read_csv",
    "read_csv_rows",
    "read_json",
    "relative_to_output",
    "resolve_workspace_path",
    "scan_pdfs",
    "to_int",
    "valid_sha256",
    "write_csv",
    "write_csv_auto",
    "write_json",
}
LIB_ADOPTION_ALLOWED_LOCAL_DEFS = {
    ("build_catalogue_sync_preflight.py", "read_json"): "preserves missing/invalid JSON as error payload",
    ("build_catalogue_sync_preflight.py", "count_pdfs"): "returns year-keyed catalogue preflight snapshot",
    ("build_rag_execution_packet.py", "count_pdfs"): "returns year-keyed RAG execution baseline",
    ("build_rag_extract_plan.py", "read_csv"): "requires input CSV and raises FileNotFoundError",
    ("build_review_packets.py", "read_json"): "preserves JSON decode errors for readiness context",
    ("validate_library.py", "count_pdfs"): "returns year-keyed health Counter",
}
LIB_REQUIRED_FILES = [
    BASE_DIR / "lib" / "__init__.py",
    BASE_DIR / "lib" / "paths.py",
    BASE_DIR / "lib" / "io_utils.py",
    BASE_DIR / "lib" / "integrity.py",
    BASE_DIR / "lib" / "config_loader.py",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate derived research-library artifacts.")
    parser.add_argument("--dry-run", action="store_true", help="Run checks without writing output/health artifacts.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    write_output = not args.dry_run
    if write_output:
        HEALTH_DIR.mkdir(parents=True, exist_ok=True)

    pdf_counts = count_pdfs()
    meta_rows = load_meta(write_output=write_output)
    meta_counts = Counter(row["year"] for row in meta_rows.values())
    diagnostics = read_diagnostics_index()
    rule_candidates = read_rule_candidates_index()
    rule_review_queue = read_csv_rows(RULE_REVIEW_QUEUE)
    review_decisions_template = read_csv_rows(REVIEW_DECISIONS_TEMPLATE)
    approved_rule_candidates = read_csv_rows(APPROVED_RULE_CANDIDATES)
    rule_review_summary = read_csv_rows(RULE_REVIEW_SUMMARY)
    p2_rule_plan = read_json_payload(P2_READINESS_JSON)
    p2_fast_lane_preview = read_json_payload(P2_FAST_LANE_READINESS)
    fast_lane_approval_preview = read_json_payload(FAST_LANE_APPROVAL_READINESS)
    fast_lane_risk_audit = read_json_payload(FAST_LANE_RISK_READINESS)
    fast_lane_risk_gated_preview = read_json_payload(FAST_LANE_RISK_GATED_READINESS)
    fast_lane_low_risk_spot_check = read_json_payload(FAST_LANE_LOW_RISK_SPOT_READINESS)
    fast_lane_low_risk_apply_preflight = read_json_payload(FAST_LANE_LOW_RISK_APPLY_READINESS)
    fast_lane_non_low_review = read_json_payload(FAST_LANE_NON_LOW_READINESS)
    manual_review_worklist = read_json_payload(MANUAL_REVIEW_READINESS)
    manual_review_actions = read_csv_rows(MANUAL_REVIEW_ACTIONS)
    manual_review_rows = read_csv_rows(MANUAL_REVIEW_WORKLIST)
    manual_review_summary = read_csv_rows(MANUAL_REVIEW_SUMMARY)
    review_packet_index = read_csv_rows(REVIEW_PACKET_INDEX)
    review_packet_readiness = read_json_payload(REVIEW_PACKET_READINESS)
    review_workbench = inspect_review_workbench()
    review_evidence_index = read_csv_rows(REVIEW_EVIDENCE_INDEX)
    review_evidence_readiness = read_json_payload(REVIEW_EVIDENCE_READINESS)
    review_import = read_json_payload(REVIEW_IMPORT_READINESS)
    refresh_summary = read_json_payload(REFRESH_SUMMARY_JSON)
    post_summary = read_json_payload(POST_SUMMARY_JSON)
    artifact_manifest = read_json_payload(ARTIFACT_MANIFEST_JSON)
    static_view_validation = read_json_payload(STATIC_VIEW_READINESS)
    static_view_checks = read_csv_rows(STATIC_VIEW_CHECKS)
    project_status = read_json_payload(PROJECT_STATUS_READINESS)
    project_status_scorecard = read_csv_rows(PROJECT_STATUS_SCORECARD)
    project_status_roadmap = read_csv_rows(PROJECT_STATUS_ROADMAP)
    project_status_confirmations = read_csv_rows(PROJECT_STATUS_CONFIRMATIONS)
    architecture_audit = read_json_payload(ARCHITECTURE_AUDIT_READINESS)
    architecture_audit_phases = read_csv_rows(ARCHITECTURE_AUDIT_PHASES)
    architecture_audit_scripts = read_csv_rows(ARCHITECTURE_AUDIT_SCRIPTS)
    architecture_audit_config = read_csv_rows(ARCHITECTURE_AUDIT_CONFIG)
    architecture_audit_config_targets = read_csv_rows(ARCHITECTURE_AUDIT_CONFIG_TARGETS)
    architecture_audit_refresh = read_csv_rows(ARCHITECTURE_AUDIT_REFRESH)
    architecture_audit_recommendations = read_csv_rows(ARCHITECTURE_AUDIT_RECOMMENDATIONS)
    config_contracts = read_json_payload(CONFIG_CONTRACTS_READINESS)
    config_contract_checks = read_csv_rows(CONFIG_CONTRACT_CHECKS)
    config_contract_shapes = read_csv_rows(CONFIG_CONTRACT_SHAPES)
    config_contract_golden = read_csv_rows(CONFIG_CONTRACT_GOLDEN)
    confirmation_impact = read_json_payload(CONFIRMATION_IMPACT_READINESS)
    confirmation_actions = read_csv_rows(CONFIRMATION_ACTIONS)
    confirmation_guardrails = read_csv_rows(CONFIRMATION_GUARDRAILS)
    confirmation_commands = read_csv_rows(CONFIRMATION_COMMANDS)
    redline_actions = read_json_payload(REDLINE_READINESS)
    redline_action_rows = read_csv_rows(REDLINE_ACTIONS)
    redline_commands = read_csv_rows(REDLINE_COMMANDS)
    redline_guardrails = read_csv_rows(REDLINE_GUARDRAILS)
    next_actions = read_json_payload(NEXT_ACTIONS_READINESS)
    next_action_rows = read_csv_rows(NEXT_ACTIONS_CSV)
    next_action_checks = read_csv_rows(NEXT_ACTIONS_CHECKS)
    catalogue_audit = read_json_payload(CATALOGUE_AUDIT_READINESS)
    catalogue_audit_checks = read_csv_rows(CATALOGUE_AUDIT_CHECKS)
    catalogue_sync_preflight = read_json_payload(CATALOGUE_SYNC_READINESS)
    catalogue_sync_commands = read_csv_rows(CATALOGUE_SYNC_COMMANDS)
    catalogue_sync_checklist = read_csv_rows(CATALOGUE_SYNC_CHECKLIST)
    catalogue_sync_plan = read_csv_rows(CATALOGUE_SYNC_PLAN)
    rag_sync_plan = read_json_payload(RAG_SYNC_READINESS)
    rag_text_coverage = read_json_payload(RAG_TEXT_COVERAGE_READINESS)
    rag_text_coverage_index = read_csv_rows(RAG_TEXT_COVERAGE_INDEX)
    rag_extract_plan = read_json_payload(RAG_EXTRACT_READINESS)
    rag_extract_plan_index = read_csv_rows(RAG_EXTRACT_INDEX)
    rag_extract_preflight = read_json_payload(RAG_EXTRACT_PREFLIGHT_READINESS)
    rag_extract_preflight_index = read_csv_rows(RAG_EXTRACT_PREFLIGHT_INDEX)
    rag_extract_preflight_summary = read_csv_rows(RAG_EXTRACT_PREFLIGHT_SUMMARY)
    rag_extract_preflight_guardrails = read_csv_rows(RAG_EXTRACT_PREFLIGHT_GUARDRAILS)
    rag_execution_packet = read_json_payload(RAG_EXECUTION_READINESS)
    rag_execution_commands = read_csv_rows(RAG_EXECUTION_COMMANDS)
    rag_execution_checklist = read_csv_rows(RAG_EXECUTION_CHECKLIST)
    db_stats, db_rows = read_db()
    consistency = compare_output_to_db(meta_rows, db_rows, write_output=write_output)
    dashboard = inspect_dashboard()
    lib_adoption = inspect_lib_adoption()
    review_id_integrity = {
        "rule_review_queue": review_id_stats(rule_review_queue),
        "review_decisions_template": review_id_stats(review_decisions_template),
    }

    checks = build_checks(
        pdf_counts,
        meta_counts,
        diagnostics,
        rule_candidates,
        rule_review_queue,
        review_decisions_template,
        review_id_integrity,
        approved_rule_candidates,
        rule_review_summary,
        p2_rule_plan,
        p2_fast_lane_preview,
        fast_lane_approval_preview,
        fast_lane_risk_audit,
        fast_lane_risk_gated_preview,
        fast_lane_low_risk_spot_check,
        fast_lane_low_risk_apply_preflight,
        fast_lane_non_low_review,
        manual_review_worklist,
        manual_review_actions,
        manual_review_rows,
        manual_review_summary,
        review_packet_index,
        review_packet_readiness,
        review_workbench,
        review_evidence_index,
        review_evidence_readiness,
        review_import,
        refresh_summary,
        post_summary,
        artifact_manifest,
        static_view_validation,
        static_view_checks,
        project_status,
        project_status_scorecard,
        project_status_roadmap,
        project_status_confirmations,
        architecture_audit,
        architecture_audit_phases,
        architecture_audit_scripts,
        architecture_audit_config,
        architecture_audit_config_targets,
        architecture_audit_refresh,
        architecture_audit_recommendations,
        config_contracts,
        config_contract_checks,
        config_contract_shapes,
        config_contract_golden,
        confirmation_impact,
        confirmation_actions,
        confirmation_guardrails,
        confirmation_commands,
        redline_actions,
        redline_action_rows,
        redline_commands,
        redline_guardrails,
        next_actions,
        next_action_rows,
        next_action_checks,
        catalogue_audit,
        catalogue_audit_checks,
        catalogue_sync_preflight,
        catalogue_sync_commands,
        catalogue_sync_checklist,
        catalogue_sync_plan,
        rag_sync_plan,
        rag_text_coverage,
        rag_text_coverage_index,
        rag_extract_plan,
        rag_extract_plan_index,
        rag_extract_preflight,
        rag_extract_preflight_index,
        rag_extract_preflight_summary,
        rag_extract_preflight_guardrails,
        rag_execution_packet,
        rag_execution_commands,
        rag_execution_checklist,
        db_stats,
        consistency,
        dashboard,
        lib_adoption,
    )
    generation_contract = inspect_generation_contract(
        OUTPUT_DIR,
        expected_generation_id=current_generation_id(),
        exclude_paths=(HEALTH_DIR / "library_health.json",),
    )
    generation_status = generation_contract["status"]
    add_check(
        checks,
        "generation_consistency",
        "ok" if generation_status == "ok" else (
            "warn" if generation_status == "legacy_without_generation" else "fail"
        ),
        "expected="
        f"{generation_contract['expected_generation_id'] or 'legacy'} "
        f"artifacts={generation_contract['artifact_rows']} "
        f"missing={generation_contract['missing_generation_rows']} "
        f"mismatched={generation_contract['mismatched_generation_rows']} "
        f"unreadable={generation_contract['unreadable_rows']}",
    )
    check_statuses = Counter(check["status"] for check in checks)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "check_rows": len(checks),
        "ok_rows": check_statuses.get("ok", 0),
        "warn_rows": check_statuses.get("warn", 0),
        "fail_rows": check_statuses.get("fail", 0),
        "pdf_counts": dict(pdf_counts),
        "metadata_counts": dict(meta_counts),
        "diagnostics": diagnostics,
        "rule_candidates": rule_candidates,
        "rule_review_queue": {"rows": len(rule_review_queue), "path": str(RULE_REVIEW_QUEUE)},
        "review_id_integrity": review_id_integrity,
        "approved_rule_candidates": {
            "rows": len(approved_rule_candidates),
            "exists": APPROVED_RULE_CANDIDATES.exists(),
            "path": str(APPROVED_RULE_CANDIDATES),
        },
        "rule_review_summary": {
            "rows": len(rule_review_summary),
            "path": str(RULE_REVIEW_SUMMARY),
            "overall": first_summary_row(rule_review_summary),
        },
        "p2_rule_plan": {
            "exists": P2_READINESS_JSON.exists(),
            "path": str(P2_READINESS_JSON),
            "actions_file_exists": P2_ACTIONS_CSV.exists(),
            "payload": p2_rule_plan,
        },
        "p2_fast_lane_preview": {
            "exists": P2_FAST_LANE_READINESS.exists(),
            "path": str(P2_FAST_LANE_READINESS),
            "actions_file_exists": P2_FAST_LANE_ACTIONS.exists(),
            "payload": p2_fast_lane_preview,
        },
        "fast_lane_approval_preview": {
            "exists": FAST_LANE_APPROVAL_READINESS.exists(),
            "path": str(FAST_LANE_APPROVAL_READINESS),
            "decisions_exists": FAST_LANE_APPROVAL_DECISIONS.exists(),
            "index_exists": FAST_LANE_APPROVAL_INDEX.exists(),
            "report_exists": FAST_LANE_APPROVAL_REPORT.exists(),
            "html_exists": FAST_LANE_APPROVAL_HTML.exists(),
            "import_plan_exists": FAST_LANE_APPROVAL_IMPORT_PLAN.exists(),
            "import_issues_exists": FAST_LANE_APPROVAL_IMPORT_ISSUES.exists(),
            "p2_actions_exists": FAST_LANE_APPROVAL_P2_ACTIONS.exists(),
            "p2_plan_exists": FAST_LANE_APPROVAL_P2_PLAN.exists(),
            "payload": fast_lane_approval_preview,
        },
        "fast_lane_risk_audit": {
            "exists": FAST_LANE_RISK_READINESS.exists(),
            "path": str(FAST_LANE_RISK_READINESS),
            "audit_exists": FAST_LANE_RISK_AUDIT.exists(),
            "summary_exists": FAST_LANE_RISK_SUMMARY.exists(),
            "report_exists": FAST_LANE_RISK_REPORT.exists(),
            "html_exists": FAST_LANE_RISK_HTML.exists(),
            "payload": fast_lane_risk_audit,
        },
        "fast_lane_risk_gated_preview": {
            "exists": FAST_LANE_RISK_GATED_READINESS.exists(),
            "path": str(FAST_LANE_RISK_GATED_READINESS),
            "index_exists": FAST_LANE_RISK_GATED_INDEX.exists(),
            "report_exists": FAST_LANE_RISK_GATED_REPORT.exists(),
            "html_exists": FAST_LANE_RISK_GATED_HTML.exists(),
            "all_exists": FAST_LANE_RISK_GATED_ALL.exists(),
            "low_exists": FAST_LANE_RISK_GATED_LOW.exists(),
            "medium_exists": FAST_LANE_RISK_GATED_MEDIUM.exists(),
            "high_exists": FAST_LANE_RISK_GATED_HIGH.exists(),
            "gate_plan_exists": FAST_LANE_RISK_GATED_PLAN.exists(),
            "low_import_readiness_exists": FAST_LANE_RISK_GATED_LOW_IMPORT_READINESS.exists(),
            "low_import_plan_exists": FAST_LANE_RISK_GATED_LOW_IMPORT_PLAN.exists(),
            "low_import_issues_exists": FAST_LANE_RISK_GATED_LOW_IMPORT_ISSUES.exists(),
            "low_p2_readiness_exists": FAST_LANE_RISK_GATED_LOW_P2_READINESS.exists(),
            "low_p2_actions_exists": FAST_LANE_RISK_GATED_LOW_P2_ACTIONS.exists(),
            "low_p2_plan_exists": FAST_LANE_RISK_GATED_LOW_P2_PLAN.exists(),
            "payload": fast_lane_risk_gated_preview,
        },
        "fast_lane_low_risk_spot_check": {
            "exists": FAST_LANE_LOW_RISK_SPOT_READINESS.exists(),
            "path": str(FAST_LANE_LOW_RISK_SPOT_READINESS),
            "index_exists": FAST_LANE_LOW_RISK_SPOT_INDEX.exists(),
            "all_exists": FAST_LANE_LOW_RISK_SPOT_ALL.exists(),
            "sample_exists": FAST_LANE_LOW_RISK_SPOT_SAMPLE.exists(),
            "summary_exists": FAST_LANE_LOW_RISK_SPOT_SUMMARY.exists(),
            "report_exists": FAST_LANE_LOW_RISK_SPOT_REPORT.exists(),
            "html_exists": FAST_LANE_LOW_RISK_SPOT_HTML.exists(),
            "payload": fast_lane_low_risk_spot_check,
        },
        "fast_lane_low_risk_apply_preflight": {
            "exists": FAST_LANE_LOW_RISK_APPLY_READINESS.exists(),
            "path": str(FAST_LANE_LOW_RISK_APPLY_READINESS),
            "index_exists": FAST_LANE_LOW_RISK_APPLY_INDEX.exists(),
            "ready_rows_exists": FAST_LANE_LOW_RISK_APPLY_READY_ROWS.exists(),
            "no_change_rows_exists": FAST_LANE_LOW_RISK_APPLY_NO_CHANGE_ROWS.exists(),
            "guardrails_exists": FAST_LANE_LOW_RISK_APPLY_GUARDRAILS.exists(),
            "report_exists": FAST_LANE_LOW_RISK_APPLY_REPORT.exists(),
            "html_exists": FAST_LANE_LOW_RISK_APPLY_HTML.exists(),
            "import_readiness_exists": FAST_LANE_LOW_RISK_APPLY_IMPORT_READINESS.exists(),
            "import_plan_exists": FAST_LANE_LOW_RISK_APPLY_IMPORT_PLAN.exists(),
            "import_issues_exists": FAST_LANE_LOW_RISK_APPLY_IMPORT_ISSUES.exists(),
            "payload": fast_lane_low_risk_apply_preflight,
        },
        "fast_lane_non_low_review": {
            "exists": FAST_LANE_NON_LOW_READINESS.exists(),
            "path": str(FAST_LANE_NON_LOW_READINESS),
            "index_exists": FAST_LANE_NON_LOW_INDEX.exists(),
            "all_exists": FAST_LANE_NON_LOW_ALL.exists(),
            "medium_exists": FAST_LANE_NON_LOW_MEDIUM.exists(),
            "high_exists": FAST_LANE_NON_LOW_HIGH.exists(),
            "template_exists": FAST_LANE_NON_LOW_TEMPLATE.exists(),
            "summary_exists": FAST_LANE_NON_LOW_SUMMARY.exists(),
            "guardrails_exists": FAST_LANE_NON_LOW_GUARDRAILS.exists(),
            "report_exists": FAST_LANE_NON_LOW_REPORT.exists(),
            "html_exists": FAST_LANE_NON_LOW_HTML.exists(),
            "payload": fast_lane_non_low_review,
        },
        "manual_review_worklist": {
            "exists": MANUAL_REVIEW_READINESS.exists(),
            "path": str(MANUAL_REVIEW_READINESS),
            "actions_rows": len(manual_review_actions),
            "worklist_rows": len(manual_review_rows),
            "summary_rows": len(manual_review_summary),
            "actions_exists": MANUAL_REVIEW_ACTIONS.exists(),
            "worklist_exists": MANUAL_REVIEW_WORKLIST.exists(),
            "summary_exists": MANUAL_REVIEW_SUMMARY.exists(),
            "index_exists": MANUAL_REVIEW_INDEX.exists(),
            "report_exists": MANUAL_REVIEW_REPORT.exists(),
            "html_exists": MANUAL_REVIEW_HTML.exists(),
            "payload": manual_review_worklist,
        },
        "review_packets": {
            "exists": REVIEW_PACKET_READINESS.exists(),
            "path": str(REVIEW_PACKET_READINESS),
            "index_rows": len(review_packet_index),
            "workbench_exists": REVIEW_WORKBENCH.exists(),
            "workbench_path": str(REVIEW_WORKBENCH),
            "workbench": review_workbench,
            "decisions_template_exists": REVIEW_DECISIONS_TEMPLATE.exists(),
            "decisions_template_path": str(REVIEW_DECISIONS_TEMPLATE),
            "decisions_template_rows": len(review_decisions_template),
            "payload": review_packet_readiness,
        },
        "review_evidence": {
            "exists": REVIEW_EVIDENCE_READINESS.exists(),
            "path": str(REVIEW_EVIDENCE_READINESS),
            "index_rows": len(review_evidence_index),
            "summary_exists": REVIEW_EVIDENCE_SUMMARY.exists(),
            "samples_exists": REVIEW_EVIDENCE_SAMPLES.exists(),
            "prefill_hints_exists": REVIEW_PREFILL_HINTS.exists(),
            "fast_lane_exists": REVIEW_FAST_LANE.exists(),
            "fast_lane_md_exists": REVIEW_FAST_LANE_MD.exists(),
            "fast_lane_draft_exists": REVIEW_FAST_LANE_DRAFT.exists(),
            "fast_lane_draft_md_exists": REVIEW_FAST_LANE_DRAFT_MD.exists(),
            "payload": review_evidence_readiness,
        },
        "review_import": {
            "exists": REVIEW_IMPORT_READINESS.exists(),
            "path": str(REVIEW_IMPORT_READINESS),
            "merge_plan_exists": REVIEW_IMPORT_PLAN.exists(),
            "payload": review_import,
        },
        "refresh": {
            "exists": REFRESH_SUMMARY_JSON.exists(),
            "path": str(REFRESH_SUMMARY_JSON),
            "payload": refresh_summary,
        },
        "post_summary": {
            "exists": POST_SUMMARY_JSON.exists(),
            "report_exists": POST_SUMMARY_MD.exists(),
            "path": str(POST_SUMMARY_JSON),
            "payload": post_summary,
        },
        "artifact_manifest": {
            "exists": ARTIFACT_MANIFEST_JSON.exists(),
            "path": str(ARTIFACT_MANIFEST_JSON),
            "csv_exists": ARTIFACT_MANIFEST_CSV.exists(),
            "payload": artifact_manifest,
        },
        "static_view_validation": {
            "exists": STATIC_VIEW_READINESS.exists(),
            "path": str(STATIC_VIEW_READINESS),
            "checks_rows": len(static_view_checks),
            "checks_exists": STATIC_VIEW_CHECKS.exists(),
            "report_exists": STATIC_VIEW_REPORT.exists(),
            "index_exists": STATIC_VIEW_INDEX.exists(),
            "payload": static_view_validation,
        },
        "project_status": {
            "exists": PROJECT_STATUS_READINESS.exists(),
            "path": str(PROJECT_STATUS_READINESS),
            "scorecard_rows": len(project_status_scorecard),
            "roadmap_rows": len(project_status_roadmap),
            "confirmation_rows": len(project_status_confirmations),
            "html_exists": PROJECT_STATUS_HTML.exists(),
            "report_exists": PROJECT_STATUS_REPORT.exists(),
            "scorecard_exists": PROJECT_STATUS_SCORECARD.exists(),
            "roadmap_exists": PROJECT_STATUS_ROADMAP.exists(),
            "confirmations_exists": PROJECT_STATUS_CONFIRMATIONS.exists(),
            "index_exists": PROJECT_STATUS_INDEX.exists(),
            "payload": project_status,
        },
        "architecture_audit": {
            "exists": ARCHITECTURE_AUDIT_READINESS.exists(),
            "path": str(ARCHITECTURE_AUDIT_READINESS),
            "phase_rows": len(architecture_audit_phases),
            "script_rows": len(architecture_audit_scripts),
            "config_rows": len(architecture_audit_config),
            "config_target_rows": len(architecture_audit_config_targets),
            "refresh_rows": len(architecture_audit_refresh),
            "recommendation_rows": len(architecture_audit_recommendations),
            "phases_exists": ARCHITECTURE_AUDIT_PHASES.exists(),
            "scripts_exists": ARCHITECTURE_AUDIT_SCRIPTS.exists(),
            "config_exists": ARCHITECTURE_AUDIT_CONFIG.exists(),
            "config_targets_exists": ARCHITECTURE_AUDIT_CONFIG_TARGETS.exists(),
            "refresh_exists": ARCHITECTURE_AUDIT_REFRESH.exists(),
            "recommendations_exists": ARCHITECTURE_AUDIT_RECOMMENDATIONS.exists(),
            "index_exists": ARCHITECTURE_AUDIT_INDEX.exists(),
            "report_exists": ARCHITECTURE_AUDIT_REPORT.exists(),
            "html_exists": ARCHITECTURE_AUDIT_HTML.exists(),
            "payload": architecture_audit,
        },
        "config_contracts": {
            "exists": CONFIG_CONTRACTS_READINESS.exists(),
            "path": str(CONFIG_CONTRACTS_READINESS),
            "checks_rows": len(config_contract_checks),
            "shapes_rows": len(config_contract_shapes),
            "golden_rows": len(config_contract_golden),
            "checks_exists": CONFIG_CONTRACT_CHECKS.exists(),
            "shapes_exists": CONFIG_CONTRACT_SHAPES.exists(),
            "golden_exists": CONFIG_CONTRACT_GOLDEN.exists(),
            "index_exists": CONFIG_CONTRACT_INDEX.exists(),
            "report_exists": CONFIG_CONTRACT_REPORT.exists(),
            "payload": config_contracts,
        },
        "confirmation_impact": {
            "exists": CONFIRMATION_IMPACT_READINESS.exists(),
            "path": str(CONFIRMATION_IMPACT_READINESS),
            "action_rows": len(confirmation_actions),
            "guardrail_rows": len(confirmation_guardrails),
            "command_rows": len(confirmation_commands),
            "html_exists": CONFIRMATION_IMPACT_HTML.exists(),
            "report_exists": CONFIRMATION_IMPACT_REPORT.exists(),
            "actions_exists": CONFIRMATION_ACTIONS.exists(),
            "guardrails_exists": CONFIRMATION_GUARDRAILS.exists(),
            "commands_exists": CONFIRMATION_COMMANDS.exists(),
            "index_exists": CONFIRMATION_IMPACT_INDEX.exists(),
            "payload": confirmation_impact,
        },
        "redline_actions": {
            "exists": REDLINE_READINESS.exists(),
            "path": str(REDLINE_READINESS),
            "action_rows": len(redline_action_rows),
            "command_rows": len(redline_commands),
            "guardrail_rows": len(redline_guardrails),
            "html_exists": REDLINE_HTML.exists(),
            "report_exists": REDLINE_REPORT.exists(),
            "actions_exists": REDLINE_ACTIONS.exists(),
            "commands_exists": REDLINE_COMMANDS.exists(),
            "guardrails_exists": REDLINE_GUARDRAILS.exists(),
            "index_exists": REDLINE_INDEX.exists(),
            "payload": redline_actions,
        },
        "next_actions": {
            "exists": NEXT_ACTIONS_READINESS.exists(),
            "path": str(NEXT_ACTIONS_READINESS),
            "action_rows": len(next_action_rows),
            "checks_rows": len(next_action_checks),
            "actions_exists": NEXT_ACTIONS_CSV.exists(),
            "checks_exists": NEXT_ACTIONS_CHECKS.exists(),
            "index_exists": NEXT_ACTIONS_INDEX.exists(),
            "report_exists": NEXT_ACTIONS_REPORT.exists(),
            "html_exists": NEXT_ACTIONS_HTML.exists(),
            "payload": next_actions,
        },
        "catalogue_audit": {
            "exists": CATALOGUE_AUDIT_READINESS.exists(),
            "path": str(CATALOGUE_AUDIT_READINESS),
            "expected_exists": CATALOGUE_AUDIT_EXPECTED.exists(),
            "missing_exists": CATALOGUE_AUDIT_MISSING.exists(),
            "conflicts_exists": CATALOGUE_AUDIT_CONFLICTS.exists(),
            "summary_exists": CATALOGUE_AUDIT_SUMMARY.exists(),
            "checks_exists": CATALOGUE_AUDIT_CHECKS.exists(),
            "index_exists": CATALOGUE_AUDIT_INDEX.exists(),
            "report_exists": CATALOGUE_AUDIT_REPORT.exists(),
            "html_exists": CATALOGUE_AUDIT_HTML.exists(),
            "checks_rows": len(catalogue_audit_checks),
            "payload": catalogue_audit,
        },
        "catalogue_sync_preflight": {
            "exists": CATALOGUE_SYNC_READINESS.exists(),
            "path": str(CATALOGUE_SYNC_READINESS),
            "commands_exists": CATALOGUE_SYNC_COMMANDS.exists(),
            "checklist_exists": CATALOGUE_SYNC_CHECKLIST.exists(),
            "plan_exists": CATALOGUE_SYNC_PLAN.exists(),
            "index_exists": CATALOGUE_SYNC_INDEX.exists(),
            "report_exists": CATALOGUE_SYNC_REPORT.exists(),
            "html_exists": CATALOGUE_SYNC_HTML.exists(),
            "commands_rows": len(catalogue_sync_commands),
            "checklist_rows": len(catalogue_sync_checklist),
            "plan_rows": len(catalogue_sync_plan),
            "payload": catalogue_sync_preflight,
        },
        "rag_sync_plan": {
            "exists": RAG_SYNC_READINESS.exists(),
            "path": str(RAG_SYNC_READINESS),
            "index_exists": RAG_SYNC_INDEX.exists(),
            "report_exists": RAG_SYNC_REPORT.exists(),
            "summary_exists": RAG_SYNC_SUMMARY.exists(),
            "updates_exists": RAG_SYNC_UPDATES.exists(),
            "classification_changes_exists": RAG_SYNC_CLASSIFICATION_CHANGES.exists(),
            "field_changes_exists": RAG_SYNC_FIELD_CHANGES.exists(),
            "missing_exists": RAG_SYNC_MISSING.exists(),
            "payload": rag_sync_plan,
        },
        "rag_text_coverage": {
            "exists": RAG_TEXT_COVERAGE_READINESS.exists(),
            "path": str(RAG_TEXT_COVERAGE_READINESS),
            "index_rows": len(rag_text_coverage_index),
            "index_exists": RAG_TEXT_COVERAGE_INDEX.exists(),
            "report_exists": RAG_TEXT_COVERAGE_REPORT.exists(),
            "missing_exists": RAG_TEXT_MISSING.exists(),
            "existing_exists": RAG_TEXT_EXISTING.exists(),
            "priority_exists": RAG_TEXT_PRIORITY.exists(),
            "image_exists": RAG_TEXT_IMAGE.exists(),
            "by_year_exists": RAG_TEXT_BY_YEAR.exists(),
            "by_industry_exists": RAG_TEXT_BY_INDUSTRY.exists(),
            "by_broker_exists": RAG_TEXT_BY_BROKER.exists(),
            "payload": rag_text_coverage,
        },
        "rag_extract_plan": {
            "exists": RAG_EXTRACT_READINESS.exists(),
            "path": str(RAG_EXTRACT_READINESS),
            "index_rows": len(rag_extract_plan_index),
            "index_exists": RAG_EXTRACT_INDEX.exists(),
            "report_exists": RAG_EXTRACT_REPORT.exists(),
            "review_html_exists": RAG_EXTRACT_REVIEW_HTML.exists(),
            "next_2026_100_exists": RAG_EXTRACT_NEXT_2026_100.exists(),
            "next_2026_500_exists": RAG_EXTRACT_NEXT_2026_500.exists(),
            "next_2025_100_exists": RAG_EXTRACT_NEXT_2025_100.exists(),
            "next_2025_500_exists": RAG_EXTRACT_NEXT_2025_500.exists(),
            "priority_exists": RAG_EXTRACT_PRIORITY.exists(),
            "year_commands_exists": RAG_EXTRACT_YEAR_COMMANDS.exists(),
            "industry_exists": RAG_EXTRACT_INDUSTRY.exists(),
            "payload": rag_extract_plan,
        },
        "rag_extract_preflight": {
            "exists": RAG_EXTRACT_PREFLIGHT_READINESS.exists(),
            "path": str(RAG_EXTRACT_PREFLIGHT_READINESS),
            "index_rows": len(rag_extract_preflight_index),
            "summary_rows": len(rag_extract_preflight_summary),
            "guardrail_rows": len(rag_extract_preflight_guardrails),
            "index_exists": RAG_EXTRACT_PREFLIGHT_INDEX.exists(),
            "report_exists": RAG_EXTRACT_PREFLIGHT_REPORT.exists(),
            "html_exists": RAG_EXTRACT_PREFLIGHT_HTML.exists(),
            "summary_exists": RAG_EXTRACT_PREFLIGHT_SUMMARY.exists(),
            "guardrails_exists": RAG_EXTRACT_PREFLIGHT_GUARDRAILS.exists(),
            "issues_exists": RAG_EXTRACT_PREFLIGHT_ISSUES.exists(),
            "next_2026_100_exists": RAG_EXTRACT_PREFLIGHT_2026_100.exists(),
            "next_2026_500_exists": RAG_EXTRACT_PREFLIGHT_2026_500.exists(),
            "next_2025_100_exists": RAG_EXTRACT_PREFLIGHT_2025_100.exists(),
            "next_2025_500_exists": RAG_EXTRACT_PREFLIGHT_2025_500.exists(),
            "payload": rag_extract_preflight,
        },
        "rag_execution_packet": {
            "exists": RAG_EXECUTION_READINESS.exists(),
            "path": str(RAG_EXECUTION_READINESS),
            "commands_rows": len(rag_execution_commands),
            "checklist_rows": len(rag_execution_checklist),
            "commands_exists": RAG_EXECUTION_COMMANDS.exists(),
            "checklist_exists": RAG_EXECUTION_CHECKLIST.exists(),
            "index_exists": RAG_EXECUTION_INDEX.exists(),
            "report_exists": RAG_EXECUTION_REPORT.exists(),
            "html_exists": RAG_EXECUTION_HTML.exists(),
            "payload": rag_execution_packet,
        },
        "db": db_stats,
        "output_vs_db": consistency,
        "dashboard": dashboard,
        "lib_adoption": lib_adoption,
        "generation_contract": generation_contract,
        "checks": checks,
    }

    if write_output:
        write_json(HEALTH_DIR / "library_health.json", payload)
        write_checks_csv(HEALTH_DIR / "library_health_checks.csv", checks)
        write_markdown(HEALTH_DIR / "library_health.md", payload)
        print(f"wrote {HEALTH_DIR / 'library_health.json'}")
    else:
        print("dry-run: no files written")
    print(
        f"checks={payload['check_rows']} "
        f"ok={payload['ok_rows']} "
        f"warn={payload['warn_rows']} "
        f"fail={payload['fail_rows']}"
    )
    for check in checks:
        if check["status"] != "ok":
            print(f"{check['status'].upper()} {check['name']}: {check['detail']}")
    if any(check["status"] == "fail" for check in checks):
        raise SystemExit(1)


def count_pdfs() -> Counter:
    counts = Counter()
    for year in YEARS:
        counts[year] = count_pdfs_under(BASE_DIR / f"{year}年")
    counts["total"] = sum(counts[year] for year in YEARS)
    return counts


def load_meta(*, write_output: bool = True) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    duplicates = []
    for year in YEARS:
        path = OUTPUT_DIR / f"{year}_report_meta.jsonl"
        if not path.exists():
            continue
        with path.open(encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                row["year"] = year
                filepath = row.get("filepath", "")
                if filepath in rows:
                    duplicates.append({"filepath": filepath, "year": year, "line": line_no})
                rows[filepath] = row
    if duplicates and write_output:
        (HEALTH_DIR / "duplicate_metadata_paths.json").write_text(
            json.dumps(duplicates, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return rows


def read_diagnostics_index() -> list[dict]:
    return read_csv_rows(OUTPUT_DIR / "diagnostics" / "diagnostics_index.csv")


def read_rule_candidates_index() -> list[dict]:
    if not RULE_CANDIDATES_INDEX.exists():
        return []
    return read_csv_rows(RULE_CANDIDATES_INDEX)


def read_json_payload(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"error": str(exc)}


def first_summary_row(rows: list[dict]) -> dict:
    for row in rows:
        if row.get("scope") == "overall":
            return row
    return rows[0] if rows else {}


def review_id_stats(rows: list[dict]) -> dict:
    ids = [str(row.get("review_id", "")).strip() for row in rows]
    counts = Counter(review_id for review_id in ids if review_id)
    duplicate_ids = sorted(review_id for review_id, count in counts.items() if count > 1)
    return {
        "rows": len(rows),
        "unique_ids": len(counts),
        "blank_ids": sum(1 for review_id in ids if not review_id),
        "duplicate_ids": duplicate_ids,
        "duplicate_id_count": len(duplicate_ids),
        "duplicate_row_count": sum(counts[review_id] for review_id in duplicate_ids),
    }


def read_db() -> tuple[dict, dict[str, dict]]:
    if not DB_PATH.exists():
        return {"exists": False}, {}

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    rows = {row["filepath"]: dict(row) for row in conn.execute("SELECT * FROM reports")}
    by_year = [
        dict(row)
        for row in conn.execute(
            """
            SELECT year, COUNT(*) AS total,
                   SUM(text_length > 0) AS has_text,
                   SUM(has_summary = 1) AS has_summary
            FROM reports GROUP BY year ORDER BY year
            """
        )
    ]
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.close()
    return {
        "exists": True,
        "records": len(rows),
        "chunks": chunks,
        "has_text": sum(1 for row in rows.values() if (row.get("text_length") or 0) > 0),
        "has_summary": sum(1 for row in rows.values() if (row.get("has_summary") or 0) == 1),
        "by_year": by_year,
        "integrity_check": integrity,
    }, rows


def compare_output_to_db(meta_rows: dict[str, dict], db_rows: dict[str, dict], *, write_output: bool = True) -> dict:
    missing = sorted(set(meta_rows) - set(db_rows))
    extra = sorted(set(db_rows) - set(meta_rows))
    changed_records = 0
    field_changes = Counter()
    industry_changes = 0
    samples = []

    for filepath in sorted(set(meta_rows) & set(db_rows)):
        meta = meta_rows[filepath]
        db = db_rows[filepath]
        changed = []
        for field in META_FIELDS:
            new = meta.get(field, "")
            if field == "is_industry_report":
                new = 1 if new else 0
            old = db.get(field, "")
            if old is None:
                old = ""
            if field == "is_industry_report":
                old = 1 if old else 0
            if new != old:
                changed.append(field)
                field_changes[field] += 1
        if changed:
            changed_records += 1
            if "industry_l1" in changed or "industry_l2" in changed:
                industry_changes += 1
            if len(samples) < 20:
                samples.append(
                    {
                        "filename": meta.get("filename", ""),
                        "changed_fields": "|".join(changed),
                        "old_industry_l1": db.get("industry_l1", ""),
                        "new_industry_l1": meta.get("industry_l1", ""),
                        "filepath": filepath,
                    }
                )

    if write_output:
        write_csv(
            HEALTH_DIR / "output_vs_db_mismatch_samples.csv",
            samples,
            ["filename", "changed_fields", "old_industry_l1", "new_industry_l1", "filepath"],
        )

    return {
        "missing_in_db": len(missing),
        "extra_in_db": len(extra),
        "changed_records": changed_records,
        "industry_changed_records": industry_changes,
        "field_changes": dict(field_changes),
        "sample_file": "output/health/output_vs_db_mismatch_samples.csv",
    }


def inspect_dashboard() -> dict:
    path = OUTPUT_DIR / "research_dashboard.html"
    if not path.exists():
        return {"exists": False}
    text = path.read_text(encoding="utf-8", errors="replace")
    return {
        "exists": True,
        "bytes": path.stat().st_size,
        "has_diagnostics": "诊断工作流" in text,
        "has_health_panel": "库健康" in text and "healthOverview" in text,
        "has_rule_candidates": "规则候选" in text and "ruleCandidateFiles" in text,
        "has_rule_review_queue": "rule_candidate_review_queue.csv" in text,
        "has_approved_rule_candidates": "approved_rule_candidates.csv" in text,
        "has_rule_review_summary": "rule_review_summary.csv" in text,
        "has_p2_rule_plan": "p2RulePlanStatus" in text and "p2_rule_plan" in text,
        "has_review_packets": "reviewPacketStatus" in text and "review_packets" in text,
        "has_review_workbench": "review_workbench.html" in text,
        "has_review_evidence": "review_evidence" in text
        and "review_prefill_hints.csv" in text
        and "fast_lane_decisions_draft.csv" in text,
        "has_review_import": "review_decision_import" in text and "merge_plan.csv" in text,
        "has_fast_lane_risk_gated": "fast_lane_risk_gated_preview" in text and "low_risk_decisions_preview.csv" in text,
        "has_fast_lane_low_risk_spot_check": "fast_lane_low_risk_spot_check" in text and "low_risk_spot_check_sample.csv" in text,
        "has_fast_lane_low_risk_apply_preflight": "fast_lane_low_risk_apply_preflight" in text and "low_risk_apply_ready_rows.csv" in text,
        "has_fast_lane_non_low_review": "fast_lane_non_low_review" in text and "non_low_review_decisions_template.csv" in text,
        "has_rag_sync_plan": "rag_sync_plan" in text and "sync_metadata_readiness.json" in text,
        "has_rag_text_coverage": "rag_text_coverage" in text and "rag_text_coverage_readiness.json" in text,
        "has_rag_extract_plan": "rag_extract_plan" in text and "rag_extract_plan_readiness.json" in text and "rag_extract_review.html" in text,
        "has_rag_extract_preflight": "rag_extract_preflight" in text and "rag_extract_preflight_readiness.json" in text and "rag_extract_preflight.html" in text,
        "has_rag_execution_packet": "rag_execution_packet" in text
        and "rag_execution_packet_readiness.json" in text
        and "rag_execution_packet.html" in text,
        "has_static_view_validation": "static_view_validation" in text
        and "static_view_validation_readiness.json" in text
        and "static_view_validation_checks.csv" in text,
        "has_project_status": "project_status" in text
        and "project_status_readiness.json" in text
        and "project_status.html" in text,
        "has_confirmation_impact": "confirmation_impact" in text
        and "confirmation_impact_readiness.json" in text
        and "confirmation_impact.html" in text,
        "has_redline_actions": "redline_actions" in text
        and "redline_actions_readiness.json" in text
        and "redline_actions.html" in text
        and "redlineActions" in text,
        "has_manual_review_worklist": "manual_review_worklist" in text
        and "manual_review_readiness.json" in text
        and "manual_review.html" in text,
        "has_next_actions": "next_actions" in text
        and "next_actions_readiness.json" in text
        and "next_actions.html" in text,
        "has_catalogue_audit": "catalogue_audit" in text
        and "catalogue_audit_readiness.json" in text
        and "catalogue_audit.html" in text
        and "catalogue_missing_links.csv" in text,
        "has_catalogue_sync_preflight": "catalogue_sync_preflight" in text
        and "catalogue_sync_preflight_readiness.json" in text
        and "catalogue_sync_preflight.html" in text
        and "catalogue_sync_plan.csv" in text,
        "has_rag": "RAG" in text,
        "has_csv_links": "diagnostics/unclassified.csv" in text,
    }


def inspect_review_workbench() -> dict:
    if not REVIEW_WORKBENCH.exists():
        return {"exists": False}
    text = REVIEW_WORKBENCH.read_text(encoding="utf-8", errors="replace")
    return {
        "exists": True,
        "bytes": REVIEW_WORKBENCH.stat().st_size,
        "has_evidence_payload": "const EVIDENCE =" in text and "summaryById" in text,
        "has_prefill_button": "应用提示到草稿" in text and "data-apply-prefill" in text,
        "has_fast_lane_approve_button": "应用并标记 approved" in text
        and "data-apply-fast-lane-approved" in text
        and "markApproved" in text,
        "has_fast_lane_bulk_approve": "批准当前 Fast lane" in text
        and 'id="approveVisibleFastLaneButton"' in text
        and "approveVisibleFastLane" in text
        and "approvableFastLaneRows" in text,
        "has_fast_lane": "fastLaneById" in text and "fast lane" in text,
        "has_approval_preview_payload": "const APPROVAL_PREVIEW =" in text and "decisionsById" in text,
        "has_approval_preview_panel": 'id="approvalPreviewStatus"' in text and "批准预览" in text,
        "has_approval_preview_load_button": "loadApprovalPreviewButton" in text
        and "装载当前批准预览" in text
        and "loadVisibleApprovalPreview" in text,
        "has_approval_preview_filter": 'value="approval_preview"' in text
        and "focusApprovalPreviewButton" in text,
        "has_approval_risk_payload": "riskById" in text and "approvalRiskFor" in text,
        "has_approval_risk_panel": "risk audit" in text and "risk_audit" in text,
        "has_approval_risk_gated_panel": "risk gated" in text
        and "low_risk_decisions_preview.csv" in text
        and "loadLowRiskApprovalPreview" in text,
        "has_low_risk_spot_check_panel": "low risk spot check" in text
        and "low_risk_spot_check_sample.csv" in text,
        "has_low_risk_apply_preflight_panel": "low risk apply preflight" in text
        and "low_risk_apply_ready_rows.csv" in text,
        "has_non_low_review_panel": "non-low review" in text
        and "non_low_review_decisions_template.csv" in text,
        "has_evidence_links": "../review_evidence/review_evidence_summary.csv" in text
        and "../review_evidence/review_prefill_hints.csv" in text
        and "../review_evidence/review_fast_lane.csv" in text,
        "has_hinted_filter": 'value="hinted"' in text,
        "has_export_changed_button": 'id="exportChangedButton"' in text and "导出已修改" in text,
        "has_export_all_button": 'id="exportAllButton"' in text and "导出全部" in text,
        "has_export_preflight": "导出预检" in text and "validateExportRows" in text,
        "has_export_dedupe": "dedupeRows" in text and "duplicateIds" in text,
        "has_export_required_validation": "REQUIRED_FOR_APPROVAL" in text and "missing ${missing.join" in text,
    }


def inspect_lib_adoption() -> dict:
    missing_required = [path.relative_to(BASE_DIR).as_posix() for path in LIB_REQUIRED_FILES if not path.exists()]
    local_helper_defs = []
    violations = []
    parse_errors = []
    scanned_files = 0

    for path in sorted(BASE_DIR.glob("*.py")):
        if path.name.startswith("._"):
            continue
        scanned_files += 1
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError) as exc:
            parse_errors.append({"file": path.name, "error": str(exc)})
            continue
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            if node.name not in LIB_ADOPTION_HELPER_NAMES:
                continue
            key = (path.name, node.name)
            row = {
                "file": path.name,
                "function": node.name,
                "line": node.lineno,
                "allowed": key in LIB_ADOPTION_ALLOWED_LOCAL_DEFS,
                "reason": LIB_ADOPTION_ALLOWED_LOCAL_DEFS.get(key, ""),
            }
            local_helper_defs.append(row)
            if not row["allowed"]:
                violations.append(row)

    return {
        "required_files": [path.relative_to(BASE_DIR).as_posix() for path in LIB_REQUIRED_FILES],
        "missing_required_files": missing_required,
        "scanned_root_python_files": scanned_files,
        "local_helper_defs": local_helper_defs,
        "allowed_local_helper_defs": [row for row in local_helper_defs if row["allowed"]],
        "violations": violations,
        "parse_errors": parse_errors,
        "missing_required_count": len(missing_required),
        "local_helper_def_count": len(local_helper_defs),
        "allowed_local_helper_count": sum(1 for row in local_helper_defs if row["allowed"]),
        "violation_count": len(violations),
        "parse_error_count": len(parse_errors),
    }


def build_checks(
    pdf_counts: Counter,
    meta_counts: Counter,
    diagnostics: list[dict],
    rule_candidates: list[dict],
    rule_review_queue: list[dict],
    review_decisions_template: list[dict],
    review_id_integrity: dict,
    approved_rule_candidates: list[dict],
    rule_review_summary: list[dict],
    p2_rule_plan: dict,
    p2_fast_lane_preview: dict,
    fast_lane_approval_preview: dict,
    fast_lane_risk_audit: dict,
    fast_lane_risk_gated_preview: dict,
    fast_lane_low_risk_spot_check: dict,
    fast_lane_low_risk_apply_preflight: dict,
    fast_lane_non_low_review: dict,
    manual_review_worklist: dict,
    manual_review_actions: list[dict],
    manual_review_rows: list[dict],
    manual_review_summary: list[dict],
    review_packet_index: list[dict],
    review_packet_readiness: dict,
    review_workbench: dict,
    review_evidence_index: list[dict],
    review_evidence_readiness: dict,
    review_import: dict,
    refresh_summary: dict,
    post_summary: dict,
    artifact_manifest: dict,
    static_view_validation: dict,
    static_view_checks: list[dict],
    project_status: dict,
    project_status_scorecard: list[dict],
    project_status_roadmap: list[dict],
    project_status_confirmations: list[dict],
    architecture_audit: dict,
    architecture_audit_phases: list[dict],
    architecture_audit_scripts: list[dict],
    architecture_audit_config: list[dict],
    architecture_audit_config_targets: list[dict],
    architecture_audit_refresh: list[dict],
    architecture_audit_recommendations: list[dict],
    config_contracts: dict,
    config_contract_checks: list[dict],
    config_contract_shapes: list[dict],
    config_contract_golden: list[dict],
    confirmation_impact: dict,
    confirmation_actions: list[dict],
    confirmation_guardrails: list[dict],
    confirmation_commands: list[dict],
    redline_actions: dict,
    redline_action_rows: list[dict],
    redline_commands: list[dict],
    redline_guardrails: list[dict],
    next_actions: dict,
    next_action_rows: list[dict],
    next_action_checks: list[dict],
    catalogue_audit: dict,
    catalogue_audit_checks: list[dict],
    catalogue_sync_preflight: dict,
    catalogue_sync_commands: list[dict],
    catalogue_sync_checklist: list[dict],
    catalogue_sync_plan: list[dict],
    rag_sync_plan: dict,
    rag_text_coverage: dict,
    rag_text_coverage_index: list[dict],
    rag_extract_plan: dict,
    rag_extract_plan_index: list[dict],
    rag_extract_preflight: dict,
    rag_extract_preflight_index: list[dict],
    rag_extract_preflight_summary: list[dict],
    rag_extract_preflight_guardrails: list[dict],
    rag_execution_packet: dict,
    rag_execution_commands: list[dict],
    rag_execution_checklist: list[dict],
    db_stats: dict,
    consistency: dict,
    dashboard: dict,
    lib_adoption: dict,
) -> list[dict]:
    checks = []
    add_check(
        checks,
        "pdf_vs_metadata_count",
        "ok" if pdf_counts["total"] == sum(meta_counts[year] for year in YEARS) else "fail",
        f"pdf={pdf_counts['total']} metadata={sum(meta_counts[year] for year in YEARS)}",
    )
    for year in YEARS:
        add_check(
            checks,
            f"{year}_pdf_vs_metadata_count",
            "ok" if pdf_counts[year] == meta_counts[year] else "fail",
            f"pdf={pdf_counts[year]} metadata={meta_counts[year]}",
        )
    add_check(
        checks,
        "lib_adoption",
        "ok"
        if lib_adoption.get("missing_required_count", 1) == 0
        and lib_adoption.get("violation_count", 1) == 0
        and lib_adoption.get("parse_error_count", 1) == 0
        else "fail",
        "required="
        f"{len(lib_adoption.get('required_files', [])) - lib_adoption.get('missing_required_count', 0)}/"
        f"{len(lib_adoption.get('required_files', []))} "
        f"scanned={lib_adoption.get('scanned_root_python_files', 0)} "
        f"allowed_local={lib_adoption.get('allowed_local_helper_count', 0)} "
        f"violations={lib_adoption.get('violation_count', 0)} "
        f"parse_errors={lib_adoption.get('parse_error_count', 0)}",
    )

    add_check(
        checks,
        "dashboard_exists",
        "ok" if dashboard.get("exists") and dashboard.get("has_diagnostics") else "fail",
        f"exists={dashboard.get('exists')} diagnostics={dashboard.get('has_diagnostics')}",
    )
    add_check(
        checks,
        "dashboard_health_panel",
        "ok" if dashboard.get("exists") and dashboard.get("has_health_panel") else "warn",
        f"exists={dashboard.get('exists')} health_panel={dashboard.get('has_health_panel')}",
    )
    add_check(
        checks,
        "dashboard_project_status",
        "ok" if dashboard.get("exists") and dashboard.get("has_project_status") else "warn",
        f"exists={dashboard.get('exists')} project_status={dashboard.get('has_project_status')}",
    )
    add_check(
        checks,
        "dashboard_confirmation_impact",
        "ok" if dashboard.get("exists") and dashboard.get("has_confirmation_impact") else "warn",
        f"exists={dashboard.get('exists')} confirmation_impact={dashboard.get('has_confirmation_impact')}",
    )
    add_check(
        checks,
        "dashboard_redline_actions",
        "ok" if dashboard.get("exists") and dashboard.get("has_redline_actions") else "warn",
        f"exists={dashboard.get('exists')} redline_actions={dashboard.get('has_redline_actions')}",
    )
    add_check(
        checks,
        "dashboard_manual_review_worklist",
        "ok" if dashboard.get("exists") and dashboard.get("has_manual_review_worklist") else "warn",
        f"exists={dashboard.get('exists')} manual_review_worklist={dashboard.get('has_manual_review_worklist')}",
    )
    add_check(
        checks,
        "dashboard_rule_candidates",
        "ok" if dashboard.get("exists") and dashboard.get("has_rule_candidates") else "warn",
        f"exists={dashboard.get('exists')} rule_candidates={dashboard.get('has_rule_candidates')}",
    )
    add_check(
        checks,
        "dashboard_rule_review_queue",
        "ok" if dashboard.get("exists") and dashboard.get("has_rule_review_queue") else "warn",
        f"exists={dashboard.get('exists')} review_queue_link={dashboard.get('has_rule_review_queue')}",
    )
    add_check(
        checks,
        "dashboard_approved_rule_candidates",
        "ok" if dashboard.get("exists") and dashboard.get("has_approved_rule_candidates") else "warn",
        f"exists={dashboard.get('exists')} approved_link={dashboard.get('has_approved_rule_candidates')}",
    )
    add_check(
        checks,
        "dashboard_rule_review_summary",
        "ok" if dashboard.get("exists") and dashboard.get("has_rule_review_summary") else "warn",
        f"exists={dashboard.get('exists')} review_summary_link={dashboard.get('has_rule_review_summary')}",
    )
    add_check(
        checks,
        "dashboard_p2_rule_plan",
        "ok" if dashboard.get("exists") and dashboard.get("has_p2_rule_plan") else "warn",
        f"exists={dashboard.get('exists')} p2_rule_plan={dashboard.get('has_p2_rule_plan')}",
    )
    add_check(
        checks,
        "dashboard_review_packets",
        "ok"
        if dashboard.get("exists")
        and dashboard.get("has_review_packets")
        and dashboard.get("has_review_workbench")
        and dashboard.get("has_review_evidence")
        and dashboard.get("has_review_import")
        else "warn",
        f"exists={dashboard.get('exists')} review_packets={dashboard.get('has_review_packets')} workbench={dashboard.get('has_review_workbench')} evidence={dashboard.get('has_review_evidence')} import={dashboard.get('has_review_import')}",
    )
    add_check(
        checks,
        "dashboard_fast_lane_risk_gated",
        "ok" if dashboard.get("exists") and dashboard.get("has_fast_lane_risk_gated") else "warn",
        f"exists={dashboard.get('exists')} risk_gated={dashboard.get('has_fast_lane_risk_gated')}",
    )
    add_check(
        checks,
        "dashboard_fast_lane_low_risk_spot_check",
        "ok" if dashboard.get("exists") and dashboard.get("has_fast_lane_low_risk_spot_check") else "warn",
        f"exists={dashboard.get('exists')} low_risk_spot_check={dashboard.get('has_fast_lane_low_risk_spot_check')}",
    )
    add_check(
        checks,
        "dashboard_fast_lane_low_risk_apply_preflight",
        "ok" if dashboard.get("exists") and dashboard.get("has_fast_lane_low_risk_apply_preflight") else "warn",
        f"exists={dashboard.get('exists')} low_risk_apply_preflight={dashboard.get('has_fast_lane_low_risk_apply_preflight')}",
    )
    add_check(
        checks,
        "dashboard_fast_lane_non_low_review",
        "ok" if dashboard.get("exists") and dashboard.get("has_fast_lane_non_low_review") else "warn",
        f"exists={dashboard.get('exists')} non_low_review={dashboard.get('has_fast_lane_non_low_review')}",
    )
    add_check(
        checks,
        "dashboard_catalogue_audit",
        "ok" if dashboard.get("exists") and dashboard.get("has_catalogue_audit") else "warn",
        f"exists={dashboard.get('exists')} catalogue_audit={dashboard.get('has_catalogue_audit')}",
    )
    add_check(
        checks,
        "dashboard_catalogue_sync_preflight",
        "ok" if dashboard.get("exists") and dashboard.get("has_catalogue_sync_preflight") else "warn",
        f"exists={dashboard.get('exists')} catalogue_sync_preflight={dashboard.get('has_catalogue_sync_preflight')}",
    )
    add_check(
        checks,
        "diagnostics_index",
        "ok" if len(diagnostics) >= 6 else "warn",
        f"rows={len(diagnostics)}",
    )
    add_check(
        checks,
        "rule_candidates_index",
        "ok" if len(rule_candidates) >= 10 else "warn",
        f"rows={len(rule_candidates)}",
    )
    add_check(
        checks,
        "rule_review_queue",
        "ok" if len(rule_review_queue) >= 1 else "warn",
        f"rows={len(rule_review_queue)}",
    )
    queue_ids = review_id_integrity.get("rule_review_queue", {})
    template_ids = review_id_integrity.get("review_decisions_template", {})
    review_id_ok = (
        len(rule_review_queue) >= 1
        and len(review_decisions_template) >= 1
        and queue_ids.get("blank_ids", 1) == 0
        and template_ids.get("blank_ids", 1) == 0
        and queue_ids.get("duplicate_id_count", 1) == 0
        and template_ids.get("duplicate_id_count", 1) == 0
        and queue_ids.get("rows") == queue_ids.get("unique_ids")
        and template_ids.get("rows") == template_ids.get("unique_ids")
    )
    add_check(
        checks,
        "review_id_uniqueness",
        "ok" if review_id_ok else "warn",
        "queue="
        f"{queue_ids.get('unique_ids', 0)}/{queue_ids.get('rows', 0)} "
        f"queue_duplicates={queue_ids.get('duplicate_id_count', 0)} "
        f"queue_blank={queue_ids.get('blank_ids', 0)} "
        "template="
        f"{template_ids.get('unique_ids', 0)}/{template_ids.get('rows', 0)} "
        f"template_duplicates={template_ids.get('duplicate_id_count', 0)} "
        f"template_blank={template_ids.get('blank_ids', 0)}",
    )
    add_check(
        checks,
        "approved_rule_candidates",
        "ok" if APPROVED_RULE_CANDIDATES.exists() else "warn",
        f"rows={len(approved_rule_candidates)} exists={APPROVED_RULE_CANDIDATES.exists()}",
    )
    add_check(
        checks,
        "rule_review_summary",
        "ok" if len(rule_review_summary) >= 1 else "warn",
        f"rows={len(rule_review_summary)}",
    )
    add_check(
        checks,
        "p2_rule_plan",
        "ok" if P2_READINESS_JSON.exists() and P2_ACTIONS_CSV.exists() else "warn",
        "ready="
        f"{p2_rule_plan.get('ready')} "
        f"status={p2_rule_plan.get('status', 'missing')} "
        f"approved={p2_rule_plan.get('approved_rows', 0)} "
        f"actions={p2_rule_plan.get('action_rows', 0)}",
    )
    add_check(
        checks,
        "p2_fast_lane_preview",
        "ok"
        if P2_FAST_LANE_READINESS.exists()
        and P2_FAST_LANE_ACTIONS.exists()
        and p2_fast_lane_preview.get("ready") is True
        and p2_fast_lane_preview.get("action_rows", 0) >= 1
        and p2_fast_lane_preview.get("actions_needing_details", 1) == 0
        else "warn",
        "ready="
        f"{p2_fast_lane_preview.get('ready')} "
        f"status={p2_fast_lane_preview.get('status', 'missing')} "
        f"actions={p2_fast_lane_preview.get('action_rows', 0)} "
        f"needs_details={p2_fast_lane_preview.get('actions_needing_details', 'missing')}",
    )
    add_check(
        checks,
        "fast_lane_approval_preview",
        "ok"
        if FAST_LANE_APPROVAL_READINESS.exists()
        and FAST_LANE_APPROVAL_DECISIONS.exists()
        and FAST_LANE_APPROVAL_INDEX.exists()
        and FAST_LANE_APPROVAL_REPORT.exists()
        and FAST_LANE_APPROVAL_HTML.exists()
        and FAST_LANE_APPROVAL_IMPORT_READINESS.exists()
        and FAST_LANE_APPROVAL_IMPORT_PLAN.exists()
        and FAST_LANE_APPROVAL_IMPORT_ISSUES.exists()
        and FAST_LANE_APPROVAL_P2_READINESS.exists()
        and FAST_LANE_APPROVAL_P2_ACTIONS.exists()
        and FAST_LANE_APPROVAL_P2_PLAN.exists()
        and fast_lane_approval_preview.get("status") == "ready_to_apply_preview"
        and fast_lane_approval_preview.get("ready") is True
        and fast_lane_approval_preview.get("decision_rows", 0) >= 1
        and fast_lane_approval_preview.get("decision_rows") == fast_lane_approval_preview.get("import_ready_rows")
        and fast_lane_approval_preview.get("decision_rows") == fast_lane_approval_preview.get("p2_action_rows")
        and fast_lane_approval_preview.get("validation_issue_rows", 1) == 0
        and fast_lane_approval_preview.get("p2_actions_needing_details", 1) == 0
        else "warn",
        "status="
        f"{fast_lane_approval_preview.get('status', 'missing')} "
        f"decisions={fast_lane_approval_preview.get('decision_rows', 0)} "
        f"import_ready={fast_lane_approval_preview.get('import_ready_rows', 0)} "
        f"issues={fast_lane_approval_preview.get('validation_issue_rows', 'missing')} "
        f"p2_actions={fast_lane_approval_preview.get('p2_action_rows', 0)} "
        f"needs_details={fast_lane_approval_preview.get('p2_actions_needing_details', 'missing')}",
    )
    add_check(
        checks,
        "fast_lane_risk_audit",
        "ok"
        if FAST_LANE_RISK_READINESS.exists()
        and FAST_LANE_RISK_AUDIT.exists()
        and FAST_LANE_RISK_SUMMARY.exists()
        and FAST_LANE_RISK_REPORT.exists()
        and FAST_LANE_RISK_HTML.exists()
        and fast_lane_risk_audit.get("status") == "ready_for_human_risk_review"
        and fast_lane_risk_audit.get("ready") is True
        and fast_lane_risk_audit.get("decision_rows") == fast_lane_approval_preview.get("decision_rows")
        and fast_lane_risk_audit.get("high_risk_rows", -1) >= 0
        and fast_lane_risk_audit.get("medium_risk_rows", -1) >= 0
        and fast_lane_risk_audit.get("low_risk_rows", -1) >= 0
        else "warn",
        "status="
        f"{fast_lane_risk_audit.get('status', 'missing')} "
        f"decisions={fast_lane_risk_audit.get('decision_rows', 0)} "
        f"high={fast_lane_risk_audit.get('high_risk_rows', 'missing')} "
        f"medium={fast_lane_risk_audit.get('medium_risk_rows', 'missing')} "
        f"low={fast_lane_risk_audit.get('low_risk_rows', 'missing')} "
        f"review_first={fast_lane_risk_audit.get('review_first_rows', 'missing')}",
    )
    gated_total = (
        int(fast_lane_risk_gated_preview.get("low_risk_rows") or 0)
        + int(fast_lane_risk_gated_preview.get("medium_risk_rows") or 0)
        + int(fast_lane_risk_gated_preview.get("high_risk_rows") or 0)
    )
    add_check(
        checks,
        "fast_lane_risk_gated_preview",
        "ok"
        if FAST_LANE_RISK_GATED_READINESS.exists()
        and FAST_LANE_RISK_GATED_INDEX.exists()
        and FAST_LANE_RISK_GATED_REPORT.exists()
        and FAST_LANE_RISK_GATED_HTML.exists()
        and FAST_LANE_RISK_GATED_ALL.exists()
        and FAST_LANE_RISK_GATED_LOW.exists()
        and FAST_LANE_RISK_GATED_MEDIUM.exists()
        and FAST_LANE_RISK_GATED_HIGH.exists()
        and FAST_LANE_RISK_GATED_PLAN.exists()
        and FAST_LANE_RISK_GATED_LOW_IMPORT_READINESS.exists()
        and FAST_LANE_RISK_GATED_LOW_IMPORT_PLAN.exists()
        and FAST_LANE_RISK_GATED_LOW_IMPORT_ISSUES.exists()
        and FAST_LANE_RISK_GATED_LOW_P2_READINESS.exists()
        and FAST_LANE_RISK_GATED_LOW_P2_ACTIONS.exists()
        and FAST_LANE_RISK_GATED_LOW_P2_PLAN.exists()
        and fast_lane_risk_gated_preview.get("status") == "low_risk_ready_for_human_confirmation"
        and fast_lane_risk_gated_preview.get("ready") is True
        and fast_lane_risk_gated_preview.get("decision_rows") == fast_lane_approval_preview.get("decision_rows")
        and fast_lane_risk_gated_preview.get("low_risk_rows") == fast_lane_risk_audit.get("low_risk_rows")
        and fast_lane_risk_gated_preview.get("medium_risk_rows") == fast_lane_risk_audit.get("medium_risk_rows")
        and fast_lane_risk_gated_preview.get("high_risk_rows") == fast_lane_risk_audit.get("high_risk_rows")
        and gated_total == fast_lane_risk_gated_preview.get("decision_rows")
        and fast_lane_risk_gated_preview.get("low_import_ready_rows") == fast_lane_risk_gated_preview.get("low_risk_rows")
        and fast_lane_risk_gated_preview.get("low_import_issue_rows", 1) == 0
        and fast_lane_risk_gated_preview.get("low_p2_action_rows") == fast_lane_risk_gated_preview.get("low_risk_rows")
        and fast_lane_risk_gated_preview.get("low_p2_needs_details", 1) == 0
        else "warn",
        "status="
        f"{fast_lane_risk_gated_preview.get('status', 'missing')} "
        f"decisions={fast_lane_risk_gated_preview.get('decision_rows', 0)} "
        f"low={fast_lane_risk_gated_preview.get('low_risk_rows', 'missing')} "
        f"medium={fast_lane_risk_gated_preview.get('medium_risk_rows', 'missing')} "
        f"high={fast_lane_risk_gated_preview.get('high_risk_rows', 'missing')} "
        f"low_import_ready={fast_lane_risk_gated_preview.get('low_import_ready_rows', 'missing')} "
        f"low_import_issues={fast_lane_risk_gated_preview.get('low_import_issue_rows', 'missing')} "
        f"low_p2_actions={fast_lane_risk_gated_preview.get('low_p2_action_rows', 'missing')}",
    )
    add_check(
        checks,
        "fast_lane_low_risk_spot_check",
        "ok"
        if FAST_LANE_LOW_RISK_SPOT_READINESS.exists()
        and FAST_LANE_LOW_RISK_SPOT_INDEX.exists()
        and FAST_LANE_LOW_RISK_SPOT_ALL.exists()
        and FAST_LANE_LOW_RISK_SPOT_SAMPLE.exists()
        and FAST_LANE_LOW_RISK_SPOT_SUMMARY.exists()
        and FAST_LANE_LOW_RISK_SPOT_REPORT.exists()
        and FAST_LANE_LOW_RISK_SPOT_HTML.exists()
        and fast_lane_low_risk_spot_check.get("status") == "ready_for_low_risk_spot_check"
        and fast_lane_low_risk_spot_check.get("ready") is True
        and fast_lane_low_risk_spot_check.get("low_risk_rows") == fast_lane_risk_gated_preview.get("low_risk_rows")
        and fast_lane_low_risk_spot_check.get("spot_check_rows", 0) >= 1
        and fast_lane_low_risk_spot_check.get("spot_check_rows", 0) <= fast_lane_low_risk_spot_check.get("low_risk_rows", 0)
        and fast_lane_low_risk_spot_check.get("missing_sample_rows", 1) == 0
        and fast_lane_low_risk_spot_check.get("blocking_issue_rows", 1) == 0
        else "warn",
        "status="
        f"{fast_lane_low_risk_spot_check.get('status', 'missing')} "
        f"rows={fast_lane_low_risk_spot_check.get('low_risk_rows', 0)} "
        f"sample={fast_lane_low_risk_spot_check.get('spot_check_rows', 0)} "
        f"missing_samples={fast_lane_low_risk_spot_check.get('missing_sample_rows', 'missing')} "
        f"blocking={fast_lane_low_risk_spot_check.get('blocking_issue_rows', 'missing')}",
    )
    add_check(
        checks,
        "fast_lane_low_risk_apply_preflight",
        "ok"
        if FAST_LANE_LOW_RISK_APPLY_READINESS.exists()
        and FAST_LANE_LOW_RISK_APPLY_INDEX.exists()
        and FAST_LANE_LOW_RISK_APPLY_READY_ROWS.exists()
        and FAST_LANE_LOW_RISK_APPLY_NO_CHANGE_ROWS.exists()
        and FAST_LANE_LOW_RISK_APPLY_GUARDRAILS.exists()
        and FAST_LANE_LOW_RISK_APPLY_REPORT.exists()
        and FAST_LANE_LOW_RISK_APPLY_HTML.exists()
        and FAST_LANE_LOW_RISK_APPLY_IMPORT_READINESS.exists()
        and FAST_LANE_LOW_RISK_APPLY_IMPORT_PLAN.exists()
        and FAST_LANE_LOW_RISK_APPLY_IMPORT_ISSUES.exists()
        and fast_lane_low_risk_apply_preflight.get("status") == "ready_for_explicit_apply_confirmation"
        and fast_lane_low_risk_apply_preflight.get("ready") is True
        and fast_lane_low_risk_apply_preflight.get("requires_explicit_confirmation") is True
        and fast_lane_low_risk_apply_preflight.get("applied") is False
        and fast_lane_low_risk_apply_preflight.get("decision_rows") == fast_lane_risk_gated_preview.get("low_risk_rows")
        and fast_lane_low_risk_apply_preflight.get("changed_rows") == fast_lane_risk_gated_preview.get("low_risk_rows")
        and fast_lane_low_risk_apply_preflight.get("guard_fail_rows", 1) == 0
        and fast_lane_low_risk_apply_preflight.get("import_apply_ready") is True
        and fast_lane_low_risk_apply_preflight.get("import_issue_rows", 1) == 0
        else "warn",
        "status="
        f"{fast_lane_low_risk_apply_preflight.get('status', 'missing')} "
        f"decisions={fast_lane_low_risk_apply_preflight.get('decision_rows', 0)} "
        f"changed={fast_lane_low_risk_apply_preflight.get('changed_rows', 0)} "
        f"guard_fail={fast_lane_low_risk_apply_preflight.get('guard_fail_rows', 'missing')} "
        f"requires_confirmation={fast_lane_low_risk_apply_preflight.get('requires_explicit_confirmation', 'missing')} "
        f"applied={fast_lane_low_risk_apply_preflight.get('applied', 'missing')}",
    )
    add_check(
        checks,
        "fast_lane_non_low_review",
        "ok"
        if FAST_LANE_NON_LOW_READINESS.exists()
        and FAST_LANE_NON_LOW_INDEX.exists()
        and FAST_LANE_NON_LOW_ALL.exists()
        and FAST_LANE_NON_LOW_MEDIUM.exists()
        and FAST_LANE_NON_LOW_HIGH.exists()
        and FAST_LANE_NON_LOW_TEMPLATE.exists()
        and FAST_LANE_NON_LOW_SUMMARY.exists()
        and FAST_LANE_NON_LOW_GUARDRAILS.exists()
        and FAST_LANE_NON_LOW_REPORT.exists()
        and FAST_LANE_NON_LOW_HTML.exists()
        and fast_lane_non_low_review.get("status") == "ready_for_non_low_manual_review"
        and fast_lane_non_low_review.get("ready") is True
        and fast_lane_non_low_review.get("review_rows") == (
            (fast_lane_risk_gated_preview.get("medium_risk_rows") or 0)
            + (fast_lane_risk_gated_preview.get("high_risk_rows") or 0)
        )
        and fast_lane_non_low_review.get("medium_rows") == fast_lane_risk_gated_preview.get("medium_risk_rows")
        and fast_lane_non_low_review.get("high_rows") == fast_lane_risk_gated_preview.get("high_risk_rows")
        and fast_lane_non_low_review.get("guard_fail_rows", 1) == 0
        and fast_lane_non_low_review.get("sample_missing_rows", 1) == 0
        else "warn",
        "status="
        f"{fast_lane_non_low_review.get('status', 'missing')} "
        f"rows={fast_lane_non_low_review.get('review_rows', 0)} "
        f"medium={fast_lane_non_low_review.get('medium_rows', 0)} "
        f"high={fast_lane_non_low_review.get('high_rows', 0)} "
        f"guard_fail={fast_lane_non_low_review.get('guard_fail_rows', 'missing')} "
        f"sample_missing={fast_lane_non_low_review.get('sample_missing_rows', 'missing')}",
    )
    add_check(
        checks,
        "manual_review_worklist",
        "ok"
        if MANUAL_REVIEW_READINESS.exists()
        and MANUAL_REVIEW_ACTIONS.exists()
        and MANUAL_REVIEW_WORKLIST.exists()
        and MANUAL_REVIEW_SUMMARY.exists()
        and MANUAL_REVIEW_INDEX.exists()
        and MANUAL_REVIEW_REPORT.exists()
        and MANUAL_REVIEW_HTML.exists()
        and manual_review_worklist.get("status") == "ready_for_manual_review"
        and manual_review_worklist.get("ready") is True
        and manual_review_worklist.get("manual_action_rows") == next_actions.get("manual_review_rows")
        and manual_review_worklist.get("non_low_rows") == fast_lane_non_low_review.get("review_rows")
        and manual_review_worklist.get("rule_queue_rows") == len(rule_review_queue)
        and manual_review_worklist.get("worklist_rows") == len(manual_review_rows)
        and manual_review_worklist.get("unique_review_ids") == len(rule_review_queue)
        and manual_review_worklist.get("fail_rows", 1) == 0
        and len(manual_review_actions) == manual_review_worklist.get("manual_action_rows")
        and len(manual_review_summary) == manual_review_worklist.get("summary_rows")
        and dashboard.get("has_manual_review_worklist")
        else "warn",
        "status="
        f"{manual_review_worklist.get('status', 'missing')} "
        f"actions={len(manual_review_actions)}/{next_actions.get('manual_review_rows', 0)} "
        f"worklist={len(manual_review_rows)}/{manual_review_worklist.get('worklist_rows', 0)} "
        f"unique={manual_review_worklist.get('unique_review_ids', 0)} "
        f"non_low={manual_review_worklist.get('non_low_rows', 0)} "
        f"rule_queue={manual_review_worklist.get('rule_queue_rows', 0)} "
        f"fail={manual_review_worklist.get('fail_rows', 'missing')} "
        f"dashboard={dashboard.get('has_manual_review_worklist')}",
    )
    add_check(
        checks,
        "review_packets",
        "ok"
        if REVIEW_PACKET_READINESS.exists()
        and REVIEW_WORKBENCH.exists()
        and review_workbench.get("has_evidence_payload")
        and review_workbench.get("has_prefill_button")
        and review_workbench.get("has_fast_lane_approve_button")
        and review_workbench.get("has_fast_lane_bulk_approve")
        and review_workbench.get("has_fast_lane")
        and review_workbench.get("has_approval_preview_payload")
        and review_workbench.get("has_approval_preview_panel")
        and review_workbench.get("has_approval_preview_load_button")
        and review_workbench.get("has_approval_preview_filter")
        and review_workbench.get("has_approval_risk_payload")
        and review_workbench.get("has_approval_risk_panel")
        and review_workbench.get("has_approval_risk_gated_panel")
        and review_workbench.get("has_low_risk_spot_check_panel")
        and review_workbench.get("has_low_risk_apply_preflight_panel")
        and review_workbench.get("has_non_low_review_panel")
        and review_workbench.get("has_hinted_filter")
        and review_workbench.get("has_export_changed_button")
        and review_workbench.get("has_export_all_button")
        and review_workbench.get("has_export_preflight")
        and review_workbench.get("has_export_dedupe")
        and review_workbench.get("has_export_required_validation")
        and REVIEW_DECISIONS_TEMPLATE.exists()
        and len(review_packet_index) >= 8
        else "warn",
        "packets="
        f"{review_packet_readiness.get('packet_count', 0)} "
        f"pending={review_packet_readiness.get('pending_rows', 0)} "
        f"index_rows={len(review_packet_index)} "
        f"workbench={REVIEW_WORKBENCH.exists()} "
        f"workbench_evidence={review_workbench.get('has_evidence_payload')} "
        f"prefill_button={review_workbench.get('has_prefill_button')} "
        f"fast_lane_approve={review_workbench.get('has_fast_lane_approve_button')} "
        f"fast_lane_bulk_approve={review_workbench.get('has_fast_lane_bulk_approve')} "
        f"fast_lane={review_workbench.get('has_fast_lane')} "
        f"approval_preview_payload={review_workbench.get('has_approval_preview_payload')} "
        f"approval_preview_panel={review_workbench.get('has_approval_preview_panel')} "
        f"approval_preview_load={review_workbench.get('has_approval_preview_load_button')} "
        f"approval_preview_filter={review_workbench.get('has_approval_preview_filter')} "
        f"approval_risk_payload={review_workbench.get('has_approval_risk_payload')} "
        f"approval_risk_panel={review_workbench.get('has_approval_risk_panel')} "
        f"export_changed={review_workbench.get('has_export_changed_button')} "
        f"export_all={review_workbench.get('has_export_all_button')} "
        f"export_preflight={review_workbench.get('has_export_preflight')} "
        f"export_dedupe={review_workbench.get('has_export_dedupe')} "
        f"export_required={review_workbench.get('has_export_required_validation')} "
        f"template={REVIEW_DECISIONS_TEMPLATE.exists()}",
    )
    add_check(
        checks,
        "review_evidence",
        "ok"
        if REVIEW_EVIDENCE_READINESS.exists()
        and REVIEW_EVIDENCE_SUMMARY.exists()
        and REVIEW_EVIDENCE_SAMPLES.exists()
        and REVIEW_PREFILL_HINTS.exists()
        and REVIEW_FAST_LANE.exists()
        and REVIEW_FAST_LANE_MD.exists()
        and REVIEW_FAST_LANE_DRAFT.exists()
        and REVIEW_FAST_LANE_DRAFT_MD.exists()
        and len(review_evidence_index) >= 7
        and review_evidence_readiness.get("summary_rows") == len(rule_review_queue)
        and review_evidence_readiness.get("fast_lane_rows", 0)
        <= review_evidence_readiness.get("prefill_hint_rows", 0)
        and review_evidence_readiness.get("fast_lane_draft_rows", 0)
        == review_evidence_readiness.get("fast_lane_rows", 0)
        else "warn",
        "summary="
        f"{review_evidence_readiness.get('summary_rows', 0)} "
        f"queue={len(rule_review_queue)} "
        f"samples={review_evidence_readiness.get('sample_rows', 0)} "
        f"fast_lane={review_evidence_readiness.get('fast_lane_rows', 0)} "
        f"fast_lane_draft={review_evidence_readiness.get('fast_lane_draft_rows', 0)} "
        f"prefill_hints={review_evidence_readiness.get('prefill_hint_rows', 0)} "
        f"index_rows={len(review_evidence_index)}",
    )
    add_check(
        checks,
        "review_decision_import",
        "ok" if REVIEW_IMPORT_READINESS.exists() and REVIEW_IMPORT_PLAN.exists() else "warn",
        "status="
        f"{review_import.get('status', 'missing')} "
        f"changed={review_import.get('changed_rows', 0)} "
        f"issues={review_import.get('validation_issue_rows', 0)} "
        f"apply_ready={review_import.get('apply_ready')}",
    )
    refresh_commands = refresh_summary.get("commands") or []
    refresh_command_fail_rows = sum(1 for row in refresh_commands if row.get("returncode") != 0)
    add_check(
        checks,
        "refresh_summary",
        "ok"
        if REFRESH_SUMMARY_JSON.exists()
        and refresh_summary.get("status") in {"written", "dry_run_ok"}
        and refresh_summary.get("command_count") == len(refresh_commands)
        and refresh_summary.get("command_ok_rows") == len(refresh_commands) - refresh_command_fail_rows
        and refresh_summary.get("command_fail_rows") == refresh_command_fail_rows
        and refresh_summary.get("command_fail_rows") == 0
        and not refresh_summary.get("db_mtime_changed", True)
        and not refresh_summary.get("pdf_count_changed", True)
        and not refresh_summary.get("metadata_count_changed", True)
        and not refresh_summary.get("protected_file_changed", False)
        and protected_summary_ok(refresh_summary)
        else "warn",
        "status="
        f"{refresh_summary.get('status', 'missing')} "
        f"commands={refresh_summary.get('command_count', 'missing')}/{len(refresh_commands)} "
        f"command_fail={refresh_summary.get('command_fail_rows', 'missing')}/{refresh_command_fail_rows} "
        f"db_mtime_changed={refresh_summary.get('db_mtime_changed')} "
        f"pdf_count_changed={refresh_summary.get('pdf_count_changed')} "
        f"metadata_count_changed={refresh_summary.get('metadata_count_changed')} "
        f"protected_file_changed={refresh_summary.get('protected_file_changed', False)} "
        f"{protected_summary_detail(refresh_summary)}",
    )
    post_commands = post_summary.get("commands") or []
    post_labels = [row.get("label") for row in post_commands]
    expected_post_labels = refresh_summary.get("post_summary_command_labels") or []
    post_fail_rows = sum(1 for row in post_commands if row.get("returncode") != 0)
    add_check(
        checks,
        "post_summary_commands",
        "ok"
        if (
            not refresh_summary.get("write_mode")
            or (
                POST_SUMMARY_JSON.exists()
                and POST_SUMMARY_MD.exists()
                and post_summary.get("status") == "ok"
                and post_summary.get("command_count") == len(post_commands)
                and post_summary.get("command_count") == refresh_summary.get("post_summary_command_count")
                and post_summary.get("command_ok_rows") == len(post_commands) - post_fail_rows
                and post_summary.get("command_fail_rows") == post_fail_rows
                and post_summary.get("command_fail_rows") == 0
                and post_labels == expected_post_labels
            )
        )
        else "warn",
        "status="
        f"{post_summary.get('status', 'missing')} "
        f"commands={post_summary.get('command_count', 'missing')}/{refresh_summary.get('post_summary_command_count', 0)} "
        f"fail={post_summary.get('command_fail_rows', 'missing')}/{post_fail_rows} "
        f"labels_match={post_labels == expected_post_labels}",
    )
    add_check(
        checks,
        "artifact_manifest",
        "ok"
        if ARTIFACT_MANIFEST_JSON.exists()
        and ARTIFACT_MANIFEST_CSV.exists()
        and artifact_manifest.get("missing_count", 1) == 0
        else "warn",
        "artifacts="
        f"{artifact_manifest.get('artifact_count', 0)} "
        f"existing={artifact_manifest.get('existing_count', 0)} "
        f"missing={artifact_manifest.get('missing_count', 'missing')}",
    )
    add_check(
        checks,
        "static_view_validation",
        "ok"
        if STATIC_VIEW_READINESS.exists()
        and STATIC_VIEW_CHECKS.exists()
        and STATIC_VIEW_REPORT.exists()
        and STATIC_VIEW_INDEX.exists()
        and static_view_validation.get("status") == "ok"
        and static_view_validation.get("ready") is True
        and static_view_validation.get("fail_rows", 1) == 0
        and len(static_view_checks) >= 20
        and dashboard.get("has_static_view_validation")
        else "warn",
        "status="
        f"{static_view_validation.get('status', 'missing')} "
        f"checks={static_view_validation.get('check_rows', 0)} "
        f"fail={static_view_validation.get('fail_rows', 'missing')} "
        f"dashboard={dashboard.get('has_static_view_validation')}",
    )
    add_check(
        checks,
        "project_status",
        "ok"
        if PROJECT_STATUS_READINESS.exists()
        and PROJECT_STATUS_HTML.exists()
        and PROJECT_STATUS_REPORT.exists()
        and PROJECT_STATUS_SCORECARD.exists()
        and PROJECT_STATUS_ROADMAP.exists()
        and PROJECT_STATUS_CONFIRMATIONS.exists()
        and PROJECT_STATUS_INDEX.exists()
        and project_status.get("status") == "ready"
        and project_status.get("ready") is True
        and project_status.get("fail_rows", 1) == 0
        and len(project_status_scorecard) == project_status.get("scorecard_rows")
        and len(project_status_scorecard) >= 10
        and len(project_status_roadmap) == next_actions.get("action_rows")
        and len(project_status_confirmations) == next_actions.get("requires_confirmation_rows")
        and dashboard.get("has_project_status")
        else "warn",
        "status="
        f"{project_status.get('status', 'missing')} "
        f"scorecard={len(project_status_scorecard)}/{project_status.get('scorecard_rows', 0)} "
        f"roadmap={len(project_status_roadmap)}/{next_actions.get('action_rows', 0)} "
        f"confirm={len(project_status_confirmations)}/{next_actions.get('requires_confirmation_rows', 0)} "
        f"fail={project_status.get('fail_rows', 'missing')} "
        f"dashboard={dashboard.get('has_project_status')}",
    )
    add_check(
        checks,
        "architecture_audit",
        "ok"
        if ARCHITECTURE_AUDIT_READINESS.exists()
        and ARCHITECTURE_AUDIT_PHASES.exists()
        and ARCHITECTURE_AUDIT_SCRIPTS.exists()
        and ARCHITECTURE_AUDIT_CONFIG.exists()
        and ARCHITECTURE_AUDIT_CONFIG_TARGETS.exists()
        and ARCHITECTURE_AUDIT_REFRESH.exists()
        and ARCHITECTURE_AUDIT_RECOMMENDATIONS.exists()
        and ARCHITECTURE_AUDIT_INDEX.exists()
        and ARCHITECTURE_AUDIT_REPORT.exists()
        and ARCHITECTURE_AUDIT_HTML.exists()
        and architecture_audit.get("ready") is True
        and architecture_audit.get("fail_rows", 1) == 0
        and len(architecture_audit_phases) == architecture_audit.get("phase_rows")
        and len(architecture_audit_scripts) == architecture_audit.get("root_script_rows")
        and len(architecture_audit_config) == architecture_audit.get("config_rows")
        and len(architecture_audit_config_targets) == architecture_audit.get("config_target_rows")
        and len(architecture_audit_refresh) == architecture_audit.get("refresh_command_rows")
        and len(architecture_audit_recommendations) == architecture_audit.get("recommendation_rows")
        else "warn",
        "status="
        f"{architecture_audit.get('status', 'missing')} "
        f"phases={len(architecture_audit_phases)}/{architecture_audit.get('phase_rows', 0)} "
        f"scripts={len(architecture_audit_scripts)}/{architecture_audit.get('root_script_rows', 0)} "
        f"config={len(architecture_audit_config)}/{architecture_audit.get('config_rows', 0)} "
        f"config_targets={len(architecture_audit_config_targets)}/{architecture_audit.get('config_target_rows', 0)} "
        f"refresh={len(architecture_audit_refresh)}/{architecture_audit.get('refresh_command_rows', 0)} "
        f"recommendations={len(architecture_audit_recommendations)}/{architecture_audit.get('recommendation_rows', 0)} "
        f"fail={architecture_audit.get('fail_rows', 'missing')}",
    )
    add_check(
        checks,
        "config_contracts",
        "ok"
        if CONFIG_CONTRACTS_READINESS.exists()
        and CONFIG_CONTRACT_CHECKS.exists()
        and CONFIG_CONTRACT_SHAPES.exists()
        and CONFIG_CONTRACT_GOLDEN.exists()
        and CONFIG_CONTRACT_INDEX.exists()
        and CONFIG_CONTRACT_REPORT.exists()
        and config_contracts.get("ready") is True
        and config_contracts.get("fail_rows", 1) == 0
        and config_contracts.get("golden_fail_rows", 1) == 0
        and len(config_contract_checks) == config_contracts.get("check_rows")
        and len(config_contract_shapes) == config_contracts.get("shape_rows")
        and len(config_contract_golden) == config_contracts.get("golden_sample_rows")
        else "warn",
        "status="
        f"{config_contracts.get('status', 'missing')} "
        f"checks={len(config_contract_checks)}/{config_contracts.get('check_rows', 0)} "
        f"shapes={len(config_contract_shapes)}/{config_contracts.get('shape_rows', 0)} "
        f"golden={len(config_contract_golden)}/{config_contracts.get('golden_sample_rows', 0)} "
        f"golden_fail={config_contracts.get('golden_fail_rows', 'missing')} "
        f"fail={config_contracts.get('fail_rows', 'missing')}",
    )
    confirmation_execute_commands = [row for row in confirmation_commands if row.get("requires_confirmation") == "yes"]
    add_check(
        checks,
        "confirmation_impact",
        "ok"
        if CONFIRMATION_IMPACT_READINESS.exists()
        and CONFIRMATION_IMPACT_HTML.exists()
        and CONFIRMATION_IMPACT_REPORT.exists()
        and CONFIRMATION_ACTIONS.exists()
        and CONFIRMATION_GUARDRAILS.exists()
        and CONFIRMATION_COMMANDS.exists()
        and CONFIRMATION_IMPACT_INDEX.exists()
        and confirmation_impact.get("status") == "ready_for_confirmation_review"
        and confirmation_impact.get("ready") is True
        and confirmation_impact.get("fail_rows", 1) == 0
        and len(confirmation_actions) == next_actions.get("requires_confirmation_rows")
        and len(confirmation_execute_commands) == next_actions.get("requires_confirmation_rows")
        and len(confirmation_guardrails) == confirmation_impact.get("guardrail_rows")
        and confirmation_impact.get("guard_fail_rows", 1) == 0
        and dashboard.get("has_confirmation_impact")
        else "warn",
        "status="
        f"{confirmation_impact.get('status', 'missing')} "
        f"actions={len(confirmation_actions)}/{next_actions.get('requires_confirmation_rows', 0)} "
        f"execute_commands={len(confirmation_execute_commands)} "
        f"guardrails={len(confirmation_guardrails)}/{confirmation_impact.get('guardrail_rows', 0)} "
        f"guard_fail={confirmation_impact.get('guard_fail_rows', 'missing')} "
        f"dashboard={dashboard.get('has_confirmation_impact')}",
    )
    add_check(
        checks,
        "redline_actions",
        "ok"
        if REDLINE_READINESS.exists()
        and REDLINE_HTML.exists()
        and REDLINE_REPORT.exists()
        and REDLINE_ACTIONS.exists()
        and REDLINE_COMMANDS.exists()
        and REDLINE_GUARDRAILS.exists()
        and REDLINE_INDEX.exists()
        and redline_actions.get("status") == "ready_for_redline_confirmation"
        and redline_actions.get("ready") is True
        and redline_actions.get("action_rows") == len(redline_action_rows)
        and redline_actions.get("action_rows") == len(confirmation_actions)
        and redline_actions.get("ready_to_confirm_rows") == redline_actions.get("action_rows")
        and redline_actions.get("guard_fail_rows", 1) == 0
        and redline_actions.get("command_rows") == len(redline_commands)
        and redline_actions.get("guard_ok_rows", 0) + redline_actions.get("guard_warn_rows", 0) + redline_actions.get("guard_fail_rows", 0) == len(redline_guardrails)
        and dashboard.get("has_redline_actions")
        else "warn",
        "status="
        f"{redline_actions.get('status', 'missing')} "
        f"actions={len(redline_action_rows)}/{redline_actions.get('action_rows', 0)} "
        f"ready={redline_actions.get('ready_to_confirm_rows', 0)} "
        f"commands={len(redline_commands)}/{redline_actions.get('command_rows', 0)} "
        f"write_cmds={redline_actions.get('write_command_rows', 0)} "
        f"guardrails={len(redline_guardrails)} "
        f"guard_fail={redline_actions.get('guard_fail_rows', 'missing')} "
        f"dashboard={dashboard.get('has_redline_actions')}",
    )
    add_check(
        checks,
        "next_actions",
        "ok"
        if NEXT_ACTIONS_READINESS.exists()
        and NEXT_ACTIONS_CSV.exists()
        and NEXT_ACTIONS_CHECKS.exists()
        and NEXT_ACTIONS_INDEX.exists()
        and NEXT_ACTIONS_REPORT.exists()
        and NEXT_ACTIONS_HTML.exists()
        and next_actions.get("status") == "ready"
        and next_actions.get("ready") is True
        and next_actions.get("action_rows", 0) >= 6
        and next_actions.get("fail_rows", 1) == 0
        and len(next_action_rows) == next_actions.get("action_rows")
        and len(next_action_checks) >= 6
        and dashboard.get("has_next_actions")
        else "warn",
        "status="
        f"{next_actions.get('status', 'missing')} "
        f"actions={next_actions.get('action_rows', 0)} "
        f"confirm={next_actions.get('requires_confirmation_rows', 0)} "
        f"manual={next_actions.get('manual_review_rows', 0)} "
        f"fail={next_actions.get('fail_rows', 'missing')} "
        f"dashboard={dashboard.get('has_next_actions')}",
    )
    catalogue_files_ok = (
        CATALOGUE_AUDIT_READINESS.exists()
        and CATALOGUE_AUDIT_EXPECTED.exists()
        and CATALOGUE_AUDIT_MISSING.exists()
        and CATALOGUE_AUDIT_CONFLICTS.exists()
        and CATALOGUE_AUDIT_SUMMARY.exists()
        and CATALOGUE_AUDIT_CHECKS.exists()
        and CATALOGUE_AUDIT_INDEX.exists()
        and CATALOGUE_AUDIT_REPORT.exists()
        and CATALOGUE_AUDIT_HTML.exists()
        and len(catalogue_audit_checks) >= 6
        and catalogue_audit.get("expected_links") == sum(meta_counts[year] for year in YEARS)
        and catalogue_audit.get("source_missing_rows", 1) == 0
        and catalogue_audit.get("fail_rows", 1) == 0
        and dashboard.get("has_catalogue_audit")
    )
    catalogue_gap = bool(catalogue_audit.get("missing_links") or catalogue_audit.get("conflict_links"))
    add_check(
        checks,
        "catalogue_audit",
        "ok" if catalogue_files_ok and not catalogue_gap else ("warn" if catalogue_files_ok else "fail"),
        "status="
        f"{catalogue_audit.get('status', 'missing')} "
        f"expected={catalogue_audit.get('expected_links', 0)} "
        f"existing={catalogue_audit.get('existing_correct_links', 0)} "
        f"missing={catalogue_audit.get('missing_links', 0)} "
        f"conflicts={catalogue_audit.get('conflict_links', 0)} "
        f"source_missing={catalogue_audit.get('source_missing_rows', 'missing')} "
        f"dashboard={dashboard.get('has_catalogue_audit')}",
    )
    catalogue_sync_ok = (
        CATALOGUE_SYNC_READINESS.exists()
        and CATALOGUE_SYNC_COMMANDS.exists()
        and CATALOGUE_SYNC_CHECKLIST.exists()
        and CATALOGUE_SYNC_PLAN.exists()
        and CATALOGUE_SYNC_INDEX.exists()
        and CATALOGUE_SYNC_REPORT.exists()
        and CATALOGUE_SYNC_HTML.exists()
        and catalogue_sync_preflight.get("ready") is True
        and catalogue_sync_preflight.get("guard_fail_rows", 1) == 0
        and catalogue_sync_preflight.get("planned_link_rows") == catalogue_audit.get("missing_links")
        and len(catalogue_sync_plan) == catalogue_sync_preflight.get("planned_link_rows")
        and len(catalogue_sync_commands) >= 7
        and len(catalogue_sync_checklist) >= 10
        and dashboard.get("has_catalogue_sync_preflight")
    )
    add_check(
        checks,
        "catalogue_sync_preflight",
        "ok" if catalogue_sync_ok else "warn",
        "status="
        f"{catalogue_sync_preflight.get('status', 'missing')} "
        f"ready={catalogue_sync_preflight.get('ready')} "
        f"planned={catalogue_sync_preflight.get('planned_link_rows', 0)} "
        f"guard_fail={catalogue_sync_preflight.get('guard_fail_rows', 'missing')} "
        f"commands={len(catalogue_sync_commands)} "
        f"plan_rows={len(catalogue_sync_plan)} "
        f"dashboard={dashboard.get('has_catalogue_sync_preflight')}",
    )
    add_check(
        checks,
        "rag_sync_plan",
        "ok"
        if RAG_SYNC_READINESS.exists()
        and RAG_SYNC_INDEX.exists()
        and RAG_SYNC_REPORT.exists()
        and RAG_SYNC_SUMMARY.exists()
        and RAG_SYNC_UPDATES.exists()
        and RAG_SYNC_CLASSIFICATION_CHANGES.exists()
        and RAG_SYNC_FIELD_CHANGES.exists()
        and RAG_SYNC_MISSING.exists()
        and rag_sync_plan.get("source_records") == sum(meta_counts[year] for year in YEARS)
        and rag_sync_plan.get("db_records") == db_stats.get("records")
        and rag_sync_plan.get("update_rows") == consistency["changed_records"]
        and rag_sync_plan.get("classification_change_rows") == consistency["industry_changed_records"]
        and dashboard.get("has_rag_sync_plan")
        else "warn",
        "status="
        f"{rag_sync_plan.get('status', 'missing')} "
        f"updates={rag_sync_plan.get('update_rows', 0)} "
        f"classification_changes={rag_sync_plan.get('classification_change_rows', 0)} "
        f"dashboard={dashboard.get('has_rag_sync_plan')}",
    )
    add_check(
        checks,
        "rag_text_coverage_plan",
        "ok"
        if RAG_TEXT_COVERAGE_READINESS.exists()
        and RAG_TEXT_COVERAGE_INDEX.exists()
        and RAG_TEXT_COVERAGE_REPORT.exists()
        and RAG_TEXT_MISSING.exists()
        and RAG_TEXT_EXISTING.exists()
        and RAG_TEXT_PRIORITY.exists()
        and RAG_TEXT_IMAGE.exists()
        and RAG_TEXT_BY_YEAR.exists()
        and RAG_TEXT_BY_INDUSTRY.exists()
        and RAG_TEXT_BY_BROKER.exists()
        and len(rag_text_coverage_index) >= 10
        and rag_text_coverage.get("total_records") == db_stats.get("records")
        and rag_text_coverage.get("with_text") == db_stats.get("has_text")
        and rag_text_coverage.get("without_text") == db_stats.get("records", 0) - db_stats.get("has_text", 0)
        and dashboard.get("has_rag_text_coverage")
        else "warn",
        "status="
        f"{rag_text_coverage.get('status', 'missing')} "
        f"with_text={rag_text_coverage.get('with_text', 0)} "
        f"without_text={rag_text_coverage.get('without_text', 0)} "
        f"priority={rag_text_coverage.get('priority_queue_rows', 0)} "
        f"dashboard={dashboard.get('has_rag_text_coverage')}",
    )
    add_check(
        checks,
        "rag_extract_plan",
        "ok"
        if RAG_EXTRACT_READINESS.exists()
        and RAG_EXTRACT_INDEX.exists()
        and RAG_EXTRACT_REPORT.exists()
        and RAG_EXTRACT_REVIEW_HTML.exists()
        and RAG_EXTRACT_NEXT_2026_100.exists()
        and RAG_EXTRACT_NEXT_2026_500.exists()
        and RAG_EXTRACT_NEXT_2025_100.exists()
        and RAG_EXTRACT_NEXT_2025_500.exists()
        and RAG_EXTRACT_PRIORITY.exists()
        and RAG_EXTRACT_YEAR_COMMANDS.exists()
        and RAG_EXTRACT_INDUSTRY.exists()
        and len(rag_extract_plan_index) >= 11
        and rag_extract_plan.get("missing_text_rows") == rag_text_coverage.get("without_text")
        and rag_extract_plan.get("extraction_ready_rows") == rag_text_coverage.get("extraction_ready_rows")
        and rag_extract_plan.get("next_2026_100_rows") == 100
        and rag_extract_plan.get("next_2025_100_rows") == 100
        and dashboard.get("has_rag_extract_plan")
        else "warn",
        "status="
        f"{rag_extract_plan.get('status', 'missing')} "
        f"missing={rag_extract_plan.get('missing_text_rows', 0)} "
        f"ready={rag_extract_plan.get('extraction_ready_rows', 0)} "
        f"next_2026_100={rag_extract_plan.get('next_2026_100_rows', 0)} "
        f"dashboard={dashboard.get('has_rag_extract_plan')}",
    )
    add_check(
        checks,
        "rag_extract_preflight",
        "ok"
        if RAG_EXTRACT_PREFLIGHT_READINESS.exists()
        and RAG_EXTRACT_PREFLIGHT_INDEX.exists()
        and RAG_EXTRACT_PREFLIGHT_REPORT.exists()
        and RAG_EXTRACT_PREFLIGHT_HTML.exists()
        and RAG_EXTRACT_PREFLIGHT_SUMMARY.exists()
        and RAG_EXTRACT_PREFLIGHT_GUARDRAILS.exists()
        and RAG_EXTRACT_PREFLIGHT_ISSUES.exists()
        and RAG_EXTRACT_PREFLIGHT_2026_100.exists()
        and RAG_EXTRACT_PREFLIGHT_2026_500.exists()
        and RAG_EXTRACT_PREFLIGHT_2025_100.exists()
        and RAG_EXTRACT_PREFLIGHT_2025_500.exists()
        and len(rag_extract_preflight_index) >= 11
        and len(rag_extract_preflight_summary) == 4
        and len(rag_extract_preflight_guardrails) >= 10
        and rag_extract_preflight.get("candidate_rows") == 1200
        and rag_extract_preflight.get("default_batch_rows") == 100
        and rag_extract_preflight.get("guard_fail_rows") == 0
        and rag_extract_preflight.get("requires_explicit_confirmation") is True
        and rag_extract_preflight.get("applied") is False
        and dashboard.get("has_rag_extract_preflight")
        else "warn",
        "status="
        f"{rag_extract_preflight.get('status', 'missing')} "
        f"ready={rag_extract_preflight.get('ready')} "
        f"rows={rag_extract_preflight.get('candidate_rows', 0)} "
        f"issues={rag_extract_preflight.get('issue_rows', 0)} "
        f"guard_fail={rag_extract_preflight.get('guard_fail_rows', 0)} "
        f"dashboard={dashboard.get('has_rag_extract_preflight')}",
    )
    add_check(
        checks,
        "rag_execution_packet",
        "ok"
        if RAG_EXECUTION_READINESS.exists()
        and RAG_EXECUTION_COMMANDS.exists()
        and RAG_EXECUTION_CHECKLIST.exists()
        and RAG_EXECUTION_INDEX.exists()
        and RAG_EXECUTION_REPORT.exists()
        and RAG_EXECUTION_HTML.exists()
        and len(rag_execution_commands) >= 10
        and len(rag_execution_checklist) >= 12
        and rag_execution_packet.get("status") == "ready_for_user_confirmation"
        and rag_execution_packet.get("ready") is True
        and rag_execution_packet.get("requires_explicit_confirmation") is True
        and rag_execution_packet.get("applied") is False
        and rag_execution_packet.get("guard_fail_rows") == 0
        and rag_execution_packet.get("expected_attempt_rows") == rag_extract_preflight.get("default_batch_rows")
        and rag_execution_packet.get("db_records") == db_stats.get("records")
        and rag_execution_packet.get("db_has_text") == db_stats.get("has_text")
        and dashboard.get("has_rag_execution_packet")
        else "warn",
        "status="
        f"{rag_execution_packet.get('status', 'missing')} "
        f"ready={rag_execution_packet.get('ready')} "
        f"attempts={rag_execution_packet.get('expected_attempt_rows', 0)} "
        f"guard_fail={rag_execution_packet.get('guard_fail_rows', 'missing')} "
        f"commands={len(rag_execution_commands)} "
        f"checklist={len(rag_execution_checklist)} "
        f"dashboard={dashboard.get('has_rag_execution_packet')}",
    )
    add_check(
        checks,
        "db_integrity",
        "ok" if db_stats.get("integrity_check") == "ok" else "fail",
        f"integrity={db_stats.get('integrity_check')}",
    )
    add_check(
        checks,
        "db_record_count",
        "ok" if db_stats.get("records") == sum(meta_counts[year] for year in YEARS) else "fail",
        f"db={db_stats.get('records')} metadata={sum(meta_counts[year] for year in YEARS)}",
    )
    add_check(
        checks,
        "output_vs_db_metadata",
        "ok" if consistency["changed_records"] == 0 else "warn",
        f"changed_records={consistency['changed_records']} industry_changed={consistency['industry_changed_records']}",
    )
    add_check(
        checks,
        "rag_text_coverage",
        "warn" if db_stats.get("has_text", 0) < db_stats.get("records", 0) else "ok",
        f"text={db_stats.get('has_text')} records={db_stats.get('records')}",
    )
    return checks


def add_check(checks: list[dict], name: str, status: str, detail: str) -> None:
    checks.append({"name": name, "status": status, "detail": detail})


def protected_summary_ok(refresh_summary: dict) -> bool:
    stats = protected_summary_stats(refresh_summary)
    return (
        stats["rows"] > 0
        and stats["same_rows"] == stats["rows"]
        and stats["exists_rows"] == stats["rows"]
        and stats["sha256_rows"] == stats["rows"]
    )


def protected_summary_detail(refresh_summary: dict) -> str:
    stats = protected_summary_stats(refresh_summary)
    return (
        f"protected_files={stats['rows']} "
        f"same={stats['same_rows']} "
        f"exists={stats['exists_rows']} "
        f"sha256={stats['sha256_rows']}"
    )


def write_checks_csv(path: Path, checks: list[dict]) -> None:
    write_csv(path, checks, ["name", "status", "detail"])


def write_markdown(path: Path, payload: dict) -> None:
    lines = [
        "# 外资研报库健康检查",
        "",
        f"- 生成时间: {payload['generated_at']}",
        f"- generation_id: {payload.get('generation_id', '')}",
        f"- Health checks: {payload.get('ok_rows', 0):,} ok / {payload.get('warn_rows', 0):,} warn / {payload.get('fail_rows', 0):,} fail / {payload.get('check_rows', 0):,} total",
        f"- PDF: {payload['pdf_counts'].get('total', 0):,}",
        f"- Metadata: {sum(payload['metadata_counts'].get(year, 0) for year in YEARS):,}",
        f"- Lib adoption: {payload.get('lib_adoption', {}).get('violation_count', 0):,} violations / {payload.get('lib_adoption', {}).get('allowed_local_helper_count', 0):,} allowed local helpers",
        f"- Rule candidate files: {len(payload.get('rule_candidates', [])):,}",
        f"- Rule review queue rows: {payload.get('rule_review_queue', {}).get('rows', 0):,}",
        f"- Review ID uniqueness: queue {payload.get('review_id_integrity', {}).get('rule_review_queue', {}).get('unique_ids', 0):,}/{payload.get('review_id_integrity', {}).get('rule_review_queue', {}).get('rows', 0):,} / template {payload.get('review_id_integrity', {}).get('review_decisions_template', {}).get('unique_ids', 0):,}/{payload.get('review_id_integrity', {}).get('review_decisions_template', {}).get('rows', 0):,}",
        f"- Approved rule candidate rows: {payload.get('approved_rule_candidates', {}).get('rows', 0):,}",
        f"- Rule review summary rows: {payload.get('rule_review_summary', {}).get('rows', 0):,}",
        f"- P2 rule plan: {payload.get('p2_rule_plan', {}).get('payload', {}).get('status', 'missing')}",
        f"- P2 fast lane preview: {payload.get('p2_fast_lane_preview', {}).get('payload', {}).get('action_rows', 0):,} actions",
        f"- Fast lane approval preview: {payload.get('fast_lane_approval_preview', {}).get('payload', {}).get('decision_rows', 0):,} decisions / {payload.get('fast_lane_approval_preview', {}).get('payload', {}).get('validation_issue_rows', 0):,} issues",
        f"- Fast lane risk gated: low {payload.get('fast_lane_risk_gated_preview', {}).get('payload', {}).get('low_risk_rows', 0):,} / medium {payload.get('fast_lane_risk_gated_preview', {}).get('payload', {}).get('medium_risk_rows', 0):,} / high {payload.get('fast_lane_risk_gated_preview', {}).get('payload', {}).get('high_risk_rows', 0):,}",
        f"- Fast lane low-risk spot check: {payload.get('fast_lane_low_risk_spot_check', {}).get('payload', {}).get('spot_check_rows', 0):,} sample / {payload.get('fast_lane_low_risk_spot_check', {}).get('payload', {}).get('low_risk_rows', 0):,} low-risk rows",
        f"- Fast lane low-risk apply preflight: {payload.get('fast_lane_low_risk_apply_preflight', {}).get('payload', {}).get('changed_rows', 0):,} changed / guard fail {payload.get('fast_lane_low_risk_apply_preflight', {}).get('payload', {}).get('guard_fail_rows', 0):,}",
        f"- Fast lane non-low review: medium {payload.get('fast_lane_non_low_review', {}).get('payload', {}).get('medium_rows', 0):,} / high {payload.get('fast_lane_non_low_review', {}).get('payload', {}).get('high_rows', 0):,}",
        f"- Manual review worklist: {payload.get('manual_review_worklist', {}).get('payload', {}).get('worklist_rows', 0):,} rows / {payload.get('manual_review_worklist', {}).get('payload', {}).get('unique_review_ids', 0):,} unique IDs",
        f"- Review packets: {payload.get('review_packets', {}).get('payload', {}).get('packet_count', 0):,}",
        f"- Review evidence: {payload.get('review_evidence', {}).get('payload', {}).get('summary_rows', 0):,} summary / {payload.get('review_evidence', {}).get('payload', {}).get('sample_rows', 0):,} samples / {payload.get('review_evidence', {}).get('payload', {}).get('fast_lane_rows', 0):,} fast lane / {payload.get('review_evidence', {}).get('payload', {}).get('fast_lane_draft_rows', 0):,} draft",
        f"- Review import: {payload.get('review_import', {}).get('payload', {}).get('status', 'missing')}",
        f"- Refresh: {payload.get('refresh', {}).get('payload', {}).get('status', 'missing')}",
        f"- Post-summary commands: {payload.get('post_summary', {}).get('payload', {}).get('status', 'missing')} / {payload.get('post_summary', {}).get('payload', {}).get('command_ok_rows', 0):,}/{payload.get('post_summary', {}).get('payload', {}).get('command_count', 0):,} ok / {payload.get('post_summary', {}).get('payload', {}).get('command_fail_rows', 0):,} fail",
        f"- Artifact manifest: {payload.get('artifact_manifest', {}).get('payload', {}).get('existing_count', 0):,}/{payload.get('artifact_manifest', {}).get('payload', {}).get('artifact_count', 0):,}",
        f"- Static view validation: {payload.get('static_view_validation', {}).get('payload', {}).get('status', 'missing')} / {payload.get('static_view_validation', {}).get('payload', {}).get('check_rows', 0):,} checks / {payload.get('static_view_validation', {}).get('payload', {}).get('fail_rows', 0):,} fails",
        f"- Project status: {payload.get('project_status', {}).get('payload', {}).get('status', 'missing')} / {payload.get('project_status', {}).get('payload', {}).get('scorecard_rows', 0):,} scorecard / {payload.get('project_status', {}).get('payload', {}).get('confirmation_rows', 0):,} confirmations",
        f"- Architecture audit: {payload.get('architecture_audit', {}).get('payload', {}).get('status', 'missing')} / {payload.get('architecture_audit', {}).get('payload', {}).get('root_script_rows', 0):,} scripts / {payload.get('architecture_audit', {}).get('payload', {}).get('config_externalization_candidates', 0):,} config candidates",
        f"- Config contracts: {payload.get('config_contracts', {}).get('payload', {}).get('status', 'missing')} / {payload.get('config_contracts', {}).get('payload', {}).get('golden_sample_rows', 0):,} golden / {payload.get('config_contracts', {}).get('payload', {}).get('golden_fail_rows', 0):,} golden fails",
        f"- Confirmation impact: {payload.get('confirmation_impact', {}).get('payload', {}).get('status', 'missing')} / {payload.get('confirmation_impact', {}).get('payload', {}).get('action_rows', 0):,} actions / guard fail {payload.get('confirmation_impact', {}).get('payload', {}).get('guard_fail_rows', 0):,}",
        f"- Redline actions: {payload.get('redline_actions', {}).get('payload', {}).get('status', 'missing')} / {payload.get('redline_actions', {}).get('payload', {}).get('ready_to_confirm_rows', 0):,}/{payload.get('redline_actions', {}).get('payload', {}).get('action_rows', 0):,} ready / write commands {payload.get('redline_actions', {}).get('payload', {}).get('write_command_rows', 0):,} / guard fail {payload.get('redline_actions', {}).get('payload', {}).get('guard_fail_rows', 0):,}",
        f"- Next actions: {payload.get('next_actions', {}).get('payload', {}).get('action_rows', 0):,} actions / {payload.get('next_actions', {}).get('payload', {}).get('requires_confirmation_rows', 0):,} confirmations / {payload.get('next_actions', {}).get('payload', {}).get('manual_review_rows', 0):,} manual reviews",
        f"- Catalogue audit: {payload.get('catalogue_audit', {}).get('payload', {}).get('existing_correct_links', 0):,}/{payload.get('catalogue_audit', {}).get('payload', {}).get('expected_links', 0):,} linked / {payload.get('catalogue_audit', {}).get('payload', {}).get('missing_links', 0):,} missing / {payload.get('catalogue_audit', {}).get('payload', {}).get('conflict_links', 0):,} conflicts",
        f"- Catalogue sync preflight: {payload.get('catalogue_sync_preflight', {}).get('payload', {}).get('status', 'missing')} / {payload.get('catalogue_sync_preflight', {}).get('payload', {}).get('planned_link_rows', 0):,} planned / guard fail {payload.get('catalogue_sync_preflight', {}).get('payload', {}).get('guard_fail_rows', 0):,}",
        f"- RAG sync plan: {payload.get('rag_sync_plan', {}).get('payload', {}).get('update_rows', 0):,} updates / {payload.get('rag_sync_plan', {}).get('payload', {}).get('classification_change_rows', 0):,} classification changes",
        f"- RAG text coverage plan: {payload.get('rag_text_coverage', {}).get('payload', {}).get('with_text', 0):,} with text / {payload.get('rag_text_coverage', {}).get('payload', {}).get('without_text', 0):,} missing",
        f"- RAG extract plan: {payload.get('rag_extract_plan', {}).get('payload', {}).get('next_2026_100_rows', 0):,} next 2026 / {payload.get('rag_extract_plan', {}).get('payload', {}).get('next_2025_100_rows', 0):,} next 2025",
        f"- RAG extract preflight: {payload.get('rag_extract_preflight', {}).get('payload', {}).get('candidate_rows', 0):,} rows / {payload.get('rag_extract_preflight', {}).get('payload', {}).get('issue_rows', 0):,} issues / {payload.get('rag_extract_preflight', {}).get('payload', {}).get('guard_fail_rows', 0):,} guard fails",
        f"- RAG execution packet: {payload.get('rag_execution_packet', {}).get('payload', {}).get('status', 'missing')} / {payload.get('rag_execution_packet', {}).get('payload', {}).get('expected_attempt_rows', 0):,} expected attempts / {payload.get('rag_execution_packet', {}).get('payload', {}).get('guard_fail_rows', 0):,} guard fails",
        f"- DB records: {payload['db'].get('records', 0):,}",
        f"- DB text: {payload['db'].get('has_text', 0):,}",
        f"- DB summary: {payload['db'].get('has_summary', 0):,}",
        "",
        "## Checks",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for check in payload["checks"]:
        lines.append(f"| {check['name']} | {check['status']} | {check['detail']} |")
    lines.extend(
        [
            "",
            "## Output vs DB",
            "",
            f"- missing_in_db: {payload['output_vs_db']['missing_in_db']:,}",
            f"- extra_in_db: {payload['output_vs_db']['extra_in_db']:,}",
            f"- changed_records: {payload['output_vs_db']['changed_records']:,}",
            f"- industry_changed_records: {payload['output_vs_db']['industry_changed_records']:,}",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
