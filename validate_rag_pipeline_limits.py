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
        validate_step2_zero_success_cli_failure(),
        validate_step2_unbounded_zero_success_stops(),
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
        outcome = pipeline.step2_extract_text("2026", batch_size=100, max_files=3)
    finally:
        restore_attrs(pipeline, originals)

    ok = (
        outcome == pipeline.Step2Outcome(attempted=3, processed=3, failed=0, total_chunks=3)
        and calls["fetch_limits"] == [3]
        and len(calls["process_ids"]) == 3
        and len(calls["text_updates"]) == 3
        and len(calls["chunk_inserts"]) == 3
    )
    print(f"step2_extract_text_limit={'ok' if ok else 'fail'} details={calls}")
    return "step2_extract_text_limit", ok


def validate_step2_zero_success_cli_failure() -> tuple[str, bool]:
    calls = {"fetch_limits": [], "process_ids": [], "stats": 0, "step3": 0}

    def fake_get_unprocessed_reports(year: str, limit: int) -> list[dict]:
        calls["fetch_limits"].append(limit)
        return [
            {"id": idx, "filepath": f"/tmp/empty-{idx}.pdf", "filename": f"empty-{idx}.pdf"}
            for idx in range(limit)
        ]

    def fake_process_pdf(filepath: str, chunk_size: int, overlap: int):
        calls["process_ids"].append(filepath)
        return "", [], False

    def fake_show_stats() -> None:
        calls["stats"] += 1

    def fake_step3(*_args, **_kwargs) -> None:
        calls["step3"] += 1

    originals = patch_attrs(
        pipeline,
        {
            "init_db": lambda: None,
            "step1_import_meta": lambda *_args, **_kwargs: 0,
            "show_stats": fake_show_stats,
            "step3_generate_summaries": fake_step3,
            "get_unprocessed_reports": fake_get_unprocessed_reports,
            "process_pdf": fake_process_pdf,
        },
    )
    argv_original = sys.argv
    makedirs_original = pipeline.os.makedirs
    pipeline.os.makedirs = lambda *_args, **_kwargs: None
    sys.argv = ["rag_system/pipeline.py", "--year", "2026", "--step", "0", "--max-files", "2"]
    exit_code = 0
    try:
        try:
            pipeline.main()
        except SystemExit as exc:
            exit_code = exc.code
    finally:
        sys.argv = argv_original
        pipeline.os.makedirs = makedirs_original
        restore_attrs(pipeline, originals)

    ok = (
        exit_code == 1
        and calls["fetch_limits"] == [2]
        and len(calls["process_ids"]) == 2
        and calls["stats"] == 1
        and calls["step3"] == 0
    )
    print(f"step2_zero_success_cli_failure={'ok' if ok else 'fail'} exit_code={exit_code} details={calls}")
    return "step2_zero_success_cli_failure", ok


def validate_step2_unbounded_zero_success_stops() -> tuple[str, bool]:
    calls = {"fetches": 0, "processes": 0}

    def fake_get_unprocessed_reports(year: str, limit: int) -> list[dict]:
        calls["fetches"] += 1
        return [
            {"id": idx, "filepath": f"/tmp/stalled-{idx}.pdf", "filename": f"stalled-{idx}.pdf"}
            for idx in range(2)
        ]

    def fake_process_pdf(filepath: str, chunk_size: int, overlap: int):
        calls["processes"] += 1
        return "", [], False

    originals = patch_attrs(
        pipeline,
        {
            "get_unprocessed_reports": fake_get_unprocessed_reports,
            "process_pdf": fake_process_pdf,
        },
    )
    try:
        outcome = pipeline.step2_extract_text("2026", batch_size=2, max_files=0)
    finally:
        restore_attrs(pipeline, originals)

    ok = (
        calls == {"fetches": 1, "processes": 2}
        and outcome.stalled_batch is True
        and outcome.zero_success_failure is True
        and outcome.attempted == 2
        and outcome.processed == 0
    )
    print(f"step2_unbounded_zero_success_stops={'ok' if ok else 'fail'} details={calls} outcome={outcome}")
    return "step2_unbounded_zero_success_stops", ok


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
