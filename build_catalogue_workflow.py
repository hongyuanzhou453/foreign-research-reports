#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified entrypoint for catalogue audit and sync preflight builders.

This wrapper only orchestrates read-only catalogue planning artifacts. It does
not run organize_files.py or create symlinks under 整理后/.
"""

from __future__ import annotations

import argparse
import sys

from lib.paths import BASE_DIR


STAGES = {
    "audit": ("lib.catalogue_audit", "build_catalogue_audit.py"),
    "sync-preflight": ("lib.catalogue_sync_preflight", "build_catalogue_sync_preflight.py"),
}

STAGE_ORDER = [
    "audit",
    "sync-preflight",
]


def parse_args() -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        description="Run catalogue audit and sync preflight stages through one entrypoint.",
        epilog="Pass stage-specific flags after the stage name, for example: audit --dry-run.",
    )
    parser.add_argument("stage", nargs="?", choices=[*STAGE_ORDER, "all"], help="Stage to run.")
    parser.add_argument("--list-stages", action="store_true", help="Print available stages and exit.")
    args, passthrough = parser.parse_known_args()
    if args.list_stages:
        for stage in STAGE_ORDER:
            print(f"{stage}: {STAGES[stage][1]}")
        raise SystemExit(0)
    if not args.stage:
        parser.print_help()
        raise SystemExit(2)
    return args, passthrough


def run_stage(stage: str, passthrough: list[str] | None = None) -> None:
    if passthrough is None:
        passthrough = sys.argv[1:]
    module, _script = STAGES[stage]
    from subprocess import run

    completed = run([sys.executable, "-m", module, *passthrough], cwd=BASE_DIR, check=False)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def main() -> None:
    args, passthrough = parse_args()
    stages = STAGE_ORDER if args.stage == "all" else [args.stage]
    for stage in stages:
        run_stage(stage, passthrough)


if __name__ == "__main__":
    main()
