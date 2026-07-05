# -*- coding: utf-8 -*-
"""全项目路径常量。生产者与消费者引用同一符号，产物改名时只改这里。"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "output"
CONFIG_DIR = BASE_DIR / "config"
RAG_DATA_DIR = BASE_DIR / "rag_data"
DB_PATH = RAG_DATA_DIR / "reports.db"
CATALOGUE_DIR = BASE_DIR / "整理后"

YEARS = ("2025", "2026")
PDF_YEAR_DIRS = {year: BASE_DIR / f"{year}年" for year in YEARS}
META_JSONL = {year: OUTPUT_DIR / f"{year}_report_meta.jsonl" for year in YEARS}
REPORT_INDEX_MD = {year: OUTPUT_DIR / f"{year}_report_index.md" for year in YEARS}


def resolve_workspace_path(path: Path) -> Path:
    """相对路径按工作区根解析；绝对路径原样返回。"""
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def relative_to_output(path: Path) -> str:
    try:
        return path.relative_to(OUTPUT_DIR).as_posix()
    except ValueError:
        return str(path)
