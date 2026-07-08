#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only next-actions hub for the research-library workflow.

The hub summarizes the current blockers and safe next steps from generated
readiness files. It does not apply review decisions, extract PDFs, edit
classification metadata, or modify rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from lib.io_utils import clean, read_json, to_int, write_csv, write_json
from lib.paths import OUTPUT_DIR, relative_to_output, resolve_workspace_path


DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "next_actions"

READINESS_FILENAME = "next_actions_readiness.json"
ACTIONS_FILENAME = "next_actions.csv"
CHECKS_FILENAME = "next_actions_checks.csv"
INDEX_FILENAME = "next_actions_index.csv"
REPORT_FILENAME = "next_actions.md"
HTML_FILENAME = "next_actions.html"

HEALTH_JSON = OUTPUT_DIR / "health" / "library_health.json"
RAG_EXECUTION = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_packet_readiness.json"
RAG_COVERAGE = OUTPUT_DIR / "rag_text_coverage" / "rag_text_coverage_readiness.json"
LOW_RISK_APPLY = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight" / "low_risk_apply_preflight_readiness.json"
NON_LOW_REVIEW = OUTPUT_DIR / "fast_lane_non_low_review" / "non_low_review_readiness.json"
REVIEW_PACKETS = OUTPUT_DIR / "review_packets" / "review_packet_readiness.json"
REVIEW_EVIDENCE = OUTPUT_DIR / "review_evidence" / "review_evidence_readiness.json"
P2_RULE_PLAN = OUTPUT_DIR / "p2_rule_plan" / "p2_readiness.json"
P2_FAST_LANE = OUTPUT_DIR / "p2_fast_lane_preview" / "p2_readiness.json"
STATIC_VIEWS = OUTPUT_DIR / "static_view_validation" / "static_view_validation_readiness.json"
REFRESH = OUTPUT_DIR / "refresh" / "last_refresh.json"
MANIFEST = OUTPUT_DIR / "manifest" / "artifact_manifest.json"
CATALOGUE_AUDIT = OUTPUT_DIR / "catalogue_audit" / "catalogue_audit_readiness.json"
CATALOGUE_SYNC_PREFLIGHT = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_preflight_readiness.json"
ARCHITECTURE_AUDIT = OUTPUT_DIR / "architecture_audit" / "architecture_audit_readiness.json"
SCRIPT_CONSOLIDATION = OUTPUT_DIR / "script_consolidation" / "script_consolidation_readiness.json"

ACTION_FIELDS = [
    "priority",
    "action_id",
    "lane",
    "status",
    "title",
    "why",
    "next_step",
    "command",
    "requires_confirmation",
    "writes_target",
    "risk_level",
    "impact_count",
    "primary_file",
    "secondary_file",
]
CHECK_FIELDS = ["name", "status", "detail", "source"]
INDEX_FIELDS = ["file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only next-actions hub.")
    parser.add_argument("--dry-run", action="store_true", help="Print next-action summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    payloads = load_payloads()
    actions = build_actions(payloads)
    checks = build_checks(payloads, actions)
    readiness = build_readiness(output_dir, actions, checks, payloads)
    index_rows = build_index(actions, checks)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "next_actions="
            f"status={readiness['status']} "
            f"actions={readiness['action_rows']} "
            f"requires_confirmation={readiness['requires_confirmation_rows']} "
            f"manual_review={readiness['manual_review_rows']} "
            f"fail={readiness['fail_rows']}"
        )
        for row in actions[:8]:
            print(f"  - P{row['priority']} {row['action_id']} {row['status']}: {row['title']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / ACTIONS_FILENAME, actions, ACTION_FIELDS)
    write_csv(output_dir / CHECKS_FILENAME, checks, CHECK_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, actions, checks, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, actions, checks)

    print(f"wrote {output_dir}")
    print(
        "next_actions="
        f"status={readiness['status']} "
        f"actions={readiness['action_rows']} "
        f"requires_confirmation={readiness['requires_confirmation_rows']} "
        f"manual_review={readiness['manual_review_rows']} "
        f"fail={readiness['fail_rows']}"
    )


def load_payloads() -> dict[str, dict]:
    return {
        "health": read_json(HEALTH_JSON),
        "rag_execution": read_json(RAG_EXECUTION),
        "rag_coverage": read_json(RAG_COVERAGE),
        "low_risk_apply": read_json(LOW_RISK_APPLY),
        "non_low_review": read_json(NON_LOW_REVIEW),
        "review_packets": read_json(REVIEW_PACKETS),
        "review_evidence": read_json(REVIEW_EVIDENCE),
        "p2_rule_plan": read_json(P2_RULE_PLAN),
        "p2_fast_lane": read_json(P2_FAST_LANE),
        "static_views": read_json(STATIC_VIEWS),
        "refresh": read_json(REFRESH),
        "manifest": read_json(MANIFEST),
        "catalogue_audit": read_json(CATALOGUE_AUDIT),
        "catalogue_sync_preflight": read_json(CATALOGUE_SYNC_PREFLIGHT),
        "architecture_audit": read_json(ARCHITECTURE_AUDIT),
        "script_consolidation": read_json(SCRIPT_CONSOLIDATION),
    }


def build_actions(payloads: dict[str, dict]) -> list[dict]:
    actions: list[dict] = []
    rag_execution = payloads["rag_execution"]
    rag_coverage = payloads["rag_coverage"]
    low_risk = payloads["low_risk_apply"]
    non_low = payloads["non_low_review"]
    review_packets = payloads["review_packets"]
    review_evidence = payloads["review_evidence"]
    p2_plan = payloads["p2_rule_plan"]
    p2_fast_lane = payloads["p2_fast_lane"]
    static_views = payloads["static_views"]
    health = payloads["health"]
    catalogue = payloads["catalogue_audit"]
    catalogue_sync = payloads["catalogue_sync_preflight"]
    architecture = payloads["architecture_audit"]
    script_consolidation = payloads["script_consolidation"]

    add_action(
        actions,
        priority=1,
        action_id="RAG_STEP2_2026_100",
        lane="rag",
        status="waiting_confirmation" if rag_execution.get("ready") else "blocked",
        title="执行下一批 2026 RAG 正文抽取",
        why=(
            f"RAG 正文覆盖 {to_int(rag_coverage.get('with_text')):,}/"
            f"{to_int(rag_coverage.get('with_text')) + to_int(rag_coverage.get('without_text')):,}，"
            f"执行包已限制最多尝试 {to_int(rag_execution.get('expected_attempt_rows')):,} 篇。"
        ),
        next_step="需要用户明确确认后，按执行包 default_command 写入 DB；执行后跑 post-run 验收命令。",
        command=clean(rag_execution.get("default_command")),
        requires_confirmation="yes",
        writes_target="rag_data/reports.db",
        risk_level="high",
        impact_count=to_int(rag_execution.get("expected_attempt_rows")),
        primary_file=clean(rag_execution.get("html_file")),
        secondary_file=clean(rag_execution.get("readiness_file")),
    )

    add_action(
        actions,
        priority=2,
        action_id="LOW_RISK_REVIEW_APPLY_63",
        lane="classification_review",
        status="waiting_confirmation" if low_risk.get("ready") else "blocked",
        title="确认并导入 63 条低风险 fast lane 审阅决策",
        why="低风险 apply 预检已通过，能把 63 条 pending review 变为 approved，解锁正式 P2 规则修正。",
        next_step="需要用户明确确认后运行 apply；这只更新派生审阅队列，不碰 PDF 或 DB。",
        command=clean(low_risk.get("apply_command_requires_confirmation")),
        requires_confirmation="yes",
        writes_target="output/rule_candidates/*.csv",
        risk_level="medium",
        impact_count=to_int(low_risk.get("changed_rows")),
        primary_file=clean(low_risk.get("html_file")),
        secondary_file=clean(low_risk.get("ready_rows_file")),
    )

    add_action(
        actions,
        priority=3,
        action_id=f"CATALOGUE_SYNC_{to_int(catalogue.get('missing_links'))}",
        lane="catalogue",
        status=catalogue_sync_action_status(catalogue_sync, catalogue),
        title="补齐 整理后 分类目录 symlink",
        why=(
            f"整理后 当前正确链接 {to_int(catalogue.get('existing_correct_links')):,}/"
            f"{to_int(catalogue.get('expected_links')):,}，"
            f"缺失 {to_int(catalogue.get('missing_links')):,}，冲突 {to_int(catalogue.get('conflict_links')):,}。"
        ),
        next_step="打开目录补齐预检页，核对 dry-run、guardrails 和计划；实际创建 symlink 前需要用户明确确认。",
        command=clean(catalogue_sync.get("default_command") or "python3 organize_files.py --year all"),
        requires_confirmation="yes" if catalogue_sync_action_status(catalogue_sync, catalogue) == "waiting_confirmation" else "no",
        writes_target="整理后/",
        risk_level="medium",
        impact_count=to_int(catalogue.get("missing_links")) + to_int(catalogue.get("conflict_links")),
        primary_file=clean(catalogue_sync.get("html_file") or catalogue.get("html_file") or catalogue.get("report_file")),
        secondary_file=clean(catalogue_sync.get("plan_file") or catalogue.get("missing_file")),
    )

    add_action(
        actions,
        priority=4,
        action_id="NON_LOW_MANUAL_REVIEW_18",
        lane="classification_review",
        status="manual_review",
        title="人工处理 18 条中高风险 fast lane 候选",
        why=f"中风险 {to_int(non_low.get('medium_rows')):,} 条，高风险 {to_int(non_low.get('high_rows')):,} 条，不应自动批量批准。",
        next_step="打开中高风险处理页，按风险原因逐条决定 approved/rejected/needs_info。",
        command="",
        requires_confirmation="no",
        writes_target="none",
        risk_level="medium",
        impact_count=to_int(non_low.get("review_rows")),
        primary_file=clean(non_low.get("html_file")),
        secondary_file=clean(non_low.get("decisions_template_file")),
    )

    add_action(
        actions,
        priority=5,
        action_id="RULE_REVIEW_QUEUE_200",
        lane="classification_review",
        status="manual_review",
        title="继续审阅 200 条规则候选队列",
        why=f"P2 正式规则修正仍被 review 阻塞：approved={to_int(p2_plan.get('approved_rows')):,}，pending={to_int(p2_plan.get('pending_rows')):,}。",
        next_step="打开审阅工作台，使用 evidence/prefill 提示填写 decisions；approved 行会进入 P2。",
        command="",
        requires_confirmation="no",
        writes_target="none",
        risk_level="low",
        impact_count=to_int(review_packets.get("pending_rows")),
        primary_file=clean(review_packets.get("workbench_file")),
        secondary_file=clean(review_evidence.get("summary_file")),
    )

    add_action(
        actions,
        priority=6,
        action_id="P2_FAST_LANE_PREVIEW_81",
        lane="classification_rules",
        status="ready_for_manual_edit" if p2_fast_lane.get("ready") else "blocked",
        title="查看 fast lane P2 规则动作预览",
        why=f"当前 fast lane 假设批准后会生成 {to_int(p2_fast_lane.get('action_rows')):,} 条规则修正动作，可提前评估 config/classifier 改动面。",
        next_step="打开 P2 预览报告，先看动作类型和是否需要人工补细节；确认后再进入代码修改。",
        command="",
        requires_confirmation="no",
        writes_target="none",
        risk_level="low",
        impact_count=to_int(p2_fast_lane.get("action_rows")),
        primary_file=clean(p2_fast_lane.get("plan_file")),
        secondary_file=clean(p2_fast_lane.get("actions_file")),
    )

    recommended_family = clean(script_consolidation.get("recommended_family_id")) or "none"
    recommended_command = clean(script_consolidation.get("recommended_probe_command"))
    probe_ready_rows = to_int(script_consolidation.get("probe_ready_rows"))
    wrapper_ready_rows = to_int(script_consolidation.get("wrapper_ready_rows"))
    if recommended_command:
        phase3_status = "ready_for_probe" if script_consolidation.get("ready") else "blocked"
        phase3_title = f"执行 Phase 3 {recommended_family} 脚本收敛探针"
        phase3_why = (
            f"脚本收敛计划已分出 {to_int(script_consolidation.get('family_rows')):,} 个 family，"
            f"{probe_ready_rows:,} 个可先探针、{wrapper_ready_rows:,} 个已接 wrapper；推荐从 "
            f"{recommended_family} 开始。"
        )
        phase3_next_step = "先跑推荐 affected-path probe，只验证刷新 DAG 和输出边界；通过后再考虑真正合并入口脚本。"
        phase3_impact = probe_ready_rows
    else:
        phase3_status = "ready_for_refactor" if script_consolidation.get("ready") and wrapper_ready_rows else "blocked"
        phase3_title = "进入 Phase 3 旧入口 shim 瘦身"
        phase3_why = (
            f"脚本收敛计划已分出 {to_int(script_consolidation.get('family_rows')):,} 个 family，"
            f"{wrapper_ready_rows:,} 个已接 wrapper，当前没有剩余 probe-ready family。"
        )
        phase3_next_step = "所有可探针 family 已接 wrapper；下一步选一族旧入口改成兼容 shim，并用输出等价 diff 验证。"
        phase3_impact = wrapper_ready_rows

    add_action(
        actions,
        priority=7,
        action_id="PHASE3_SCRIPT_CONSOLIDATION_PROBE",
        lane="architecture",
        status=phase3_status,
        title=phase3_title,
        why=phase3_why,
        next_step=phase3_next_step,
        command=recommended_command,
        requires_confirmation="no",
        writes_target="output/ derived artifacts",
        risk_level="low",
        impact_count=phase3_impact,
        primary_file=clean(script_consolidation.get("html_file")),
        secondary_file=clean(script_consolidation.get("probes_file")),
    )

    add_action(
        actions,
        priority=8,
        action_id=f"STATIC_VIEW_HEALTH_{to_int(static_views.get('check_rows'))}",
        lane="quality_gate",
        status="ok" if static_views.get("ready") else "blocked",
        title="静态页面验证保持通过",
        why=f"无浏览器依赖检查 {to_int(static_views.get('check_rows')):,} 项，fail={to_int(static_views.get('fail_rows')):,}。",
        next_step="刷新后自动运行；若失败，先修断链或嵌入 JSON 再继续其他派生产物刷新。",
        command="python3 validate_static_views.py",
        requires_confirmation="no",
        writes_target="output/static_view_validation/",
        risk_level="low",
        impact_count=to_int(static_views.get("check_rows")),
        primary_file=clean(static_views.get("report_file")),
        secondary_file=clean(static_views.get("checks_file")),
    )

    non_ok = [row for row in health.get("checks", []) if row.get("status") != "ok"]
    add_action(
        actions,
        priority=9,
        action_id="ARCHITECTURE_PHASE2_READINESS",
        lane="architecture",
        status="ready_for_plan" if architecture.get("ready") else "blocked",
        title="查看 Phase 2/3 架构准备度审计",
        why=(
            f"当前根脚本 {to_int(architecture.get('root_script_rows')):,} 个，"
            f"config 外置候选 {to_int(architecture.get('config_externalization_candidates')):,} 个，"
            f"refresh 命令 {to_int(architecture.get('refresh_command_rows')):,} 条。"
        ),
        next_step="先看架构审计页，再决定 config 外置、DAG 显式化和脚本收敛的实施顺序。",
        command="",
        requires_confirmation="no",
        writes_target="none",
        risk_level="low",
        impact_count=to_int(architecture.get("recommendation_rows")),
        primary_file=clean(architecture.get("html_file")),
        secondary_file=clean(architecture.get("report_file")),
    )

    add_action(
        actions,
        priority=10,
        action_id="HEALTH_SINGLE_WARN",
        lane="quality_gate",
        status="known_warn" if non_ok and not any(row.get("status") == "fail" for row in non_ok) else "needs_attention",
        title="处理健康检查 warn 项",
        why="当前非 ok 检查：" + " | ".join(f"{row.get('name')}={row.get('detail')}" for row in non_ok[:3]),
        next_step="先区分派生产物缺口和写库任务；RAG 正文覆盖、目录 symlink 补齐都需要单独确认后执行。",
        command="python3 validate_library.py",
        requires_confirmation="no",
        writes_target="output/health/",
        risk_level="low",
        impact_count=len(non_ok),
        primary_file="health/library_health.md",
        secondary_file="health/library_health_checks.csv",
    )

    return sorted(actions, key=lambda row: to_int(row["priority"]))


def build_checks(payloads: dict[str, dict], actions: list[dict]) -> list[dict]:
    checks: list[dict] = []

    def add(name: str, status: str, detail: str, source: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail, "source": source})

    add("actions_present", "ok" if len(actions) >= 7 else "fail", f"actions={len(actions)}", "build_next_actions.py")
    add(
        "rag_execution_ready",
        "ok" if payloads["rag_execution"].get("ready") and payloads["rag_execution"].get("guard_fail_rows") == 0 else "warn",
        f"status={payloads['rag_execution'].get('status')} guard_fail={payloads['rag_execution'].get('guard_fail_rows')}",
        "rag_execution_packet/rag_execution_packet_readiness.json",
    )
    add(
        "low_risk_apply_preflight_ready",
        "ok" if payloads["low_risk_apply"].get("ready") and payloads["low_risk_apply"].get("guard_fail_rows") == 0 else "warn",
        f"status={payloads['low_risk_apply'].get('status')} guard_fail={payloads['low_risk_apply'].get('guard_fail_rows')}",
        "fast_lane_low_risk_apply_preflight/low_risk_apply_preflight_readiness.json",
    )
    add(
        "non_low_review_ready",
        "ok" if payloads["non_low_review"].get("ready") and payloads["non_low_review"].get("review_rows", 0) >= 1 else "warn",
        f"status={payloads['non_low_review'].get('status')} rows={payloads['non_low_review'].get('review_rows')}",
        "fast_lane_non_low_review/non_low_review_readiness.json",
    )
    add(
        "static_views_ok",
        "ok" if payloads["static_views"].get("ready") and payloads["static_views"].get("fail_rows") == 0 else "warn",
        f"status={payloads['static_views'].get('status')} fail={payloads['static_views'].get('fail_rows')}",
        "static_view_validation/static_view_validation_readiness.json",
    )
    add(
        "catalogue_audit_ready",
        "warn"
        if catalogue_needs_sync(payloads["catalogue_audit"])
        else ("ok" if payloads["catalogue_audit"].get("ready") and payloads["catalogue_audit"].get("fail_rows", 1) == 0 else "warn"),
        "status="
        f"{payloads['catalogue_audit'].get('status')} "
        f"missing={payloads['catalogue_audit'].get('missing_links')} "
        f"conflicts={payloads['catalogue_audit'].get('conflict_links')} "
        f"fail={payloads['catalogue_audit'].get('fail_rows')}",
        "catalogue_audit/catalogue_audit_readiness.json",
    )
    add(
        "catalogue_sync_preflight_ready",
        "ok"
        if payloads["catalogue_sync_preflight"].get("ready")
        and payloads["catalogue_sync_preflight"].get("guard_fail_rows", 1) == 0
        else "warn",
        "status="
        f"{payloads['catalogue_sync_preflight'].get('status')} "
        f"planned={payloads['catalogue_sync_preflight'].get('planned_link_rows')} "
        f"guard_fail={payloads['catalogue_sync_preflight'].get('guard_fail_rows')}",
        "catalogue_sync_preflight/catalogue_sync_preflight_readiness.json",
    )
    add(
        "refresh_safe",
        "ok"
        if payloads["refresh"].get("status") == "written"
        and payloads["refresh"].get("db_mtime_changed") is False
        and payloads["refresh"].get("pdf_count_changed") is False
        and payloads["refresh"].get("metadata_count_changed") is False
        else "warn",
        f"status={payloads['refresh'].get('status')} db_mtime_changed={payloads['refresh'].get('db_mtime_changed')}",
        "refresh/last_refresh.json",
    )
    add(
        "manifest_complete",
        "ok" if payloads["manifest"].get("missing_count") == 0 else "warn",
        f"artifacts={payloads['manifest'].get('artifact_count')} missing={payloads['manifest'].get('missing_count')}",
        "manifest/artifact_manifest.json",
    )
    add(
        "architecture_audit_ready",
        "ok" if payloads["architecture_audit"].get("ready") and payloads["architecture_audit"].get("fail_rows", 1) == 0 else "warn",
        "status="
        f"{payloads['architecture_audit'].get('status')} "
        f"scripts={payloads['architecture_audit'].get('root_script_rows')} "
        f"config_candidates={payloads['architecture_audit'].get('config_externalization_candidates')} "
        f"fail={payloads['architecture_audit'].get('fail_rows')}",
        "architecture_audit/architecture_audit_readiness.json",
    )
    add(
        "script_consolidation_ready",
        "ok"
        if payloads["script_consolidation"].get("ready")
        and payloads["script_consolidation"].get("fail_rows", 1) == 0
        else "warn",
        "status="
        f"{payloads['script_consolidation'].get('status')} "
        f"families={payloads['script_consolidation'].get('family_rows')} "
        f"probe_ready={payloads['script_consolidation'].get('probe_ready_rows')} "
        f"fail={payloads['script_consolidation'].get('fail_rows')}",
        "script_consolidation/script_consolidation_readiness.json",
    )
    return checks


def build_readiness(output_dir: Path, actions: list[dict], checks: list[dict], payloads: dict[str, dict]) -> dict:
    statuses = Counter(row["status"] for row in checks)
    action_statuses = Counter(row["status"] for row in actions)
    lanes = Counter(row["lane"] for row in actions)
    relative_output_dir = relative_to_output(output_dir)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready" if statuses.get("fail", 0) == 0 else "blocked",
        "ready": statuses.get("fail", 0) == 0,
        "action_rows": len(actions),
        "requires_confirmation_rows": sum(row["requires_confirmation"] == "yes" for row in actions),
        "manual_review_rows": sum(row["status"] == "manual_review" for row in actions),
        "blocked_rows": action_statuses.get("blocked", 0),
        "ok_rows": statuses.get("ok", 0),
        "warn_rows": statuses.get("warn", 0),
        "fail_rows": statuses.get("fail", 0),
        "lanes": dict(lanes),
        "action_statuses": dict(action_statuses),
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "actions_file": f"{relative_output_dir}/{ACTIONS_FILENAME}",
        "checks_file": f"{relative_output_dir}/{CHECKS_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "health_generated_at": payloads["health"].get("generated_at"),
        "refresh_generated_at": payloads["refresh"].get("generated_at"),
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def build_index(actions: list[dict], checks: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable next-actions status."},
        {"file": ACTIONS_FILENAME, "rows": len(actions), "description": "Prioritized next-action queue."},
        {"file": CHECKS_FILENAME, "rows": len(checks), "description": "Guardrails for next-action hub."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable next-actions report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static next-actions browser view."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for next-actions artifacts."})
    return rows


def write_report(path: Path, readiness: dict, actions: list[dict], checks: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# Next Actions",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- actions: {readiness['action_rows']:,}",
        f"- requires_confirmation: {readiness['requires_confirmation_rows']:,}",
        f"- manual_review: {readiness['manual_review_rows']:,}",
        "",
        "## Actions",
        "",
        "| P | Action | Status | Lane | Impact | Confirmation | Writes | Primary file |",
        "|---:|---|---|---|---:|---|---|---|",
    ]
    for row in actions:
        lines.append(
            f"| {row['priority']} | `{row['action_id']}` {row['title']} | `{row['status']}` | "
            f"{row['lane']} | {to_int(row['impact_count']):,} | `{row['requires_confirmation']}` | "
            f"{row['writes_target']} | `{row['primary_file']}` |"
        )
    lines.extend(["", "## Checks", "", "| Check | Status | Detail | Source |", "|---|---|---|---|"])
    for row in checks:
        lines.append(f"| `{row['name']}` | `{row['status']}` | {row['detail']} | {row['source']} |")
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, actions: list[dict], checks: list[dict]) -> None:
    payload_json = json.dumps({"readiness": readiness, "actions": actions, "checks": checks}, ensure_ascii=False).replace(
        "</", "<\\/"
    )
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Next Actions</title>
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
    .toolbar { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px; }
    button { min-height:34px; border:1px solid var(--border); border-radius:6px; background:#fff; color:#0f5d55; padding:7px 10px; font:inherit; font-weight:800; cursor:pointer; }
    button.active { background:#eef4ef; color:var(--text); border-color:#a7bcb5; }
    .panel { margin-bottom:12px; overflow:hidden; }
    .panel-head { padding:12px; border-bottom:1px solid var(--border); background:#fbfcfa; display:flex; justify-content:space-between; gap:8px; align-items:center; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    th,td { padding:8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }
    th { color:var(--muted); background:#fbfcfa; }
    a { color:#0f5d55; font-weight:800; }
    code { word-break:break-word; font-family:"SFMono-Regular",Consolas,monospace; font-size:12px; }
    .badge { display:inline-flex; border-radius:999px; padding:2px 8px; font-size:12px; font-weight:800; border:1px solid var(--border); }
    .ok { color:var(--accent); background:#eef8f3; border-color:#b9d7c8; }
    .warn { color:var(--warn); background:#fff8ed; border-color:#edc993; }
    .fail { color:var(--danger); background:#fff0f2; border-color:#efbbc1; }
    @media (max-width:920px) { main { padding:10px; } header { padding:16px 12px; } .stats { grid-template-columns:repeat(2,minmax(0,1fr)); } }
  </style>
</head>
<body>
  <header>
    <h1>Next Actions</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <div class="stats">
      <div class="stat"><span>Status</span><strong id="status">-</strong></div>
      <div class="stat"><span>Actions</span><strong id="actionsCount">0</strong></div>
      <div class="stat"><span>Confirm</span><strong id="confirmCount">0</strong></div>
      <div class="stat"><span>Manual</span><strong id="manualCount">0</strong></div>
      <div class="stat"><span>Fail</span><strong id="failCount">0</strong></div>
    </div>
    <div class="toolbar" id="filters"></div>
    <section class="panel">
      <div class="panel-head"><h2>Action Queue</h2><span class="meta" id="scope"></span></div>
      <table id="actions"></table>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Checks</h2><span class="meta">guardrails</span></div>
      <table id="checks"></table>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const badge = (status) => `<span class="badge ${status === "blocked" || status === "fail" ? "fail" : status.includes("confirmation") || status.includes("review") || status === "known_warn" ? "warn" : "ok"}">${esc(status)}</span>`;
    let activeLane = "all";
    document.getElementById("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    document.getElementById("status").textContent = r.status || "-";
    document.getElementById("actionsCount").textContent = fmt(r.action_rows);
    document.getElementById("confirmCount").textContent = fmt(r.requires_confirmation_rows);
    document.getElementById("manualCount").textContent = fmt(r.manual_review_rows);
    document.getElementById("failCount").textContent = fmt(r.fail_rows);
    const lanes = ["all", ...new Set((DATA.actions || []).map((row) => row.lane))];
    function renderFilters() {
      document.getElementById("filters").innerHTML = lanes.map((lane) => `<button class="${lane === activeLane ? "active" : ""}" data-lane="${esc(lane)}">${esc(lane)}</button>`).join("");
      for (const btn of document.querySelectorAll("button[data-lane]")) btn.addEventListener("click", () => { activeLane = btn.dataset.lane; render(); });
    }
    function link(path) {
      return path && path !== "none" ? `<a href="${esc(path)}" target="_blank" rel="noreferrer">${esc(path)}</a>` : "";
    }
    function render() {
      renderFilters();
      const rows = (DATA.actions || []).filter((row) => activeLane === "all" || row.lane === activeLane);
      document.getElementById("scope").textContent = `${fmt(rows.length)} rows`;
      document.getElementById("actions").innerHTML = `<thead><tr><th>P</th><th>Status</th><th>Title</th><th>Why / next</th><th>Command</th><th>File</th></tr></thead><tbody>${rows.map((row) => `<tr><td>${esc(row.priority)}</td><td>${badge(row.status)}</td><td><strong>${esc(row.title)}</strong><div class="meta">${esc(row.lane)} · ${esc(row.risk_level)} · impact ${fmt(row.impact_count)}</div></td><td>${esc(row.why)}<br><span class="meta">${esc(row.next_step)}</span></td><td><code>${esc(row.command || row.writes_target || "")}</code></td><td>${link(row.primary_file)}</td></tr>`).join("")}</tbody>`;
      document.getElementById("checks").innerHTML = `<thead><tr><th>Check</th><th>Status</th><th>Detail</th><th>Source</th></tr></thead><tbody>${(DATA.checks || []).map((row) => `<tr><td>${esc(row.name)}</td><td>${badge(row.status)}</td><td>${esc(row.detail)}</td><td>${esc(row.source)}</td></tr>`).join("")}</tbody>`;
    }
    render();
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


def add_action(actions: list[dict], **kwargs) -> None:
    actions.append({field: kwargs.get(field, "") for field in ACTION_FIELDS})


def catalogue_needs_sync(payload: dict) -> bool:
    return to_int(payload.get("missing_links")) > 0 or to_int(payload.get("conflict_links")) > 0


def catalogue_action_status(payload: dict) -> str:
    if not payload.get("ready") or to_int(payload.get("fail_rows")) > 0 or to_int(payload.get("source_missing_rows")) > 0:
        return "blocked"
    if catalogue_needs_sync(payload):
        return "waiting_confirmation"
    return "ok"


def catalogue_sync_action_status(preflight: dict, audit: dict) -> str:
    if not catalogue_needs_sync(audit):
        return "ok"
    if preflight.get("ready") and to_int(preflight.get("guard_fail_rows")) == 0:
        return "waiting_confirmation"
    return "blocked"


if __name__ == "__main__":
    main()
