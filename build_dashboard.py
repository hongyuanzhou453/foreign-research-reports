#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a self-contained static dashboard for the research report library.

The dashboard reads generated JSONL metadata from output/, enriches it with
read-only RAG database status when available, checks source PDF existence, and
writes a single HTML file that can be opened directly in a browser.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from lib.generation import current_generation_id
from lib.io_utils import load_meta_jsonl, read_csv_rows, write_csv
from lib.paths import BASE_DIR, OUTPUT_DIR

OUTPUT_HTML = OUTPUT_DIR / "research_dashboard.html"
DIAGNOSTICS_DIR = OUTPUT_DIR / "diagnostics"
HEALTH_JSON_PATH = OUTPUT_DIR / "health" / "library_health.json"
ARTIFACT_MANIFEST_PATH = OUTPUT_DIR / "manifest" / "artifact_manifest.json"
STATIC_VIEW_READINESS_PATH = OUTPUT_DIR / "static_view_validation" / "static_view_validation_readiness.json"
NEXT_ACTIONS_READINESS_PATH = OUTPUT_DIR / "next_actions" / "next_actions_readiness.json"
CONFIRMATION_IMPACT_READINESS_PATH = OUTPUT_DIR / "confirmation_impact" / "confirmation_impact_readiness.json"
REDLINE_ACTIONS_READINESS_PATH = OUTPUT_DIR / "redline_actions" / "redline_actions_readiness.json"
PROJECT_STATUS_READINESS_PATH = OUTPUT_DIR / "project_status" / "project_status_readiness.json"
MANUAL_REVIEW_READINESS_PATH = OUTPUT_DIR / "manual_review_worklist" / "manual_review_readiness.json"
CATALOGUE_AUDIT_READINESS_PATH = OUTPUT_DIR / "catalogue_audit" / "catalogue_audit_readiness.json"
CATALOGUE_SYNC_PREFLIGHT_READINESS_PATH = OUTPUT_DIR / "catalogue_sync_preflight" / "catalogue_sync_preflight_readiness.json"
RAG_SYNC_READINESS_PATH = OUTPUT_DIR / "rag_sync_plan" / "sync_metadata_readiness.json"
RAG_TEXT_COVERAGE_READINESS_PATH = OUTPUT_DIR / "rag_text_coverage" / "rag_text_coverage_readiness.json"
RAG_EXTRACT_PLAN_READINESS_PATH = OUTPUT_DIR / "rag_extract_plan" / "rag_extract_plan_readiness.json"
RAG_EXTRACT_PREFLIGHT_READINESS_PATH = OUTPUT_DIR / "rag_extract_preflight" / "rag_extract_preflight_readiness.json"
RAG_EXECUTION_READINESS_PATH = OUTPUT_DIR / "rag_execution_packet" / "rag_execution_packet_readiness.json"
RULE_CANDIDATES_DIR = OUTPUT_DIR / "rule_candidates"
REVIEW_PACKETS_DIR = OUTPUT_DIR / "review_packets"
REVIEW_PACKET_READINESS_PATH = REVIEW_PACKETS_DIR / "review_packet_readiness.json"
REVIEW_EVIDENCE_DIR = OUTPUT_DIR / "review_evidence"
REVIEW_EVIDENCE_READINESS_PATH = REVIEW_EVIDENCE_DIR / "review_evidence_readiness.json"
REVIEW_IMPORT_DIR = OUTPUT_DIR / "review_decision_import"
REVIEW_IMPORT_READINESS_PATH = REVIEW_IMPORT_DIR / "import_readiness.json"
P2_RULE_PLAN_DIR = OUTPUT_DIR / "p2_rule_plan"
P2_READINESS_PATH = P2_RULE_PLAN_DIR / "p2_readiness.json"
P2_FAST_LANE_PREVIEW_DIR = OUTPUT_DIR / "p2_fast_lane_preview"
P2_FAST_LANE_READINESS_PATH = P2_FAST_LANE_PREVIEW_DIR / "p2_readiness.json"
FAST_LANE_APPROVAL_PREVIEW_DIR = OUTPUT_DIR / "fast_lane_approval_preview"
FAST_LANE_APPROVAL_READINESS_PATH = FAST_LANE_APPROVAL_PREVIEW_DIR / "fast_lane_approval_readiness.json"
FAST_LANE_RISK_DIR = OUTPUT_DIR / "fast_lane_risk_audit"
FAST_LANE_RISK_READINESS_PATH = FAST_LANE_RISK_DIR / "fast_lane_risk_audit_readiness.json"
FAST_LANE_RISK_GATED_DIR = OUTPUT_DIR / "fast_lane_risk_gated_preview"
FAST_LANE_RISK_GATED_READINESS_PATH = FAST_LANE_RISK_GATED_DIR / "risk_gated_readiness.json"
FAST_LANE_LOW_RISK_SPOT_DIR = OUTPUT_DIR / "fast_lane_low_risk_spot_check"
FAST_LANE_LOW_RISK_SPOT_READINESS_PATH = FAST_LANE_LOW_RISK_SPOT_DIR / "low_risk_spot_check_readiness.json"
FAST_LANE_LOW_RISK_APPLY_DIR = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight"
FAST_LANE_LOW_RISK_APPLY_READINESS_PATH = FAST_LANE_LOW_RISK_APPLY_DIR / "low_risk_apply_preflight_readiness.json"
FAST_LANE_NON_LOW_DIR = OUTPUT_DIR / "fast_lane_non_low_review"
FAST_LANE_NON_LOW_READINESS_PATH = FAST_LANE_NON_LOW_DIR / "non_low_review_readiness.json"
P2_FORMALIZE_READINESS_PATH = OUTPUT_DIR / "p2_formalize" / "formalize_readiness.json"
RAG_DB_PATH = BASE_DIR / "rag_data" / "reports.db"
YEARS = ("2025", "2026")
SUMMARY_PREVIEW_CHARS = 360

DIAGNOSTIC_DEFS = {
    "unclassified": {
        "label": "未分类",
        "filename": "unclassified.csv",
        "description": "industry_l1 为其他或空，优先补行业关键词/公司映射。",
    },
    "short_title": {
        "label": "短标题/弱标题",
        "filename": "short_title.csv",
        "description": "Unknown Title、Slide 1、极短标题或纯 ticker 标题。",
    },
    "company_noise": {
        "label": "公司名疑似噪声",
        "filename": "company_noise.csv",
        "description": "公司字段像标题片段，会污染公司目录和 ticker 聚合。",
    },
    "ticker_without_company": {
        "label": "有 ticker 无公司名",
        "filename": "ticker_without_company.csv",
        "description": "可补 KNOWN_COMPANIES 或 ticker 映射。",
    },
    "date_out_of_year": {
        "label": "日期越界",
        "filename": "date_out_of_year.csv",
        "description": "文件所在年份和解析日期年份不一致。",
    },
    "ticker_alias": {
        "label": "同 ticker 多别名",
        "filename": "ticker_alias_records.csv",
        "aggregate_filename": "ticker_aliases.csv",
        "description": "同一 ticker 下公司名不统一，影响公司视图和目录命名。",
    },
}

REPORT_DIAGNOSTIC_FIELDS = [
    "issue",
    "year",
    "date",
    "month",
    "broker",
    "broker_raw",
    "industry_l1",
    "industry_l2",
    "company",
    "ticker",
    "rating",
    "action",
    "topic",
    "filename",
    "path",
    "source_exists",
    "in_rag",
    "has_text",
    "has_summary",
    "page_count",
    "text_length",
    "chunk_count",
    "summary",
]


def clean_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def compact_text(value: object, limit: int = SUMMARY_PREVIEW_CHARS) -> str:
    text = re.sub(r"\s+", " ", clean_text(value))
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def load_rag_status() -> tuple[dict[str, dict], dict]:
    """Read existing RAG status without creating or migrating the database."""
    if not RAG_DB_PATH.exists():
        return {}, {
            "available": False,
            "path": str(RAG_DB_PATH),
            "reports": 0,
            "withText": 0,
            "withSummary": 0,
            "chunks": 0,
        }

    uri = f"file:{RAG_DB_PATH}?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT
                id, filepath, page_count, text_length, has_summary, summary,
                is_image_pdf, processed_at, summary_at
            FROM reports
            """
        ).fetchall()
        chunk_counts = {
            row["report_id"]: row["chunk_count"]
            for row in conn.execute(
                "SELECT report_id, count(*) AS chunk_count FROM chunks GROUP BY report_id"
            ).fetchall()
        }
        stats = conn.execute(
            """
            SELECT
                count(*) AS reports,
                sum(CASE WHEN text_length > 0 THEN 1 ELSE 0 END) AS with_text,
                sum(CASE WHEN has_summary = 1 THEN 1 ELSE 0 END) AS with_summary
            FROM reports
            """
        ).fetchone()
        chunks = conn.execute("SELECT count(*) AS chunks FROM chunks").fetchone()["chunks"]

    by_path: dict[str, dict] = {}
    for row in rows:
        report_id = row["filepath"]
        by_path[report_id] = {
            "inRag": True,
            "pageCount": int(row["page_count"] or 0),
            "textLength": int(row["text_length"] or 0),
            "hasText": int(row["text_length"] or 0) > 0,
            "hasSummary": bool(row["has_summary"]),
            "summary": compact_text(row["summary"]),
            "isImagePdf": bool(row["is_image_pdf"]),
            "processedAt": clean_text(row["processed_at"]),
            "summaryAt": clean_text(row["summary_at"]),
            "chunkCount": int(chunk_counts.get(row["id"], 0)),
        }

    return by_path, {
        "available": True,
        "path": str(RAG_DB_PATH),
        "reports": int(stats["reports"] or 0),
        "withText": int(stats["with_text"] or 0),
        "withSummary": int(stats["with_summary"] or 0),
        "chunks": int(chunks or 0),
    }


def is_short_title(topic: str) -> bool:
    text = topic.strip()
    if not text:
        return True
    lowered = text.lower()
    if lowered in {"unknown title", "slide 1", "model update", "unspun"}:
        return True
    if len(text) <= 4:
        return True
    return bool(re.fullmatch(r"[A-Z0-9._-]{1,8}", text))


def is_suspicious_company(company: str) -> bool:
    if not company:
        return False
    if len(company) > 34:
        return True
    if company.startswith(("—", "-", "~")):
        return True
    if re.match(r"^[A-Z]{1,8}_", company):
        return True
    noisy_terms = (
        "：",
        "；",
        "，",
        "、",
        "及",
        "与",
        "和",
        "但",
        "维持",
        "目标价",
        "上调",
        "下调",
        "更新",
        "首次覆盖",
        "行业",
        "板块",
        "主题",
        "会议",
        "财报",
        "数据",
        "要点",
    )
    if any(term in company for term in noisy_terms):
        return True
    return bool(re.search(r"\s(is|are|and|or|with|from|for)\s", company, re.I))


def annotate_ticker_aliases(reports: list[dict]) -> dict[str, dict]:
    """Mark reports whose exact ticker appears with multiple company aliases."""
    by_ticker: dict[str, Counter] = defaultdict(Counter)
    for report in reports:
        ticker = report.get("ticker", "")
        company = report.get("company", "")
        if ticker and company:
            by_ticker[ticker][company] += 1

    alias_groups: dict[str, dict] = {}
    for ticker, aliases in by_ticker.items():
        if len(aliases) < 2:
            continue
        alias_groups[ticker] = {
            "ticker": ticker,
            "aliases": aliases,
            "aliasNames": [name for name, _ in aliases.most_common()],
            "reportCount": sum(aliases.values()),
            "aliasCount": len(aliases),
            "primaryAlias": aliases.most_common(1)[0][0],
        }

    for report in reports:
        group = alias_groups.get(report.get("ticker", ""))
        if not group:
            report["tickerAliasCount"] = 0
            report["tickerAliases"] = ""
            continue
        if "ticker_alias" not in report["issues"]:
            report["issues"].append("ticker_alias")
        report["tickerAliasCount"] = group["aliasCount"]
        report["tickerAliases"] = " / ".join(group["aliasNames"])

    return alias_groups


def load_reports() -> tuple[list[dict], dict]:
    reports: list[dict] = []
    rag_by_path, rag_meta = load_rag_status()
    next_id = 1
    for year in YEARS:
        jsonl_path = OUTPUT_DIR / f"{year}_report_meta.jsonl"
        if not jsonl_path.exists():
            raise FileNotFoundError(f"Missing metadata file: {jsonl_path}")

        for raw in load_meta_jsonl(jsonl_path):
            date = clean_text(raw.get("date"))
            l1 = clean_text(raw.get("industry_l1")) or "其他"
            l2 = clean_text(raw.get("industry_l2")) or "综合"
            company = clean_text(raw.get("company_name"))
            ticker = clean_text(raw.get("stock_code"))
            topic = clean_text(raw.get("topic"))
            filepath = clean_text(raw.get("filepath"))
            filename = clean_text(raw.get("filename"))
            source_exists = bool(filepath) and Path(filepath).exists()
            rag = rag_by_path.get(filepath, {})
            issues: list[str] = []

            if l1 == "其他":
                issues.append("unclassified")
            if not date:
                issues.append("missing_date")
            elif not date.startswith(year):
                issues.append("date_out_of_year")
            if is_short_title(topic):
                issues.append("short_title")
            if is_suspicious_company(company):
                issues.append("company_noise")
            if ticker and not company:
                issues.append("ticker_without_company")
            if not source_exists:
                issues.append("missing_file")

            reports.append(
                {
                    "id": next_id,
                    "year": year,
                    "date": date,
                    "month": date[:7] if len(date) >= 7 else "未知",
                    "broker": clean_text(raw.get("broker")) or "未知券商",
                    "brokerRaw": clean_text(raw.get("broker_raw")),
                    "l1": l1,
                    "l2": l2,
                    "company": company,
                    "ticker": ticker,
                    "rating": clean_text(raw.get("rating")),
                    "action": clean_text(raw.get("rating_action")),
                    "topic": topic,
                    "filename": filename,
                    "path": filepath,
                    "sourceExists": source_exists,
                    "isIndustry": bool(raw.get("is_industry_report")),
                    "inRag": bool(rag.get("inRag", False)),
                    "hasText": bool(rag.get("hasText", False)),
                    "hasSummary": bool(rag.get("hasSummary", False)),
                    "summary": clean_text(rag.get("summary")),
                    "pageCount": int(rag.get("pageCount", 0)),
                    "textLength": int(rag.get("textLength", 0)),
                    "chunkCount": int(rag.get("chunkCount", 0)),
                    "isImagePdf": bool(rag.get("isImagePdf", False)),
                    "processedAt": clean_text(rag.get("processedAt")),
                    "summaryAt": clean_text(rag.get("summaryAt")),
                    "tickerAliasCount": 0,
                    "tickerAliases": "",
                    "issues": issues,
                }
            )
            next_id += 1

    annotate_ticker_aliases(reports)
    return reports, rag_meta


def load_health_status() -> dict:
    """Load the latest read-only health report for dashboard display."""
    relative_path = HEALTH_JSON_PATH.relative_to(OUTPUT_DIR).as_posix()
    if not HEALTH_JSON_PATH.exists():
        return {
            "available": False,
            "path": relative_path,
            "checks": [],
            "ok": 0,
            "warn": 0,
            "fail": 0,
            "error": "",
        }

    try:
        payload = json.loads(HEALTH_JSON_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": relative_path,
            "checks": [],
            "ok": 0,
            "warn": 0,
            "fail": 0,
            "error": str(exc),
        }

    checks = payload.get("checks") or []
    payload["available"] = True
    payload["path"] = relative_path
    payload["checkRows"] = int(payload.get("check_rows") or len(checks))
    payload["ok"] = int(payload.get("ok_rows") or sum(1 for check in checks if check.get("status") == "ok"))
    payload["warn"] = int(payload.get("warn_rows") or sum(1 for check in checks if check.get("status") == "warn"))
    payload["fail"] = int(payload.get("fail_rows") or sum(1 for check in checks if check.get("status") == "fail"))
    return payload


def load_artifact_manifest() -> dict:
    relative_path = ARTIFACT_MANIFEST_PATH.relative_to(OUTPUT_DIR).as_posix()
    if not ARTIFACT_MANIFEST_PATH.exists():
        return {
            "available": False,
            "path": relative_path,
            "artifactCount": 0,
            "existingCount": 0,
            "missingCount": 0,
            "manifestCsv": "",
            "manifestMd": "",
        }
    try:
        payload = json.loads(ARTIFACT_MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": relative_path,
            "error": str(exc),
            "artifactCount": 0,
            "existingCount": 0,
            "missingCount": 0,
            "manifestCsv": "",
            "manifestMd": "",
        }
    return {
        "available": True,
        "path": relative_path,
        "generationId": clean_text(payload.get("generation_id")),
        "artifactCount": int(payload.get("artifact_count") or 0),
        "existingCount": int(payload.get("existing_count") or 0),
        "missingCount": int(payload.get("missing_count") or 0),
        "categories": payload.get("categories") or {},
        "manifestCsv": "manifest/artifact_manifest.csv",
        "manifestMd": "manifest/artifact_manifest.md",
    }


def load_static_view_validation() -> dict:
    relative_path = STATIC_VIEW_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "checkRows": 0,
        "okRows": 0,
        "warnRows": 0,
        "failRows": 0,
        "checksFile": "",
        "reportFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not STATIC_VIEW_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(STATIC_VIEW_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "generationId": clean_text(payload.get("generation_id")),
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "checkRows": int(payload.get("check_rows") or 0),
        "okRows": int(payload.get("ok_rows") or 0),
        "warnRows": int(payload.get("warn_rows") or 0),
        "failRows": int(payload.get("fail_rows") or 0),
        "checksFile": clean_text(payload.get("checks_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_project_status() -> dict:
    relative_path = PROJECT_STATUS_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "scorecardRows": 0,
        "roadmapRows": 0,
        "confirmationRows": 0,
        "okRows": 0,
        "warnRows": 0,
        "failRows": 0,
        "htmlFile": "",
        "reportFile": "",
        "scorecardFile": "",
        "roadmapFile": "",
        "confirmationsFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not PROJECT_STATUS_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(PROJECT_STATUS_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "generationId": clean_text(payload.get("generation_id")),
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "scorecardRows": int(payload.get("scorecard_rows") or 0),
        "roadmapRows": int(payload.get("roadmap_rows") or 0),
        "confirmationRows": int(payload.get("confirmation_rows") or 0),
        "okRows": int(payload.get("ok_rows") or 0),
        "warnRows": int(payload.get("warn_rows") or 0),
        "failRows": int(payload.get("fail_rows") or 0),
        "htmlFile": clean_text(payload.get("html_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "scorecardFile": clean_text(payload.get("scorecard_file")),
        "roadmapFile": clean_text(payload.get("roadmap_file")),
        "confirmationsFile": clean_text(payload.get("confirmations_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_confirmation_impact() -> dict:
    relative_path = CONFIRMATION_IMPACT_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "actionRows": 0,
        "confirmationRows": 0,
        "guardrailRows": 0,
        "commandRows": 0,
        "guardWarnRows": 0,
        "guardFailRows": 0,
        "failRows": 0,
        "htmlFile": "",
        "reportFile": "",
        "actionsFile": "",
        "guardrailsFile": "",
        "commandsFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not CONFIRMATION_IMPACT_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(CONFIRMATION_IMPACT_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "actionRows": int(payload.get("action_rows") or 0),
        "confirmationRows": int(payload.get("confirmation_rows") or 0),
        "guardrailRows": int(payload.get("guardrail_rows") or 0),
        "commandRows": int(payload.get("command_rows") or 0),
        "guardWarnRows": int(payload.get("guard_warn_rows") or 0),
        "guardFailRows": int(payload.get("guard_fail_rows") or 0),
        "failRows": int(payload.get("fail_rows") or 0),
        "htmlFile": clean_text(payload.get("html_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "actionsFile": clean_text(payload.get("actions_file")),
        "guardrailsFile": clean_text(payload.get("guardrails_file")),
        "commandsFile": clean_text(payload.get("commands_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_redline_actions() -> dict:
    relative_path = REDLINE_ACTIONS_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "actionRows": 0,
        "readyToConfirmRows": 0,
        "blockedRows": 0,
        "highRiskRows": 0,
        "mediumRiskRows": 0,
        "guardWarnRows": 0,
        "guardFailRows": 0,
        "commandRows": 0,
        "writeCommandRows": 0,
        "htmlFile": "",
        "reportFile": "",
        "actionsFile": "",
        "commandsFile": "",
        "guardrailsFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not REDLINE_ACTIONS_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(REDLINE_ACTIONS_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "actionRows": int(payload.get("action_rows") or 0),
        "readyToConfirmRows": int(payload.get("ready_to_confirm_rows") or 0),
        "blockedRows": int(payload.get("blocked_rows") or 0),
        "highRiskRows": int(payload.get("high_risk_rows") or 0),
        "mediumRiskRows": int(payload.get("medium_risk_rows") or 0),
        "guardWarnRows": int(payload.get("guard_warn_rows") or 0),
        "guardFailRows": int(payload.get("guard_fail_rows") or 0),
        "commandRows": int(payload.get("command_rows") or 0),
        "writeCommandRows": int(payload.get("write_command_rows") or 0),
        "htmlFile": clean_text(payload.get("html_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "actionsFile": clean_text(payload.get("actions_file")),
        "commandsFile": clean_text(payload.get("commands_file")),
        "guardrailsFile": clean_text(payload.get("guardrails_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_manual_review_worklist() -> dict:
    relative_path = MANUAL_REVIEW_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "manualActionRows": 0,
        "worklistRows": 0,
        "uniqueReviewIds": 0,
        "duplicateReviewIdRows": 0,
        "nonLowRows": 0,
        "ruleQueueRows": 0,
        "highRiskRows": 0,
        "mediumRiskRows": 0,
        "prefillHintRows": 0,
        "sampleMissingRows": 0,
        "failRows": 0,
        "htmlFile": "",
        "reportFile": "",
        "actionsFile": "",
        "worklistFile": "",
        "summaryFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not MANUAL_REVIEW_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(MANUAL_REVIEW_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "manualActionRows": int(payload.get("manual_action_rows") or 0),
        "worklistRows": int(payload.get("worklist_rows") or 0),
        "uniqueReviewIds": int(payload.get("unique_review_ids") or 0),
        "duplicateReviewIdRows": int(payload.get("duplicate_review_id_rows") or 0),
        "nonLowRows": int(payload.get("non_low_rows") or 0),
        "ruleQueueRows": int(payload.get("rule_queue_rows") or 0),
        "highRiskRows": int(payload.get("high_risk_rows") or 0),
        "mediumRiskRows": int(payload.get("medium_risk_rows") or 0),
        "prefillHintRows": int(payload.get("prefill_hint_rows") or 0),
        "sampleMissingRows": int(payload.get("sample_missing_rows") or 0),
        "failRows": int(payload.get("fail_rows") or 0),
        "htmlFile": clean_text(payload.get("html_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "actionsFile": clean_text(payload.get("actions_file")),
        "worklistFile": clean_text(payload.get("worklist_file")),
        "summaryFile": clean_text(payload.get("summary_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_next_actions() -> dict:
    relative_path = NEXT_ACTIONS_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "actionRows": 0,
        "requiresConfirmationRows": 0,
        "manualReviewRows": 0,
        "blockedRows": 0,
        "failRows": 0,
        "htmlFile": "",
        "actionsFile": "",
        "checksFile": "",
        "reportFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not NEXT_ACTIONS_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(NEXT_ACTIONS_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "actionRows": int(payload.get("action_rows") or 0),
        "requiresConfirmationRows": int(payload.get("requires_confirmation_rows") or 0),
        "manualReviewRows": int(payload.get("manual_review_rows") or 0),
        "blockedRows": int(payload.get("blocked_rows") or 0),
        "failRows": int(payload.get("fail_rows") or 0),
        "htmlFile": clean_text(payload.get("html_file")),
        "actionsFile": clean_text(payload.get("actions_file")),
        "checksFile": clean_text(payload.get("checks_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_catalogue_audit() -> dict:
    relative_path = CATALOGUE_AUDIT_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "expectedLinks": 0,
        "existingCorrectLinks": 0,
        "missingLinks": 0,
        "conflictLinks": 0,
        "sourceMissingRows": 0,
        "checkRows": 0,
        "warnRows": 0,
        "failRows": 0,
        "readinessFile": relative_path,
        "expectedFile": "",
        "missingFile": "",
        "conflictsFile": "",
        "summaryFile": "",
        "checksFile": "",
        "indexFile": "",
        "reportFile": "",
        "htmlFile": "",
    }
    if not CATALOGUE_AUDIT_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(CATALOGUE_AUDIT_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "expectedLinks": int(payload.get("expected_links") or 0),
        "existingCorrectLinks": int(payload.get("existing_correct_links") or 0),
        "missingLinks": int(payload.get("missing_links") or 0),
        "conflictLinks": int(payload.get("conflict_links") or 0),
        "sourceMissingRows": int(payload.get("source_missing_rows") or 0),
        "checkRows": int(payload.get("check_rows") or 0),
        "warnRows": int(payload.get("warn_rows") or 0),
        "failRows": int(payload.get("fail_rows") or 0),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "expectedFile": clean_text(payload.get("expected_file")),
        "missingFile": clean_text(payload.get("missing_file")),
        "conflictsFile": clean_text(payload.get("conflicts_file")),
        "summaryFile": clean_text(payload.get("summary_file")),
        "checksFile": clean_text(payload.get("checks_file")),
        "indexFile": clean_text(payload.get("index_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "htmlFile": clean_text(payload.get("html_file")),
    }


def load_catalogue_sync_preflight() -> dict:
    relative_path = CATALOGUE_SYNC_PREFLIGHT_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "plannedLinkRows": 0,
        "conflictRows": 0,
        "guardFailRows": 0,
        "guardWarnRows": 0,
        "defaultCommand": "",
        "dryRunCommand": "",
        "htmlFile": "",
        "reportFile": "",
        "commandsFile": "",
        "checklistFile": "",
        "planFile": "",
        "readinessFile": relative_path,
    }
    if not CATALOGUE_SYNC_PREFLIGHT_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(CATALOGUE_SYNC_PREFLIGHT_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "plannedLinkRows": int(payload.get("planned_link_rows") or 0),
        "conflictRows": int(payload.get("conflict_rows") or 0),
        "sourceMissingRows": int(payload.get("source_missing_rows") or 0),
        "guardFailRows": int(payload.get("guard_fail_rows") or 0),
        "guardWarnRows": int(payload.get("guard_warn_rows") or 0),
        "requiresExplicitConfirmation": bool(payload.get("requires_explicit_confirmation")),
        "applied": bool(payload.get("applied")),
        "defaultCommand": clean_text(payload.get("default_command")),
        "dryRunCommand": clean_text(payload.get("dry_run_command")),
        "htmlFile": clean_text(payload.get("html_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "commandsFile": clean_text(payload.get("commands_file")),
        "checklistFile": clean_text(payload.get("checklist_file")),
        "planFile": clean_text(payload.get("plan_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
    }


def load_rag_sync_plan() -> dict:
    relative_path = RAG_SYNC_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    if not RAG_SYNC_READINESS_PATH.exists():
        return {
            "available": False,
            "path": relative_path,
            "status": "missing",
            "updateRows": 0,
            "classificationChangeRows": 0,
            "missingInDb": 0,
            "extraInDb": 0,
            "summaryFile": "",
            "updatesFile": "",
            "classificationChangesFile": "",
            "fieldChangesFile": "",
            "missingFile": "",
            "reportFile": "",
            "readinessFile": relative_path,
            "indexFile": "",
        }
    try:
        payload = json.loads(RAG_SYNC_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": relative_path,
            "status": "unreadable",
            "error": str(exc),
            "updateRows": 0,
            "classificationChangeRows": 0,
            "missingInDb": 0,
            "extraInDb": 0,
            "summaryFile": "",
            "updatesFile": "",
            "classificationChangesFile": "",
            "fieldChangesFile": "",
            "missingFile": "",
            "reportFile": "",
            "readinessFile": relative_path,
            "indexFile": "",
        }
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "sourceRecords": int(payload.get("source_records") or 0),
        "dbRecords": int(payload.get("db_records") or 0),
        "updateRows": int(payload.get("update_rows") or 0),
        "classificationChangeRows": int(payload.get("classification_change_rows") or 0),
        "missingInDb": int(payload.get("missing_in_db") or 0),
        "extraInDb": int(payload.get("extra_in_db") or 0),
        "applyBlocked": bool(payload.get("apply_blocked")),
        "summaryFile": clean_text(payload.get("summary_file")),
        "updatesFile": clean_text(payload.get("updates_file")),
        "classificationChangesFile": clean_text(payload.get("classification_changes_file")),
        "fieldChangesFile": clean_text(payload.get("field_changes_file")),
        "missingFile": clean_text(payload.get("missing_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_p2_formalize() -> dict:
    relative_path = P2_FORMALIZE_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "sourceRecords": 0,
        "targetRecords": 0,
        "changedRecords": 0,
        "classificationChangeRecords": 0,
        "sourceVsDbMismatches": 0,
        "changedFiles": 0,
        "readinessFile": relative_path,
        "summaryFile": "",
        "filePlanFile": "",
        "changedRecordsFile": "",
        "fieldChangesFile": "",
        "indexFile": "",
        "reportFile": "",
        "applyResultFile": "",
    }
    if not P2_FORMALIZE_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(P2_FORMALIZE_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "sourceRecords": int(payload.get("source_records") or 0),
        "targetRecords": int(payload.get("target_records") or 0),
        "changedRecords": int(payload.get("changed_records") or 0),
        "classificationChangeRecords": int(payload.get("classification_change_records") or 0),
        "sourceVsDbMismatches": int(payload.get("source_vs_db_mismatches") or 0),
        "changedFiles": int(payload.get("changed_files") or 0),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "summaryFile": clean_text(payload.get("summary_file")),
        "filePlanFile": clean_text(payload.get("file_plan_file")),
        "changedRecordsFile": clean_text(payload.get("changed_records_file")),
        "fieldChangesFile": clean_text(payload.get("field_changes_file")),
        "indexFile": clean_text(payload.get("index_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "applyResultFile": clean_text(payload.get("apply_result_file")),
    }


def load_rag_text_coverage() -> dict:
    relative_path = RAG_TEXT_COVERAGE_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "totalRecords": 0,
        "withText": 0,
        "withoutText": 0,
        "withSummary": 0,
        "imagePdf": 0,
        "imagePdfWithoutText": 0,
        "priorityQueueRows": 0,
        "extractionReadyRows": 0,
        "coveragePct": "0.00",
        "missingFile": "",
        "existingFile": "",
        "priorityFile": "",
        "imagePdfFile": "",
        "byYearFile": "",
        "byIndustryFile": "",
        "byBrokerFile": "",
        "reportFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not RAG_TEXT_COVERAGE_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(RAG_TEXT_COVERAGE_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "totalRecords": int(payload.get("total_records") or 0),
        "withText": int(payload.get("with_text") or 0),
        "withoutText": int(payload.get("without_text") or 0),
        "withSummary": int(payload.get("with_summary") or 0),
        "imagePdf": int(payload.get("image_pdf") or 0),
        "imagePdfWithoutText": int(payload.get("image_pdf_without_text") or 0),
        "priorityQueueRows": int(payload.get("priority_queue_rows") or 0),
        "extractionReadyRows": int(payload.get("extraction_ready_rows") or 0),
        "coveragePct": clean_text(payload.get("coverage_pct")),
        "missingFile": clean_text(payload.get("missing_file")),
        "existingFile": clean_text(payload.get("existing_file")),
        "priorityFile": clean_text(payload.get("priority_file")),
        "imagePdfFile": clean_text(payload.get("image_pdf_file")),
        "byYearFile": clean_text(payload.get("by_year_file")),
        "byIndustryFile": clean_text(payload.get("by_industry_file")),
        "byBrokerFile": clean_text(payload.get("by_broker_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_rag_extract_plan() -> dict:
    relative_path = RAG_EXTRACT_PLAN_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "missingTextRows": 0,
        "extractionReadyRows": 0,
        "next2026Rows": 0,
        "next2025Rows": 0,
        "priorityRows": 0,
        "next2026File": "",
        "next2025File": "",
        "priorityFile": "",
        "yearCommandsFile": "",
        "industryBacklogFile": "",
        "reportFile": "",
        "reviewHtmlFile": "",
        "readinessFile": relative_path,
        "indexFile": "",
    }
    if not RAG_EXTRACT_PLAN_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(RAG_EXTRACT_PLAN_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "missingTextRows": int(payload.get("missing_text_rows") or 0),
        "extractionReadyRows": int(payload.get("extraction_ready_rows") or 0),
        "next2026Rows": int(payload.get("next_2026_100_rows") or 0),
        "next2025Rows": int(payload.get("next_2025_100_rows") or 0),
        "priorityRows": int(payload.get("priority_top1000_rows") or 0),
        "next2026File": clean_text(payload.get("next_2026_100_file")),
        "next2025File": clean_text(payload.get("next_2025_100_file")),
        "priorityFile": clean_text(payload.get("priority_top1000_file")),
        "yearCommandsFile": clean_text(payload.get("year_commands_file")),
        "industryBacklogFile": clean_text(payload.get("industry_backlog_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "reviewHtmlFile": clean_text(payload.get("review_html_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "indexFile": clean_text(payload.get("index_file")),
    }


def load_rag_extract_preflight() -> dict:
    relative_path = RAG_EXTRACT_PREFLIGHT_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "candidateRows": 0,
        "issueRows": 0,
        "guardOkRows": 0,
        "guardWarnRows": 0,
        "guardFailRows": 0,
        "defaultCommand": "",
        "htmlFile": "",
        "summaryFile": "",
        "guardrailsFile": "",
        "issuesFile": "",
        "reportFile": "",
        "readinessFile": relative_path,
        "next2026File": "",
        "next2025File": "",
    }
    if not RAG_EXTRACT_PREFLIGHT_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(RAG_EXTRACT_PREFLIGHT_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "candidateRows": int(payload.get("candidate_rows") or 0),
        "issueRows": int(payload.get("issue_rows") or 0),
        "guardOkRows": int(payload.get("guard_ok_rows") or 0),
        "guardWarnRows": int(payload.get("guard_warn_rows") or 0),
        "guardFailRows": int(payload.get("guard_fail_rows") or 0),
        "defaultCommand": clean_text(payload.get("default_command")),
        "htmlFile": clean_text(payload.get("html_file")),
        "summaryFile": clean_text(payload.get("summary_file")),
        "guardrailsFile": clean_text(payload.get("guardrails_file")),
        "issuesFile": clean_text(payload.get("issues_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "next2026File": clean_text(payload.get("next_2026_100_file")),
        "next2025File": clean_text(payload.get("next_2025_100_file")),
    }


def load_rag_execution_packet() -> dict:
    relative_path = RAG_EXECUTION_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    empty = {
        "available": False,
        "path": relative_path,
        "status": "missing",
        "ready": False,
        "expectedAttemptRows": 0,
        "guardOkRows": 0,
        "guardWarnRows": 0,
        "guardFailRows": 0,
        "defaultCommand": "",
        "confirmationPrompt": "",
        "htmlFile": "",
        "commandsFile": "",
        "checklistFile": "",
        "reportFile": "",
        "readinessFile": relative_path,
    }
    if not RAG_EXECUTION_READINESS_PATH.exists():
        return empty
    try:
        payload = json.loads(RAG_EXECUTION_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result = dict(empty)
        result["status"] = "unreadable"
        result["error"] = str(exc)
        return result
    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "ready": bool(payload.get("ready")),
        "expectedAttemptRows": int(payload.get("expected_attempt_rows") or 0),
        "guardOkRows": int(payload.get("guard_ok_rows") or 0),
        "guardWarnRows": int(payload.get("guard_warn_rows") or 0),
        "guardFailRows": int(payload.get("guard_fail_rows") or 0),
        "defaultCommand": clean_text(payload.get("default_command")),
        "confirmationPrompt": clean_text(payload.get("confirmation_prompt")),
        "htmlFile": clean_text(payload.get("html_file")),
        "commandsFile": clean_text(payload.get("commands_file")),
        "checklistFile": clean_text(payload.get("checklist_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
    }


def load_rule_candidates() -> dict:
    index_path = RULE_CANDIDATES_DIR / "rule_candidates_index.csv"
    top_path = RULE_CANDIDATES_DIR / "all_rule_candidates.csv"
    review_path = RULE_CANDIDATES_DIR / "rule_candidate_review_queue.csv"
    approved_path = RULE_CANDIDATES_DIR / "approved_rule_candidates.csv"
    summary_path = RULE_CANDIDATES_DIR / "rule_review_summary.csv"
    relative_index = index_path.relative_to(OUTPUT_DIR).as_posix()
    if not index_path.exists():
        return {
            "available": False,
            "path": relative_index,
            "index": [],
            "top": [],
            "totalSets": 0,
            "totalCandidates": 0,
            "reviewQueue": "",
            "approvedFile": "",
            "reviewSummaryFile": "",
            "reviewSummary": [],
            "approvedCount": 0,
            "pendingCount": 0,
            "rejectedCount": 0,
            "needsInfoCount": 0,
        }

    index_rows = read_csv_rows(index_path)
    top_rows = read_csv_rows(top_path, limit=14)
    approved_rows = read_csv_rows(approved_path)
    review_summary = read_csv_rows(summary_path)
    summary_overall = next(
        (row for row in review_summary if row.get("scope") == "overall"),
        review_summary[0] if review_summary else {},
    )
    total_candidates = sum(
        int(row.get("impact_count") or 0)
        for row in index_rows
        if row.get("candidate_set")
        not in {
            "all_rule_candidates",
            "rule_candidate_review_queue",
            "approved_rule_candidates",
            "rule_review_summary",
        }
    )
    return {
        "available": True,
        "path": relative_index,
        "index": index_rows,
        "top": top_rows,
        "totalSets": len(index_rows),
        "totalCandidates": total_candidates,
        "reviewQueue": review_path.relative_to(OUTPUT_DIR).as_posix() if review_path.exists() else "",
        "approvedFile": approved_path.relative_to(OUTPUT_DIR).as_posix() if approved_path.exists() else "",
        "reviewSummaryFile": summary_path.relative_to(OUTPUT_DIR).as_posix() if summary_path.exists() else "",
        "reviewSummary": review_summary,
        "approvedCount": int(summary_overall.get("approved") or len(approved_rows) or 0),
        "pendingCount": int(summary_overall.get("pending") or 0),
        "rejectedCount": int(summary_overall.get("rejected") or 0),
        "needsInfoCount": int(summary_overall.get("needs_info") or 0),
    }


def load_p2_rule_plan() -> dict:
    relative_path = P2_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    if not P2_READINESS_PATH.exists():
        return {
            "available": False,
            "path": relative_path,
            "ready": False,
            "status": "missing",
            "reason": "P2 规则修正计划尚未生成。",
            "approvedRows": 0,
            "actionRows": 0,
            "actionsNeedingDetails": 0,
            "pendingRows": 0,
        }

    try:
        payload = json.loads(P2_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": relative_path,
            "ready": False,
            "status": "unreadable",
            "reason": str(exc),
            "approvedRows": 0,
            "actionRows": 0,
            "actionsNeedingDetails": 0,
            "pendingRows": 0,
        }

    return {
        "available": True,
        "path": relative_path,
        "ready": bool(payload.get("ready")),
        "status": clean_text(payload.get("status")),
        "reason": clean_text(payload.get("reason")),
        "approvedRows": int(payload.get("approved_rows") or 0),
        "actionRows": int(payload.get("action_rows") or 0),
        "readyActions": int(payload.get("ready_actions") or 0),
        "actionsNeedingDetails": int(payload.get("actions_needing_details") or 0),
        "pendingRows": int(payload.get("pending_rows") or 0),
        "rejectedRows": int(payload.get("rejected_rows") or 0),
        "needsInfoRows": int(payload.get("needs_info_rows") or 0),
        "actionsFile": clean_text(payload.get("actions_file")),
        "planFile": clean_text(payload.get("plan_file")),
        "indexFile": clean_text(payload.get("index_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
    }


def load_p2_fast_lane_preview() -> dict:
    relative_path = P2_FAST_LANE_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    if not P2_FAST_LANE_READINESS_PATH.exists():
        return {
            "available": False,
            "path": relative_path,
            "ready": False,
            "status": "missing",
            "reason": "Fast lane P2 preview 尚未生成。",
            "approvedRows": 0,
            "actionRows": 0,
            "actionsNeedingDetails": 0,
        }

    try:
        payload = json.loads(P2_FAST_LANE_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": relative_path,
            "ready": False,
            "status": "unreadable",
            "reason": str(exc),
            "approvedRows": 0,
            "actionRows": 0,
            "actionsNeedingDetails": 0,
        }

    return {
        "available": True,
        "path": relative_path,
        "ready": bool(payload.get("ready")),
        "status": clean_text(payload.get("status")),
        "reason": clean_text(payload.get("reason")),
        "approvedRows": int(payload.get("approved_rows") or 0),
        "actionRows": int(payload.get("action_rows") or 0),
        "readyActions": int(payload.get("ready_actions") or 0),
        "actionsNeedingDetails": int(payload.get("actions_needing_details") or 0),
        "approvedFile": clean_text(payload.get("approved_file")),
        "actionsFile": clean_text(payload.get("actions_file")),
        "planFile": clean_text(payload.get("plan_file")),
        "indexFile": clean_text(payload.get("index_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
    }


def load_fast_lane_approval_preview() -> dict:
    relative_path = FAST_LANE_APPROVAL_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    risk_relative_path = FAST_LANE_RISK_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    gated_relative_path = FAST_LANE_RISK_GATED_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    spot_relative_path = FAST_LANE_LOW_RISK_SPOT_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    apply_relative_path = FAST_LANE_LOW_RISK_APPLY_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    non_low_relative_path = FAST_LANE_NON_LOW_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    risk_payload = {}
    if FAST_LANE_RISK_READINESS_PATH.exists():
        try:
            risk_payload = json.loads(FAST_LANE_RISK_READINESS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            risk_payload = {"status": "unreadable"}
    gated_payload = {}
    if FAST_LANE_RISK_GATED_READINESS_PATH.exists():
        try:
            gated_payload = json.loads(FAST_LANE_RISK_GATED_READINESS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            gated_payload = {"status": "unreadable"}
    spot_payload = {}
    if FAST_LANE_LOW_RISK_SPOT_READINESS_PATH.exists():
        try:
            spot_payload = json.loads(FAST_LANE_LOW_RISK_SPOT_READINESS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            spot_payload = {"status": "unreadable"}
    apply_payload = {}
    if FAST_LANE_LOW_RISK_APPLY_READINESS_PATH.exists():
        try:
            apply_payload = json.loads(FAST_LANE_LOW_RISK_APPLY_READINESS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            apply_payload = {"status": "unreadable"}
    non_low_payload = {}
    if FAST_LANE_NON_LOW_READINESS_PATH.exists():
        try:
            non_low_payload = json.loads(FAST_LANE_NON_LOW_READINESS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            non_low_payload = {"status": "unreadable"}
    if not FAST_LANE_APPROVAL_READINESS_PATH.exists():
        return {
            "available": False,
            "path": relative_path,
            "ready": False,
            "status": "missing",
            "decisionRows": 0,
            "importReadyRows": 0,
            "issueRows": 0,
            "p2ActionRows": 0,
        }

    try:
        payload = json.loads(FAST_LANE_APPROVAL_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": relative_path,
            "ready": False,
            "status": "unreadable",
            "error": str(exc),
            "decisionRows": 0,
            "importReadyRows": 0,
            "issueRows": 0,
            "p2ActionRows": 0,
        }

    return {
        "available": True,
        "path": relative_path,
        "ready": bool(payload.get("ready")),
        "status": clean_text(payload.get("status")),
        "reason": clean_text(payload.get("reason")),
        "decisionRows": int(payload.get("decision_rows") or 0),
        "approvedDecisionRows": int(payload.get("approved_decision_rows") or 0),
        "uniqueReviewIds": int(payload.get("unique_review_ids") or 0),
        "importApplyReady": bool(payload.get("import_apply_ready")),
        "importChangedRows": int(payload.get("import_changed_rows") or 0),
        "importReadyRows": int(payload.get("import_ready_rows") or 0),
        "issueRows": int(payload.get("validation_issue_rows") or 0),
        "p2Ready": bool(payload.get("p2_ready")),
        "p2ActionRows": int(payload.get("p2_action_rows") or 0),
        "p2ReadyActions": int(payload.get("p2_ready_actions") or 0),
        "p2ActionsNeedingDetails": int(payload.get("p2_actions_needing_details") or 0),
        "decisionsFile": clean_text(payload.get("decisions_file")),
        "reviewHtmlFile": clean_text(payload.get("review_html_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "indexFile": clean_text(payload.get("index_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
        "importPlanFile": clean_text(payload.get("import_plan_file")),
        "importIssuesFile": clean_text(payload.get("import_validation_issues_file")),
        "importReportFile": clean_text(payload.get("import_report_file")),
        "p2ActionsFile": clean_text(payload.get("p2_actions_file")),
        "p2PlanFile": clean_text(payload.get("p2_plan_file")),
        "p2ReadinessFile": clean_text(payload.get("p2_readiness_file")),
        "riskAvailable": bool(risk_payload),
        "riskStatus": clean_text(risk_payload.get("status")),
        "riskReady": bool(risk_payload.get("ready")),
        "riskDecisionRows": int(risk_payload.get("decision_rows") or 0),
        "riskHighRows": int(risk_payload.get("high_risk_rows") or 0),
        "riskMediumRows": int(risk_payload.get("medium_risk_rows") or 0),
        "riskLowRows": int(risk_payload.get("low_risk_rows") or 0),
        "riskReviewFirstRows": int(risk_payload.get("review_first_rows") or 0),
        "riskSpotCheckRows": int(risk_payload.get("spot_check_rows") or 0),
        "riskReadinessFile": clean_text(risk_payload.get("readiness_file")) or (risk_relative_path if risk_payload else ""),
        "riskAuditFile": clean_text(risk_payload.get("audit_file")),
        "riskSummaryFile": clean_text(risk_payload.get("summary_file")),
        "riskReportFile": clean_text(risk_payload.get("report_file")),
        "riskHtmlFile": clean_text(risk_payload.get("html_file")),
        "gatedAvailable": bool(gated_payload),
        "gatedStatus": clean_text(gated_payload.get("status")),
        "gatedReady": bool(gated_payload.get("ready")),
        "gatedDecisionRows": int(gated_payload.get("decision_rows") or 0),
        "gatedLowRiskRows": int(gated_payload.get("low_risk_rows") or 0),
        "gatedMediumRiskRows": int(gated_payload.get("medium_risk_rows") or 0),
        "gatedHighRiskRows": int(gated_payload.get("high_risk_rows") or 0),
        "gatedLowImportStatus": clean_text(gated_payload.get("low_import_status")),
        "gatedLowImportReadyRows": int(gated_payload.get("low_import_ready_rows") or 0),
        "gatedLowImportIssueRows": int(gated_payload.get("low_import_issue_rows") or 0),
        "gatedLowP2Status": clean_text(gated_payload.get("low_p2_status")),
        "gatedLowP2ActionRows": int(gated_payload.get("low_p2_action_rows") or 0),
        "gatedReadinessFile": clean_text(gated_payload.get("readiness_file")) or (gated_relative_path if gated_payload else ""),
        "gatedHtmlFile": clean_text(gated_payload.get("html_file")),
        "gatedReportFile": clean_text(gated_payload.get("report_file")),
        "gatedAllWithRiskFile": clean_text(gated_payload.get("all_with_risk_file")),
        "gatedLowDecisionsFile": clean_text(gated_payload.get("low_decisions_file")),
        "gatedMediumDecisionsFile": clean_text(gated_payload.get("medium_decisions_file")),
        "gatedHighDecisionsFile": clean_text(gated_payload.get("high_decisions_file")),
        "gatedGatePlanFile": clean_text(gated_payload.get("gate_plan_file")),
        "gatedLowImportPlanFile": clean_text(gated_payload.get("low_import_plan_file")),
        "gatedLowImportIssuesFile": clean_text(gated_payload.get("low_import_issues_file")),
        "gatedLowP2ActionsFile": clean_text(gated_payload.get("low_p2_actions_file")),
        "gatedLowP2PlanFile": clean_text(gated_payload.get("low_p2_plan_file")),
        "spotCheckAvailable": bool(spot_payload),
        "spotCheckStatus": clean_text(spot_payload.get("status")),
        "spotCheckReady": bool(spot_payload.get("ready")),
        "spotCheckLowRiskRows": int(spot_payload.get("low_risk_rows") or 0),
        "spotCheckRows": int(spot_payload.get("spot_check_rows") or 0),
        "spotCheckCoverageRatio": float(spot_payload.get("selected_coverage_ratio") or 0),
        "spotCheckMissingSampleRows": int(spot_payload.get("missing_sample_rows") or 0),
        "spotCheckBlockingRows": int(spot_payload.get("blocking_issue_rows") or 0),
        "spotCheckReadinessFile": clean_text(spot_payload.get("readiness_file")) or (spot_relative_path if spot_payload else ""),
        "spotCheckHtmlFile": clean_text(spot_payload.get("html_file")),
        "spotCheckReportFile": clean_text(spot_payload.get("report_file")),
        "spotCheckAllFile": clean_text(spot_payload.get("all_file")),
        "spotCheckSampleFile": clean_text(spot_payload.get("sample_file")),
        "spotCheckSummaryFile": clean_text(spot_payload.get("summary_file")),
        "applyPreflightAvailable": bool(apply_payload),
        "applyPreflightStatus": clean_text(apply_payload.get("status")),
        "applyPreflightReady": bool(apply_payload.get("ready")),
        "applyPreflightRequiresConfirmation": bool(apply_payload.get("requires_explicit_confirmation")),
        "applyPreflightApplied": bool(apply_payload.get("applied")),
        "applyPreflightDecisionRows": int(apply_payload.get("decision_rows") or 0),
        "applyPreflightChangedRows": int(apply_payload.get("changed_rows") or 0),
        "applyPreflightGuardOkRows": int(apply_payload.get("guard_ok_rows") or 0),
        "applyPreflightGuardWarnRows": int(apply_payload.get("guard_warn_rows") or 0),
        "applyPreflightGuardFailRows": int(apply_payload.get("guard_fail_rows") or 0),
        "applyPreflightReadinessFile": clean_text(apply_payload.get("readiness_file")) or (apply_relative_path if apply_payload else ""),
        "applyPreflightHtmlFile": clean_text(apply_payload.get("html_file")),
        "applyPreflightReportFile": clean_text(apply_payload.get("report_file")),
        "applyPreflightReadyRowsFile": clean_text(apply_payload.get("ready_rows_file")),
        "applyPreflightGuardrailsFile": clean_text(apply_payload.get("guardrails_file")),
        "applyPreflightImportPlanFile": clean_text(apply_payload.get("import_plan_file")),
        "applyPreflightImportIssuesFile": clean_text(apply_payload.get("import_issues_file")),
        "nonLowAvailable": bool(non_low_payload),
        "nonLowStatus": clean_text(non_low_payload.get("status")),
        "nonLowReady": bool(non_low_payload.get("ready")),
        "nonLowRows": int(non_low_payload.get("review_rows") or 0),
        "nonLowMediumRows": int(non_low_payload.get("medium_rows") or 0),
        "nonLowHighRows": int(non_low_payload.get("high_rows") or 0),
        "nonLowGuardFailRows": int(non_low_payload.get("guard_fail_rows") or 0),
        "nonLowSampleMissingRows": int(non_low_payload.get("sample_missing_rows") or 0),
        "nonLowReadinessFile": clean_text(non_low_payload.get("readiness_file")) or (non_low_relative_path if non_low_payload else ""),
        "nonLowHtmlFile": clean_text(non_low_payload.get("html_file")),
        "nonLowReportFile": clean_text(non_low_payload.get("report_file")),
        "nonLowAllFile": clean_text(non_low_payload.get("all_file")),
        "nonLowMediumFile": clean_text(non_low_payload.get("medium_file")),
        "nonLowHighFile": clean_text(non_low_payload.get("high_file")),
        "nonLowTemplateFile": clean_text(non_low_payload.get("decisions_template_file")),
        "nonLowGuardrailsFile": clean_text(non_low_payload.get("guardrails_file")),
        "nonLowSummaryFile": clean_text(non_low_payload.get("summary_file")),
    }


def load_review_packets() -> dict:
    index_path = REVIEW_PACKETS_DIR / "review_packet_index.csv"
    readiness_path = REVIEW_PACKET_READINESS_PATH
    relative_readiness = readiness_path.relative_to(OUTPUT_DIR).as_posix()
    if not readiness_path.exists() or not index_path.exists():
        return {
            "available": False,
            "path": relative_readiness,
            "index": [],
            "pendingRows": 0,
            "approvedRows": 0,
            "packetCount": 0,
            "packetRowsTotal": 0,
            "guideFile": "",
            "readinessFile": relative_readiness if readiness_path.exists() else "",
            "indexFile": index_path.relative_to(OUTPUT_DIR).as_posix() if index_path.exists() else "",
        }

    try:
        readiness = json.loads(readiness_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        readiness = {}

    return {
        "available": True,
        "path": relative_readiness,
        "index": read_csv_rows(index_path),
        "pendingRows": int(readiness.get("pending_rows") or 0),
        "approvedRows": int(readiness.get("approved_rows") or 0),
        "packetCount": int(readiness.get("packet_count") or 0),
        "packetRowsTotal": int(readiness.get("packet_rows_total") or 0),
        "decisionTemplateRows": int(readiness.get("decision_template_rows") or 0),
        "pendingImpactCount": int(readiness.get("pending_impact_count") or 0),
        "guideFile": clean_text(readiness.get("guide_file")),
        "workbenchFile": clean_text(readiness.get("workbench_file")),
        "decisionsTemplateFile": clean_text(readiness.get("decisions_template_file")),
        "readinessFile": clean_text(readiness.get("readiness_file")) or relative_readiness,
        "indexFile": clean_text(readiness.get("index_file")) or index_path.relative_to(OUTPUT_DIR).as_posix(),
        "packetFiles": readiness.get("packet_files") or [],
    }


def load_review_evidence() -> dict:
    index_path = REVIEW_EVIDENCE_DIR / "review_evidence_index.csv"
    readiness_path = REVIEW_EVIDENCE_READINESS_PATH
    relative_readiness = readiness_path.relative_to(OUTPUT_DIR).as_posix()
    if not readiness_path.exists() or not index_path.exists():
        return {
            "available": False,
            "path": relative_readiness,
            "index": [],
            "queueRows": 0,
            "summaryRows": 0,
            "sampleRows": 0,
            "prefillHintRows": 0,
            "fastLaneRows": 0,
            "fastLaneDraftRows": 0,
            "summaryFile": "",
            "samplesFile": "",
            "prefillFile": "",
            "fastLaneFile": "",
            "fastLaneMd": "",
            "fastLaneDraftFile": "",
            "fastLaneDraftMd": "",
            "guideFile": "",
            "readinessFile": relative_readiness if readiness_path.exists() else "",
            "indexFile": index_path.relative_to(OUTPUT_DIR).as_posix() if index_path.exists() else "",
        }

    try:
        readiness = json.loads(readiness_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        readiness = {}

    return {
        "available": True,
        "path": relative_readiness,
        "index": read_csv_rows(index_path),
        "queueRows": int(readiness.get("queue_rows") or 0),
        "summaryRows": int(readiness.get("summary_rows") or 0),
        "sampleRows": int(readiness.get("sample_rows") or 0),
        "prefillHintRows": int(readiness.get("prefill_hint_rows") or 0),
        "fastLaneRows": int(readiness.get("fast_lane_rows") or 0),
        "fastLaneDraftRows": int(readiness.get("fast_lane_draft_rows") or 0),
        "candidateSets": readiness.get("candidate_sets") or {},
        "riskFlags": readiness.get("risk_flags") or {},
        "summaryFile": clean_text(readiness.get("summary_file")),
        "samplesFile": clean_text(readiness.get("samples_file")),
        "prefillFile": clean_text(readiness.get("prefill_file")),
        "fastLaneFile": clean_text(readiness.get("fast_lane_file")),
        "fastLaneMd": clean_text(readiness.get("fast_lane_md")),
        "fastLaneDraftFile": clean_text(readiness.get("fast_lane_decisions_draft_file")),
        "fastLaneDraftMd": clean_text(readiness.get("fast_lane_decisions_draft_md")),
        "guideFile": clean_text(readiness.get("guide_file")),
        "readinessFile": clean_text(readiness.get("readiness_file")) or relative_readiness,
        "indexFile": clean_text(readiness.get("index_file")) or index_path.relative_to(OUTPUT_DIR).as_posix(),
    }


def load_review_import() -> dict:
    relative_path = REVIEW_IMPORT_READINESS_PATH.relative_to(OUTPUT_DIR).as_posix()
    if not REVIEW_IMPORT_READINESS_PATH.exists():
        return {
            "available": False,
            "path": relative_path,
            "status": "missing",
            "applyReady": False,
            "changedRows": 0,
            "readyRows": 0,
            "issueRows": 0,
            "mergePlanFile": "",
            "validationIssuesFile": "",
            "reportFile": "",
            "readinessFile": "",
        }

    try:
        payload = json.loads(REVIEW_IMPORT_READINESS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": relative_path,
            "status": "unreadable",
            "error": str(exc),
            "applyReady": False,
            "changedRows": 0,
            "readyRows": 0,
            "issueRows": 0,
            "mergePlanFile": "",
            "validationIssuesFile": "",
            "reportFile": "",
            "readinessFile": relative_path,
        }

    return {
        "available": True,
        "path": relative_path,
        "status": clean_text(payload.get("status")),
        "applyReady": bool(payload.get("apply_ready")),
        "applied": bool(payload.get("applied")),
        "decisionRows": int(payload.get("decision_rows") or 0),
        "changedRows": int(payload.get("changed_rows") or 0),
        "readyRows": int(payload.get("ready_rows") or 0),
        "needsDetailsRows": int(payload.get("needs_details_rows") or 0),
        "issueRows": int(payload.get("validation_issue_rows") or 0),
        "mergePlanFile": clean_text(payload.get("merge_plan_file")),
        "validationIssuesFile": clean_text(payload.get("validation_issues_file")),
        "reportFile": clean_text(payload.get("report_file")),
        "readinessFile": clean_text(payload.get("readiness_file")) or relative_path,
    }


def build_meta(
    reports: list[dict],
    rag_meta: dict,
    diagnostics: dict | None = None,
    health: dict | None = None,
    rule_candidates: dict | None = None,
    p2_rule_plan: dict | None = None,
    p2_fast_lane_preview: dict | None = None,
    fast_lane_approval_preview: dict | None = None,
    review_packets: dict | None = None,
    review_evidence: dict | None = None,
    review_import: dict | None = None,
    artifact_manifest: dict | None = None,
    static_view_validation: dict | None = None,
    project_status: dict | None = None,
    confirmation_impact: dict | None = None,
    redline_actions: dict | None = None,
    manual_review_worklist: dict | None = None,
    next_actions: dict | None = None,
    catalogue_audit: dict | None = None,
    catalogue_sync_preflight: dict | None = None,
    p2_formalize: dict | None = None,
    rag_sync_plan: dict | None = None,
    rag_text_coverage: dict | None = None,
    rag_extract_plan: dict | None = None,
    rag_extract_preflight: dict | None = None,
    rag_execution_packet: dict | None = None,
) -> dict:
    total = len(reports)
    classified = sum(1 for report in reports if report["l1"] != "其他")
    issue_counts = Counter(issue for report in reports for issue in report["issues"])
    by_year = Counter(report["year"] for report in reports)
    source_exists = sum(1 for report in reports if report["sourceExists"])
    return {
        "generationId": current_generation_id(),
        "sourceGenerationIds": {
            "health": clean_text((health or {}).get("generation_id")),
            "project_status": clean_text((project_status or {}).get("generationId")),
            "static_view_validation": clean_text((static_view_validation or {}).get("generationId")),
            "artifact_manifest": clean_text((artifact_manifest or {}).get("generationId")),
        },
        "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "total": total,
        "classified": classified,
        "unclassified": total - classified,
        "sourceExists": source_exists,
        "sourceMissing": total - source_exists,
        "withText": sum(1 for report in reports if report["hasText"]),
        "withSummary": sum(1 for report in reports if report["hasSummary"]),
        "inRag": sum(1 for report in reports if report["inRag"]),
        "rag": rag_meta,
        "diagnostics": diagnostics or {},
        "health": health or {},
        "ruleCandidates": rule_candidates or {},
        "p2RulePlan": p2_rule_plan or {},
        "p2FastLanePreview": p2_fast_lane_preview or {},
        "fastLaneApprovalPreview": fast_lane_approval_preview or {},
        "reviewPackets": review_packets or {},
        "reviewEvidence": review_evidence or {},
        "reviewImport": review_import or {},
        "artifactManifest": artifact_manifest or {},
        "staticViewValidation": static_view_validation or {},
        "projectStatus": project_status or {},
        "confirmationImpact": confirmation_impact or {},
        "redlineActions": redline_actions or {},
        "manualReviewWorklist": manual_review_worklist or {},
        "nextActions": next_actions or {},
        "catalogueAudit": catalogue_audit or {},
        "catalogueSyncPreflight": catalogue_sync_preflight or {},
        "p2Formalize": p2_formalize or {},
        "ragSyncPlan": rag_sync_plan or {},
        "ragTextCoverage": rag_text_coverage or {},
        "ragExtractPlan": rag_extract_plan or {},
        "ragExtractPreflight": rag_extract_preflight or {},
        "ragExecutionPacket": rag_execution_packet or {},
        "byYear": dict(sorted(by_year.items())),
        "issueCounts": dict(issue_counts),
    }


def report_diagnostic_row(report: dict, issue: str) -> dict:
    return {
        "issue": issue,
        "year": report["year"],
        "date": report["date"],
        "month": report["month"],
        "broker": report["broker"],
        "broker_raw": report["brokerRaw"],
        "industry_l1": report["l1"],
        "industry_l2": report["l2"],
        "company": report["company"],
        "ticker": report["ticker"],
        "rating": report["rating"],
        "action": report["action"],
        "topic": report["topic"],
        "filename": report["filename"],
        "path": report["path"],
        "source_exists": int(report["sourceExists"]),
        "in_rag": int(report["inRag"]),
        "has_text": int(report["hasText"]),
        "has_summary": int(report["hasSummary"]),
        "page_count": report["pageCount"],
        "text_length": report["textLength"],
        "chunk_count": report["chunkCount"],
        "summary": report["summary"],
    }


def build_ticker_alias_rows(reports: list[dict]) -> tuple[list[dict], list[dict]]:
    grouped: dict[str, dict] = {}
    for report in reports:
        if "ticker_alias" not in report["issues"]:
            continue
        ticker = report["ticker"]
        if ticker not in grouped:
            grouped[ticker] = {
                "ticker": ticker,
                "reports": [],
                "aliases": Counter(),
                "industries": Counter(),
                "brokers": Counter(),
                "years": Counter(),
                "latest_date": "",
            }
        item = grouped[ticker]
        item["reports"].append(report)
        if report["company"]:
            item["aliases"][report["company"]] += 1
        item["industries"][report["l1"]] += 1
        item["brokers"][report["broker"]]+= 1
        item["years"][report["year"]] += 1
        if report["date"] > item["latest_date"]:
            item["latest_date"] = report["date"]

    aggregate_rows: list[dict] = []
    detail_rows: list[dict] = []
    for ticker, item in sorted(grouped.items()):
        aliases = item["aliases"]
        reports_for_ticker = sorted(item["reports"], key=lambda r: (r["date"], r["id"]), reverse=True)
        aggregate_rows.append(
            {
                "ticker": ticker,
                "report_count": len(reports_for_ticker),
                "alias_count": len(aliases),
                "primary_alias": aliases.most_common(1)[0][0] if aliases else "",
                "aliases": " | ".join(f"{name}({count})" for name, count in aliases.most_common()),
                "industries": " | ".join(f"{name}({count})" for name, count in item["industries"].most_common()),
                "brokers": " | ".join(f"{name}({count})" for name, count in item["brokers"].most_common(8)),
                "years": " | ".join(f"{name}({count})" for name, count in sorted(item["years"].items())),
                "latest_date": item["latest_date"],
                "sample_topics": " || ".join(report["topic"] or report["filename"] for report in reports_for_ticker[:5]),
                "sample_paths": " || ".join(report["path"] for report in reports_for_ticker[:5]),
            }
        )
        for report in reports_for_ticker:
            row = report_diagnostic_row(report, "ticker_alias")
            row["ticker_alias_count"] = report.get("tickerAliasCount", 0)
            row["ticker_aliases"] = report.get("tickerAliases", "")
            detail_rows.append(row)

    return aggregate_rows, detail_rows


def build_diagnostics(reports: list[dict], write_files: bool = True) -> dict:
    if write_files:
        DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)

    diagnostics: dict[str, dict] = {}
    for issue, definition in DIAGNOSTIC_DEFS.items():
        if issue == "ticker_alias":
            continue
        rows = [report_diagnostic_row(report, issue) for report in reports if issue in report["issues"]]
        path = DIAGNOSTICS_DIR / definition["filename"]
        if write_files:
            write_csv(path, rows, REPORT_DIAGNOSTIC_FIELDS)
        diagnostics[issue] = {
            "label": definition["label"],
            "description": definition["description"],
            "count": len(rows),
            "reportCount": len(rows),
            "file": f"diagnostics/{definition['filename']}",
        }

    alias_rows, alias_detail_rows = build_ticker_alias_rows(reports)
    alias_def = DIAGNOSTIC_DEFS["ticker_alias"]
    alias_path = DIAGNOSTICS_DIR / alias_def["aggregate_filename"]
    alias_detail_path = DIAGNOSTICS_DIR / alias_def["filename"]
    if write_files:
        write_csv(
            alias_path,
            alias_rows,
            [
                "ticker",
                "report_count",
                "alias_count",
                "primary_alias",
                "aliases",
                "industries",
                "brokers",
                "years",
                "latest_date",
                "sample_topics",
                "sample_paths",
            ],
        )
        write_csv(
            alias_detail_path,
            alias_detail_rows,
            REPORT_DIAGNOSTIC_FIELDS + ["ticker_alias_count", "ticker_aliases"],
        )

    diagnostics["ticker_alias"] = {
        "label": alias_def["label"],
        "description": alias_def["description"],
        "count": len(alias_rows),
        "reportCount": len(alias_detail_rows),
        "file": f"diagnostics/{alias_def['aggregate_filename']}",
        "detailFile": f"diagnostics/{alias_def['filename']}",
    }

    index_rows = []
    for issue, item in diagnostics.items():
        index_rows.append(
            {
                "issue": issue,
                "label": item["label"],
                "count": item["count"],
                "report_count": item["reportCount"],
                "file": item["file"],
                "detail_file": item.get("detailFile", ""),
                "description": item["description"],
            }
        )
    if write_files:
        write_csv(
            DIAGNOSTICS_DIR / "diagnostics_index.csv",
            index_rows,
            ["issue", "label", "count", "report_count", "file", "detail_file", "description"],
        )

    diagnostics["_index"] = {
        "label": "诊断索引",
        "count": len(index_rows),
        "file": "diagnostics/diagnostics_index.csv",
    }
    return diagnostics


HTML_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>外资研报库 Dashboard</title>
  <style>
    :root {
      --bg: #f5f6f3;
      --surface: #ffffff;
      --surface-2: #eef3ee;
      --ink: #20252b;
      --muted: #66717f;
      --faint: #8a94a1;
      --border: #d8ded7;
      --accent: #0f766e;
      --accent-2: #2563eb;
      --warn: #a16207;
      --danger: #be123c;
      --line: #1f2937;
      --shadow: 0 16px 38px rgba(32, 37, 43, 0.08);
    }

    * {
      box-sizing: border-box;
    }

    html {
      background: var(--bg);
      color: var(--ink);
      font-family: "Avenir Next", "Hiragino Sans GB", "PingFang SC", "Microsoft YaHei", sans-serif;
      font-size: 14px;
      letter-spacing: 0;
    }

    body {
      margin: 0;
      min-height: 100vh;
      background:
        linear-gradient(90deg, rgba(15, 118, 110, 0.05) 1px, transparent 1px),
        linear-gradient(180deg, rgba(32, 37, 43, 0.045) 1px, transparent 1px),
        var(--bg);
      background-size: 28px 28px;
    }

    button,
    input,
    select {
      font: inherit;
    }

    a {
      color: inherit;
      text-decoration: none;
    }

    .app {
      display: grid;
      grid-template-columns: 304px minmax(0, 1fr);
      min-height: 100vh;
    }

    aside {
      position: sticky;
      top: 0;
      height: 100vh;
      overflow: auto;
      border-right: 1px solid var(--border);
      background: rgba(255, 255, 255, 0.84);
      backdrop-filter: blur(14px);
      padding: 22px 18px;
    }

    main {
      min-width: 0;
      padding: 24px;
    }

    .brand {
      border-bottom: 2px solid var(--line);
      padding-bottom: 16px;
      margin-bottom: 18px;
    }

    .brand h1 {
      margin: 0;
      font-size: 24px;
      line-height: 1.1;
      font-weight: 800;
    }

    .brand p {
      margin: 10px 0 0;
      color: var(--muted);
      font-size: 13px;
      line-height: 1.5;
    }

    .filter-group {
      margin: 18px 0;
    }

    .filter-group label {
      display: block;
      color: var(--muted);
      font-size: 12px;
      font-weight: 700;
      margin: 0 0 7px;
    }

    .control,
    .select {
      width: 100%;
      min-height: 38px;
      border: 1px solid var(--border);
      border-radius: 7px;
      background: var(--surface);
      color: var(--ink);
      padding: 9px 10px;
      outline: none;
    }

    .control:focus,
    .select:focus {
      border-color: var(--accent);
      box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.12);
    }

    .segmented {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 6px;
    }

    .segmented button,
    .ghost-button,
    .table-button {
      border: 1px solid var(--border);
      border-radius: 7px;
      background: var(--surface);
      color: var(--ink);
      cursor: pointer;
      min-height: 36px;
      padding: 8px 10px;
    }

    .segmented button.active,
    .ghost-button.primary {
      background: var(--ink);
      color: #ffffff;
      border-color: var(--ink);
    }

    .ghost-button {
      width: 100%;
      margin-top: 8px;
      text-align: center;
    }

    .topbar {
      display: flex;
      align-items: flex-end;
      justify-content: space-between;
      gap: 18px;
      margin-bottom: 18px;
      border-bottom: 2px solid var(--line);
      padding-bottom: 16px;
    }

    .topbar h2 {
      margin: 0;
      font-size: 30px;
      line-height: 1.05;
      font-weight: 850;
    }

    .topbar .meta {
      color: var(--muted);
      margin-top: 8px;
      line-height: 1.5;
    }

    .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      justify-content: flex-end;
    }

    .metrics {
      display: grid;
      grid-template-columns: repeat(6, minmax(145px, 1fr));
      gap: 12px;
      margin-bottom: 14px;
    }

    .metric {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 14px;
      min-height: 90px;
      box-shadow: var(--shadow);
    }

    .metric .label {
      color: var(--muted);
      font-size: 12px;
      font-weight: 700;
    }

    .metric .value {
      margin-top: 8px;
      font-size: 28px;
      line-height: 1;
      font-weight: 850;
    }

    .metric .note {
      margin-top: 9px;
      color: var(--faint);
      font-size: 12px;
    }

    .layout-grid {
      display: grid;
      grid-template-columns: minmax(0, 1.3fr) minmax(340px, 0.7fr);
      gap: 14px;
      align-items: start;
    }

    .panel {
      background: rgba(255, 255, 255, 0.9);
      border: 1px solid var(--border);
      border-radius: 8px;
      box-shadow: var(--shadow);
      margin-bottom: 14px;
      overflow: hidden;
    }

    .panel-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      border-bottom: 1px solid var(--border);
      padding: 13px 14px;
    }

    .panel-header h3 {
      margin: 0;
      font-size: 15px;
      line-height: 1.2;
    }

    .panel-header span {
      color: var(--muted);
      font-size: 12px;
    }

    .panel-body {
      padding: 14px;
      min-width: 0;
    }

    .bars {
      display: grid;
      gap: 9px;
    }

    .bar-row {
      display: grid;
      grid-template-columns: minmax(120px, 190px) minmax(0, 1fr) 72px;
      gap: 10px;
      align-items: center;
    }

    .bar-label {
      overflow: hidden;
      white-space: nowrap;
      text-overflow: ellipsis;
      color: var(--ink);
      font-weight: 650;
    }

    .bar-track {
      height: 10px;
      background: var(--surface-2);
      border-radius: 999px;
      overflow: hidden;
      border: 1px solid rgba(15, 118, 110, 0.14);
    }

    .bar-fill {
      height: 100%;
      background: linear-gradient(90deg, var(--accent), var(--accent-2));
      border-radius: inherit;
      min-width: 2px;
    }

    .bar-value {
      color: var(--muted);
      text-align: right;
      font-variant-numeric: tabular-nums;
    }

    .chips {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }

    .diagnostic-grid {
      display: grid;
      gap: 10px;
    }

    .diagnostic-card {
      border: 1px solid var(--border);
      border-radius: 8px;
      background: var(--surface);
      padding: 11px;
    }

    .diagnostic-card.active {
      border-color: var(--accent);
      box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.1);
    }

    .diagnostic-title {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
      font-weight: 780;
      line-height: 1.25;
    }

    .diagnostic-count {
      color: var(--accent);
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .diagnostic-desc {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.5;
      margin-top: 6px;
    }

    .mini-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 9px;
    }

    .health-overview {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 12px;
    }

    .health-item {
      border: 1px solid var(--border);
      border-radius: 8px;
      background: var(--surface);
      padding: 12px;
      min-height: 82px;
    }

    .health-item.ok {
      border-color: rgba(15, 118, 110, 0.28);
      background: rgba(15, 118, 110, 0.05);
    }

    .health-item.warn {
      border-color: rgba(161, 98, 7, 0.28);
      background: rgba(161, 98, 7, 0.08);
    }

    .health-item.fail {
      border-color: rgba(190, 18, 60, 0.26);
      background: rgba(190, 18, 60, 0.07);
    }

    .health-label {
      color: var(--muted);
      font-size: 12px;
      font-weight: 780;
    }

    .health-value {
      margin-top: 7px;
      font-size: 22px;
      line-height: 1;
      font-weight: 850;
      font-variant-numeric: tabular-nums;
    }

    .health-note {
      color: var(--faint);
      font-size: 12px;
      line-height: 1.45;
      margin-top: 8px;
    }

    .health-checks {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
    }

    .health-check {
      display: grid;
      grid-template-columns: auto minmax(0, 1fr);
      gap: 8px;
      align-items: start;
      border-top: 1px solid var(--border);
      padding-top: 9px;
      min-width: 0;
    }

    .status-badge {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-width: 42px;
      min-height: 22px;
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 2px 7px;
      font-size: 11px;
      font-weight: 850;
      font-variant-numeric: tabular-nums;
    }

    .status-badge.ok {
      color: var(--accent);
      border-color: rgba(15, 118, 110, 0.32);
      background: rgba(15, 118, 110, 0.08);
    }

    .status-badge.warn {
      color: var(--warn);
      border-color: rgba(161, 98, 7, 0.30);
      background: rgba(161, 98, 7, 0.09);
    }

    .status-badge.fail {
      color: var(--danger);
      border-color: rgba(190, 18, 60, 0.28);
      background: rgba(190, 18, 60, 0.08);
    }

    .health-check-name {
      overflow-wrap: anywhere;
      font-weight: 760;
      line-height: 1.3;
    }

    .health-check-detail {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
      margin-top: 3px;
      overflow-wrap: anywhere;
    }

    .candidate-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 12px;
      min-width: 0;
    }

    .candidate-card {
      border: 1px solid var(--border);
      border-radius: 8px;
      background: var(--surface);
      padding: 11px;
      min-width: 0;
    }

    .candidate-title {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
      font-weight: 780;
      line-height: 1.25;
      min-width: 0;
      overflow-wrap: anywhere;
    }

    .candidate-count {
      color: var(--accent-2);
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .candidate-desc {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
      margin-top: 6px;
      overflow-wrap: anywhere;
    }

    .candidate-readiness {
      border: 1px solid var(--border);
      border-radius: 8px;
      background: var(--paper);
      padding: 10px 11px;
      margin-bottom: 12px;
      min-width: 0;
    }

    .candidate-readiness-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      font-weight: 780;
      line-height: 1.3;
    }

    .candidate-readiness-note {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
      margin-top: 6px;
      overflow-wrap: anywhere;
    }

    .candidate-list {
      display: grid;
      gap: 8px;
    }

    .candidate-row {
      border-top: 1px solid var(--border);
      padding-top: 9px;
    }

    .candidate-row-title {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
      font-weight: 760;
      line-height: 1.35;
    }

    .candidate-row-title span {
      color: var(--accent-2);
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .candidate-row-meta {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
      margin-top: 4px;
      overflow-wrap: anywhere;
    }

    .chip {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      min-height: 30px;
      border: 1px solid var(--border);
      background: var(--surface);
      border-radius: 999px;
      padding: 5px 10px;
      cursor: pointer;
      color: var(--ink);
    }

    .chip strong {
      font-variant-numeric: tabular-nums;
    }

    .chip.active {
      color: #ffffff;
      background: var(--accent);
      border-color: var(--accent);
    }

    .list {
      display: grid;
      gap: 10px;
    }

    .list-item {
      border-bottom: 1px solid var(--border);
      padding-bottom: 10px;
    }

    .list-item:last-child {
      border-bottom: 0;
      padding-bottom: 0;
    }

    .list-title {
      font-weight: 760;
      line-height: 1.35;
    }

    .list-meta {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.5;
      margin-top: 4px;
    }

    .table-wrap {
      overflow: auto;
    }

    table {
      width: 100%;
      border-collapse: collapse;
      min-width: 1240px;
    }

    th,
    td {
      padding: 10px 11px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      vertical-align: top;
    }

    th {
      position: sticky;
      top: 0;
      z-index: 1;
      background: #f1f4f0;
      color: var(--muted);
      font-size: 12px;
      font-weight: 800;
    }

    td {
      background: rgba(255, 255, 255, 0.8);
    }

    tbody tr:hover td {
      background: #f7fbf7;
    }

    .title-cell {
      max-width: 430px;
      line-height: 1.45;
      font-weight: 700;
    }

    .summary-preview {
      margin-top: 7px;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.55;
      font-weight: 500;
    }

    .status-cell {
      min-width: 118px;
    }

    .muted {
      color: var(--muted);
    }

    .tag {
      display: inline-block;
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 2px 7px;
      color: var(--muted);
      font-size: 12px;
      margin: 2px 3px 2px 0;
      white-space: nowrap;
    }

    .tag.warn {
      color: var(--warn);
      border-color: rgba(161, 98, 7, 0.28);
      background: rgba(161, 98, 7, 0.08);
    }

    .tag.danger {
      color: var(--danger);
      border-color: rgba(190, 18, 60, 0.25);
      background: rgba(190, 18, 60, 0.07);
    }

    .table-actions {
      display: flex;
      gap: 6px;
      white-space: nowrap;
    }

    .table-button {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-width: 54px;
      min-height: 30px;
      padding: 5px 8px;
      font-size: 12px;
    }

    .table-button:hover,
    .ghost-button:hover,
    .segmented button:hover,
    .chip:hover {
      border-color: var(--accent);
    }

    .pager {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 14px;
      border-top: 1px solid var(--border);
      background: #fbfcfa;
    }

    .pager .buttons {
      display: flex;
      gap: 8px;
    }

    .empty {
      padding: 28px;
      color: var(--muted);
      text-align: center;
    }

    .two-col {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 14px;
    }

    @media (max-width: 1160px) {
      .app {
        grid-template-columns: 1fr;
      }

      aside {
        position: relative;
        height: auto;
        border-right: 0;
        border-bottom: 1px solid var(--border);
      }

      main {
        padding: 18px;
      }

      .metrics,
      .layout-grid,
      .health-overview,
      .health-checks,
      .candidate-grid,
      .two-col {
        grid-template-columns: 1fr;
      }
    }

    @media (max-width: 720px) {
      .topbar {
        align-items: stretch;
        flex-direction: column;
      }

      .topbar h2 {
        font-size: 24px;
      }

      .toolbar {
        justify-content: stretch;
      }

      .toolbar .ghost-button {
        width: auto;
        flex: 1;
      }

      .bar-row {
        grid-template-columns: 1fr;
        gap: 5px;
      }

      .bar-value {
        text-align: left;
      }
    }
  </style>
</head>
<body>
  <div class="app">
    <aside>
      <div class="brand">
        <h1>外资研报库</h1>
        <p>本地静态 Dashboard · JSONL 分类主源 · 只读接入 RAG 状态</p>
      </div>

      <div class="filter-group">
        <label for="searchBox">搜索</label>
        <input id="searchBox" class="control" type="search" placeholder="标题、公司、ticker、券商">
      </div>

      <div class="filter-group">
        <label>年份</label>
        <div class="segmented" id="yearButtons"></div>
      </div>

      <div class="filter-group">
        <label for="monthSelect">月份</label>
        <select id="monthSelect" class="select"></select>
      </div>

      <div class="filter-group">
        <label for="l1Select">一级行业</label>
        <select id="l1Select" class="select"></select>
      </div>

      <div class="filter-group">
        <label for="l2Select">二级行业</label>
        <select id="l2Select" class="select"></select>
      </div>

      <div class="filter-group">
        <label for="brokerSelect">券商</label>
        <select id="brokerSelect" class="select"></select>
      </div>

      <div class="filter-group">
        <label for="ratingSelect">评级</label>
        <select id="ratingSelect" class="select"></select>
      </div>

      <div class="filter-group">
        <label for="qualitySelect">诊断</label>
        <select id="qualitySelect" class="select">
          <option value="all">全部记录</option>
          <option value="unclassified">未分类</option>
          <option value="missing_date">缺日期</option>
          <option value="date_out_of_year">日期越界</option>
          <option value="company_noise">公司名疑似噪声</option>
          <option value="short_title">短标题/弱标题</option>
          <option value="ticker_without_company">有 ticker 无公司名</option>
          <option value="missing_file">源 PDF 缺失</option>
          <option value="ticker_alias">同 ticker 多别名</option>
        </select>
      </div>

      <div class="filter-group">
        <label for="ragSelect">RAG 状态</label>
        <select id="ragSelect" class="select">
          <option value="all">全部状态</option>
          <option value="in_rag">已入 RAG 库</option>
          <option value="not_in_rag">未入 RAG 库</option>
          <option value="with_text">已提取全文</option>
          <option value="without_text">未提取全文</option>
          <option value="with_summary">已有摘要</option>
          <option value="without_summary">无摘要</option>
          <option value="image_pdf">疑似图片 PDF</option>
          <option value="missing_file">源 PDF 缺失</option>
        </select>
      </div>

      <div class="filter-group">
        <label for="sortSelect">排序</label>
        <select id="sortSelect" class="select">
          <option value="date_desc">日期从新到旧</option>
          <option value="date_asc">日期从旧到新</option>
          <option value="industry">行业</option>
          <option value="broker">券商</option>
          <option value="company">公司/ticker</option>
        </select>
      </div>

      <button class="ghost-button" id="resetButton">重置筛选</button>
      <button class="ghost-button primary" id="exportButton">导出当前结果 CSV</button>
    </aside>

    <main>
      <section class="topbar">
        <div>
          <h2>分类浏览工作台</h2>
          <div class="meta" id="buildMeta"></div>
        </div>
        <div class="toolbar">
          <button class="ghost-button" id="focusUnclassified">看未分类</button>
          <button class="ghost-button" id="focusCompanyNoise">看公司噪声</button>
          <button class="ghost-button" id="focusSummaries">看已有摘要</button>
        </div>
      </section>

      <section class="metrics" id="metrics"></section>

      <section class="panel">
        <div class="panel-header">
          <h3>库健康</h3>
          <span id="healthScope"></span>
        </div>
        <div class="panel-body">
          <div class="health-overview" id="healthOverview"></div>
          <div class="health-checks" id="healthChecks"></div>
          <div class="mini-actions" id="healthActions"></div>
        </div>
      </section>

      <section class="layout-grid">
        <div>
          <div class="panel">
            <div class="panel-header">
              <h3>行业分布</h3>
              <span id="industryScope"></span>
            </div>
            <div class="panel-body">
              <div class="bars" id="industryBars"></div>
            </div>
          </div>

          <div class="two-col">
            <div class="panel">
              <div class="panel-header">
                <h3>月份分布</h3>
                <span>按当前筛选</span>
              </div>
              <div class="panel-body">
                <div class="bars" id="monthBars"></div>
              </div>
            </div>
          <div class="panel">
            <div class="panel-header">
              <h3>券商分布</h3>
              <span>Top 12</span>
              </div>
              <div class="panel-body">
                <div class="bars" id="brokerBars"></div>
              </div>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h3>RAG 处理状态</h3>
              <span id="ragScope"></span>
            </div>
            <div class="panel-body">
              <div class="bars" id="ragBars"></div>
            </div>
          </div>
        </div>

        <div>
          <div class="panel">
            <div class="panel-header">
              <h3>诊断工作流</h3>
              <span>筛选 / CSV</span>
            </div>
            <div class="panel-body">
              <div class="diagnostic-grid" id="diagnosticWorkflow"></div>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h3>规则候选</h3>
              <span id="ruleCandidateScope"></span>
            </div>
            <div class="panel-body">
              <div class="mini-actions" id="ruleCandidateActions"></div>
              <div class="candidate-readiness" id="p2RulePlanStatus"></div>
              <div class="candidate-readiness" id="reviewPacketStatus"></div>
              <div class="candidate-grid" id="ruleCandidateFiles"></div>
              <div class="candidate-list" id="ruleCandidateTop"></div>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h3>质量诊断</h3>
              <span>点击切换筛选</span>
            </div>
            <div class="panel-body">
              <div class="chips" id="qualityChips"></div>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h3>重点公司 / ticker</h3>
              <span>Top 10</span>
            </div>
            <div class="panel-body">
              <div class="list" id="companyList"></div>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h3>最新报告</h3>
              <span>当前筛选</span>
            </div>
            <div class="panel-body">
              <div class="list" id="recentList"></div>
            </div>
          </div>

          <div class="panel">
            <div class="panel-header">
              <h3>摘要预览</h3>
              <span>真实 RAG 摘要</span>
            </div>
            <div class="panel-body">
              <div class="list" id="summaryList"></div>
            </div>
          </div>
        </div>
      </section>

      <section class="panel">
        <div class="panel-header">
          <h3>研报列表</h3>
          <span id="resultCount"></span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>日期</th>
                <th>券商</th>
                <th>行业</th>
                <th>公司 / ticker</th>
                <th>评级</th>
                <th>标题</th>
                <th>处理</th>
                <th>诊断</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody id="reportRows"></tbody>
          </table>
        </div>
        <div class="pager">
          <div id="pageInfo"></div>
          <div class="buttons">
            <button class="table-button" id="prevPage">上一页</button>
            <button class="table-button" id="nextPage">下一页</button>
          </div>
        </div>
      </section>
    </main>
  </div>

  <script id="report-data" type="application/json">__REPORT_DATA__</script>
  <script id="build-data" type="application/json">__BUILD_META__</script>
  <script>
    const REPORTS = JSON.parse(document.getElementById("report-data").textContent);
    const BUILD = JSON.parse(document.getElementById("build-data").textContent);
    const ISSUE_LABELS = {
      unclassified: "未分类",
      missing_date: "缺日期",
      date_out_of_year: "日期越界",
      company_noise: "公司名疑似噪声",
      short_title: "短标题/弱标题",
      ticker_without_company: "有 ticker 无公司名",
      missing_file: "源 PDF 缺失",
      ticker_alias: "同 ticker 多别名"
    };

    const DIAGNOSTIC_ORDER = [
      "unclassified",
      "short_title",
      "company_noise",
      "ticker_without_company",
      "date_out_of_year",
      "ticker_alias"
    ];

    const RAG_LABELS = {
      in_rag: "已入 RAG 库",
      not_in_rag: "未入 RAG 库",
      with_text: "已提取全文",
      without_text: "未提取全文",
      with_summary: "已有摘要",
      without_summary: "无摘要",
      image_pdf: "疑似图片 PDF",
      missing_file: "源 PDF 缺失"
    };

    const RULE_CANDIDATE_ISSUES = {
      unclassified_keyword: "unclassified",
      unclassified_keyword_candidates: "unclassified",
      ticker_without_company: "ticker_without_company",
      ticker_company_candidates: "ticker_without_company",
      company_alias: "ticker_alias",
      company_alias_candidates: "ticker_alias",
      company_noise: "company_noise",
      company_noise_candidates: "company_noise",
      short_title: "short_title",
      short_title_candidates: "short_title",
      date_out_of_year: "date_out_of_year",
      date_repair_candidates: "date_out_of_year"
    };

    const state = {
      query: "",
      year: "all",
      month: "all",
      l1: "all",
      l2: "all",
      broker: "all",
      rating: "all",
      quality: "all",
      rag: "all",
      sort: "date_desc",
      page: 1,
      pageSize: 50
    };

    for (const report of REPORTS) {
      report.searchText = [
        report.topic,
        report.company,
        report.ticker,
        report.broker,
        report.l1,
        report.l2,
        report.filename,
        report.summary
      ].join(" ").toLowerCase();
    }

    function $(id) {
      return document.getElementById(id);
    }

    function fmt(n) {
      return Number(n || 0).toLocaleString("zh-CN");
    }

    function esc(value) {
      return String(value ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#039;");
    }

    function uniqueValues(key, source = REPORTS) {
      return [...new Set(source.map((report) => report[key]).filter(Boolean))]
        .sort((a, b) => String(a).localeCompare(String(b), "zh-CN"));
    }

    function fillSelect(id, values, allLabel, currentValue) {
      const el = $(id);
      const html = [`<option value="all">${esc(allLabel)}</option>`]
        .concat(values.map((value) => `<option value="${esc(value)}">${esc(value)}</option>`))
        .join("");
      el.innerHTML = html;
      el.value = values.includes(currentValue) ? currentValue : "all";
    }

    function initFilters() {
      $("yearButtons").innerHTML = [
        ["all", "全部"],
        ...uniqueValues("year").map((year) => [year, `${year} 年`])
      ].map(([value, label]) => `<button data-year="${value}">${label}</button>`).join("");

      fillSelect("monthSelect", uniqueValues("month"), "全部月份", state.month);
      fillSelect("l1Select", uniqueValues("l1"), "全部行业", state.l1);
      refreshL2Select();
      fillSelect("brokerSelect", uniqueValues("broker"), "全部券商", state.broker);
      fillSelect("ratingSelect", uniqueValues("rating"), "全部评级", state.rating);
      markYearButtons();
    }

    function refreshL2Select() {
      const scoped = REPORTS.filter((report) => {
        if (state.year !== "all" && report.year !== state.year) return false;
        if (state.l1 !== "all" && report.l1 !== state.l1) return false;
        return true;
      });
      fillSelect("l2Select", uniqueValues("l2", scoped), "全部子行业", state.l2);
      state.l2 = $("l2Select").value;
    }

    function markYearButtons() {
      document.querySelectorAll("#yearButtons button").forEach((button) => {
        button.classList.toggle("active", button.dataset.year === state.year);
      });
    }

    function setFilter(key, value) {
      state[key] = value;
      state.page = 1;
      if (key === "year" || key === "l1") {
        refreshL2Select();
      }
      if (key === "year") markYearButtons();
      render();
    }

    function focusQuality(issue) {
      if (!issue) return;
      $("qualitySelect").value = issue;
      setFilter("quality", issue);
      $("resultCount").scrollIntoView({ behavior: "smooth", block: "center" });
    }

    function focusCandidate(issue, query) {
      const cleanQuery = String(query || "").trim();
      state.query = cleanQuery.toLowerCase();
      $("searchBox").value = cleanQuery;
      if (issue) {
        state.quality = issue;
        $("qualitySelect").value = issue;
      }
      state.page = 1;
      render();
      $("resultCount").scrollIntoView({ behavior: "smooth", block: "center" });
    }

    function matches(report) {
      if (state.query && !report.searchText.includes(state.query)) return false;
      if (state.year !== "all" && report.year !== state.year) return false;
      if (state.month !== "all" && report.month !== state.month) return false;
      if (state.l1 !== "all" && report.l1 !== state.l1) return false;
      if (state.l2 !== "all" && report.l2 !== state.l2) return false;
      if (state.broker !== "all" && report.broker !== state.broker) return false;
      if (state.rating !== "all" && report.rating !== state.rating) return false;
      if (state.quality !== "all" && !report.issues.includes(state.quality)) return false;
      if (state.rag !== "all" && !matchesRag(report, state.rag)) return false;
      return true;
    }

    function matchesRag(report, filter) {
      if (filter === "in_rag") return report.inRag;
      if (filter === "not_in_rag") return !report.inRag;
      if (filter === "with_text") return report.hasText;
      if (filter === "without_text") return !report.hasText;
      if (filter === "with_summary") return report.hasSummary;
      if (filter === "without_summary") return !report.hasSummary;
      if (filter === "image_pdf") return report.isImagePdf;
      if (filter === "missing_file") return !report.sourceExists;
      return true;
    }

    function sortReports(items) {
      const sorted = [...items];
      const dateKey = (report) => report.date || "0000-00-00";
      sorted.sort((a, b) => {
        if (state.sort === "date_asc") return dateKey(a).localeCompare(dateKey(b)) || a.id - b.id;
        if (state.sort === "industry") return `${a.l1}/${a.l2}/${dateKey(b)}`.localeCompare(`${b.l1}/${b.l2}/${dateKey(a)}`, "zh-CN");
        if (state.sort === "broker") return `${a.broker}/${dateKey(b)}`.localeCompare(`${b.broker}/${dateKey(a)}`, "zh-CN");
        if (state.sort === "company") return `${a.ticker || a.company || "~"}/${dateKey(b)}`.localeCompare(`${b.ticker || b.company || "~"}/${dateKey(a)}`, "zh-CN");
        return dateKey(b).localeCompare(dateKey(a)) || a.id - b.id;
      });
      return sorted;
    }

    function currentRows() {
      return sortReports(REPORTS.filter(matches));
    }

    function classifiedCount(rows) {
      return rows.filter((report) => report.l1 !== "其他").length;
    }

    function metricHtml(label, value, note) {
      return `<div class="metric"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div><div class="note">${esc(note)}</div></div>`;
    }

    function statusClass(status) {
      return ["ok", "warn", "fail"].includes(status) ? status : "warn";
    }

    function statusText(status) {
      if (status === "ok") return "OK";
      if (status === "warn") return "WARN";
      if (status === "fail") return "FAIL";
      return "NA";
    }

    function healthItemHtml(status, label, value, note) {
      const cls = statusClass(status);
      return `
        <div class="health-item ${cls}">
          <div class="health-label">${esc(label)}</div>
          <div class="health-value">${esc(value)}</div>
          <div class="health-note">${esc(note)}</div>
        </div>
      `;
    }

    function protectedShaAudit(refreshPayload) {
      const before = refreshPayload?.before?.protected_files || {};
      const after = refreshPayload?.after?.protected_files || {};
      const paths = Array.from(new Set([...Object.keys(before), ...Object.keys(after)]));
      const validSha = (value) => /^[0-9a-f]{64}$/i.test(String(value || ""));
      const stats = paths.reduce((acc, path) => {
        const b = before[path] || {};
        const a = after[path] || {};
        acc.existsRows += b.exists === true && a.exists === true ? 1 : 0;
        acc.sameRows += JSON.stringify(b) === JSON.stringify(a) ? 1 : 0;
        acc.shaRows += validSha(b.sha256) && validSha(a.sha256) ? 1 : 0;
        return acc;
      }, { rows: paths.length, existsRows: 0, sameRows: 0, shaRows: 0 });
      stats.changed = refreshPayload?.protected_file_changed === true;
      stats.ok = stats.rows > 0 && !stats.changed && stats.existsRows === stats.rows && stats.sameRows === stats.rows && stats.shaRows === stats.rows;
      return stats;
    }

    function outputRelative(path) {
      return String(path || "").replace(/^output\//, "");
    }

    function renderHealth() {
      const health = BUILD.health || {};
      if (!health.available) {
        $("healthScope").textContent = "未生成";
        $("healthOverview").innerHTML = healthItemHtml("warn", "健康报告", "未生成", health.error || health.path || "output/health/library_health.json");
        $("healthChecks").innerHTML = "";
        $("healthActions").innerHTML = "";
        return;
      }

      const checks = health.checks || [];
      const overall = health.fail ? "fail" : (health.warn ? "warn" : "ok");
      const pdfTotal = Number(health.pdf_counts?.total || 0);
      const metaCounts = health.metadata_counts || {};
      const metadataTotal = Object.values(metaCounts).reduce((sum, value) => sum + Number(value || 0), 0);
      const outputDb = health.output_vs_db || {};
      const db = health.db || {};
      const changed = Number(outputDb.changed_records || 0);
      const industryChanged = Number(outputDb.industry_changed_records || 0);
      const dbRecords = Number(db.records || 0);
      const dbText = Number(db.has_text || 0);
      const coverage = dbRecords ? `${(dbText / dbRecords * 100).toFixed(1)}%` : "0.0%";
      const manifest = BUILD.artifactManifest || {};
      const staticViews = BUILD.staticViewValidation || {};
      const projectStatus = BUILD.projectStatus || {};
      const confirmationImpact = BUILD.confirmationImpact || {};
      const redlineActions = BUILD.redlineActions || {};
      const manualReview = BUILD.manualReviewWorklist || {};
      const nextActions = BUILD.nextActions || {};
      const catalogueAudit = BUILD.catalogueAudit || {};
      const catalogueSync = BUILD.catalogueSyncPreflight || {};
      const ragSync = BUILD.ragSyncPlan || {};
      const ragCoverage = BUILD.ragTextCoverage || {};
      const ragExtract = BUILD.ragExtractPlan || {};
      const ragPreflight = BUILD.ragExtractPreflight || {};
      const ragExecution = BUILD.ragExecutionPacket || {};
      const p2Formalize = BUILD.p2Formalize || {};
      const reviewImport = BUILD.reviewImport || {};
      const refreshPayload = health.refresh?.payload || {};
      const protectedAudit = protectedShaAudit(refreshPayload);
      const libAdoption = health.lib_adoption || {};

      $("healthScope").textContent = `检查时间 ${esc(health.generated_at || "未知")} · ${fmt(health.ok)} OK / ${fmt(health.warn)} WARN / ${fmt(health.fail)} FAIL`;
      $("healthOverview").innerHTML = [
        healthItemHtml(overall, "检查状态", statusText(overall), `${fmt(health.checkRows || checks.length)} 项检查`),
        healthItemHtml(pdfTotal === metadataTotal ? "ok" : "fail", "PDF / metadata", `${fmt(pdfTotal)} / ${fmt(metadataTotal)}`, "原始文件与正式 JSONL"),
        healthItemHtml(changed ? "warn" : "ok", "Output vs DB", fmt(changed), `${fmt(industryChanged)} 条行业变化`),
        protectedAudit.rows ? healthItemHtml(
          protectedAudit.ok ? "ok" : "fail",
          "Protected SHA",
          `${fmt(protectedAudit.sameRows)} / ${fmt(protectedAudit.rows)}`,
          `${fmt(protectedAudit.shaRows)} SHA / changed=${protectedAudit.changed ? "yes" : "no"}`
        ) : "",
        libAdoption.required_files ? healthItemHtml(
          (libAdoption.violation_count || libAdoption.missing_required_count || libAdoption.parse_error_count) ? "fail" : "ok",
          "Lib adoption",
          `${fmt(libAdoption.allowed_local_helper_count || 0)} allowed`,
          `${fmt(libAdoption.violation_count || 0)} violations / ${fmt(libAdoption.scanned_root_python_files || 0)} scripts`
        ) : "",
        p2Formalize.available ? healthItemHtml(
          (p2Formalize.changedRecords || p2Formalize.sourceVsDbMismatches) ? "warn" : "ok",
          "P2 正稿化",
          p2Formalize.status || "missing",
          `${fmt(p2Formalize.changedRecords || 0)} 条待提升`
        ) : "",
        reviewImport.available ? healthItemHtml(
          reviewImport.issueRows ? "warn" : "ok",
          "决策导入",
          reviewImport.status || "missing",
          `${fmt(reviewImport.issueRows || 0)} 个问题`
        ) : "",
        ragSync.available ? healthItemHtml(ragSync.updateRows ? "warn" : "ok", "DB sync plan", fmt(ragSync.updateRows || 0), `${fmt(ragSync.classificationChangeRows || 0)} 分类变化`) : "",
        ragCoverage.available ? healthItemHtml(ragCoverage.withoutText ? "warn" : "ok", "RAG coverage plan", fmt(ragCoverage.withoutText || 0), `${fmt(ragCoverage.priorityQueueRows || 0)} 优先队列`) : "",
        ragExtract.available ? healthItemHtml("warn", "RAG extract plan", `${fmt(ragExtract.next2026Rows || 0)} / ${fmt(ragExtract.next2025Rows || 0)}`, "下一批 2026 / 2025") : "",
        ragPreflight.available ? healthItemHtml(
          ragPreflight.guardFailRows ? "fail" : (ragPreflight.guardWarnRows ? "warn" : "ok"),
          "RAG preflight",
          `${fmt(ragPreflight.candidateRows || 0)} rows`,
          `${fmt(ragPreflight.issueRows || 0)} issues`
        ) : "",
        ragExecution.available ? healthItemHtml(
          ragExecution.guardFailRows ? "fail" : (ragExecution.guardWarnRows ? "warn" : "ok"),
          "RAG execution",
          ragExecution.status || "missing",
          `${fmt(ragExecution.expectedAttemptRows || 0)} attempt cap`
        ) : "",
        staticViews.available ? healthItemHtml(
          staticViews.failRows ? "fail" : (staticViews.warnRows ? "warn" : "ok"),
          "Static views",
          `${fmt(staticViews.checkRows || 0)} checks`,
          `${fmt(staticViews.failRows || 0)} fail`
        ) : "",
        projectStatus.available ? healthItemHtml(
          projectStatus.failRows ? "fail" : (projectStatus.confirmationRows ? "warn" : "ok"),
          "Project status",
          `${fmt(projectStatus.scorecardRows || 0)} checks`,
          `${fmt(projectStatus.confirmationRows || 0)} confirm / ${fmt(projectStatus.roadmapRows || 0)} roadmap`
        ) : "",
        confirmationImpact.available ? healthItemHtml(
          confirmationImpact.failRows || confirmationImpact.guardFailRows ? "fail" : (confirmationImpact.confirmationRows ? "warn" : "ok"),
          "Confirmation impact",
          `${fmt(confirmationImpact.actionRows || 0)} actions`,
          `${fmt(confirmationImpact.guardWarnRows || 0)} warn / ${fmt(confirmationImpact.guardFailRows || 0)} fail`
        ) : "",
        redlineActions.available ? healthItemHtml(
          redlineActions.guardFailRows || redlineActions.blockedRows ? "fail" : (redlineActions.actionRows ? "warn" : "ok"),
          "Redline actions",
          `${fmt(redlineActions.readyToConfirmRows || 0)} / ${fmt(redlineActions.actionRows || 0)}`,
          `${fmt(redlineActions.writeCommandRows || 0)} write cmds / ${fmt(redlineActions.guardFailRows || 0)} fail`
        ) : "",
        manualReview.available ? healthItemHtml(
          manualReview.failRows ? "fail" : (manualReview.worklistRows ? "warn" : "ok"),
          "Manual review",
          `${fmt(manualReview.worklistRows || 0)} rows`,
          `${fmt(manualReview.uniqueReviewIds || 0)} unique / ${fmt(manualReview.nonLowRows || 0)} non-low`
        ) : "",
        nextActions.available ? healthItemHtml(
          nextActions.failRows || nextActions.blockedRows ? "fail" : (nextActions.requiresConfirmationRows || nextActions.manualReviewRows ? "warn" : "ok"),
          "Next actions",
          `${fmt(nextActions.actionRows || 0)} actions`,
          `${fmt(nextActions.requiresConfirmationRows || 0)} confirm / ${fmt(nextActions.manualReviewRows || 0)} review`
        ) : "",
        catalogueAudit.available ? healthItemHtml(
          catalogueAudit.failRows || catalogueAudit.sourceMissingRows ? "fail" : (catalogueAudit.missingLinks || catalogueAudit.conflictLinks ? "warn" : "ok"),
          "Catalogue",
          fmt(catalogueAudit.missingLinks || 0),
          `${fmt(catalogueAudit.conflictLinks || 0)} conflicts / ${fmt(catalogueAudit.existingCorrectLinks || 0)} linked`
        ) : "",
        catalogueSync.available ? healthItemHtml(
          catalogueSync.guardFailRows ? "fail" : (catalogueSync.plannedLinkRows ? "warn" : "ok"),
          "Catalogue sync",
          catalogueSync.status || "missing",
          `${fmt(catalogueSync.plannedLinkRows || 0)} links / ${fmt(catalogueSync.guardFailRows || 0)} fail`
        ) : "",
        healthItemHtml(dbText < dbRecords ? "warn" : "ok", "RAG 正文覆盖", `${fmt(dbText)} / ${fmt(dbRecords)}`, coverage),
        manifest.available ? healthItemHtml(manifest.missingCount ? "warn" : "ok", "产物清单", `${fmt(manifest.existingCount)} / ${fmt(manifest.artifactCount)}`, `${fmt(manifest.missingCount)} 缺失`) : "",
      ].join("");

      $("healthChecks").innerHTML = checks.map((check) => {
        const cls = statusClass(check.status);
        return `
          <div class="health-check">
            <span class="status-badge ${cls}">${statusText(check.status)}</span>
            <div>
              <div class="health-check-name">${esc(check.name)}</div>
              <div class="health-check-detail">${esc(check.detail)}</div>
            </div>
          </div>
        `;
      }).join("");

      const sampleFile = outputRelative(outputDb.sample_file || "");
      $("healthActions").innerHTML = [
        health.path ? `<a class="table-button" href="${esc(health.path)}" target="_blank" rel="noreferrer">JSON</a>` : "",
        `<a class="table-button" href="health/library_health.md" target="_blank" rel="noreferrer">报告</a>`,
        `<a class="table-button" href="health/library_health_checks.csv" download>检查CSV</a>`,
        manifest.manifestMd ? `<a class="table-button" href="${esc(manifest.manifestMd)}" target="_blank" rel="noreferrer">产物清单</a>` : "",
        manifest.manifestCsv ? `<a class="table-button" href="${esc(manifest.manifestCsv)}" download>清单CSV</a>` : "",
        staticViews.reportFile ? `<a class="table-button" href="${esc(staticViews.reportFile)}" target="_blank" rel="noreferrer">静态页验证</a>` : "",
        staticViews.checksFile ? `<a class="table-button" href="${esc(staticViews.checksFile)}" download>静态页检查</a>` : "",
        staticViews.readinessFile ? `<a class="table-button" href="${esc(staticViews.readinessFile)}" target="_blank" rel="noreferrer">静态页JSON</a>` : "",
        projectStatus.htmlFile ? `<a class="table-button" href="${esc(projectStatus.htmlFile)}" target="_blank" rel="noreferrer">项目状态</a>` : "",
        projectStatus.reportFile ? `<a class="table-button" href="${esc(projectStatus.reportFile)}" target="_blank" rel="noreferrer">状态报告</a>` : "",
        projectStatus.scorecardFile ? `<a class="table-button" href="${esc(projectStatus.scorecardFile)}" download>状态CSV</a>` : "",
        projectStatus.roadmapFile ? `<a class="table-button" href="${esc(projectStatus.roadmapFile)}" download>Roadmap</a>` : "",
        projectStatus.confirmationsFile ? `<a class="table-button" href="${esc(projectStatus.confirmationsFile)}" download>确认队列</a>` : "",
        projectStatus.readinessFile ? `<a class="table-button" href="${esc(projectStatus.readinessFile)}" target="_blank" rel="noreferrer">状态JSON</a>` : "",
        confirmationImpact.htmlFile ? `<a class="table-button" href="${esc(confirmationImpact.htmlFile)}" target="_blank" rel="noreferrer">确认影响</a>` : "",
        confirmationImpact.reportFile ? `<a class="table-button" href="${esc(confirmationImpact.reportFile)}" target="_blank" rel="noreferrer">确认报告</a>` : "",
        confirmationImpact.actionsFile ? `<a class="table-button" href="${esc(confirmationImpact.actionsFile)}" download>确认动作</a>` : "",
        confirmationImpact.guardrailsFile ? `<a class="table-button" href="${esc(confirmationImpact.guardrailsFile)}" download>确认检查</a>` : "",
        confirmationImpact.commandsFile ? `<a class="table-button" href="${esc(confirmationImpact.commandsFile)}" download>确认命令</a>` : "",
        confirmationImpact.readinessFile ? `<a class="table-button" href="${esc(confirmationImpact.readinessFile)}" target="_blank" rel="noreferrer">确认JSON</a>` : "",
        redlineActions.htmlFile ? `<a class="table-button" href="${esc(redlineActions.htmlFile)}" target="_blank" rel="noreferrer">红线动作</a>` : "",
        redlineActions.reportFile ? `<a class="table-button" href="${esc(redlineActions.reportFile)}" target="_blank" rel="noreferrer">红线报告</a>` : "",
        redlineActions.actionsFile ? `<a class="table-button" href="${esc(redlineActions.actionsFile)}" download>红线CSV</a>` : "",
        redlineActions.commandsFile ? `<a class="table-button" href="${esc(redlineActions.commandsFile)}" download>红线命令</a>` : "",
        redlineActions.guardrailsFile ? `<a class="table-button" href="${esc(redlineActions.guardrailsFile)}" download>红线检查</a>` : "",
        redlineActions.readinessFile ? `<a class="table-button" href="${esc(redlineActions.readinessFile)}" target="_blank" rel="noreferrer">红线JSON</a>` : "",
        manualReview.htmlFile ? `<a class="table-button" href="${esc(manualReview.htmlFile)}" target="_blank" rel="noreferrer">人工审阅</a>` : "",
        manualReview.reportFile ? `<a class="table-button" href="${esc(manualReview.reportFile)}" target="_blank" rel="noreferrer">审阅报告</a>` : "",
        manualReview.worklistFile ? `<a class="table-button" href="${esc(manualReview.worklistFile)}" download>审阅队列</a>` : "",
        manualReview.summaryFile ? `<a class="table-button" href="${esc(manualReview.summaryFile)}" download>审阅摘要</a>` : "",
        manualReview.readinessFile ? `<a class="table-button" href="${esc(manualReview.readinessFile)}" target="_blank" rel="noreferrer">审阅JSON</a>` : "",
        nextActions.htmlFile ? `<a class="table-button" href="${esc(nextActions.htmlFile)}" target="_blank" rel="noreferrer">下一步工作台</a>` : "",
        nextActions.actionsFile ? `<a class="table-button" href="${esc(nextActions.actionsFile)}" download>下一步CSV</a>` : "",
        nextActions.reportFile ? `<a class="table-button" href="${esc(nextActions.reportFile)}" target="_blank" rel="noreferrer">下一步报告</a>` : "",
        nextActions.readinessFile ? `<a class="table-button" href="${esc(nextActions.readinessFile)}" target="_blank" rel="noreferrer">下一步JSON</a>` : "",
        catalogueAudit.htmlFile ? `<a class="table-button" href="${esc(catalogueAudit.htmlFile)}" target="_blank" rel="noreferrer">目录工作台</a>` : "",
        catalogueAudit.reportFile ? `<a class="table-button" href="${esc(catalogueAudit.reportFile)}" target="_blank" rel="noreferrer">目录报告</a>` : "",
        catalogueAudit.missingFile ? `<a class="table-button" href="${esc(catalogueAudit.missingFile)}" download>缺失链接</a>` : "",
        catalogueAudit.conflictsFile ? `<a class="table-button" href="${esc(catalogueAudit.conflictsFile)}" download>目录冲突</a>` : "",
        catalogueAudit.summaryFile ? `<a class="table-button" href="${esc(catalogueAudit.summaryFile)}" download>目录摘要</a>` : "",
        catalogueAudit.readinessFile ? `<a class="table-button" href="${esc(catalogueAudit.readinessFile)}" target="_blank" rel="noreferrer">目录JSON</a>` : "",
        catalogueSync.htmlFile ? `<a class="table-button" href="${esc(catalogueSync.htmlFile)}" target="_blank" rel="noreferrer">目录预检</a>` : "",
        catalogueSync.planFile ? `<a class="table-button" href="${esc(catalogueSync.planFile)}" download>目录计划</a>` : "",
        catalogueSync.commandsFile ? `<a class="table-button" href="${esc(catalogueSync.commandsFile)}" download>目录命令</a>` : "",
        catalogueSync.checklistFile ? `<a class="table-button" href="${esc(catalogueSync.checklistFile)}" download>目录检查</a>` : "",
        catalogueSync.readinessFile ? `<a class="table-button" href="${esc(catalogueSync.readinessFile)}" target="_blank" rel="noreferrer">目录预检JSON</a>` : "",
        sampleFile ? `<a class="table-button" href="${esc(sampleFile)}" download>差异样本</a>` : "",
        p2Formalize.reportFile ? `<a class="table-button" href="${esc(p2Formalize.reportFile)}" target="_blank" rel="noreferrer">P2正稿报告</a>` : "",
        p2Formalize.changedRecordsFile ? `<a class="table-button" href="${esc(p2Formalize.changedRecordsFile)}" download>P2正稿差异</a>` : "",
        p2Formalize.filePlanFile ? `<a class="table-button" href="${esc(p2Formalize.filePlanFile)}" download>P2文件计划</a>` : "",
        p2Formalize.applyResultFile ? `<a class="table-button" href="${esc(p2Formalize.applyResultFile)}" target="_blank" rel="noreferrer">P2执行结果</a>` : "",
        p2Formalize.readinessFile ? `<a class="table-button" href="${esc(p2Formalize.readinessFile)}" target="_blank" rel="noreferrer">P2正稿JSON</a>` : "",
        reviewImport.mergePlanFile ? `<a class="table-button" href="${esc(reviewImport.mergePlanFile)}" download>导入计划</a>` : "",
        reviewImport.validationIssuesFile ? `<a class="table-button" href="${esc(reviewImport.validationIssuesFile)}" download>导入问题</a>` : "",
        reviewImport.reportFile ? `<a class="table-button" href="${esc(reviewImport.reportFile)}" target="_blank" rel="noreferrer">导入报告</a>` : "",
        reviewImport.readinessFile ? `<a class="table-button" href="${esc(reviewImport.readinessFile)}" target="_blank" rel="noreferrer">导入JSON</a>` : "",
        ragSync.updatesFile ? `<a class="table-button" href="${esc(ragSync.updatesFile)}" download>DB更新明细</a>` : "",
        ragSync.classificationChangesFile ? `<a class="table-button" href="${esc(ragSync.classificationChangesFile)}" download>DB分类变化</a>` : "",
        ragSync.reportFile ? `<a class="table-button" href="${esc(ragSync.reportFile)}" target="_blank" rel="noreferrer">DB同步报告</a>` : "",
        ragSync.readinessFile ? `<a class="table-button" href="${esc(ragSync.readinessFile)}" target="_blank" rel="noreferrer">DB同步JSON</a>` : "",
        ragCoverage.missingFile ? `<a class="table-button" href="${esc(ragCoverage.missingFile)}" download>RAG缺全文</a>` : "",
        ragCoverage.priorityFile ? `<a class="table-button" href="${esc(ragCoverage.priorityFile)}" download>RAG优先队列</a>` : "",
        ragCoverage.byYearFile ? `<a class="table-button" href="${esc(ragCoverage.byYearFile)}" download>RAG年份覆盖</a>` : "",
        ragCoverage.reportFile ? `<a class="table-button" href="${esc(ragCoverage.reportFile)}" target="_blank" rel="noreferrer">RAG覆盖报告</a>` : "",
        ragCoverage.readinessFile ? `<a class="table-button" href="${esc(ragCoverage.readinessFile)}" target="_blank" rel="noreferrer">RAG覆盖JSON</a>` : "",
        ragExtract.next2026File ? `<a class="table-button" href="${esc(ragExtract.next2026File)}" download>RAG 2026批次</a>` : "",
        ragExtract.next2025File ? `<a class="table-button" href="${esc(ragExtract.next2025File)}" download>RAG 2025批次</a>` : "",
        ragExtract.priorityFile ? `<a class="table-button" href="${esc(ragExtract.priorityFile)}" download>RAG抽取优先</a>` : "",
        ragExtract.yearCommandsFile ? `<a class="table-button" href="${esc(ragExtract.yearCommandsFile)}" download>RAG命令提示</a>` : "",
        ragExtract.reviewHtmlFile ? `<a class="table-button" href="${esc(ragExtract.reviewHtmlFile)}" target="_blank" rel="noreferrer">RAG抽取审阅</a>` : "",
        ragExtract.reportFile ? `<a class="table-button" href="${esc(ragExtract.reportFile)}" target="_blank" rel="noreferrer">RAG抽取报告</a>` : "",
        ragExtract.readinessFile ? `<a class="table-button" href="${esc(ragExtract.readinessFile)}" target="_blank" rel="noreferrer">RAG抽取JSON</a>` : "",
        ragPreflight.htmlFile ? `<a class="table-button" href="${esc(ragPreflight.htmlFile)}" target="_blank" rel="noreferrer">RAG抽取预检</a>` : "",
        ragPreflight.summaryFile ? `<a class="table-button" href="${esc(ragPreflight.summaryFile)}" download>RAG预检摘要</a>` : "",
        ragPreflight.guardrailsFile ? `<a class="table-button" href="${esc(ragPreflight.guardrailsFile)}" download>RAG预检检查</a>` : "",
        ragPreflight.issuesFile ? `<a class="table-button" href="${esc(ragPreflight.issuesFile)}" download>RAG预检问题</a>` : "",
        ragPreflight.next2026File ? `<a class="table-button" href="${esc(ragPreflight.next2026File)}" download>RAG预检2026</a>` : "",
        ragPreflight.next2025File ? `<a class="table-button" href="${esc(ragPreflight.next2025File)}" download>RAG预检2025</a>` : "",
        ragPreflight.reportFile ? `<a class="table-button" href="${esc(ragPreflight.reportFile)}" target="_blank" rel="noreferrer">RAG预检报告</a>` : "",
        ragPreflight.readinessFile ? `<a class="table-button" href="${esc(ragPreflight.readinessFile)}" target="_blank" rel="noreferrer">RAG预检JSON</a>` : "",
        ragExecution.htmlFile ? `<a class="table-button" href="${esc(ragExecution.htmlFile)}" target="_blank" rel="noreferrer">RAG执行包</a>` : "",
        ragExecution.reportFile ? `<a class="table-button" href="${esc(ragExecution.reportFile)}" target="_blank" rel="noreferrer">执行报告</a>` : "",
        ragExecution.commandsFile ? `<a class="table-button" href="${esc(ragExecution.commandsFile)}" download>执行命令</a>` : "",
        ragExecution.checklistFile ? `<a class="table-button" href="${esc(ragExecution.checklistFile)}" download>执行检查</a>` : "",
        ragExecution.readinessFile ? `<a class="table-button" href="${esc(ragExecution.readinessFile)}" target="_blank" rel="noreferrer">执行JSON</a>` : "",
      ].filter(Boolean).join("");
    }

    function renderMetrics(rows) {
      const classified = classifiedCount(rows);
      const withCompany = rows.filter((report) => report.company || report.ticker).length;
      const issueRows = rows.filter((report) => report.issues.length).length;
      const withText = rows.filter((report) => report.hasText).length;
      const withSummary = rows.filter((report) => report.hasSummary).length;
      const rate = rows.length ? `${(classified / rows.length * 100).toFixed(1)}%` : "0.0%";
      $("metrics").innerHTML = [
        metricHtml("当前结果", fmt(rows.length), `全库 ${fmt(REPORTS.length)} 篇`),
        metricHtml("已分类", fmt(classified), `分类率 ${rate}`),
        metricHtml("未分类", fmt(rows.length - classified), "industry_l1 = 其他"),
        metricHtml("公司/ticker", fmt(withCompany), "公司点评与证券相关报告"),
        metricHtml("已提取全文", fmt(withText), `RAG 库 ${fmt(BUILD.rag.reports)} 篇`),
        metricHtml("已有摘要", fmt(withSummary), `全库摘要率 ${rows.length ? (withSummary / rows.length * 100).toFixed(1) : "0.0"}%`),
        metricHtml("需诊断", fmt(issueRows), `规则命中 ${fmt(totalIssues(rows))} 项`)
      ].join("");
    }

    function totalIssues(rows) {
      return rows.reduce((sum, report) => sum + report.issues.length, 0);
    }

    function counter(rows, key) {
      const map = new Map();
      for (const report of rows) {
        const value = report[key] || "未知";
        map.set(value, (map.get(value) || 0) + 1);
      }
      return [...map.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-CN"));
    }

    function renderBars(id, entries, limit = 12) {
      const top = entries.slice(0, limit);
      const max = top[0]?.[1] || 1;
      if (!top.length) {
        $(id).innerHTML = `<div class="empty">没有匹配数据</div>`;
        return;
      }
      $(id).innerHTML = top.map(([label, value]) => {
        const width = Math.max(2, Math.round(value / max * 100));
        return `
          <div class="bar-row">
            <div class="bar-label" title="${esc(label)}">${esc(label)}</div>
            <div class="bar-track"><div class="bar-fill" style="width:${width}%"></div></div>
            <div class="bar-value">${fmt(value)}</div>
          </div>
        `;
      }).join("");
    }

    function renderCharts(rows) {
      $("industryScope").textContent = `${fmt(rows.length)} 篇`;
      renderBars("industryBars", counter(rows, "l1"), 14);
      renderBars("monthBars", counter(rows, "month"), 12);
      renderBars("brokerBars", counter(rows, "broker"), 12);
      renderRagBars(rows);
    }

    function renderRagBars(rows) {
      const entries = [
        ["源 PDF 存在", rows.filter((report) => report.sourceExists).length],
        ["已入 RAG 库", rows.filter((report) => report.inRag).length],
        ["已提取全文", rows.filter((report) => report.hasText).length],
        ["已有摘要", rows.filter((report) => report.hasSummary).length],
        ["疑似图片 PDF", rows.filter((report) => report.isImagePdf).length],
        ["未入 RAG 库", rows.filter((report) => !report.inRag).length],
        ["源 PDF 缺失", rows.filter((report) => !report.sourceExists).length],
      ];
      $("ragScope").textContent = `${fmt(BUILD.rag.reports)} 篇 DB 记录 · ${fmt(BUILD.rag.chunks)} 个分块`;
      renderBars("ragBars", entries, 8);
    }

    function issueCounts(rows) {
      const map = new Map();
      for (const report of rows) {
        for (const issue of report.issues) {
          map.set(issue, (map.get(issue) || 0) + 1);
        }
      }
      return map;
    }

    function renderDiagnosticWorkflow(rows) {
      const counts = issueCounts(rows);
      $("diagnosticWorkflow").innerHTML = DIAGNOSTIC_ORDER.map((issue) => {
        const item = BUILD.diagnostics?.[issue] || {};
        const label = item.label || ISSUE_LABELS[issue] || issue;
        const currentCount = counts.get(issue) || 0;
        const globalReports = item.reportCount ?? item.count ?? 0;
        const active = state.quality === issue ? " active" : "";
        const countText = issue === "ticker_alias"
          ? `${fmt(currentCount)}篇 / ${fmt(item.count || 0)}组`
          : `${fmt(currentCount)} / ${fmt(globalReports)}`;
        const primaryFile = item.file || "";
        const detailFile = item.detailFile || "";
        return `
          <div class="diagnostic-card${active}">
            <div class="diagnostic-title">
              <span>${esc(label)}</span>
              <span class="diagnostic-count">${esc(countText)}</span>
            </div>
            <div class="diagnostic-desc">${esc(item.description || "")}</div>
            <div class="mini-actions">
              <button class="table-button" data-diagnostic-filter="${esc(issue)}">筛选</button>
              ${primaryFile ? `<a class="table-button" href="${esc(primaryFile)}" download>CSV</a>` : ""}
              ${detailFile ? `<a class="table-button" href="${esc(detailFile)}" download>明细</a>` : ""}
            </div>
          </div>
        `;
      }).join("");

      document.querySelectorAll("button[data-diagnostic-filter]").forEach((button) => {
        button.addEventListener("click", () => {
          focusQuality(button.dataset.diagnosticFilter);
        });
      });
    }

    function renderRuleCandidates() {
      const data = BUILD.ruleCandidates || {};
      if (!data.available) {
        $("ruleCandidateScope").textContent = "未生成";
        $("ruleCandidateActions").innerHTML = "";
        $("p2RulePlanStatus").innerHTML = "";
        $("reviewPacketStatus").innerHTML = "";
        $("ruleCandidateFiles").innerHTML = `<div class="empty">没有规则候选清单</div>`;
        $("ruleCandidateTop").innerHTML = "";
        return;
      }

      renderP2RulePlan();
      renderReviewPackets();

      const indexRows = data.index || [];
      const topRows = data.top || [];
      const reviewStatus = [
        `${fmt(data.approvedCount || 0)} approved`,
        `${fmt(data.pendingCount || 0)} pending`
      ];
      if (data.rejectedCount) reviewStatus.push(`${fmt(data.rejectedCount)} rejected`);
      if (data.needsInfoCount) reviewStatus.push(`${fmt(data.needsInfoCount)} needs_info`);
      $("ruleCandidateScope").textContent = `${fmt(data.totalCandidates)} 条候选 · ${fmt(indexRows.length)} 个文件 · ${reviewStatus.join(" / ")}`;
      $("ruleCandidateActions").innerHTML = [
        `<a class="table-button" href="rule_candidates/all_rule_candidates.csv" download>总队列</a>`,
        data.reviewQueue ? `<a class="table-button" href="${esc(data.reviewQueue)}" download>审阅模板</a>` : "",
        data.approvedFile ? `<a class="table-button" href="${esc(data.approvedFile)}" download>已确认</a>` : "",
        data.reviewSummaryFile ? `<a class="table-button" href="${esc(data.reviewSummaryFile)}" download>状态</a>` : "",
        `<a class="table-button" href="rule_candidates/rule_candidates.md" target="_blank" rel="noreferrer">说明</a>`,
        data.path ? `<a class="table-button" href="${esc(data.path)}" download>索引</a>` : ""
      ].filter(Boolean).join("");
      $("ruleCandidateFiles").innerHTML = indexRows
        .filter((item) => item.candidate_set !== "all_rule_candidates")
        .map((item) => {
          const issue = RULE_CANDIDATE_ISSUES[item.candidate_set] || "";
          return `
          <div class="candidate-card">
            <div class="candidate-title">
              <span>${esc(item.label || item.candidate_set)}</span>
              <span class="candidate-count">${fmt(item.impact_count)}</span>
            </div>
            <div class="candidate-desc">${esc(item.description || "")}</div>
            <div class="mini-actions">
              ${issue ? `<button class="table-button" data-candidate-filter="${esc(issue)}">筛选</button>` : ""}
              ${item.file ? `<a class="table-button" href="rule_candidates/${esc(item.file)}" download>CSV</a>` : ""}
            </div>
          </div>
        `;
        }).join("");

      if (!topRows.length) {
        $("ruleCandidateTop").innerHTML = `<div class="empty">暂无 Top 候选</div>`;
        return;
      }
      $("ruleCandidateTop").innerHTML = topRows.slice(0, 10).map((item) => {
        const issue = RULE_CANDIDATE_ISSUES[item.candidate_set] || "";
        const focusQuery = candidateFocusQuery(item);
        return `
        <div class="candidate-row">
          <div class="candidate-row-title">
            <strong>${esc(item.candidate_key || item.candidate_set)}</strong>
            <span>${fmt(item.impact_count)}</span>
          </div>
          <div class="candidate-row-meta">${esc(item.candidate_set)} · ${esc(item.review_target || "")}</div>
          <div class="candidate-row-meta">${esc(item.sample_topics || item.suggested_action || "")}</div>
          <div class="mini-actions">
            ${issue ? `<button class="table-button" data-candidate-filter="${esc(issue)}">筛选</button>` : ""}
            ${issue && focusQuery ? `<button class="table-button" data-candidate-focus="${esc(issue)}" data-candidate-query="${esc(focusQuery)}">聚焦</button>` : ""}
            ${item.file ? `<a class="table-button" href="rule_candidates/${esc(item.file)}" download>CSV</a>` : ""}
          </div>
        </div>
      `;
      }).join("");

      document.querySelectorAll("button[data-candidate-filter]").forEach((button) => {
        button.addEventListener("click", () => {
          focusQuality(button.dataset.candidateFilter);
        });
      });
      document.querySelectorAll("button[data-candidate-focus]").forEach((button) => {
        button.addEventListener("click", () => {
          focusCandidate(button.dataset.candidateFocus, button.dataset.candidateQuery);
        });
      });
    }

    function renderP2RulePlan() {
      const p2 = BUILD.p2RulePlan || {};
      const fastLane = BUILD.p2FastLanePreview || {};
      const target = $("p2RulePlanStatus");
      if (!p2.available) {
        target.innerHTML = `
          <div class="candidate-readiness-head">
            <span>P2 readiness</span>
            <span class="status-badge warn">MISSING</span>
          </div>
          <div class="candidate-readiness-note">${esc(p2.reason || "P2 规则修正计划尚未生成。")}</div>
        `;
        return;
      }
      const badge = p2.ready ? "ok" : "warn";
      const links = [
        p2.actionsFile ? `<a class="table-button" href="${esc(p2.actionsFile)}" download>actions</a>` : "",
        p2.planFile ? `<a class="table-button" href="${esc(p2.planFile)}" target="_blank" rel="noreferrer">plan</a>` : "",
        p2.readinessFile ? `<a class="table-button" href="${esc(p2.readinessFile)}" target="_blank" rel="noreferrer">json</a>` : "",
        p2.indexFile ? `<a class="table-button" href="${esc(p2.indexFile)}" download>index</a>` : ""
      ].filter(Boolean).join("");
      const fastLaneLinks = fastLane.available ? [
        fastLane.actionsFile ? `<a class="table-button" href="${esc(fastLane.actionsFile)}" download>fast_lane_actions</a>` : "",
        fastLane.planFile ? `<a class="table-button" href="${esc(fastLane.planFile)}" target="_blank" rel="noreferrer">fast_lane_plan</a>` : "",
        fastLane.readinessFile ? `<a class="table-button" href="${esc(fastLane.readinessFile)}" target="_blank" rel="noreferrer">fast_lane_json</a>` : ""
      ].filter(Boolean).join("") : "";
      const fastLaneHtml = fastLane.available ? `
        <div class="candidate-readiness-note">
          Fast lane preview: ${fmt(fastLane.actionRows || 0)} actions · ${fmt(fastLane.readyActions || 0)} ready · ${fmt(fastLane.actionsNeedingDetails || 0)} needs details
        </div>
        <div class="candidate-readiness-note">假设 fast lane 经人工确认后的 P2 动作预览；不代表已 approved。</div>
        ${fastLaneLinks ? `<div class="mini-actions">${fastLaneLinks}</div>` : ""}
      ` : "";
      target.innerHTML = `
        <div class="candidate-readiness-head">
          <span>P2 readiness</span>
          <span class="status-badge ${badge}">${esc((p2.status || "unknown").toUpperCase())}</span>
        </div>
        <div class="candidate-readiness-note">
          approved ${fmt(p2.approvedRows || 0)} · actions ${fmt(p2.actionRows || 0)} · pending ${fmt(p2.pendingRows || 0)}
          ${p2.actionsNeedingDetails ? ` · needs details ${fmt(p2.actionsNeedingDetails)}` : ""}
        </div>
        <div class="candidate-readiness-note">${esc(p2.reason || "")}</div>
        <div class="mini-actions">${links}</div>
        ${fastLaneHtml}
      `;
    }

    function renderReviewPackets() {
      const packets = BUILD.reviewPackets || {};
      const evidence = BUILD.reviewEvidence || {};
      const reviewImport = BUILD.reviewImport || {};
      const approvalPreview = BUILD.fastLaneApprovalPreview || {};
      const target = $("reviewPacketStatus");
      if (!packets.available) {
        target.innerHTML = `
          <div class="candidate-readiness-head">
            <span>Review packets</span>
            <span class="status-badge warn">MISSING</span>
          </div>
          <div class="candidate-readiness-note">尚未生成审阅批次。运行 build_review_packets.py 后可从这里下载审阅包。</div>
        `;
        return;
      }
      const rows = packets.index || [];
      const packetLinks = rows
        .filter((item) => item.file)
        .map((item) => {
          const href = `review_packets/${esc(item.file)}`;
          const openInTab = String(item.file).endsWith(".md") || String(item.file).endsWith(".html") || String(item.file).endsWith(".json");
          return `<a class="table-button" href="${href}" ${openInTab ? 'target="_blank" rel="noreferrer"' : "download"}>${esc(item.packet_id || item.title || item.file)}</a>`;
        })
        .join("");
      const importLinks = reviewImport.available ? [
        reviewImport.mergePlanFile ? `<a class="table-button" href="${esc(reviewImport.mergePlanFile)}" download>导入计划</a>` : "",
        reviewImport.validationIssuesFile ? `<a class="table-button" href="${esc(reviewImport.validationIssuesFile)}" download>导入问题</a>` : "",
        reviewImport.reportFile ? `<a class="table-button" href="${esc(reviewImport.reportFile)}" target="_blank" rel="noreferrer">导入报告</a>` : "",
        reviewImport.readinessFile ? `<a class="table-button" href="${esc(reviewImport.readinessFile)}" target="_blank" rel="noreferrer">导入JSON</a>` : ""
      ].filter(Boolean).join("") : "";
      const importStatus = reviewImport.available
        ? `决策导入 ${esc(reviewImport.status || "unknown")} · changed ${fmt(reviewImport.changedRows || 0)} · issues ${fmt(reviewImport.issueRows || 0)}`
        : "决策导入计划缺失";
      const previewLinks = approvalPreview.available ? [
        approvalPreview.reviewHtmlFile ? `<a class="table-button" href="${esc(approvalPreview.reviewHtmlFile)}" target="_blank" rel="noreferrer">fast_lane_review</a>` : "",
        approvalPreview.decisionsFile ? `<a class="table-button" href="${esc(approvalPreview.decisionsFile)}" download>fast_lane_decisions_preview</a>` : "",
        approvalPreview.reportFile ? `<a class="table-button" href="${esc(approvalPreview.reportFile)}" target="_blank" rel="noreferrer">fast_lane_approval_report</a>` : "",
        approvalPreview.readinessFile ? `<a class="table-button" href="${esc(approvalPreview.readinessFile)}" target="_blank" rel="noreferrer">fast_lane_approval_json</a>` : "",
        approvalPreview.importPlanFile ? `<a class="table-button" href="${esc(approvalPreview.importPlanFile)}" download>fast_lane_import_plan</a>` : "",
        approvalPreview.importIssuesFile ? `<a class="table-button" href="${esc(approvalPreview.importIssuesFile)}" download>fast_lane_import_issues</a>` : "",
        approvalPreview.p2ActionsFile ? `<a class="table-button" href="${esc(approvalPreview.p2ActionsFile)}" download>fast_lane_p2_actions</a>` : "",
        approvalPreview.p2PlanFile ? `<a class="table-button" href="${esc(approvalPreview.p2PlanFile)}" target="_blank" rel="noreferrer">fast_lane_p2_plan</a>` : "",
        approvalPreview.riskHtmlFile ? `<a class="table-button" href="${esc(approvalPreview.riskHtmlFile)}" target="_blank" rel="noreferrer">fast_lane_risk_audit</a>` : "",
        approvalPreview.riskAuditFile ? `<a class="table-button" href="${esc(approvalPreview.riskAuditFile)}" download>fast_lane_risk_csv</a>` : "",
        approvalPreview.riskSummaryFile ? `<a class="table-button" href="${esc(approvalPreview.riskSummaryFile)}" download>fast_lane_risk_summary</a>` : "",
        approvalPreview.gatedHtmlFile ? `<a class="table-button" href="${esc(approvalPreview.gatedHtmlFile)}" target="_blank" rel="noreferrer">risk_gated_preview</a>` : "",
        approvalPreview.gatedLowDecisionsFile ? `<a class="table-button" href="${esc(approvalPreview.gatedLowDecisionsFile)}" download>low_risk_decisions</a>` : "",
        approvalPreview.gatedMediumDecisionsFile ? `<a class="table-button" href="${esc(approvalPreview.gatedMediumDecisionsFile)}" download>medium_spot_check</a>` : "",
        approvalPreview.gatedHighDecisionsFile ? `<a class="table-button" href="${esc(approvalPreview.gatedHighDecisionsFile)}" download>high_review_first</a>` : "",
        approvalPreview.gatedGatePlanFile ? `<a class="table-button" href="${esc(approvalPreview.gatedGatePlanFile)}" download>risk_gate_plan</a>` : "",
        approvalPreview.gatedLowImportPlanFile ? `<a class="table-button" href="${esc(approvalPreview.gatedLowImportPlanFile)}" download>low_import_plan</a>` : "",
        approvalPreview.gatedLowP2ActionsFile ? `<a class="table-button" href="${esc(approvalPreview.gatedLowP2ActionsFile)}" download>low_p2_actions</a>` : "",
        approvalPreview.gatedLowP2PlanFile ? `<a class="table-button" href="${esc(approvalPreview.gatedLowP2PlanFile)}" target="_blank" rel="noreferrer">low_p2_plan</a>` : "",
        approvalPreview.spotCheckHtmlFile ? `<a class="table-button" href="${esc(approvalPreview.spotCheckHtmlFile)}" target="_blank" rel="noreferrer">low_risk_spot_check</a>` : "",
        approvalPreview.spotCheckSampleFile ? `<a class="table-button" href="${esc(approvalPreview.spotCheckSampleFile)}" download>low_spot_sample</a>` : "",
        approvalPreview.spotCheckAllFile ? `<a class="table-button" href="${esc(approvalPreview.spotCheckAllFile)}" download>low_spot_all</a>` : "",
        approvalPreview.spotCheckSummaryFile ? `<a class="table-button" href="${esc(approvalPreview.spotCheckSummaryFile)}" download>low_spot_summary</a>` : "",
        approvalPreview.applyPreflightHtmlFile ? `<a class="table-button" href="${esc(approvalPreview.applyPreflightHtmlFile)}" target="_blank" rel="noreferrer">low_apply_preflight</a>` : "",
        approvalPreview.applyPreflightReadyRowsFile ? `<a class="table-button" href="${esc(approvalPreview.applyPreflightReadyRowsFile)}" download>low_apply_ready_rows</a>` : "",
        approvalPreview.applyPreflightGuardrailsFile ? `<a class="table-button" href="${esc(approvalPreview.applyPreflightGuardrailsFile)}" download>low_apply_guardrails</a>` : "",
        approvalPreview.applyPreflightImportPlanFile ? `<a class="table-button" href="${esc(approvalPreview.applyPreflightImportPlanFile)}" download>low_apply_merge_plan</a>` : "",
        approvalPreview.applyPreflightReportFile ? `<a class="table-button" href="${esc(approvalPreview.applyPreflightReportFile)}" target="_blank" rel="noreferrer">low_apply_report</a>` : "",
        approvalPreview.nonLowHtmlFile ? `<a class="table-button" href="${esc(approvalPreview.nonLowHtmlFile)}" target="_blank" rel="noreferrer">non_low_review</a>` : "",
        approvalPreview.nonLowMediumFile ? `<a class="table-button" href="${esc(approvalPreview.nonLowMediumFile)}" download>medium_review</a>` : "",
        approvalPreview.nonLowHighFile ? `<a class="table-button" href="${esc(approvalPreview.nonLowHighFile)}" download>high_review</a>` : "",
        approvalPreview.nonLowTemplateFile ? `<a class="table-button" href="${esc(approvalPreview.nonLowTemplateFile)}" download>non_low_template</a>` : "",
        approvalPreview.nonLowGuardrailsFile ? `<a class="table-button" href="${esc(approvalPreview.nonLowGuardrailsFile)}" download>non_low_guardrails</a>` : ""
      ].filter(Boolean).join("") : "";
      const previewStatus = approvalPreview.available
        ? `Fast lane 批量批准预览 ${esc(approvalPreview.status || "unknown")} · decisions ${fmt(approvalPreview.decisionRows || 0)} · import ready ${fmt(approvalPreview.importReadyRows || 0)} · issues ${fmt(approvalPreview.issueRows || 0)} · P2 actions ${fmt(approvalPreview.p2ActionRows || 0)}`
        : "Fast lane 批量批准预览缺失";
      const riskStatus = approvalPreview.riskAvailable
        ? `Fast lane 风险审计 ${esc(approvalPreview.riskStatus || "unknown")} · high ${fmt(approvalPreview.riskHighRows || 0)} · medium ${fmt(approvalPreview.riskMediumRows || 0)} · low ${fmt(approvalPreview.riskLowRows || 0)} · review first ${fmt(approvalPreview.riskReviewFirstRows || 0)}`
        : "Fast lane 风险审计缺失";
      const gatedStatus = approvalPreview.gatedAvailable
        ? `Fast lane risk gated ${esc(approvalPreview.gatedStatus || "unknown")} · low ${fmt(approvalPreview.gatedLowRiskRows || 0)} · medium ${fmt(approvalPreview.gatedMediumRiskRows || 0)} · high ${fmt(approvalPreview.gatedHighRiskRows || 0)} · low import ${fmt(approvalPreview.gatedLowImportReadyRows || 0)}/${fmt(approvalPreview.gatedLowImportIssueRows || 0)} · low P2 ${fmt(approvalPreview.gatedLowP2ActionRows || 0)}`
        : "Fast lane risk gated 缺失";
      const spotCheckStatus = approvalPreview.spotCheckAvailable
        ? `Fast lane low risk spot check ${esc(approvalPreview.spotCheckStatus || "unknown")} · sample ${fmt(approvalPreview.spotCheckRows || 0)} / ${fmt(approvalPreview.spotCheckLowRiskRows || 0)} · missing samples ${fmt(approvalPreview.spotCheckMissingSampleRows || 0)} · blocking ${fmt(approvalPreview.spotCheckBlockingRows || 0)}`
        : "Fast lane low risk spot check 缺失";
      const applyPreflightStatus = approvalPreview.applyPreflightAvailable
        ? `Fast lane low risk apply preflight ${esc(approvalPreview.applyPreflightStatus || "unknown")} · changed ${fmt(approvalPreview.applyPreflightChangedRows || 0)} / ${fmt(approvalPreview.applyPreflightDecisionRows || 0)} · guard fail ${fmt(approvalPreview.applyPreflightGuardFailRows || 0)} · requires confirmation ${approvalPreview.applyPreflightRequiresConfirmation ? "yes" : "no"}`
        : "Fast lane low risk apply preflight 缺失";
      const nonLowStatus = approvalPreview.nonLowAvailable
        ? `Fast lane non-low review ${esc(approvalPreview.nonLowStatus || "unknown")} · medium ${fmt(approvalPreview.nonLowMediumRows || 0)} · high ${fmt(approvalPreview.nonLowHighRows || 0)} · guard fail ${fmt(approvalPreview.nonLowGuardFailRows || 0)} · sample missing ${fmt(approvalPreview.nonLowSampleMissingRows || 0)}`
        : "Fast lane non-low review 缺失";
      const evidenceLinks = evidence.available ? [
        evidence.summaryFile ? `<a class="table-button" href="${esc(evidence.summaryFile)}" download>evidence_summary</a>` : "",
        evidence.samplesFile ? `<a class="table-button" href="${esc(evidence.samplesFile)}" download>samples</a>` : "",
        evidence.prefillFile ? `<a class="table-button" href="${esc(evidence.prefillFile)}" download>prefill_hints</a>` : "",
        evidence.fastLaneFile ? `<a class="table-button" href="${esc(evidence.fastLaneFile)}" download>fast_lane</a>` : "",
        evidence.fastLaneMd ? `<a class="table-button" href="${esc(evidence.fastLaneMd)}" target="_blank" rel="noreferrer">fast_lane_md</a>` : "",
        evidence.fastLaneDraftFile ? `<a class="table-button" href="${esc(evidence.fastLaneDraftFile)}" download>fast_lane_draft</a>` : "",
        evidence.fastLaneDraftMd ? `<a class="table-button" href="${esc(evidence.fastLaneDraftMd)}" target="_blank" rel="noreferrer">fast_lane_draft_md</a>` : "",
        evidence.guideFile ? `<a class="table-button" href="${esc(evidence.guideFile)}" target="_blank" rel="noreferrer">evidence_guide</a>` : "",
        evidence.readinessFile ? `<a class="table-button" href="${esc(evidence.readinessFile)}" target="_blank" rel="noreferrer">evidence_json</a>` : ""
      ].filter(Boolean).join("") : "";
      const evidenceStatus = evidence.available
        ? `evidence ${fmt(evidence.summaryRows || 0)} summary · ${fmt(evidence.sampleRows || 0)} samples · ${fmt(evidence.fastLaneRows || 0)} fast lane · ${fmt(evidence.fastLaneDraftRows || 0)} draft · ${fmt(evidence.prefillHintRows || 0)} prefill hints`
        : "evidence pack missing";
      target.innerHTML = `
        <div class="candidate-readiness-head">
          <span>Review packets</span>
          <span class="status-badge ok">${fmt(packets.packetCount || 0)} PACKETS</span>
        </div>
        <div class="candidate-readiness-note">
          pending ${fmt(packets.pendingRows || 0)} · packet rows ${fmt(packets.packetRowsTotal || 0)} · template ${fmt(packets.decisionTemplateRows || 0)} · impact ${fmt(packets.pendingImpactCount || 0)}
        </div>
        <div class="candidate-readiness-note">${evidenceStatus}</div>
        <div class="candidate-readiness-note">${importStatus}</div>
        <div class="candidate-readiness-note">${previewStatus}</div>
        <div class="candidate-readiness-note">${riskStatus}</div>
        <div class="candidate-readiness-note">${gatedStatus}</div>
        <div class="candidate-readiness-note">${spotCheckStatus}</div>
        <div class="candidate-readiness-note">${applyPreflightStatus}</div>
        <div class="candidate-readiness-note">${nonLowStatus}</div>
        <div class="candidate-readiness-note">打开 workbench 填写草稿并导出 decisions CSV；确认后再合并到源审阅队列。</div>
        <div class="mini-actions">${packetLinks}</div>
        ${evidenceLinks ? `<div class="mini-actions">${evidenceLinks}</div>` : ""}
        ${importLinks ? `<div class="mini-actions">${importLinks}</div>` : ""}
        ${previewLinks ? `<div class="mini-actions">${previewLinks}</div>` : ""}
      `;
    }

    function candidateFocusQuery(item) {
      const key = String(item.candidate_key || "").trim();
      if (!key) return "";
      if (
        item.candidate_set === "company_noise" &&
        ["chinese_sentence_fragment", "english_sentence_fragment", "long_company_field"].includes(key)
      ) {
        return "";
      }
      if (item.candidate_set === "date_out_of_year" && key.includes("->")) {
        return key.split("->").pop();
      }
      return key;
    }

    function renderQuality(rows) {
      const counts = issueCounts(rows);
      const entries = Object.entries(ISSUE_LABELS);
      $("qualityChips").innerHTML = entries.map(([issue, label]) => {
        const count = counts.get(issue) || 0;
        const active = state.quality === issue ? " active" : "";
        return `<button class="chip${active}" data-issue="${issue}"><span>${esc(label)}</span><strong>${fmt(count)}</strong></button>`;
      }).join("");

      document.querySelectorAll("#qualityChips .chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          const issue = chip.dataset.issue;
          $("qualitySelect").value = state.quality === issue ? "all" : issue;
          setFilter("quality", $("qualitySelect").value);
        });
      });
    }

    function renderCompanies(rows) {
      const grouped = new Map();
      for (const report of rows) {
        const key = report.ticker || report.company;
        if (!key) continue;
        if (!grouped.has(key)) {
          grouped.set(key, { count: 0, aliases: new Map(), industries: new Map(), latest: "" });
        }
        const item = grouped.get(key);
        item.count += 1;
        if (report.company) item.aliases.set(report.company, (item.aliases.get(report.company) || 0) + 1);
        item.industries.set(report.l1, (item.industries.get(report.l1) || 0) + 1);
        if (report.date > item.latest) item.latest = report.date;
      }
      const top = [...grouped.entries()]
        .sort((a, b) => b[1].count - a[1].count || a[0].localeCompare(b[0], "zh-CN"))
        .slice(0, 10);
      if (!top.length) {
        $("companyList").innerHTML = `<div class="empty">当前筛选下没有公司/ticker</div>`;
        return;
      }
      $("companyList").innerHTML = top.map(([key, item]) => {
        const aliases = [...item.aliases.entries()].sort((a, b) => b[1] - a[1]).slice(0, 4).map(([name]) => name);
        const industry = [...item.industries.entries()].sort((a, b) => b[1] - a[1])[0]?.[0] || "未知行业";
        return `
          <div class="list-item">
            <div class="list-title">${esc(key)} <span class="muted">· ${fmt(item.count)} 篇</span></div>
            <div class="list-meta">${esc(industry)} · 最新 ${esc(item.latest || "未知日期")}</div>
            <div class="list-meta">${esc(aliases.join(" / ") || "无公司名")}</div>
          </div>
        `;
      }).join("");
    }

    function renderRecent(rows) {
      const recent = sortReports(rows.filter((report) => report.date)).slice(0, 8);
      if (!recent.length) {
        $("recentList").innerHTML = `<div class="empty">当前筛选下没有带日期的报告</div>`;
        return;
      }
      $("recentList").innerHTML = recent.map((report) => `
        <div class="list-item">
          <div class="list-title">${esc(report.topic || report.filename)}</div>
          <div class="list-meta">${esc(report.date)} · ${esc(report.broker)} · ${esc(report.l1)} / ${esc(report.l2)}</div>
        </div>
      `).join("");
    }

    function renderSummaries(rows) {
      const withSummaries = sortReports(rows.filter((report) => report.hasSummary && report.summary)).slice(0, 6);
      if (!withSummaries.length) {
        $("summaryList").innerHTML = `<div class="empty">当前筛选下没有 RAG 摘要</div>`;
        return;
      }
      $("summaryList").innerHTML = withSummaries.map((report) => `
        <div class="list-item">
          <div class="list-title">${esc(report.topic || report.filename)}</div>
          <div class="list-meta">${esc(report.date || "未知")} · ${esc(report.broker)} · ${esc(report.l1)} / ${esc(report.l2)}</div>
          <div class="summary-preview">${esc(report.summary)}</div>
        </div>
      `).join("");
    }

    function fileUrl(path) {
      return "file://" + path.split("/").map(encodeURIComponent).join("/");
    }

    function issueTags(report) {
      if (!report.issues.length) return `<span class="tag">正常</span>`;
      return report.issues.map((issue) => {
        const level = issue === "unclassified" || issue === "company_noise" || issue === "missing_file" ? "danger" : "warn";
        return `<span class="tag ${level}">${esc(ISSUE_LABELS[issue] || issue)}</span>`;
      }).join("");
    }

    function processTags(report) {
      const tags = [];
      tags.push(report.sourceExists ? `<span class="tag">PDF存在</span>` : `<span class="tag danger">PDF缺失</span>`);
      if (report.inRag) tags.push(`<span class="tag">RAG</span>`);
      if (report.hasText) tags.push(`<span class="tag">全文</span>`);
      if (report.hasSummary) tags.push(`<span class="tag">摘要</span>`);
      if (report.isImagePdf) tags.push(`<span class="tag warn">图片PDF</span>`);
      if (!report.inRag) tags.push(`<span class="tag warn">未入库</span>`);
      const detail = [];
      if (report.pageCount) detail.push(`${fmt(report.pageCount)}页`);
      if (report.textLength) detail.push(`${fmt(report.textLength)}字`);
      if (report.chunkCount) detail.push(`${fmt(report.chunkCount)}块`);
      return `<div class="status-cell">${tags.join("")}${detail.length ? `<div class="list-meta">${esc(detail.join(" · "))}</div>` : ""}</div>`;
    }

    function renderTable(rows) {
      const totalPages = Math.max(1, Math.ceil(rows.length / state.pageSize));
      if (state.page > totalPages) state.page = totalPages;
      const start = (state.page - 1) * state.pageSize;
      const pageRows = rows.slice(start, start + state.pageSize);
      $("resultCount").textContent = `${fmt(rows.length)} 篇匹配`;
      $("pageInfo").textContent = `第 ${fmt(state.page)} / ${fmt(totalPages)} 页 · 每页 ${fmt(state.pageSize)} 篇`;

      if (!pageRows.length) {
        $("reportRows").innerHTML = `<tr><td colspan="9"><div class="empty">没有匹配的研报</div></td></tr>`;
        return;
      }

      $("reportRows").innerHTML = pageRows.map((report) => {
        const company = report.company || report.ticker
          ? `<strong>${esc(report.company || "未识别公司")}</strong><br><span class="muted">${esc(report.ticker || "")}</span>`
          : `<span class="muted">行业/主题</span>`;
        const rating = report.rating || report.action
          ? `${report.rating ? `<span class="tag">${esc(report.rating)}</span>` : ""}${report.action ? `<span class="tag">${esc(report.action)}</span>` : ""}`
          : `<span class="muted">-</span>`;
        return `
          <tr>
            <td>${esc(report.date || "未知")}</td>
            <td>${esc(report.broker)}</td>
            <td><strong>${esc(report.l1)}</strong><br><span class="muted">${esc(report.l2)}</span></td>
            <td>${company}</td>
            <td>${rating}</td>
            <td class="title-cell">${esc(report.topic || report.filename)}<br><span class="muted">${esc(report.filename)}</span>${report.summary ? `<div class="summary-preview">${esc(report.summary)}</div>` : ""}</td>
            <td>${processTags(report)}</td>
            <td>${issueTags(report)}</td>
            <td>
              <div class="table-actions">
                <a class="table-button" href="${fileUrl(report.path)}" target="_blank" rel="noreferrer">PDF</a>
                <button class="table-button" data-copy="${esc(report.path)}">路径</button>
              </div>
            </td>
          </tr>
        `;
      }).join("");

      document.querySelectorAll("button[data-copy]").forEach((button) => {
        button.addEventListener("click", async () => {
          const path = button.dataset.copy;
          try {
            await navigator.clipboard.writeText(path);
            button.textContent = "已复制";
            setTimeout(() => { button.textContent = "路径"; }, 900);
          } catch {
            window.prompt("复制路径", path);
          }
        });
      });
    }

    function render() {
      const rows = currentRows();
      renderMetrics(rows);
      renderHealth();
      renderCharts(rows);
      renderDiagnosticWorkflow(rows);
      renderRuleCandidates();
      renderQuality(rows);
      renderCompanies(rows);
      renderRecent(rows);
      renderSummaries(rows);
      renderTable(rows);
    }

    function resetFilters() {
      Object.assign(state, {
        query: "",
        year: "all",
        month: "all",
        l1: "all",
        l2: "all",
        broker: "all",
        rating: "all",
        quality: "all",
        rag: "all",
        sort: "date_desc",
        page: 1
      });
      $("searchBox").value = "";
      $("qualitySelect").value = "all";
      $("ragSelect").value = "all";
      $("sortSelect").value = "date_desc";
      initFilters();
      render();
    }

    function csvCell(value) {
      const text = String(value ?? "");
      return `"${text.replaceAll('"', '""')}"`;
    }

    function exportCsv() {
      const rows = currentRows();
      const header = [
        "date", "broker", "industry_l1", "industry_l2", "company", "ticker",
        "rating", "action", "topic", "filename", "path", "source_exists",
        "in_rag", "has_text", "has_summary", "page_count", "text_length",
        "chunk_count", "summary", "issues"
      ];
      const lines = [header.join(",")];
      for (const report of rows) {
        lines.push([
          report.date,
          report.broker,
          report.l1,
          report.l2,
          report.company,
          report.ticker,
          report.rating,
          report.action,
          report.topic,
          report.filename,
          report.path,
          report.sourceExists ? "1" : "0",
          report.inRag ? "1" : "0",
          report.hasText ? "1" : "0",
          report.hasSummary ? "1" : "0",
          report.pageCount,
          report.textLength,
          report.chunkCount,
          report.summary,
          report.issues.map((issue) => ISSUE_LABELS[issue] || issue).join(";")
        ].map(csvCell).join(","));
      }
      const blob = new Blob(["\ufeff" + lines.join("\n")], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `research_dashboard_export_${Date.now()}.csv`;
      link.click();
      URL.revokeObjectURL(url);
    }

    function bindEvents() {
      $("searchBox").addEventListener("input", (event) => {
        state.query = event.target.value.trim().toLowerCase();
        state.page = 1;
        render();
      });
      $("yearButtons").addEventListener("click", (event) => {
        const button = event.target.closest("button[data-year]");
        if (!button) return;
        setFilter("year", button.dataset.year);
      });
      $("monthSelect").addEventListener("change", (event) => setFilter("month", event.target.value));
      $("l1Select").addEventListener("change", (event) => setFilter("l1", event.target.value));
      $("l2Select").addEventListener("change", (event) => setFilter("l2", event.target.value));
      $("brokerSelect").addEventListener("change", (event) => setFilter("broker", event.target.value));
      $("ratingSelect").addEventListener("change", (event) => setFilter("rating", event.target.value));
      $("qualitySelect").addEventListener("change", (event) => setFilter("quality", event.target.value));
      $("ragSelect").addEventListener("change", (event) => setFilter("rag", event.target.value));
      $("sortSelect").addEventListener("change", (event) => setFilter("sort", event.target.value));
      $("resetButton").addEventListener("click", resetFilters);
      $("exportButton").addEventListener("click", exportCsv);
      $("focusUnclassified").addEventListener("click", () => {
        $("qualitySelect").value = "unclassified";
        setFilter("quality", "unclassified");
      });
      $("focusCompanyNoise").addEventListener("click", () => {
        $("qualitySelect").value = "company_noise";
        setFilter("quality", "company_noise");
      });
      $("focusSummaries").addEventListener("click", () => {
        $("ragSelect").value = "with_summary";
        setFilter("rag", "with_summary");
      });
      $("prevPage").addEventListener("click", () => {
        state.page = Math.max(1, state.page - 1);
        renderTable(currentRows());
      });
      $("nextPage").addEventListener("click", () => {
        const pages = Math.max(1, Math.ceil(currentRows().length / state.pageSize));
        state.page = Math.min(pages, state.page + 1);
        renderTable(currentRows());
      });
    }

    function boot() {
      $("buildMeta").textContent = `生成时间 ${BUILD.generatedAt} · generation ${BUILD.generationId || "legacy"} · 全库 ${fmt(BUILD.total)} 篇 · 已分类 ${fmt(BUILD.classified)} 篇 · 未分类 ${fmt(BUILD.unclassified)} 篇 · PDF存在 ${fmt(BUILD.sourceExists)} 篇 · RAG入库 ${fmt(BUILD.inRag)} 篇 · 摘要 ${fmt(BUILD.withSummary)} 篇`;
      initFilters();
      bindEvents();
      render();
    }

    boot();
  </script>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the static research report dashboard.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read data and print planned dashboard/diagnostic outputs without writing files.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    reports, rag_meta = load_reports()
    diagnostics = build_diagnostics(reports, write_files=not args.dry_run)
    health = load_health_status()
    rule_candidates = load_rule_candidates()
    p2_rule_plan = load_p2_rule_plan()
    p2_fast_lane_preview = load_p2_fast_lane_preview()
    fast_lane_approval_preview = load_fast_lane_approval_preview()
    review_packets = load_review_packets()
    review_evidence = load_review_evidence()
    review_import = load_review_import()
    artifact_manifest = load_artifact_manifest()
    static_view_validation = load_static_view_validation()
    project_status = load_project_status()
    confirmation_impact = load_confirmation_impact()
    redline_actions = load_redline_actions()
    manual_review_worklist = load_manual_review_worklist()
    next_actions = load_next_actions()
    catalogue_audit = load_catalogue_audit()
    catalogue_sync_preflight = load_catalogue_sync_preflight()
    p2_formalize = load_p2_formalize()
    rag_sync_plan = load_rag_sync_plan()
    rag_text_coverage = load_rag_text_coverage()
    rag_extract_plan = load_rag_extract_plan()
    rag_extract_preflight = load_rag_extract_preflight()
    rag_execution_packet = load_rag_execution_packet()
    meta = build_meta(
        reports,
        rag_meta,
        diagnostics,
        health,
        rule_candidates,
        p2_rule_plan,
        p2_fast_lane_preview,
        fast_lane_approval_preview,
        review_packets,
        review_evidence,
        review_import,
        artifact_manifest,
        static_view_validation,
        project_status,
        confirmation_impact,
        redline_actions,
        manual_review_worklist,
        next_actions,
        catalogue_audit,
        catalogue_sync_preflight,
        p2_formalize,
        rag_sync_plan,
        rag_text_coverage,
        rag_extract_plan,
        rag_extract_preflight,
        rag_execution_packet,
    )

    if args.dry_run:
        print("dry-run: no files written")
        print(f"dashboard: {OUTPUT_HTML}")
        print(f"diagnostics_dir: {DIAGNOSTICS_DIR}")
        print(f"reports={meta['total']:,} classified={meta['classified']:,} unclassified={meta['unclassified']:,}")
        for issue in DIAGNOSTIC_DEFS:
            item = diagnostics[issue]
            if issue == "ticker_alias":
                print(
                    f"diagnostic {issue}: groups={item['count']:,} "
                    f"records={item['reportCount']:,} files={item['file']}, {item['detailFile']}"
                )
            else:
                print(f"diagnostic {issue}: records={item['reportCount']:,} file={item['file']}")
        print(f"diagnostic _index: file={diagnostics['_index']['file']}")
        if health.get("available"):
            print(
                "health="
                f"ok={health.get('ok', 0):,} warn={health.get('warn', 0):,} fail={health.get('fail', 0):,} "
                f"file={health.get('path', '')}"
            )
        else:
            print(f"health=unavailable file={health.get('path', '')} error={health.get('error', '')}")
        if rule_candidates.get("available"):
            print(
                "rule_candidates="
                f"sets={rule_candidates.get('totalSets', 0):,} "
                f"candidates={rule_candidates.get('totalCandidates', 0):,} "
                f"approved={rule_candidates.get('approvedCount', 0):,} "
                f"pending={rule_candidates.get('pendingCount', 0):,} "
                f"file={rule_candidates.get('path', '')}"
            )
        else:
            print(f"rule_candidates=unavailable file={rule_candidates.get('path', '')}")
        print(
            "p2_rule_plan="
            f"available={p2_rule_plan.get('available')} "
            f"ready={p2_rule_plan.get('ready')} "
            f"status={p2_rule_plan.get('status')} "
            f"approved={p2_rule_plan.get('approvedRows', 0):,} "
            f"actions={p2_rule_plan.get('actionRows', 0):,} "
            f"file={p2_rule_plan.get('path', '')}"
        )
        print(
            "p2_fast_lane_preview="
            f"available={p2_fast_lane_preview.get('available')} "
            f"ready={p2_fast_lane_preview.get('ready')} "
            f"status={p2_fast_lane_preview.get('status')} "
            f"actions={p2_fast_lane_preview.get('actionRows', 0):,} "
            f"file={p2_fast_lane_preview.get('path', '')}"
        )
        print(
            "fast_lane_approval_preview="
            f"available={fast_lane_approval_preview.get('available')} "
            f"ready={fast_lane_approval_preview.get('ready')} "
            f"status={fast_lane_approval_preview.get('status')} "
            f"decisions={fast_lane_approval_preview.get('decisionRows', 0):,} "
            f"issues={fast_lane_approval_preview.get('issueRows', 0):,} "
            f"p2_actions={fast_lane_approval_preview.get('p2ActionRows', 0):,} "
            f"file={fast_lane_approval_preview.get('path', '')}"
        )
        print(
            "review_packets="
            f"available={review_packets.get('available')} "
            f"packets={review_packets.get('packetCount', 0):,} "
            f"pending={review_packets.get('pendingRows', 0):,} "
            f"rows={review_packets.get('packetRowsTotal', 0):,} "
            f"file={review_packets.get('path', '')}"
        )
        print(
            "review_evidence="
            f"available={review_evidence.get('available')} "
            f"summary={review_evidence.get('summaryRows', 0):,} "
            f"samples={review_evidence.get('sampleRows', 0):,} "
            f"fast_lane={review_evidence.get('fastLaneRows', 0):,} "
            f"fast_lane_draft={review_evidence.get('fastLaneDraftRows', 0):,} "
            f"prefill_hints={review_evidence.get('prefillHintRows', 0):,} "
            f"file={review_evidence.get('path', '')}"
        )
        print(
            "review_import="
            f"available={review_import.get('available')} "
            f"status={review_import.get('status')} "
            f"changed={review_import.get('changedRows', 0):,} "
            f"issues={review_import.get('issueRows', 0):,} "
            f"file={review_import.get('path', '')}"
        )
        print(
            "artifact_manifest="
            f"available={artifact_manifest.get('available')} "
            f"artifacts={artifact_manifest.get('artifactCount', 0):,} "
            f"missing={artifact_manifest.get('missingCount', 0):,} "
            f"file={artifact_manifest.get('path', '')}"
        )
        print(
            "static_view_validation="
            f"available={static_view_validation.get('available')} "
            f"status={static_view_validation.get('status')} "
            f"checks={static_view_validation.get('checkRows', 0):,} "
            f"fail={static_view_validation.get('failRows', 0):,} "
            f"file={static_view_validation.get('path', '')}"
        )
        print(
            "project_status="
            f"available={project_status.get('available')} "
            f"status={project_status.get('status')} "
            f"scorecard={project_status.get('scorecardRows', 0):,} "
            f"roadmap={project_status.get('roadmapRows', 0):,} "
            f"confirm={project_status.get('confirmationRows', 0):,} "
            f"file={project_status.get('path', '')}"
        )
        print(
            "confirmation_impact="
            f"available={confirmation_impact.get('available')} "
            f"status={confirmation_impact.get('status')} "
            f"actions={confirmation_impact.get('actionRows', 0):,} "
            f"confirm={confirmation_impact.get('confirmationRows', 0):,} "
            f"guard_fail={confirmation_impact.get('guardFailRows', 0):,} "
            f"file={confirmation_impact.get('path', '')}"
        )
        print(
            "redline_actions="
            f"available={redline_actions.get('available')} "
            f"status={redline_actions.get('status')} "
            f"actions={redline_actions.get('actionRows', 0):,} "
            f"ready={redline_actions.get('readyToConfirmRows', 0):,} "
            f"write_cmds={redline_actions.get('writeCommandRows', 0):,} "
            f"guard_fail={redline_actions.get('guardFailRows', 0):,} "
            f"file={redline_actions.get('path', '')}"
        )
        print(
            "manual_review_worklist="
            f"available={manual_review_worklist.get('available')} "
            f"status={manual_review_worklist.get('status')} "
            f"worklist={manual_review_worklist.get('worklistRows', 0):,} "
            f"unique={manual_review_worklist.get('uniqueReviewIds', 0):,} "
            f"fail={manual_review_worklist.get('failRows', 0):,} "
            f"file={manual_review_worklist.get('path', '')}"
        )
        print(
            "next_actions="
            f"available={next_actions.get('available')} "
            f"status={next_actions.get('status')} "
            f"actions={next_actions.get('actionRows', 0):,} "
            f"confirm={next_actions.get('requiresConfirmationRows', 0):,} "
            f"manual={next_actions.get('manualReviewRows', 0):,} "
            f"file={next_actions.get('path', '')}"
        )
        print(
            "catalogue_audit="
            f"available={catalogue_audit.get('available')} "
            f"status={catalogue_audit.get('status')} "
            f"missing={catalogue_audit.get('missingLinks', 0):,} "
            f"conflicts={catalogue_audit.get('conflictLinks', 0):,} "
            f"source_missing={catalogue_audit.get('sourceMissingRows', 0):,} "
            f"file={catalogue_audit.get('path', '')}"
        )
        print(
            "catalogue_sync_preflight="
            f"available={catalogue_sync_preflight.get('available')} "
            f"status={catalogue_sync_preflight.get('status')} "
            f"ready={catalogue_sync_preflight.get('ready')} "
            f"planned={catalogue_sync_preflight.get('plannedLinkRows', 0):,} "
            f"guard_fail={catalogue_sync_preflight.get('guardFailRows', 0):,} "
            f"file={catalogue_sync_preflight.get('path', '')}"
        )
        print(
            "p2_formalize="
            f"available={p2_formalize.get('available')} "
            f"status={p2_formalize.get('status')} "
            f"changed={p2_formalize.get('changedRecords', 0):,} "
            f"source_vs_db_mismatches={p2_formalize.get('sourceVsDbMismatches', 0):,} "
            f"file={p2_formalize.get('path', '')}"
        )
        print(
            "rag_sync_plan="
            f"available={rag_sync_plan.get('available')} "
            f"status={rag_sync_plan.get('status')} "
            f"updates={rag_sync_plan.get('updateRows', 0):,} "
            f"classification_changes={rag_sync_plan.get('classificationChangeRows', 0):,} "
            f"file={rag_sync_plan.get('path', '')}"
        )
        print(
            "rag_text_coverage="
            f"available={rag_text_coverage.get('available')} "
            f"status={rag_text_coverage.get('status')} "
            f"with_text={rag_text_coverage.get('withText', 0):,} "
            f"without_text={rag_text_coverage.get('withoutText', 0):,} "
            f"priority={rag_text_coverage.get('priorityQueueRows', 0):,} "
            f"file={rag_text_coverage.get('path', '')}"
        )
        print(
            "rag_extract_plan="
            f"available={rag_extract_plan.get('available')} "
            f"status={rag_extract_plan.get('status')} "
            f"next_2026={rag_extract_plan.get('next2026Rows', 0):,} "
            f"next_2025={rag_extract_plan.get('next2025Rows', 0):,} "
            f"priority={rag_extract_plan.get('priorityRows', 0):,} "
            f"file={rag_extract_plan.get('path', '')}"
        )
        print(
            "rag_extract_preflight="
            f"available={rag_extract_preflight.get('available')} "
            f"status={rag_extract_preflight.get('status')} "
            f"ready={rag_extract_preflight.get('ready')} "
            f"rows={rag_extract_preflight.get('candidateRows', 0):,} "
            f"issues={rag_extract_preflight.get('issueRows', 0):,} "
            f"guard_fail={rag_extract_preflight.get('guardFailRows', 0):,} "
            f"file={rag_extract_preflight.get('path', '')}"
        )
        print(
            "rag_execution_packet="
            f"available={rag_execution_packet.get('available')} "
            f"status={rag_execution_packet.get('status')} "
            f"ready={rag_execution_packet.get('ready')} "
            f"attempts={rag_execution_packet.get('expectedAttemptRows', 0):,} "
            f"guard_fail={rag_execution_packet.get('guardFailRows', 0):,} "
            f"file={rag_execution_packet.get('path', '')}"
        )
        return

    data_json = json.dumps(reports, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    meta_json = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__REPORT_DATA__", data_json).replace("__BUILD_META__", meta_json)
    OUTPUT_HTML.write_text(html, encoding="utf-8")
    print(f"wrote {OUTPUT_HTML}")
    print(f"reports={meta['total']:,} classified={meta['classified']:,} unclassified={meta['unclassified']:,}")
    print(
        "rag="
        f"{meta['inRag']:,} text={meta['withText']:,} summary={meta['withSummary']:,} "
        f"pdf_missing={meta['sourceMissing']:,}"
    )
    for issue in DIAGNOSTIC_DEFS:
        item = diagnostics[issue]
        if issue == "ticker_alias":
            print(f"diagnostic {issue}: groups={item['count']:,} records={item['reportCount']:,}")
        else:
            print(f"diagnostic {issue}: records={item['reportCount']:,}")
    if health.get("available"):
        print(
            "health="
            f"ok={health.get('ok', 0):,} warn={health.get('warn', 0):,} fail={health.get('fail', 0):,}"
        )
    else:
        print(f"health=unavailable file={health.get('path', '')} error={health.get('error', '')}")
    if rule_candidates.get("available"):
        print(
            "rule_candidates="
            f"sets={rule_candidates.get('totalSets', 0):,} "
            f"candidates={rule_candidates.get('totalCandidates', 0):,} "
            f"approved={rule_candidates.get('approvedCount', 0):,} "
            f"pending={rule_candidates.get('pendingCount', 0):,}"
        )
    else:
        print(f"rule_candidates=unavailable file={rule_candidates.get('path', '')}")
    print(
        "p2_rule_plan="
        f"available={p2_rule_plan.get('available')} "
        f"ready={p2_rule_plan.get('ready')} "
        f"status={p2_rule_plan.get('status')} "
        f"approved={p2_rule_plan.get('approvedRows', 0):,} "
        f"actions={p2_rule_plan.get('actionRows', 0):,}"
    )
    print(
        "p2_fast_lane_preview="
        f"available={p2_fast_lane_preview.get('available')} "
        f"ready={p2_fast_lane_preview.get('ready')} "
        f"status={p2_fast_lane_preview.get('status')} "
        f"actions={p2_fast_lane_preview.get('actionRows', 0):,}"
    )
    print(
        "fast_lane_approval_preview="
        f"available={fast_lane_approval_preview.get('available')} "
        f"ready={fast_lane_approval_preview.get('ready')} "
        f"status={fast_lane_approval_preview.get('status')} "
        f"decisions={fast_lane_approval_preview.get('decisionRows', 0):,} "
        f"issues={fast_lane_approval_preview.get('issueRows', 0):,} "
        f"p2_actions={fast_lane_approval_preview.get('p2ActionRows', 0):,}"
    )
    print(
        "review_packets="
        f"available={review_packets.get('available')} "
        f"packets={review_packets.get('packetCount', 0):,} "
        f"pending={review_packets.get('pendingRows', 0):,} "
        f"rows={review_packets.get('packetRowsTotal', 0):,}"
    )
    print(
        "review_evidence="
        f"available={review_evidence.get('available')} "
        f"summary={review_evidence.get('summaryRows', 0):,} "
        f"samples={review_evidence.get('sampleRows', 0):,} "
        f"fast_lane={review_evidence.get('fastLaneRows', 0):,} "
        f"fast_lane_draft={review_evidence.get('fastLaneDraftRows', 0):,} "
        f"prefill_hints={review_evidence.get('prefillHintRows', 0):,}"
    )
    print(
        "review_import="
        f"available={review_import.get('available')} "
        f"status={review_import.get('status')} "
        f"changed={review_import.get('changedRows', 0):,} "
        f"issues={review_import.get('issueRows', 0):,}"
    )
    print(
        "artifact_manifest="
        f"available={artifact_manifest.get('available')} "
        f"artifacts={artifact_manifest.get('artifactCount', 0):,} "
        f"missing={artifact_manifest.get('missingCount', 0):,}"
    )
    print(
        "static_view_validation="
        f"available={static_view_validation.get('available')} "
        f"status={static_view_validation.get('status')} "
        f"checks={static_view_validation.get('checkRows', 0):,} "
        f"fail={static_view_validation.get('failRows', 0):,}"
    )
    print(
        "project_status="
        f"available={project_status.get('available')} "
        f"status={project_status.get('status')} "
        f"scorecard={project_status.get('scorecardRows', 0):,} "
        f"roadmap={project_status.get('roadmapRows', 0):,} "
        f"confirm={project_status.get('confirmationRows', 0):,}"
    )
    print(
        "confirmation_impact="
        f"available={confirmation_impact.get('available')} "
        f"status={confirmation_impact.get('status')} "
        f"actions={confirmation_impact.get('actionRows', 0):,} "
        f"confirm={confirmation_impact.get('confirmationRows', 0):,} "
        f"guard_fail={confirmation_impact.get('guardFailRows', 0):,}"
    )
    print(
        "redline_actions="
        f"available={redline_actions.get('available')} "
        f"status={redline_actions.get('status')} "
        f"actions={redline_actions.get('actionRows', 0):,} "
        f"ready={redline_actions.get('readyToConfirmRows', 0):,} "
        f"write_cmds={redline_actions.get('writeCommandRows', 0):,} "
        f"guard_fail={redline_actions.get('guardFailRows', 0):,}"
    )
    print(
        "manual_review_worklist="
        f"available={manual_review_worklist.get('available')} "
        f"status={manual_review_worklist.get('status')} "
        f"worklist={manual_review_worklist.get('worklistRows', 0):,} "
        f"unique={manual_review_worklist.get('uniqueReviewIds', 0):,} "
        f"fail={manual_review_worklist.get('failRows', 0):,}"
    )
    print(
        "next_actions="
        f"available={next_actions.get('available')} "
        f"status={next_actions.get('status')} "
        f"actions={next_actions.get('actionRows', 0):,} "
        f"confirm={next_actions.get('requiresConfirmationRows', 0):,} "
        f"manual={next_actions.get('manualReviewRows', 0):,}"
    )
    print(
        "catalogue_audit="
        f"available={catalogue_audit.get('available')} "
        f"status={catalogue_audit.get('status')} "
        f"missing={catalogue_audit.get('missingLinks', 0):,} "
        f"conflicts={catalogue_audit.get('conflictLinks', 0):,} "
        f"source_missing={catalogue_audit.get('sourceMissingRows', 0):,}"
    )
    print(
        "catalogue_sync_preflight="
        f"available={catalogue_sync_preflight.get('available')} "
        f"status={catalogue_sync_preflight.get('status')} "
        f"ready={catalogue_sync_preflight.get('ready')} "
        f"planned={catalogue_sync_preflight.get('plannedLinkRows', 0):,} "
        f"guard_fail={catalogue_sync_preflight.get('guardFailRows', 0):,}"
    )
    print(
        "p2_formalize="
        f"available={p2_formalize.get('available')} "
        f"status={p2_formalize.get('status')} "
        f"changed={p2_formalize.get('changedRecords', 0):,} "
        f"source_vs_db_mismatches={p2_formalize.get('sourceVsDbMismatches', 0):,}"
    )
    print(
        "rag_sync_plan="
        f"available={rag_sync_plan.get('available')} "
        f"status={rag_sync_plan.get('status')} "
        f"updates={rag_sync_plan.get('updateRows', 0):,} "
        f"classification_changes={rag_sync_plan.get('classificationChangeRows', 0):,}"
    )
    print(
        "rag_text_coverage="
        f"available={rag_text_coverage.get('available')} "
        f"status={rag_text_coverage.get('status')} "
        f"with_text={rag_text_coverage.get('withText', 0):,} "
        f"without_text={rag_text_coverage.get('withoutText', 0):,} "
        f"priority={rag_text_coverage.get('priorityQueueRows', 0):,}"
    )
    print(
        "rag_extract_plan="
        f"available={rag_extract_plan.get('available')} "
        f"status={rag_extract_plan.get('status')} "
        f"next_2026={rag_extract_plan.get('next2026Rows', 0):,} "
        f"next_2025={rag_extract_plan.get('next2025Rows', 0):,} "
        f"priority={rag_extract_plan.get('priorityRows', 0):,}"
    )
    print(
        "rag_extract_preflight="
        f"available={rag_extract_preflight.get('available')} "
        f"status={rag_extract_preflight.get('status')} "
        f"ready={rag_extract_preflight.get('ready')} "
        f"rows={rag_extract_preflight.get('candidateRows', 0):,} "
        f"issues={rag_extract_preflight.get('issueRows', 0):,} "
        f"guard_fail={rag_extract_preflight.get('guardFailRows', 0):,}"
    )
    print(
        "rag_execution_packet="
        f"available={rag_execution_packet.get('available')} "
        f"status={rag_execution_packet.get('status')} "
        f"ready={rag_execution_packet.get('ready')} "
        f"attempts={rag_execution_packet.get('expectedAttemptRows', 0):,} "
        f"guard_fail={rag_execution_packet.get('guardFailRows', 0):,}"
    )


if __name__ == "__main__":
    main()
