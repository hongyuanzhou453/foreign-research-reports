# -*- coding: utf-8 -*-
"""Shared helpers for fast-lane review planning scripts."""

from __future__ import annotations

import json

from lib.io_utils import clean


def group_by_review_id(rows: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        review_id = clean(row.get("review_id"))
        if review_id:
            grouped.setdefault(review_id, []).append(row)
    return grouped


def json_for_html(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
