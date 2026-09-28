# -*- coding: utf-8 -*-
"""全项目共享 IO/类型转换工具。

此前这些函数在 25+ 个脚本里各自复制并产生了行为分叉
（to_int 有 4 个变体、write_csv 有 9 个），本模块是唯一权威实现：
- to_int: 健壮版，可解析千分位与浮点字符串（"1,234" / "3.0"）
- clean: None 判断版，0/False 保留字面（str(value or "") 会把 0 吞成空串）
- write_json: 统一带结尾换行
- CSV 一律 utf-8-sig（与既有产物及 Excel 兼容）
"""

import csv
import json
import os
from pathlib import Path

from lib.generation import attach_generation_id, payload_matches_active_generation


# ---------- JSON ----------

def read_json(path: Path) -> dict:
    """读 JSON dict；文件缺失/损坏/非 dict 一律返回 {}。"""
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload if payload_matches_active_generation(payload) else {}


def write_json(path: Path, payload: dict) -> None:
    attach_generation_id(payload)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


# ---------- CSV ----------

def read_csv_rows(path: Path, limit: int | None = None) -> list[dict]:
    """读 CSV 为 dict 列表；文件缺失返回 []。utf-8-sig 兼容 BOM。"""
    if not path.exists():
        return []
    rows: list[dict] = []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        for row in csv.DictReader(handle):
            rows.append(row)
            if limit is not None and len(rows) >= limit:
                break
    return rows


# 历史别名：约 19 个脚本叫它 read_csv
read_csv = read_csv_rows


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    """缺失字段补空串，多余字段忽略——对字段不齐的行不抛异常。"""
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def write_csv_auto(path: Path, rows: list[dict], preferred: list[str] | None = None) -> None:
    """按 rows 自动推导字段；preferred 字段优先排序。"""
    preferred = preferred or []
    fieldnames = sorted({field for row in rows for field in row})
    ordered = [field for field in preferred if field in fieldnames] + [
        field for field in fieldnames if field not in preferred
    ]
    if not ordered:
        ordered = list(preferred)
    write_csv(path, rows, ordered)


# ---------- 值清洗 ----------

def clean(value) -> str:
    return "" if value is None else str(value).strip()


def to_int(value) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or 0))
    except (ValueError, TypeError):
        return 0


# ---------- 领域数据 ----------

def load_meta_jsonl(path: Path) -> list[dict]:
    """逐行读取分类元数据 JSONL；损坏行跳过。"""
    rows: list[dict] = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def scan_pdfs(root: Path) -> list[Path]:
    """递归列出目录下全部 PDF，排除 macOS AppleDouble（._*）。"""
    if not root.exists():
        return []
    paths: list[Path] = []
    for dirpath, _dirnames, filenames in os.walk(root, onerror=_raise_walk_error):
        base = Path(dirpath)
        for name in filenames:
            if name.startswith("._") or not name.lower().endswith(".pdf"):
                continue
            paths.append(base / name)
    return sorted(paths)


def count_pdfs(root: Path) -> int:
    """快速计数 PDF；避免为了计数构建和 stat 全量 Path 列表。"""
    if not root.exists():
        return 0
    total = 0
    for _dirpath, _dirnames, filenames in os.walk(root, onerror=_raise_walk_error):
        total += sum(1 for name in filenames if not name.startswith("._") and name.lower().endswith(".pdf"))
    return total


def _raise_walk_error(error: OSError) -> None:
    raise error
