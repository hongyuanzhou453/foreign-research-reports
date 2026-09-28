#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate that canonical status artifacts belong to one refresh generation."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from lib.generation import inspect_generation_contract
from lib.io_utils import read_json
from lib.paths import OUTPUT_DIR


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate refresh generation consistency.")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--expected-generation-id", default="")
    parser.add_argument("--require-generation", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    return parser.parse_args()


def evaluate(output_dir: Path, expected_generation_id: str = "") -> dict:
    result = inspect_generation_contract(
        output_dir,
        expected_generation_id=expected_generation_id,
    )
    expected = result["expected_generation_id"]
    source_mismatches: list[str] = []

    project = read_json(output_dir / "project_status" / "project_status_readiness.json")
    for name in ("health", "refresh"):
        actual = str((project.get("source_generation_ids") or {}).get(name) or "")
        if expected and actual != expected:
            source_mismatches.append(f"project_status:{name}")

    static = read_json(output_dir / "static_view_validation" / "static_view_validation_readiness.json")
    for name in ("health", "project_status"):
        actual = str((static.get("source_generation_ids") or {}).get(name) or "")
        if expected and actual != expected:
            source_mismatches.append(f"static_view_validation:{name}")
    if expected and str(static.get("dashboard_generation_id") or "") != expected:
        source_mismatches.append("static_view_validation:dashboard")

    dashboard_sources = result.get("dashboard", {}).get("source_generation_ids") or {}
    for name in ("health", "project_status"):
        if expected and str(dashboard_sources.get(name) or "") != expected:
            source_mismatches.append(f"dashboard:{name}")

    result["source_generation_mismatch_rows"] = len(source_mismatches)
    result["source_generation_mismatches"] = source_mismatches
    if source_mismatches:
        result["status"] = "fail"
    return result


def run_self_test() -> None:
    generation_id = "20260710T000000Z-selftest"
    with tempfile.TemporaryDirectory() as tmp:
        output_dir = Path(tmp)
        payloads = {
            "refresh/last_refresh.json": {},
            "refresh/post_summary_commands.json": {},
            "health/library_health.json": {},
            "project_status/project_status_readiness.json": {
                "source_generation_ids": {"health": generation_id, "refresh": generation_id},
            },
            "static_view_validation/static_view_validation_readiness.json": {
                "source_generation_ids": {"health": generation_id, "project_status": generation_id},
                "dashboard_generation_id": generation_id,
            },
            "manifest/artifact_manifest.json": {},
            "domain/example_readiness.json": {},
        }
        for relative, payload in payloads.items():
            path = output_dir / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"generation_id": generation_id, **payload}),
                encoding="utf-8",
            )
        dashboard_meta = {
            "generationId": generation_id,
            "sourceGenerationIds": {"health": generation_id, "project_status": generation_id},
        }
        (output_dir / "research_dashboard.html").write_text(
            '<script id="build-data" type="application/json">'
            + json.dumps(dashboard_meta)
            + "</script>",
            encoding="utf-8",
        )

        assert evaluate(output_dir, generation_id)["status"] == "ok"
        broken = output_dir / "domain" / "example_readiness.json"
        broken.write_text(json.dumps({"generation_id": "other"}), encoding="utf-8")
        assert evaluate(output_dir, generation_id)["status"] == "fail"
        broken.write_text(json.dumps({"generation_id": generation_id}), encoding="utf-8")
        dashboard_meta["sourceGenerationIds"]["health"] = "other"
        (output_dir / "research_dashboard.html").write_text(
            '<script id="build-data" type="application/json">'
            + json.dumps(dashboard_meta)
            + "</script>",
            encoding="utf-8",
        )
        assert evaluate(output_dir, generation_id)["status"] == "fail"
    print("generation_contract_self_test=ok checks=3")


def main() -> None:
    args = parse_args()
    if args.self_test:
        run_self_test()
        return
    result = evaluate(args.output_dir.resolve(), args.expected_generation_id)
    print(
        "generation_contract="
        f"status={result['status']} "
        f"expected={result['expected_generation_id'] or 'legacy'} "
        f"artifacts={result['artifact_rows']} "
        f"missing={result['missing_generation_rows']} "
        f"mismatched={result['mismatched_generation_rows']} "
        f"source_mismatched={result['source_generation_mismatch_rows']}"
    )
    for path in (
        result["missing_generation_paths"]
        + result["mismatched_generation_paths"]
        + result["source_generation_mismatches"]
    )[:20]:
        print(f"generation_issue={path}")
    if result["status"] == "fail" or (
        args.require_generation and result["status"] != "ok"
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
