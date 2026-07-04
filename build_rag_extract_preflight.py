#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only preflight packet for the next RAG text-extraction batches.

This mirrors rag_system.pipeline step 2 selection semantics:
WHERE year = ? AND text_length = 0 ORDER BY date DESC LIMIT ?

It does not extract PDF text, write chunks, run summaries, or modify
rag_data/reports.db.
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
PLAN_DIR = OUTPUT_DIR / "rag_extract_plan"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "rag_extract_preflight"

READINESS_FILENAME = "rag_extract_preflight_readiness.json"
SUMMARY_FILENAME = "rag_extract_preflight_summary.csv"
GUARDRAILS_FILENAME = "rag_extract_preflight_guardrails.csv"
ISSUES_FILENAME = "rag_extract_preflight_issues.csv"
INDEX_FILENAME = "rag_extract_preflight_index.csv"
REPORT_FILENAME = "rag_extract_preflight_report.md"
HTML_FILENAME = "rag_extract_preflight.html"
NEXT_2026_100 = "preflight_next_2026_100.csv"
NEXT_2026_500 = "preflight_next_2026_500.csv"
NEXT_2025_100 = "preflight_next_2025_100.csv"
NEXT_2025_500 = "preflight_next_2025_500.csv"

BATCH_SPECS = [
    ("next_2026_100", "2026", 100, NEXT_2026_100, "output/rag_extract_plan/extract_next_2026_100.csv"),
    ("next_2026_500", "2026", 500, NEXT_2026_500, "output/rag_extract_plan/extract_next_2026_500.csv"),
    ("next_2025_100", "2025", 100, NEXT_2025_100, "output/rag_extract_plan/extract_next_2025_100.csv"),
    ("next_2025_500", "2025", 500, NEXT_2025_500, "output/rag_extract_plan/extract_next_2025_500.csv"),
]

BATCH_FIELDS = [
    "preflight_id",
    "batch_id",
    "batch_rank",
    "db_report_id",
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
    "source_is_pdf",
    "text_length",
    "has_summary",
    "is_image_pdf",
    "plan_rank",
    "matches_extract_plan",
    "issue_flags",
    "recommended_command",
    "writes_db",
    "requires_confirmation",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only RAG extraction preflight packets.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned outputs without writing files.")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="RAG SQLite DB path.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    db_path = resolve_workspace_path(args.db)
    output_dir = resolve_workspace_path(args.output_dir)
    db_snapshot = read_db_snapshot(db_path)
    plan_maps = {batch_id: read_plan_map(BASE_DIR / plan_path) for batch_id, _, _, _, plan_path in BATCH_SPECS}

    batch_outputs: dict[str, list[dict]] = {}
    summary_rows = []
    all_rows = []
    for batch_id, year, limit, filename, _plan_path in BATCH_SPECS:
        raw_rows = query_pipeline_batch(db_path, year, limit)
        rows = build_batch_rows(batch_id, year, limit, raw_rows, plan_maps.get(batch_id, {}))
        batch_outputs[filename] = rows
        all_rows.extend(rows)
        summary_rows.append(summary_for_batch(batch_id, year, limit, filename, rows))

    issue_rows = build_issue_rows(all_rows)
    guardrail_rows = build_guardrails(db_path, db_snapshot, batch_outputs, summary_rows, issue_rows)
    readiness = build_readiness(output_dir, db_path, db_snapshot, summary_rows, guardrail_rows, issue_rows)
    index_rows = build_index(batch_outputs, summary_rows, issue_rows, guardrail_rows)

    if args.dry_run:
        print("dry-run: no files written")
        print(f"db: {db_path}")
        print(f"output_dir: {output_dir}")
        print(
            "rag_extract_preflight="
            f"status={readiness['status']} "
            f"ready={readiness['ready']} "
            f"batches={readiness['batch_count']} "
            f"rows={readiness['candidate_rows']} "
            f"guard_fail={readiness['guard_fail_rows']} "
            f"issues={readiness['issue_rows']}"
        )
        for row in summary_rows:
            print(
                f"  - {row['batch_id']} rows={row['candidate_rows']} "
                f"missing_source={row['missing_source_rows']} "
                f"plan_match={row['plan_match_rows']}/{row['candidate_rows']}"
            )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, rows in batch_outputs.items():
        write_csv(output_dir / filename, rows, BATCH_FIELDS)
    write_csv(output_dir / SUMMARY_FILENAME, summary_rows, summary_fields())
    write_csv(output_dir / GUARDRAILS_FILENAME, guardrail_rows, guardrail_fields())
    write_csv(output_dir / ISSUES_FILENAME, issue_rows, issue_fields())
    write_csv(output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_report(output_dir / REPORT_FILENAME, readiness, summary_rows, guardrail_rows, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, summary_rows, guardrail_rows, issue_rows, batch_outputs)

    print(f"wrote {output_dir}")
    print(
        "rag_extract_preflight="
        f"status={readiness['status']} "
        f"ready={readiness['ready']} "
        f"batches={readiness['batch_count']} "
        f"rows={readiness['candidate_rows']} "
        f"guard_fail={readiness['guard_fail_rows']} "
        f"issues={readiness['issue_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def read_db_snapshot(db_path: Path) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(f"DB not found: {db_path}")
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        stats = conn.execute(
            """
            SELECT
              COUNT(*) AS records,
              SUM(CASE WHEN text_length > 0 THEN 1 ELSE 0 END) AS has_text,
              SUM(CASE WHEN has_summary = 1 THEN 1 ELSE 0 END) AS has_summary,
              SUM(CASE WHEN is_image_pdf = 1 THEN 1 ELSE 0 END) AS image_pdf
            FROM reports
            """
        ).fetchone()
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    return {
        "db_path": str(db_path),
        "db_mtime": int(db_path.stat().st_mtime),
        "integrity_check": integrity,
        "records": int(stats["records"] or 0),
        "has_text": int(stats["has_text"] or 0),
        "has_summary": int(stats["has_summary"] or 0),
        "image_pdf": int(stats["image_pdf"] or 0),
        "chunks": int(chunks or 0),
    }


def query_pipeline_batch(db_path: Path, year: str, limit: int) -> list[dict]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT id, filepath, filename, year, broker, date, topic, company_name,
                   stock_code, industry_l1, industry_l2, text_length, has_summary, is_image_pdf
            FROM reports
            WHERE year = ? AND text_length = 0
            ORDER BY date DESC
            LIMIT ?
            """,
            (year, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def read_plan_map(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    result = {}
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        for rank, row in enumerate(csv.DictReader(handle), 1):
            filepath = clean(row.get("filepath"))
            if filepath:
                result[filepath] = {"rank": rank, "row": row}
    return result


def build_batch_rows(batch_id: str, year: str, limit: int, raw_rows: list[dict], plan_map: dict[str, dict]) -> list[dict]:
    command = command_for(year, limit)
    rows = []
    for rank, row in enumerate(raw_rows, 1):
        filepath = clean(row.get("filepath"))
        source = Path(filepath)
        plan_entry = plan_map.get(filepath)
        flags = issue_flags(row, source, plan_entry, rank)
        rows.append(
            {
                "preflight_id": f"{batch_id.upper()}-{rank:04d}",
                "batch_id": batch_id,
                "batch_rank": rank,
                "db_report_id": row.get("id", ""),
                "year": row.get("year", ""),
                "date": row.get("date", ""),
                "broker": row.get("broker", ""),
                "industry_l1": row.get("industry_l1", ""),
                "industry_l2": row.get("industry_l2", ""),
                "company_name": row.get("company_name", ""),
                "stock_code": row.get("stock_code", ""),
                "topic": row.get("topic", ""),
                "filename": row.get("filename", ""),
                "filepath": filepath,
                "source_exists": "1" if source.exists() else "0",
                "source_is_pdf": "1" if source.suffix.lower() == ".pdf" else "0",
                "text_length": row.get("text_length", 0),
                "has_summary": row.get("has_summary", 0),
                "is_image_pdf": row.get("is_image_pdf", 0),
                "plan_rank": plan_entry["rank"] if plan_entry else "",
                "matches_extract_plan": "1" if plan_entry and plan_entry["rank"] == rank else "0",
                "issue_flags": " | ".join(flags),
                "recommended_command": command,
                "writes_db": "yes",
                "requires_confirmation": "yes",
            }
        )
    return rows


def issue_flags(row: dict, source: Path, plan_entry: dict | None, batch_rank: int) -> list[str]:
    flags = []
    if not source.exists():
        flags.append("source_missing")
    if source.suffix.lower() != ".pdf":
        flags.append("source_not_pdf")
    if to_int(row.get("text_length")) != 0:
        flags.append("already_has_text")
    if to_int(row.get("has_summary")) != 0:
        flags.append("already_has_summary")
    if to_int(row.get("is_image_pdf")) == 1:
        flags.append("known_image_pdf")
    if not plan_entry:
        flags.append("not_in_extract_plan_csv")
    elif plan_entry["rank"] != batch_rank:
        flags.append("extract_plan_rank_mismatch")
    return flags


def summary_for_batch(batch_id: str, year: str, limit: int, filename: str, rows: list[dict]) -> dict:
    issue_counter = Counter()
    industries = Counter()
    brokers = Counter()
    for row in rows:
        industries[row.get("industry_l1") or "未知"] += 1
        brokers[row.get("broker") or "未知"] += 1
        for flag in split_flags(row.get("issue_flags")):
            issue_counter[flag] += 1
    return {
        "batch_id": batch_id,
        "year": year,
        "limit": limit,
        "file": filename,
        "candidate_rows": len(rows),
        "source_exists_rows": sum(row["source_exists"] == "1" for row in rows),
        "missing_source_rows": sum(row["source_exists"] != "1" for row in rows),
        "source_not_pdf_rows": sum(row["source_is_pdf"] != "1" for row in rows),
        "already_has_text_rows": issue_counter.get("already_has_text", 0),
        "already_has_summary_rows": issue_counter.get("already_has_summary", 0),
        "known_image_pdf_rows": issue_counter.get("known_image_pdf", 0),
        "plan_match_rows": sum(row["matches_extract_plan"] == "1" for row in rows),
        "plan_mismatch_rows": sum(row["matches_extract_plan"] != "1" for row in rows),
        "issue_rows": sum(bool(row["issue_flags"]) for row in rows),
        "top_industries": " | ".join(f"{name}({count})" for name, count in industries.most_common(5)),
        "top_brokers": " | ".join(f"{name}({count})" for name, count in brokers.most_common(5)),
        "recommended_command": command_for(year, limit),
        "writes_db": "yes",
        "requires_confirmation": "yes",
    }


def build_issue_rows(rows: list[dict]) -> list[dict]:
    result = []
    for row in rows:
        flags = split_flags(row.get("issue_flags"))
        if not flags:
            continue
        for flag in flags:
            item = {field: row.get(field, "") for field in BATCH_FIELDS}
            item["issue_flag"] = flag
            result.append(item)
    return result


def build_guardrails(
    db_path: Path,
    db_snapshot: dict,
    batch_outputs: dict[str, list[dict]],
    summary_rows: list[dict],
    issue_rows: list[dict],
) -> list[dict]:
    rows = []

    def add(name: str, status: str, detail: str) -> None:
        rows.append({"name": name, "status": status, "detail": detail})

    total_rows = sum(len(rows) for rows in batch_outputs.values())
    add("db_exists", "ok" if db_path.exists() else "fail", str(db_path))
    add("db_integrity", "ok" if db_snapshot.get("integrity_check") == "ok" else "fail", db_snapshot.get("integrity_check", "missing"))
    add("candidate_rows_present", "ok" if total_rows == 1200 else "fail", f"rows={total_rows} expected=1200")
    missing_source = sum(to_int(row["missing_source_rows"]) for row in summary_rows)
    add("all_sources_exist", "ok" if missing_source == 0 else "fail", f"missing_source={missing_source}")
    non_pdf = sum(to_int(row["source_not_pdf_rows"]) for row in summary_rows)
    add("all_sources_are_pdf", "ok" if non_pdf == 0 else "fail", f"source_not_pdf={non_pdf}")
    already_text = sum(to_int(row["already_has_text_rows"]) for row in summary_rows)
    add("all_candidates_unprocessed", "ok" if already_text == 0 else "fail", f"already_has_text={already_text}")
    image_pdf = sum(to_int(row["known_image_pdf_rows"]) for row in summary_rows)
    add("no_known_image_pdf_in_batch", "ok" if image_pdf == 0 else "warn", f"known_image_pdf={image_pdf}")
    mismatches = sum(to_int(row["plan_mismatch_rows"]) for row in summary_rows)
    add("matches_extract_plan_csv", "ok" if mismatches == 0 else "warn", f"plan_mismatch_or_rank_mismatch={mismatches}")
    add("requires_explicit_confirmation", "warn", "pipeline step 2 writes rag_data/reports.db; command intentionally not run")
    add("no_db_write_performed", "ok", f"db_mtime_baseline={db_snapshot.get('db_mtime')}")
    add("issue_rows_recorded", "ok" if issue_rows is not None else "fail", f"issue_rows={len(issue_rows)}")
    return rows


def build_readiness(
    output_dir: Path,
    db_path: Path,
    db_snapshot: dict,
    summary_rows: list[dict],
    guardrail_rows: list[dict],
    issue_rows: list[dict],
) -> dict:
    relative_output_dir = output_dir.relative_to(OUTPUT_DIR).as_posix() if output_dir.is_relative_to(OUTPUT_DIR) else str(output_dir)
    statuses = Counter(row["status"] for row in guardrail_rows)
    candidate_rows = sum(to_int(row["candidate_rows"]) for row in summary_rows)
    default_batch = next(row for row in summary_rows if row["batch_id"] == "next_2026_100")
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_explicit_extraction_confirmation" if statuses.get("fail", 0) == 0 else "blocked_by_preflight_guardrails",
        "ready": statuses.get("fail", 0) == 0,
        "requires_explicit_confirmation": True,
        "applied": False,
        "batch_count": len(summary_rows),
        "candidate_rows": candidate_rows,
        "issue_rows": len(issue_rows),
        "guard_ok_rows": statuses.get("ok", 0),
        "guard_warn_rows": statuses.get("warn", 0),
        "guard_fail_rows": statuses.get("fail", 0),
        "default_batch_id": default_batch["batch_id"],
        "default_command": default_batch["recommended_command"],
        "default_batch_rows": default_batch["candidate_rows"],
        "db_path": str(db_path),
        "db_mtime_baseline": db_snapshot.get("db_mtime"),
        "db_records": db_snapshot.get("records"),
        "db_has_text": db_snapshot.get("has_text"),
        "db_has_summary": db_snapshot.get("has_summary"),
        "db_chunks": db_snapshot.get("chunks"),
        "output_dir": relative_output_dir,
        "summary_file": f"{relative_output_dir}/{SUMMARY_FILENAME}",
        "guardrails_file": f"{relative_output_dir}/{GUARDRAILS_FILENAME}",
        "issues_file": f"{relative_output_dir}/{ISSUES_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "next_2026_100_file": f"{relative_output_dir}/{NEXT_2026_100}",
        "next_2026_500_file": f"{relative_output_dir}/{NEXT_2026_500}",
        "next_2025_100_file": f"{relative_output_dir}/{NEXT_2025_100}",
        "next_2025_500_file": f"{relative_output_dir}/{NEXT_2025_500}",
        "writes_db_warning": "Do not run default_command without explicit user confirmation; it writes full_text/chunks in rag_data/reports.db.",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def build_index(batch_outputs: dict[str, list[dict]], summary_rows: list[dict], issue_rows: list[dict], guardrail_rows: list[dict]) -> list[dict]:
    descriptions = {
        NEXT_2026_100: "Pipeline-aligned next 100 unprocessed 2026 reports.",
        NEXT_2026_500: "Pipeline-aligned next 500 unprocessed 2026 reports.",
        NEXT_2025_100: "Pipeline-aligned next 100 unprocessed 2025 reports.",
        NEXT_2025_500: "Pipeline-aligned next 500 unprocessed 2025 reports.",
    }
    rows = [
        {"file": filename, "rows": len(file_rows), "description": descriptions.get(filename, "Preflight batch rows.")}
        for filename, file_rows in batch_outputs.items()
    ]
    rows.extend(
        [
            {"file": SUMMARY_FILENAME, "rows": len(summary_rows), "description": "Batch-level preflight summary."},
            {"file": GUARDRAILS_FILENAME, "rows": len(guardrail_rows), "description": "Safety guardrails for explicit extraction confirmation."},
            {"file": ISSUES_FILENAME, "rows": len(issue_rows), "description": "Rows with source, state, or plan alignment issues."},
            {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable extraction preflight report."},
            {"file": HTML_FILENAME, "rows": 1, "description": "Static preflight browser view."},
            {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable preflight readiness."},
            {"file": INDEX_FILENAME, "rows": len(rows) + 6, "description": "Index for preflight artifacts."},
        ]
    )
    return rows


def write_report(path: Path, readiness: dict, summary_rows: list[dict], guardrail_rows: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# RAG Extraction Preflight",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- ready: {readiness['ready']}",
        f"- requires_explicit_confirmation: {readiness['requires_explicit_confirmation']}",
        f"- applied: {readiness['applied']}",
        f"- default_command: `{readiness['default_command']}`",
        f"- db_mtime_baseline: `{readiness['db_mtime_baseline']}`",
        "",
        "## Safety",
        "",
        "- This packet is read-only and only writes `output/rag_extract_preflight/`.",
        "- Running `rag_system/pipeline.py --step 2` writes `rag_data/reports.db` and chunk FTS tables.",
        "- Do not run the default command without explicit user confirmation.",
        "- The batch rows mirror the pipeline DB query, not the priority CSV queue.",
        "",
        "## Batches",
        "",
        "| Batch | Rows | Missing source | Plan mismatch | Issues | Command |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for row in summary_rows:
        lines.append(
            f"| `{row['batch_id']}` | {to_int(row['candidate_rows']):,} | "
            f"{to_int(row['missing_source_rows']):,} | {to_int(row['plan_mismatch_rows']):,} | "
            f"{to_int(row['issue_rows']):,} | `{row['recommended_command']}` |"
        )
    lines.extend(["", "## Guardrails", "", "| Guardrail | Status | Detail |", "|---|---|---|"])
    for row in guardrail_rows:
        lines.append(f"| `{row['name']}` | `{row['status']}` | {row['detail']} |")
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(
    path: Path,
    readiness: dict,
    summary_rows: list[dict],
    guardrail_rows: list[dict],
    issue_rows: list[dict],
    batch_outputs: dict[str, list[dict]],
) -> None:
    payload = {
        "readiness": readiness,
        "summary": summary_rows,
        "guardrails": guardrail_rows,
        "issues": issue_rows[:500],
        "batches": batch_outputs,
    }
    payload_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>RAG Extraction Preflight</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f7f8f5;
      --panel: #fff;
      --soft: #eef4ef;
      --border: #d7ded5;
      --text: #182131;
      --muted: #5f6d83;
      --accent: #12685f;
      --warn: #a15c00;
      --danger: #a02535;
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.45; }
    header { padding: 20px 22px 16px; border-bottom: 1px solid var(--border); background: #fbfcfa; }
    h1 { margin: 0 0 6px; font-size: 22px; letter-spacing: 0; }
    h2 { margin: 0 0 10px; font-size: 15px; }
    main { padding: 14px 22px 24px; }
    .meta { color: var(--muted); font-size: 13px; }
    .stats { display: grid; grid-template-columns: repeat(5, minmax(130px, 1fr)); gap: 10px; margin-bottom: 12px; }
    .stat, .panel { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; }
    .stat { padding: 12px; min-height: 72px; }
    .stat span { display: block; color: var(--muted); font-size: 12px; font-weight: 800; }
    .stat strong { display: block; margin-top: 5px; font-size: 24px; line-height: 1; }
    .toolbar { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
    a.button, button.tab {
      min-height: 36px; border: 1px solid var(--border); border-radius: 6px; background: #fff;
      color: #0f5d55; padding: 8px 11px; font-weight: 800; text-decoration: none; font: inherit; cursor: pointer;
    }
    button.tab.active { background: var(--soft); border-color: #a7bcb5; color: var(--text); }
    .grid { display: grid; grid-template-columns: 0.9fr 1.1fr; gap: 12px; align-items: start; }
    .panel-head { display: flex; justify-content: space-between; gap: 8px; align-items: center; padding: 12px; border-bottom: 1px solid var(--border); background: #fbfcfa; }
    .panel-body { padding: 12px; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { padding: 7px 8px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
    th { color: var(--muted); background: #fbfcfa; }
    .status { display: inline-flex; border-radius: 999px; padding: 2px 8px; font-size: 12px; font-weight: 800; border: 1px solid var(--border); }
    .ok { color: var(--accent); background: #eef8f3; border-color: #b9d7c8; }
    .warn { color: var(--warn); background: #fff8ed; border-color: #edc993; }
    .fail { color: var(--danger); background: #fff0f2; border-color: #efbbc1; }
    .list { max-height: 620px; overflow: auto; }
    .row { display: grid; grid-template-columns: 1fr auto; gap: 8px; width: 100%; padding: 10px 12px; text-align: left; border: 0; border-bottom: 1px solid var(--border); background: #fff; color: var(--text); cursor: pointer; font: inherit; }
    .row:hover, .row.active { background: var(--soft); }
    .row-title { font-weight: 800; }
    .row-meta { color: var(--muted); font-size: 12px; margin-top: 4px; }
    .rank { color: var(--accent); font-weight: 800; }
    dl { display: grid; grid-template-columns: 136px 1fr; gap: 8px 12px; margin: 0; }
    dt { color: var(--muted); font-weight: 800; }
    dd { margin: 0; overflow-wrap: anywhere; }
    code { display: block; white-space: normal; word-break: break-word; background: #edf2ed; border: 1px solid var(--border); border-radius: 6px; padding: 8px; font-family: "SFMono-Regular", Consolas, monospace; font-size: 12px; }
    .warning { border-left: 4px solid var(--warn); background: #fff7ed; padding: 10px 12px; border-radius: 6px; color: #573000; font-size: 13px; margin-bottom: 12px; }
    @media (max-width: 920px) {
      main { padding: 10px; }
      header { padding: 16px 12px; }
      .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .grid { grid-template-columns: 1fr; }
      dl { grid-template-columns: 1fr; }
      .list { max-height: 430px; }
    }
  </style>
</head>
<body>
  <header>
    <h1>RAG Extraction Preflight</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <div class="stats">
      <div class="stat"><span>Status</span><strong id="statusText">-</strong></div>
      <div class="stat"><span>Rows</span><strong id="candidateRows">0</strong></div>
      <div class="stat"><span>Issues</span><strong id="issueRows">0</strong></div>
      <div class="stat"><span>Guard Fail</span><strong id="guardFail">0</strong></div>
      <div class="stat"><span>DB Text</span><strong id="dbText">0</strong></div>
    </div>
    <div class="warning">This preflight is read-only. The default command writes <strong>rag_data/reports.db</strong> and must not be run without explicit confirmation.</div>
    <div class="toolbar" id="links"></div>
    <div class="panel" style="margin-bottom:12px;">
      <div class="panel-head"><h2>Batch Summary</h2><div class="meta" id="defaultCommand"></div></div>
      <div class="panel-body"><table id="summaryTable"></table></div>
    </div>
    <div class="panel" style="margin-bottom:12px;">
      <div class="panel-head"><h2>Guardrails</h2><div class="meta">ok / warn / fail</div></div>
      <div class="panel-body"><table id="guardTable"></table></div>
    </div>
    <div class="toolbar" id="tabs"></div>
    <div class="grid">
      <section class="panel">
        <div class="panel-head"><h2>Candidates</h2><div class="meta" id="scope">0</div></div>
        <div class="list" id="rows"></div>
      </section>
      <section class="panel">
        <div class="panel-head"><h2>Detail</h2><div class="meta" id="detailRank"></div></div>
        <div class="panel-body" id="detail"></div>
      </section>
    </div>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", "\\\"": "&quot;", "'": "&#39;"
    }[ch]));
    const batches = DATA.batches || {};
    const batchNames = Object.keys(batches);
    let activeBatch = batchNames[0] || "";
    let selectedId = "";

    function localHref(href) {
      const prefix = `${DATA.readiness?.output_dir || ""}/`;
      return href && href.startsWith(prefix) ? href.slice(prefix.length) : href;
    }

    function init() {
      const r = DATA.readiness || {};
      $("subtitle").textContent = `${r.status || "missing"} · baseline db mtime ${r.db_mtime_baseline || ""}`;
      $("statusText").textContent = r.ready ? "ready" : "blocked";
      $("candidateRows").textContent = fmt(r.candidate_rows);
      $("issueRows").textContent = fmt(r.issue_rows);
      $("guardFail").textContent = fmt(r.guard_fail_rows);
      $("dbText").textContent = fmt(r.db_has_text);
      $("defaultCommand").innerHTML = `<code>${esc(r.default_command || "")}</code>`;
      $("links").innerHTML = [
        link(r.html_file, "html", false),
        link(r.summary_file, "summary", true),
        link(r.guardrails_file, "guardrails", true),
        link(r.issues_file, "issues", true),
        link(r.next_2026_100_file, "2026 100", true),
        link(r.next_2025_100_file, "2025 100", true),
        link(r.report_file, "report", false),
        link(r.readiness_file, "json", false)
      ].filter(Boolean).join("");
      renderSummary();
      renderGuardrails();
      renderTabs();
      renderRows();
    }

    function link(href, label, download) {
      if (!href) return "";
      return `<a class="button" href="${esc(localHref(href))}" ${download ? "download" : "target=\\"_blank\\" rel=\\"noreferrer\\""}>${esc(label)}</a>`;
    }

    function renderSummary() {
      $("summaryTable").innerHTML = `
        <thead><tr><th>Batch</th><th>Rows</th><th>Missing source</th><th>Plan mismatch</th><th>Issues</th><th>Top industries</th></tr></thead>
        <tbody>${(DATA.summary || []).map((row) => `
          <tr>
            <td>${esc(row.batch_id)}</td>
            <td>${fmt(row.candidate_rows)}</td>
            <td>${fmt(row.missing_source_rows)}</td>
            <td>${fmt(row.plan_mismatch_rows)}</td>
            <td>${fmt(row.issue_rows)}</td>
            <td>${esc(row.top_industries)}</td>
          </tr>`).join("")}</tbody>
      `;
    }

    function renderGuardrails() {
      $("guardTable").innerHTML = `
        <thead><tr><th>Status</th><th>Guardrail</th><th>Detail</th></tr></thead>
        <tbody>${(DATA.guardrails || []).map((row) => `
          <tr>
            <td><span class="status ${esc(row.status)}">${esc(row.status)}</span></td>
            <td>${esc(row.name)}</td>
            <td>${esc(row.detail)}</td>
          </tr>`).join("")}</tbody>
      `;
    }

    function renderTabs() {
      $("tabs").innerHTML = batchNames.map((name) => `<button class="tab ${name === activeBatch ? "active" : ""}" data-batch="${esc(name)}">${esc(name)} · ${fmt((batches[name] || []).length)}</button>`).join("");
      document.querySelectorAll("button.tab").forEach((node) => node.addEventListener("click", () => {
        activeBatch = node.dataset.batch;
        selectedId = "";
        renderTabs();
        renderRows();
      }));
    }

    function renderRows() {
      const rows = batches[activeBatch] || [];
      if (!selectedId) selectedId = rows[0]?.preflight_id || "";
      $("scope").textContent = `${activeBatch} · ${fmt(rows.length)} rows`;
      $("rows").innerHTML = rows.map((row) => {
        const active = row.preflight_id === selectedId ? " active" : "";
        return `
          <button class="row${active}" data-id="${esc(row.preflight_id)}">
            <div>
              <div class="row-title">${esc(row.topic || row.filename)}</div>
              <div class="row-meta">${esc(row.year)} · ${esc(row.date)} · ${esc(row.broker || "unknown")} · ${esc(row.industry_l1 || "未知")}</div>
            </div>
            <div class="rank">#${esc(row.batch_rank)}</div>
          </button>`;
      }).join("");
      document.querySelectorAll(".row[data-id]").forEach((node) => node.addEventListener("click", () => {
        selectedId = node.dataset.id;
        renderRows();
      }));
      renderDetail(rows.find((row) => row.preflight_id === selectedId) || rows[0]);
    }

    function renderDetail(row) {
      if (!row) {
        $("detailRank").textContent = "";
        $("detail").innerHTML = `<div class="meta">No row selected.</div>`;
        return;
      }
      $("detailRank").textContent = row.preflight_id;
      $("detail").innerHTML = `
        <dl>
          <dt>topic</dt><dd>${esc(row.topic)}</dd>
          <dt>issue_flags</dt><dd>${esc(row.issue_flags || "none")}</dd>
          <dt>plan_match</dt><dd>${row.matches_extract_plan === "1" ? "yes" : "no"} · rank ${esc(row.plan_rank || "-")}</dd>
          <dt>source_exists</dt><dd>${esc(row.source_exists)} · pdf ${esc(row.source_is_pdf)}</dd>
          <dt>company</dt><dd>${esc(row.company_name || "")}</dd>
          <dt>ticker</dt><dd>${esc(row.stock_code || "")}</dd>
          <dt>filename</dt><dd>${esc(row.filename)}</dd>
          <dt>filepath</dt><dd>${esc(row.filepath)}</dd>
          <dt>command</dt><dd><code>${esc(row.recommended_command)}</code></dd>
        </dl>
      `;
    }

    init();
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


def command_for(year: str, limit: int) -> str:
    return f"python3 rag_system/pipeline.py --year {year} --step 2 --max-files {limit}"


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def summary_fields() -> list[str]:
    return [
        "batch_id",
        "year",
        "limit",
        "file",
        "candidate_rows",
        "source_exists_rows",
        "missing_source_rows",
        "source_not_pdf_rows",
        "already_has_text_rows",
        "already_has_summary_rows",
        "known_image_pdf_rows",
        "plan_match_rows",
        "plan_mismatch_rows",
        "issue_rows",
        "top_industries",
        "top_brokers",
        "recommended_command",
        "writes_db",
        "requires_confirmation",
    ]


def guardrail_fields() -> list[str]:
    return ["name", "status", "detail"]


def issue_fields() -> list[str]:
    return ["issue_flag", *BATCH_FIELDS]


def split_flags(value: object) -> list[str]:
    return [part.strip() for part in clean(value).split("|") if part.strip()]


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
