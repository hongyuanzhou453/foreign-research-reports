#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RAG reports metadata sync.

Default mode is dry-run: read output/*_report_meta.jsonl and reports.db, then
write an auditable plan under output/rag_sync_plan without changing the DB.

Apply mode only updates the reports table metadata columns and inserts missing
metadata rows. It intentionally does not touch full_text, summaries, chunks, FTS,
or schema.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from lib.io_utils import write_json as write_status_json


DEFAULT_META_DIR = BASE_DIR / "output"
DEFAULT_DB_PATH = BASE_DIR / "rag_data" / "reports.db"
DEFAULT_PLAN_DIR = BASE_DIR / "output" / "rag_sync_plan"
YEARS = ("2025", "2026")

READINESS_FILENAME = "sync_metadata_readiness.json"
INDEX_FILENAME = "sync_metadata_index.csv"
REPORT_FILENAME = "sync_metadata_report.md"
SUMMARY_FILENAME = "sync_metadata_summary.csv"
MISSING_FILENAME = "sync_metadata_missing_in_db.csv"
UPDATES_FILENAME = "sync_metadata_updates.csv"
CLASSIFICATION_CHANGES_FILENAME = "sync_metadata_classification_changes.csv"
FIELD_CHANGES_FILENAME = "sync_metadata_field_changes.csv"

META_FIELDS = [
    "filepath",
    "filename",
    "year",
    "broker",
    "broker_raw",
    "date",
    "topic",
    "company_name",
    "stock_code",
    "industry_l1",
    "industry_l2",
    "is_industry_report",
    "rating",
    "rating_action",
]
UPDATE_FIELDS = [field for field in META_FIELDS if field != "filepath"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sync output/*_report_meta.jsonl metadata into rag_data/reports.db"
    )
    parser.add_argument(
        "--meta-dir",
        default=str(DEFAULT_META_DIR),
        help="Directory containing 2025_report_meta.jsonl and 2026_report_meta.jsonl",
    )
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="SQLite reports.db path")
    parser.add_argument(
        "--plan-dir",
        default=str(DEFAULT_PLAN_DIR),
        help="Directory for dry-run/apply audit CSVs",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write reports metadata to DB. Omit for dry-run.",
    )
    parser.add_argument(
        "--no-write-plan",
        action="store_true",
        help="Do not write dry-run plan artifacts. Useful for refresh dry-run checks.",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip SQLite backup before --apply. Not recommended.",
    )
    return parser.parse_args()


def load_source(meta_dir: Path) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    duplicate_paths = []
    for year in YEARS:
        path = meta_dir / f"{year}_report_meta.jsonl"
        if not path.exists():
            raise FileNotFoundError(f"metadata file not found: {path}")
        with path.open(encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                if not line.strip():
                    continue
                raw = json.loads(line)
                row = normalize_meta(raw, year)
                filepath = row["filepath"]
                if filepath in rows:
                    duplicate_paths.append(
                        {
                            "filepath": filepath,
                            "first_year": rows[filepath]["year"],
                            "year": year,
                            "line": line_no,
                        }
                    )
                rows[filepath] = row
    if duplicate_paths:
        raise ValueError(f"duplicate filepath in source metadata: {duplicate_paths[:5]}")
    return rows


def normalize_meta(raw: dict, year: str) -> dict:
    return {
        "filepath": raw.get("filepath", ""),
        "filename": raw.get("filename", ""),
        "year": year,
        "broker": raw.get("broker", ""),
        "broker_raw": raw.get("broker_raw", ""),
        "date": raw.get("date", ""),
        "topic": raw.get("topic", ""),
        "company_name": raw.get("company_name", ""),
        "stock_code": raw.get("stock_code", ""),
        "industry_l1": raw.get("industry_l1", ""),
        "industry_l2": raw.get("industry_l2", ""),
        "is_industry_report": 1 if raw.get("is_industry_report") else 0,
        "rating": raw.get("rating", ""),
        "rating_action": raw.get("rating_action", ""),
    }


def connect(db_path: Path, readonly: bool) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
    else:
        conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def load_db(conn: sqlite3.Connection) -> dict[str, dict]:
    return {row["filepath"]: dict(row) for row in conn.execute("SELECT * FROM reports")}


def changed_fields(db_row: dict, meta_row: dict) -> list[str]:
    fields = []
    for field in META_FIELDS:
        old = db_row.get(field, "")
        if old is None:
            old = ""
        if field == "is_industry_report":
            old = 1 if old else 0
        if old != meta_row[field]:
            fields.append(field)
    return fields


def build_plan(source: dict[str, dict], db_rows: dict[str, dict]) -> dict:
    missing = [source[fp] for fp in sorted(set(source) - set(db_rows))]
    extra = [db_rows[fp] for fp in sorted(set(db_rows) - set(source))]
    updates = []
    classification_changes = []
    field_changes = Counter()
    unchanged = 0

    for filepath in sorted(set(source) & set(db_rows)):
        meta_row = source[filepath]
        db_row = db_rows[filepath]
        changed = changed_fields(db_row, meta_row)
        if not changed:
            unchanged += 1
            continue

        field_changes.update(changed)
        row = {
            "year": meta_row["year"],
            "filename": meta_row["filename"],
            "changed_fields": "|".join(changed),
            "old_industry_l1": db_row.get("industry_l1", ""),
            "new_industry_l1": meta_row.get("industry_l1", ""),
            "old_industry_l2": db_row.get("industry_l2", ""),
            "new_industry_l2": meta_row.get("industry_l2", ""),
            "old_company": db_row.get("company_name", ""),
            "new_company": meta_row.get("company_name", ""),
            "old_ticker": db_row.get("stock_code", ""),
            "new_ticker": meta_row.get("stock_code", ""),
            "text_length": db_row.get("text_length", 0),
            "has_summary": db_row.get("has_summary", 0),
            "filepath": filepath,
        }
        updates.append(row)
        if (
            db_row.get("industry_l1", "") != meta_row.get("industry_l1", "")
            or db_row.get("industry_l2", "") != meta_row.get("industry_l2", "")
        ):
            classification_changes.append(row)

    return {
        "missing": missing,
        "extra": extra,
        "updates": updates,
        "classification_changes": classification_changes,
        "field_changes": field_changes,
        "unchanged": unchanged,
    }


def write_plan(plan_dir: Path, source: dict[str, dict], db_rows: dict[str, dict], plan: dict) -> dict:
    plan_dir.mkdir(parents=True, exist_ok=True)

    by_source_year = Counter(row["year"] for row in source.values())
    by_db_year = Counter(str(row.get("year", "")) for row in db_rows.values())
    summary_rows = [
        {
            "scope": "source_meta",
            "total": len(source),
            "2025": by_source_year.get("2025", 0),
            "2026": by_source_year.get("2026", 0),
        },
        {
            "scope": "db",
            "total": len(db_rows),
            "2025": by_db_year.get("2025", 0),
            "2026": by_db_year.get("2026", 0),
        },
        count_rows("missing_in_db", plan["missing"]),
        count_rows("extra_in_db", plan["extra"]),
        count_rows("to_update", plan["updates"]),
        count_rows("classification_changes", plan["classification_changes"]),
        {
            "scope": "db_has_text",
            "total": sum(1 for row in db_rows.values() if (row.get("text_length") or 0) > 0),
            "2025": sum(
                1
                for row in db_rows.values()
                if row.get("year") == "2025" and (row.get("text_length") or 0) > 0
            ),
            "2026": sum(
                1
                for row in db_rows.values()
                if row.get("year") == "2026" and (row.get("text_length") or 0) > 0
            ),
        },
        {
            "scope": "db_has_summary",
            "total": sum(1 for row in db_rows.values() if (row.get("has_summary") or 0) == 1),
            "2025": sum(
                1
                for row in db_rows.values()
                if row.get("year") == "2025" and (row.get("has_summary") or 0) == 1
            ),
            "2026": sum(
                1
                for row in db_rows.values()
                if row.get("year") == "2026" and (row.get("has_summary") or 0) == 1
            ),
        },
    ]
    write_csv(plan_dir / SUMMARY_FILENAME, summary_rows, ["scope", "total", "2025", "2026"])

    missing_fields = [
        "year",
        "filepath",
        "filename",
        "broker",
        "date",
        "topic",
        "company_name",
        "stock_code",
        "industry_l1",
        "industry_l2",
    ]
    write_csv(
        plan_dir / MISSING_FILENAME,
        [{field: row.get(field, "") for field in missing_fields} for row in plan["missing"]],
        missing_fields,
    )

    update_fields = [
        "year",
        "filename",
        "changed_fields",
        "old_industry_l1",
        "new_industry_l1",
        "old_industry_l2",
        "new_industry_l2",
        "old_company",
        "new_company",
        "old_ticker",
        "new_ticker",
        "text_length",
        "has_summary",
        "filepath",
    ]
    write_csv(plan_dir / UPDATES_FILENAME, plan["updates"], update_fields)
    write_csv(
        plan_dir / CLASSIFICATION_CHANGES_FILENAME,
        plan["classification_changes"],
        update_fields,
    )

    field_rows = [
        {"field": field, "count": count} for field, count in plan["field_changes"].most_common()
    ]
    write_csv(plan_dir / FIELD_CHANGES_FILENAME, field_rows, ["field", "count"])

    readiness = build_readiness(plan_dir, source, db_rows, plan)
    index_rows = build_index(plan_dir, readiness)
    write_csv(plan_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_status_json(plan_dir / READINESS_FILENAME, readiness)
    write_report(plan_dir / REPORT_FILENAME, readiness, index_rows)
    return readiness


def build_readiness(plan_dir: Path, source: dict[str, dict], db_rows: dict[str, dict], plan: dict) -> dict:
    relative_plan_dir = (
        plan_dir.relative_to(BASE_DIR / "output").as_posix()
        if plan_dir.is_relative_to(BASE_DIR / "output")
        else str(plan_dir)
    )
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_to_apply" if plan["updates"] or plan["missing"] else "in_sync",
        "source_records": len(source),
        "db_records": len(db_rows),
        "missing_in_db": len(plan["missing"]),
        "extra_in_db": len(plan["extra"]),
        "update_rows": len(plan["updates"]),
        "classification_change_rows": len(plan["classification_changes"]),
        "unchanged_rows": plan["unchanged"],
        "field_changes": dict(plan["field_changes"].most_common()),
        "apply_blocked": bool(plan["extra"]),
        "apply_block_reason": "DB contains records not present in output metadata" if plan["extra"] else "",
        "output_dir": relative_plan_dir,
        "summary_file": f"{relative_plan_dir}/{SUMMARY_FILENAME}",
        "missing_file": f"{relative_plan_dir}/{MISSING_FILENAME}",
        "updates_file": f"{relative_plan_dir}/{UPDATES_FILENAME}",
        "classification_changes_file": f"{relative_plan_dir}/{CLASSIFICATION_CHANGES_FILENAME}",
        "field_changes_file": f"{relative_plan_dir}/{FIELD_CHANGES_FILENAME}",
        "index_file": f"{relative_plan_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_plan_dir}/{REPORT_FILENAME}",
        "readiness_file": f"{relative_plan_dir}/{READINESS_FILENAME}",
        "safe_apply_command": "python3 rag_system/sync_metadata.py --apply",
        "no_write_targets_in_dry_run": [
            "2025年/",
            "2026年/",
            "config.py",
            "classify_reports.py",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def build_index(plan_dir: Path, readiness: dict) -> list[dict]:
    return [
        {
            "file": SUMMARY_FILENAME,
            "rows": 8,
            "description": "Source metadata, DB records, update rows, classification changes, text and summary coverage.",
        },
        {
            "file": MISSING_FILENAME,
            "rows": readiness["missing_in_db"],
            "description": "Source metadata records absent from reports.db.",
        },
        {
            "file": UPDATES_FILENAME,
            "rows": readiness["update_rows"],
            "description": "reports.db rows whose metadata differs from output JSONL.",
        },
        {
            "file": CLASSIFICATION_CHANGES_FILENAME,
            "rows": readiness["classification_change_rows"],
            "description": "Subset of update rows where industry_l1 or industry_l2 changes.",
        },
        {
            "file": FIELD_CHANGES_FILENAME,
            "rows": len(readiness["field_changes"]),
            "description": "Field-level change counts across update rows.",
        },
        {
            "file": INDEX_FILENAME,
            "rows": 8,
            "description": "Index for rag_sync_plan generated artifacts.",
        },
        {
            "file": REPORT_FILENAME,
            "rows": 1,
            "description": "Human-readable sync plan summary and safe workflow.",
        },
        {
            "file": READINESS_FILENAME,
            "rows": 1,
            "description": "Machine-readable sync readiness and output links.",
        },
    ]


def write_report(path: Path, readiness: dict, index_rows: list[dict]) -> None:
    lines = [
        "# RAG Metadata Sync Plan",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- source_records: {readiness['source_records']:,}",
        f"- db_records: {readiness['db_records']:,}",
        f"- missing_in_db: {readiness['missing_in_db']:,}",
        f"- extra_in_db: {readiness['extra_in_db']:,}",
        f"- update_rows: {readiness['update_rows']:,}",
        f"- classification_change_rows: {readiness['classification_change_rows']:,}",
        f"- unchanged_rows: {readiness['unchanged_rows']:,}",
        f"- apply_blocked: {readiness['apply_blocked']}",
        "",
        "## Safe Workflow",
        "",
        "```bash",
        "python3 rag_system/sync_metadata.py --no-write-plan",
        "python3 rag_system/sync_metadata.py",
        "python3 rag_system/sync_metadata.py --apply",
        "python3 validate_library.py",
        "```",
        "",
        "`--apply` is the only mode that writes `rag_data/reports.db`; default mode only writes this audit plan.",
        "",
        "## Field Changes",
        "",
        "| Field | Count |",
        "|---|---:|",
    ]
    for field, count in readiness["field_changes"].items():
        lines.append(f"| {field} | {count:,} |")

    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {row['rows']:,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def count_rows(scope: str, rows: list[dict]) -> dict:
    by_year = Counter(str(row.get("year", "")) for row in rows)
    return {
        "scope": scope,
        "total": len(rows),
        "2025": by_year.get("2025", 0),
        "2026": by_year.get("2026", 0),
    }


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def backup_db(conn: sqlite3.Connection, db_path: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = db_path.with_name(f"{db_path.stem}_before_metadata_sync_{timestamp}{db_path.suffix}")
    with sqlite3.connect(backup_path) as backup:
        conn.backup(backup)
    return backup_path


def apply_plan(
    conn: sqlite3.Connection,
    source: dict[str, dict],
    plan: dict,
) -> None:
    if plan["extra"]:
        raise RuntimeError(
            f"DB contains {len(plan['extra'])} records not present in source; refusing to apply"
        )

    insert_rows = plan["missing"]
    update_filepaths = {row["filepath"] for row in plan["updates"]}
    update_rows = [source[filepath] for filepath in sorted(update_filepaths)]

    insert_sql = f"""
        INSERT INTO reports ({", ".join(META_FIELDS)})
        VALUES ({", ".join(["?"] * len(META_FIELDS))})
    """
    update_sql = f"""
        UPDATE reports
        SET {", ".join(f"{field} = ?" for field in UPDATE_FIELDS)}
        WHERE filepath = ?
    """

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany(
            insert_sql,
            [[row[field] for field in META_FIELDS] for row in insert_rows],
        )
        conn.executemany(
            update_sql,
            [[row[field] for field in UPDATE_FIELDS] + [row["filepath"]] for row in update_rows],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def verify(conn: sqlite3.Connection, source: dict[str, dict]) -> dict:
    db_rows = load_db(conn)
    mismatches = []
    for filepath, meta_row in source.items():
        db_row = db_rows.get(filepath)
        if db_row is None:
            mismatches.append((filepath, "__missing__"))
            continue
        changed = changed_fields(db_row, meta_row)
        if changed:
            mismatches.append((filepath, "|".join(changed)))
            if len(mismatches) >= 20:
                break
    return {
        "db_records": len(db_rows),
        "source_records": len(source),
        "missing_after": len(set(source) - set(db_rows)),
        "extra_after": len(set(db_rows) - set(source)),
        "metadata_mismatches_after": len(mismatches),
        "chunks": conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
        "has_text": conn.execute("SELECT COUNT(*) FROM reports WHERE text_length > 0").fetchone()[0],
        "has_summary": conn.execute("SELECT COUNT(*) FROM reports WHERE has_summary = 1").fetchone()[0],
        "integrity_check": conn.execute("PRAGMA integrity_check").fetchone()[0],
    }


def main() -> None:
    args = parse_args()
    meta_dir = Path(args.meta_dir).resolve()
    db_path = Path(args.db).resolve()
    plan_dir = Path(args.plan_dir).resolve()

    source = load_source(meta_dir)
    readonly = not args.apply
    conn = connect(db_path, readonly=readonly)
    db_rows = load_db(conn)
    plan = build_plan(source, db_rows)
    readiness = build_readiness(plan_dir, source, db_rows, plan)
    if not args.no_write_plan:
        readiness = write_plan(plan_dir, source, db_rows, plan)

    print(f"source={len(source):,} db={len(db_rows):,}")
    print(
        "plan "
        f"missing={len(plan['missing']):,} "
        f"updates={len(plan['updates']):,} "
        f"classification_changes={len(plan['classification_changes']):,} "
        f"extra={len(plan['extra']):,}"
    )
    print(
        "readiness "
        f"status={readiness['status']} "
        f"updates={readiness['update_rows']:,} "
        f"classification_changes={readiness['classification_change_rows']:,} "
        f"extra={readiness['extra_in_db']:,}"
    )
    print(f"plan_dir={plan_dir}")
    if args.no_write_plan:
        print("no-write-plan: no plan artifacts written")

    if not args.apply:
        print("dry-run only; DB was not modified")
        conn.close()
        return

    backup_path = None
    if not args.no_backup:
        backup_path = backup_db(conn, db_path)
        print(f"backup={backup_path}")

    before_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    before_text = conn.execute("SELECT COUNT(*) FROM reports WHERE text_length > 0").fetchone()[0]
    before_summary = conn.execute("SELECT COUNT(*) FROM reports WHERE has_summary = 1").fetchone()[0]

    apply_plan(conn, source, plan)
    result = verify(conn, source)
    conn.close()

    result_path = plan_dir / "sync_metadata_apply_result.json"
    payload = {
        "applied_at": datetime.now().isoformat(timespec="seconds"),
        "source_meta_dir": str(meta_dir),
        "db_path": str(db_path),
        "backup_path": str(backup_path) if backup_path else "",
        "inserted": len(plan["missing"]),
        "updated": len(plan["updates"]),
        "classification_changes": len(plan["classification_changes"]),
        "before_chunks": before_chunks,
        "after_chunks": result["chunks"],
        "before_has_text": before_text,
        "after_has_text": result["has_text"],
        "before_has_summary": before_summary,
        "after_has_summary": result["has_summary"],
        **result,
    }
    result_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
