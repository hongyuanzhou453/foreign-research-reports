#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build read-only RAG text coverage diagnostics.

This script reads rag_data/reports.db in immutable read-only mode and writes
derived audit files under output/rag_text_coverage/. It does not extract PDFs,
modify reports.db, write chunks, generate summaries, or touch source PDFs.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DB_PATH = BASE_DIR / "rag_data" / "reports.db"
COVERAGE_DIR = OUTPUT_DIR / "rag_text_coverage"

READINESS_FILENAME = "rag_text_coverage_readiness.json"
INDEX_FILENAME = "rag_text_coverage_index.csv"
REPORT_FILENAME = "rag_text_coverage_report.md"
MISSING_FILENAME = "rag_text_missing.csv"
EXISTING_FILENAME = "rag_text_existing.csv"
PRIORITY_FILENAME = "rag_text_priority_queue.csv"
IMAGE_FILENAME = "rag_text_image_pdf.csv"
BY_YEAR_FILENAME = "rag_text_coverage_by_year.csv"
BY_INDUSTRY_FILENAME = "rag_text_coverage_by_industry.csv"
BY_BROKER_FILENAME = "rag_text_coverage_by_broker.csv"

REPORT_FIELDS = [
    "priority_rank",
    "priority_score",
    "priority_reason",
    "coverage_status",
    "id",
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
    "page_count",
    "text_length",
    "chunk_count",
    "has_summary",
    "is_image_pdf",
    "processed_at",
    "summary_at",
]

GROUP_FIELDS = [
    "scope",
    "key",
    "total",
    "with_text",
    "without_text",
    "with_summary",
    "image_pdf",
    "source_missing",
    "coverage_pct",
    "summary_pct",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only RAG text coverage diagnostics.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned outputs without writing files.")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="SQLite reports.db path.")
    parser.add_argument("--output-dir", type=Path, default=COVERAGE_DIR, help="Output directory under output/.")
    parser.add_argument("--priority-limit", type=int, default=1000, help="Rows to include in priority queue CSV.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    db_path = resolve_workspace_path(args.db)
    output_dir = resolve_workspace_path(args.output_dir)
    rows = load_reports(db_path)
    annotate_rows(rows)

    missing_rows = [row for row in rows if not row["has_text_bool"]]
    existing_rows = [row for row in rows if row["has_text_bool"]]
    image_rows = [row for row in rows if row["is_image_pdf_bool"]]
    priority_rows = sorted(
        [row for row in missing_rows if row["source_exists_bool"] and not row["is_image_pdf_bool"]],
        key=priority_sort_key,
    )[: max(args.priority_limit, 0)]

    output_rows = {
        MISSING_FILENAME: [format_report_row(row) for row in sorted(missing_rows, key=missing_sort_key)],
        EXISTING_FILENAME: [format_report_row(row) for row in sorted(existing_rows, key=existing_sort_key)],
        PRIORITY_FILENAME: [format_report_row(row, rank=index) for index, row in enumerate(priority_rows, 1)],
        IMAGE_FILENAME: [format_report_row(row) for row in sorted(image_rows, key=missing_sort_key)],
        BY_YEAR_FILENAME: group_rows(rows, "year", "year"),
        BY_INDUSTRY_FILENAME: group_rows(rows, "industry_l1", "industry_l1"),
        BY_BROKER_FILENAME: group_rows(rows, "broker", "broker"),
    }
    readiness = build_readiness(output_dir, rows, missing_rows, existing_rows, image_rows, priority_rows)
    index_rows = build_index(readiness, output_rows)

    if args.dry_run:
        print("dry-run: no files written")
        print(f"db: {db_path}")
        print(f"output_dir: {output_dir}")
        print(
            "coverage="
            f"records={readiness['total_records']:,} "
            f"with_text={readiness['with_text']:,} "
            f"without_text={readiness['without_text']:,} "
            f"image_pdf={readiness['image_pdf']:,} "
            f"priority={readiness['priority_queue_rows']:,}"
        )
        for row in output_rows[BY_YEAR_FILENAME]:
            print(
                f"  - {row['key']}: total={row['total']} "
                f"with_text={row['with_text']} coverage={row['coverage_pct']}%"
            )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, file_rows in output_rows.items():
        fields = GROUP_FIELDS if filename.startswith("rag_text_coverage_by_") else REPORT_FIELDS
        write_csv(output_dir / filename, file_rows, fields)
    write_csv(output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_report(output_dir / REPORT_FILENAME, readiness, index_rows)

    print(f"wrote {output_dir}")
    print(
        "coverage="
        f"records={readiness['total_records']:,} "
        f"with_text={readiness['with_text']:,} "
        f"without_text={readiness['without_text']:,} "
        f"image_pdf={readiness['image_pdf']:,} "
        f"priority={readiness['priority_queue_rows']:,}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def load_reports(db_path: Path) -> list[dict]:
    if not db_path.exists():
        raise FileNotFoundError(f"reports.db not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    chunk_counts = {
        row["report_id"]: row["chunk_count"]
        for row in conn.execute("SELECT report_id, COUNT(*) AS chunk_count FROM chunks GROUP BY report_id")
    }
    rows = []
    for row in conn.execute(
        """
        SELECT id, filepath, filename, year, broker, date, topic, company_name,
               stock_code, industry_l1, industry_l2, page_count, text_length,
               has_summary, is_image_pdf, processed_at, summary_at
        FROM reports
        ORDER BY year DESC, date DESC, id DESC
        """
    ):
        item = dict(row)
        item["chunk_count"] = int(chunk_counts.get(row["id"], 0))
        rows.append(item)
    conn.close()
    return rows


def annotate_rows(rows: list[dict]) -> None:
    for row in rows:
        row["text_length"] = to_int(row.get("text_length"))
        row["page_count"] = to_int(row.get("page_count"))
        row["chunk_count"] = to_int(row.get("chunk_count"))
        row["has_summary"] = 1 if row.get("has_summary") else 0
        row["is_image_pdf"] = 1 if row.get("is_image_pdf") else 0
        row["has_text_bool"] = row["text_length"] > 0
        row["is_image_pdf_bool"] = bool(row["is_image_pdf"])
        row["source_exists_bool"] = bool(row.get("filepath") and Path(row["filepath"]).exists())
        score, reason = priority(row)
        row["priority_score"] = score
        row["priority_reason"] = reason


def priority(row: dict) -> tuple[int, str]:
    score = 0
    reasons = []
    if row["source_exists_bool"]:
        score += 100
        reasons.append("source_exists")
    else:
        reasons.append("source_missing")
    if row.get("year") == "2026":
        score += 50
        reasons.append("current_year")
    elif row.get("year") == "2025":
        score += 25
        reasons.append("backlog_year")
    if clean(row.get("industry_l1")) and clean(row.get("industry_l1")) != "其他":
        score += 20
        reasons.append("classified")
    if clean(row.get("company_name")) or clean(row.get("stock_code")):
        score += 15
        reasons.append("company_or_ticker")
    if clean(row.get("broker")) and clean(row.get("broker")) != "未知券商":
        score += 10
        reasons.append("known_broker")
    if row["is_image_pdf_bool"]:
        score -= 40
        reasons.append("ocr_needed")
    return score, " | ".join(reasons)


def priority_sort_key(row: dict) -> tuple:
    return (
        -row["priority_score"],
        str(row.get("year", "")),
        str(row.get("date", "")),
        str(row.get("broker", "")),
        str(row.get("filename", "")),
    )


def missing_sort_key(row: dict) -> tuple:
    return (str(row.get("year", "")), str(row.get("date", "")), row["priority_score"], str(row.get("filename", "")))


def existing_sort_key(row: dict) -> tuple:
    return (str(row.get("year", "")), str(row.get("date", "")), row["text_length"], str(row.get("filename", "")))


def format_report_row(row: dict, rank: int = 0) -> dict:
    return {
        "priority_rank": rank or "",
        "priority_score": row.get("priority_score", 0),
        "priority_reason": row.get("priority_reason", ""),
        "coverage_status": "with_text" if row["has_text_bool"] else "missing_text",
        "id": row.get("id", ""),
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
        "source_exists": 1 if row["source_exists_bool"] else 0,
        "page_count": row.get("page_count", 0),
        "text_length": row.get("text_length", 0),
        "chunk_count": row.get("chunk_count", 0),
        "has_summary": row.get("has_summary", 0),
        "is_image_pdf": row.get("is_image_pdf", 0),
        "processed_at": row.get("processed_at", ""),
        "summary_at": row.get("summary_at", ""),
    }


def group_rows(rows: list[dict], scope: str, field: str) -> list[dict]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[clean(row.get(field)) or "未知"].append(row)
    result = [group_summary(scope, key, items) for key, items in grouped.items()]
    result.sort(key=lambda row: (-to_int(row["without_text"]), -to_int(row["total"]), row["key"]))
    return result


def group_summary(scope: str, key: str, rows: list[dict]) -> dict:
    total = len(rows)
    with_text = sum(1 for row in rows if row["has_text_bool"])
    with_summary = sum(1 for row in rows if row.get("has_summary"))
    image_pdf = sum(1 for row in rows if row["is_image_pdf_bool"])
    source_missing = sum(1 for row in rows if not row["source_exists_bool"])
    return {
        "scope": scope,
        "key": key,
        "total": total,
        "with_text": with_text,
        "without_text": total - with_text,
        "with_summary": with_summary,
        "image_pdf": image_pdf,
        "source_missing": source_missing,
        "coverage_pct": pct(with_text, total),
        "summary_pct": pct(with_summary, total),
    }


def build_readiness(
    output_dir: Path,
    rows: list[dict],
    missing_rows: list[dict],
    existing_rows: list[dict],
    image_rows: list[dict],
    priority_rows: list[dict],
) -> dict:
    relative_output_dir = (
        output_dir.relative_to(OUTPUT_DIR).as_posix() if output_dir.is_relative_to(OUTPUT_DIR) else str(output_dir)
    )
    by_year = Counter(row.get("year", "") for row in rows)
    with_text_by_year = Counter(row.get("year", "") for row in existing_rows)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "coverage_gap" if missing_rows else "complete",
        "total_records": len(rows),
        "with_text": len(existing_rows),
        "without_text": len(missing_rows),
        "with_summary": sum(1 for row in rows if row.get("has_summary")),
        "image_pdf": len(image_rows),
        "image_pdf_without_text": sum(1 for row in image_rows if not row["has_text_bool"]),
        "source_missing": sum(1 for row in rows if not row["source_exists_bool"]),
        "priority_queue_rows": len(priority_rows),
        "extraction_ready_rows": sum(
            1 for row in missing_rows if row["source_exists_bool"] and not row["is_image_pdf_bool"]
        ),
        "coverage_pct": pct(len(existing_rows), len(rows)),
        "by_year": {
            year: {
                "total": by_year.get(year, 0),
                "with_text": with_text_by_year.get(year, 0),
                "without_text": by_year.get(year, 0) - with_text_by_year.get(year, 0),
            }
            for year in sorted(by_year)
        },
        "output_dir": relative_output_dir,
        "missing_file": f"{relative_output_dir}/{MISSING_FILENAME}",
        "existing_file": f"{relative_output_dir}/{EXISTING_FILENAME}",
        "priority_file": f"{relative_output_dir}/{PRIORITY_FILENAME}",
        "image_pdf_file": f"{relative_output_dir}/{IMAGE_FILENAME}",
        "by_year_file": f"{relative_output_dir}/{BY_YEAR_FILENAME}",
        "by_industry_file": f"{relative_output_dir}/{BY_INDUSTRY_FILENAME}",
        "by_broker_file": f"{relative_output_dir}/{BY_BROKER_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "safe_extract_command_hint": "python3 rag_system/pipeline.py --year 2026 --step 2 --max-files 100",
        "safe_summary_command_hint": "python3 rag_system/pipeline.py --year 2026 --step 3 --max-files 100",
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


def build_index(readiness: dict, output_rows: dict[str, list[dict]]) -> list[dict]:
    descriptions = {
        MISSING_FILENAME: "All DB records with text_length = 0.",
        EXISTING_FILENAME: "DB records that already have extracted text.",
        PRIORITY_FILENAME: "Top source-existing, non-image reports to consider for future extraction batches.",
        IMAGE_FILENAME: "Missing-text records already flagged as image PDFs; likely OCR path.",
        BY_YEAR_FILENAME: "Text and summary coverage grouped by year.",
        BY_INDUSTRY_FILENAME: "Text and summary coverage grouped by industry_l1.",
        BY_BROKER_FILENAME: "Text and summary coverage grouped by broker.",
    }
    rows = [
        {"file": filename, "rows": len(file_rows), "description": descriptions[filename]}
        for filename, file_rows in output_rows.items()
    ]
    rows.extend(
        [
            {"file": INDEX_FILENAME, "rows": len(rows) + 3, "description": "Index for RAG text coverage artifacts."},
            {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable coverage summary and safe next commands."},
            {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable coverage status and output links."},
        ]
    )
    return rows


def write_report(path: Path, readiness: dict, index_rows: list[dict]) -> None:
    lines = [
        "# RAG Text Coverage Diagnostics",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- total_records: {readiness['total_records']:,}",
        f"- with_text: {readiness['with_text']:,}",
        f"- without_text: {readiness['without_text']:,}",
        f"- coverage_pct: {readiness['coverage_pct']}%",
        f"- with_summary: {readiness['with_summary']:,}",
        f"- image_pdf: {readiness['image_pdf']:,}",
        f"- image_pdf_without_text: {readiness['image_pdf_without_text']:,}",
        f"- extraction_ready_rows: {readiness['extraction_ready_rows']:,}",
        f"- priority_queue_rows: {readiness['priority_queue_rows']:,}",
        "",
        "## Safe Workflow",
        "",
        "This diagnostic does not extract PDFs or write `rag_data/reports.db`.",
        "The commands below are only next-step hints and should not be run without explicit confirmation because they write DB text/chunks/summaries.",
        "",
        "```bash",
        readiness["safe_extract_command_hint"],
        readiness["safe_summary_command_hint"],
        "python3 validate_library.py",
        "```",
        "",
        "## Year Coverage",
        "",
        "| Year | Total | With Text | Without Text |",
        "|---|---:|---:|---:|",
    ]
    for year, row in readiness["by_year"].items():
        lines.append(f"| {year} | {row['total']:,} | {row['with_text']:,} | {row['without_text']:,} |")

    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {row['rows']:,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def pct(numerator: int, denominator: int) -> str:
    return f"{(numerator / denominator * 100):.2f}" if denominator else "0.00"


def clean(value: object) -> str:
    return str(value or "").strip()


def to_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
