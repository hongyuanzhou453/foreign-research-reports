#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Validate that RAG pipeline max_files is a hard processing limit.

This script monkeypatches pipeline dependencies. It does not read PDFs, call
external APIs, write summaries, or modify rag_data/reports.db.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass

if "pypdf" not in sys.modules:
    pypdf_stub = types.ModuleType("pypdf")
    pypdf_stub.PdfReader = object
    sys.modules["pypdf"] = pypdf_stub
if "requests" not in sys.modules:
    requests_stub = types.ModuleType("requests")

    class Session:
        trust_env = False

    requests_stub.Session = Session
    sys.modules["requests"] = requests_stub

import rag_system.pipeline as pipeline
import rag_system.run_summaries as run_summaries


MISSING = object()


@dataclass
class Chunk:
    page_end: int = 0
    chunk_id: int = 0
    text: str = "chunk"
    page_start: int = 0
    char_offset: int = 0


def main() -> None:
    checks = [
        validate_step2_extract_text_limit(),
        validate_step3_pipeline_summary_limit(),
        validate_run_summaries_limit(),
    ]
    failures = [name for name, ok in checks if not ok]
    if failures:
        raise SystemExit(f"failed: {', '.join(failures)}")
    print(f"rag_pipeline_limits=ok checks={len(checks)}")


def validate_step2_extract_text_limit() -> tuple[str, bool]:
    calls = {"fetch_limits": [], "process_ids": [], "text_updates": [], "chunk_inserts": []}

    def fake_get_unprocessed_reports(year: str, limit: int) -> list[dict]:
        calls["fetch_limits"].append(limit)
        return [
            {"id": idx, "filepath": f"/tmp/report-{idx}.pdf", "filename": f"report-{idx}.pdf"}
            for idx in range(limit)
        ]

    def fake_process_pdf(filepath: str, chunk_size: int, overlap: int):
        calls["process_ids"].append(filepath)
        return "full text", [Chunk()], False

    def fake_update_report_text(report_id: int, full_text: str, page_count: int, text_length: int, is_image: bool = False):
        calls["text_updates"].append(report_id)

    def fake_insert_chunks(report_id: int, chunks: list):
        calls["chunk_inserts"].append(report_id)

    originals = patch_attrs(
        pipeline,
        {
            "get_unprocessed_reports": fake_get_unprocessed_reports,
            "process_pdf": fake_process_pdf,
            "update_report_text": fake_update_report_text,
            "insert_chunks": fake_insert_chunks,
        },
    )
    try:
        processed = pipeline.step2_extract_text("2026", batch_size=100, max_files=3)
    finally:
        restore_attrs(pipeline, originals)

    ok = (
        processed == 3
        and calls["fetch_limits"] == [3]
        and len(calls["process_ids"]) == 3
        and len(calls["text_updates"]) == 3
        and len(calls["chunk_inserts"]) == 3
    )
    print(f"step2_extract_text_limit={'ok' if ok else 'fail'} details={calls}")
    return "step2_extract_text_limit", ok


def validate_step3_pipeline_summary_limit() -> tuple[str, bool]:
    calls = {"fetch_limits": [], "summary_batches": [], "summary_updates": [], "file_writes": []}

    class FakeFile:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def write(self, text: str):
            calls["file_writes"].append(text)

    def fake_get_unsummarized_reports(year: str, limit: int) -> list[dict]:
        calls["fetch_limits"].append(limit)
        return [
            {"id": idx, "broker": "B", "date": "2026-01-01", "topic": f"topic {idx}"}
            for idx in range(limit)
        ]

    def fake_batch_generate_summaries(reports: list[dict]) -> dict:
        calls["summary_batches"].append(len(reports))
        return {row["id"]: f"summary {row['id']}" for row in reports}

    def fake_update_report_summary(report_id: int, summary: str):
        calls["summary_updates"].append(report_id)

    originals = patch_attrs(
        pipeline,
        {
            "get_unsummarized_reports": fake_get_unsummarized_reports,
            "batch_generate_summaries": fake_batch_generate_summaries,
            "update_report_summary": fake_update_report_summary,
            "get_stats": lambda: {},
            "open": lambda *_args, **_kwargs: FakeFile(),
        },
    )
    makedirs_original = pipeline.os.makedirs
    pipeline.os.makedirs = lambda *_args, **_kwargs: None
    try:
        summarized = pipeline.step3_generate_summaries("2026", batch_size=50, max_files=4)
    finally:
        pipeline.os.makedirs = makedirs_original
        restore_attrs(pipeline, originals)

    ok = (
        summarized == 4
        and calls["fetch_limits"] == [4]
        and calls["summary_batches"] == [4]
        and len(calls["summary_updates"]) == 4
    )
    print(f"step3_pipeline_summary_limit={'ok' if ok else 'fail'} details={calls}")
    return "step3_pipeline_summary_limit", ok


def validate_run_summaries_limit() -> tuple[str, bool]:
    calls = {"fetch_limits": [], "api_calls": [], "summary_updates": []}

    class FakeResult:
        def fetchone(self):
            return [10]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, *_args, **_kwargs):
            return FakeResult()

    def fake_get_unsummarized_reports(year: str, limit: int) -> list[dict]:
        calls["fetch_limits"].append(limit)
        return [
            {
                "id": idx,
                "broker": "B",
                "date": "2026-01-01",
                "topic": f"topic {idx}",
                "company_name": "",
                "industry_l1": "",
                "industry_l2": "",
                "full_text": "x" * 80,
            }
            for idx in range(limit)
        ]

    def fake_generate_summary(full_text: str, broker: str = "", topic: str = "", company: str = "") -> str:
        calls["api_calls"].append(topic)
        return ""

    def fake_update_report_summary(report_id: int, summary: str):
        calls["summary_updates"].append(report_id)

    originals = patch_attrs(
        run_summaries,
        {
            "get_connection": lambda: FakeConnection(),
            "get_unsummarized_reports": fake_get_unsummarized_reports,
            "generate_summary": fake_generate_summary,
            "update_report_summary": fake_update_report_summary,
            "get_stats": lambda: {"total_reports": 0, "processed": 0, "summarized": 0},
        },
    )
    sleep_original = run_summaries.time.sleep
    run_summaries.time.sleep = lambda _seconds: None
    try:
        summarized = run_summaries.generate_summaries_batch("2026", batch_size=10, max_files=2, dry_run=False)
    finally:
        run_summaries.time.sleep = sleep_original
        restore_attrs(run_summaries, originals)

    ok = (
        summarized == 0
        and calls["fetch_limits"] == [2]
        and len(calls["api_calls"]) == 2
        and len(calls["summary_updates"]) == 0
    )
    print(f"run_summaries_limit={'ok' if ok else 'fail'} details={calls}")
    return "run_summaries_limit", ok


def patch_attrs(module, replacements: dict) -> dict:
    originals = {}
    for name, value in replacements.items():
        originals[name] = getattr(module, name, MISSING)
        setattr(module, name, value)
    return originals


def restore_attrs(module, originals: dict) -> None:
    for name, value in originals.items():
        if value is MISSING:
            delattr(module, name)
        else:
            setattr(module, name, value)


if __name__ == "__main__":
    main()
