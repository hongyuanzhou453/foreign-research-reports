#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified entrypoint for status, action, and confirmation hub builders.

This wrapper keeps the existing status builder contracts intact while giving
refresh_workflow.yaml one stable command surface for the status-hub family.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from lib.paths import BASE_DIR


STAGES = {
    "next-actions": "build_next_actions.py",
    "manual-review-worklist": "build_manual_review_worklist.py",
    "confirmation-impact": "build_confirmation_impact.py",
    "redline-actions": "build_redline_actions.py",
    "project-status": "build_project_status.py",
}

STAGE_ORDER = [
    "next-actions",
    "manual-review-worklist",
    "confirmation-impact",
    "redline-actions",
    "project-status",
]


def parse_args() -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        description="Run status, action, and confirmation hub stages through one entrypoint.",
        epilog="Pass stage-specific flags after the stage name, for example: next-actions --dry-run.",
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
