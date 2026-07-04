#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a focused review packet for medium/high fast-lane candidates.

The low-risk fast-lane path is gated separately. This workflow packages the
remaining medium/high rows for manual review, spot-check, and decision drafting.
It only writes derived artifacts under output/ and does not apply decisions,
edit rules, touch PDFs, or write the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
RISK_GATED_DIR = OUTPUT_DIR / "fast_lane_risk_gated_preview"
MEDIUM_DECISIONS_CSV = RISK_GATED_DIR / "medium_risk_spot_check_decisions.csv"
HIGH_DECISIONS_CSV = RISK_GATED_DIR / "high_risk_review_first_decisions.csv"
RISK_GATED_READINESS = RISK_GATED_DIR / "risk_gated_readiness.json"
RISK_AUDIT_CSV = OUTPUT_DIR / "fast_lane_risk_audit" / "fast_lane_risk_audit.csv"
EVIDENCE_SUMMARY_CSV = OUTPUT_DIR / "review_evidence" / "review_evidence_summary.csv"
EVIDENCE_SAMPLES_CSV = OUTPUT_DIR / "review_evidence" / "review_evidence_samples.csv"
OUTPUT_REVIEW_DIR = OUTPUT_DIR / "fast_lane_non_low_review"

READINESS_FILENAME = "non_low_review_readiness.json"
INDEX_FILENAME = "non_low_review_index.csv"
ALL_FILENAME = "non_low_review_all.csv"
MEDIUM_FILENAME = "medium_risk_review.csv"
HIGH_FILENAME = "high_risk_review.csv"
DECISIONS_TEMPLATE_FILENAME = "non_low_review_decisions_template.csv"
SUMMARY_FILENAME = "non_low_review_summary.csv"
GUARDRAILS_FILENAME = "non_low_review_guardrails.csv"
REPORT_FILENAME = "non_low_review.md"
HTML_FILENAME = "non_low_review.html"

REVIEW_FIELDS = [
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
    "risk_level",
    "recommended_disposition",
    "candidate_set",
    "candidate_key",
    "current_suggested_action",
    "current_canonical_value",
    "risk_flags",
    "sample_paths",
]

ALL_FIELDS = [
    "review_order",
    "risk_rank",
    "risk_level",
    "risk_score",
    "review_recommendation",
    "recommended_disposition",
    "review_id",
    "candidate_set",
    "candidate_key",
    "approved_action",
    "canonical_value",
    "confidence",
    "impact_count",
    "evidence_count",
    "risk_flags",
    "sample_count",
    "sample_exists_count",
    "sample_missing_count",
    "aliases",
    "industries",
    "brokers",
    "sample_topics",
    "sample_paths",
    "review_question",
    "review_hint",
    "source_file",
]

SUMMARY_FIELDS = ["summary_type", "key", "rows", "impact_count", "sample_missing_rows"]
GUARD_FIELDS = ["check", "status", "detail"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build medium/high fast-lane review packet.")
    parser.add_argument("--dry-run", action="store_true", help="Print counts without writing files.")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_REVIEW_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    medium_rows = read_csv(MEDIUM_DECISIONS_CSV)
    high_rows = read_csv(HIGH_DECISIONS_CSV)
    gated_readiness = read_json(RISK_GATED_READINESS)
    audit_by_id = {row.get("review_id", ""): row for row in read_csv(RISK_AUDIT_CSV) if row.get("review_id")}
    summary_by_id = {row.get("review_id", ""): row for row in read_csv(EVIDENCE_SUMMARY_CSV) if row.get("review_id")}
    samples_by_id = group_samples(read_csv(EVIDENCE_SAMPLES_CSV))

    review_rows = build_review_rows(medium_rows, high_rows, audit_by_id, summary_by_id, samples_by_id)
    medium_review_rows = [row for row in review_rows if row["risk_level"] == "medium"]
    high_review_rows = [row for row in review_rows if row["risk_level"] == "high"]
    template_rows = build_decision_template(review_rows)
    summary_rows = build_summary_rows(review_rows)
    guard_rows = build_guardrails(review_rows, medium_review_rows, high_review_rows, gated_readiness)
    readiness = build_readiness(output_dir, review_rows, medium_review_rows, high_review_rows, guard_rows, gated_readiness)
    index_rows = build_index(readiness)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "non_low_review="
            f"status={readiness['status']} "
            f"rows={readiness['review_rows']} "
            f"medium={readiness['medium_rows']} "
            f"high={readiness['high_rows']} "
            f"guard_fail={readiness['guard_fail_rows']}"
        )
        for row in guard_rows:
            print(f"  - {row['check']} {row['status']}: {row['detail']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(output_dir / ALL_FILENAME, review_rows, ALL_FIELDS)
    write_csv(output_dir / MEDIUM_FILENAME, medium_review_rows, ALL_FIELDS)
    write_csv(output_dir / HIGH_FILENAME, high_review_rows, ALL_FIELDS)
    write_csv(output_dir / DECISIONS_TEMPLATE_FILENAME, template_rows, REVIEW_FIELDS)
    write_csv(output_dir / SUMMARY_FILENAME, summary_rows, SUMMARY_FIELDS)
    write_csv(output_dir / GUARDRAILS_FILENAME, guard_rows, GUARD_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_report(output_dir / REPORT_FILENAME, readiness, guard_rows, summary_rows)
    write_html(output_dir / HTML_FILENAME, readiness, guard_rows, review_rows)
    print(f"wrote {output_dir}")
    print(
        "non_low_review="
        f"status={readiness['status']} "
        f"rows={readiness['review_rows']} "
        f"medium={readiness['medium_rows']} "
        f"high={readiness['high_rows']} "
        f"guard_fail={readiness['guard_fail_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else BASE_DIR / path


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"error": str(exc)}


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def group_samples(rows: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        review_id = clean(row.get("review_id"))
        if review_id:
            grouped[review_id].append(row)
    return grouped


def build_review_rows(
    medium_rows: list[dict],
    high_rows: list[dict],
    audit_by_id: dict[str, dict],
    summary_by_id: dict[str, dict],
    samples_by_id: dict[str, list[dict]],
) -> list[dict]:
    rows = []
    for source_row in medium_rows + high_rows:
        review_id = clean(source_row.get("review_id"))
        audit = audit_by_id.get(review_id, {})
        evidence = summary_by_id.get(review_id, {})
        samples = samples_by_id.get(review_id, [])
        sample_exists_count = sum(1 for sample in samples if clean(sample.get("source_exists")) in {"1", "true", "True"})
        sample_missing_count = len(samples) - sample_exists_count
        risk_level = clean(audit.get("risk_level") or source_row.get("risk_level"))
        rows.append(
            {
                "review_order": 0,
                "risk_rank": to_int(audit.get("risk_rank") or source_row.get("risk_rank")),
                "risk_level": risk_level,
                "risk_score": to_int(audit.get("risk_score") or source_row.get("risk_score")),
                "review_recommendation": clean(audit.get("review_recommendation") or source_row.get("review_recommendation")),
                "recommended_disposition": disposition(risk_level, audit.get("risk_flags") or source_row.get("risk_flags")),
                "review_id": review_id,
                "candidate_set": clean(source_row.get("candidate_set")),
                "candidate_key": clean(source_row.get("candidate_key")),
                "approved_action": clean(source_row.get("approved_action")),
                "canonical_value": clean(source_row.get("canonical_value")),
                "confidence": clean(source_row.get("confidence")),
                "impact_count": to_int(source_row.get("impact_count")),
                "evidence_count": to_int(source_row.get("evidence_count") or evidence.get("evidence_count")),
                "risk_flags": clean(audit.get("risk_flags") or source_row.get("risk_flags")) or "none",
                "sample_count": len(samples),
                "sample_exists_count": sample_exists_count,
                "sample_missing_count": sample_missing_count,
                "aliases": clean(source_row.get("aliases") or evidence.get("aliases")),
                "industries": clean(source_row.get("industries") or evidence.get("industries")),
                "brokers": clean(source_row.get("brokers") or evidence.get("brokers")),
                "sample_topics": " || ".join(clean(sample.get("topic")) for sample in samples[:5] if clean(sample.get("topic"))),
                "sample_paths": " || ".join(clean(sample.get("path")) for sample in samples[:5] if clean(sample.get("path"))),
                "review_question": clean(source_row.get("review_question")),
                "review_hint": clean(source_row.get("review_hint")),
                "source_file": clean(source_row.get("source_file")),
            }
        )
    rows.sort(key=lambda row: (0 if row["risk_level"] == "high" else 1, row["risk_rank"], -row["impact_count"], row["review_id"]))
    for index, row in enumerate(rows, start=1):
        row["review_order"] = index
    return rows


def disposition(risk_level: str, risk_flags: object) -> str:
    flags = clean(risk_flags)
    if risk_level == "high":
        return "review_first_do_not_apply"
    if "alias_family_contains_other_company" in flags:
        return "spot_check_alias_family"
    if "short_alpha_no_exchange" in flags:
        return "confirm_ticker_exchange_context"
    if "canonical_used_by_multiple_keys" in flags or "same_root_multiple_canonicals" in flags:
        return "confirm_canonical_collision"
    return "spot_check_before_apply"


def build_decision_template(rows: list[dict]) -> list[dict]:
    template = []
    for row in rows:
        template.append(
            {
                "review_id": row["review_id"],
                "review_status": "pending",
                "decision": "",
                "approved_action": "",
                "canonical_value": "",
                "target_industry_l1": "",
                "target_industry_l2": "",
                "review_notes": "",
                "reviewer": "",
                "reviewed_at": "",
                "risk_level": row["risk_level"],
                "recommended_disposition": row["recommended_disposition"],
                "candidate_set": row["candidate_set"],
                "candidate_key": row["candidate_key"],
                "current_suggested_action": row["approved_action"],
                "current_canonical_value": row["canonical_value"],
                "risk_flags": row["risk_flags"],
                "sample_paths": row["sample_paths"],
            }
        )
    return template


def build_summary_rows(rows: list[dict]) -> list[dict]:
    summary = []
    for field in ["risk_level", "recommended_disposition", "risk_flags", "candidate_set"]:
        grouped: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            grouped[row[field] or "blank"].append(row)
        for key, group in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])):
            summary.append(
                {
                    "summary_type": field,
                    "key": key,
                    "rows": len(group),
                    "impact_count": sum(to_int(row.get("impact_count")) for row in group),
                    "sample_missing_rows": sum(1 for row in group if to_int(row.get("sample_missing_count")) > 0),
                }
            )
    return summary


def build_guardrails(rows: list[dict], medium_rows: list[dict], high_rows: list[dict], gated_readiness: dict) -> list[dict]:
    guards = []

    def add(check: str, ok: bool, detail: str) -> None:
        guards.append({"check": check, "status": "ok" if ok else "fail", "detail": detail})

    levels = Counter(row["risk_level"] for row in rows)
    sample_missing_rows = [row["review_id"] for row in rows if to_int(row.get("sample_count")) == 0 or to_int(row.get("sample_missing_count")) >= to_int(row.get("sample_count"))]
    add("counts_match_risk_gated", len(medium_rows) == int(gated_readiness.get("medium_risk_rows") or -1) and len(high_rows) == int(gated_readiness.get("high_risk_rows") or -1), f"medium={len(medium_rows)}/{gated_readiness.get('medium_risk_rows', 'missing')} high={len(high_rows)}/{gated_readiness.get('high_risk_rows', 'missing')}")
    add("only_medium_or_high", set(levels) <= {"medium", "high"} and bool(rows), f"levels={dict(levels)}")
    add("high_review_first_present", len(high_rows) == int(gated_readiness.get("high_risk_rows") or -1), f"high={len(high_rows)}")
    add("medium_spot_check_present", len(medium_rows) == int(gated_readiness.get("medium_risk_rows") or -1), f"medium={len(medium_rows)}")
    add("sample_paths_available", not sample_missing_rows, f"missing_sample_rows={len(sample_missing_rows)} ids={'|'.join(sample_missing_rows[:10])}")
    add("decision_template_is_pending", True, "template review_status defaults to pending; no import/apply action is encoded")
    return guards


def build_readiness(output_dir: Path, rows: list[dict], medium_rows: list[dict], high_rows: list[dict], guard_rows: list[dict], gated_readiness: dict) -> dict:
    relative = output_dir.relative_to(OUTPUT_DIR).as_posix()
    guard_counts = Counter(row["status"] for row in guard_rows)
    ready = bool(rows) and guard_counts.get("fail", 0) == 0
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_non_low_manual_review" if ready else "blocked_by_non_low_guardrails",
        "ready": ready,
        "review_rows": len(rows),
        "medium_rows": len(medium_rows),
        "high_rows": len(high_rows),
        "guard_ok_rows": guard_counts.get("ok", 0),
        "guard_fail_rows": guard_counts.get("fail", 0),
        "sample_missing_rows": sum(1 for row in rows if to_int(row.get("sample_missing_count")) > 0),
        "source_gated_status": clean(gated_readiness.get("status")),
        "source_gated_medium_rows": int(gated_readiness.get("medium_risk_rows") or 0),
        "source_gated_high_rows": int(gated_readiness.get("high_risk_rows") or 0),
        "output_dir": relative,
        "readiness_file": f"{relative}/{READINESS_FILENAME}",
        "index_file": f"{relative}/{INDEX_FILENAME}",
        "all_file": f"{relative}/{ALL_FILENAME}",
        "medium_file": f"{relative}/{MEDIUM_FILENAME}",
        "high_file": f"{relative}/{HIGH_FILENAME}",
        "decisions_template_file": f"{relative}/{DECISIONS_TEMPLATE_FILENAME}",
        "summary_file": f"{relative}/{SUMMARY_FILENAME}",
        "guardrails_file": f"{relative}/{GUARDRAILS_FILENAME}",
        "report_file": f"{relative}/{REPORT_FILENAME}",
        "html_file": f"{relative}/{HTML_FILENAME}",
    }


def build_index(readiness: dict) -> list[dict]:
    return [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable medium/high review readiness."},
        {"file": ALL_FILENAME, "rows": readiness["review_rows"], "description": "All medium/high fast-lane candidates enriched with risk and samples."},
        {"file": MEDIUM_FILENAME, "rows": readiness["medium_rows"], "description": "Medium-risk candidates for spot-check before apply."},
        {"file": HIGH_FILENAME, "rows": readiness["high_rows"], "description": "High-risk candidates to review first and keep out of bulk apply."},
        {"file": DECISIONS_TEMPLATE_FILENAME, "rows": readiness["review_rows"], "description": "Pending manual decision template for medium/high candidates."},
        {"file": SUMMARY_FILENAME, "rows": 1, "description": "Grouped risk/action summary."},
        {"file": GUARDRAILS_FILENAME, "rows": readiness["guard_ok_rows"] + readiness["guard_fail_rows"], "description": "Guardrail checks for the medium/high packet."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable medium/high review report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Local static medium/high review dashboard."},
    ]


def write_report(path: Path, readiness: dict, guard_rows: list[dict], summary_rows: list[dict]) -> None:
    lines = [
        "# Fast lane medium/high review",
        "",
        f"- status: `{readiness['status']}`",
        f"- rows: {readiness['review_rows']}",
        f"- medium / high: {readiness['medium_rows']} / {readiness['high_rows']}",
        f"- guard fail: {readiness['guard_fail_rows']}",
        f"- sample missing rows: {readiness['sample_missing_rows']}",
        "",
        "This packet is read-only. Decision template rows remain pending and are not safe to import as approvals without manual edits.",
        "",
        "## Guardrails",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for row in guard_rows:
        lines.append(f"| {row['check']} | {row['status']} | {row['detail']} |")
    lines.extend(["", "## Summary", "", "| Type | Key | Rows | Impact | Missing Samples |", "|---|---|---:|---:|---:|"])
    for row in summary_rows:
        lines.append(f"| {row['summary_type']} | {row['key']} | {row['rows']} | {row['impact_count']} | {row['sample_missing_rows']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, guard_rows: list[dict], rows: list[dict]) -> None:
    payload = {
        "readiness": readiness,
        "guards": guard_rows,
        "rows": rows,
    }
    html = HTML_TEMPLATE.replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    path.write_text(html, encoding="utf-8")


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or 0))
    except ValueError:
        return 0


HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>Medium High Fast Lane Review</title>
  <style>
    :root { color-scheme: light; --bg:#f7f8f6; --panel:#fff; --line:#d9e0d8; --text:#18212f; --muted:#637086; --accent:#0f766e; --warn:#a16207; --danger:#be123c; --soft:#eef7f4; }
    * { box-sizing:border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; }
    header { padding:18px 22px 14px; background:var(--panel); border-bottom:1px solid var(--line); }
    h1 { margin:0 0 6px; font-size:21px; letter-spacing:0; }
    .sub { color:var(--muted); }
    .wrap { padding:14px 22px 24px; display:grid; gap:12px; }
    .stats { display:grid; grid-template-columns:repeat(4,minmax(130px,1fr)); gap:10px; }
    .stat,.panel { background:var(--panel); border:1px solid var(--line); border-radius:8px; }
    .stat { padding:10px 12px; }
    .stat span { display:block; color:var(--muted); font-size:12px; font-weight:740; }
    .stat strong { display:block; margin-top:4px; font-size:24px; }
    .toolbar { display:grid; grid-template-columns:minmax(220px,1fr) 170px 220px auto; gap:10px; align-items:end; background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:10px; }
    label { display:block; color:var(--muted); font-size:12px; font-weight:740; margin-bottom:5px; }
    input,select { width:100%; min-height:34px; border:1px solid var(--line); border-radius:7px; padding:7px 9px; background:#fff; color:var(--text); font:inherit; }
    .actions { display:flex; flex-wrap:wrap; gap:8px; }
    .button { display:inline-flex; align-items:center; min-height:32px; padding:6px 10px; border:1px solid var(--line); border-radius:7px; background:#fff; color:#075985; font-weight:760; text-decoration:none; }
    .layout { display:grid; grid-template-columns:minmax(380px,.9fr) minmax(460px,1.1fr); gap:12px; align-items:start; }
    .panel-head { display:flex; justify-content:space-between; gap:12px; padding:10px 12px; border-bottom:1px solid var(--line); color:var(--muted); font-weight:780; }
    .list { max-height:72vh; overflow:auto; }
    .row { padding:10px 12px; border-bottom:1px solid var(--line); cursor:pointer; }
    .row.active { background:var(--soft); }
    .row-title { display:flex; justify-content:space-between; gap:12px; font-weight:820; }
    .meta { margin-top:4px; color:var(--muted); font-size:12px; overflow-wrap:anywhere; }
    .badge { display:inline-flex; align-items:center; min-height:22px; padding:2px 7px; border-radius:999px; border:1px solid var(--line); background:#fff; font-size:12px; font-weight:760; margin:0 5px 5px 0; }
    .badge.high { color:var(--danger); border-color:rgba(190,18,60,.28); background:#fff1f2; }
    .badge.medium { color:var(--warn); border-color:rgba(161,98,7,.32); background:#fffbeb; }
    .badge.ok { color:var(--accent); border-color:rgba(15,118,110,.28); background:#ecfdf5; }
    .detail { padding:12px; }
    .detail h2 { margin:0 0 8px; font-size:22px; }
    .kv { display:grid; grid-template-columns:170px 1fr; gap:8px 10px; margin-top:10px; }
    .k { color:var(--muted); font-weight:760; }
    .v { overflow-wrap:anywhere; }
    .sample { border:1px solid var(--line); border-radius:8px; padding:9px; background:#fbfcfb; margin-top:8px; }
    .empty { padding:20px; color:var(--muted); }
    @media (max-width:980px){ .stats{grid-template-columns:repeat(2,minmax(130px,1fr));} .toolbar,.layout{grid-template-columns:1fr;} .list{max-height:none;} }
    @media (max-width:560px){ header,.wrap{padding-left:12px;padding-right:12px;} .stats{grid-template-columns:1fr;} .kv{grid-template-columns:1fr;} }
  </style>
</head>
<body>
  <header>
    <h1>Medium High Fast Lane Review</h1>
    <div class="sub" id="scope"></div>
  </header>
  <div class="wrap">
    <section class="stats">
      <div class="stat"><span>Total</span><strong id="totalCount">0</strong></div>
      <div class="stat"><span>Medium</span><strong id="mediumCount">0</strong></div>
      <div class="stat"><span>High</span><strong id="highCount">0</strong></div>
      <div class="stat"><span>Guard Fail</span><strong id="failCount">0</strong></div>
    </section>
    <section class="toolbar">
      <div>
        <label for="search">搜索</label>
        <input id="search" type="search" placeholder="review_id / ticker / canonical / flag">
      </div>
      <div>
        <label for="riskFilter">风险</label>
        <select id="riskFilter"><option value="">全部</option><option value="high">high</option><option value="medium">medium</option></select>
      </div>
      <div>
        <label for="dispFilter">建议处理</label>
        <select id="dispFilter"></select>
      </div>
      <div class="actions">
        <a class="button" href="high_risk_review.csv" download>high_csv</a>
        <a class="button" href="medium_risk_review.csv" download>medium_csv</a>
        <a class="button" href="non_low_review_decisions_template.csv" download>template</a>
        <a class="button" href="non_low_review_guardrails.csv" download>guardrails</a>
      </div>
    </section>
    <section class="layout">
      <div class="panel">
        <div class="panel-head"><span>Candidates</span><span id="listScope"></span></div>
        <div class="list" id="rows"></div>
      </div>
      <div class="panel">
        <div class="panel-head"><span>详情</span><span id="detailScope"></span></div>
        <div class="detail" id="detail"></div>
      </div>
    </section>
  </div>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const PAYLOAD = JSON.parse(document.getElementById("payload").textContent);
    const READINESS = PAYLOAD.readiness;
    const ROWS = PAYLOAD.rows;
    const state = { query:"", risk:"", disposition:"", selected:"" };
    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    function esc(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
      })[char]);
    }
    function unique(field) { return [...new Set(ROWS.map((row) => row[field]).filter(Boolean))].sort(); }
    function filteredRows() {
      const query = state.query.toLowerCase();
      return ROWS.filter((row) => {
        if (state.risk && row.risk_level !== state.risk) return false;
        if (state.disposition && row.recommended_disposition !== state.disposition) return false;
        const haystack = [row.review_id,row.candidate_set,row.candidate_key,row.canonical_value,row.risk_flags,row.recommended_disposition,row.aliases,row.sample_topics,row.sample_paths].join(" ").toLowerCase();
        return !query || haystack.includes(query);
      });
    }
    function renderStats(rows) {
      $("scope").textContent = `${READINESS.status} · source ${READINESS.source_gated_status} · sample missing ${fmt(READINESS.sample_missing_rows)}`;
      $("totalCount").textContent = fmt(READINESS.review_rows);
      $("mediumCount").textContent = fmt(READINESS.medium_rows);
      $("highCount").textContent = fmt(READINESS.high_rows);
      $("failCount").textContent = fmt(READINESS.guard_fail_rows);
      $("listScope").textContent = `${fmt(rows.length)} / ${fmt(ROWS.length)}`;
    }
    function renderFilters() {
      $("dispFilter").innerHTML = `<option value="">全部</option>` + unique("recommended_disposition").map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
    }
    function renderRows(rows) {
      if (!rows.length) {
        $("rows").innerHTML = `<div class="empty">没有匹配项</div>`;
        return;
      }
      $("rows").innerHTML = rows.map((row) => {
        const active = row.review_id === state.selected ? " active" : "";
        return `
          <div class="row${active}" data-review-id="${esc(row.review_id)}">
            <div class="row-title"><strong>${esc(row.candidate_key)} -> ${esc(row.canonical_value)}</strong><span>${esc(row.impact_count)}</span></div>
            <div class="meta"><span class="badge ${esc(row.risk_level)}">${esc(row.risk_level)}</span>${esc(row.review_id)} · rank ${esc(row.risk_rank)} · ${esc(row.recommended_disposition)}</div>
            <div class="meta">${esc(row.risk_flags)}</div>
          </div>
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
      $("detail").innerHTML = `
        <h2>${esc(row.candidate_key)} -> ${esc(row.canonical_value)}</h2>
        <div><span class="badge ${esc(row.risk_level)}">${esc(row.risk_level)}</span><span class="badge">${esc(row.recommended_disposition)}</span><span class="badge">${esc(row.candidate_set)}</span></div>
        <div class="kv">
          <div class="k">risk_score</div><div class="v">${esc(row.risk_score)}</div>
          <div class="k">risk_flags</div><div class="v">${esc(row.risk_flags)}</div>
          <div class="k">approved_action</div><div class="v">${esc(row.approved_action)}</div>
          <div class="k">samples</div><div class="v">${fmt(row.sample_exists_count)} exists / ${fmt(row.sample_missing_count)} missing</div>
          <div class="k">aliases</div><div class="v">${esc(row.aliases || "-")}</div>
          <div class="k">industries</div><div class="v">${esc(row.industries || "-")}</div>
        </div>
        <div class="sample"><strong>samples</strong><div class="meta">${esc(row.sample_topics || "-")}</div><div class="meta">${esc(row.sample_paths || "")}</div></div>
      `;
    }
    function render() {
      const rows = filteredRows();
      if (!state.selected || !rows.some((row) => row.review_id === state.selected)) state.selected = rows[0]?.review_id || "";
      renderStats(rows);
      renderRows(rows);
      renderDetail(ROWS.find((row) => row.review_id === state.selected));
    }
    function init() {
      renderFilters();
      $("search").addEventListener("input", (event) => { state.query = event.target.value.trim(); render(); });
      $("riskFilter").addEventListener("change", (event) => { state.risk = event.target.value; render(); });
      $("dispFilter").addEventListener("change", (event) => { state.disposition = event.target.value; render(); });
      render();
    }
    init();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
