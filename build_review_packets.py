#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build review packets from the rule-candidate review queue.

The packets are derived artifacts for human review acceleration. They read
output/rule_candidates/rule_candidate_review_queue.csv and write compact,
prioritized CSV/Markdown/JSON files under output/review_packets/. They do not
modify the review queue, classification rules, formal JSONL, PDFs, or RAG DB.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
RULE_QUEUE = OUTPUT_DIR / "rule_candidates" / "rule_candidate_review_queue.csv"
PACKET_DIR = OUTPUT_DIR / "review_packets"
REVIEW_EVIDENCE_DIR = OUTPUT_DIR / "review_evidence"
REVIEW_EVIDENCE_SUMMARY = REVIEW_EVIDENCE_DIR / "review_evidence_summary.csv"
REVIEW_EVIDENCE_SAMPLES = REVIEW_EVIDENCE_DIR / "review_evidence_samples.csv"
REVIEW_PREFILL_HINTS = REVIEW_EVIDENCE_DIR / "review_prefill_hints.csv"
REVIEW_FAST_LANE = REVIEW_EVIDENCE_DIR / "review_fast_lane.csv"
FAST_LANE_APPROVAL_DIR = OUTPUT_DIR / "fast_lane_approval_preview"
FAST_LANE_APPROVAL_READINESS = FAST_LANE_APPROVAL_DIR / "fast_lane_approval_readiness.json"
FAST_LANE_APPROVAL_DECISIONS = FAST_LANE_APPROVAL_DIR / "fast_lane_approved_decisions_preview.csv"
FAST_LANE_RISK_DIR = OUTPUT_DIR / "fast_lane_risk_audit"
FAST_LANE_RISK_READINESS = FAST_LANE_RISK_DIR / "fast_lane_risk_audit_readiness.json"
FAST_LANE_RISK_AUDIT = FAST_LANE_RISK_DIR / "fast_lane_risk_audit.csv"
FAST_LANE_RISK_GATED_DIR = OUTPUT_DIR / "fast_lane_risk_gated_preview"
FAST_LANE_RISK_GATED_READINESS = FAST_LANE_RISK_GATED_DIR / "risk_gated_readiness.json"
FAST_LANE_LOW_RISK_SPOT_DIR = OUTPUT_DIR / "fast_lane_low_risk_spot_check"
FAST_LANE_LOW_RISK_SPOT_READINESS = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check_readiness.json"
FAST_LANE_LOW_RISK_APPLY_DIR = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight"
FAST_LANE_LOW_RISK_APPLY_READINESS = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_preflight_readiness.json"
FAST_LANE_NON_LOW_DIR = OUTPUT_DIR / "fast_lane_non_low_review"
FAST_LANE_NON_LOW_READINESS = FAST_LANE_NON_LOW_DIR / "non_low_review_readiness.json"

READINESS_FILENAME = "review_packet_readiness.json"
INDEX_FILENAME = "review_packet_index.csv"
GUIDE_FILENAME = "review_guide.md"
DECISIONS_TEMPLATE_FILENAME = "review_decisions_template.csv"
WORKBENCH_FILENAME = "review_workbench.html"

PACKET_DEFS = [
    {
        "packet_id": "top50",
        "filename": "review_packet_top50.csv",
        "title": "Top 50 总优先级",
        "description": "按 source_priority / impact_count 排序，先审这些最能推动 P2。",
        "sets": None,
        "limit": 50,
    },
    {
        "packet_id": "quick_wins",
        "filename": "review_packet_quick_wins.csv",
        "title": "Quick wins",
        "description": "优先审 ticker/company alias，通常能直接转成 config.py 映射。",
        "sets": {"company_alias", "ticker_without_company"},
        "limit": 60,
    },
    {
        "packet_id": "parser_fixes",
        "filename": "review_packet_parser_fixes.csv",
        "title": "解析规则修复",
        "description": "短标题、公司名噪声、日期越界，通常对应 classify_reports.py parser 修复。",
        "sets": {"short_title", "company_noise", "date_out_of_year"},
        "limit": 60,
    },
    {
        "packet_id": "unclassified",
        "filename": "review_packet_unclassified.csv",
        "title": "未分类关键词",
        "description": "未分类关键词候选，优先判断是否能补行业关键词或公司映射。",
        "sets": {"unclassified_keyword"},
        "limit": 60,
    },
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build human-review packets from rule candidates.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned outputs without writing files.")
    parser.add_argument("--queue", type=Path, default=RULE_QUEUE, help="Review queue CSV to consume.")
    parser.add_argument("--output-dir", type=Path, default=PACKET_DIR, help="Packet output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    queue_rows = read_csv(args.queue)
    enriched_rows = [enrich_row(row) for row in queue_rows]
    pending_rows = [row for row in enriched_rows if row["effective_status"] == "pending"]
    packets = build_packets(pending_rows)
    decision_rows = build_decision_template(pending_rows)
    evidence = load_review_evidence()
    approval_preview = load_fast_lane_approval_preview(args.output_dir)
    index_rows = build_index(packets, decision_rows)
    readiness = build_readiness(
        args.output_dir,
        queue_rows,
        enriched_rows,
        pending_rows,
        packets,
        decision_rows,
        evidence,
        approval_preview,
    )

    if args.dry_run:
        print("dry-run: no files written")
        print(f"queue: {args.queue}")
        print(f"output_dir: {args.output_dir}")
        print(
            "readiness="
            f"queue={readiness['queue_rows']} "
            f"pending={readiness['pending_rows']} "
            f"approved={readiness['approved_rows']} "
            f"packets={readiness['packet_count']}"
        )
        for packet in packets:
            print(f"{packet['definition']['filename']}: rows={len(packet['rows']):,}")
            for row in packet["rows"][:2]:
                print(f"  - {row['review_id']} {row['candidate_set']} {row['candidate_key']} ({row['impact_count']})")
        print(f"{DECISIONS_TEMPLATE_FILENAME}: rows={len(decision_rows):,}")
        print(
            f"{WORKBENCH_FILENAME}: rows={len(decision_rows):,} "
            f"evidence={evidence['summaryRows']:,} "
            f"fast_lane={evidence['fastLaneRows']:,} "
            f"prefill_hints={evidence['prefillHintRows']:,} "
            f"approval_preview={approval_preview['decisionRows']:,}"
        )
        return

    args.output_dir.mkdir(parents=True, exist_ok=True)
    for packet in packets:
        write_csv(args.output_dir / packet["definition"]["filename"], packet["rows"], packet_fields())
    write_csv(args.output_dir / DECISIONS_TEMPLATE_FILENAME, decision_rows, decision_fields())
    write_csv(args.output_dir / INDEX_FILENAME, index_rows, index_fields())
    write_json(args.output_dir / READINESS_FILENAME, readiness)
    write_guide(args.output_dir / GUIDE_FILENAME, readiness, index_rows)
    write_workbench(args.output_dir / WORKBENCH_FILENAME, readiness, decision_rows, evidence, approval_preview)

    print(f"wrote {args.output_dir}")
    print(
        "readiness="
        f"queue={readiness['queue_rows']} "
        f"pending={readiness['pending_rows']} "
        f"approved={readiness['approved_rows']} "
        f"packets={readiness['packet_count']}"
    )
    for packet in packets:
        print(f"{packet['definition']['filename']}: rows={len(packet['rows']):,}")
    print(f"{DECISIONS_TEMPLATE_FILENAME}: rows={len(decision_rows):,}")
    print(
        f"{WORKBENCH_FILENAME}: rows={len(decision_rows):,} "
        f"evidence={evidence['summaryRows']:,} "
        f"fast_lane={evidence['fastLaneRows']:,} "
        f"prefill_hints={evidence['prefillHintRows']:,} "
        f"approval_preview={approval_preview['decisionRows']:,}"
    )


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


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"error": str(exc)}


def build_packets(pending_rows: list[dict]) -> list[dict]:
    packets = []
    for definition in PACKET_DEFS:
        rows = pending_rows
        if definition["sets"] is not None:
            rows = [row for row in rows if row["candidate_set"] in definition["sets"]]
        rows = sorted(rows, key=packet_sort_key)[: definition["limit"]]
        packets.append({"definition": definition, "rows": rows})
    return packets


def build_decision_template(pending_rows: list[dict]) -> list[dict]:
    rows = []
    for row in sorted(pending_rows, key=packet_sort_key):
        rows.append(
            {
                "review_id": row.get("review_id", ""),
                "review_status": row.get("review_status", "pending") or "pending",
                "decision": row.get("decision", ""),
                "approved_action": row.get("approved_action", ""),
                "canonical_value": row.get("canonical_value", ""),
                "target_industry_l1": row.get("target_industry_l1", ""),
                "target_industry_l2": row.get("target_industry_l2", ""),
                "review_notes": row.get("review_notes", ""),
                "reviewer": row.get("reviewer", ""),
                "reviewed_at": row.get("reviewed_at", ""),
                "review_priority": row.get("review_priority", ""),
                "packet_hint": packet_hint(row),
                "candidate_set": row.get("candidate_set", ""),
                "candidate_key": row.get("candidate_key", ""),
                "impact_count": row.get("impact_count", ""),
                "confidence": row.get("confidence", ""),
                "required_fields": row.get("required_fields", ""),
                "action_options": row.get("action_options", ""),
                "expected_p2_target": row.get("expected_p2_target", ""),
                "review_question": row.get("review_question", ""),
                "review_hint": row.get("review_hint", ""),
                "sample_topics": row.get("sample_topics", ""),
                "sample_paths": row.get("sample_paths", ""),
            }
        )
    return rows


def build_index(packets: list[dict], decision_rows: list[dict]) -> list[dict]:
    rows = []
    for order, packet in enumerate(packets, 1):
        definition = packet["definition"]
        packet_rows = packet["rows"]
        rows.append(
            {
                "priority": order,
                "packet_id": definition["packet_id"],
                "file": definition["filename"],
                "rows": len(packet_rows),
                "impact_count": sum(to_int(row.get("impact_count")) for row in packet_rows),
                "candidate_sets": summarize_counter(row.get("candidate_set") for row in packet_rows),
                "title": definition["title"],
                "description": definition["description"],
            }
        )
    extra_rows = [
        {
            "packet_id": "workbench",
            "file": WORKBENCH_FILENAME,
            "rows": len(decision_rows),
            "impact_count": sum(to_int(row.get("impact_count")) for row in decision_rows),
            "candidate_sets": "",
            "title": "本地审阅工作台",
            "description": "双击打开，在浏览器里浏览候选、填写决策并导出 CSV。",
        },
        {
            "packet_id": "decisions_template",
            "file": DECISIONS_TEMPLATE_FILENAME,
            "rows": len(decision_rows),
            "impact_count": sum(to_int(row.get("impact_count")) for row in decision_rows),
            "candidate_sets": summarize_counter(row.get("candidate_set") for row in decision_rows),
            "title": "决策填写模板",
            "description": "只保留审阅需要填写和判断的字段，可在表格软件中编辑。",
        },
        {
            "packet_id": "guide",
            "file": GUIDE_FILENAME,
            "rows": 1,
            "impact_count": "",
            "candidate_sets": "",
            "title": "审阅指南",
            "description": "说明字段含义、approved 行要求和 P2 交接方式。",
        },
        {
            "packet_id": "readiness",
            "file": READINESS_FILENAME,
            "rows": 1,
            "impact_count": "",
            "candidate_sets": "",
            "title": "审阅包状态",
            "description": "机器可读的 queue/pending/approved/packet 统计。",
        },
    ]
    for offset, row in enumerate(extra_rows, len(rows) + 1):
        row["priority"] = offset
        rows.append(row)
    return rows


def load_review_evidence() -> dict:
    summary_rows = read_csv(REVIEW_EVIDENCE_SUMMARY)
    sample_rows = read_csv(REVIEW_EVIDENCE_SAMPLES)
    prefill_rows = read_csv(REVIEW_PREFILL_HINTS)
    fast_lane_rows = read_csv(REVIEW_FAST_LANE)
    samples_by_id: dict[str, list[dict]] = {}
    for row in sample_rows:
        review_id = clean(row.get("review_id"))
        if not review_id:
            continue
        samples_by_id.setdefault(review_id, []).append(row)
    return {
        "available": bool(summary_rows or sample_rows or prefill_rows),
        "summaryRows": len(summary_rows),
        "sampleRows": len(sample_rows),
        "prefillHintRows": len(prefill_rows),
        "fastLaneRows": len(fast_lane_rows),
        "summaryById": {clean(row.get("review_id")): row for row in summary_rows if clean(row.get("review_id"))},
        "samplesById": samples_by_id,
        "prefillById": {clean(row.get("review_id")): row for row in prefill_rows if clean(row.get("review_id"))},
        "fastLaneById": {clean(row.get("review_id")): row for row in fast_lane_rows if clean(row.get("review_id"))},
    }


def load_fast_lane_approval_preview(workbench_dir: Path) -> dict:
    readiness = read_json(FAST_LANE_APPROVAL_READINESS)
    decision_rows = read_csv(FAST_LANE_APPROVAL_DECISIONS)
    risk_readiness = read_json(FAST_LANE_RISK_READINESS)
    risk_rows = read_csv(FAST_LANE_RISK_AUDIT)
    gated_readiness = read_json(FAST_LANE_RISK_GATED_READINESS)
    spot_readiness = read_json(FAST_LANE_LOW_RISK_SPOT_READINESS)
    apply_readiness = read_json(FAST_LANE_LOW_RISK_APPLY_READINESS)
    non_low_readiness = read_json(FAST_LANE_NON_LOW_READINESS)
    resolved_workbench_dir = workbench_dir.resolve()

    def href(output_relative: str) -> str:
        if not output_relative:
            return ""
        target = (OUTPUT_DIR / output_relative).resolve()
        return os.path.relpath(target, start=resolved_workbench_dir).replace(os.sep, "/")

    decision_fields = [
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
    ]
    decisions_by_id = {}
    for row in decision_rows:
        review_id = clean(row.get("review_id"))
        if not review_id:
            continue
        decisions_by_id[review_id] = {field: clean(row.get(field)) for field in decision_fields}
    risk_by_id = {}
    for row in risk_rows:
        review_id = clean(row.get("review_id"))
        if review_id:
            risk_by_id[review_id] = {
                "risk_level": clean(row.get("risk_level")),
                "risk_score": clean(row.get("risk_score")),
                "risk_flags": clean(row.get("risk_flags")),
                "review_recommendation": clean(row.get("review_recommendation")),
                "risk_rank": clean(row.get("risk_rank")),
            }

    return {
        "available": bool(readiness or decision_rows),
        "status": clean(readiness.get("status")),
        "ready": readiness.get("ready") is True,
        "reason": clean(readiness.get("reason")),
        "decisionRows": len(decision_rows),
        "readinessDecisionRows": int(readiness.get("decision_rows") or 0),
        "importReadyRows": int(readiness.get("import_ready_rows") or 0),
        "issueRows": int(readiness.get("validation_issue_rows") or 0),
        "p2ActionRows": int(readiness.get("p2_action_rows") or 0),
        "p2ActionsNeedingDetails": int(readiness.get("p2_actions_needing_details") or 0),
        "reviewHtmlHref": href(clean(readiness.get("review_html_file"))),
        "decisionsHref": href(clean(readiness.get("decisions_file"))),
        "importPlanHref": href(clean(readiness.get("import_plan_file"))),
        "importIssuesHref": href(clean(readiness.get("import_validation_issues_file"))),
        "p2ActionsHref": href(clean(readiness.get("p2_actions_file"))),
        "p2PlanHref": href(clean(readiness.get("p2_plan_file"))),
        "readinessHref": href(clean(readiness.get("readiness_file"))),
        "decisionsById": decisions_by_id,
        "riskAvailable": bool(risk_readiness or risk_rows),
        "riskStatus": clean(risk_readiness.get("status")),
        "riskHighRows": int(risk_readiness.get("high_risk_rows") or 0),
        "riskMediumRows": int(risk_readiness.get("medium_risk_rows") or 0),
        "riskLowRows": int(risk_readiness.get("low_risk_rows") or 0),
        "riskReviewFirstRows": int(risk_readiness.get("review_first_rows") or 0),
        "riskSpotCheckRows": int(risk_readiness.get("spot_check_rows") or 0),
        "riskHtmlHref": href(clean(risk_readiness.get("html_file"))),
        "riskAuditHref": href(clean(risk_readiness.get("audit_file"))),
        "riskReadinessHref": href(clean(risk_readiness.get("readiness_file"))),
        "riskById": risk_by_id,
        "gatedAvailable": bool(gated_readiness),
        "gatedStatus": clean(gated_readiness.get("status")),
        "gatedReady": gated_readiness.get("ready") is True,
        "gatedDecisionRows": int(gated_readiness.get("decision_rows") or 0),
        "gatedLowRiskRows": int(gated_readiness.get("low_risk_rows") or 0),
        "gatedMediumRiskRows": int(gated_readiness.get("medium_risk_rows") or 0),
        "gatedHighRiskRows": int(gated_readiness.get("high_risk_rows") or 0),
        "gatedLowImportStatus": clean(gated_readiness.get("low_import_status")),
        "gatedLowImportReadyRows": int(gated_readiness.get("low_import_ready_rows") or 0),
        "gatedLowImportIssueRows": int(gated_readiness.get("low_import_issue_rows") or 0),
        "gatedLowP2Status": clean(gated_readiness.get("low_p2_status")),
        "gatedLowP2ActionRows": int(gated_readiness.get("low_p2_action_rows") or 0),
        "gatedHtmlHref": href(clean(gated_readiness.get("html_file"))),
        "gatedLowDecisionsHref": href(clean(gated_readiness.get("low_decisions_file"))),
        "gatedMediumDecisionsHref": href(clean(gated_readiness.get("medium_decisions_file"))),
        "gatedHighDecisionsHref": href(clean(gated_readiness.get("high_decisions_file"))),
        "gatedGatePlanHref": href(clean(gated_readiness.get("gate_plan_file"))),
        "gatedLowImportPlanHref": href(clean(gated_readiness.get("low_import_plan_file"))),
        "gatedLowP2ActionsHref": href(clean(gated_readiness.get("low_p2_actions_file"))),
        "gatedLowP2PlanHref": href(clean(gated_readiness.get("low_p2_plan_file"))),
        "spotCheckAvailable": bool(spot_readiness),
        "spotCheckStatus": clean(spot_readiness.get("status")),
        "spotCheckReady": spot_readiness.get("ready") is True,
        "spotCheckLowRiskRows": int(spot_readiness.get("low_risk_rows") or 0),
        "spotCheckRows": int(spot_readiness.get("spot_check_rows") or 0),
        "spotCheckMissingSampleRows": int(spot_readiness.get("missing_sample_rows") or 0),
        "spotCheckBlockingRows": int(spot_readiness.get("blocking_issue_rows") or 0),
        "spotCheckHtmlHref": href(clean(spot_readiness.get("html_file"))),
        "spotCheckSampleHref": href(clean(spot_readiness.get("sample_file"))),
        "spotCheckAllHref": href(clean(spot_readiness.get("all_file"))),
        "spotCheckSummaryHref": href(clean(spot_readiness.get("summary_file"))),
        "applyPreflightAvailable": bool(apply_readiness),
        "applyPreflightStatus": clean(apply_readiness.get("status")),
        "applyPreflightReady": apply_readiness.get("ready") is True,
        "applyPreflightRequiresConfirmation": apply_readiness.get("requires_explicit_confirmation") is True,
        "applyPreflightApplied": apply_readiness.get("applied") is True,
        "applyPreflightDecisionRows": int(apply_readiness.get("decision_rows") or 0),
        "applyPreflightChangedRows": int(apply_readiness.get("changed_rows") or 0),
        "applyPreflightGuardOkRows": int(apply_readiness.get("guard_ok_rows") or 0),
        "applyPreflightGuardWarnRows": int(apply_readiness.get("guard_warn_rows") or 0),
        "applyPreflightGuardFailRows": int(apply_readiness.get("guard_fail_rows") or 0),
        "applyPreflightHtmlHref": href(clean(apply_readiness.get("html_file"))),
        "applyPreflightReadyRowsHref": href(clean(apply_readiness.get("ready_rows_file"))),
        "applyPreflightGuardrailsHref": href(clean(apply_readiness.get("guardrails_file"))),
        "applyPreflightImportPlanHref": href(clean(apply_readiness.get("import_plan_file"))),
        "applyPreflightReportHref": href(clean(apply_readiness.get("report_file"))),
        "nonLowAvailable": bool(non_low_readiness),
        "nonLowStatus": clean(non_low_readiness.get("status")),
        "nonLowReady": non_low_readiness.get("ready") is True,
        "nonLowRows": int(non_low_readiness.get("review_rows") or 0),
        "nonLowMediumRows": int(non_low_readiness.get("medium_rows") or 0),
        "nonLowHighRows": int(non_low_readiness.get("high_rows") or 0),
        "nonLowGuardFailRows": int(non_low_readiness.get("guard_fail_rows") or 0),
        "nonLowSampleMissingRows": int(non_low_readiness.get("sample_missing_rows") or 0),
        "nonLowHtmlHref": href(clean(non_low_readiness.get("html_file"))),
        "nonLowMediumHref": href(clean(non_low_readiness.get("medium_file"))),
        "nonLowHighHref": href(clean(non_low_readiness.get("high_file"))),
        "nonLowTemplateHref": href(clean(non_low_readiness.get("decisions_template_file"))),
        "nonLowGuardrailsHref": href(clean(non_low_readiness.get("guardrails_file"))),
    }


def build_readiness(
    output_dir: Path,
    queue_rows: list[dict],
    enriched_rows: list[dict],
    pending_rows: list[dict],
    packets: list[dict],
    decision_rows: list[dict],
    evidence: dict,
    approval_preview: dict,
) -> dict:
    statuses = Counter(row["effective_status"] for row in enriched_rows)
    sets = Counter(row.get("candidate_set", "") for row in enriched_rows)
    relative_output_dir = output_dir.relative_to(OUTPUT_DIR).as_posix()
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "queue_rows": len(queue_rows),
        "pending_rows": statuses.get("pending", 0),
        "approved_rows": statuses.get("approved", 0),
        "rejected_rows": statuses.get("rejected", 0),
        "needs_info_rows": statuses.get("needs_info", 0),
        "packet_count": len(packets),
        "packet_rows_total": sum(len(packet["rows"]) for packet in packets),
        "decision_template_rows": len(decision_rows),
        "workbench_evidence_available": bool(evidence.get("available")),
        "workbench_evidence_summary_rows": int(evidence.get("summaryRows") or 0),
        "workbench_evidence_sample_rows": int(evidence.get("sampleRows") or 0),
        "workbench_prefill_hint_rows": int(evidence.get("prefillHintRows") or 0),
        "workbench_fast_lane_rows": int(evidence.get("fastLaneRows") or 0),
        "workbench_approval_preview_available": bool(approval_preview.get("available")),
        "workbench_approval_preview_status": approval_preview.get("status", ""),
        "workbench_approval_preview_ready": bool(approval_preview.get("ready")),
        "workbench_approval_preview_decision_rows": int(approval_preview.get("decisionRows") or 0),
        "workbench_approval_preview_import_ready_rows": int(approval_preview.get("importReadyRows") or 0),
        "workbench_approval_preview_issue_rows": int(approval_preview.get("issueRows") or 0),
        "workbench_approval_preview_p2_action_rows": int(approval_preview.get("p2ActionRows") or 0),
        "workbench_approval_preview_risk_high_rows": int(approval_preview.get("riskHighRows") or 0),
        "workbench_approval_preview_risk_medium_rows": int(approval_preview.get("riskMediumRows") or 0),
        "workbench_approval_preview_risk_low_rows": int(approval_preview.get("riskLowRows") or 0),
        "workbench_approval_preview_risk_review_first_rows": int(approval_preview.get("riskReviewFirstRows") or 0),
        "workbench_approval_preview_gated_available": bool(approval_preview.get("gatedAvailable")),
        "workbench_approval_preview_gated_status": approval_preview.get("gatedStatus", ""),
        "workbench_approval_preview_gated_low_rows": int(approval_preview.get("gatedLowRiskRows") or 0),
        "workbench_approval_preview_gated_medium_rows": int(approval_preview.get("gatedMediumRiskRows") or 0),
        "workbench_approval_preview_gated_high_rows": int(approval_preview.get("gatedHighRiskRows") or 0),
        "workbench_approval_preview_gated_low_import_ready_rows": int(approval_preview.get("gatedLowImportReadyRows") or 0),
        "workbench_approval_preview_gated_low_p2_action_rows": int(approval_preview.get("gatedLowP2ActionRows") or 0),
        "workbench_approval_preview_spot_check_available": bool(approval_preview.get("spotCheckAvailable")),
        "workbench_approval_preview_spot_check_status": approval_preview.get("spotCheckStatus", ""),
        "workbench_approval_preview_spot_check_rows": int(approval_preview.get("spotCheckRows") or 0),
        "workbench_approval_preview_spot_check_low_rows": int(approval_preview.get("spotCheckLowRiskRows") or 0),
        "workbench_approval_preview_spot_check_blocking_rows": int(approval_preview.get("spotCheckBlockingRows") or 0),
        "workbench_approval_preview_apply_preflight_available": bool(approval_preview.get("applyPreflightAvailable")),
        "workbench_approval_preview_apply_preflight_status": approval_preview.get("applyPreflightStatus", ""),
        "workbench_approval_preview_apply_preflight_changed_rows": int(approval_preview.get("applyPreflightChangedRows") or 0),
        "workbench_approval_preview_apply_preflight_guard_fail_rows": int(approval_preview.get("applyPreflightGuardFailRows") or 0),
        "workbench_approval_preview_apply_preflight_requires_confirmation": bool(approval_preview.get("applyPreflightRequiresConfirmation")),
        "workbench_approval_preview_non_low_available": bool(approval_preview.get("nonLowAvailable")),
        "workbench_approval_preview_non_low_status": approval_preview.get("nonLowStatus", ""),
        "workbench_approval_preview_non_low_medium_rows": int(approval_preview.get("nonLowMediumRows") or 0),
        "workbench_approval_preview_non_low_high_rows": int(approval_preview.get("nonLowHighRows") or 0),
        "workbench_approval_preview_non_low_guard_fail_rows": int(approval_preview.get("nonLowGuardFailRows") or 0),
        "pending_impact_count": sum(to_int(row.get("impact_count")) for row in pending_rows),
        "candidate_sets": dict(sorted(sets.items())),
        "output_dir": relative_output_dir,
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "guide_file": f"{relative_output_dir}/{GUIDE_FILENAME}",
        "workbench_file": f"{relative_output_dir}/{WORKBENCH_FILENAME}",
        "decisions_template_file": f"{relative_output_dir}/{DECISIONS_TEMPLATE_FILENAME}",
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "packet_files": [
            f"{relative_output_dir}/{packet['definition']['filename']}" for packet in packets
        ],
        "review_queue_file": "rule_candidates/rule_candidate_review_queue.csv",
        "approved_file": "rule_candidates/approved_rule_candidates.csv",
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


def enrich_row(row: dict) -> dict:
    enriched = dict(row)
    candidate_set = clean(row.get("candidate_set"))
    enriched["effective_status"] = effective_status(row)
    enriched["review_priority"] = clean(row.get("source_priority")) or clean(row.get("priority"))
    enriched["review_question"] = review_question(candidate_set)
    enriched["required_fields"] = required_fields(candidate_set)
    enriched["action_options"] = action_options(candidate_set)
    enriched["expected_p2_target"] = expected_p2_target(candidate_set)
    enriched["review_hint"] = review_hint(candidate_set, row)
    return enriched


def review_question(candidate_set: str) -> str:
    questions = {
        "company_alias": "同一 ticker 的公司名是否应归一？若是，选择 canonical_value。",
        "ticker_without_company": "ticker 是否代表具体公司？若是填公司名；若不是标记为非公司 ticker。",
        "unclassified_keyword": "该关键词是否可稳定映射到行业/公司规则？",
        "short_title": "短标题是否来自 parser/fallback 问题？能否用文件名或 ticker 修复？",
        "company_noise": "company 字段是否被标题片段污染？应清洗还是保留为真实公司名？",
        "date_out_of_year": "日期越界来自解析误判、历史日期，还是源目录年份错放？",
    }
    return questions.get(candidate_set, "确认该候选是否应进入 P2 规则修正。")


def required_fields(candidate_set: str) -> str:
    fields = {
        "company_alias": "review_status=approved; approved_action=alias_canonical; canonical_value",
        "ticker_without_company": "review_status=approved; approved_action=ticker_company_alias 或 non_company_ticker; canonical_value",
        "unclassified_keyword": "review_status=approved; approved_action=industry_keyword 或 known_company; target_industry_l1/target_industry_l2 或 canonical_value",
        "short_title": "review_status=approved; approved_action=title_parser_fix 或 ticker_company_alias",
        "company_noise": "review_status=approved; approved_action=company_noise_prefix 或 alias_canonical",
        "date_out_of_year": "review_status=approved; approved_action=date_parser_fix 或 source_folder_audit",
    }
    return fields.get(candidate_set, "review_status=approved; approved_action; review_notes")


def action_options(candidate_set: str) -> str:
    options = {
        "company_alias": "alias_canonical | ticker_company_alias | reject",
        "ticker_without_company": "ticker_company_alias | non_company_ticker | reject",
        "unclassified_keyword": "industry_keyword | known_company | ticker_industry | reject",
        "short_title": "title_parser_fix | filename_fallback | ticker_company_alias | reject",
        "company_noise": "company_noise_prefix | normalize_company_name | alias_canonical | reject",
        "date_out_of_year": "date_parser_fix | source_folder_audit | reject",
    }
    return options.get(candidate_set, "approve | needs_info | reject")


def expected_p2_target(candidate_set: str) -> str:
    targets = {
        "company_alias": "config.py::COMPANY_ALIAS_CANONICAL / TICKER_COMPANY_ALIASES",
        "ticker_without_company": "config.py::KNOWN_COMPANIES / TICKER_COMPANY_ALIASES / NON_COMPANY_TICKERS",
        "unclassified_keyword": "config.py::INDUSTRY_KEYWORDS / TICKER_INDUSTRY / KNOWN_COMPANIES",
        "short_title": "classify_reports.py::parse_report_filename / title fallback",
        "company_noise": "classify_reports.py::normalize_company_name",
        "date_out_of_year": "classify_reports.py::date parser",
    }
    return targets.get(candidate_set, "config.py / classify_reports.py")


def review_hint(candidate_set: str, row: dict) -> str:
    impact = to_int(row.get("impact_count"))
    confidence = clean(row.get("confidence"))
    if candidate_set in {"company_alias", "ticker_without_company"} and impact >= 5:
        return f"{confidence} confidence；优先确认 canonical_value，通常可直接提升公司视图质量。"
    if candidate_set == "unclassified_keyword":
        return "不要只因高频就批准；先确认关键词不会误伤跨行业标题。"
    if candidate_set in {"short_title", "company_noise", "date_out_of_year"}:
        return "优先看 sample_paths；确认是解析规则问题还是个别文件问题。"
    return "先看 sample_topics 和 sample_paths，再决定 approve / needs_info / reject。"


def packet_hint(row: dict) -> str:
    candidate_set = clean(row.get("candidate_set"))
    priority = to_int(row.get("review_priority"))
    hints = []
    if priority and priority <= 50:
        hints.append("top50")
    if candidate_set in {"company_alias", "ticker_without_company"}:
        hints.append("quick_wins")
    if candidate_set in {"short_title", "company_noise", "date_out_of_year"}:
        hints.append("parser_fixes")
    if candidate_set == "unclassified_keyword":
        hints.append("unclassified")
    return " | ".join(hints)


def effective_status(row: dict) -> str:
    status = normalize_status(row.get("review_status"))
    decision = normalize_status(row.get("decision"))
    if status == "approved" or decision == "approved":
        return "approved"
    if status in {"pending", "rejected", "needs_info"}:
        return status
    if decision in {"pending", "rejected", "needs_info"}:
        return decision
    return status or decision or "pending"


def normalize_status(value: object) -> str:
    text = clean(value).lower().replace("-", "_").replace(" ", "_")
    if text in {"", "pending", "todo"}:
        return "pending"
    if text in {"approve", "approved"}:
        return "approved"
    if text in {"reject", "rejected"}:
        return "rejected"
    if text in {"needs_info", "need_info", "needs_more_info", "more_info"}:
        return "needs_info"
    return text


def packet_sort_key(row: dict) -> tuple:
    return (
        to_int(row.get("review_priority")) or 999_999,
        -to_int(row.get("impact_count")),
        clean(row.get("candidate_set")),
        clean(row.get("candidate_key")),
    )


def write_guide(path: Path, readiness: dict, index_rows: list[dict]) -> None:
    lines = [
        "# 规则候选人工审阅包",
        "",
        f"- 生成时间: {readiness['generated_at']}",
        f"- 审阅队列: {readiness['queue_rows']:,} 行",
        f"- pending: {readiness['pending_rows']:,}",
        f"- approved: {readiness['approved_rows']:,}",
        f"- packet rows: {readiness['packet_rows_total']:,}",
        "",
        "## 使用方式",
        "",
        "1. 从 `review_packet_top50.csv` 开始审。",
        "2. 对每条候选，在源队列 `rule_candidate_review_queue.csv` 里填写 `review_status`、`approved_action`、`canonical_value`、行业字段和 notes。",
        "3. 重新运行 `python3 build_rule_candidates.py`，它会保留已填写审阅字段并刷新 `approved_rule_candidates.csv`。",
        "4. 再运行 `python3 plan_p2_rule_updates.py`，检查 P2 readiness。",
        "5. 也可以打开 `review_workbench.html`，在浏览器里填写草稿并导出 decisions CSV。",
        "6. 导出后先运行 `python3 import_review_decisions.py --decisions <exported.csv> --write-plan`，确认 plan 无问题后再考虑 `--apply`。",
        "",
        "## 文件",
        "",
        "| 文件 | 行数 | 说明 |",
        "|---|---:|---|",
    ]
    for row in index_rows:
        lines.append(f"| {row['file']} | {row['rows']} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_workbench(path: Path, readiness: dict, rows: list[dict], evidence: dict, approval_preview: dict) -> None:
    row_json = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    readiness_json = json.dumps(readiness, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    evidence_json = json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    approval_preview_json = json.dumps(approval_preview, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = (
        WORKBENCH_TEMPLATE.replace("__REVIEW_ROWS__", row_json)
        .replace("__READINESS__", readiness_json)
        .replace("__REVIEW_EVIDENCE__", evidence_json)
        .replace("__APPROVAL_PREVIEW__", approval_preview_json)
    )
    path.write_text(html, encoding="utf-8")


def packet_fields() -> list[str]:
    return [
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
        "effective_status",
        "review_priority",
        "candidate_set",
        "candidate_key",
        "impact_count",
        "confidence",
        "review_question",
        "required_fields",
        "action_options",
        "expected_p2_target",
        "review_hint",
        "review_target",
        "suggested_action",
        "years",
        "brokers",
        "industries",
        "sample_topics",
        "sample_paths",
        "source_file",
    ]


def decision_fields() -> list[str]:
    return [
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
        "review_priority",
        "packet_hint",
        "candidate_set",
        "candidate_key",
        "impact_count",
        "confidence",
        "required_fields",
        "action_options",
        "expected_p2_target",
        "review_question",
        "review_hint",
        "sample_topics",
        "sample_paths",
    ]


def index_fields() -> list[str]:
    return [
        "priority",
        "packet_id",
        "file",
        "rows",
        "impact_count",
        "candidate_sets",
        "title",
        "description",
    ]


def summarize_counter(values) -> str:
    counter = Counter(value for value in values if value)
    return " | ".join(f"{value}({count})" for value, count in counter.most_common())


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


WORKBENCH_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>规则候选审阅工作台</title>
  <style>
    :root {
      --ink: #17201d;
      --muted: #64716c;
      --faint: #8a9692;
      --line: #dce3df;
      --paper: #f7f8f5;
      --panel: #ffffff;
      --accent: #0f766e;
      --accent-2: #155e75;
      --warn: #a16207;
      --danger: #be123c;
      --shadow: 0 14px 40px rgba(24, 38, 34, 0.08);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      color: var(--ink);
      background: var(--paper);
      font-family: "Avenir Next", "Helvetica Neue", Helvetica, sans-serif;
      letter-spacing: 0;
    }
    .app {
      min-height: 100vh;
      display: grid;
      grid-template-columns: 360px minmax(0, 1fr);
    }
    aside {
      border-right: 1px solid var(--line);
      background: #fbfcfa;
      padding: 18px;
      position: sticky;
      top: 0;
      height: 100vh;
      overflow: auto;
    }
    main {
      padding: 18px;
      min-width: 0;
    }
    h1 {
      margin: 0;
      font-size: 22px;
      line-height: 1.15;
    }
    .sub {
      margin-top: 7px;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
    }
    .stats {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px;
      margin: 16px 0;
    }
    .stat, .panel {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel);
      box-shadow: var(--shadow);
    }
    .stat {
      padding: 11px;
      min-width: 0;
    }
    .stat span {
      display: block;
      color: var(--muted);
      font-size: 11px;
      font-weight: 760;
    }
    .stat strong {
      display: block;
      margin-top: 6px;
      font-size: 21px;
      line-height: 1;
      font-variant-numeric: tabular-nums;
    }
    label {
      display: block;
      color: var(--muted);
      font-size: 11px;
      font-weight: 760;
      margin: 12px 0 5px;
    }
    input, select, textarea {
      width: 100%;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      color: var(--ink);
      font: inherit;
      font-size: 13px;
      padding: 9px 10px;
      outline: none;
    }
    textarea {
      min-height: 82px;
      resize: vertical;
      line-height: 1.45;
    }
    input:focus, select:focus, textarea:focus {
      border-color: rgba(15, 118, 110, 0.55);
      box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.10);
    }
    .actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 14px;
    }
    button, a.button {
      appearance: none;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      color: var(--ink);
      min-height: 34px;
      padding: 7px 10px;
      font-size: 12px;
      font-weight: 780;
      cursor: pointer;
      text-decoration: none;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
    }
    button.primary {
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }
    .export-panel {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fff;
      padding: 10px;
      margin-top: 10px;
    }
    .export-panel strong {
      display: block;
      font-size: 12px;
      line-height: 1.35;
    }
    .export-panel span {
      display: block;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
      margin-top: 4px;
    }
    .export-panel.ok { border-color: rgba(15, 118, 110, 0.35); }
    .export-panel.warn { border-color: rgba(161, 98, 7, 0.45); }
    .export-panel.fail { border-color: rgba(190, 18, 60, 0.45); }
    .layout {
      display: grid;
      grid-template-columns: minmax(320px, 0.92fr) minmax(420px, 1.08fr);
      gap: 14px;
      align-items: start;
    }
    .panel-header {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      border-bottom: 1px solid var(--line);
      padding: 12px 14px;
    }
    .panel-header h2 {
      margin: 0;
      font-size: 15px;
      line-height: 1.2;
    }
    .panel-header span {
      color: var(--faint);
      font-size: 12px;
      font-variant-numeric: tabular-nums;
    }
    .list {
      max-height: calc(100vh - 122px);
      overflow: auto;
    }
    .row {
      border-bottom: 1px solid var(--line);
      padding: 11px 14px;
      cursor: pointer;
      background: #fff;
    }
    .row:hover, .row.active {
      background: rgba(15, 118, 110, 0.06);
    }
    .row-title {
      display: flex;
      justify-content: space-between;
      gap: 10px;
      font-weight: 780;
      line-height: 1.3;
    }
    .row-title span {
      color: var(--accent-2);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }
    .meta {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
      margin-top: 5px;
      overflow-wrap: anywhere;
    }
    .detail {
      padding: 14px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
    }
    .wide { grid-column: 1 / -1; }
    .badge {
      display: inline-flex;
      align-items: center;
      min-height: 23px;
      border: 1px solid rgba(15, 118, 110, 0.28);
      border-radius: 999px;
      background: rgba(15, 118, 110, 0.07);
      color: var(--accent);
      padding: 2px 8px;
      font-size: 11px;
      font-weight: 850;
      margin-right: 5px;
      margin-top: 5px;
    }
    .badge.warn {
      color: var(--warn);
      border-color: rgba(161, 98, 7, 0.28);
      background: rgba(161, 98, 7, 0.08);
    }
    .badge.high {
      color: var(--danger);
      border-color: rgba(190, 18, 60, 0.28);
      background: rgba(190, 18, 60, 0.08);
    }
    .badge.medium {
      color: var(--warn);
      border-color: rgba(161, 98, 7, 0.28);
      background: rgba(161, 98, 7, 0.08);
    }
    .badge.low {
      color: var(--accent);
      border-color: rgba(15, 118, 110, 0.28);
      background: rgba(15, 118, 110, 0.07);
    }
    .readonly {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fbfcfa;
      padding: 10px;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.5;
      overflow-wrap: anywhere;
    }
    .evidence-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-top: 14px;
      padding-top: 12px;
      border-top: 1px solid var(--line);
    }
    .evidence-head strong {
      font-size: 13px;
    }
    .evidence-head span {
      color: var(--faint);
      font-size: 12px;
      font-variant-numeric: tabular-nums;
    }
    .evidence-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
      margin-top: 8px;
    }
    .sample-list {
      display: grid;
      gap: 7px;
      margin-top: 8px;
    }
    .sample-item {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fbfcfa;
      padding: 9px;
      min-width: 0;
    }
    .sample-item strong {
      color: var(--accent-2);
      font-size: 11px;
      font-variant-numeric: tabular-nums;
    }
    .sample-item div {
      margin-top: 4px;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .compact-actions {
      margin-top: 8px;
    }
    .empty {
      color: var(--muted);
      padding: 24px;
      text-align: center;
    }
    @media (max-width: 980px) {
      .app { display: block; }
      aside {
        position: static;
        height: auto;
        border-right: 0;
        border-bottom: 1px solid var(--line);
      }
      .layout { grid-template-columns: 1fr; }
      .list { max-height: none; }
    }
    @media (max-width: 560px) {
      main, aside { padding: 12px; }
      .grid, .stats, .evidence-grid { grid-template-columns: 1fr; }
      .panel-header { align-items: flex-start; flex-direction: column; }
    }
  </style>
</head>
<body>
  <div class="app">
    <aside>
      <h1>规则候选审阅工作台</h1>
      <div class="sub" id="generatedAt"></div>
      <div class="stats">
        <div class="stat"><span>待审</span><strong id="pendingCount">0</strong></div>
        <div class="stat"><span>本地草稿</span><strong id="draftCount">0</strong></div>
        <div class="stat"><span>Fast lane</span><strong id="fastLaneCount">0</strong></div>
        <div class="stat"><span>证据提示</span><strong id="hintCount">0</strong></div>
        <div class="stat"><span>approved 草稿</span><strong id="approvedDraftCount">0</strong></div>
        <div class="stat"><span>当前结果</span><strong id="visibleCount">0</strong></div>
      </div>
      <label for="searchBox">搜索</label>
      <input id="searchBox" type="search" placeholder="review_id / ticker / keyword / notes">
      <label for="packetFilter">批次</label>
      <select id="packetFilter">
        <option value="">全部</option>
        <option value="top50">top50</option>
        <option value="quick_wins">quick_wins</option>
        <option value="parser_fixes">parser_fixes</option>
        <option value="unclassified">unclassified</option>
      </select>
      <label for="setFilter">候选类型</label>
      <select id="setFilter"></select>
      <label for="draftFilter">草稿状态</label>
      <select id="draftFilter">
        <option value="">全部</option>
        <option value="edited">已填写</option>
        <option value="approved">approved</option>
        <option value="needs_info">needs_info</option>
        <option value="rejected">rejected</option>
        <option value="fast_lane">fast lane</option>
        <option value="approval_preview">批准预览</option>
        <option value="hinted">有提示</option>
        <option value="blank">未填写</option>
      </select>
      <div class="actions">
        <button class="primary" id="exportChangedButton">导出已修改</button>
        <button id="exportAllButton">导出全部</button>
        <button id="approveVisibleFastLaneButton">批准当前 Fast lane</button>
        <a class="button" href="review_decisions_template.csv" download>模板</a>
        <a class="button" href="review_guide.md" target="_blank" rel="noreferrer">指南</a>
        <a class="button" href="../review_evidence/review_evidence_summary.csv" download>证据</a>
        <a class="button" href="../review_evidence/review_prefill_hints.csv" download>提示</a>
        <a class="button" href="../review_evidence/review_fast_lane.csv" download>Fast lane</a>
        <button id="clearButton">清空草稿</button>
      </div>
      <div class="export-panel ok" id="approvalPreviewStatus">
        <strong>批准预览</strong>
        <span>正在加载 fast lane approval preview。</span>
      </div>
      <div class="export-panel ok" id="exportStatus">
        <strong>导出预检</strong>
        <span>暂无本地修改。</span>
      </div>
    </aside>
    <main>
      <section class="layout">
        <div class="panel">
          <div class="panel-header">
            <h2>候选列表</h2>
            <span id="listScope"></span>
          </div>
          <div class="list" id="candidateList"></div>
        </div>
        <div class="panel">
          <div class="panel-header">
            <h2 id="detailTitle">审阅详情</h2>
            <span id="detailScope"></span>
          </div>
          <div class="detail" id="detailPane"></div>
        </div>
      </section>
    </main>
  </div>
  <script>
    const ROWS = __REVIEW_ROWS__;
    const READINESS = __READINESS__;
    const EVIDENCE = __REVIEW_EVIDENCE__;
    const APPROVAL_PREVIEW = __APPROVAL_PREVIEW__;
    const STORAGE_KEY = "research-review-workbench-v1";
    const EXPORT_FIELDS = [
      "review_id", "review_status", "decision", "approved_action", "canonical_value",
      "target_industry_l1", "target_industry_l2", "review_notes", "reviewer", "reviewed_at",
      "review_priority", "packet_hint", "candidate_set", "candidate_key", "impact_count",
      "confidence", "required_fields", "action_options", "expected_p2_target",
      "review_question", "review_hint", "sample_topics", "sample_paths"
    ];
    const REVIEW_EDIT_FIELDS = [
      "review_status", "decision", "approved_action", "canonical_value",
      "target_industry_l1", "target_industry_l2", "review_notes", "reviewer", "reviewed_at"
    ];
    const VALID_STATUSES = new Set(["pending", "approved", "needs_info", "rejected"]);
    const REQUIRED_FOR_APPROVAL = {
      company_alias: ["approved_action", "canonical_value"],
      ticker_without_company: ["approved_action", "canonical_value"],
      unclassified_keyword: ["approved_action"],
      short_title: ["approved_action"],
      company_noise: ["approved_action"],
      date_out_of_year: ["approved_action"]
    };
    const state = { query: "", packet: "", set: "", draft: "", selected: "" };
    const $ = (id) => document.getElementById(id);
    let drafts = loadDrafts();

    function esc(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      })[char]);
    }
    function fmt(value) {
      return Number(value || 0).toLocaleString("en-US");
    }
    function loadDrafts() {
      try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}"); }
      catch { return {}; }
    }
    function saveDrafts() {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(drafts));
      renderStats();
    }
    function draftFor(row) {
      return drafts[row.review_id] || {};
    }
    function mergedRow(row) {
      return { ...row, ...draftFor(row) };
    }
    function cleanReviewValue(value) {
      return String(value ?? "").trim();
    }
    function normalizeStatus(value) {
      const text = cleanReviewValue(value).toLowerCase().replace(/[- ]/g, "_");
      if (!text || text === "todo") return "pending";
      if (text === "approve") return "approved";
      if (text === "reject") return "rejected";
      if (["need_info", "needs_more_info", "more_info"].includes(text)) return "needs_info";
      return text;
    }
    function hasEdited(row) {
      const merged = mergedRow(row);
      return REVIEW_EDIT_FIELDS.some((field) => cleanReviewValue(merged[field]) !== cleanReviewValue(row[field]));
    }
    function sanitizeDraft(row, draft) {
      const next = {};
      for (const field of REVIEW_EDIT_FIELDS) {
        if (Object.prototype.hasOwnProperty.call(draft, field)) {
          const value = draft[field] ?? "";
          if (cleanReviewValue(value) !== cleanReviewValue(row[field])) next[field] = value;
        }
      }
      return next;
    }
    function evidenceFor(row) {
      return (EVIDENCE.summaryById || {})[row.review_id] || {};
    }
    function prefillFor(row) {
      return (EVIDENCE.prefillById || {})[row.review_id] || {};
    }
    function fastLaneFor(row) {
      return (EVIDENCE.fastLaneById || {})[row.review_id] || {};
    }
    function approvalDecisionFor(row) {
      return (APPROVAL_PREVIEW.decisionsById || {})[row.review_id] || {};
    }
    function approvalRiskFor(row) {
      return (APPROVAL_PREVIEW.riskById || {})[row.review_id] || {};
    }
    function samplesFor(row) {
      return (EVIDENCE.samplesById || {})[row.review_id] || [];
    }
    function hasPrefill(row) {
      const hint = prefillFor(row);
      return Boolean(hint.approved_action || hint.canonical_value || hint.review_notes);
    }
    function isFastLane(row) {
      return Boolean(fastLaneFor(row).review_id);
    }
    function isApprovalPreview(row) {
      return Boolean(approvalDecisionFor(row).review_id);
    }
    function approvableFastLaneRows() {
      return filteredRows().filter((row) => isFastLane(row) && hasPrefill(row));
    }
    function approvalPreviewRows() {
      return filteredRows().filter(isApprovalPreview);
    }
    function lowRiskApprovalPreviewRows() {
      return approvalPreviewRows().filter((row) => approvalRiskFor(row).risk_level === "low");
    }
    function evidenceText(row) {
      const evidence = evidenceFor(row);
      const hint = prefillFor(row);
      const samples = samplesFor(row);
      return [
        evidence.suggested_approved_action, evidence.suggested_canonical_value,
        evidence.suggestion_basis, evidence.risk_flags, evidence.aliases,
        evidence.primary_alias, evidence.companies, evidence.tickers,
        evidence.industries, hint.approved_action, hint.canonical_value,
        samples.map((sample) => `${sample.topic || ""} ${sample.filename || ""}`).join(" ")
      ].join(" ");
    }
    function candidateSets() {
      return [...new Set(ROWS.map((row) => row.candidate_set).filter(Boolean))].sort();
    }
    function filteredRows() {
      const query = state.query.toLowerCase();
      return ROWS.filter((row) => {
        const merged = mergedRow(row);
        const risk = approvalRiskFor(row);
        const haystack = [
          row.review_id, row.candidate_set, row.candidate_key, row.sample_topics,
          row.review_question, row.review_hint, merged.review_notes, merged.canonical_value,
          merged.approved_action, risk.risk_level, risk.risk_flags, risk.review_recommendation,
          evidenceText(row)
        ].join(" ").toLowerCase();
        if (query && !haystack.includes(query)) return false;
        if (state.packet && !String(row.packet_hint || "").includes(state.packet)) return false;
        if (state.set && row.candidate_set !== state.set) return false;
        if (state.draft === "edited" && !hasEdited(row)) return false;
        if (state.draft === "blank" && hasEdited(row)) return false;
        if (state.draft === "hinted" && !hasPrefill(row)) return false;
        if (state.draft === "fast_lane" && !isFastLane(row)) return false;
        if (state.draft === "approval_preview" && !isApprovalPreview(row)) return false;
        if (["approved", "needs_info", "rejected"].includes(state.draft)) {
          if ((merged.review_status || "") !== state.draft) return false;
        }
        return true;
      });
    }
    function selectRow(reviewId) {
      state.selected = reviewId;
      render();
    }
    function renderStats() {
      const draftRows = ROWS.filter(hasEdited);
      $("pendingCount").textContent = fmt(ROWS.length);
      $("draftCount").textContent = fmt(draftRows.length);
      $("fastLaneCount").textContent = fmt(ROWS.filter(isFastLane).length);
      $("hintCount").textContent = fmt(ROWS.filter(hasPrefill).length);
      $("approvedDraftCount").textContent = fmt(draftRows.filter((row) => draftFor(row).review_status === "approved").length);
      $("visibleCount").textContent = fmt(filteredRows().length);
      const approveButton = $("approveVisibleFastLaneButton");
      if (approveButton) {
        const approveCount = approvableFastLaneRows().length;
        approveButton.textContent = `批准当前 Fast lane (${fmt(approveCount)})`;
        approveButton.disabled = approveCount === 0;
      }
      renderApprovalPreviewStatus();
      renderExportStatus(validateExportRows(ROWS.filter(hasEdited)), "changed");
    }
    function renderList(rows) {
      $("listScope").textContent = `${fmt(rows.length)} / ${fmt(ROWS.length)}`;
      if (!rows.length) {
        $("candidateList").innerHTML = `<div class="empty">没有匹配候选</div>`;
        return;
      }
      $("candidateList").innerHTML = rows.map((row) => {
        const draft = draftFor(row);
        const active = row.review_id === state.selected ? " active" : "";
        const status = draft.review_status || row.review_status || "pending";
        const evidence = evidenceFor(row);
        const hint = hasPrefill(row) ? " · hint" : "";
        const fastLane = isFastLane(row) ? " · fast lane" : "";
        const preview = isApprovalPreview(row) ? " · approval preview" : "";
        const approvalRisk = approvalRiskFor(row);
        const riskText = approvalRisk.risk_level ? ` · risk ${approvalRisk.risk_level}` : "";
        const riskFlags = evidence.risk_flags ? ` · ${evidence.risk_flags}` : "";
        return `
          <div class="row${active}" data-review-id="${esc(row.review_id)}">
            <div class="row-title">
              <strong>${esc(row.candidate_key || row.review_id)}</strong>
              <span>${fmt(row.impact_count)}</span>
            </div>
            <div class="meta">${esc(row.review_id)} · ${esc(row.candidate_set)} · ${esc(status)}${esc(fastLane)}${esc(preview)}${esc(riskText)}${esc(hint)}${esc(riskFlags)}</div>
            <div class="meta">${esc(row.review_question || "")}</div>
          </div>
        `;
      }).join("");
      document.querySelectorAll("[data-review-id]").forEach((node) => {
        node.addEventListener("click", () => selectRow(node.dataset.reviewId));
      });
    }
    function renderDetail(row) {
      if (!row) {
        $("detailTitle").textContent = "审阅详情";
        $("detailScope").textContent = "";
        $("detailPane").innerHTML = `<div class="empty">选择左侧候选</div>`;
        return;
      }
      const merged = mergedRow(row);
      const approvalRisk = approvalRiskFor(row);
      $("detailTitle").textContent = row.candidate_key || row.review_id;
      $("detailScope").textContent = `${row.review_id} · impact ${fmt(row.impact_count)}`;
      $("detailPane").innerHTML = `
        <div>
          <span class="badge">${esc(row.candidate_set)}</span>
          <span class="badge">${esc(row.confidence || "confidence")}</span>
          <span class="badge warn">${esc(row.packet_hint || "packet")}</span>
          ${isFastLane(row) ? `<span class="badge">fast lane</span>` : ""}
          ${isApprovalPreview(row) ? `<span class="badge ok">approval preview</span>` : ""}
          ${approvalRisk.risk_level ? `<span class="badge ${esc(approvalRisk.risk_level)}">risk ${esc(approvalRisk.risk_level)} · ${esc(approvalRisk.risk_score || "")}</span>` : ""}
        </div>
        <div class="grid">
          ${fieldSelect("review_status", merged.review_status || "pending", ["pending", "approved", "needs_info", "rejected"])}
          ${fieldInput("approved_action", merged.approved_action || "", row.action_options || "")}
          ${fieldInput("canonical_value", merged.canonical_value || "", "")}
          ${fieldInput("target_industry_l1", merged.target_industry_l1 || "", "")}
          ${fieldInput("target_industry_l2", merged.target_industry_l2 || "", "")}
          ${fieldInput("reviewer", merged.reviewer || "", "")}
          ${fieldInput("reviewed_at", merged.reviewed_at || "", "YYYY-MM-DD")}
          ${fieldInput("decision", merged.decision || "", "")}
          <div class="wide">
            <label for="review_notes">review_notes</label>
            <textarea id="review_notes" data-field="review_notes">${esc(merged.review_notes || "")}</textarea>
          </div>
        </div>
        ${renderEvidenceBlock(row)}
        <label>required_fields</label>
        <div class="readonly">${esc(row.required_fields || "")}</div>
        <label>review_question</label>
        <div class="readonly">${esc(row.review_question || "")}</div>
        <label>review_hint</label>
        <div class="readonly">${esc(row.review_hint || "")}</div>
        ${approvalRisk.risk_level ? `<label>approval_risk</label><div class="readonly">${esc(approvalRisk.review_recommendation || "")} · ${esc(approvalRisk.risk_flags || "")}</div>` : ""}
        <label>sample_topics</label>
        <div class="readonly">${esc(row.sample_topics || "")}</div>
        <label>sample_paths</label>
        <div class="readonly">${esc(row.sample_paths || "")}</div>
      `;
      document.querySelectorAll("[data-field]").forEach((node) => {
        node.addEventListener("input", () => updateDraft(row.review_id, node.dataset.field, node.value));
        node.addEventListener("change", () => updateDraft(row.review_id, node.dataset.field, node.value));
      });
      document.querySelectorAll("[data-apply-prefill]").forEach((node) => {
        node.addEventListener("click", () => applyPrefill(node.dataset.applyPrefill));
      });
      document.querySelectorAll("[data-apply-fast-lane-approved]").forEach((node) => {
        node.addEventListener("click", () => applyPrefill(node.dataset.applyFastLaneApproved, true));
      });
      document.querySelectorAll("[data-apply-approval-preview]").forEach((node) => {
        node.addEventListener("click", () => applyApprovalPreview(node.dataset.applyApprovalPreview));
      });
    }
    function renderEvidenceBlock(row) {
      const evidence = evidenceFor(row);
      const hint = prefillFor(row);
      const fastLane = fastLaneFor(row);
      const approval = approvalDecisionFor(row);
      const samples = samplesFor(row).slice(0, 8);
      const hasEvidence = Object.keys(evidence).length || Object.keys(hint).length || samples.length;
      if (!hasEvidence) return "";
      const flags = String(evidence.risk_flags || "").split(" | ").filter(Boolean);
      const hintButton = hasPrefill(row)
        ? `<button type="button" data-apply-prefill="${esc(row.review_id)}">应用提示到草稿</button>`
        : "";
      const approveButton = hasPrefill(row) && isFastLane(row)
        ? `<button type="button" class="primary" data-apply-fast-lane-approved="${esc(row.review_id)}">应用并标记 approved</button>`
        : "";
      const approvalButton = approval.review_id
        ? `<button type="button" class="primary" data-apply-approval-preview="${esc(row.review_id)}">装载批准预览</button>`
        : "";
      const sampleHtml = samples.length ? `
        <label>evidence_samples</label>
        <div class="sample-list">
          ${samples.map((sample) => `
            <div class="sample-item">
              <strong>#${esc(sample.sample_rank || "")} ${sample.source_exists === "1" ? "source ok" : "source missing"}</strong>
              <div>${esc(sample.topic || "")}</div>
              <div>${esc(sample.filename || sample.path || "")}</div>
            </div>
          `).join("")}
        </div>
      ` : "";
      return `
        <div class="evidence-head">
          <strong>证据提示</strong>
          <span>${fmt(evidence.evidence_count || samples.length)} samples · ${hasPrefill(row) ? "has prefill" : "no prefill"}${fastLane.fast_lane_rank ? ` · fast lane #${esc(fastLane.fast_lane_rank)}` : ""}</span>
        </div>
        <div class="evidence-grid">
          <div>
            <label>suggested_action</label>
            <div class="readonly">${esc(evidence.suggested_approved_action || hint.approved_action || "")}</div>
          </div>
          <div>
            <label>canonical_hint</label>
            <div class="readonly">${esc(evidence.suggested_canonical_value || hint.canonical_value || "")}</div>
          </div>
          <div>
            <label>risk_flags</label>
            <div class="readonly">${flags.length ? flags.map((flag) => `<span class="badge warn">${esc(flag)}</span>`).join("") : "none"}</div>
          </div>
          <div class="wide">
            <label>basis / aliases</label>
            <div class="readonly">${esc([evidence.suggestion_basis, evidence.aliases || evidence.companies || "", evidence.industries || ""].filter(Boolean).join(" · "))}</div>
          </div>
        </div>
        ${hintButton || approveButton || approvalButton ? `<div class="actions compact-actions">${hintButton}${approveButton}${approvalButton}</div>` : ""}
        ${sampleHtml}
      `;
    }
    function prefillDraft(row, markApproved = false) {
      const hint = prefillFor(row);
      if (!Object.keys(hint).length) return null;
      const draft = { ...(drafts[row.review_id] || {}) };
      const next = { ...draft };
      for (const field of ["approved_action", "canonical_value", "target_industry_l1", "target_industry_l2", "decision", "reviewer", "reviewed_at"]) {
        if (hint[field] && !next[field]) next[field] = hint[field];
      }
      next.review_status = markApproved ? "approved" : (next.review_status || "pending");
      if (hint.review_notes && !next.review_notes) next.review_notes = hint.review_notes;
      if (markApproved && !String(next.review_notes || "").includes("fast lane")) {
        next.review_notes = [next.review_notes, "fast lane approved draft; verify samples before export"].filter(Boolean).join("; ");
      }
      return next;
    }
    function approvalPreviewDraft(row) {
      const decision = approvalDecisionFor(row);
      if (!decision.review_id) return null;
      const next = { ...(drafts[row.review_id] || {}) };
      for (const field of REVIEW_EDIT_FIELDS) {
        if (field === "review_status" || decision[field]) next[field] = decision[field] || "";
      }
      return next;
    }
    function applyPrefill(reviewId, markApproved = false) {
      const row = ROWS.find((item) => item.review_id === reviewId);
      if (!row) return;
      const next = prefillDraft(row, markApproved);
      if (!next) return;
      setDraft(row, next);
      saveDrafts();
      render();
    }
    function applyApprovalPreview(reviewId) {
      const row = ROWS.find((item) => item.review_id === reviewId);
      if (!row) return;
      const next = approvalPreviewDraft(row);
      if (!next) return;
      setDraft(row, next);
      saveDrafts();
      render();
    }
    function loadVisibleApprovalPreview() {
      const rows = approvalPreviewRows();
      if (!rows.length) {
        alert("当前筛选结果中没有 approval preview 行。");
        return;
      }
      for (const row of rows) {
        const next = approvalPreviewDraft(row);
        if (next) setDraft(row, next);
      }
      saveDrafts();
      render();
    }
    function loadLowRiskApprovalPreview() {
      const rows = lowRiskApprovalPreviewRows();
      if (!rows.length) {
        alert("当前筛选结果中没有 low risk approval preview 行。");
        return;
      }
      for (const row of rows) {
        const next = approvalPreviewDraft(row);
        if (next) setDraft(row, next);
      }
      saveDrafts();
      render();
    }
    function approveVisibleFastLane() {
      const rows = approvableFastLaneRows();
      if (!rows.length) {
        alert("当前筛选结果中没有可批准的 fast lane 行。");
        return;
      }
      for (const row of rows) {
        const next = prefillDraft(row, true);
        if (next) setDraft(row, next);
      }
      saveDrafts();
      render();
    }
    function renderApprovalPreviewStatus() {
      const node = $("approvalPreviewStatus");
      if (!node) return;
      if (!APPROVAL_PREVIEW.available) {
        node.className = "export-panel warn";
        node.innerHTML = `
          <strong>批准预览：缺失</strong>
          <span>先运行 build_fast_lane_approval_preview.py 生成 fast lane approval preview。</span>
        `;
        return;
      }
      const visibleRows = approvalPreviewRows();
      const lowRiskRows = lowRiskApprovalPreviewRows();
      const ready = APPROVAL_PREVIEW.ready
        && APPROVAL_PREVIEW.issueRows === 0
        && APPROVAL_PREVIEW.decisionRows === APPROVAL_PREVIEW.importReadyRows
        && APPROVAL_PREVIEW.decisionRows === APPROVAL_PREVIEW.p2ActionRows
        && APPROVAL_PREVIEW.p2ActionsNeedingDetails === 0;
      node.className = `export-panel ${ready ? "ok" : "warn"}`;
      const links = [
        APPROVAL_PREVIEW.reviewHtmlHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.reviewHtmlHref)}" target="_blank" rel="noreferrer">预览页</a>` : "",
        APPROVAL_PREVIEW.decisionsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.decisionsHref)}" download>decisions</a>` : "",
        APPROVAL_PREVIEW.importPlanHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.importPlanHref)}" download>import_plan</a>` : "",
        APPROVAL_PREVIEW.p2ActionsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.p2ActionsHref)}" download>p2_actions</a>` : "",
        APPROVAL_PREVIEW.p2PlanHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.p2PlanHref)}" target="_blank" rel="noreferrer">p2_plan</a>` : "",
        APPROVAL_PREVIEW.riskHtmlHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.riskHtmlHref)}" target="_blank" rel="noreferrer">risk_audit</a>` : "",
        APPROVAL_PREVIEW.riskAuditHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.riskAuditHref)}" download>risk_csv</a>` : "",
        APPROVAL_PREVIEW.gatedHtmlHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedHtmlHref)}" target="_blank" rel="noreferrer">risk_gated</a>` : "",
        APPROVAL_PREVIEW.gatedLowDecisionsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedLowDecisionsHref)}" download>low_risk_decisions</a>` : "",
        APPROVAL_PREVIEW.gatedMediumDecisionsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedMediumDecisionsHref)}" download>medium_spot_check</a>` : "",
        APPROVAL_PREVIEW.gatedHighDecisionsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedHighDecisionsHref)}" download>high_review_first</a>` : "",
        APPROVAL_PREVIEW.gatedGatePlanHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedGatePlanHref)}" download>risk_gate_plan</a>` : "",
        APPROVAL_PREVIEW.gatedLowImportPlanHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedLowImportPlanHref)}" download>low_import_plan</a>` : "",
        APPROVAL_PREVIEW.gatedLowP2ActionsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedLowP2ActionsHref)}" download>low_p2_actions</a>` : "",
        APPROVAL_PREVIEW.gatedLowP2PlanHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.gatedLowP2PlanHref)}" target="_blank" rel="noreferrer">low_p2_plan</a>` : "",
        APPROVAL_PREVIEW.spotCheckHtmlHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.spotCheckHtmlHref)}" target="_blank" rel="noreferrer">low_spot_check</a>` : "",
        APPROVAL_PREVIEW.spotCheckSampleHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.spotCheckSampleHref)}" download>low_spot_sample</a>` : "",
        APPROVAL_PREVIEW.spotCheckAllHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.spotCheckAllHref)}" download>low_spot_all</a>` : "",
        APPROVAL_PREVIEW.spotCheckSummaryHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.spotCheckSummaryHref)}" download>low_spot_summary</a>` : "",
        APPROVAL_PREVIEW.applyPreflightHtmlHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.applyPreflightHtmlHref)}" target="_blank" rel="noreferrer">low_apply_preflight</a>` : "",
        APPROVAL_PREVIEW.applyPreflightReadyRowsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.applyPreflightReadyRowsHref)}" download>low_apply_ready_rows</a>` : "",
        APPROVAL_PREVIEW.applyPreflightGuardrailsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.applyPreflightGuardrailsHref)}" download>low_apply_guardrails</a>` : "",
        APPROVAL_PREVIEW.applyPreflightImportPlanHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.applyPreflightImportPlanHref)}" download>low_apply_merge_plan</a>` : "",
        APPROVAL_PREVIEW.applyPreflightReportHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.applyPreflightReportHref)}" target="_blank" rel="noreferrer">low_apply_report</a>` : "",
        APPROVAL_PREVIEW.nonLowHtmlHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.nonLowHtmlHref)}" target="_blank" rel="noreferrer">non_low_review</a>` : "",
        APPROVAL_PREVIEW.nonLowMediumHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.nonLowMediumHref)}" download>medium_review</a>` : "",
        APPROVAL_PREVIEW.nonLowHighHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.nonLowHighHref)}" download>high_review</a>` : "",
        APPROVAL_PREVIEW.nonLowTemplateHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.nonLowTemplateHref)}" download>non_low_template</a>` : "",
        APPROVAL_PREVIEW.nonLowGuardrailsHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.nonLowGuardrailsHref)}" download>non_low_guardrails</a>` : "",
        APPROVAL_PREVIEW.readinessHref ? `<a class="button" href="${esc(APPROVAL_PREVIEW.readinessHref)}" target="_blank" rel="noreferrer">json</a>` : ""
      ].filter(Boolean).join("");
      node.innerHTML = `
        <strong>批准预览：${esc(APPROVAL_PREVIEW.status || "unknown")} · decisions ${fmt(APPROVAL_PREVIEW.decisionRows)} · import ready ${fmt(APPROVAL_PREVIEW.importReadyRows)} · issues ${fmt(APPROVAL_PREVIEW.issueRows)} · P2 actions ${fmt(APPROVAL_PREVIEW.p2ActionRows)}</strong>
        <span>${esc(APPROVAL_PREVIEW.reason || "只装载到本地草稿；导出 CSV 后仍需 import dry-run / apply。")}</span>
        ${APPROVAL_PREVIEW.riskAvailable ? `<span>risk audit ${esc(APPROVAL_PREVIEW.riskStatus || "unknown")} · high ${fmt(APPROVAL_PREVIEW.riskHighRows)} · medium ${fmt(APPROVAL_PREVIEW.riskMediumRows)} · low ${fmt(APPROVAL_PREVIEW.riskLowRows)} · review first ${fmt(APPROVAL_PREVIEW.riskReviewFirstRows)}</span>` : ""}
        ${APPROVAL_PREVIEW.gatedAvailable ? `<span>risk gated ${esc(APPROVAL_PREVIEW.gatedStatus || "unknown")} · low ${fmt(APPROVAL_PREVIEW.gatedLowRiskRows)} · medium ${fmt(APPROVAL_PREVIEW.gatedMediumRiskRows)} · high ${fmt(APPROVAL_PREVIEW.gatedHighRiskRows)} · low import ${fmt(APPROVAL_PREVIEW.gatedLowImportReadyRows)}/${fmt(APPROVAL_PREVIEW.gatedLowImportIssueRows)} · low P2 ${fmt(APPROVAL_PREVIEW.gatedLowP2ActionRows)}</span>` : ""}
        ${APPROVAL_PREVIEW.spotCheckAvailable ? `<span>low risk spot check ${esc(APPROVAL_PREVIEW.spotCheckStatus || "unknown")} · sample ${fmt(APPROVAL_PREVIEW.spotCheckRows)} / ${fmt(APPROVAL_PREVIEW.spotCheckLowRiskRows)} · missing samples ${fmt(APPROVAL_PREVIEW.spotCheckMissingSampleRows)} · blocking ${fmt(APPROVAL_PREVIEW.spotCheckBlockingRows)}</span>` : ""}
        ${APPROVAL_PREVIEW.applyPreflightAvailable ? `<span>low risk apply preflight ${esc(APPROVAL_PREVIEW.applyPreflightStatus || "unknown")} · changed ${fmt(APPROVAL_PREVIEW.applyPreflightChangedRows)} / ${fmt(APPROVAL_PREVIEW.applyPreflightDecisionRows)} · guard fail ${fmt(APPROVAL_PREVIEW.applyPreflightGuardFailRows)} · requires confirmation ${APPROVAL_PREVIEW.applyPreflightRequiresConfirmation ? "yes" : "no"}</span>` : ""}
        ${APPROVAL_PREVIEW.nonLowAvailable ? `<span>non-low review ${esc(APPROVAL_PREVIEW.nonLowStatus || "unknown")} · medium ${fmt(APPROVAL_PREVIEW.nonLowMediumRows)} · high ${fmt(APPROVAL_PREVIEW.nonLowHighRows)} · guard fail ${fmt(APPROVAL_PREVIEW.nonLowGuardFailRows)} · sample missing ${fmt(APPROVAL_PREVIEW.nonLowSampleMissingRows)}</span>` : ""}
        <div class="actions compact-actions">
          <button class="primary" id="loadLowRiskApprovalPreviewButton" ${lowRiskRows.length ? "" : "disabled"}>装载低风险预览 (${fmt(lowRiskRows.length)})</button>
          <button id="loadApprovalPreviewButton" ${visibleRows.length ? "" : "disabled"}>装载当前批准预览 (${fmt(visibleRows.length)})</button>
          <button id="focusApprovalPreviewButton">筛选批准预览</button>
          ${links}
        </div>
      `;
      $("loadApprovalPreviewButton")?.addEventListener("click", loadVisibleApprovalPreview);
      $("loadLowRiskApprovalPreviewButton")?.addEventListener("click", loadLowRiskApprovalPreview);
      $("focusApprovalPreviewButton")?.addEventListener("click", () => {
        state.draft = "approval_preview";
        $("draftFilter").value = "approval_preview";
        render();
      });
    }
    function fieldInput(field, value, placeholder) {
      return `
        <div>
          <label for="${field}">${field}</label>
          <input id="${field}" data-field="${field}" value="${esc(value)}" placeholder="${esc(placeholder)}">
        </div>
      `;
    }
    function fieldSelect(field, value, options) {
      return `
        <div>
          <label for="${field}">${field}</label>
          <select id="${field}" data-field="${field}">
            ${options.map((option) => `<option value="${esc(option)}" ${option === value ? "selected" : ""}>${esc(option)}</option>`).join("")}
          </select>
        </div>
      `;
    }
    function updateDraft(reviewId, field, value) {
      const row = ROWS.find((item) => item.review_id === reviewId);
      if (!row) return;
      setDraft(row, { ...(drafts[reviewId] || {}), [field]: value });
      saveDrafts();
    }
    function setDraft(row, draft) {
      const next = sanitizeDraft(row, draft);
      if (Object.keys(next).length) drafts[row.review_id] = next;
      else delete drafts[row.review_id];
    }
    function csvCell(value) {
      const text = String(value ?? "");
      return /[",\\n\\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
    }
    function dedupeRows(rows) {
      const seen = new Set();
      const duplicateIds = [];
      const deduped = [];
      for (const row of rows) {
        const reviewId = cleanReviewValue(row.review_id);
        if (!reviewId) continue;
        if (seen.has(reviewId)) {
          duplicateIds.push(reviewId);
          continue;
        }
        seen.add(reviewId);
        deduped.push(row);
      }
      return { rows: deduped, duplicateIds: [...new Set(duplicateIds)] };
    }
    function validateExportRows(rawRows) {
      const deduped = dedupeRows(rawRows.map(mergedRow));
      const hardIssues = [];
      const warnings = [];
      for (const row of deduped.rows) {
        const status = normalizeStatus(row.review_status);
        if (!VALID_STATUSES.has(status)) {
          hardIssues.push(`${row.review_id}: invalid status ${status || "(blank)"}`);
          continue;
        }
        if (status === "approved") {
          const required = REQUIRED_FOR_APPROVAL[row.candidate_set] || ["approved_action"];
          const missing = required.filter((field) => !cleanReviewValue(row[field]));
          if (row.candidate_set === "unclassified_keyword" && !cleanReviewValue(row.target_industry_l1) && !cleanReviewValue(row.canonical_value)) {
            missing.push("target_industry_l1_or_canonical_value");
          }
          if (missing.length) hardIssues.push(`${row.review_id}: missing ${missing.join(" / ")}`);
        }
        if ((status === "needs_info" || status === "rejected") && !cleanReviewValue(row.review_notes)) {
          warnings.push(`${row.review_id}: notes recommended`);
        }
      }
      return {
        rows: deduped.rows,
        requestedRows: rawRows.length,
        duplicateIds: deduped.duplicateIds,
        hardIssues,
        warnings,
        approvedRows: deduped.rows.filter((row) => normalizeStatus(row.review_status) === "approved").length
      };
    }
    function renderExportStatus(check, mode) {
      const node = $("exportStatus");
      if (!node) return;
      const status = check.hardIssues.length ? "fail" : (check.warnings.length || check.duplicateIds.length ? "warn" : "ok");
      node.className = `export-panel ${status}`;
      const modeText = mode === "all" ? "全部行" : "已修改行";
      const duplicateText = check.duplicateIds.length ? ` · 自动去重 ${fmt(check.duplicateIds.length)}` : "";
      const issueText = check.hardIssues.length ? ` · 阻塞 ${fmt(check.hardIssues.length)}` : "";
      const warnText = check.warnings.length ? ` · 提醒 ${fmt(check.warnings.length)}` : "";
      const sampleIssue = check.hardIssues[0] || check.warnings[0] || "";
      node.innerHTML = `
        <strong>导出预检：${esc(modeText)} ${fmt(check.rows.length)} 行 · approved ${fmt(check.approvedRows)}${duplicateText}${issueText}${warnText}</strong>
        <span>${sampleIssue ? esc(sampleIssue) : "默认只导出本地已修改行；导出时会按 review_id 自动去重。"}</span>
      `;
    }
    function exportCsv(mode) {
      const rawRows = mode === "all" ? ROWS : ROWS.filter(hasEdited);
      const check = validateExportRows(rawRows);
      renderExportStatus(check, mode);
      if (!check.rows.length) {
        alert(mode === "all" ? "没有可导出的行。" : "没有本地已修改行。");
        return;
      }
      if (check.hardIssues.length) {
        alert(`导出前预检未通过：\\n${check.hardIssues.slice(0, 6).join("\\n")}`);
        return;
      }
      if (check.warnings.length && !confirm(`有 ${check.warnings.length} 条提醒，是否继续导出？`)) return;
      const lines = [EXPORT_FIELDS.map(csvCell).join(",")];
      for (const merged of check.rows) {
        lines.push(EXPORT_FIELDS.map((field) => csvCell(merged[field] || "")).join(","));
      }
      const blob = new Blob(["\\ufeff" + lines.join("\\n")], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `review_decisions_${mode}_${Date.now()}.csv`;
      link.click();
      URL.revokeObjectURL(url);
    }
    function render() {
      const rows = filteredRows();
      if (!state.selected || !rows.some((row) => row.review_id === state.selected)) {
        state.selected = rows[0]?.review_id || "";
      }
      renderStats();
      renderList(rows);
      renderDetail(ROWS.find((row) => row.review_id === state.selected));
    }
    function init() {
      $("generatedAt").textContent = `生成时间 ${READINESS.generated_at || ""} · ${fmt(READINESS.queue_rows)} 条队列 · evidence ${fmt(EVIDENCE.summaryRows || 0)} / fast lane ${fmt(EVIDENCE.fastLaneRows || 0)} / hints ${fmt(EVIDENCE.prefillHintRows || 0)}`;
      $("setFilter").innerHTML = `<option value="">全部</option>` + candidateSets().map((set) => `<option value="${esc(set)}">${esc(set)}</option>`).join("");
      $("searchBox").addEventListener("input", (event) => { state.query = event.target.value.trim(); render(); });
      $("packetFilter").addEventListener("change", (event) => { state.packet = event.target.value; render(); });
      $("setFilter").addEventListener("change", (event) => { state.set = event.target.value; render(); });
      $("draftFilter").addEventListener("change", (event) => { state.draft = event.target.value; render(); });
      $("exportChangedButton").addEventListener("click", () => exportCsv("changed"));
      $("exportAllButton").addEventListener("click", () => exportCsv("all"));
      $("approveVisibleFastLaneButton").addEventListener("click", approveVisibleFastLane);
      $("clearButton").addEventListener("click", () => {
        if (!confirm("清空本地浏览器草稿？")) return;
        drafts = {};
        saveDrafts();
        render();
      });
      render();
    }
    init();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
