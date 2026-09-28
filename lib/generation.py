# -*- coding: utf-8 -*-
"""Generation identity and consistency checks for derived status artifacts.

``refresh_research_library.py`` creates one generation id for a write run and
exports it through ``RESEARCH_LIBRARY_GENERATION_ID``.  Builders attach that id
to their canonical JSON status payloads.  Readers running inside the refresh
process must not consume status JSON from an older generation.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path


GENERATION_ID_ENV = "RESEARCH_LIBRARY_GENERATION_ID"

_EXCLUDED_STATUS_PARTS = {"backups", "p2_tmp", "playwright"}
_CORE_STATUS_PATHS = (
    "refresh/last_refresh.json",
    "refresh/post_summary_commands.json",
    "health/library_health.json",
    "project_status/project_status_readiness.json",
    "static_view_validation/static_view_validation_readiness.json",
    "manifest/artifact_manifest.json",
)


def current_generation_id() -> str:
    """Return the active refresh generation id, or an empty string."""
    return os.environ.get(GENERATION_ID_ENV, "").strip()


def create_generation_id() -> str:
    """Create a sortable, collision-resistant generation id."""
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{timestamp}-{uuid.uuid4().hex[:10]}"


def attach_generation_id(payload: dict) -> dict:
    """Attach the active generation id in place and return ``payload``."""
    generation_id = current_generation_id()
    if generation_id:
        payload["generation_id"] = generation_id
    return payload


def payload_generation_id(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("generation_id") or "").strip()


def payload_matches_active_generation(payload: object) -> bool:
    """Return whether a payload may be consumed in the active process.

    Outside a refresh generation, generation filtering is disabled so normal
    interactive reads remain backward compatible.
    """
    expected = current_generation_id()
    return not expected or payload_generation_id(payload) == expected


def status_artifact_paths(output_dir: Path) -> list[Path]:
    """Return canonical machine-readable status artifacts under ``output/``."""
    paths = {
        path
        for path in output_dir.rglob("*readiness.json")
        if not path.name.startswith("._")
        and not any(part in _EXCLUDED_STATUS_PARTS for part in path.relative_to(output_dir).parts)
    }
    paths.update(output_dir / relative for relative in _CORE_STATUS_PATHS)
    return sorted(paths)


def inspect_generation_contract(
    output_dir: Path,
    *,
    expected_generation_id: str = "",
    exclude_paths: tuple[Path, ...] = (),
) -> dict:
    """Inspect whether all canonical status JSON belongs to one generation."""
    excluded = {path.resolve() for path in exclude_paths}
    paths = [path for path in status_artifact_paths(output_dir) if path.resolve() not in excluded]

    rows = []
    for path in paths:
        payload: dict = {}
        error = ""
        if not path.exists():
            error = "missing"
        else:
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                payload = value if isinstance(value, dict) else {}
                if not isinstance(value, dict):
                    error = "not_object"
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                error = str(exc)
        rows.append(
            {
                "path": path.relative_to(output_dir).as_posix(),
                "exists": path.exists(),
                "generation_id": payload_generation_id(payload),
                "error": error,
            }
        )

    expected = expected_generation_id.strip() or current_generation_id()
    if not expected:
        refresh_row = next((row for row in rows if row["path"] == "refresh/last_refresh.json"), None)
        expected = str((refresh_row or {}).get("generation_id") or "")

    missing_generation = [row["path"] for row in rows if not row["generation_id"]]
    mismatched = [
        row["path"]
        for row in rows
        if expected and row["generation_id"] and row["generation_id"] != expected
    ]
    unreadable = [row["path"] for row in rows if row["error"]]
    ids = sorted({row["generation_id"] for row in rows if row["generation_id"]})

    if not expected and not ids:
        status = "legacy_without_generation"
    elif expected and not missing_generation and not mismatched and not unreadable:
        status = "ok"
    else:
        status = "fail"

    dashboard = inspect_dashboard_generation(output_dir / "research_dashboard.html")
    if expected and dashboard.get("generation_id") != expected:
        status = "fail"

    return {
        "status": status,
        "expected_generation_id": expected,
        "generation_ids": ids,
        "artifact_rows": len(rows),
        "missing_generation_rows": len(missing_generation),
        "mismatched_generation_rows": len(mismatched),
        "unreadable_rows": len(unreadable),
        "missing_generation_paths": missing_generation,
        "mismatched_generation_paths": mismatched,
        "unreadable_paths": unreadable,
        "dashboard": dashboard,
        "rows": rows,
    }


def inspect_dashboard_generation(path: Path) -> dict:
    """Read generation metadata embedded in ``research_dashboard.html``."""
    if not path.exists():
        return {"exists": False, "generation_id": "", "source_generation_ids": {}, "error": "missing"}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"exists": True, "generation_id": "", "source_generation_ids": {}, "error": str(exc)}

    match = re.search(
        r'<script id="build-data" type="application/json">(.*?)</script>',
        text,
        flags=re.DOTALL,
    )
    if not match:
        return {"exists": True, "generation_id": "", "source_generation_ids": {}, "error": "build_meta_missing"}
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        return {"exists": True, "generation_id": "", "source_generation_ids": {}, "error": str(exc)}
    return {
        "exists": True,
        "generation_id": str(payload.get("generationId") or ""),
        "source_generation_ids": payload.get("sourceGenerationIds") or {},
        "error": "",
    }
