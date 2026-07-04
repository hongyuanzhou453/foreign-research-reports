#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a spot-check packet for low-risk fast-lane approval candidates.

This derived workflow reads the risk-gated low-risk decisions plus existing
review evidence. It writes a focused confirmation packet under output/ without
applying decisions, editing rules, touching PDFs, or writing the RAG database.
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
LOW_DECISIONS_CSV = RISK_GATED_DIR / "low_risk_decisions_preview.csv"
RISK_GATED_READINESS = RISK_GATED_DIR / "risk_gated_readiness.json"
EVIDENCE_SUMMARY_CSV = OUTPUT_DIR / "review_evidence" / "review_evidence_summary.csv"
EVIDENCE_SAMPLES_CSV = OUTPUT_DIR / "review_evidence" / "review_evidence_samples.csv"
SPOT_CHECK_DIR = OUTPUT_DIR / "fast_lane_low_risk_spot_check"

READINESS_FILENAME = "low_risk_spot_check_readiness.json"
INDEX_FILENAME = "low_risk_spot_check_index.csv"
ALL_FILENAME = "low_risk_spot_check_all.csv"
SAMPLE_FILENAME = "low_risk_spot_check_sample.csv"
SUMMARY_FILENAME = "low_risk_spot_check_summary.csv"
REPORT_FILENAME = "low_risk_spot_check.md"
HTML_FILENAME = "low_risk_spot_check.html"

ALL_FIELDS = [
    "spot_check_rank",
    "selected_for_spot_check",
    "spot_check_reason",
    "review_id",
    "candidate_set",
    "candidate_key",
    "canonical_value",
    "approved_action",
    "confidence",
    "impact_count",
    "risk_level",
    "risk_score",
    "risk_flags",
    "review_recommendation",
    "evidence_count",
    "sample_count",
    "sample_exists_count",
    "sample_missing_count",
    "sample_topics",
    "sample_paths",
    "years",
    "brokers",
    "industries",
    "aliases",
    "source_file",
]

SUMMARY_FIELDS = [
    "summary_type",
    "key",
    "rows",
    "impact_count",
    "selected_rows",
    "sample_missing_rows",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build low-risk fast-lane spot-check packet.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned counts without writing files.")
    parser.add_argument("--sample-size", type=int, default=24, help="Target spot-check sample size.")
    parser.add_argument("--low-decisions", type=Path, default=LOW_DECISIONS_CSV, help="Low-risk decisions CSV.")
    parser.add_argument("--output-dir", type=Path, default=SPOT_CHECK_DIR, help="Spot-check output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    low_decisions_path = resolve_workspace_path(args.low_decisions)
    output_dir = resolve_workspace_path(args.output_dir)
    low_rows = read_csv(low_decisions_path)
    summary_by_id = {row.get("review_id", ""): row for row in read_csv(EVIDENCE_SUMMARY_CSV) if row.get("review_id")}
    samples_by_id = group_samples(read_csv(EVIDENCE_SAMPLES_CSV))
    enriched_rows = enrich_rows(low_rows, summary_by_id, samples_by_id)
    selected_ids, selected_reasons = select_spot_check_rows(enriched_rows, args.sample_size)
    final_rows = finalize_rows(enriched_rows, selected_ids, selected_reasons)
    sample_rows = [row for row in final_rows if row["selected_for_spot_check"] == "1"]
    summary_rows = build_summary_rows(final_rows)
    gated_readiness = read_json(RISK_GATED_READINESS)
    readiness = build_readiness(output_dir, low_decisions_path, gated_readiness, final_rows, sample_rows, summary_rows, args.sample_size)
    index_rows = build_index(readiness)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "low_risk_spot_check="
            f"status={readiness['status']} "
            f"rows={readiness['low_risk_rows']} "
            f"sample={readiness['spot_check_rows']} "
            f"sample_target={readiness['sample_size_target']} "
            f"missing_sample_rows={readiness['missing_sample_rows']} "
            f"blocking={readiness['blocking_issue_rows']}"
        )
        for row in summary_rows[:8]:
            print(f"  - {row['summary_type']} {row['key']} rows={row['rows']} selected={row['selected_rows']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(output_dir / ALL_FILENAME, final_rows, ALL_FIELDS)
    write_csv(output_dir / SAMPLE_FILENAME, sample_rows, ALL_FIELDS)
    write_csv(output_dir / SUMMARY_FILENAME, summary_rows, SUMMARY_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_report(output_dir / REPORT_FILENAME, readiness, summary_rows, sample_rows)
    write_html(output_dir / HTML_FILENAME, readiness, summary_rows, final_rows)
    print(f"wrote {output_dir}")
    print(
        "low_risk_spot_check="
        f"status={readiness['status']} "
        f"rows={readiness['low_risk_rows']} "
        f"sample={readiness['spot_check_rows']} "
        f"missing_sample_rows={readiness['missing_sample_rows']} "
        f"blocking={readiness['blocking_issue_rows']}"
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


def enrich_rows(low_rows: list[dict], summary_by_id: dict[str, dict], samples_by_id: dict[str, list[dict]]) -> list[dict]:
    rows = []
    for row in low_rows:
        review_id = clean(row.get("review_id"))
        summary = summary_by_id.get(review_id, {})
        samples = samples_by_id.get(review_id, [])
        sample_exists_count = sum(1 for sample in samples if clean(sample.get("source_exists")) in {"1", "true", "True"})
        sample_missing_count = len(samples) - sample_exists_count
        rows.append(
            {
                "review_id": review_id,
                "candidate_set": clean(row.get("candidate_set")),
                "candidate_key": clean(row.get("candidate_key")),
                "canonical_value": clean(row.get("canonical_value")),
                "approved_action": clean(row.get("approved_action")),
                "confidence": clean(row.get("confidence")),
                "impact_count": to_int(row.get("impact_count")),
                "risk_level": clean(row.get("risk_level")),
                "risk_score": to_int(row.get("risk_score")),
                "risk_flags": clean(row.get("risk_flags")) or "none",
                "review_recommendation": clean(row.get("review_recommendation")),
                "evidence_count": to_int(row.get("evidence_count") or summary.get("evidence_count")),
                "sample_count": len(samples),
                "sample_exists_count": sample_exists_count,
                "sample_missing_count": sample_missing_count,
                "sample_topics": clean(row.get("sample_topics")),
                "sample_paths": clean(row.get("sample_paths")),
                "years": clean(row.get("years")),
                "brokers": clean(row.get("brokers")),
                "industries": clean(row.get("industries")),
                "aliases": clean(row.get("aliases") or summary.get("aliases")),
                "source_file": clean(row.get("source_file")),
            }
        )
    return sorted(rows, key=lambda item: (-item["impact_count"], item["review_id"]))


def select_spot_check_rows(rows: list[dict], target_size: int) -> tuple[set[str], dict[str, list[str]]]:
    selected: set[str] = set()
    reasons: dict[str, list[str]] = defaultdict(list)

    def add(row: dict, reason: str) -> None:
        review_id = row["review_id"]
        selected.add(review_id)
        if reason not in reasons[review_id]:
            reasons[review_id].append(reason)

    for row in rows[: min(10, len(rows))]:
        add(row, "top_impact")

    for field in ["candidate_set", "approved_action", "risk_flags"]:
        grouped: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            grouped[row[field] or "blank"].append(row)
        for key, group in grouped.items():
            limit = 2 if field == "risk_flags" else 3
            for row in sorted(group, key=lambda item: (-item["impact_count"], item["review_id"]))[:limit]:
                add(row, f"{field}:{key}")

    missing_sample_rows = [row for row in rows if row["sample_count"] == 0 or row["sample_missing_count"] >= row["sample_count"]]
    for row in missing_sample_rows:
        add(row, "sample_gap")

    remaining = [row for row in rows if row["review_id"] not in selected]
    for row in remaining:
        if len(selected) >= target_size:
            break
        add(row, "fill_by_impact")

    return selected, reasons


def finalize_rows(rows: list[dict], selected_ids: set[str], selected_reasons: dict[str, list[str]]) -> list[dict]:
    final_rows = []
    selected_rank = 0
    for row in rows:
        next_row = dict(row)
        if row["review_id"] in selected_ids:
            selected_rank += 1
            next_row["spot_check_rank"] = selected_rank
            next_row["selected_for_spot_check"] = "1"
            next_row["spot_check_reason"] = " | ".join(selected_reasons.get(row["review_id"], []))
        else:
            next_row["spot_check_rank"] = ""
            next_row["selected_for_spot_check"] = "0"
            next_row["spot_check_reason"] = ""
        final_rows.append(next_row)
    return final_rows


def build_summary_rows(rows: list[dict]) -> list[dict]:
    summary_rows = []
    for field in ["candidate_set", "approved_action", "risk_flags"]:
        grouped: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            grouped[row[field] or "blank"].append(row)
        for key, group in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])):
            summary_rows.append(
                {
                    "summary_type": field,
                    "key": key,
                    "rows": len(group),
                    "impact_count": sum(to_int(row.get("impact_count")) for row in group),
                    "selected_rows": sum(1 for row in group if row.get("selected_for_spot_check") == "1"),
                    "sample_missing_rows": sum(1 for row in group if to_int(row.get("sample_missing_count")) > 0),
                }
            )
    return summary_rows


def build_readiness(
    output_dir: Path,
    low_decisions_path: Path,
    gated_readiness: dict,
    rows: list[dict],
    sample_rows: list[dict],
    summary_rows: list[dict],
    sample_size: int,
) -> dict:
    relative = output_dir.relative_to(OUTPUT_DIR).as_posix()
    missing_sample_rows = sum(1 for row in rows if to_int(row.get("sample_count")) == 0 or to_int(row.get("sample_missing_count")) >= to_int(row.get("sample_count")))
    blocking_issue_rows = missing_sample_rows
    status = "ready_for_low_risk_spot_check" if rows and not blocking_issue_rows else "needs_evidence_repair"
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "ready": bool(rows) and blocking_issue_rows == 0,
        "low_risk_rows": len(rows),
        "spot_check_rows": len(sample_rows),
        "sample_size_target": sample_size,
        "selected_coverage_ratio": round(len(sample_rows) / len(rows), 4) if rows else 0,
        "missing_sample_rows": missing_sample_rows,
        "blocking_issue_rows": blocking_issue_rows,
        "candidate_sets": dict(Counter(row["candidate_set"] for row in rows)),
        "approved_actions": dict(Counter(row["approved_action"] for row in rows)),
        "risk_flag_groups": dict(Counter(row["risk_flags"] for row in rows)),
        "source_gated_status": clean(gated_readiness.get("status")),
        "source_gated_low_rows": int(gated_readiness.get("low_risk_rows") or 0),
        "source_low_decisions_file": low_decisions_path.relative_to(OUTPUT_DIR).as_posix() if low_decisions_path.is_relative_to(OUTPUT_DIR) else str(low_decisions_path),
        "output_dir": relative,
        "readiness_file": f"{relative}/{READINESS_FILENAME}",
        "index_file": f"{relative}/{INDEX_FILENAME}",
        "all_file": f"{relative}/{ALL_FILENAME}",
        "sample_file": f"{relative}/{SAMPLE_FILENAME}",
        "summary_file": f"{relative}/{SUMMARY_FILENAME}",
        "report_file": f"{relative}/{REPORT_FILENAME}",
        "html_file": f"{relative}/{HTML_FILENAME}",
    }


def build_index(readiness: dict) -> list[dict]:
    return [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable low-risk spot-check readiness."},
        {"file": ALL_FILENAME, "rows": readiness["low_risk_rows"], "description": "All low-risk decisions with evidence and sample flags."},
        {"file": SAMPLE_FILENAME, "rows": readiness["spot_check_rows"], "description": "Deterministic spot-check sample covering impact, sets, actions, and risk flags."},
        {"file": SUMMARY_FILENAME, "rows": len(readiness["candidate_sets"]) + len(readiness["approved_actions"]) + len(readiness["risk_flag_groups"]), "description": "Grouped spot-check coverage summary."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable low-risk spot-check report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Local static low-risk spot-check dashboard."},
    ]


def write_report(path: Path, readiness: dict, summary_rows: list[dict], sample_rows: list[dict]) -> None:
    lines = [
        "# Fast lane low-risk spot check",
        "",
        f"- status: `{readiness['status']}`",
        f"- low-risk rows: {readiness['low_risk_rows']}",
        f"- spot-check sample: {readiness['spot_check_rows']} / target {readiness['sample_size_target']}",
        f"- missing sample rows: {readiness['missing_sample_rows']}",
        f"- source: `{readiness['source_low_decisions_file']}`",
        "",
        "This packet is read-only. It does not apply review decisions or modify source files.",
        "",
        "## Coverage",
        "",
        "| Type | Key | Rows | Selected | Impact | Missing Samples |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for row in summary_rows:
        lines.append(
            f"| {row['summary_type']} | {row['key']} | {row['rows']} | {row['selected_rows']} | {row['impact_count']} | {row['sample_missing_rows']} |"
        )
    lines.extend(["", "## Spot-check sample", "", "| Rank | Review ID | Candidate | Canonical | Impact | Reason |", "|---:|---|---|---|---:|---|"])
    for row in sample_rows:
        lines.append(
            f"| {row['spot_check_rank']} | {row['review_id']} | {row['candidate_key']} | {row['canonical_value']} | {row['impact_count']} | {row['spot_check_reason']} |"
        )
    lines.extend(
        [
            "",
            "## Suggested next command after human confirmation",
            "",
            "```bash",
            "python3 import_review_decisions.py --decisions output/fast_lane_risk_gated_preview/low_risk_decisions_preview.csv",
            "python3 import_review_decisions.py --decisions output/fast_lane_risk_gated_preview/low_risk_decisions_preview.csv --write-plan",
            "python3 import_review_decisions.py --decisions output/fast_lane_risk_gated_preview/low_risk_decisions_preview.csv --apply",
            "```",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, summary_rows: list[dict], rows: list[dict]) -> None:
    payload = {
        "readiness": readiness,
        "summary": summary_rows,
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
  <title>Low Risk Fast Lane Spot Check</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f7f8f6;
      --panel: #fff;
      --line: #d9e0d8;
      --text: #18212f;
      --muted: #637086;
      --accent: #0f766e;
      --ink: #0f3f46;
      --soft: #eef7f4;
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: var(--text); font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    header { padding: 18px 22px 14px; background: var(--panel); border-bottom: 1px solid var(--line); }
    h1 { margin: 0 0 6px; font-size: 21px; letter-spacing: 0; }
    .sub { color: var(--muted); }
    .wrap { padding: 14px 22px 24px; display: grid; gap: 12px; }
    .stats, .coverage { display: grid; grid-template-columns: repeat(4, minmax(130px, 1fr)); gap: 10px; }
    .stat, .summary-card, .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; }
    .stat, .summary-card { padding: 10px 12px; }
    .stat span, .summary-card span { display: block; color: var(--muted); font-size: 12px; font-weight: 740; }
    .stat strong, .summary-card strong { display: block; margin-top: 4px; font-size: 24px; }
    .toolbar { display: grid; grid-template-columns: minmax(220px, 1fr) 160px 180px auto; gap: 10px; align-items: end; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 10px; }
    label { display: block; color: var(--muted); font-size: 12px; font-weight: 740; margin-bottom: 5px; }
    input, select { width: 100%; min-height: 34px; border: 1px solid var(--line); border-radius: 7px; padding: 7px 9px; background: #fff; color: var(--text); font: inherit; }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .button { display: inline-flex; align-items: center; min-height: 32px; padding: 6px 10px; border: 1px solid var(--line); border-radius: 7px; background: #fff; color: #075985; font-weight: 760; text-decoration: none; }
    .layout { display: grid; grid-template-columns: minmax(380px, 0.9fr) minmax(420px, 1.1fr); gap: 12px; align-items: start; }
    .panel-head { display: flex; justify-content: space-between; gap: 12px; padding: 10px 12px; border-bottom: 1px solid var(--line); color: var(--muted); font-weight: 780; }
    .list { max-height: 72vh; overflow: auto; }
    .row { padding: 10px 12px; border-bottom: 1px solid var(--line); cursor: pointer; }
    .row.active { background: var(--soft); }
    .row-title { display: flex; justify-content: space-between; gap: 12px; font-weight: 820; }
    .meta { margin-top: 4px; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
    .badge { display: inline-flex; align-items: center; min-height: 22px; padding: 2px 7px; border-radius: 999px; border: 1px solid var(--line); background: #fff; font-size: 12px; font-weight: 760; margin: 0 5px 5px 0; }
    .badge.selected { color: var(--accent); border-color: rgba(15, 118, 110, 0.28); background: #ecfdf5; }
    .detail { padding: 12px; }
    .detail h2 { margin: 0 0 8px; font-size: 22px; }
    .kv { display: grid; grid-template-columns: 160px 1fr; gap: 8px 10px; margin-top: 10px; }
    .k { color: var(--muted); font-weight: 760; }
    .v { overflow-wrap: anywhere; }
    .sample { border: 1px solid var(--line); border-radius: 8px; padding: 9px; background: #fbfcfb; margin-top: 8px; }
    .empty { padding: 20px; color: var(--muted); }
    @media (max-width: 980px) {
      .stats, .coverage { grid-template-columns: repeat(2, minmax(130px, 1fr)); }
      .toolbar, .layout { grid-template-columns: 1fr; }
      .list { max-height: none; }
    }
    @media (max-width: 560px) {
      header, .wrap { padding-left: 12px; padding-right: 12px; }
      .stats, .coverage { grid-template-columns: 1fr; }
      .kv { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Low Risk Fast Lane Spot Check</h1>
    <div class="sub" id="scope"></div>
  </header>
  <div class="wrap">
    <section class="stats">
      <div class="stat"><span>Low Risk</span><strong id="totalCount">0</strong></div>
      <div class="stat"><span>Spot Check</span><strong id="sampleCount">0</strong></div>
      <div class="stat"><span>Coverage</span><strong id="coverageRatio">0%</strong></div>
      <div class="stat"><span>Blocking</span><strong id="blockingCount">0</strong></div>
    </section>
    <section class="toolbar">
      <div>
        <label for="search">搜索</label>
        <input id="search" type="search" placeholder="review_id / ticker / canonical / alias">
      </div>
      <div>
        <label for="sampleFilter">抽查</label>
        <select id="sampleFilter">
          <option value="">全部</option>
          <option value="1">selected</option>
          <option value="0">not selected</option>
        </select>
      </div>
      <div>
        <label for="flagFilter">risk_flags</label>
        <select id="flagFilter"></select>
      </div>
      <div class="actions">
        <a class="button" href="low_risk_spot_check_sample.csv" download>sample_csv</a>
        <a class="button" href="low_risk_spot_check_all.csv" download>all_csv</a>
        <a class="button" href="low_risk_spot_check_summary.csv" download>summary_csv</a>
      </div>
    </section>
    <section class="coverage" id="coverage"></section>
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
    const SUMMARY = PAYLOAD.summary;
    const ROWS = PAYLOAD.rows;
    const state = { query: "", sample: "", flag: "", selected: "" };
    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    function esc(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      })[char]);
    }
    function unique(field) {
      return [...new Set(ROWS.map((row) => row[field]).filter(Boolean))].sort();
    }
    function filteredRows() {
      const query = state.query.toLowerCase();
      return ROWS.filter((row) => {
        if (state.sample && row.selected_for_spot_check !== state.sample) return false;
        if (state.flag && row.risk_flags !== state.flag) return false;
        const haystack = [
          row.review_id, row.candidate_set, row.candidate_key, row.canonical_value,
          row.approved_action, row.risk_flags, row.aliases, row.sample_topics, row.sample_paths
        ].join(" ").toLowerCase();
        return !query || haystack.includes(query);
      });
    }
    function renderStats(rows) {
      $("scope").textContent = `${READINESS.status} · source ${READINESS.source_gated_status} · missing samples ${fmt(READINESS.missing_sample_rows)}`;
      $("totalCount").textContent = fmt(READINESS.low_risk_rows);
      $("sampleCount").textContent = fmt(READINESS.spot_check_rows);
      $("coverageRatio").textContent = `${Math.round((READINESS.selected_coverage_ratio || 0) * 100)}%`;
      $("blockingCount").textContent = fmt(READINESS.blocking_issue_rows);
      $("listScope").textContent = `${fmt(rows.length)} / ${fmt(ROWS.length)}`;
    }
    function renderCoverage() {
      const rows = SUMMARY.filter((row) => row.summary_type !== "risk_flags").slice(0, 4);
      $("coverage").innerHTML = rows.map((row) => `
        <div class="summary-card">
          <span>${esc(row.summary_type)} · ${esc(row.key)}</span>
          <strong>${fmt(row.rows)}</strong>
          <div class="meta">selected ${fmt(row.selected_rows)} · impact ${fmt(row.impact_count)}</div>
        </div>
      `).join("");
    }
    function renderFilters() {
      $("flagFilter").innerHTML = `<option value="">全部</option>` + unique("risk_flags").map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
    }
    function renderRows(rows) {
      if (!rows.length) {
        $("rows").innerHTML = `<div class="empty">没有匹配项</div>`;
        return;
      }
      $("rows").innerHTML = rows.map((row) => {
        const active = row.review_id === state.selected ? " active" : "";
        const selected = row.selected_for_spot_check === "1" ? `<span class="badge selected">sample #${esc(row.spot_check_rank)}</span>` : "";
        return `
          <div class="row${active}" data-review-id="${esc(row.review_id)}">
            <div class="row-title"><strong>${esc(row.candidate_key)} -> ${esc(row.canonical_value)}</strong><span>${esc(row.impact_count)}</span></div>
            <div class="meta">${selected}${esc(row.review_id)} · ${esc(row.candidate_set)} · ${esc(row.approved_action)}</div>
            <div class="meta">${esc(row.risk_flags || "none")}</div>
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
        <div>${row.selected_for_spot_check === "1" ? `<span class="badge selected">spot check #${esc(row.spot_check_rank)}</span>` : ""}<span class="badge">${esc(row.candidate_set)}</span><span class="badge">${esc(row.approved_action)}</span></div>
        <div class="kv">
          <div class="k">reason</div><div class="v">${esc(row.spot_check_reason || "-")}</div>
          <div class="k">risk_flags</div><div class="v">${esc(row.risk_flags || "-")}</div>
          <div class="k">samples</div><div class="v">${fmt(row.sample_exists_count)} exists / ${fmt(row.sample_missing_count)} missing</div>
          <div class="k">confidence</div><div class="v">${esc(row.confidence)}</div>
          <div class="k">aliases</div><div class="v">${esc(row.aliases || "-")}</div>
          <div class="k">industries</div><div class="v">${esc(row.industries || "-")}</div>
        </div>
        <div class="sample"><strong>samples</strong><div class="meta">${esc(row.sample_topics || "-")}</div><div class="meta">${esc(row.sample_paths || "")}</div></div>
      `;
    }
    function render() {
      const rows = filteredRows();
      if (!state.selected || !rows.some((row) => row.review_id === state.selected)) {
        state.selected = rows[0]?.review_id || "";
      }
      renderStats(rows);
      renderRows(rows);
      renderDetail(ROWS.find((row) => row.review_id === state.selected));
    }
    function init() {
      renderCoverage();
      renderFilters();
      $("search").addEventListener("input", (event) => { state.query = event.target.value.trim(); render(); });
      $("sampleFilter").addEventListener("change", (event) => { state.sample = event.target.value; render(); });
      $("flagFilter").addEventListener("change", (event) => { state.flag = event.target.value; render(); });
      render();
    }
    init();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
