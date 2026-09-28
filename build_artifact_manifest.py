#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a manifest for generated research-library artifacts.

The manifest is a derived index under output/manifest/. It helps humans and
scripts discover the dashboard, diagnostics, review workflow, P2 planning,
refresh status, health checks, and RAG sync plans without relying on memory.
It does not modify PDFs, formal JSONL, classification rules, or the RAG DB.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from lib.io_utils import write_csv, write_json
from lib.paths import OUTPUT_DIR


MANIFEST_DIR = OUTPUT_DIR / "manifest"
MANIFEST_JSON = MANIFEST_DIR / "artifact_manifest.json"
MANIFEST_CSV = MANIFEST_DIR / "artifact_manifest.csv"
MANIFEST_MD = MANIFEST_DIR / "artifact_manifest.md"

MANIFEST_CSV_FIELDS = [
    "category",
    "title",
    "relative_path",
    "exists",
    "bytes",
    "modified_at",
    "action",
    "producer",
    "purpose",
]

ARTIFACT_DEFS = [
    ("dashboard", "research_dashboard.html", "本地 Dashboard", "全库浏览、筛选、健康、审阅入口", "build_dashboard.py", "open"),
    ("metadata", "2025_report_meta.jsonl", "2025 正式元数据", "正式分类 JSONL 主源", "classify_reports.py", "data"),
    ("metadata", "2026_report_meta.jsonl", "2026 正式元数据", "正式分类 JSONL 主源", "classify_reports.py", "data"),
    ("metadata", "2025_report_index.md", "2025 Markdown 索引", "按分类生成的人读索引", "classify_reports.py", "open"),
    ("metadata", "2026_report_index.md", "2026 Markdown 索引", "按分类生成的人读索引", "classify_reports.py", "open"),
    ("diagnostics", "diagnostics/diagnostics_index.csv", "诊断索引", "P1 质量诊断入口", "build_dashboard.py", "data"),
    ("diagnostics", "diagnostics/unclassified.csv", "未分类诊断", "待补分类规则样本", "build_dashboard.py", "data"),
    ("diagnostics", "diagnostics/ticker_without_company.csv", "ticker 缺公司名", "待补公司名映射样本", "build_dashboard.py", "data"),
    ("diagnostics", "diagnostics/ticker_aliases.csv", "ticker 多别名分组", "公司别名归一聚合", "build_dashboard.py", "data"),
    ("diagnostics", "diagnostics/ticker_alias_records.csv", "ticker 多别名明细", "公司别名归一明细", "build_dashboard.py", "data"),
    ("diagnostics", "diagnostics/short_title.csv", "短标题诊断", "标题解析/fallback 修复样本", "build_dashboard.py", "data"),
    ("diagnostics", "diagnostics/company_noise.csv", "公司字段噪声", "company parser 清洗样本", "build_dashboard.py", "data"),
    ("diagnostics", "diagnostics/date_out_of_year.csv", "日期越界", "日期解析/源目录审计样本", "build_dashboard.py", "data"),
    ("next_actions", "next_actions/next_actions_readiness.json", "下一步动作 readiness", "当前最值得推进的动作队列状态", "build_next_actions.py", "data"),
    ("next_actions", "next_actions/next_actions.html", "下一步动作工作台", "双击打开，按优先级查看确认、审阅和质量动作", "build_next_actions.py", "open"),
    ("next_actions", "next_actions/next_actions.md", "下一步动作报告", "人读下一步动作清单", "build_next_actions.py", "open"),
    ("next_actions", "next_actions/next_actions.csv", "下一步动作 CSV", "优先级、确认要求、写入目标和入口文件", "build_next_actions.py", "data"),
    ("next_actions", "next_actions/next_actions_checks.csv", "下一步动作检查项", "下一步工作台 guardrails", "build_next_actions.py", "data"),
    ("next_actions", "next_actions/next_actions_index.csv", "下一步动作索引", "下一步动作包产物索引", "build_next_actions.py", "data"),
    ("confirmation_impact", "confirmation_impact/confirmation_impact_readiness.json", "确认影响 readiness", "确认门控动作的机器可读影响摘要", "build_confirmation_impact.py", "data"),
    ("confirmation_impact", "confirmation_impact/confirmation_impact.html", "确认影响工作台", "双击打开，统一查看写入目标、命令、基线和 guardrails", "build_confirmation_impact.py", "open"),
    ("confirmation_impact", "confirmation_impact/confirmation_impact.md", "确认影响报告", "人读确认动作影响和 guardrails", "build_confirmation_impact.py", "open"),
    ("confirmation_impact", "confirmation_impact/confirmation_actions.csv", "确认动作影响表", "3 个确认动作的影响、基线和中止条件", "build_confirmation_impact.py", "data"),
    ("confirmation_impact", "confirmation_impact/confirmation_guardrails.csv", "确认动作 guardrails", "确认动作前置检查汇总", "build_confirmation_impact.py", "data"),
    ("confirmation_impact", "confirmation_impact/confirmation_commands.csv", "确认动作命令表", "precheck、执行和 post-run 命令汇总", "build_confirmation_impact.py", "data"),
    ("confirmation_impact", "confirmation_impact/confirmation_impact_index.csv", "确认影响索引", "confirmation impact 产物索引", "build_confirmation_impact.py", "data"),
    ("redline_actions", "redline_actions/redline_actions_readiness.json", "红线动作 readiness", "必须明确确认后才能执行的动作状态", "build_redline_actions.py", "data"),
    ("redline_actions", "redline_actions/redline_actions.html", "红线动作工作台", "双击打开，集中查看确认提示、写入目标和中止条件", "build_redline_actions.py", "open"),
    ("redline_actions", "redline_actions/redline_actions.md", "红线动作报告", "人读红线动作摘要", "build_redline_actions.py", "open"),
    ("redline_actions", "redline_actions/redline_actions.csv", "红线动作 CSV", "需要明确确认的动作、风险、写入目标和确认文本", "build_redline_actions.py", "data"),
    ("redline_actions", "redline_actions/redline_commands.csv", "红线命令 CSV", "precheck、执行和 post-run 命令清单", "build_redline_actions.py", "data"),
    ("redline_actions", "redline_actions/redline_guardrails.csv", "红线 guardrails CSV", "确认前 guardrails 汇总", "build_redline_actions.py", "data"),
    ("redline_actions", "redline_actions/redline_actions_index.csv", "红线动作索引", "redline action 产物索引", "build_redline_actions.py", "data"),
    ("project_status", "project_status/project_status_readiness.json", "项目状态 readiness", "项目当前状态、roadmap 和确认队列的机器可读入口", "build_project_status.py", "data"),
    ("project_status", "project_status/project_status.html", "项目状态工作台", "双击打开，统一查看 scorecard、确认队列和 roadmap", "build_project_status.py", "open"),
    ("project_status", "project_status/project_status.md", "项目状态报告", "人读项目状态摘要", "build_project_status.py", "open"),
    ("project_status", "project_status/project_status_scorecard.csv", "项目状态 scorecard", "按工作区模块聚合的状态指标", "build_project_status.py", "data"),
    ("project_status", "project_status/project_status_roadmap.csv", "项目状态 roadmap", "从 next actions 派生的推进队列快照", "build_project_status.py", "data"),
    ("project_status", "project_status/project_status_confirmations.csv", "项目状态确认队列", "仅列出需要显式确认的动作", "build_project_status.py", "data"),
    ("project_status", "project_status/project_status_index.csv", "项目状态索引", "project status 产物索引", "build_project_status.py", "data"),
    ("architecture", "architecture_audit/architecture_audit_readiness.json", "架构审计 readiness", "Phase 2/3 准备度和脚本/config/DAG 指标", "build_architecture_audit.py", "data"),
    ("architecture", "architecture_audit/architecture_audit.html", "架构审计工作台", "双击打开，查看 config 外置、DAG、脚本收敛准备度", "build_architecture_audit.py", "open"),
    ("architecture", "architecture_audit/architecture_audit.md", "架构审计报告", "人读 Phase 2/3 准备度摘要", "build_architecture_audit.py", "open"),
    ("architecture", "architecture_audit/architecture_phase_readiness.csv", "架构阶段准备度", "Phase 1/2/3 各项指标和下一步", "build_architecture_audit.py", "data"),
    ("architecture", "architecture_audit/architecture_script_inventory.csv", "根脚本清单", "根目录脚本行数、函数、lib 导入和本地 helper", "build_architecture_audit.py", "data"),
    ("architecture", "architecture_audit/architecture_config_inventory.csv", "config 常量清单", "config.py 大型常量和建议目标配置文件", "build_architecture_audit.py", "data"),
    ("architecture", "architecture_audit/architecture_config_targets.csv", "config 外置目标分组", "按目标 YAML 文件聚合候选常量、loader 和验证策略", "build_architecture_audit.py", "data"),
    ("architecture", "architecture_audit/architecture_refresh_commands.csv", "刷新命令清单", "refresh dry-run/write/post/final 命令图", "build_architecture_audit.py", "data"),
    ("architecture", "architecture_audit/architecture_recommendations.csv", "架构建议清单", "Phase 2/3 优先级建议", "build_architecture_audit.py", "data"),
    ("architecture", "architecture_audit/architecture_audit_index.csv", "架构审计索引", "architecture audit 产物索引", "build_architecture_audit.py", "data"),
    ("architecture", "script_consolidation/script_consolidation_readiness.json", "脚本收敛 readiness", "Phase 3 脚本 family 和 probe 状态", "plan_script_consolidation.py", "data"),
    ("architecture", "script_consolidation/script_consolidation.html", "脚本收敛计划页", "双击打开，查看可先探针的脚本 family 和 affected-path probe", "plan_script_consolidation.py", "open"),
    ("architecture", "script_consolidation/script_consolidation.md", "脚本收敛计划报告", "人读 Phase 3 脚本收敛计划", "plan_script_consolidation.py", "open"),
    ("architecture", "script_consolidation/script_family_inventory.csv", "脚本 family 清单", "按 workflow family 聚合脚本、行数、刷新标签和输出", "plan_script_consolidation.py", "data"),
    ("architecture", "script_consolidation/script_consolidation_candidates.csv", "脚本收敛候选", "Phase 3 合并候选、风险、阻塞和验证策略", "plan_script_consolidation.py", "data"),
    ("architecture", "script_consolidation/script_consolidation_probes.csv", "脚本收敛 probes", "合并前应先执行的 affected-path refresh 探针", "plan_script_consolidation.py", "data"),
    ("architecture", "script_consolidation/script_consolidation_index.csv", "脚本收敛索引", "script consolidation 产物索引", "plan_script_consolidation.py", "data"),
    ("config", "config_contracts/config_contracts_readiness.json", "配置契约 readiness", "外置配置、运行时常量和分类 golden 样本状态", "validate_config_contracts.py", "data"),
    ("config", "config_contracts/config_contract_checks.csv", "配置契约检查项", "broker 外置等价性和分类 golden 检查", "validate_config_contracts.py", "data"),
    ("config", "config_contracts/config_runtime_shapes.csv", "配置运行时结构", "待外置常量的当前大小和结构摘要", "validate_config_contracts.py", "data"),
    ("config", "config_contracts/classification_golden_samples.csv", "分类 golden 样本", "Phase 2B 外置分类规则前后的行为等价样本", "validate_config_contracts.py", "data"),
    ("config", "config_contracts/config_contracts.md", "配置契约报告", "人读配置契约和 golden 样本报告", "validate_config_contracts.py", "open"),
    ("config", "config_contracts/config_contracts_index.csv", "配置契约索引", "配置契约产物索引", "validate_config_contracts.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_audit_readiness.json", "分类目录审计 readiness", "整理后 symlink 覆盖状态", "build_catalogue_audit.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_expected_links.csv", "分类目录应有链接", "按当前元数据推导的每条 symlink 目标", "build_catalogue_audit.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_missing_links.csv", "分类目录缺失链接", "整理后 当前缺失或需补齐的 symlink 清单", "build_catalogue_audit.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_conflicts.csv", "分类目录路径冲突", "补齐时需要编号避让的 symlink 清单", "build_catalogue_audit.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_summary_by_year_industry.csv", "分类目录行业摘要", "按年份/一级行业统计目录覆盖", "build_catalogue_audit.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_audit_checks.csv", "分类目录审计检查项", "目录审计 guardrails", "build_catalogue_audit.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_audit_index.csv", "分类目录审计索引", "目录审计产物索引", "build_catalogue_audit.py", "data"),
    ("catalogue_audit", "catalogue_audit/catalogue_audit.md", "分类目录审计报告", "人读整理后目录缺口摘要", "build_catalogue_audit.py", "open"),
    ("catalogue_audit", "catalogue_audit/catalogue_audit.html", "分类目录审计工作台", "双击打开，筛选整理后缺失/冲突 symlink", "build_catalogue_audit.py", "open"),
    ("catalogue_sync", "catalogue_sync_preflight/catalogue_sync_preflight_readiness.json", "分类目录补齐预检 readiness", "写整理后前的确认状态和基线", "build_catalogue_sync_preflight.py", "data"),
    ("catalogue_sync", "catalogue_sync_preflight/catalogue_sync_preflight.html", "分类目录补齐预检页", "双击打开，核对命令、guardrails 和计划链接", "build_catalogue_sync_preflight.py", "open"),
    ("catalogue_sync", "catalogue_sync_preflight/catalogue_sync_preflight.md", "分类目录补齐预检报告", "人读目录补齐确认包", "build_catalogue_sync_preflight.py", "open"),
    ("catalogue_sync", "catalogue_sync_preflight/catalogue_sync_commands.csv", "分类目录补齐命令", "dry-run、执行和 post-run 验收命令", "build_catalogue_sync_preflight.py", "data"),
    ("catalogue_sync", "catalogue_sync_preflight/catalogue_sync_checklist.csv", "分类目录补齐 guardrails", "写目录前检查项", "build_catalogue_sync_preflight.py", "data"),
    ("catalogue_sync", "catalogue_sync_preflight/catalogue_sync_plan.csv", "分类目录补齐计划", "会创建的 symlink 目标清单", "build_catalogue_sync_preflight.py", "data"),
    ("catalogue_sync", "catalogue_sync_preflight/catalogue_sync_preflight_index.csv", "分类目录补齐预检索引", "目录补齐预检产物索引", "build_catalogue_sync_preflight.py", "data"),
    ("rules", "rule_candidates/rule_candidates_index.csv", "规则候选索引", "P2 规则候选文件索引", "build_rule_candidates.py", "data"),
    ("rules", "rule_candidates/rule_candidate_review_queue.csv", "人工审阅队列", "可填写的审阅主队列", "build_rule_candidates.py", "data"),
    ("rules", "rule_candidates/approved_rule_candidates.csv", "已确认候选", "P2 只应消费 approved 行", "build_rule_candidates.py", "data"),
    ("rules", "rule_candidates/rule_review_summary.csv", "审阅状态汇总", "pending/approved 状态统计", "build_rule_candidates.py", "data"),
    ("review", "review_packets/review_workbench.html", "审阅工作台", "双击打开，填写草稿并导出 decisions CSV", "build_review_packets.py", "open"),
    ("review", "review_packets/review_decisions_template.csv", "审阅决策模板", "可在表格中填写的 decisions 模板", "build_review_packets.py", "data"),
    ("review", "review_packets/review_packet_index.csv", "审阅包索引", "Top50/quick wins/parser/unclassified 包索引", "build_review_packets.py", "data"),
    ("review", "review_packets/review_guide.md", "审阅指南", "人工审阅步骤说明", "build_review_packets.py", "open"),
    ("review", "review_evidence/review_evidence_summary.csv", "审阅证据摘要", "每个 review_id 的建议、风险和来源摘要", "build_review_evidence.py", "data"),
    ("review", "review_evidence/review_evidence_samples.csv", "审阅样本明细", "展开 sample_topics/sample_paths 便于抽查", "build_review_evidence.py", "data"),
    ("review", "review_evidence/review_prefill_hints.csv", "审阅预填提示", "只保留 pending 的可参考预填字段", "build_review_evidence.py", "data"),
    ("review", "review_evidence/review_fast_lane.csv", "Fast lane 审阅队列", "高置信、无风险标记的优先审阅候选", "build_review_evidence.py", "data"),
    ("review", "review_evidence/review_fast_lane.md", "Fast lane 说明", "优先审阅队列的人读摘要", "build_review_evidence.py", "open"),
    ("review", "review_evidence/fast_lane_decisions_draft.csv", "Fast lane decisions 草稿", "可复制修改的 decisions CSV 起点，默认 pending", "build_review_evidence.py", "data"),
    ("review", "review_evidence/fast_lane_decisions_draft.md", "Fast lane decisions 草稿说明", "安全使用草稿导入计划的说明", "build_review_evidence.py", "open"),
    ("review", "review_evidence/review_evidence_readiness.json", "审阅证据状态", "机器可读 evidence 包统计", "build_review_evidence.py", "data"),
    ("review", "review_evidence/review_evidence_guide.md", "审阅证据指南", "人工使用 evidence 包的说明", "build_review_evidence.py", "open"),
    ("review", "fast_lane_approval_preview/fast_lane_approval_readiness.json", "Fast lane 批量批准预览状态", "批量 approved 预览的机器可读状态", "build_fast_lane_approval_preview.py", "data"),
    ("review", "fast_lane_approval_preview/fast_lane_approval_review.html", "Fast lane 批量批准审阅页", "集中查看预览 decisions、导入计划、P2 actions 和样本证据", "build_fast_lane_approval_preview.py", "open"),
    ("review", "fast_lane_approval_preview/fast_lane_approval_preview.md", "Fast lane 批量批准预览报告", "批量批准预览的人读说明和命令", "build_fast_lane_approval_preview.py", "open"),
    ("review", "fast_lane_approval_preview/fast_lane_approved_decisions_preview.csv", "Fast lane approved decisions 预览", "预览用 approved decisions CSV，需人工确认后再 apply", "build_fast_lane_approval_preview.py", "data"),
    ("review", "fast_lane_approval_preview/fast_lane_approval_index.csv", "Fast lane 批量批准预览索引", "批量批准预览产物索引", "build_fast_lane_approval_preview.py", "data"),
    ("review", "fast_lane_approval_preview/import_plan/import_readiness.json", "Fast lane 导入预览状态", "预览 decisions 的导入 dry-run 状态", "build_fast_lane_approval_preview.py", "data"),
    ("review", "fast_lane_approval_preview/import_plan/merge_plan.csv", "Fast lane 导入预览计划", "预览 decisions 合并到审阅队列的 dry-run 计划", "build_fast_lane_approval_preview.py", "data"),
    ("review", "fast_lane_approval_preview/import_plan/validation_issues.csv", "Fast lane 导入预览问题", "预览 decisions 的导入校验问题", "build_fast_lane_approval_preview.py", "data"),
    ("review", "fast_lane_approval_preview/p2_actions/approved_rule_actions.csv", "Fast lane 批量批准 P2 actions", "预览批准后会进入 P2 的人工规则动作", "build_fast_lane_approval_preview.py", "data"),
    ("review", "fast_lane_approval_preview/p2_actions/p2_rule_plan.md", "Fast lane 批量批准 P2 计划", "预览批准后的人读 P2 计划", "build_fast_lane_approval_preview.py", "open"),
    ("review", "fast_lane_risk_audit/fast_lane_risk_audit_readiness.json", "Fast lane 风险审计状态", "批量批准预览的语义风险分层状态", "build_fast_lane_risk_audit.py", "data"),
    ("review", "fast_lane_risk_audit/fast_lane_risk_audit.html", "Fast lane 风险审计页", "集中查看 high/medium/low 风险、风险原因和样本", "build_fast_lane_risk_audit.py", "open"),
    ("review", "fast_lane_risk_audit/fast_lane_risk_audit.csv", "Fast lane 风险审计明细", "每个 approval preview decision 的风险标记", "build_fast_lane_risk_audit.py", "data"),
    ("review", "fast_lane_risk_audit/fast_lane_risk_summary.csv", "Fast lane 风险审计摘要", "按风险等级聚合的数量和 top flags", "build_fast_lane_risk_audit.py", "data"),
    ("review", "fast_lane_risk_audit/fast_lane_risk_audit.md", "Fast lane 风险审计报告", "人读风险审计摘要和优先抽查清单", "build_fast_lane_risk_audit.py", "open"),
    ("review", "fast_lane_risk_gated_preview/risk_gated_readiness.json", "Fast lane 风险门控状态", "按风险分层后的批量确认入口状态", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/risk_gated_preview.html", "Fast lane 风险门控页", "集中查看低/中/高风险分流和下一步", "build_fast_lane_risk_gated_preview.py", "open"),
    ("review", "fast_lane_risk_gated_preview/risk_gated_preview.md", "Fast lane 风险门控报告", "人读风险门控计划和确认命令", "build_fast_lane_risk_gated_preview.py", "open"),
    ("review", "fast_lane_risk_gated_preview/risk_gate_plan.csv", "Fast lane 风险门控计划", "低/中/高风险 gate 顺序和下一步", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/risk_gated_index.csv", "Fast lane 风险门控索引", "风险门控产物索引", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/all_decisions_with_risk.csv", "Fast lane 全量带风险 decisions", "approval preview decisions 叠加风险字段后的全量明细", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/low_risk_decisions_preview.csv", "Fast lane 低风险 decisions", "低风险首批人工确认候选", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/medium_risk_spot_check_decisions.csv", "Fast lane 中风险抽查 decisions", "中风险先抽查再决定是否纳入下一批", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/high_risk_review_first_decisions.csv", "Fast lane 高风险优先人工审阅 decisions", "高风险不进入自动批量确认", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/low_risk_import_plan/import_readiness.json", "Fast lane 低风险导入状态", "低风险 decisions 的导入 dry-run 状态", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/low_risk_import_plan/merge_plan.csv", "Fast lane 低风险导入计划", "低风险 decisions 合并到审阅队列的 dry-run 计划", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/low_risk_import_plan/validation_issues.csv", "Fast lane 低风险导入问题", "低风险 decisions 的导入校验问题", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/low_risk_p2_actions/p2_readiness.json", "Fast lane 低风险 P2 状态", "低风险 decisions 对应的 P2 预览状态", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/low_risk_p2_actions/approved_rule_actions.csv", "Fast lane 低风险 P2 actions", "低风险 decisions 对应的人工规则动作预览", "build_fast_lane_risk_gated_preview.py", "data"),
    ("review", "fast_lane_risk_gated_preview/low_risk_p2_actions/p2_rule_plan.md", "Fast lane 低风险 P2 计划", "低风险 P2 预览的人读说明", "build_fast_lane_risk_gated_preview.py", "open"),
    ("review", "fast_lane_low_risk_spot_check/low_risk_spot_check_readiness.json", "Fast lane 低风险抽查状态", "低风险首批确认前的抽查 readiness", "build_fast_lane_low_risk_spot_check.py", "data"),
    ("review", "fast_lane_low_risk_spot_check/low_risk_spot_check.html", "Fast lane 低风险抽查页", "集中查看低风险首批抽查样本和全量明细", "build_fast_lane_low_risk_spot_check.py", "open"),
    ("review", "fast_lane_low_risk_spot_check/low_risk_spot_check.md", "Fast lane 低风险抽查报告", "人读抽查覆盖和下一步命令", "build_fast_lane_low_risk_spot_check.py", "open"),
    ("review", "fast_lane_low_risk_spot_check/low_risk_spot_check_all.csv", "Fast lane 低风险抽查全量", "低风险 63 条带证据和抽查标记的全量表", "build_fast_lane_low_risk_spot_check.py", "data"),
    ("review", "fast_lane_low_risk_spot_check/low_risk_spot_check_sample.csv", "Fast lane 低风险抽查样本", "低风险首批 deterministic spot-check 样本", "build_fast_lane_low_risk_spot_check.py", "data"),
    ("review", "fast_lane_low_risk_spot_check/low_risk_spot_check_summary.csv", "Fast lane 低风险抽查摘要", "按 candidate/action/risk flag 汇总抽查覆盖", "build_fast_lane_low_risk_spot_check.py", "data"),
    ("review", "fast_lane_low_risk_spot_check/low_risk_spot_check_index.csv", "Fast lane 低风险抽查索引", "低风险抽查包产物索引", "build_fast_lane_low_risk_spot_check.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/low_risk_apply_preflight_readiness.json", "Fast lane 低风险 apply 预检状态", "低风险 63 条 apply 前的机器可读预检", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/low_risk_apply_preflight.html", "Fast lane 低风险 apply 预检页", "集中查看 apply guardrails 和待变更行", "build_fast_lane_low_risk_apply_preflight.py", "open"),
    ("review", "fast_lane_low_risk_apply_preflight/low_risk_apply_preflight.md", "Fast lane 低风险 apply 预检报告", "人读 apply 预检、guardrails 和需确认命令", "build_fast_lane_low_risk_apply_preflight.py", "open"),
    ("review", "fast_lane_low_risk_apply_preflight/low_risk_apply_ready_rows.csv", "Fast lane 低风险 apply 待变更行", "apply 后会从 pending 变成 approved 的 63 行", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/low_risk_apply_no_change_rows.csv", "Fast lane 低风险 apply 不变行", "当前低风险 decisions 不会影响的审阅队列行", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/low_risk_apply_guardrails.csv", "Fast lane 低风险 apply guardrails", "apply 前置检查结果", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/low_risk_apply_preflight_index.csv", "Fast lane 低风险 apply 预检索引", "apply preflight 产物索引", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/import_plan/import_readiness.json", "Fast lane 低风险 apply import 状态", "低风险 decisions 重新计算的 import readiness", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/import_plan/merge_plan.csv", "Fast lane 低风险 apply merge plan", "低风险 decisions 对当前审阅队列的完整 merge plan", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_low_risk_apply_preflight/import_plan/validation_issues.csv", "Fast lane 低风险 apply 校验问题", "低风险 apply preflight 的 import 校验问题", "build_fast_lane_low_risk_apply_preflight.py", "data"),
    ("review", "fast_lane_non_low_review/non_low_review_readiness.json", "Fast lane 中高风险处理状态", "中/高风险 fast lane 候选的人工处理 readiness", "build_fast_lane_non_low_review.py", "data"),
    ("review", "fast_lane_non_low_review/non_low_review.html", "Fast lane 中高风险处理页", "集中查看 15 条 medium 和 3 条 high 的风险原因与样本", "build_fast_lane_non_low_review.py", "open"),
    ("review", "fast_lane_non_low_review/non_low_review.md", "Fast lane 中高风险处理报告", "人读中高风险处理摘要和 guardrails", "build_fast_lane_non_low_review.py", "open"),
    ("review", "fast_lane_non_low_review/non_low_review_all.csv", "Fast lane 中高风险全量", "18 条中高风险 fast lane 候选明细", "build_fast_lane_non_low_review.py", "data"),
    ("review", "fast_lane_non_low_review/medium_risk_review.csv", "Fast lane 中风险抽查表", "15 条 medium risk 候选，抽查后再决定是否进入下一批", "build_fast_lane_non_low_review.py", "data"),
    ("review", "fast_lane_non_low_review/high_risk_review.csv", "Fast lane 高风险优先审阅表", "3 条 high risk 候选，不进入批量 apply", "build_fast_lane_non_low_review.py", "data"),
    ("review", "fast_lane_non_low_review/non_low_review_decisions_template.csv", "Fast lane 中高风险人工决策模板", "默认 pending 的人工决策模板，避免误导入为 approved", "build_fast_lane_non_low_review.py", "data"),
    ("review", "fast_lane_non_low_review/non_low_review_summary.csv", "Fast lane 中高风险处理摘要", "按风险等级、建议处理、risk flag 汇总", "build_fast_lane_non_low_review.py", "data"),
    ("review", "fast_lane_non_low_review/non_low_review_guardrails.csv", "Fast lane 中高风险 guardrails", "中高风险处理包前置检查结果", "build_fast_lane_non_low_review.py", "data"),
    ("review", "fast_lane_non_low_review/non_low_review_index.csv", "Fast lane 中高风险处理索引", "中高风险处理包产物索引", "build_fast_lane_non_low_review.py", "data"),
    ("review", "manual_review_worklist/manual_review_readiness.json", "人工审阅 worklist readiness", "人工审阅工作队列状态", "build_manual_review_worklist.py", "data"),
    ("review", "manual_review_worklist/manual_review.html", "人工审阅 worklist 页面", "双击打开，集中查看中高风险与规则候选审阅队列", "build_manual_review_worklist.py", "open"),
    ("review", "manual_review_worklist/manual_review.md", "人工审阅 worklist 报告", "人读人工审阅摘要", "build_manual_review_worklist.py", "open"),
    ("review", "manual_review_worklist/manual_review_actions.csv", "人工审阅动作", "manual_review next actions 入口", "build_manual_review_worklist.py", "data"),
    ("review", "manual_review_worklist/manual_review_worklist.csv", "人工审阅 worklist 明细", "合并 18 条中高风险和 200 条规则候选", "build_manual_review_worklist.py", "data"),
    ("review", "manual_review_worklist/manual_review_summary.csv", "人工审阅 worklist 摘要", "按来源、候选类型、风险和建议聚合", "build_manual_review_worklist.py", "data"),
    ("review", "manual_review_worklist/manual_review_index.csv", "人工审阅 worklist 索引", "人工审阅 worklist 产物索引", "build_manual_review_worklist.py", "data"),
    ("review", "review_decision_import/import_readiness.json", "决策导入状态", "decisions CSV 导入计划状态", "import_review_decisions.py", "data"),
    ("review", "review_decision_import/merge_plan.csv", "决策合并计划", "导入源审阅队列前的 dry-run 计划", "import_review_decisions.py", "data"),
    ("review", "review_decision_import/validation_issues.csv", "导入校验问题", "缺字段/无效状态等问题", "import_review_decisions.py", "data"),
    ("review", "review_decision_import/import_report.md", "导入报告", "安全导入流程说明", "import_review_decisions.py", "open"),
    ("p2", "p2_rule_plan/p2_readiness.json", "P2 readiness", "是否可进入规则修改", "plan_p2_rule_updates.py", "data"),
    ("p2", "p2_rule_plan/approved_rule_actions.csv", "P2 actions", "approved 行转人工规则修改动作", "plan_p2_rule_updates.py", "data"),
    ("p2", "p2_rule_plan/p2_rule_plan.md", "P2 计划", "P2 规则修正说明", "plan_p2_rule_updates.py", "open"),
    ("p2", "p2_rule_plan/p2_rule_plan_index.csv", "P2 计划索引", "P2 输出文件索引", "plan_p2_rule_updates.py", "data"),
    ("p2", "p2_fast_lane_preview/p2_readiness.json", "Fast lane P2 readiness", "fast lane 假设确认后的 P2 预览", "plan_p2_rule_updates.py", "data"),
    ("p2", "p2_fast_lane_preview/approved_rule_actions.csv", "Fast lane P2 actions", "fast lane 对应的人工规则动作预览", "plan_p2_rule_updates.py", "data"),
    ("p2", "p2_fast_lane_preview/p2_rule_plan.md", "Fast lane P2 计划", "fast lane 预览的人读说明", "plan_p2_rule_updates.py", "open"),
    ("p2", "p2_fast_lane_preview/p2_rule_plan_index.csv", "Fast lane P2 索引", "fast lane 预览输出索引", "plan_p2_rule_updates.py", "data"),
    ("p2_formalize", "p2_formalize/formalize_readiness.json", "P2 正稿化 readiness", "p2_tmp 提升为正式 output 的状态", "formalize_p2_output.py", "data"),
    ("p2_formalize", "p2_formalize/formalize_report.md", "P2 正稿化报告", "人读正稿化流程和差异摘要", "formalize_p2_output.py", "open"),
    ("p2_formalize", "p2_formalize/formalize_index.csv", "P2 正稿化索引", "正稿化产物索引", "formalize_p2_output.py", "data"),
    ("p2_formalize", "p2_formalize/formalize_summary.csv", "P2 正稿化摘要", "source/target/DB 差异计数", "formalize_p2_output.py", "data"),
    ("p2_formalize", "p2_formalize/formalize_file_plan.csv", "P2 正稿化文件计划", "待覆盖文件 hash、行数和动作", "formalize_p2_output.py", "data"),
    ("p2_formalize", "p2_formalize/formalize_changed_records.csv", "P2 正稿化变更明细", "正式 output 与 p2_tmp 的逐条差异", "formalize_p2_output.py", "data"),
    ("p2_formalize", "p2_formalize/formalize_field_changes.csv", "P2 正稿化字段统计", "字段级变化数量", "formalize_p2_output.py", "data"),
    ("p2_formalize", "p2_formalize/formalize_apply_result.json", "P2 正稿化执行结果", "仅 --apply 后生成，含备份路径和验证", "formalize_p2_output.py", "data"),
    ("health", "health/library_health.json", "健康报告 JSON", "机器可读健康状态", "validate_library.py", "data"),
    ("health", "health/library_health.md", "健康报告", "人读健康状态", "validate_library.py", "open"),
    ("health", "health/library_health_checks.csv", "健康检查 CSV", "所有检查项", "validate_library.py", "data"),
    ("health", "static_view_validation/static_view_validation_readiness.json", "静态页面验证 readiness", "无浏览器依赖的 HTML/嵌入 JSON/链接检查状态", "validate_static_views.py", "data"),
    ("health", "static_view_validation/static_view_validation_checks.csv", "静态页面验证检查项", "Dashboard、RAG 预检和执行包的静态检查明细", "validate_static_views.py", "data"),
    ("health", "static_view_validation/static_view_validation_report.md", "静态页面验证报告", "人读静态页面验证结果", "validate_static_views.py", "open"),
    ("health", "static_view_validation/static_view_validation_index.csv", "静态页面验证索引", "静态页面验证产物索引", "validate_static_views.py", "data"),
    ("refresh", "refresh/last_refresh.json", "最近刷新 JSON", "刷新命令、前后计数和 mtime", "refresh_research_library.py", "data"),
    ("refresh", "refresh/last_refresh.md", "最近刷新摘要", "人读刷新摘要", "refresh_research_library.py", "open"),
    ("refresh", "refresh/post_summary_commands.json", "刷新后置命令 JSON", "summary 写入后执行的 health/dashboard/static 收尾命令结果", "refresh_research_library.py", "data"),
    ("refresh", "refresh/post_summary_commands.md", "刷新后置命令摘要", "人读 summary 后置命令执行结果", "refresh_research_library.py", "open"),
    ("rag_coverage", "rag_text_coverage/rag_text_coverage_readiness.json", "RAG text coverage readiness", "RAG 正文覆盖诊断状态", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_coverage_report.md", "RAG text coverage 报告", "人读 RAG 正文覆盖诊断", "build_rag_text_coverage.py", "open"),
    ("rag_coverage", "rag_text_coverage/rag_text_coverage_index.csv", "RAG text coverage 索引", "RAG 正文覆盖产物索引", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_missing.csv", "RAG 未提取全文明细", "text_length=0 的全量报告队列", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_existing.csv", "RAG 已提取全文明细", "已有 text 的报告清单", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_priority_queue.csv", "RAG 提取优先队列", "未来抽取批次的 Top 优先候选", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_image_pdf.csv", "RAG 图片 PDF 队列", "已标记 image PDF 的报告清单", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_coverage_by_year.csv", "RAG 年份覆盖", "按年份统计 text/summary 覆盖", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_coverage_by_industry.csv", "RAG 行业覆盖", "按行业统计 text/summary 覆盖", "build_rag_text_coverage.py", "data"),
    ("rag_coverage", "rag_text_coverage/rag_text_coverage_by_broker.csv", "RAG 券商覆盖", "按券商统计 text/summary 覆盖", "build_rag_text_coverage.py", "data"),
    ("rag_extract", "rag_extract_plan/rag_extract_plan_readiness.json", "RAG 抽取批次 readiness", "RAG 抽取批次计划状态和链接", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/rag_extract_plan_report.md", "RAG 抽取批次报告", "人读 RAG 抽取批次计划", "build_rag_extract_plan.py", "open"),
    ("rag_extract", "rag_extract_plan/rag_extract_review.html", "RAG 抽取审阅页", "双击打开，筛选下一批 RAG 抽取优先队列", "build_rag_extract_plan.py", "open"),
    ("rag_extract", "rag_extract_plan/rag_extract_plan_index.csv", "RAG 抽取批次索引", "RAG 抽取计划产物索引", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/extract_next_2026_100.csv", "RAG 2026 下一批 100", "按现有 pipeline 顺序的 2026 下一批", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/extract_next_2026_500.csv", "RAG 2026 下一批 500", "按现有 pipeline 顺序的 2026 下一批", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/extract_next_2025_100.csv", "RAG 2025 下一批 100", "按现有 pipeline 顺序的 2025 下一批", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/extract_next_2025_500.csv", "RAG 2025 下一批 500", "按现有 pipeline 顺序的 2025 下一批", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/extract_priority_top1000.csv", "RAG 优先队列 Top1000", "人工审阅优先级排序队列", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/extract_year_commands.csv", "RAG 年份抽取命令", "按年份生成的命令提示，需确认后执行", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_plan/extract_industry_backlog.csv", "RAG 行业抽取 backlog", "按行业统计待抽取缺口", "build_rag_extract_plan.py", "data"),
    ("rag_extract", "rag_extract_preflight/rag_extract_preflight_readiness.json", "RAG 抽取预检 readiness", "执行前确认状态、DB 基线和默认命令", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/rag_extract_preflight.html", "RAG 抽取预检页", "双击打开，查看 pipeline 实际批次和 guardrails", "build_rag_extract_preflight.py", "open"),
    ("rag_extract", "rag_extract_preflight/rag_extract_preflight_report.md", "RAG 抽取预检报告", "人读执行前预检摘要和风险提示", "build_rag_extract_preflight.py", "open"),
    ("rag_extract", "rag_extract_preflight/rag_extract_preflight_summary.csv", "RAG 抽取预检摘要", "按 2026/2025 与 100/500 聚合的预检结果", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/rag_extract_preflight_guardrails.csv", "RAG 抽取预检 guardrails", "执行前安全检查列表", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/rag_extract_preflight_issues.csv", "RAG 抽取预检问题", "真实 pipeline 批次与计划不一致等问题行", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/rag_extract_preflight_index.csv", "RAG 抽取预检索引", "预检包产物索引", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/preflight_next_2026_100.csv", "RAG 2026 预检 100", "pipeline 实际下一批 2026 100 条", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/preflight_next_2026_500.csv", "RAG 2026 预检 500", "pipeline 实际下一批 2026 500 条", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/preflight_next_2025_100.csv", "RAG 2025 预检 100", "pipeline 实际下一批 2025 100 条", "build_rag_extract_preflight.py", "data"),
    ("rag_extract", "rag_extract_preflight/preflight_next_2025_500.csv", "RAG 2025 预检 500", "pipeline 实际下一批 2025 500 条", "build_rag_extract_preflight.py", "data"),
    ("rag_execution", "rag_execution_packet/rag_execution_packet_readiness.json", "RAG 执行包 readiness", "授权前 DB 写入执行包状态和基线", "build_rag_execution_packet.py", "data"),
    ("rag_execution", "rag_execution_packet/rag_execution_packet.html", "RAG 执行包页面", "双击打开，核对确认文本、命令和验收步骤", "build_rag_execution_packet.py", "open"),
    ("rag_execution", "rag_execution_packet/rag_execution_packet.md", "RAG 执行包报告", "人读 RAG 写库授权前执行包", "build_rag_execution_packet.py", "open"),
    ("rag_execution", "rag_execution_packet/rag_execution_commands.csv", "RAG 执行命令清单", "precheck、写库命令和 post-run 验收命令", "build_rag_execution_packet.py", "data"),
    ("rag_execution", "rag_execution_packet/rag_execution_checklist.csv", "RAG 执行检查清单", "授权前 guardrails 和 DB 基线检查", "build_rag_execution_packet.py", "data"),
    ("rag_execution", "rag_execution_packet/rag_execution_packet_index.csv", "RAG 执行包索引", "执行包产物索引", "build_rag_execution_packet.py", "data"),
    ("rag_sync", "rag_sync_plan/sync_metadata_readiness.json", "P4b DB 同步 readiness", "DB 元数据同步计划状态和链接", "rag_system/sync_metadata.py", "data"),
    ("rag_sync", "rag_sync_plan/sync_metadata_index.csv", "P4b DB 同步索引", "DB 同步计划产物索引", "rag_system/sync_metadata.py", "data"),
    ("rag_sync", "rag_sync_plan/sync_metadata_report.md", "P4b DB 同步报告", "人读 DB 元数据同步计划", "rag_system/sync_metadata.py", "open"),
    ("rag_sync", "rag_sync_plan/sync_metadata_summary.csv", "P4b DB 同步 dry-run 摘要", "output vs DB 元数据同步计划", "rag_system/sync_metadata.py", "data"),
    ("rag_sync", "rag_sync_plan/sync_metadata_field_changes.csv", "P4b 字段变化统计", "待同步字段级变化数量", "rag_system/sync_metadata.py", "data"),
    ("rag_sync", "rag_sync_plan/sync_metadata_missing_in_db.csv", "P4b DB 缺失记录", "source metadata 中有但 DB 缺失的记录", "rag_system/sync_metadata.py", "data"),
    ("rag_sync", "rag_sync_plan/sync_metadata_updates.csv", "P4b 更新明细", "待同步字段明细", "rag_system/sync_metadata.py", "data"),
    ("rag_sync", "rag_sync_plan/sync_metadata_classification_changes.csv", "P4b 分类变化", "行业迁移/分类变化样本", "rag_system/sync_metadata.py", "data"),
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build generated artifact manifest.")
    parser.add_argument("--dry-run", action="store_true", help="Print manifest summary without writing files.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    rows = build_rows()
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "artifact_count": len(rows),
        "existing_count": sum(1 for row in rows if row["exists"]),
        "missing_count": sum(1 for row in rows if not row["exists"]),
        "categories": category_counts(rows),
        "artifacts": rows,
    }

    if args.dry_run:
        print("dry-run: no files written")
        print(
            f"artifacts={payload['artifact_count']} "
            f"existing={payload['existing_count']} "
            f"missing={payload['missing_count']}"
        )
        for row in rows:
            if not row["exists"]:
                print(f"missing {row['relative_path']}")
        return

    MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
    write_json(MANIFEST_JSON, payload)
    write_csv(MANIFEST_CSV, rows, MANIFEST_CSV_FIELDS)
    write_markdown(MANIFEST_MD, payload)
    print(f"wrote {MANIFEST_DIR}")
    print(
        f"artifacts={payload['artifact_count']} "
        f"existing={payload['existing_count']} "
        f"missing={payload['missing_count']}"
    )


def build_rows() -> list[dict]:
    rows = []
    for category, relative_path, title, purpose, producer, action in ARTIFACT_DEFS:
        path = OUTPUT_DIR / relative_path
        rows.append(
            {
                "category": category,
                "title": title,
                "relative_path": relative_path,
                "exists": path.exists(),
                "bytes": path.stat().st_size if path.exists() else 0,
                "modified_at": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
                if path.exists()
                else "",
                "action": action,
                "producer": producer,
                "purpose": purpose,
            }
        )
    rows.sort(key=lambda row: (row["category"], row["relative_path"]))
    return rows


def category_counts(rows: list[dict]) -> dict:
    counts: dict[str, dict] = {}
    for row in rows:
        item = counts.setdefault(row["category"], {"total": 0, "existing": 0, "missing": 0})
        item["total"] += 1
        if row["exists"]:
            item["existing"] += 1
        else:
            item["missing"] += 1
    return counts


def write_markdown(path: Path, payload: dict) -> None:
    lines = [
        "# 研报库产物清单",
        "",
        f"- 生成时间: {payload['generated_at']}",
        f"- generation_id: {payload.get('generation_id', '')}",
        f"- 产物数: {payload['artifact_count']:,}",
        f"- 已存在: {payload['existing_count']:,}",
        f"- 缺失: {payload['missing_count']:,}",
        "",
        "## Categories",
        "",
        "| Category | Existing | Total |",
        "|---|---:|---:|",
    ]
    for category, counts in sorted(payload["categories"].items()):
        lines.append(f"| {category} | {counts['existing']} | {counts['total']} |")

    lines.extend(["", "## Artifacts", "", "| Category | Title | Path | Action | Producer | Purpose |", "|---|---|---|---|---|---|"])
    for row in payload["artifacts"]:
        path_text = row["relative_path"] if row["exists"] else f"{row['relative_path']} (missing)"
        lines.append(
            f"| {row['category']} | {row['title']} | `{path_text}` | {row['action']} | `{row['producer']}` | {row['purpose']} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
