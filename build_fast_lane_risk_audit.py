#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a semantic risk audit for fast-lane approval preview decisions.

This derived-artifact workflow reads the current fast-lane approval preview,
review evidence, and sample rows, then writes CSV/Markdown/HTML/JSON under
output/fast_lane_risk_audit/. It does not approve candidates, edit rules,
touch PDFs, formal JSONL, or the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
PREVIEW_DIR = OUTPUT_DIR / "fast_lane_approval_preview"
AUDIT_DIR = OUTPUT_DIR / "fast_lane_risk_audit"
DECISIONS_CSV = PREVIEW_DIR / "fast_lane_approved_decisions_preview.csv"
READINESS_JSON = PREVIEW_DIR / "fast_lane_approval_readiness.json"
EVIDENCE_SUMMARY_CSV = OUTPUT_DIR / "review_evidence" / "review_evidence_summary.csv"
EVIDENCE_SAMPLES_CSV = OUTPUT_DIR / "review_evidence" / "review_evidence_samples.csv"

READINESS_FILENAME = "fast_lane_risk_audit_readiness.json"
AUDIT_CSV_FILENAME = "fast_lane_risk_audit.csv"
SUMMARY_CSV_FILENAME = "fast_lane_risk_summary.csv"
REPORT_FILENAME = "fast_lane_risk_audit.md"
HTML_FILENAME = "fast_lane_risk_audit.html"

AUDIT_FIELDS = [
    "risk_rank",
    "risk_level",
    "risk_score",
    "risk_flags",
    "review_recommendation",
    "review_id",
    "fast_lane_rank",
    "candidate_set",
    "candidate_key",
    "approved_action",
    "canonical_value",
    "confidence",
    "impact_count",
    "evidence_count",
    "suggestion_basis",
    "aliases",
    "industries",
    "brokers",
    "sample_topics",
    "sample_paths",
]

SUMMARY_FIELDS = ["risk_level", "rows", "impact_count", "top_flags"]

GENERIC_CANONICALS = {
    "china",
    "中国",
    "中国消费者",
    "消费者",
    "asia",
    "global",
    "technology",
    "ai",
    "ha",
    "prc",
}

KNOWN_BROAD_KEYS = {"PRC", "HA", "AI", "USA", "US", "HK", "CN"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build semantic risk audit for fast-lane approval preview.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned audit counts without writing files.")
    parser.add_argument("--decisions", type=Path, default=DECISIONS_CSV, help="Approved decisions preview CSV.")
    parser.add_argument("--output-dir", type=Path, default=AUDIT_DIR, help="Audit output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    decisions_path = resolve_workspace_path(args.decisions)
    output_dir = resolve_workspace_path(args.output_dir)
    decision_rows = read_csv(decisions_path)
    evidence_by_id = {row.get("review_id", ""): row for row in read_csv(EVIDENCE_SUMMARY_CSV)}
    samples_by_id = group_samples(read_csv(EVIDENCE_SAMPLES_CSV))
    preview_readiness = read_json(READINESS_JSON)

    audit_rows = build_audit_rows(decision_rows, evidence_by_id, samples_by_id)
    summary_rows = build_summary_rows(audit_rows)
    readiness = build_readiness(output_dir, decisions_path, preview_readiness, audit_rows, summary_rows)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "risk_audit="
            f"rows={readiness['decision_rows']} "
            f"high={readiness['high_risk_rows']} "
            f"medium={readiness['medium_risk_rows']} "
            f"low={readiness['low_risk_rows']} "
            f"review_first={readiness['review_first_rows']}"
        )
        for row in audit_rows[:8]:
            print(
                f"  - {row['review_id']} {row['candidate_key']} -> {row['canonical_value']} "
                f"{row['risk_level']} {row['risk_flags']}"
            )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(output_dir / AUDIT_CSV_FILENAME, audit_rows, AUDIT_FIELDS)
    write_csv(output_dir / SUMMARY_CSV_FILENAME, summary_rows, SUMMARY_FIELDS)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_markdown(output_dir / REPORT_FILENAME, readiness, audit_rows, summary_rows)
    write_html(output_dir / HTML_FILENAME, readiness, audit_rows, summary_rows)

    print(f"wrote {output_dir}")
    print(
        "risk_audit="
        f"rows={readiness['decision_rows']} "
        f"high={readiness['high_risk_rows']} "
        f"medium={readiness['medium_risk_rows']} "
        f"low={readiness['low_risk_rows']} "
        f"review_first={readiness['review_first_rows']}"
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
    samples: dict[str, list[dict]] = {}
    for row in rows:
        review_id = clean(row.get("review_id"))
        if review_id:
            samples.setdefault(review_id, []).append(row)
    return samples


def build_audit_rows(decision_rows: list[dict], evidence_by_id: dict[str, dict], samples_by_id: dict[str, list[dict]]) -> list[dict]:
    canonical_to_keys: dict[str, set[str]] = {}
    key_root_to_canonicals: dict[str, set[str]] = {}
    for row in decision_rows:
        key = clean(row.get("candidate_key"))
        canonical = normalize_canonical(row.get("canonical_value"))
        if canonical:
            canonical_to_keys.setdefault(canonical, set()).add(key)
        root = candidate_root(key)
        if root and canonical:
            key_root_to_canonicals.setdefault(root, set()).add(canonical)

    audited = []
    for row in decision_rows:
        review_id = clean(row.get("review_id"))
        evidence = evidence_by_id.get(review_id, {})
        samples = samples_by_id.get(review_id, [])
        flags = risk_flags(row, evidence, samples, canonical_to_keys, key_root_to_canonicals)
        score = sum(flag_score(flag) for flag in flags)
        level = risk_level(score)
        audited.append(
            {
                "risk_rank": 0,
                "risk_level": level,
                "risk_score": score,
                "risk_flags": " | ".join(flags) or "none",
                "review_recommendation": recommendation(level, flags),
                "review_id": review_id,
                "fast_lane_rank": clean(row.get("fast_lane_rank")),
                "candidate_set": clean(row.get("candidate_set")),
                "candidate_key": clean(row.get("candidate_key")),
                "approved_action": clean(row.get("approved_action")),
                "canonical_value": clean(row.get("canonical_value")),
                "confidence": clean(row.get("confidence")),
                "impact_count": clean(row.get("impact_count")),
                "evidence_count": clean(row.get("evidence_count")),
                "suggestion_basis": clean(row.get("suggestion_basis")),
                "aliases": clean(row.get("aliases")),
                "industries": clean(row.get("industries")),
                "brokers": clean(row.get("brokers")),
                "sample_topics": " || ".join(clean(sample.get("topic")) for sample in samples[:5] if clean(sample.get("topic"))),
                "sample_paths": " || ".join(clean(sample.get("path")) for sample in samples[:5] if clean(sample.get("path"))),
            }
        )

    audited.sort(key=lambda item: (-int(item["risk_score"]), risk_sort_order(item["risk_level"]), to_int(item.get("fast_lane_rank"))))
    for index, row in enumerate(audited, 1):
        row["risk_rank"] = index
    return audited


def risk_flags(
    row: dict,
    evidence: dict,
    samples: list[dict],
    canonical_to_keys: dict[str, set[str]],
    key_root_to_canonicals: dict[str, set[str]],
) -> list[str]:
    flags = []
    key = clean(row.get("candidate_key"))
    canonical = clean(row.get("canonical_value"))
    canonical_norm = normalize_canonical(canonical)
    aliases = clean(row.get("aliases") or evidence.get("aliases"))
    impact = to_int(row.get("impact_count"))
    evidence_count = to_int(row.get("evidence_count") or evidence.get("evidence_count"))
    sample_topics = " ".join(clean(sample.get("topic")) for sample in samples)

    if key in KNOWN_BROAD_KEYS:
        flags.append("broad_candidate_key")
    if re.fullmatch(r"[A-Z]{1,4}", key or ""):
        flags.append("short_alpha_no_exchange")
    if re.fullmatch(r"\d{4,6}", key or ""):
        flags.append("plain_numeric_no_exchange")
    if canonical_norm in GENERIC_CANONICALS:
        flags.append("generic_canonical")
    if len(canonical) <= 4 and not contains_cjk_company_suffix(canonical):
        flags.append("short_canonical")
    if evidence_count < 5:
        flags.append("low_evidence_count")
    if impact >= 10 and any(flag in flags for flag in {"generic_canonical", "broad_candidate_key", "short_alpha_no_exchange"}):
        flags.append("high_impact_ambiguous")
    if len([part for part in aliases.split("|") if part.strip()]) <= 1:
        flags.append("single_alias_family")
    if len(canonical_to_keys.get(canonical_norm, set())) >= 2:
        flags.append("canonical_used_by_multiple_keys")
    root = candidate_root(key)
    if root and len(key_root_to_canonicals.get(root, set())) >= 2:
        flags.append("same_root_multiple_canonicals")
    if re.search(r"消费者|基础材料|Technology-Asia|全球|行业", canonical + " " + aliases):
        flags.append("industry_or_theme_phrase")
    if re.search(r"蔚来汽车.*理想汽车|鸿准精密|鸿海精密|超微电脑", aliases + " " + sample_topics):
        flags.append("alias_family_contains_other_company")
    return dedupe(flags)


def flag_score(flag: str) -> int:
    return {
        "broad_candidate_key": 4,
        "generic_canonical": 4,
        "industry_or_theme_phrase": 4,
        "high_impact_ambiguous": 3,
        "alias_family_contains_other_company": 3,
        "short_alpha_no_exchange": 2,
        "plain_numeric_no_exchange": 2,
        "same_root_multiple_canonicals": 2,
        "canonical_used_by_multiple_keys": 2,
        "short_canonical": 1,
        "single_alias_family": 1,
        "low_evidence_count": 1,
    }.get(flag, 1)


def risk_level(score: int) -> str:
    if score >= 7:
        return "high"
    if score >= 3:
        return "medium"
    return "low"


def recommendation(level: str, flags: list[str]) -> str:
    if level == "high":
        return "review_before_apply"
    if any(flag in flags for flag in ["plain_numeric_no_exchange", "short_alpha_no_exchange", "same_root_multiple_canonicals"]):
        return "spot_check_before_apply"
    return "ok_after_sample_check"


def build_summary_rows(audit_rows: list[dict]) -> list[dict]:
    rows = []
    for level in ["high", "medium", "low"]:
        subset = [row for row in audit_rows if row["risk_level"] == level]
        flag_counter = Counter()
        for row in subset:
            for flag in row["risk_flags"].split(" | "):
                if flag and flag != "none":
                    flag_counter[flag] += 1
        rows.append(
            {
                "risk_level": level,
                "rows": len(subset),
                "impact_count": sum(to_int(row.get("impact_count")) for row in subset),
                "top_flags": " | ".join(f"{flag}:{count}" for flag, count in flag_counter.most_common(8)),
            }
        )
    return rows


def build_readiness(output_dir: Path, decisions_path: Path, preview_readiness: dict, audit_rows: list[dict], summary_rows: list[dict]) -> dict:
    counts = Counter(row["risk_level"] for row in audit_rows)
    review_first = sum(1 for row in audit_rows if row["review_recommendation"] == "review_before_apply")
    spot_check = sum(1 for row in audit_rows if row["review_recommendation"] == "spot_check_before_apply")
    relative_output_dir = output_dir.relative_to(OUTPUT_DIR).as_posix()
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_human_risk_review" if audit_rows else "no_fast_lane_decisions",
        "ready": bool(audit_rows),
        "decision_rows": len(audit_rows),
        "high_risk_rows": counts.get("high", 0),
        "medium_risk_rows": counts.get("medium", 0),
        "low_risk_rows": counts.get("low", 0),
        "review_first_rows": review_first,
        "spot_check_rows": spot_check,
        "preview_status": clean(preview_readiness.get("status")),
        "preview_ready": preview_readiness.get("ready") is True,
        "source_decisions_file": decisions_path.relative_to(OUTPUT_DIR).as_posix() if decisions_path.is_relative_to(OUTPUT_DIR) else str(decisions_path),
        "output_dir": relative_output_dir,
        "audit_file": f"{relative_output_dir}/{AUDIT_CSV_FILENAME}",
        "summary_file": f"{relative_output_dir}/{SUMMARY_CSV_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "summary": summary_rows,
    }


def write_markdown(path: Path, readiness: dict, audit_rows: list[dict], summary_rows: list[dict]) -> None:
    lines = [
        "# Fast lane approval risk audit",
        "",
        f"- status: `{readiness['status']}`",
        f"- decisions: {readiness['decision_rows']}",
        f"- high / medium / low: {readiness['high_risk_rows']} / {readiness['medium_risk_rows']} / {readiness['low_risk_rows']}",
        f"- review first: {readiness['review_first_rows']}",
        f"- spot check: {readiness['spot_check_rows']}",
        "",
        "This audit is a derived semantic risk layer. It does not approve, apply, or modify source data.",
        "",
        "## Risk Summary",
        "",
        "| Risk | Rows | Impact | Top flags |",
        "|---|---:|---:|---|",
    ]
    for row in summary_rows:
        lines.append(f"| {row['risk_level']} | {row['rows']} | {row['impact_count']} | {row['top_flags']} |")
    lines.extend(["", "## Review First", ""])
    for row in audit_rows[:25]:
        if row["risk_level"] == "low":
            continue
        lines.append(
            f"- `{row['review_id']}` `{row['candidate_key']}` -> `{row['canonical_value']}` "
            f"({row['risk_level']}, score {row['risk_score']}): {row['risk_flags']}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, audit_rows: list[dict], summary_rows: list[dict]) -> None:
    readiness_json = json.dumps(readiness, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    rows_json = json.dumps(audit_rows, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    summary_json = json.dumps(summary_rows, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html_text = HTML_TEMPLATE.replace("__READINESS__", readiness_json).replace("__ROWS__", rows_json).replace("__SUMMARY__", summary_json)
    path.write_text(html_text, encoding="utf-8")


def clean(value: object) -> str:
    return str(value or "").strip()


def normalize_canonical(value: object) -> str:
    return clean(value).lower().replace("，", ",").replace(".", "").strip()


def candidate_root(value: str) -> str:
    text = clean(value).upper()
    return re.sub(r"\.(US|N|OQ|HK|TW|T|PA|AX|SZ)$", "", text)


def contains_cjk_company_suffix(value: str) -> bool:
    return bool(re.search(r"公司|集团|控股|科技|生物|汽车|电子|银行|保险|证券|材料|制药", value))


def to_int(value: object) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or 0))
    except ValueError:
        return 0


def dedupe(items: list[str]) -> list[str]:
    seen = set()
    out = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def risk_sort_order(level: str) -> int:
    return {"high": 0, "medium": 1, "low": 2}.get(level, 3)


HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>Fast Lane Risk Audit</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f7f5;
      --panel: #fff;
      --line: #dbe1da;
      --text: #17202a;
      --muted: #647084;
      --accent: #0f766e;
      --warn: #a16207;
      --danger: #be123c;
      --soft: #eef7f4;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    header {
      padding: 18px 22px 14px;
      background: var(--panel);
      border-bottom: 1px solid var(--line);
    }
    h1 { margin: 0 0 6px; font-size: 21px; letter-spacing: 0; }
    .sub { color: var(--muted); }
    .wrap { padding: 14px 22px 24px; display: grid; gap: 12px; }
    .stats, .toolbar {
      display: grid;
      grid-template-columns: repeat(5, minmax(120px, 1fr));
      gap: 10px;
    }
    .stat, .panel {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
    }
    .stat { padding: 10px 12px; }
    .stat span { display: block; color: var(--muted); font-size: 12px; font-weight: 700; }
    .stat strong { display: block; margin-top: 4px; font-size: 24px; }
    .toolbar { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 10px; align-items: end; }
    label { display: block; color: var(--muted); font-size: 12px; font-weight: 740; margin-bottom: 5px; }
    input, select {
      width: 100%;
      min-height: 34px;
      border: 1px solid var(--line);
      border-radius: 7px;
      padding: 7px 9px;
      background: #fff;
      color: var(--text);
      font: inherit;
    }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .button {
      display: inline-flex;
      align-items: center;
      min-height: 32px;
      padding: 6px 10px;
      border: 1px solid var(--line);
      border-radius: 7px;
      background: #fff;
      color: #075985;
      font-weight: 760;
      text-decoration: none;
    }
    .layout { display: grid; grid-template-columns: minmax(360px, 0.9fr) minmax(420px, 1.1fr); gap: 12px; align-items: start; }
    .panel-head {
      display: flex;
      justify-content: space-between;
      gap: 12px;
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
      color: var(--muted);
      font-weight: 780;
    }
    .list { max-height: 74vh; overflow: auto; }
    .row {
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
      cursor: pointer;
    }
    .row.active { background: var(--soft); }
    .row-title { display: flex; justify-content: space-between; gap: 12px; font-weight: 820; }
    .meta { margin-top: 4px; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
    .badge {
      display: inline-flex;
      align-items: center;
      min-height: 22px;
      padding: 2px 7px;
      border-radius: 999px;
      border: 1px solid var(--line);
      background: #fff;
      font-size: 12px;
      font-weight: 760;
      margin: 0 5px 5px 0;
    }
    .badge.high { color: var(--danger); border-color: rgba(190, 18, 60, 0.28); background: #fff1f2; }
    .badge.medium { color: var(--warn); border-color: rgba(161, 98, 7, 0.32); background: #fffbeb; }
    .badge.low { color: var(--accent); border-color: rgba(15, 118, 110, 0.28); background: #ecfdf5; }
    .detail { padding: 12px; }
    .detail h2 { margin: 0 0 8px; font-size: 22px; }
    .kv { display: grid; grid-template-columns: 150px 1fr; gap: 8px 10px; margin-top: 10px; }
    .k { color: var(--muted); font-weight: 760; }
    .v { overflow-wrap: anywhere; }
    .sample {
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 9px;
      background: #fbfcfb;
      margin-top: 8px;
    }
    .empty { padding: 20px; color: var(--muted); }
    @media (max-width: 980px) {
      .stats { grid-template-columns: repeat(2, minmax(130px, 1fr)); }
      .toolbar, .layout { grid-template-columns: 1fr; }
      .list { max-height: none; }
    }
    @media (max-width: 560px) {
      header, .wrap { padding-left: 12px; padding-right: 12px; }
      .stats { grid-template-columns: 1fr; }
      .kv { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Fast Lane Risk Audit</h1>
    <div class="sub" id="scope"></div>
  </header>
  <div class="wrap">
    <section class="stats">
      <div class="stat"><span>Decisions</span><strong id="decisionCount">0</strong></div>
      <div class="stat"><span>High</span><strong id="highCount">0</strong></div>
      <div class="stat"><span>Medium</span><strong id="mediumCount">0</strong></div>
      <div class="stat"><span>Low</span><strong id="lowCount">0</strong></div>
      <div class="stat"><span>Visible</span><strong id="visibleCount">0</strong></div>
    </section>
    <section class="toolbar">
      <div>
        <label for="search">搜索</label>
        <input id="search" type="search" placeholder="review_id / ticker / canonical / flag">
      </div>
      <div>
        <label for="riskFilter">风险</label>
        <select id="riskFilter">
          <option value="">全部</option>
          <option value="high">high</option>
          <option value="medium">medium</option>
          <option value="low">low</option>
        </select>
      </div>
      <div>
        <label for="recFilter">建议</label>
        <select id="recFilter"></select>
      </div>
      <div class="actions">
        <a class="button" href="fast_lane_risk_audit.csv" download>risk_csv</a>
        <a class="button" href="fast_lane_risk_summary.csv" download>summary_csv</a>
        <a class="button" href="fast_lane_risk_audit.md" target="_blank" rel="noreferrer">report</a>
        <a class="button" href="fast_lane_risk_audit_readiness.json" target="_blank" rel="noreferrer">json</a>
      </div>
    </section>
    <section class="layout">
      <div class="panel">
        <div class="panel-head"><span>风险列表</span><span id="listScope"></span></div>
        <div class="list" id="rows"></div>
      </div>
      <div class="panel">
        <div class="panel-head"><span>详情</span><span id="detailScope"></span></div>
        <div class="detail" id="detail"></div>
      </div>
    </section>
  </div>
  <script id="readiness-data" type="application/json">__READINESS__</script>
  <script id="row-data" type="application/json">__ROWS__</script>
  <script id="summary-data" type="application/json">__SUMMARY__</script>
  <script>
    const READINESS = JSON.parse(document.getElementById("readiness-data").textContent);
    const ROWS = JSON.parse(document.getElementById("row-data").textContent);
    const state = { query: "", risk: "", rec: "", selected: "" };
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
        if (state.risk && row.risk_level !== state.risk) return false;
        if (state.rec && row.review_recommendation !== state.rec) return false;
        const haystack = [
          row.review_id, row.candidate_key, row.canonical_value, row.risk_level,
          row.risk_flags, row.review_recommendation, row.aliases, row.sample_topics,
          row.sample_paths
        ].join(" ").toLowerCase();
        return !query || haystack.includes(query);
      });
    }
    function renderStats(rows) {
      $("scope").textContent = `${READINESS.status || ""} · review first ${fmt(READINESS.review_first_rows)} · spot check ${fmt(READINESS.spot_check_rows)}`;
      $("decisionCount").textContent = fmt(READINESS.decision_rows);
      $("highCount").textContent = fmt(READINESS.high_risk_rows);
      $("mediumCount").textContent = fmt(READINESS.medium_risk_rows);
      $("lowCount").textContent = fmt(READINESS.low_risk_rows);
      $("visibleCount").textContent = fmt(rows.length);
      $("listScope").textContent = `${fmt(rows.length)} / ${fmt(ROWS.length)}`;
    }
    function renderFilters() {
      $("recFilter").innerHTML = `<option value="">全部</option>` + unique("review_recommendation").map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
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
            <div class="row-title"><strong>${esc(row.candidate_key)} -> ${esc(row.canonical_value)}</strong><span>${esc(row.risk_score)}</span></div>
            <div class="meta"><span class="badge ${esc(row.risk_level)}">${esc(row.risk_level)}</span>${esc(row.review_id)} · ${esc(row.review_recommendation)}</div>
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
        <div><span class="badge ${esc(row.risk_level)}">${esc(row.risk_level)}</span><span class="badge">${esc(row.review_recommendation)}</span><span class="badge">${esc(row.candidate_set)}</span></div>
        <div class="kv">
          <div class="k">risk_score</div><div class="v">${esc(row.risk_score)}</div>
          <div class="k">risk_flags</div><div class="v">${esc(row.risk_flags)}</div>
          <div class="k">approved_action</div><div class="v">${esc(row.approved_action)}</div>
          <div class="k">confidence</div><div class="v">${esc(row.confidence)}</div>
          <div class="k">basis</div><div class="v">${esc(row.suggestion_basis || "-")}</div>
          <div class="k">aliases</div><div class="v">${esc(row.aliases || "-")}</div>
          <div class="k">industries</div><div class="v">${esc(row.industries || "-")}</div>
          <div class="k">brokers</div><div class="v">${esc(row.brokers || "-")}</div>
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
      renderFilters();
      $("search").addEventListener("input", (event) => { state.query = event.target.value.trim(); render(); });
      $("riskFilter").addEventListener("change", (event) => { state.risk = event.target.value; render(); });
      $("recFilter").addEventListener("change", (event) => { state.rec = event.target.value; render(); });
      render();
    }
    init();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
