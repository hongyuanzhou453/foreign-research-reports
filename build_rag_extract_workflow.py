#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified entrypoint for read-only RAG extraction planning scripts.

This wrapper only orchestrates planning artifacts around rag_data/reports.db.
It intentionally does not run the PDF extraction pipeline or write DB records.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from lib.paths import BASE_DIR


STAGES = {
    "text-coverage": "build_rag_text_coverage.py",
    "extract-plan": "build_rag_extract_plan.py",
    "extract-preflight": "build_rag_extract_preflight.py",
    "execution-packet": "build_rag_execution_packet.py",
}

STAGE_ORDER = [
    "text-coverage",
    "extract-plan",
    "extract-preflight",
    "execution-packet",
]


def parse_args() -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        description="Run read-only RAG extraction planning stages through one entrypoint.",
        epilog="Pass stage-specific flags after the stage name, for example: text-coverage --dry-run.",
    )
    parser.add_argument("stage", nargs="?", choices=[*STAGE_ORDER, "all"], help="Stage to run.")
    parser.add_argument("--list-stages", action="store_true", help="Print available stages and exit.")
    args, passthrough = parser.parse_known_args()
    if args.list_stages:
        for stage in STAGE_ORDER:
            print(f"{stage}: {STAGES[stage]}")
        raise SystemExit(0)
    if not args.stage:
        parser.print_help()
        raise SystemExit(2)
    return args, passthrough


def main() -> None:
    args, passthrough = parse_args()
    stages = STAGE_ORDER if args.stage == "all" else [args.stage]
    for stage in stages:
        script = STAGES[stage]
        completed = subprocess.run([sys.executable, script, *passthrough], cwd=BASE_DIR, check=False)
        if completed.returncode != 0:
            raise SystemExit(completed.returncode)


if __name__ == "__main__":
    main()
