# -*- coding: utf-8 -*-
"""Shared read-only helpers for RAG planning and execution packets."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from lib.io_utils import scan_pdfs
from lib.paths import DB_PATH, META_JSONL, PDF_YEAR_DIRS, YEARS


def connect_readonly_db(db_path: Path = DB_PATH, *, immutable: bool = False) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"DB not found: {db_path}")
    suffix = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    conn = sqlite3.connect(f"file:{db_path}{suffix}", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def read_rag_db_snapshot(
    db_path: Path = DB_PATH,
    *,
    style: str = "preflight",
    missing_ok: bool = False,
    immutable: bool = False,
) -> dict:
    if not db_path.exists():
        if missing_ok:
            return {"exists": False, "path": str(db_path)}
        raise FileNotFoundError(f"DB not found: {db_path}")

    with connect_readonly_db(db_path, immutable=immutable) as conn:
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

    stat = db_path.stat()
    if style == "execution":
        return {
            "exists": True,
            "path": str(db_path),
            "mtime": int(stat.st_mtime),
            "mtime_ns": stat.st_mtime_ns,
            "integrity_check": integrity,
            "records": int(stats["records"] or 0),
            "has_text": int(stats["has_text"] or 0),
            "has_summary": int(stats["has_summary"] or 0),
            "image_pdf": int(stats["image_pdf"] or 0),
            "chunks": int(chunks or 0),
        }
    if style != "preflight":
        raise ValueError(f"unknown RAG DB snapshot style: {style}")
    return {
        "db_path": str(db_path),
        "db_mtime": int(stat.st_mtime),
        "integrity_check": integrity,
        "records": int(stats["records"] or 0),
        "has_text": int(stats["has_text"] or 0),
        "has_summary": int(stats["has_summary"] or 0),
        "image_pdf": int(stats["image_pdf"] or 0),
        "chunks": int(chunks or 0),
    }


def query_unprocessed_reports(db_path: Path, year: str, limit: int | None = None, *, immutable: bool = False) -> list[dict]:
    sql = """
        SELECT id, filepath, filename, year, broker, date, topic, company_name,
               stock_code, industry_l1, industry_l2, text_length, has_summary, is_image_pdf
        FROM reports
        WHERE year = ? AND text_length = 0
        ORDER BY date DESC
    """
    params: tuple[object, ...]
    if limit is None:
        params = (year,)
    else:
        sql += "\n        LIMIT ?"
        params = (year, limit)
    with connect_readonly_db(db_path, immutable=immutable) as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def rag_extract_command(year: str, limit: int) -> str:
    return f"python3 rag_system/pipeline.py --year {year} --step 2 --max-files {limit}"


def count_raw_pdfs_by_year() -> dict:
    counts = {year: len(scan_pdfs(PDF_YEAR_DIRS[year])) for year in YEARS}
    counts["total"] = sum(counts.values())
    return counts


def count_metadata_rows_by_year() -> dict:
    counts = {}
    for year in YEARS:
        path = META_JSONL[year]
        if not path.exists():
            counts[year] = 0
            continue
        with path.open(encoding="utf-8", errors="replace") as handle:
            counts[year] = sum(1 for line in handle if line.strip())
    counts["total"] = sum(counts.values())
    return counts


def json_for_html(value: object) -> str:
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")
