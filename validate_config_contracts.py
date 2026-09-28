#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate externalized config contracts and classification golden samples."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path

from classify_reports import BROKER_PATTERNS_SORTED, parse_filename
from config import (
    AMBIGUOUS_TEXT_TICKERS,
    BROKER_ALIASES,
    COMPANY_ALIAS_CANONICAL,
    COMPANY_NOISE_PREFIXES,
    EXCLUDE_KEYWORDS,
    GENERIC_TICKER_CONTEXT_PATTERNS,
    INDUSTRY_ORDER,
    INDUSTRY_TAXONOMY,
    KEYWORD_WEIGHTS,
    KNOWN_COMPANIES,
    NON_COMPANY_TICKERS,
    RATING_ACTION_KEYWORDS,
    RATING_KEYWORDS,
    TICKER_COMPANY_ALIASES,
    TICKER_INDUSTRY,
)
from lib.config_loader import brokers_config, classification_rules_config, entities_config, refresh_workflow_config
from lib.io_utils import write_csv, write_json
from lib.paths import OUTPUT_DIR
from refresh_research_library import (
    REFRESH_STALE_OUTPUT_PLANNING,
    build_stale_plan,
    first_affected_command_index,
    select_stale_commands,
    workflow_commands,
)


OUTPUT_SUBDIR = OUTPUT_DIR / "config_contracts"
READINESS_JSON = OUTPUT_SUBDIR / "config_contracts_readiness.json"
CHECKS_CSV = OUTPUT_SUBDIR / "config_contract_checks.csv"
SHAPES_CSV = OUTPUT_SUBDIR / "config_runtime_shapes.csv"
GOLDEN_CSV = OUTPUT_SUBDIR / "classification_golden_samples.csv"
INDEX_CSV = OUTPUT_SUBDIR / "config_contracts_index.csv"
REPORT_MD = OUTPUT_SUBDIR / "config_contracts.md"
EXPECTED_REFRESH_GROUP_COUNTS = {
    "dry_run": 35,
    "write": 40,
    "post_summary": 8,
    "final_consistency": 6,
}
EXPECTED_REFRESH_SELECTOR_ANCHORS = {
    "dry_run": ["architecture_audit_dry_run", "static_view_validation_dry_run"],
    "write": ["architecture_audit", "dashboard_pass_3"],
    "final_consistency": [
        "static_view_validation_after_post_summary",
        "generation_contract_acceptance",
    ],
}
EXPECTED_REFRESH_POST_SUMMARY_ORDER = [
    "script_consolidation_after_refresh_summary",
    "architecture_audit_after_refresh_summary",
    "next_actions_after_refresh_summary",
    "manual_review_worklist_after_refresh_summary",
    "confirmation_impact_after_refresh_summary",
    "redline_actions_after_refresh_summary",
    "project_status_after_refresh_summary",
    "artifact_manifest_after_post_summary",
]
EXPECTED_REFRESH_OUTPUT_ROWS = 50

CHECK_FIELDS = ["name", "status", "detail"]
SHAPE_FIELDS = ["name", "kind", "size", "detail"]
GOLDEN_FIELDS = [
    "sample_id",
    "filename",
    "expected_broker",
    "actual_broker",
    "expected_industry_l1",
    "actual_industry_l1",
    "expected_industry_l2",
    "actual_industry_l2",
    "expected_is_industry_report",
    "actual_is_industry_report",
    "expected_rating",
    "actual_rating",
    "expected_rating_action",
    "actual_rating_action",
    "status",
]
INDEX_FIELDS = ["file", "rows", "description"]

GOLDEN_SAMPLES = [
    {
        "sample_id": "broker_goldman_ai_infra",
        "filename": "/tmp/2026-01-02-Goldman Sachs-AI Infrastructure Data Center.pdf",
        "broker": "高盛",
        "industry_l1": "人工智能与数字经济",
        "industry_l2": "AI基础设施",
        "is_industry_report": False,
    },
    {
        "sample_id": "classification_ev_battery",
        "filename": "/tmp/2026-01-02-Goldman Sachs-Electric Vehicle Battery Supply Chain.pdf",
        "broker": "高盛",
        "industry_l1": "汽车与出行",
        "industry_l2": "电动车与电池",
        "is_industry_report": False,
    },
    {
        "sample_id": "classification_biotech",
        "filename": "/tmp/2026-01-02-Goldman Sachs-Biotech Oncology Innovation.pdf",
        "broker": "高盛",
        "industry_l1": "医疗健康",
        "industry_l2": "创新药与生物技术",
        "is_industry_report": False,
    },
    {
        "sample_id": "classification_china_internet",
        "filename": "/tmp/2026-01-02-Goldman Sachs-China Internet Ecommerce.pdf",
        "broker": "高盛",
        "industry_l1": "科技与互联网",
        "industry_l2": "互联网平台",
        "is_industry_report": False,
    },
    {
        "sample_id": "classification_solar_storage",
        "filename": "/tmp/2026-01-02-Goldman Sachs-Solar Energy Storage.pdf",
        "broker": "高盛",
        "industry_l1": "能源",
        "industry_l2": "光伏与风电",
        "is_industry_report": False,
    },
    {
        "sample_id": "short_keyword_revenue_preview",
        "filename": "/tmp/2026-01-02-Goldman Sachs-Revenue Preview.pdf",
        "broker": "高盛",
        "industry_l1": "其他",
        "industry_l2": "",
        "is_industry_report": True,
    },
    {
        "sample_id": "short_keyword_raising_target",
        "filename": "/tmp/2026-01-02-Goldman Sachs-Raising Target Price.pdf",
        "broker": "高盛",
        "industry_l1": "其他",
        "industry_l2": "",
        "is_industry_report": True,
        "rating": "上调",
    },
    {
        "sample_id": "broker_cacib",
        "filename": "/tmp/2026-01-02-CACIB-China Banks Outlook.pdf",
        "broker": "东方汇理",
        "industry_l1": "金融",
        "industry_l2": "银行",
        "is_industry_report": False,
    },
    {
        "sample_id": "broker_socgen",
        "filename": "/tmp/2026-01-02-Societe Generale-Macro Strategy.pdf",
        "broker": "法国兴业",
        "industry_l1": "宏观与策略",
        "industry_l2": "策略",
        "is_industry_report": False,
    },
    {
        "sample_id": "broker_bofa",
        "filename": "/tmp/2026-01-02-BofA Global Research-Semiconductor WFE Update.pdf",
        "broker": "美银",
        "industry_l1": "人工智能与数字经济",
        "industry_l2": "半导体-设备",
        "is_industry_report": False,
    },
    {
        "sample_id": "company_tesla",
        "filename": "/tmp/2026-01-02-J.P. Morgan-Tesla Model Update.pdf",
        "broker": "摩根大通",
        "industry_l1": "汽车与出行",
        "industry_l2": "整车与零部件",
        "is_industry_report": False,
    },
    {
        "sample_id": "broker_bmo_prefixed_ticker",
        "filename": "/tmp/2026-01-02-BMO-BIIB-NSDQ-A-Beta Turns SubQ.pdf",
        "broker": "BMO",
        "industry_l1": "医疗健康",
        "industry_l2": "",
        "is_industry_report": False,
    },
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate externalized config contracts.")
    parser.add_argument("--dry-run", action="store_true", help="Print summary without writing output artifacts.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    checks = build_checks()
    shapes = build_shapes()
    golden_rows = build_golden_rows()
    checks.extend(golden_checks(golden_rows))
    status_counts = Counter(row["status"] for row in checks)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ok" if status_counts.get("fail", 0) == 0 else "fail",
        "ready": status_counts.get("fail", 0) == 0,
        "check_rows": len(checks),
        "ok_rows": status_counts.get("ok", 0),
        "warn_rows": status_counts.get("warn", 0),
        "fail_rows": status_counts.get("fail", 0),
        "broker_alias_rows": len(BROKER_ALIASES),
        "broker_pattern_rows": len(BROKER_PATTERNS_SORTED),
        "shape_rows": len(shapes),
        "golden_sample_rows": len(golden_rows),
        "golden_fail_rows": sum(row["status"] != "ok" for row in golden_rows),
        "readiness_file": "config_contracts/config_contracts_readiness.json",
        "checks_file": "config_contracts/config_contract_checks.csv",
        "shapes_file": "config_contracts/config_runtime_shapes.csv",
        "golden_samples_file": "config_contracts/classification_golden_samples.csv",
        "index_file": "config_contracts/config_contracts_index.csv",
        "report_file": "config_contracts/config_contracts.md",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "config/brokers.yaml",
            "config/classification_rules.yaml",
            "config/entities.yaml",
            "config/refresh_workflow.yaml",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "整理后/",
            "rag_data/reports.db",
        ],
    }
    index_rows = build_index(checks, shapes, golden_rows)
    if args.dry_run:
        print("dry-run: no files written")
    else:
        OUTPUT_SUBDIR.mkdir(parents=True, exist_ok=True)
        write_json(READINESS_JSON, payload)
        write_csv(CHECKS_CSV, checks, CHECK_FIELDS)
        write_csv(SHAPES_CSV, shapes, SHAPE_FIELDS)
        write_csv(GOLDEN_CSV, golden_rows, GOLDEN_FIELDS)
        write_csv(INDEX_CSV, index_rows, INDEX_FIELDS)
        write_report(REPORT_MD, payload, checks, golden_rows)
        print(f"wrote {OUTPUT_SUBDIR}")
    print(
        "config_contracts="
        f"status={payload['status']} checks={payload['check_rows']} "
        f"ok={payload['ok_rows']} warn={payload['warn_rows']} fail={payload['fail_rows']} "
        f"golden={payload['golden_sample_rows']} golden_fail={payload['golden_fail_rows']}"
    )
    if payload["fail_rows"]:
        raise SystemExit(1)


def build_checks() -> list[dict]:
    broker_config = brokers_config()
    classification_config = classification_rules_config()
    entity_config = entities_config()
    refresh_config = refresh_workflow_config()
    loaded_aliases = broker_config.broker_aliases
    expected_patterns = sorted(BROKER_ALIASES.keys(), key=len, reverse=True)
    checks = [
        check(
            "broker_aliases_runtime_match",
            loaded_aliases == BROKER_ALIASES,
            f"yaml={len(loaded_aliases)} runtime={len(BROKER_ALIASES)}",
        ),
        check(
            "broker_patterns_runtime_match",
            expected_patterns == BROKER_PATTERNS_SORTED,
            f"expected={len(expected_patterns)} runtime={len(BROKER_PATTERNS_SORTED)}",
        ),
        check(
            "broker_alias_keys_non_empty",
            all(key for key in loaded_aliases),
            f"blank_keys={sum(1 for key in loaded_aliases if not key)}",
        ),
        check(
            "broker_alias_values_non_empty",
            all(value for value in loaded_aliases.values()),
            f"blank_values={sum(1 for value in loaded_aliases.values() if not value)}",
        ),
        check(
            "classification_runtime_constants_present",
            all(size > 0 for size in classification_sizes().values()),
            " ".join(f"{name}={size}" for name, size in classification_sizes().items()),
        ),
        check(
            "classification_rules_runtime_match",
            classification_config.industry_taxonomy == INDUSTRY_TAXONOMY
            and classification_config.keyword_weights == KEYWORD_WEIGHTS
            and classification_config.ticker_industry == TICKER_INDUSTRY
            and classification_config.rating_keywords == RATING_KEYWORDS
            and classification_config.rating_action_keywords == RATING_ACTION_KEYWORDS
            and classification_config.industry_order == INDUSTRY_ORDER
            and classification_config.exclude_keywords == EXCLUDE_KEYWORDS,
            " ".join(f"{name}={size}" for name, size in classification_sizes().items()),
        ),
        check(
            "entities_runtime_match",
            entity_config.known_companies == KNOWN_COMPANIES
            and entity_config.company_noise_prefixes == COMPANY_NOISE_PREFIXES
            and entity_config.ambiguous_text_tickers == AMBIGUOUS_TEXT_TICKERS
            and entity_config.non_company_tickers == NON_COMPANY_TICKERS
            and entity_config.generic_ticker_context_patterns == GENERIC_TICKER_CONTEXT_PATTERNS
            and entity_config.ticker_company_aliases == TICKER_COMPANY_ALIASES
            and entity_config.company_alias_canonical == COMPANY_ALIAS_CANONICAL,
            " ".join(f"{name}={size}" for name, size in entity_sizes().items()),
        ),
        check(
            "refresh_workflow_required_groups",
            all(group in refresh_config.command_groups for group in EXPECTED_REFRESH_GROUP_COUNTS),
            " ".join(f"{group}={len(refresh_config.command_groups.get(group, []))}" for group in EXPECTED_REFRESH_GROUP_COUNTS),
        ),
        check(
            "refresh_workflow_group_counts",
            all(len(refresh_config.command_groups.get(group, [])) == count for group, count in EXPECTED_REFRESH_GROUP_COUNTS.items()),
            " ".join(f"{group}={len(refresh_config.command_groups.get(group, []))}/{count}" for group, count in EXPECTED_REFRESH_GROUP_COUNTS.items()),
        ),
        check(
            "refresh_workflow_templates_valid",
            refresh_workflow_templates_valid(refresh_config.command_groups),
            f"python_files={len(refresh_config.python_files)} commands={sum(len(rows) for rows in refresh_config.command_groups.values())}",
        ),
        check(
            "refresh_workflow_selector_anchors",
            refresh_workflow_selector_anchors_present(refresh_config.command_groups),
            " ".join(f"{group}={','.join(labels)}" for group, labels in EXPECTED_REFRESH_SELECTOR_ANCHORS.items()),
        ),
        check(
            "refresh_workflow_post_summary_order",
            refresh_workflow_post_summary_order(refresh_config.command_groups),
            ",".join(EXPECTED_REFRESH_POST_SUMMARY_ORDER),
        ),
        check(
            "refresh_workflow_metadata_coverage",
            refresh_workflow_metadata_coverage(refresh_config.command_groups),
            refresh_workflow_metadata_detail(refresh_config.command_groups),
        ),
        check(
            "refresh_workflow_affected_selectors",
            refresh_workflow_affected_selectors(),
            "config/entities.yaml->config_contracts_dry_run build_architecture_audit.py->py_compile validate_static_views.py->static_view_validation_after_post_summary output/review_evidence->review_evidence output/script_consolidation->script_consolidation_plan",
        ),
        check(
            "refresh_workflow_stale_planning",
            refresh_workflow_stale_planning(),
            "fresh_same_file skipped; missing_output runs; downstream fresh forced after stale",
        ),
        check(
            "refresh_workflow_generated_dependencies",
            refresh_workflow_generated_dependencies(),
            refresh_workflow_generated_dependency_detail(),
        ),
    ]
    return checks


def expected_refresh_generated_inputs() -> dict[str, list[str]]:
    dashboard_inputs = [
        "output/health/",
        "output/rule_candidates/",
        "output/p2_rule_plan/",
        "output/p2_fast_lane_preview/",
        "output/fast_lane_approval_preview/",
        "output/fast_lane_risk_audit/",
        "output/fast_lane_risk_gated_preview/",
        "output/fast_lane_low_risk_spot_check/",
        "output/fast_lane_low_risk_apply_preflight/",
        "output/fast_lane_non_low_review/",
        "output/review_packets/",
        "output/review_evidence/",
        "output/review_decision_import/",
        "output/manifest/",
        "output/static_view_validation/",
        "output/project_status/",
        "output/confirmation_impact/",
        "output/redline_actions/",
        "output/manual_review_worklist/",
        "output/next_actions/",
        "output/catalogue_audit/",
        "output/catalogue_sync_preflight/",
        "output/p2_formalize/",
        "output/rag_sync_plan/",
        "output/rag_text_coverage/",
        "output/rag_extract_plan/",
        "output/rag_extract_preflight/",
        "output/rag_execution_packet/",
        "output/script_consolidation/",
    ]
    manual_review_inputs = [
        "output/next_actions/",
        "output/fast_lane_non_low_review/",
        "output/review_packets/",
        "output/rule_candidates/",
        "output/review_evidence/",
    ]
    next_actions_inputs = [
        "output/health/",
        "output/rag_execution_packet/",
        "output/rag_text_coverage/",
        "output/fast_lane_low_risk_apply_preflight/",
        "output/fast_lane_non_low_review/",
        "output/review_packets/",
        "output/review_evidence/",
        "output/p2_rule_plan/",
        "output/p2_fast_lane_preview/",
        "output/static_view_validation/",
        "output/refresh/",
        "output/catalogue_audit/",
        "output/catalogue_sync_preflight/",
        "output/architecture_audit/",
        "output/script_consolidation/",
    ]
    confirmation_inputs = [
        "output/next_actions/",
        "output/rag_execution_packet/",
        "output/fast_lane_low_risk_apply_preflight/",
        "output/catalogue_sync_preflight/",
    ]
    redline_inputs = ["output/confirmation_impact/", "output/next_actions/"]
    project_status_inputs = [
        "output/architecture_audit/",
        "output/catalogue_audit/",
        "output/catalogue_sync_preflight/",
        "output/confirmation_impact/",
        "output/diagnostics/",
        "output/fast_lane_low_risk_apply_preflight/",
        "output/fast_lane_non_low_review/",
        "output/health/",
        "output/manual_review_worklist/",
        "output/next_actions/",
        "output/p2_fast_lane_preview/",
        "output/p2_rule_plan/",
        "output/rag_execution_packet/",
        "output/rag_text_coverage/",
        "output/redline_actions/",
        "output/refresh/",
        "output/rule_candidates/",
        "output/static_view_validation/",
        "output/script_consolidation/",
    ]
    artifact_manifest_inputs = [
        "output/research_dashboard.html",
        "output/diagnostics/",
        "output/config_contracts/",
        "output/rule_candidates/",
        "output/review_evidence/",
        "output/fast_lane_approval_preview/",
        "output/fast_lane_risk_audit/",
        "output/fast_lane_risk_gated_preview/",
        "output/fast_lane_low_risk_spot_check/",
        "output/fast_lane_low_risk_apply_preflight/",
        "output/fast_lane_non_low_review/",
        "output/manual_review_worklist/",
        "output/rag_text_coverage/",
        "output/rag_extract_plan/",
        "output/rag_extract_preflight/",
        "output/rag_execution_packet/",
        "output/p2_formalize/",
        "output/rag_sync_plan/",
        "output/p2_fast_lane_preview/",
        "output/review_packets/",
        "output/review_decision_import/",
        "output/p2_rule_plan/",
        "output/catalogue_audit/",
        "output/catalogue_sync_preflight/",
        "output/architecture_audit/",
        "output/script_consolidation/",
        "output/next_actions/",
        "output/confirmation_impact/",
        "output/redline_actions/",
        "output/project_status/",
        "output/static_view_validation/",
        "output/health/",
        "output/refresh/",
    ]
    health_inputs = [
        "output/research_dashboard.html",
        "output/diagnostics/",
        "output/config_contracts/",
        "output/rule_candidates/",
        "output/p2_rule_plan/",
        "output/p2_fast_lane_preview/",
        "output/fast_lane_approval_preview/",
        "output/fast_lane_risk_audit/",
        "output/fast_lane_risk_gated_preview/",
        "output/fast_lane_low_risk_spot_check/",
        "output/fast_lane_low_risk_apply_preflight/",
        "output/fast_lane_non_low_review/",
        "output/manual_review_worklist/",
        "output/review_packets/",
        "output/review_evidence/",
        "output/review_decision_import/",
        "output/rag_text_coverage/",
        "output/rag_extract_plan/",
        "output/rag_extract_preflight/",
        "output/rag_execution_packet/",
        "output/p2_formalize/",
        "output/rag_sync_plan/",
        "output/catalogue_audit/",
        "output/catalogue_sync_preflight/",
        "output/architecture_audit/",
        "output/script_consolidation/",
        "output/next_actions/",
        "output/confirmation_impact/",
        "output/redline_actions/",
        "output/project_status/",
        "output/manifest/",
        "output/static_view_validation/",
        "output/refresh/",
    ]
    static_view_inputs = [
        "output/research_dashboard.html",
        "output/health/",
        "output/manifest/",
        "output/rag_execution_packet/",
        "output/rag_extract_preflight/",
        "output/next_actions/",
        "output/confirmation_impact/",
        "output/redline_actions/",
        "output/project_status/",
        "output/manual_review_worklist/",
        "output/catalogue_audit/",
        "output/catalogue_sync_preflight/",
        "output/script_consolidation/",
    ]
    return {
        "dashboard_pass_1": dashboard_inputs,
        "dashboard_pass_2": dashboard_inputs,
        "dashboard_pass_3": dashboard_inputs,
        "dashboard_after_post_summary": dashboard_inputs,
        "review_evidence": ["output/rule_candidates/"],
        "fast_lane_approval_preview": ["output/rule_candidates/", "output/review_evidence/"],
        "fast_lane_risk_audit": ["output/fast_lane_approval_preview/", "output/review_evidence/"],
        "fast_lane_risk_gated_preview": [
            "output/rule_candidates/",
            "output/fast_lane_approval_preview/",
            "output/fast_lane_risk_audit/",
        ],
        "fast_lane_low_risk_spot_check": ["output/fast_lane_risk_gated_preview/", "output/review_evidence/"],
        "fast_lane_low_risk_apply_preflight": [
            "output/rule_candidates/",
            "output/fast_lane_risk_gated_preview/",
            "output/fast_lane_low_risk_spot_check/",
        ],
        "fast_lane_non_low_review": [
            "output/fast_lane_risk_gated_preview/",
            "output/fast_lane_risk_audit/",
            "output/review_evidence/",
        ],
        "manual_review_worklist": manual_review_inputs,
        "manual_review_worklist_after_static_validation": manual_review_inputs,
        "manual_review_worklist_after_refresh_summary": manual_review_inputs,
        "rag_extract_plan": ["output/rag_text_coverage/"],
        "rag_extract_preflight": ["output/rag_extract_plan/"],
        "rag_execution_packet": ["output/rag_extract_preflight/"],
        "p2_formalize_plan": ["output/p2_tmp/"],
        "p2_fast_lane_preview": ["output/review_evidence/"],
        "review_packets": [
            "output/rule_candidates/",
            "output/review_evidence/",
            "output/fast_lane_approval_preview/",
            "output/fast_lane_risk_audit/",
            "output/fast_lane_risk_gated_preview/",
            "output/fast_lane_low_risk_spot_check/",
            "output/fast_lane_low_risk_apply_preflight/",
            "output/fast_lane_non_low_review/",
        ],
        "review_import_plan": ["output/review_packets/", "output/rule_candidates/"],
        "p2_rule_plan": ["output/rule_candidates/"],
        "catalogue_sync_preflight": ["output/catalogue_audit/"],
        "script_consolidation_plan": ["output/refresh/"],
        "script_consolidation_after_refresh_summary": ["output/refresh/"],
        "architecture_audit": ["output/health/", "output/refresh/", "output/script_consolidation/"],
        "architecture_audit_after_refresh_summary": ["output/health/", "output/refresh/", "output/script_consolidation/"],
        "next_actions": next_actions_inputs,
        "next_actions_after_refresh_summary": next_actions_inputs,
        "confirmation_impact": confirmation_inputs,
        "confirmation_impact_after_static_validation": confirmation_inputs,
        "confirmation_impact_after_refresh_summary": confirmation_inputs,
        "redline_actions": redline_inputs,
        "redline_actions_after_static_validation": redline_inputs,
        "redline_actions_after_refresh_summary": redline_inputs,
        "project_status": project_status_inputs,
        "project_status_after_static_validation": project_status_inputs,
        "project_status_after_refresh_summary": project_status_inputs,
        "artifact_manifest": artifact_manifest_inputs,
        "artifact_manifest_after_post_summary": artifact_manifest_inputs,
        "static_view_validation": static_view_inputs,
        "static_view_validation_after_post_summary": static_view_inputs,
        "health_after_post_summary": health_inputs,
    }


def refresh_workflow_generated_dependencies() -> bool:
    return not missing_refresh_generated_inputs()


def refresh_workflow_generated_dependency_detail() -> str:
    expected = expected_refresh_generated_inputs()
    missing = missing_refresh_generated_inputs()
    expected_deps = sum(len(deps) for deps in expected.values())
    sample = ",".join(f"{label}:{dep}" for label, dep in missing[:3])
    return f"labels={len(expected)} deps={expected_deps} missing={len(missing)} sample={sample}"


def missing_refresh_generated_inputs() -> list[tuple[str, str]]:
    decisions = Path("output/review_packets/review_decisions_template.csv")
    commands = {
        command["label"]: command
        for group_name in ("write", "post_summary", "final_consistency")
        for command in workflow_commands(group_name, decisions)
    }
    missing: list[tuple[str, str]] = []
    for label, deps in expected_refresh_generated_inputs().items():
        inputs = set(commands.get(label, {}).get("inputs", []))
        for dep in deps:
            if dep not in inputs:
                missing.append((label, dep))
    return missing


def refresh_workflow_post_summary_order(command_groups: dict[str, list[dict[str, object]]]) -> bool:
    return [str(command.get("label", "")) for command in command_groups.get("post_summary", [])] == EXPECTED_REFRESH_POST_SUMMARY_ORDER


def refresh_workflow_stale_planning() -> bool:
    decisions = Path("output/review_packets/review_decisions_template.csv")
    write_commands = workflow_commands("write", decisions)
    p2_rule_plan = next((command for command in write_commands if command["label"] == "p2_rule_plan"), None)
    synthetic = [
        {
            "label": "fresh_same_file",
            "inputs": ["config/refresh_workflow.yaml"],
            "outputs": ["config/refresh_workflow.yaml"],
        },
        {
            "label": "missing_output",
            "inputs": ["config/refresh_workflow.yaml"],
            "outputs": ["output/__missing_stale_contract__/"],
        },
        {
            "label": "fresh_after_missing",
            "inputs": ["config/refresh_workflow.yaml"],
            "outputs": ["config/refresh_workflow.yaml"],
        },
    ]
    plan = build_stale_plan(synthetic)
    selected, skipped, planned = select_stale_commands(synthetic, plan)
    return (
        REFRESH_STALE_OUTPUT_PLANNING
        and p2_rule_plan is not None
        and "output/p2_rule_plan/" in p2_rule_plan["outputs"]
        and [command["label"] for command in selected] == ["missing_output", "fresh_after_missing"]
        and skipped == ["fresh_same_file"]
        and planned[0]["status"] == "fresh"
        and planned[0]["action"] == "skip_fresh"
        and planned[1]["status"] == "missing_output"
        and planned[1]["action"] == "run"
        and planned[2]["status"] == "fresh"
        and planned[2]["action"] == "run"
        and planned[2]["reason"] == "upstream_scheduled"
    )


def refresh_workflow_affected_selectors() -> bool:
    decisions = Path("output/review_packets/review_decisions_template.csv")
    dry_run = workflow_commands("dry_run", decisions)
    write = workflow_commands("write", decisions)
    final_consistency = workflow_commands("final_consistency", decisions)
    dry_config_index = first_affected_command_index(dry_run, ["config/entities.yaml"])
    dry_arch_index = first_affected_command_index(dry_run, ["build_architecture_audit.py"])
    final_static_index = first_affected_command_index(final_consistency, ["validate_static_views.py"])
    write_review_evidence_index = first_affected_command_index(write, ["output/review_evidence/"])
    write_p2_rule_plan_index = first_affected_command_index(write, ["output/p2_rule_plan/"])
    write_script_plan_index = first_affected_command_index(write, ["output/script_consolidation/"])
    return (
        dry_config_index is not None
        and dry_run[dry_config_index]["label"] == "config_contracts_dry_run"
        and dry_arch_index is not None
        and dry_run[dry_arch_index]["label"] == "py_compile"
        and final_static_index is not None
        and final_consistency[final_static_index]["label"] == "static_view_validation_after_post_summary"
        and write_review_evidence_index is not None
        and write[write_review_evidence_index]["label"] == "review_evidence"
        and write_p2_rule_plan_index is not None
        and write[write_p2_rule_plan_index]["label"] == "p2_rule_plan"
        and write_script_plan_index is not None
        and write[write_script_plan_index]["label"] == "script_consolidation_plan"
    )


def refresh_workflow_metadata_coverage(command_groups: dict[str, list[dict[str, object]]]) -> bool:
    commands = [command for rows in command_groups.values() for command in rows]
    output_rows = sum(bool(command.get("outputs")) for command in commands)
    return (
        all(command.get("inputs") for command in commands)
        and all(command.get("redline_targets") for command in commands)
        and output_rows == EXPECTED_REFRESH_OUTPUT_ROWS
    )


def refresh_workflow_metadata_detail(command_groups: dict[str, list[dict[str, object]]]) -> str:
    commands = [command for rows in command_groups.values() for command in rows]
    input_rows = sum(bool(command.get("inputs")) for command in commands)
    redline_rows = sum(bool(command.get("redline_targets")) for command in commands)
    output_rows = sum(bool(command.get("outputs")) for command in commands)
    return f"inputs={input_rows}/{len(commands)} outputs={output_rows}/{EXPECTED_REFRESH_OUTPUT_ROWS} redlines={redline_rows}/{len(commands)}"


def refresh_workflow_selector_anchors_present(command_groups: dict[str, list[dict[str, object]]]) -> bool:
    for group, required_labels in EXPECTED_REFRESH_SELECTOR_ANCHORS.items():
        labels = {str(command.get("label", "")) for command in command_groups.get(group, [])}
        if not all(label in labels for label in required_labels):
            return False
    return True


def refresh_workflow_templates_valid(command_groups: dict[str, list[dict[str, object]]]) -> bool:
    allowed_placeholders = {"{python}", "{python_files}", "{decisions}"}
    for commands in command_groups.values():
        labels = [str(command.get("label", "")) for command in commands]
        if len(labels) != len(set(labels)):
            return False
        for command in commands:
            cmd = command.get("cmd")
            if not isinstance(cmd, list) or not cmd:
                return False
            for part in cmd:
                if not isinstance(part, str):
                    return False
                if part.startswith("{") and part.endswith("}") and part not in allowed_placeholders:
                    return False
    return True


def entity_sizes() -> dict[str, int]:
    return {
        "KNOWN_COMPANIES": len(KNOWN_COMPANIES),
        "COMPANY_NOISE_PREFIXES": len(COMPANY_NOISE_PREFIXES),
        "AMBIGUOUS_TEXT_TICKERS": len(AMBIGUOUS_TEXT_TICKERS),
        "NON_COMPANY_TICKERS": len(NON_COMPANY_TICKERS),
        "GENERIC_TICKER_CONTEXT_PATTERNS": len(GENERIC_TICKER_CONTEXT_PATTERNS),
        "TICKER_COMPANY_ALIASES": len(TICKER_COMPANY_ALIASES),
        "COMPANY_ALIAS_CANONICAL": len(COMPANY_ALIAS_CANONICAL),
    }


def classification_sizes() -> dict[str, int]:
    return {
        "INDUSTRY_TAXONOMY": len(INDUSTRY_TAXONOMY),
        "KEYWORD_WEIGHTS": len(KEYWORD_WEIGHTS),
        "TICKER_INDUSTRY": len(TICKER_INDUSTRY),
        "RATING_KEYWORDS": len(RATING_KEYWORDS),
        "RATING_ACTION_KEYWORDS": len(RATING_ACTION_KEYWORDS),
        "INDUSTRY_ORDER": len(INDUSTRY_ORDER),
        "EXCLUDE_KEYWORDS": len(EXCLUDE_KEYWORDS),
    }


def build_shapes() -> list[dict]:
    subcategory_count = sum(len(config.get("sub_categories", {})) for config in INDUSTRY_TAXONOMY.values())
    keyword_count = sum(len(config.get("keywords_l1", [])) for config in INDUSTRY_TAXONOMY.values())
    return [
        {"name": "BROKER_ALIASES", "kind": "dict", "size": len(BROKER_ALIASES), "detail": "externalized=config/brokers.yaml"},
        {"name": "BROKER_PATTERNS_SORTED", "kind": "list", "size": len(BROKER_PATTERNS_SORTED), "detail": "derived from broker aliases"},
        {
            "name": "INDUSTRY_TAXONOMY",
            "kind": "dict",
            "size": len(INDUSTRY_TAXONOMY),
            "detail": f"externalized=config/classification_rules.yaml l1_keywords={keyword_count} subcategories={subcategory_count}",
        },
        {"name": "KEYWORD_WEIGHTS", "kind": "dict", "size": len(KEYWORD_WEIGHTS), "detail": "externalized=config/classification_rules.yaml"},
        {"name": "TICKER_INDUSTRY", "kind": "dict", "size": len(TICKER_INDUSTRY), "detail": "externalized=config/classification_rules.yaml"},
        {"name": "RATING_KEYWORDS", "kind": "dict", "size": len(RATING_KEYWORDS), "detail": "externalized=config/classification_rules.yaml"},
        {
            "name": "RATING_ACTION_KEYWORDS",
            "kind": "dict",
            "size": len(RATING_ACTION_KEYWORDS),
            "detail": "externalized=config/classification_rules.yaml",
        },
        {"name": "INDUSTRY_ORDER", "kind": "list", "size": len(INDUSTRY_ORDER), "detail": "externalized=config/classification_rules.yaml"},
        {"name": "EXCLUDE_KEYWORDS", "kind": "set", "size": len(EXCLUDE_KEYWORDS), "detail": "externalized=config/classification_rules.yaml"},
        {"name": "KNOWN_COMPANIES", "kind": "dict", "size": len(KNOWN_COMPANIES), "detail": "externalized=config/entities.yaml"},
        {"name": "COMPANY_NOISE_PREFIXES", "kind": "set", "size": len(COMPANY_NOISE_PREFIXES), "detail": "externalized=config/entities.yaml"},
        {"name": "AMBIGUOUS_TEXT_TICKERS", "kind": "set", "size": len(AMBIGUOUS_TEXT_TICKERS), "detail": "externalized=config/entities.yaml"},
        {"name": "NON_COMPANY_TICKERS", "kind": "set", "size": len(NON_COMPANY_TICKERS), "detail": "externalized=config/entities.yaml"},
        {
            "name": "GENERIC_TICKER_CONTEXT_PATTERNS",
            "kind": "list",
            "size": len(GENERIC_TICKER_CONTEXT_PATTERNS),
            "detail": "externalized=config/entities.yaml",
        },
        {"name": "TICKER_COMPANY_ALIASES", "kind": "dict", "size": len(TICKER_COMPANY_ALIASES), "detail": "externalized=config/entities.yaml"},
        {"name": "COMPANY_ALIAS_CANONICAL", "kind": "dict", "size": len(COMPANY_ALIAS_CANONICAL), "detail": "externalized=config/entities.yaml"},
        {
            "name": "REFRESH_WORKFLOW",
            "kind": "object",
            "size": sum(len(rows) for rows in refresh_workflow_config().command_groups.values()),
            "detail": f"externalized=config/refresh_workflow.yaml python_files={len(refresh_workflow_config().python_files)}",
        },
    ]


def build_golden_rows() -> list[dict]:
    rows = []
    for sample in GOLDEN_SAMPLES:
        report = parse_filename(sample["filename"])
        expected_rating = sample.get("rating", "")
        expected_rating_action = sample.get("rating_action", "")
        ok = (
            report.broker == sample["broker"]
            and report.industry_l1 == sample["industry_l1"]
            and report.industry_l2 == sample["industry_l2"]
            and report.is_industry_report is sample["is_industry_report"]
            and report.rating == expected_rating
            and report.rating_action == expected_rating_action
        )
        rows.append(
            {
                "sample_id": sample["sample_id"],
                "filename": Path(sample["filename"]).name,
                "expected_broker": sample["broker"],
                "actual_broker": report.broker,
                "expected_industry_l1": sample["industry_l1"],
                "actual_industry_l1": report.industry_l1,
                "expected_industry_l2": sample["industry_l2"],
                "actual_industry_l2": report.industry_l2,
                "expected_is_industry_report": str(sample["is_industry_report"]),
                "actual_is_industry_report": str(report.is_industry_report),
                "expected_rating": expected_rating,
                "actual_rating": report.rating,
                "expected_rating_action": expected_rating_action,
                "actual_rating_action": report.rating_action,
                "status": "ok" if ok else "fail",
            }
        )
    return rows


def golden_checks(golden_rows: list[dict]) -> list[dict]:
    failed = [row["sample_id"] for row in golden_rows if row["status"] != "ok"]
    return [
        check(
            "classification_golden_samples",
            not failed,
            f"rows={len(golden_rows)} failed={'|'.join(failed)}",
        )
    ]


def check(name: str, passed: bool, detail: str) -> dict:
    return {"name": name, "status": "ok" if passed else "fail", "detail": detail}


def build_index(checks: list[dict], shapes: list[dict], golden_rows: list[dict]) -> list[dict]:
    return [
        {"file": READINESS_JSON.name, "rows": 1, "description": "Config contract readiness summary."},
        {"file": CHECKS_CSV.name, "rows": len(checks), "description": "Config contract checks."},
        {"file": SHAPES_CSV.name, "rows": len(shapes), "description": "Runtime config constant shapes."},
        {"file": GOLDEN_CSV.name, "rows": len(golden_rows), "description": "Classification golden title samples."},
        {"file": REPORT_MD.name, "rows": 1, "description": "Human-readable config contract report."},
    ]


def write_report(path: Path, payload: dict, checks: list[dict], golden_rows: list[dict]) -> None:
    lines = [
        "# Config Contracts",
        "",
        f"- generated_at: {payload['generated_at']}",
        f"- status: {payload['status']}",
        f"- checks: {payload['ok_rows']} ok / {payload['warn_rows']} warn / {payload['fail_rows']} fail",
        f"- broker_aliases: {payload['broker_alias_rows']}",
        f"- golden_samples: {payload['golden_sample_rows']} / fail {payload['golden_fail_rows']}",
        "",
        "## Checks",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for row in checks:
        lines.append(f"| {row['name']} | {row['status']} | {row['detail']} |")
    lines.extend(["", "## Golden Samples", "", "| Sample | Status | Broker | Industry |", "|---|---|---|---|"])
    for row in golden_rows:
        lines.append(
            f"| {row['sample_id']} | {row['status']} | {row['actual_broker']} | "
            f"{row['actual_industry_l1']} / {row['actual_industry_l2']} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
