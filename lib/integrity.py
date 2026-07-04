# -*- coding: utf-8 -*-
"""刷新摘要（output/refresh/last_refresh.json）受保护文件指纹校验。

此前 validate_library.py 与 validate_static_views.py 各持一份逐字节相同的拷贝，
本模块是唯一权威实现。
"""


def protected_summary_stats(refresh_summary: dict) -> dict:
    before = (refresh_summary.get("before") or {}).get("protected_files") or {}
    after = (refresh_summary.get("after") or {}).get("protected_files") or {}
    paths = sorted(set(before) | set(after))
    stats = {"rows": len(paths), "same_rows": 0, "exists_rows": 0, "sha256_rows": 0}
    for path in paths:
        before_fp = before.get(path) or {}
        after_fp = after.get(path) or {}
        if before_fp == after_fp:
            stats["same_rows"] += 1
        if before_fp.get("exists") is True and after_fp.get("exists") is True:
            stats["exists_rows"] += 1
        if valid_sha256(before_fp.get("sha256")) and valid_sha256(after_fp.get("sha256")):
            stats["sha256_rows"] += 1
    return stats


def valid_sha256(value: object) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text.lower())
