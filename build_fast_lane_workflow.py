#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified entrypoint for fast-lane review planning scripts.

This wrapper is intentionally thin for the first consolidation step: it keeps
the existing script contracts intact while giving refresh_workflow.yaml one
stable command surface to target.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from lib.paths import BASE_DIR


STAGES = {
    "approval-preview": "build_fast_lane_approval_preview.py",
    "risk-audit": "build_fast_lane_risk_audit.py",
    "risk-gated-preview": "build_fast_lane_risk_gated_preview.py",
    "low-risk-spot-check": "build_fast_lane_low_risk_spot_check.py",
    "low-risk-apply-preflight": "build_fast_lane_low_risk_apply_preflight.py",
    "non-low-review": "build_fast_lane_non_low_review.py",
}

STAGE_ORDER = [
    "approval-preview",
    "risk-audit",
    "risk-gated-preview",
    "low-risk-spot-check",
    "low-risk-apply-preflight",
    "non-low-review",
]


def parse_args() -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        description="Run fast-lane review workflow stages through one entrypoint.",
        epilog="Pass stage-specific flags after the stage name, for example: approval-preview --dry-run.",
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
