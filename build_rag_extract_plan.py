#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only RAG extraction batch plan.

The plan consumes output/rag_text_coverage/rag_text_missing.csv and creates
small, auditable batch CSVs under output/rag_extract_plan/. It does not extract
PDF text, modify reports.db, generate chunks, or write summaries.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DB_PATH = BASE_DIR / "rag_data" / "reports.db"
COVERAGE_DIR = OUTPUT_DIR / "rag_text_coverage"
DEFAULT_MISSING = COVERAGE_DIR / "rag_text_missing.csv"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "rag_extract_plan"

READINESS_FILENAME = "rag_extract_plan_readiness.json"
INDEX_FILENAME = "rag_extract_plan_index.csv"
REPORT_FILENAME = "rag_extract_plan_report.md"
REVIEW_HTML_FILENAME = "rag_extract_review.html"
NEXT_2026_100 = "extract_next_2026_100.csv"
NEXT_2026_500 = "extract_next_2026_500.csv"
NEXT_2025_100 = "extract_next_2025_100.csv"
NEXT_2025_500 = "extract_next_2025_500.csv"
PRIORITY_TOP1000 = "extract_priority_top1000.csv"
YEAR_COMMANDS = "extract_year_commands.csv"
INDUSTRY_BACKLOG = "extract_industry_backlog.csv"

BATCH_FIELDS = [
    "batch_id",
    "batch_rank",
    "db_report_id",
    "pipeline_order_rank",
    "priority_score",
    "priority_reason",
    "year",
    "date",
    "broker",
    "industry_l1",
    "industry_l2",
    "company_name",
    "stock_code",
    "topic",
    "filename",
    "filepath",
    "source_exists",
    "is_image_pdf",
    "recommended_command",
    "writes_db",
    "requires_confirmation",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only RAG extraction batch plans.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned outputs without writing files.")
    parser.add_argument("--missing-file", type=Path, default=DEFAULT_MISSING, help="rag_text_missing.csv input.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory under output/.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    missing_file = resolve_workspace_path(args.missing_file)
    output_dir = resolve_workspace_path(args.output_dir)
    missing_rows = read_csv(missing_file)
    rows = [normalize_row(row) for row in missing_rows]
    rows_by_path = {row.get("filepath", ""): row for row in rows if row.get("filepath")}
    ready_rows = [row for row in rows if row["source_exists"] == "1" and row["is_image_pdf"] != "1"]

    pipeline_2026 = pipeline_order("2026", rows_by_path)
    pipeline_2025 = pipeline_order("2025", rows_by_path)
    priority_rows = priority_order(ready_rows)

    output_rows = {
        NEXT_2026_100: batch_rows("next_2026_100", pipeline_2026[:100], "2026", 100),
        NEXT_2026_500: batch_rows("next_2026_500", pipeline_2026[:500], "2026", 500),
        NEXT_2025_100: batch_rows("next_2025_100", pipeline_2025[:100], "2025", 100),
        NEXT_2025_500: batch_rows("next_2025_500", pipeline_2025[:500], "2025", 500),
        PRIORITY_TOP1000: batch_rows("priority_top1000", priority_rows[:1000], "", 0),
        YEAR_COMMANDS: year_command_rows(rows, ready_rows),
        INDUSTRY_BACKLOG: industry_backlog_rows(rows),
    }
    readiness = build_readiness(output_dir, rows, ready_rows, output_rows)
    index_rows = build_index(output_rows)

    if args.dry_run:
        print("dry-run: no files written")
        print(f"missing_file: {missing_file}")
        print(f"output_dir: {output_dir}")
        print(
            "extract_plan="
            f"missing={readiness['missing_text_rows']:,} "
            f"ready={readiness['extraction_ready_rows']:,} "
            f"next_2026_100={readiness['next_2026_100_rows']:,} "
            f"next_2025_100={readiness['next_2025_100_rows']:,}"
        )
        for row in output_rows[YEAR_COMMANDS]:
            print(f"  - {row['year']}: ready={row['extraction_ready_rows']} command={row['command_100']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, file_rows in output_rows.items():
        fieldnames = command_fields() if filename == YEAR_COMMANDS else industry_fields() if filename == INDUSTRY_BACKLOG else BATCH_FIELDS
        write_csv(output_dir / filename, file_rows, fieldnames)
    write_csv(output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_report(output_dir / REPORT_FILENAME, readiness, index_rows)
    write_review_html(
        output_dir / REVIEW_HTML_FILENAME,
        readiness,
        output_rows[PRIORITY_TOP1000],
        output_rows[YEAR_COMMANDS],
        output_rows[INDUSTRY_BACKLOG],
    )

    print(f"wrote {output_dir}")
    print(
        "extract_plan="
        f"missing={readiness['missing_text_rows']:,} "
        f"ready={readiness['extraction_ready_rows']:,} "
        f"next_2026_100={readiness['next_2026_100_rows']:,} "
        f"next_2025_100={readiness['next_2025_100_rows']:,}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"input not found: {path}")
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def normalize_row(row: dict) -> dict:
    item = dict(row)
    item["priority_score_int"] = to_int(row.get("priority_score"))
    item["source_exists"] = clean(row.get("source_exists"))
    item["is_image_pdf"] = clean(row.get("is_image_pdf"))
    return item


def pipeline_order(year: str, coverage_rows_by_path: dict[str, dict]) -> list[dict]:
    if not DB_PATH.exists():
        return []
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        db_rows = conn.execute(
            """
            SELECT id, filepath, filename, year, broker, date, topic, company_name,
                   stock_code, industry_l1, industry_l2, text_length, has_summary, is_image_pdf
            FROM reports
            WHERE year = ? AND text_length = 0
            ORDER BY date DESC
            """,
            (year,),
        ).fetchall()
    rows = []
    for rank, db_row in enumerate(db_rows, 1):
        item = dict(db_row)
        coverage = coverage_rows_by_path.get(item.get("filepath", ""), {})
        item["db_report_id"] = item.get("id", "")
        item["pipeline_order_rank"] = rank
        item["priority_score"] = coverage.get("priority_score", "")
        item["priority_reason"] = coverage.get("priority_reason", "pipeline_db_order")
        item["source_exists"] = "1" if Path(item.get("filepath", "")).exists() else "0"
        item["is_image_pdf"] = str(item.get("is_image_pdf") or 0)
        rows.append(item)
    return rows


def priority_order(rows: list[dict]) -> list[dict]:
    ordered = sorted(
        rows,
        key=lambda row: (
            -row["priority_score_int"],
            row.get("year", ""),
            row.get("date", ""),
            row.get("broker", ""),
            row.get("filename", ""),
        ),
    )
    for rank, row in enumerate(ordered, 1):
        row.setdefault("pipeline_order_rank", "")
        row["priority_rank"] = rank
    return ordered


def batch_rows(batch_id: str, rows: list[dict], command_year: str, command_limit: int) -> list[dict]:
    command = command_for(command_year, command_limit) if command_year and command_limit else ""
    result = []
    for rank, row in enumerate(rows, 1):
        result.append(
            {
                "batch_id": batch_id,
                "batch_rank": rank,
                "db_report_id": row.get("db_report_id", row.get("id", "")),
                "pipeline_order_rank": row.get("pipeline_order_rank", ""),
                "priority_score": row.get("priority_score", ""),
                "priority_reason": row.get("priority_reason", ""),
                "year": row.get("year", ""),
                "date": row.get("date", ""),
                "broker": row.get("broker", ""),
                "industry_l1": row.get("industry_l1", ""),
                "industry_l2": row.get("industry_l2", ""),
                "company_name": row.get("company_name", ""),
                "stock_code": row.get("stock_code", ""),
                "topic": row.get("topic", ""),
                "filename": row.get("filename", ""),
                "filepath": row.get("filepath", ""),
                "source_exists": row.get("source_exists", ""),
                "is_image_pdf": row.get("is_image_pdf", ""),
                "recommended_command": command,
                "writes_db": "yes" if command else "custom_plan_only",
                "requires_confirmation": "yes",
            }
        )
    return result


def year_command_rows(all_rows: list[dict], ready_rows: list[dict]) -> list[dict]:
    total_by_year = Counter(row["year"] for row in all_rows)
    ready_by_year = Counter(row["year"] for row in ready_rows)
    rows = []
    for year in sorted(total_by_year, reverse=True):
        rows.append(
            {
                "year": year,
                "missing_text_rows": total_by_year[year],
                "extraction_ready_rows": ready_by_year[year],
                "command_100": command_for(year, 100),
                "command_500": command_for(year, 500),
                "writes_db": "yes",
                "requires_confirmation": "yes",
                "note": "next_* CSVs mirror the current pipeline query: reports.date DESC from rag_data/reports.db.",
            }
        )
    return rows


def industry_backlog_rows(rows: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(clean(row.get("industry_l1")) or "未知", []).append(row)
    result = []
    for industry, items in grouped.items():
        ready = [row for row in items if row["source_exists"] == "1" and row["is_image_pdf"] != "1"]
        years = Counter(row.get("year", "") for row in items)
        brokers = Counter(row.get("broker", "") or "未知" for row in items)
        result.append(
            {
                "industry_l1": industry,
                "missing_text_rows": len(items),
                "extraction_ready_rows": len(ready),
                "2026": years.get("2026", 0),
                "2025": years.get("2025", 0),
                "top_brokers": " | ".join(f"{name}({count})" for name, count in brokers.most_common(5)),
            }
        )
    result.sort(key=lambda row: (-row["missing_text_rows"], row["industry_l1"]))
    return result


def command_for(year: str, limit: int) -> str:
    return f"python3 rag_system/pipeline.py --year {year} --step 2 --max-files {limit}"


def build_readiness(output_dir: Path, rows: list[dict], ready_rows: list[dict], output_rows: dict[str, list[dict]]) -> dict:
    relative_output_dir = output_dir.relative_to(OUTPUT_DIR).as_posix() if output_dir.is_relative_to(OUTPUT_DIR) else str(output_dir)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_manual_extraction_review" if ready_rows else "no_extraction_candidates",
        "missing_text_rows": len(rows),
        "extraction_ready_rows": len(ready_rows),
        "next_2026_100_rows": len(output_rows[NEXT_2026_100]),
        "next_2026_500_rows": len(output_rows[NEXT_2026_500]),
        "next_2025_100_rows": len(output_rows[NEXT_2025_100]),
        "next_2025_500_rows": len(output_rows[NEXT_2025_500]),
        "priority_top1000_rows": len(output_rows[PRIORITY_TOP1000]),
        "output_dir": relative_output_dir,
        "next_2026_100_file": f"{relative_output_dir}/{NEXT_2026_100}",
        "next_2026_500_file": f"{relative_output_dir}/{NEXT_2026_500}",
        "next_2025_100_file": f"{relative_output_dir}/{NEXT_2025_100}",
        "next_2025_500_file": f"{relative_output_dir}/{NEXT_2025_500}",
        "priority_top1000_file": f"{relative_output_dir}/{PRIORITY_TOP1000}",
        "year_commands_file": f"{relative_output_dir}/{YEAR_COMMANDS}",
        "industry_backlog_file": f"{relative_output_dir}/{INDUSTRY_BACKLOG}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "review_html_file": f"{relative_output_dir}/{REVIEW_HTML_FILENAME}",
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "safe_default_command": command_for("2026", 100),
        "next_batches_source": "rag_data/reports.db reports WHERE year=? AND text_length=0 ORDER BY date DESC",
        "writes_db_warning": "All rag_system/pipeline.py extraction commands write rag_data/reports.db and require explicit confirmation.",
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


def build_index(output_rows: dict[str, list[dict]]) -> list[dict]:
    descriptions = {
        NEXT_2026_100: "Next 100 unprocessed 2026 reports in current pipeline order.",
        NEXT_2026_500: "Next 500 unprocessed 2026 reports in current pipeline order.",
        NEXT_2025_100: "Next 100 unprocessed 2025 reports in current pipeline order.",
        NEXT_2025_500: "Next 500 unprocessed 2025 reports in current pipeline order.",
        PRIORITY_TOP1000: "Priority-ranked candidate queue for human review; current pipeline cannot consume this exact id list.",
        YEAR_COMMANDS: "Year-level extraction command hints. These commands write DB and require confirmation.",
        INDUSTRY_BACKLOG: "Missing-text backlog grouped by industry_l1.",
    }
    rows = [
        {"file": filename, "rows": len(file_rows), "description": descriptions[filename]}
        for filename, file_rows in output_rows.items()
    ]
    rows.extend(
        [
            {"file": INDEX_FILENAME, "rows": len(rows) + 4, "description": "Index for RAG extraction plan artifacts."},
            {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable extraction plan and safety notes."},
            {"file": REVIEW_HTML_FILENAME, "rows": 1, "description": "Static browser review surface for the priority extraction queue."},
            {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable extraction plan readiness and links."},
        ]
    )
    return rows


def write_report(path: Path, readiness: dict, index_rows: list[dict]) -> None:
    lines = [
        "# RAG Extraction Batch Plan",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- missing_text_rows: {readiness['missing_text_rows']:,}",
        f"- extraction_ready_rows: {readiness['extraction_ready_rows']:,}",
        f"- next_2026_100_rows: {readiness['next_2026_100_rows']:,}",
        f"- next_2025_100_rows: {readiness['next_2025_100_rows']:,}",
        f"- priority_top1000_rows: {readiness['priority_top1000_rows']:,}",
        "",
        "## Safety",
        "",
        "- This plan is read-only and only writes `output/rag_extract_plan/`.",
        "- Existing extraction commands write `rag_data/reports.db`; do not run them without explicit confirmation.",
        "- `extract_next_*` files mirror the current pipeline DB query: `WHERE year = ? AND text_length = 0 ORDER BY date DESC`.",
        "- `extract_priority_top1000.csv` remains a human-review priority queue; the current pipeline cannot consume that exact id list.",
        "",
        "## Command Hints",
        "",
        "```bash",
        command_for("2026", 100),
        command_for("2026", 500),
        command_for("2025", 100),
        "python3 validate_library.py",
        "```",
        "",
        "## Files",
        "",
        "| File | Rows | Description |",
        "|---|---:|---|",
    ]
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {row['rows']:,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_review_html(path: Path, readiness: dict, priority_rows: list[dict], command_rows: list[dict], industry_rows: list[dict]) -> None:
    payload = {
        "readiness": readiness,
        "rows": priority_rows,
        "commands": command_rows,
        "industries": industry_rows,
    }
    payload_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>RAG Extraction Review</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f7f8f5;
      --panel: #ffffff;
      --panel-soft: #f1f5ef;
      --border: #d7ddd2;
      --text: #182131;
      --muted: #5d6b82;
      --accent: #12685f;
      --warn: #a34c00;
      --danger: #9f2333;
      --shadow: 0 1px 2px rgba(20, 35, 30, 0.06);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      line-height: 1.45;
    }
    header {
      padding: 20px 22px 16px;
      border-bottom: 1px solid var(--border);
      background: #fbfcfa;
    }
    h1 { margin: 0 0 6px; font-size: 22px; letter-spacing: 0; }
    h2 { margin: 0 0 10px; font-size: 15px; }
    .meta { color: var(--muted); font-size: 13px; }
    main { padding: 14px 22px 24px; }
    .stats {
      display: grid;
      grid-template-columns: repeat(5, minmax(120px, 1fr));
      gap: 10px;
      margin-bottom: 12px;
    }
    .stat {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      box-shadow: var(--shadow);
      padding: 12px;
      min-height: 72px;
    }
    .stat span { display: block; color: var(--muted); font-size: 12px; font-weight: 700; }
    .stat strong { display: block; margin-top: 5px; font-size: 24px; line-height: 1; }
    .toolbar, .commands, .layout > section {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      box-shadow: var(--shadow);
    }
    .toolbar {
      display: grid;
      grid-template-columns: minmax(220px, 1fr) 140px minmax(160px, 220px) minmax(160px, 220px) auto;
      gap: 10px;
      align-items: end;
      padding: 10px;
      margin-bottom: 12px;
    }
    label { display: block; color: var(--muted); font-size: 12px; font-weight: 700; margin-bottom: 4px; }
    input, select {
      width: 100%;
      height: 36px;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: #fff;
      color: var(--text);
      padding: 0 10px;
      font: inherit;
    }
    .links {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      justify-content: flex-end;
    }
    a.button {
      display: inline-flex;
      align-items: center;
      height: 36px;
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 0 11px;
      color: #0f5d55;
      background: #fff;
      text-decoration: none;
      font-weight: 700;
      font-size: 13px;
      white-space: nowrap;
    }
    .commands {
      display: grid;
      grid-template-columns: 1.5fr 1fr;
      gap: 12px;
      padding: 12px;
      margin-bottom: 12px;
    }
    .warning {
      border-left: 4px solid var(--warn);
      background: #fff7ed;
      padding: 10px 12px;
      border-radius: 6px;
      color: #573000;
      font-size: 13px;
    }
    .command-list {
      display: grid;
      gap: 8px;
    }
    code {
      display: block;
      white-space: normal;
      word-break: break-word;
      background: #edf2ed;
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px;
      font-family: "SFMono-Regular", Consolas, monospace;
      font-size: 12px;
      color: #253143;
    }
    .layout {
      display: grid;
      grid-template-columns: minmax(330px, 0.82fr) minmax(420px, 1.18fr);
      gap: 12px;
      align-items: start;
    }
    section { overflow: hidden; }
    .section-head {
      display: flex;
      justify-content: space-between;
      gap: 8px;
      align-items: center;
      padding: 12px;
      border-bottom: 1px solid var(--border);
      background: #fbfcfa;
    }
    .list {
      max-height: 620px;
      overflow: auto;
    }
    .row {
      width: 100%;
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 8px;
      text-align: left;
      border: 0;
      border-bottom: 1px solid var(--border);
      background: #fff;
      color: var(--text);
      padding: 10px 12px;
      cursor: pointer;
      font: inherit;
    }
    .row:hover, .row.active { background: var(--panel-soft); }
    .row-title { font-weight: 800; }
    .row-meta { margin-top: 4px; color: var(--muted); font-size: 12px; }
    .score {
      min-width: 34px;
      text-align: right;
      font-weight: 800;
      color: var(--accent);
    }
    .detail { padding: 14px; }
    .detail h2 { font-size: 22px; margin-bottom: 8px; }
    .badges { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; }
    .badge {
      display: inline-flex;
      align-items: center;
      border: 1px solid var(--border);
      border-radius: 999px;
      background: #fff;
      color: #223047;
      padding: 3px 8px;
      font-size: 12px;
      font-weight: 800;
    }
    .badge.warn { color: var(--warn); border-color: #edc89c; background: #fff9f2; }
    dl {
      display: grid;
      grid-template-columns: 132px 1fr;
      gap: 8px 12px;
      margin: 0;
    }
    dt { color: var(--muted); font-weight: 800; }
    dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
    .industry-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
    }
    .industry-table th, .industry-table td {
      border-bottom: 1px solid var(--border);
      padding: 7px 8px;
      text-align: left;
      vertical-align: top;
    }
    .industry-table th { color: var(--muted); background: #fbfcfa; }
    .muted { color: var(--muted); }
    @media (max-width: 920px) {
      main { padding: 10px; }
      header { padding: 16px 12px; }
      .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .toolbar { grid-template-columns: 1fr; }
      .links { justify-content: flex-start; }
      .commands, .layout { grid-template-columns: 1fr; }
      .list { max-height: 430px; }
      dl { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header>
    <h1>RAG Extraction Review</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <div class="stats">
      <div class="stat"><span>Missing Text</span><strong id="missingText">0</strong></div>
      <div class="stat"><span>Ready</span><strong id="readyRows">0</strong></div>
      <div class="stat"><span>Priority Queue</span><strong id="priorityRows">0</strong></div>
      <div class="stat"><span>Next 2026</span><strong id="next2026">0</strong></div>
      <div class="stat"><span>Next 2025</span><strong id="next2025">0</strong></div>
    </div>

    <div class="toolbar">
      <div>
        <label for="searchInput">Search</label>
        <input id="searchInput" type="search" placeholder="topic / company / broker / ticker / path" />
      </div>
      <div>
        <label for="yearFilter">Year</label>
        <select id="yearFilter"><option value="">All</option></select>
      </div>
      <div>
        <label for="industryFilter">Industry</label>
        <select id="industryFilter"><option value="">All</option></select>
      </div>
      <div>
        <label for="brokerFilter">Broker</label>
        <select id="brokerFilter"><option value="">All</option></select>
      </div>
      <div class="links" id="batchLinks"></div>
    </div>

    <div class="commands">
      <div>
        <h2>Command Hints</h2>
        <div class="command-list" id="commandList"></div>
      </div>
      <div class="warning">
        These commands write <strong>rag_data/reports.db</strong>. Treat this page as a read-only preflight; run extraction only after explicit confirmation.
      </div>
    </div>

    <div class="layout">
      <section>
        <div class="section-head">
          <h2>Candidates</h2>
          <div class="meta" id="reviewScope">0 / 0</div>
        </div>
        <div class="list" id="candidateList"></div>
      </section>
      <section>
        <div class="section-head">
          <h2>Detail</h2>
          <div class="meta" id="detailRank"></div>
        </div>
        <div class="detail" id="detailPanel"></div>
      </section>
    </div>

    <section style="margin-top:12px;">
      <div class="section-head">
        <h2>Industry Backlog</h2>
        <div class="meta">top 20 by missing text</div>
      </div>
      <div style="overflow:auto;">
        <table class="industry-table" id="industryTable"></table>
      </div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const rows = DATA.rows || [];
    let selectedId = rows[0]?.filepath || "";

    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", "\\\"": "&quot;", "'": "&#39;"
    }[ch]));
    const uniq = (items) => [...new Set(items.filter(Boolean))].sort((a, b) => String(a).localeCompare(String(b)));

    function init() {
      const r = DATA.readiness || {};
      $("subtitle").textContent = `${r.status || "unknown"} · safe default ${r.safe_default_command || ""}`;
      $("missingText").textContent = fmt(r.missing_text_rows);
      $("readyRows").textContent = fmt(r.extraction_ready_rows);
      $("priorityRows").textContent = fmt(r.priority_top1000_rows);
      $("next2026").textContent = fmt(r.next_2026_100_rows);
      $("next2025").textContent = fmt(r.next_2025_100_rows);
      fillSelect("yearFilter", uniq(rows.map((row) => row.year)));
      fillSelect("industryFilter", uniq(rows.map((row) => row.industry_l1 || "未知")));
      fillSelect("brokerFilter", uniq(rows.map((row) => row.broker || "未知")));
      $("batchLinks").innerHTML = [
        link(r.next_2026_100_file, "2026 100", true),
        link(r.next_2025_100_file, "2025 100", true),
        link(r.priority_top1000_file, "priority csv", true),
        link(r.year_commands_file, "commands", true),
        link(r.report_file, "report", false),
        link(r.readiness_file, "json", false)
      ].filter(Boolean).join("");
      renderCommands();
      renderIndustries();
      renderRows();
      for (const id of ["searchInput", "yearFilter", "industryFilter", "brokerFilter"]) {
        $(id).addEventListener("input", renderRows);
        $(id).addEventListener("change", renderRows);
      }
    }

    function localHref(href) {
      const prefix = `${DATA.readiness?.output_dir || ""}/`;
      return href && href.startsWith(prefix) ? href.slice(prefix.length) : href;
    }

    function link(href, label, download) {
      if (!href) return "";
      return `<a class="button" href="${esc(localHref(href))}" ${download ? "download" : "target=\\"_blank\\" rel=\\"noreferrer\\""}>${esc(label)}</a>`;
    }

    function fillSelect(id, values) {
      const current = $(id).value;
      $(id).innerHTML = `<option value="">All</option>` + values.map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
      $(id).value = current;
    }

    function rowText(row) {
      return [
        row.topic, row.company_name, row.stock_code, row.broker, row.industry_l1,
        row.industry_l2, row.filename, row.filepath, row.priority_reason
      ].join(" ").toLowerCase();
    }

    function filteredRows() {
      const query = $("searchInput").value.trim().toLowerCase();
      const year = $("yearFilter").value;
      const industry = $("industryFilter").value;
      const broker = $("brokerFilter").value;
      return rows.filter((row) => {
        if (year && row.year !== year) return false;
        if (industry && (row.industry_l1 || "未知") !== industry) return false;
        if (broker && (row.broker || "未知") !== broker) return false;
        if (query && !rowText(row).includes(query)) return false;
        return true;
      });
    }

    function renderRows() {
      const visible = filteredRows();
      if (!visible.some((row) => row.filepath === selectedId)) selectedId = visible[0]?.filepath || "";
      $("reviewScope").textContent = `${fmt(visible.length)} / ${fmt(rows.length)}`;
      $("candidateList").innerHTML = visible.slice(0, 250).map((row) => {
        const active = row.filepath === selectedId ? " active" : "";
        const title = row.topic || row.filename || "(untitled)";
        return `
          <button class="row${active}" data-id="${esc(row.filepath)}">
            <div>
              <div class="row-title">${esc(title)}</div>
              <div class="row-meta">${esc(row.year)} · ${esc(row.date)} · ${esc(row.broker || "unknown")} · ${esc(row.industry_l1 || "未知")}</div>
            </div>
            <div class="score">${esc(row.priority_score || "0")}</div>
          </button>
        `;
      }).join("") || `<div class="row-meta" style="padding:14px;">No matching candidates.</div>`;
      document.querySelectorAll(".row[data-id]").forEach((node) => {
        node.addEventListener("click", () => {
          selectedId = node.dataset.id;
          renderRows();
        });
      });
      renderDetail(visible.find((row) => row.filepath === selectedId) || visible[0]);
    }

    function renderDetail(row) {
      if (!row) {
        $("detailRank").textContent = "";
        $("detailPanel").innerHTML = `<div class="muted">No candidate selected.</div>`;
        return;
      }
      $("detailRank").textContent = `rank ${row.batch_rank || ""}`;
      $("detailPanel").innerHTML = `
        <h2 id="detailTitle">${esc(row.topic || row.filename)}</h2>
        <div class="badges">
          <span class="badge">${esc(row.year || "year")}</span>
          <span class="badge">${esc(row.broker || "broker")}</span>
          <span class="badge">${esc(row.industry_l1 || "未知")}</span>
          <span class="badge warn">writes DB only after confirmation</span>
        </div>
        <dl>
          <dt>priority_score</dt><dd>${esc(row.priority_score)}</dd>
          <dt>priority_reason</dt><dd>${esc(row.priority_reason)}</dd>
          <dt>date</dt><dd>${esc(row.date)}</dd>
          <dt>company</dt><dd>${esc(row.company_name || "")}</dd>
          <dt>ticker</dt><dd>${esc(row.stock_code || "")}</dd>
          <dt>filename</dt><dd>${esc(row.filename)}</dd>
          <dt>filepath</dt><dd>${esc(row.filepath)}</dd>
          <dt>command</dt><dd><code>${esc(row.recommended_command || "custom queue only")}</code></dd>
        </dl>
      `;
    }

    function renderCommands() {
      $("commandList").innerHTML = (DATA.commands || []).map((row) => `
        <div>
          <div class="meta">${esc(row.year)} · ready ${fmt(row.extraction_ready_rows)} / missing ${fmt(row.missing_text_rows)}</div>
          <code>${esc(row.command_100)}</code>
          <code>${esc(row.command_500)}</code>
        </div>
      `).join("");
    }

    function renderIndustries() {
      const rows = (DATA.industries || []).slice(0, 20);
      $("industryTable").innerHTML = `
        <thead><tr><th>Industry</th><th>Missing</th><th>Ready</th><th>2026</th><th>2025</th><th>Top brokers</th></tr></thead>
        <tbody>
          ${rows.map((row) => `
            <tr>
              <td>${esc(row.industry_l1)}</td>
              <td>${fmt(row.missing_text_rows)}</td>
              <td>${fmt(row.extraction_ready_rows)}</td>
              <td>${fmt(row["2026"])}</td>
              <td>${fmt(row["2025"])}</td>
              <td>${esc(row.top_brokers)}</td>
            </tr>
          `).join("")}
        </tbody>
      `;
    }

    init();
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def command_fields() -> list[str]:
    return ["year", "missing_text_rows", "extraction_ready_rows", "command_100", "command_500", "writes_db", "requires_confirmation", "note"]


def industry_fields() -> list[str]:
    return ["industry_l1", "missing_text_rows", "extraction_ready_rows", "2026", "2025", "top_brokers"]


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
