#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified entrypoint for rule-review candidate and packet builders.

This wrapper keeps the existing builder contracts intact while giving the
refresh workflow one stable command surface for the review-packet family.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from lib.paths import BASE_DIR


STAGES = {
    "rule-candidates": "build_rule_candidates.py",
    "evidence": "build_review_evidence.py",
    "packets": "build_review_packets.py",
}

STAGE_ORDER = [
    "rule-candidates",
    "evidence",
    "packets",
]


def parse_args() -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        description="Run rule-review candidate and packet stages through one entrypoint.",
        epilog="Pass stage-specific flags after the stage name, for example: packets --dry-run.",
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
