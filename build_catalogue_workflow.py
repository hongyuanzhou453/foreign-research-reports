#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified entrypoint for catalogue audit and sync preflight builders.

This wrapper only orchestrates read-only catalogue planning artifacts. It does
not run organize_files.py or create symlinks under 整理后/.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from lib.paths import BASE_DIR


STAGES = {
    "audit": "build_catalogue_audit.py",
    "sync-preflight": "build_catalogue_sync_preflight.py",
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
