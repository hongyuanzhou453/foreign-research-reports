#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim for the catalogue sync preflight workflow stage."""

from __future__ import annotations

from build_catalogue_workflow import run_stage


if __name__ == "__main__":
    run_stage("sync-preflight")
