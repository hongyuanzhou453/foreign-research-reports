#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only preflight packet for syncing the classified catalogue.

The packet turns the current catalogue audit into an auditable execution plan:
exact command, source/catalogue baselines, guardrails, and post-run validation
commands. It does not create directories, create symlinks, delete files, move
PDFs, or modify rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
CATALOGUE_ROOT = BASE_DIR / "整理后"
DB_PATH = BASE_DIR / "rag_data" / "reports.db"
AUDIT_DIR = OUTPUT_DIR / "catalogue_audit"
AUDIT_READINESS = AUDIT_DIR / "catalogue_audit_readiness.json"
AUDIT_MISSING = AUDIT_DIR / "catalogue_missing_links.csv"
AUDIT_CONFLICTS = AUDIT_DIR / "catalogue_conflicts.csv"
AUDIT_CHECKS = AUDIT_DIR / "catalogue_audit_checks.csv"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "catalogue_sync_preflight"
YEARS = ("2025", "2026")

READINESS_FILENAME = "catalogue_sync_preflight_readiness.json"
COMMANDS_FILENAME = "catalogue_sync_commands.csv"
CHECKLIST_FILENAME = "catalogue_sync_checklist.csv"
PLAN_FILENAME = "catalogue_sync_plan.csv"
INDEX_FILENAME = "catalogue_sync_preflight_index.csv"
REPORT_FILENAME = "catalogue_sync_preflight.md"
HTML_FILENAME = "catalogue_sync_preflight.html"

COMMAND_FIELDS = ["stage", "command", "writes_catalogue", "requires_confirmation", "run_when", "expected_effect"]
CHECKLIST_FIELDS = ["name", "status", "detail", "source"]
PLAN_FIELDS = [
    "sync_id",
    "year",
    "industry_l1",
    "industry_l2",
    "company_name",
    "stock_code",
    "filename",
    "link_status",
    "source_path",
    "final_path",
    "writes_catalogue",
    "requires_confirmation",
    "issue_flags",
]
INDEX_FIELDS = ["file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only catalogue sync preflight packet.")
    parser.add_argument("--dry-run", action="store_true", help="Print packet summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    audit = read_json(AUDIT_READINESS)
    missing_rows = read_csv_rows(AUDIT_MISSING)
    conflict_rows = read_csv_rows(AUDIT_CONFLICTS)
    audit_checks = read_csv_rows(AUDIT_CHECKS)
    pdf_counts = count_pdfs()
    metadata_counts = count_metadata()
    db_snapshot = read_db_snapshot()
    catalogue_snapshot = read_catalogue_snapshot()

    plan_rows = build_plan_rows(missing_rows)
    commands = build_commands()
    checklist = build_checklist(audit, missing_rows, conflict_rows, audit_checks, pdf_counts, metadata_counts, db_snapshot, catalogue_snapshot)
    readiness = build_readiness(output_dir, audit, plan_rows, commands, checklist, pdf_counts, metadata_counts, db_snapshot, catalogue_snapshot)
    index_rows = build_index(plan_rows, commands, checklist)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "catalogue_sync_preflight="
            f"status={readiness['status']} "
            f"ready={readiness['ready']} "
            f"planned_links={readiness['planned_link_rows']} "
            f"conflicts={readiness['conflict_rows']} "
            f"guard_fail={readiness['guard_fail_rows']}"
        )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / COMMANDS_FILENAME, commands, COMMAND_FIELDS)
    write_csv(output_dir / CHECKLIST_FILENAME, checklist, CHECKLIST_FIELDS)
    write_csv(output_dir / PLAN_FILENAME, plan_rows, PLAN_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, commands, checklist, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, commands, checklist, plan_rows)

    print(f"wrote {output_dir}")
    print(
        "catalogue_sync_preflight="
        f"status={readiness['status']} "
        f"ready={readiness['ready']} "
        f"planned_links={readiness['planned_link_rows']} "
        f"conflicts={readiness['conflict_rows']} "
        f"guard_fail={readiness['guard_fail_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def read_json(path: Path) -> dict:
    if not path.exists():
        return {"error": f"missing: {path}"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"error": str(exc)}
    return payload if isinstance(payload, dict) else {"error": f"not an object: {path}"}


def read_csv_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def count_pdfs() -> dict:
    counts = {}
    for year in YEARS:
        root = BASE_DIR / f"{year}年"
        count = 0
        for path in root.rglob("*"):
            if path.name.startswith("._"):
                continue
            if path.is_file() and path.suffix.lower() == ".pdf":
                count += 1
        counts[year] = count
    counts["total"] = sum(counts.values())
    return counts


def count_metadata() -> dict:
    counts = {}
    for year in YEARS:
        path = OUTPUT_DIR / f"{year}_report_meta.jsonl"
        if not path.exists():
            counts[year] = 0
            continue
        with path.open(encoding="utf-8", errors="replace") as handle:
            counts[year] = sum(1 for line in handle if line.strip())
    counts["total"] = sum(counts.values())
    return counts


def read_db_snapshot() -> dict:
    if not DB_PATH.exists():
        return {"exists": False, "path": str(DB_PATH)}
    with sqlite3.connect(f"file:{DB_PATH}?mode=ro&immutable=1", uri=True) as conn:
        records = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    stat = DB_PATH.stat()
    return {
        "exists": True,
        "path": str(DB_PATH),
        "mtime": int(stat.st_mtime),
        "mtime_ns": stat.st_mtime_ns,
        "records": records,
        "chunks": chunks,
        "integrity_check": integrity,
    }


def read_catalogue_snapshot() -> dict:
    symlink_count = 0
    pdf_file_count = 0
    index_count = 0
    if CATALOGUE_ROOT.exists():
        for path in CATALOGUE_ROOT.rglob("*"):
            if path.name.startswith("._"):
                continue
            if path.is_symlink():
                symlink_count += 1
            elif path.is_file() and path.suffix.lower() == ".pdf":
                pdf_file_count += 1
            elif path.name == "_目录索引.txt":
                index_count += 1
    return {
        "root": str(CATALOGUE_ROOT),
        "exists": CATALOGUE_ROOT.exists(),
        "symlink_count": symlink_count,
        "pdf_file_count": pdf_file_count,
        "index_count": index_count,
    }


def build_plan_rows(missing_rows: list[dict]) -> list[dict]:
    rows = []
    for idx, row in enumerate(missing_rows, 1):
        flags = []
        if row.get("source_exists") != "1":
            flags.append("source_missing")
        if row.get("link_status") == "create_conflict":
            flags.append("numbered_target_required")
        if row.get("target_exists") == "1" and row.get("target_is_symlink") != "1":
            flags.append("target_exists_not_symlink")
        rows.append(
            {
                "sync_id": f"CAT-SYNC-{idx:05d}",
                "year": row.get("year", ""),
                "industry_l1": row.get("industry_l1", ""),
                "industry_l2": row.get("industry_l2", ""),
                "company_name": row.get("company_name", ""),
                "stock_code": row.get("stock_code", ""),
                "filename": row.get("filename", ""),
                "link_status": row.get("link_status", ""),
                "source_path": row.get("source_path", ""),
                "final_path": row.get("final_path", ""),
                "writes_catalogue": "yes",
                "requires_confirmation": "yes",
                "issue_flags": " | ".join(flags),
            }
        )
    return rows


def build_commands() -> list[dict]:
    return [
        {
            "stage": "precheck_pwd",
            "command": "pwd",
            "writes_catalogue": "no",
            "requires_confirmation": "no",
            "run_when": "before execution",
            "expected_effect": "Confirm the working directory is /Volumes/NAMEZY/外资研报.",
        },
        {
            "stage": "precheck_dry_run",
            "command": "python3 organize_files.py --year all --dry-run",
            "writes_catalogue": "no",
            "requires_confirmation": "no",
            "run_when": "before execution",
            "expected_effect": "Recompute planned symlink count and conflicts without writing files.",
        },
        {
            "stage": "execute_catalogue_sync",
            "command": "python3 organize_files.py --year all",
            "writes_catalogue": "yes",
            "requires_confirmation": "yes",
            "run_when": "after explicit user confirmation only",
            "expected_effect": "Create missing symlinks and yearly _目录索引.txt files under 整理后/.",
        },
        {
            "stage": "post_audit",
            "command": "python3 build_catalogue_audit.py",
            "writes_catalogue": "no",
            "requires_confirmation": "no",
            "run_when": "after execution",
            "expected_effect": "Refresh catalogue coverage and confirm missing_links drops.",
        },
        {
            "stage": "post_preflight",
            "command": "python3 build_catalogue_sync_preflight.py",
            "writes_catalogue": "no",
            "requires_confirmation": "no",
            "run_when": "after execution",
            "expected_effect": "Refresh this packet against the new catalogue state.",
        },
        {
            "stage": "post_refresh_dashboard",
            "command": "python3 build_next_actions.py && python3 build_artifact_manifest.py && python3 validate_static_views.py && python3 validate_library.py && python3 build_dashboard.py",
            "writes_catalogue": "no",
            "requires_confirmation": "no",
            "run_when": "after execution",
            "expected_effect": "Refresh derived views and health checks.",
        },
        {
            "stage": "post_verify_counts",
            "command": "find 2025年 2026年 -type f -iname '*.pdf' ! -name '._*' | wc -l && wc -l output/2025_report_meta.jsonl output/2026_report_meta.jsonl",
            "writes_catalogue": "no",
            "requires_confirmation": "no",
            "run_when": "after execution",
            "expected_effect": "Confirm raw PDF and metadata counts remain unchanged.",
        },
    ]


def build_checklist(
    audit: dict,
    missing_rows: list[dict],
    conflict_rows: list[dict],
    audit_checks: list[dict],
    pdf_counts: dict,
    metadata_counts: dict,
    db_snapshot: dict,
    catalogue_snapshot: dict,
) -> list[dict]:
    rows = []

    def add(name: str, status: str, detail: str, source: str) -> None:
        rows.append({"name": name, "status": status, "detail": detail, "source": source})

    audit_fail_rows = int(audit.get("fail_rows") or 0)
    source_missing = int(audit.get("source_missing_rows") or 0)
    expected_links = int(audit.get("expected_links") or 0)
    missing_links = int(audit.get("missing_links") or 0)
    conflict_links = int(audit.get("conflict_links") or 0)
    audit_check_fail = sum(1 for row in audit_checks if row.get("status") == "fail")

    add(
        "catalogue_audit_ready",
        "ok" if audit.get("ready") is True and audit_fail_rows == 0 and audit_check_fail == 0 else "fail",
        f"status={audit.get('status', 'missing')} ready={audit.get('ready')} fail_rows={audit_fail_rows} audit_check_fail={audit_check_fail}",
        "catalogue_audit/catalogue_audit_readiness.json",
    )
    add(
        "source_files_exist",
        "ok" if source_missing == 0 else "fail",
        f"source_missing={source_missing}",
        "catalogue_audit/catalogue_missing_links.csv",
    )
    add(
        "pdf_metadata_counts_match",
        "ok" if pdf_counts.get("total") == metadata_counts.get("total") == expected_links else "fail",
        f"pdf={pdf_counts.get('total')} metadata={metadata_counts.get('total')} expected_links={expected_links}",
        "raw PDF and output/*_report_meta.jsonl",
    )
    add(
        "catalogue_root_exists",
        "ok" if catalogue_snapshot.get("exists") else "warn",
        f"root={catalogue_snapshot.get('root')} symlinks={catalogue_snapshot.get('symlink_count')} pdf_files={catalogue_snapshot.get('pdf_file_count')}",
        "整理后/",
    )
    add(
        "catalogue_uses_symlinks",
        "ok" if catalogue_snapshot.get("pdf_file_count") == 0 else "warn",
        f"regular_pdf_files={catalogue_snapshot.get('pdf_file_count')} symlinks={catalogue_snapshot.get('symlink_count')}",
        "整理后/",
    )
    add(
        "planned_links_present",
        "ok" if missing_links == len(missing_rows) and missing_links > 0 else ("warn" if missing_links == 0 else "fail"),
        f"readiness_missing={missing_links} plan_rows={len(missing_rows)}",
        "catalogue_audit/catalogue_missing_links.csv",
    )
    add(
        "conflicts_are_numbered_not_blocking",
        "warn" if conflict_links else "ok",
        f"conflicts={conflict_links} conflict_rows={len(conflict_rows)}",
        "catalogue_audit/catalogue_conflicts.csv",
    )
    add(
        "execute_command_requires_confirmation",
        "warn",
        "execute command writes 整理后/ and is intentionally gated by explicit user confirmation",
        "catalogue_sync_commands.csv",
    )
    add(
        "organize_script_non_destructive_default",
        "ok",
        "create_symlink() uses overwrite=False; existing different targets are numbered rather than removed",
        "organize_files.py",
    )
    add(
        "db_readonly_baseline",
        "ok" if db_snapshot.get("exists") and db_snapshot.get("integrity_check") == "ok" else "fail",
        f"mtime={db_snapshot.get('mtime')} records={db_snapshot.get('records')} integrity={db_snapshot.get('integrity_check')}",
        "rag_data/reports.db",
    )
    add(
        "raw_pdf_immutable",
        "ok",
        "preflight and execution create symlinks only; raw 2025年/ and 2026年/ are no-write targets",
        "AGENTS.md",
    )
    return rows


def build_readiness(
    output_dir: Path,
    audit: dict,
    plan_rows: list[dict],
    commands: list[dict],
    checklist: list[dict],
    pdf_counts: dict,
    metadata_counts: dict,
    db_snapshot: dict,
    catalogue_snapshot: dict,
) -> dict:
    statuses = Counter(row["status"] for row in checklist)
    planned_links = len(plan_rows)
    relative_output_dir = relative_to_output(output_dir)
    has_gap = planned_links > 0
    ready = statuses.get("fail", 0) == 0 and has_gap
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ready_for_explicit_catalogue_confirmation" if ready else ("no_catalogue_gap" if not has_gap else "blocked"),
        "ready": ready,
        "requires_explicit_confirmation": True,
        "applied": False,
        "default_command": "python3 organize_files.py --year all",
        "dry_run_command": "python3 organize_files.py --year all --dry-run",
        "planned_link_rows": planned_links,
        "conflict_rows": int(audit.get("conflict_links") or 0),
        "source_missing_rows": int(audit.get("source_missing_rows") or 0),
        "expected_links": int(audit.get("expected_links") or 0),
        "existing_correct_links": int(audit.get("existing_correct_links") or 0),
        "guard_ok_rows": statuses.get("ok", 0),
        "guard_warn_rows": statuses.get("warn", 0),
        "guard_fail_rows": statuses.get("fail", 0),
        "check_rows": len(checklist),
        "command_rows": len(commands),
        "pdf_counts": pdf_counts,
        "metadata_counts": metadata_counts,
        "db_mtime_baseline": db_snapshot.get("mtime"),
        "db_records": db_snapshot.get("records"),
        "catalogue_root": str(CATALOGUE_ROOT),
        "catalogue_symlink_count": catalogue_snapshot.get("symlink_count"),
        "catalogue_regular_pdf_count": catalogue_snapshot.get("pdf_file_count"),
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "commands_file": f"{relative_output_dir}/{COMMANDS_FILENAME}",
        "checklist_file": f"{relative_output_dir}/{CHECKLIST_FILENAME}",
        "plan_file": f"{relative_output_dir}/{PLAN_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "audit_readiness_file": "catalogue_audit/catalogue_audit_readiness.json",
        "audit_html_file": clean(audit.get("html_file")),
        "confirmation_prompt": "确认执行目录补齐：运行 python3 organize_files.py --year all，允许写入 整理后/ 创建 symlink 和目录索引。",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
        "writes_target": "整理后/",
    }


def build_index(plan_rows: list[dict], commands: list[dict], checklist: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable catalogue sync preflight status."},
        {"file": COMMANDS_FILENAME, "rows": len(commands), "description": "Precheck, execution, and post-run commands."},
        {"file": CHECKLIST_FILENAME, "rows": len(checklist), "description": "Guardrails for creating catalogue symlinks."},
        {"file": PLAN_FILENAME, "rows": len(plan_rows), "description": "Planned missing symlinks from current catalogue audit."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable catalogue sync preflight report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static browser view for the execution packet."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for catalogue sync preflight artifacts."})
    return rows


def write_report(path: Path, readiness: dict, commands: list[dict], checklist: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# Catalogue Sync Preflight",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- ready: {readiness['ready']}",
        f"- planned_link_rows: {readiness['planned_link_rows']:,}",
        f"- conflict_rows: {readiness['conflict_rows']:,}",
        f"- guard_fail_rows: {readiness['guard_fail_rows']:,}",
        f"- dry_run_command: `{readiness['dry_run_command']}`",
        f"- execution_command: `{readiness['default_command']}`",
        "",
        "## Commands",
        "",
        "| Stage | Command | Writes catalogue | Confirmation | Expected effect |",
        "|---|---|---|---|---|",
    ]
    for row in commands:
        lines.append(
            f"| `{row['stage']}` | `{row['command']}` | `{row['writes_catalogue']}` | "
            f"`{row['requires_confirmation']}` | {row['expected_effect']} |"
        )
    lines.extend(["", "## Checklist", "", "| Check | Status | Detail | Source |", "|---|---|---|---|"])
    for row in checklist:
        lines.append(f"| `{row['name']}` | `{row['status']}` | {row['detail']} | {row['source']} |")
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, commands: list[dict], checklist: list[dict], plan_rows: list[dict]) -> None:
    payload_json = json.dumps(
        {"readiness": readiness, "commands": commands, "checklist": checklist, "planRows": plan_rows[:1000]},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Catalogue Sync Preflight</title>
  <style>
    :root { color-scheme: light; --bg:#f7f8f5; --panel:#fff; --border:#d7ded5; --text:#182131; --muted:#5f6d83; --accent:#12685f; --warn:#a15c00; --danger:#a02535; --line:#1f2937; }
    * { box-sizing:border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; line-height:1.45; letter-spacing:0; }
    header { padding:20px 22px 15px; border-bottom:2px solid var(--line); background:#fbfcfa; }
    h1 { margin:0; font-size:24px; line-height:1.15; }
    h2 { margin:0; font-size:15px; }
    main { padding:16px 22px 24px; }
    a { color:#0f5d55; font-weight:800; text-decoration:none; }
    .meta { color:var(--muted); font-size:13px; margin-top:6px; }
    .stats { display:grid; grid-template-columns:repeat(5,minmax(140px,1fr)); gap:10px; margin-bottom:12px; }
    .stat,.panel { background:var(--panel); border:1px solid var(--border); border-radius:8px; }
    .stat { min-height:78px; padding:12px; }
    .stat span { display:block; color:var(--muted); font-size:12px; font-weight:800; }
    .stat strong { display:block; margin-top:6px; font-size:24px; line-height:1; font-variant-numeric:tabular-nums; }
    .links { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:12px; }
    .link-button { min-height:34px; border:1px solid var(--border); border-radius:7px; background:#fff; color:#0f5d55; padding:7px 10px; font-weight:800; }
    .panel { margin-bottom:12px; overflow:hidden; }
    .panel-head { padding:12px; border-bottom:1px solid var(--border); background:#fbfcfa; display:flex; justify-content:space-between; gap:8px; align-items:center; }
    .table-wrap { overflow:auto; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    .wide { min-width:1100px; }
    th,td { padding:8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }
    th { color:var(--muted); background:#fbfcfa; position:sticky; top:0; z-index:1; }
    code { font-family:"SFMono-Regular",Consolas,monospace; font-size:12px; overflow-wrap:anywhere; }
    .badge { display:inline-flex; border:1px solid var(--border); border-radius:999px; padding:2px 8px; font-size:12px; font-weight:850; white-space:nowrap; }
    .ok { color:var(--accent); background:#eef8f3; border-color:#b9d7c8; }
    .warn { color:var(--warn); background:#fff8ed; border-color:#edc993; }
    .fail { color:var(--danger); background:#fff0f2; border-color:#efbbc1; }
    @media (max-width:900px) { main { padding:12px; } header { padding:16px 12px; } .stats { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <header>
    <h1>Catalogue Sync Preflight</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <section class="stats" id="stats"></section>
    <section class="links" id="links"></section>
    <section class="panel">
      <div class="panel-head"><h2>Commands</h2><span class="meta">confirmation-gated</span></div>
      <div class="table-wrap"><table id="commands" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Checklist</h2><span class="meta">guardrails</span></div>
      <div class="table-wrap"><table id="checklist" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Planned Links Preview</h2><span class="meta" id="planScope"></span></div>
      <div class="table-wrap"><table id="plan" class="wide"></table></div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const badgeClass = (value) => value === "ok" || value === "no" ? "ok" : (value === "fail" || value === "yes" ? "fail" : "warn");
    const link = (path, label) => path ? `<a class="link-button" href="${esc(path)}" target="_blank" rel="noreferrer">${esc(label)}</a>` : "";
    document.getElementById("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    document.getElementById("stats").innerHTML = [
      ["Ready", r.ready ? "yes" : "no"],
      ["Planned links", r.planned_link_rows],
      ["Conflicts", r.conflict_rows],
      ["Guard fail", r.guard_fail_rows],
      ["DB mtime", r.db_mtime_baseline],
    ].map(([label,value]) => `<div class="stat"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join("");
    document.getElementById("links").innerHTML = [
      link(r.audit_html_file, "Catalogue Audit"),
      link(r.report_file, "Report"),
      link(r.commands_file, "Commands CSV"),
      link(r.checklist_file, "Checklist CSV"),
      link(r.plan_file, "Plan CSV"),
      link(r.readiness_file, "Readiness JSON"),
    ].join("");
    document.getElementById("commands").innerHTML = `<thead><tr><th>Stage</th><th>Command</th><th>Writes</th><th>Confirm</th><th>Effect</th></tr></thead><tbody>${(DATA.commands || []).map((row) => `<tr><td>${esc(row.stage)}</td><td><code>${esc(row.command)}</code></td><td><span class="badge ${badgeClass(row.writes_catalogue)}">${esc(row.writes_catalogue)}</span></td><td><span class="badge ${badgeClass(row.requires_confirmation)}">${esc(row.requires_confirmation)}</span></td><td>${esc(row.expected_effect)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("checklist").innerHTML = `<thead><tr><th>Check</th><th>Status</th><th>Detail</th><th>Source</th></tr></thead><tbody>${(DATA.checklist || []).map((row) => `<tr><td>${esc(row.name)}</td><td><span class="badge ${badgeClass(row.status)}">${esc(row.status)}</span></td><td>${esc(row.detail)}</td><td>${esc(row.source)}</td></tr>`).join("")}</tbody>`;
    const planRows = DATA.planRows || [];
    document.getElementById("planScope").textContent = `${fmt(planRows.length)} preview rows`;
    document.getElementById("plan").innerHTML = `<thead><tr><th>ID</th><th>Status</th><th>Industry</th><th>Company</th><th>Filename</th><th>Final path</th></tr></thead><tbody>${planRows.map((row) => `<tr><td>${esc(row.sync_id)}</td><td>${esc(row.link_status)}</td><td>${esc(row.industry_l1)}<div class="meta">${esc(row.industry_l2)}</div></td><td>${esc(row.company_name)}<div class="meta">${esc(row.stock_code)}</div></td><td>${esc(row.filename)}</td><td><code>${esc(row.final_path)}</code></td></tr>`).join("")}</tbody>`;
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def relative_to_output(path: Path) -> str:
    try:
        return path.relative_to(OUTPUT_DIR).as_posix()
    except ValueError:
        return str(path)


def clean(value) -> str:
    return "" if value is None else str(value).strip()


def to_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
