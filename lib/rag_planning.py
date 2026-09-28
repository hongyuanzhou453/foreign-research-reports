# -*- coding: utf-8 -*-
"""Shared read-only helpers for RAG planning and execution packets."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from lib.io_utils import count_pdfs
from lib.paths import DB_PATH, META_JSONL, PDF_YEAR_DIRS, YEARS

RAG_PYTHON_ENV = "RAG_PYTHON"
RAG_REQUIRED_IMPORTS = ("pypdf", "requests", "rag_system.pipeline")
RAG_IMPORT_PROBE_TIMEOUT_SECONDS = 15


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


def resolve_rag_python(interpreter: str | Path | None = None) -> tuple[str, str]:
    """Resolve the configured RAG interpreter without guessing user-specific paths."""
    if interpreter is not None:
        raw = os.fspath(interpreter).strip()
        source = "explicit"
    elif os.environ.get(RAG_PYTHON_ENV, "").strip():
        raw = os.environ[RAG_PYTHON_ENV].strip()
        source = f"env:{RAG_PYTHON_ENV}"
    else:
        raw = sys.executable
        source = "sys.executable"

    if not raw:
        return "", source

    expanded = os.path.expanduser(raw)
    if os.sep not in expanded and (os.altsep is None or os.altsep not in expanded):
        resolved = shutil.which(expanded)
        return (resolved or expanded), source

    path = Path(expanded)
    if not path.is_absolute():
        path = Path.cwd() / path
    return str(path), source


@lru_cache(maxsize=16)
def _probe_rag_python(executable: str, source: str) -> dict:
    result = {
        "ready": False,
        "executable": executable,
        "source": source,
        "required_imports": list(RAG_REQUIRED_IMPORTS),
        "returncode": None,
        "detail": "",
    }
    if not executable:
        result["detail"] = "no Python interpreter was configured or available"
        return result

    path = Path(executable)
    if not path.is_file():
        result["detail"] = f"interpreter not found: {executable}"
        return result
    if not os.access(path, os.X_OK):
        result["detail"] = f"interpreter is not executable: {executable}"
        return result

    probe_source = "\n".join(
        [
            "import importlib",
            *(f"importlib.import_module({module!r})" for module in RAG_REQUIRED_IMPORTS),
        ]
    )
    try:
        completed = subprocess.run(
            [executable, "-c", probe_source],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True,
            text=True,
            timeout=RAG_IMPORT_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        result["detail"] = f"interpreter probe failed: {exc}"
        return result

    result["returncode"] = completed.returncode
    if completed.returncode == 0:
        result["ready"] = True
        result["detail"] = "all required RAG imports succeeded"
        return result

    output = (completed.stderr or completed.stdout or "import probe failed").strip()
    result["detail"] = output.splitlines()[-1] if output else "import probe failed"
    return result


def probe_rag_python(interpreter: str | Path | None = None) -> dict:
    """Verify that one interpreter can import the modules used by RAG Step 2."""
    executable, source = resolve_rag_python(interpreter)
    return dict(_probe_rag_python(executable, source))


def rag_extract_command(year: str, limit: int, interpreter: str | Path | None = None) -> str:
    """Build an extraction command only when its interpreter passed the import probe."""
    runtime = probe_rag_python(interpreter)
    if not runtime["ready"]:
        return ""
    return (
        f"{shlex.quote(runtime['executable'])} rag_system/pipeline.py "
        f"--year {shlex.quote(str(year))} --step 2 --max-files {int(limit)}"
    )


def count_raw_pdfs_by_year() -> dict:
    counts = {year: count_pdfs(PDF_YEAR_DIRS[year]) for year in YEARS}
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
