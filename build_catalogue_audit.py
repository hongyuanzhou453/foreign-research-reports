#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only audit for the generated classified catalogue.

The audit mirrors organize_files.py target-path logic, compares expected
catalogue symlinks with the current catalogue root, and writes plan/health
artifacts under output/catalogue_audit/. It does not create directories, create
symlinks, move PDFs, delete AppleDouble files, or modify rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

from organize_files import get_company_dir_name, sanitize_dirname


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_CATALOGUE_ROOT = BASE_DIR / "整理后"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "catalogue_audit"
YEARS = ("2025", "2026")

READINESS_FILENAME = "catalogue_audit_readiness.json"
EXPECTED_FILENAME = "catalogue_expected_links.csv"
MISSING_FILENAME = "catalogue_missing_links.csv"
CONFLICTS_FILENAME = "catalogue_conflicts.csv"
SUMMARY_FILENAME = "catalogue_summary_by_year_industry.csv"
CHECKS_FILENAME = "catalogue_audit_checks.csv"
INDEX_FILENAME = "catalogue_audit_index.csv"
REPORT_FILENAME = "catalogue_audit.md"
HTML_FILENAME = "catalogue_audit.html"

EXPECTED_FIELDS = [
    "year",
    "industry_l1",
    "industry_l2",
    "company_name",
    "stock_code",
    "filename",
    "source_path",
    "target_path",
    "final_path",
    "link_status",
    "source_exists",
    "target_exists",
    "target_is_symlink",
    "target_link_target",
]
CHECK_FIELDS = ["name", "status", "detail", "source"]
INDEX_FIELDS = ["file", "rows", "description"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only classified catalogue audit.")
    parser.add_argument("--dry-run", action="store_true", help="Print audit summary without writing files.")
    parser.add_argument("--catalogue-root", type=Path, default=DEFAULT_CATALOGUE_ROOT, help="Catalogue root to audit.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    catalogue_root = resolve_workspace_path(args.catalogue_root)
    output_dir = resolve_workspace_path(args.output_dir)
    reports = load_reports()
    rows = build_expected_rows(reports, catalogue_root)
    missing_rows = [row for row in rows if row["link_status"] in {"create", "create_conflict"}]
    conflict_rows = [row for row in rows if row["link_status"] == "create_conflict"]
    summary_rows = build_summary_rows(rows)
    checks = build_checks(catalogue_root, reports, rows, missing_rows, conflict_rows)
    readiness = build_readiness(output_dir, catalogue_root, reports, rows, missing_rows, conflict_rows, checks)
    index_rows = build_index(rows, missing_rows, conflict_rows, summary_rows, checks)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "catalogue_audit="
            f"status={readiness['status']} "
            f"expected={readiness['expected_links']} "
            f"existing={readiness['existing_correct_links']} "
            f"missing={readiness['missing_links']} "
            f"conflicts={readiness['conflict_links']} "
            f"source_missing={readiness['source_missing_rows']}"
        )
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / EXPECTED_FILENAME, rows, EXPECTED_FIELDS)
    write_csv(output_dir / MISSING_FILENAME, missing_rows, EXPECTED_FIELDS)
    write_csv(output_dir / CONFLICTS_FILENAME, conflict_rows, EXPECTED_FIELDS)
    write_csv(output_dir / SUMMARY_FILENAME, summary_rows, summary_fields())
    write_csv(output_dir / CHECKS_FILENAME, checks, CHECK_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, checks, summary_rows, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, missing_rows, conflict_rows, summary_rows, checks)

    print(f"wrote {output_dir}")
    print(
        "catalogue_audit="
        f"status={readiness['status']} "
        f"expected={readiness['expected_links']} "
        f"existing={readiness['existing_correct_links']} "
        f"missing={readiness['missing_links']} "
        f"conflicts={readiness['conflict_links']} "
        f"source_missing={readiness['source_missing_rows']}"
    )


def load_reports() -> list[dict]:
    reports = []
    for year in YEARS:
        path = OUTPUT_DIR / f"{year}_report_meta.jsonl"
        if not path.exists():
            continue
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                row = json.loads(line)
                row["year"] = year
                filename = str(row.get("filename", ""))
                if filename.startswith("._"):
                    continue
                reports.append(row)
    return reports


def build_expected_rows(reports: list[dict], catalogue_root: Path) -> list[dict]:
    rows = []
    reserved: set[str] = set()
    for report in reports:
        source_path = Path(str(report.get("filepath", "")))
        target_path = target_for_report(report, catalogue_root)
        link_status, final_path = plan_link(source_path, target_path, reserved)
        if link_status in {"create", "create_conflict"}:
            reserved.add(str(final_path))
        rows.append(
            {
                "year": report.get("year", ""),
                "industry_l1": report.get("industry_l1", "") or "其他",
                "industry_l2": report.get("industry_l2", ""),
                "company_name": report.get("company_name", ""),
                "stock_code": report.get("stock_code", ""),
                "filename": report.get("filename", ""),
                "source_path": str(source_path),
                "target_path": str(target_path),
                "final_path": str(final_path),
                "link_status": link_status,
                "source_exists": "1" if source_path.exists() else "0",
                "target_exists": "1" if os.path.lexists(target_path) else "0",
                "target_is_symlink": "1" if target_path.is_symlink() else "0",
                "target_link_target": os.readlink(target_path) if target_path.is_symlink() else "",
            }
        )
    return rows


def target_for_report(report: dict, catalogue_root: Path) -> Path:
    year = str(report.get("year", ""))
    filename = str(report.get("filename", ""))
    l1 = report.get("industry_l1") or "其他"
    l2 = report.get("industry_l2") or ""
    company_name = report.get("company_name") or ""
    stock_code = report.get("stock_code") or ""
    year_dir = catalogue_root / f"{year}年"

    if l1 == "其他":
        target_dir = year_dir / "未分类"
    elif not l2:
        target_dir = year_dir / sanitize_dirname(l1) / "综合"
    elif company_name:
        target_dir = year_dir / sanitize_dirname(l1) / sanitize_dirname(l2) / get_company_dir_name(company_name, stock_code)
    else:
        target_dir = year_dir / sanitize_dirname(l1) / sanitize_dirname(l2) / "[行业总览]"
    return target_dir / filename


def plan_link(source_path: Path, target_path: Path, reserved: set[str]) -> tuple[str, Path]:
    if not source_path.exists():
        return "source_missing", target_path
    if not path_exists_or_reserved(target_path, reserved):
        return "create", target_path
    if target_path.is_symlink() and os.readlink(target_path) == str(source_path):
        return "exists_same", target_path

    base = target_path.with_suffix("")
    suffix = target_path.suffix
    counter = 2
    final_path = Path(f"{base}_{counter}{suffix}")
    while path_exists_or_reserved(final_path, reserved):
        if final_path.is_symlink() and os.readlink(final_path) == str(source_path):
            return "exists_same", final_path
        counter += 1
        final_path = Path(f"{base}_{counter}{suffix}")
    return "create_conflict", final_path


def path_exists_or_reserved(path: Path, reserved: set[str]) -> bool:
    return os.path.lexists(path) or str(path) in reserved


def build_summary_rows(rows: list[dict]) -> list[dict]:
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        grouped.setdefault((row["year"], row["industry_l1"]), []).append(row)
    summary = []
    for (year, industry), items in sorted(grouped.items()):
        statuses = Counter(row["link_status"] for row in items)
        summary.append(
            {
                "year": year,
                "industry_l1": industry,
                "expected_links": len(items),
                "existing_correct_links": statuses.get("exists_same", 0),
                "missing_links": statuses.get("create", 0) + statuses.get("create_conflict", 0),
                "conflict_links": statuses.get("create_conflict", 0),
                "source_missing_rows": statuses.get("source_missing", 0),
            }
        )
    return summary


def build_checks(
    catalogue_root: Path,
    reports: list[dict],
    rows: list[dict],
    missing_rows: list[dict],
    conflict_rows: list[dict],
) -> list[dict]:
    checks = []

    def add(name: str, status: str, detail: str, source: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail, "source": source})

    source_missing = sum(row["link_status"] == "source_missing" for row in rows)
    existing_correct = sum(row["link_status"] == "exists_same" for row in rows)
    add("catalogue_root_exists", "ok" if catalogue_root.exists() else "warn", str(catalogue_root), "整理后/")
    add("metadata_rows_present", "ok" if len(reports) == 26069 else "warn", f"rows={len(reports)} expected=26069", "output/*_report_meta.jsonl")
    add("source_files_exist", "ok" if source_missing == 0 else "fail", f"source_missing={source_missing}", "metadata filepath")
    add("catalogue_links_complete", "ok" if not missing_rows else "warn", f"existing={existing_correct} missing={len(missing_rows)}", "整理后/")
    add("catalogue_link_conflicts", "ok" if not conflict_rows else "warn", f"conflicts={len(conflict_rows)}", "整理后/")
    add("raw_pdf_immutable", "ok", "audit is read-only and writes only output/catalogue_audit/", "build_catalogue_audit.py")
    return checks


def build_readiness(
    output_dir: Path,
    catalogue_root: Path,
    reports: list[dict],
    rows: list[dict],
    missing_rows: list[dict],
    conflict_rows: list[dict],
    checks: list[dict],
) -> dict:
    statuses = Counter(row["status"] for row in checks)
    link_statuses = Counter(row["link_status"] for row in rows)
    relative_output_dir = relative_to_output(output_dir)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "in_sync" if not missing_rows and not conflict_rows and statuses.get("fail", 0) == 0 else "catalogue_gap",
        "ready": statuses.get("fail", 0) == 0,
        "catalogue_root": str(catalogue_root),
        "expected_links": len(rows),
        "metadata_rows": len(reports),
        "existing_correct_links": link_statuses.get("exists_same", 0),
        "missing_links": len(missing_rows),
        "conflict_links": len(conflict_rows),
        "source_missing_rows": link_statuses.get("source_missing", 0),
        "check_rows": len(checks),
        "ok_rows": statuses.get("ok", 0),
        "warn_rows": statuses.get("warn", 0),
        "fail_rows": statuses.get("fail", 0),
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "expected_file": f"{relative_output_dir}/{EXPECTED_FILENAME}",
        "missing_file": f"{relative_output_dir}/{MISSING_FILENAME}",
        "conflicts_file": f"{relative_output_dir}/{CONFLICTS_FILENAME}",
        "summary_file": f"{relative_output_dir}/{SUMMARY_FILENAME}",
        "checks_file": f"{relative_output_dir}/{CHECKS_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "整理后/",
            "整理后_修订版/",
            "rag_data/reports.db",
        ],
    }


def build_index(
    rows: list[dict],
    missing_rows: list[dict],
    conflict_rows: list[dict],
    summary_rows: list[dict],
    checks: list[dict],
) -> list[dict]:
    index_rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable catalogue audit status."},
        {"file": EXPECTED_FILENAME, "rows": len(rows), "description": "Expected target symlink for every metadata record."},
        {"file": MISSING_FILENAME, "rows": len(missing_rows), "description": "Expected links not currently present in the catalogue."},
        {"file": CONFLICTS_FILENAME, "rows": len(conflict_rows), "description": "Expected links that would need a numbered target path."},
        {"file": SUMMARY_FILENAME, "rows": len(summary_rows), "description": "Catalogue coverage by year and industry."},
        {"file": CHECKS_FILENAME, "rows": len(checks), "description": "Catalogue audit checks."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable catalogue audit report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static browser workbench for missing and conflicting catalogue links."},
    ]
    index_rows.append({"file": INDEX_FILENAME, "rows": len(index_rows) + 1, "description": "Index for catalogue audit artifacts."})
    return index_rows


def write_report(path: Path, readiness: dict, checks: list[dict], summary_rows: list[dict], index_rows: list[dict]) -> None:
    lines = [
        "# Catalogue Audit",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- expected_links: {readiness['expected_links']:,}",
        f"- existing_correct_links: {readiness['existing_correct_links']:,}",
        f"- missing_links: {readiness['missing_links']:,}",
        f"- conflict_links: {readiness['conflict_links']:,}",
        f"- source_missing_rows: {readiness['source_missing_rows']:,}",
        "",
        "## Checks",
        "",
        "| Check | Status | Detail | Source |",
        "|---|---|---|---|",
    ]
    for row in checks:
        lines.append(f"| `{row['name']}` | `{row['status']}` | {row['detail']} | {row['source']} |")
    lines.extend(["", "## Summary By Year / Industry", "", "| Year | Industry | Expected | Existing | Missing | Conflicts | Source missing |", "|---|---|---:|---:|---:|---:|---:|"])
    for row in summary_rows:
        lines.append(
            f"| {row['year']} | {row['industry_l1']} | {to_int(row['expected_links']):,} | "
            f"{to_int(row['existing_correct_links']):,} | {to_int(row['missing_links']):,} | "
            f"{to_int(row['conflict_links']):,} | {to_int(row['source_missing_rows']):,} |"
        )
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(
    path: Path,
    readiness: dict,
    missing_rows: list[dict],
    conflict_rows: list[dict],
    summary_rows: list[dict],
    checks: list[dict],
) -> None:
    payload = {
        "readiness": readiness,
        "missingRows": missing_rows,
        "conflictRows": conflict_rows,
        "summaryRows": summary_rows,
        "checks": checks,
    }
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Catalogue Audit</title>
  <style>
    :root { color-scheme: light; --bg:#f5f6f3; --panel:#fff; --line:#1f2937; --border:#d8ded7; --text:#20252b; --muted:#66717f; --faint:#8a94a1; --accent:#0f766e; --blue:#2563eb; --warn:#a16207; --danger:#be123c; }
    * { box-sizing:border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; line-height:1.45; letter-spacing:0; }
    header { padding:20px 22px 14px; border-bottom:2px solid var(--line); background:#fbfcfa; }
    h1 { margin:0; font-size:24px; line-height:1.15; }
    h2 { margin:0; font-size:15px; }
    main { padding:16px 22px 24px; }
    a { color:#0f5d55; font-weight:800; text-decoration:none; }
    button,input,select { font:inherit; }
    .meta { color:var(--muted); font-size:13px; margin-top:6px; }
    .stats { display:grid; grid-template-columns:repeat(6,minmax(130px,1fr)); gap:10px; margin-bottom:12px; }
    .stat,.panel { background:var(--panel); border:1px solid var(--border); border-radius:8px; }
    .stat { min-height:78px; padding:12px; }
    .stat span { display:block; color:var(--muted); font-size:12px; font-weight:800; }
    .stat strong { display:block; margin-top:6px; font-size:26px; line-height:1; font-variant-numeric:tabular-nums; }
    .toolbar { display:grid; grid-template-columns:1.4fr repeat(3,minmax(140px,.7fr)); gap:8px; margin-bottom:12px; }
    .control { min-height:36px; width:100%; border:1px solid var(--border); border-radius:7px; background:#fff; color:var(--text); padding:8px 10px; outline:none; }
    .control:focus { border-color:var(--accent); box-shadow:0 0 0 3px rgba(15,118,110,.12); }
    .links { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:12px; }
    .link-button,button { min-height:34px; border:1px solid var(--border); border-radius:7px; background:#fff; color:#0f5d55; padding:7px 10px; font-weight:800; cursor:pointer; }
    .link-button:hover,button:hover { border-color:var(--accent); }
    .panel { margin-bottom:12px; overflow:hidden; }
    .panel-head { padding:12px; border-bottom:1px solid var(--border); background:#fbfcfa; display:flex; justify-content:space-between; gap:10px; align-items:center; }
    .panel-body { padding:12px; }
    .grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; align-items:start; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    .wide { min-width:1180px; }
    th,td { padding:8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }
    th { color:var(--muted); background:#fbfcfa; position:sticky; top:0; z-index:1; }
    .table-wrap { overflow:auto; }
    code { font-family:"SFMono-Regular",Consolas,monospace; font-size:12px; overflow-wrap:anywhere; }
    .badge { display:inline-flex; border:1px solid var(--border); border-radius:999px; padding:2px 8px; font-size:12px; font-weight:850; white-space:nowrap; }
    .ok { color:var(--accent); background:#eef8f3; border-color:#b9d7c8; }
    .warn { color:var(--warn); background:#fff8ed; border-color:#edc993; }
    .fail { color:var(--danger); background:#fff0f2; border-color:#efbbc1; }
    .pager { display:flex; justify-content:space-between; align-items:center; gap:10px; padding:12px; border-top:1px solid var(--border); background:#fbfcfa; }
    .pager-buttons { display:flex; gap:8px; }
    .muted { color:var(--muted); }
    @media (max-width:980px) { main { padding:12px; } header { padding:16px 12px 12px; } .stats,.toolbar,.grid { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <header>
    <h1>Catalogue Audit</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <section class="stats" id="stats"></section>
    <section class="links" id="links"></section>
    <section class="panel">
      <div class="panel-head"><h2>Missing / Conflict Links</h2><span class="meta" id="resultScope"></span></div>
      <div class="panel-body">
        <div class="toolbar">
          <input id="search" class="control" type="search" placeholder="Search filename, company, ticker, target" />
          <select id="yearFilter" class="control"></select>
          <select id="industryFilter" class="control"></select>
          <select id="statusFilter" class="control"></select>
        </div>
        <div class="table-wrap"><table class="wide" id="rows"></table></div>
      </div>
      <div class="pager">
        <div class="meta" id="pageInfo"></div>
        <div class="pager-buttons"><button id="prev">Prev</button><button id="next">Next</button></div>
      </div>
    </section>
    <section class="grid">
      <div class="panel">
        <div class="panel-head"><h2>Summary</h2><span class="meta" id="summaryScope"></span></div>
        <div class="table-wrap"><table id="summary"></table></div>
      </div>
      <div class="panel">
        <div class="panel-head"><h2>Checks</h2><span class="meta">guardrails</span></div>
        <div class="table-wrap"><table id="checks"></table></div>
      </div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const rowsAll = DATA.missingRows || [];
    const summaryRows = DATA.summaryRows || [];
    const checks = DATA.checks || [];
    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const badgeClass = (status) => status === "ok" || status === "in_sync" || status === "exists_same" ? "ok" : (status === "fail" || status === "source_missing" ? "fail" : "warn");
    const link = (path, label) => path ? `<a class="link-button" href="${esc(path)}" target="_blank" rel="noreferrer">${esc(label)}</a>` : "";
    let page = 1;
    const pageSize = 100;
    $("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    $("stats").innerHTML = [
      ["Expected", r.expected_links],
      ["Linked", r.existing_correct_links],
      ["Missing", r.missing_links],
      ["Conflicts", r.conflict_links],
      ["Source Missing", r.source_missing_rows],
      ["Fail", r.fail_rows],
    ].map(([label,value]) => `<div class="stat"><span>${esc(label)}</span><strong>${fmt(value)}</strong></div>`).join("");
    $("links").innerHTML = [
      link(r.report_file, "Report"),
      link(r.missing_file, "Missing CSV"),
      link(r.conflicts_file, "Conflicts CSV"),
      link(r.summary_file, "Summary CSV"),
      link(r.checks_file, "Checks CSV"),
      link(r.readiness_file, "Readiness JSON"),
    ].join("");
    function options(values, allLabel) {
      return [`<option value="">${esc(allLabel)}</option>`, ...values.map((value) => `<option value="${esc(value)}">${esc(value)}</option>`)].join("");
    }
    function setupFilters() {
      const years = [...new Set(rowsAll.map((row) => row.year).filter(Boolean))].sort();
      const industries = [...new Set(rowsAll.map((row) => row.industry_l1).filter(Boolean))].sort();
      const statuses = [...new Set(rowsAll.map((row) => row.link_status).filter(Boolean))].sort();
      $("yearFilter").innerHTML = options(years, "All years");
      $("industryFilter").innerHTML = options(industries, "All industries");
      $("statusFilter").innerHTML = options(statuses, "All statuses");
      for (const id of ["search","yearFilter","industryFilter","statusFilter"]) {
        $(id).addEventListener("input", () => { page = 1; renderRows(); });
      }
      $("prev").addEventListener("click", () => { if (page > 1) { page -= 1; renderRows(); } });
      $("next").addEventListener("click", () => { page += 1; renderRows(); });
    }
    function filteredRows() {
      const q = $("search").value.trim().toLowerCase();
      const year = $("yearFilter").value;
      const industry = $("industryFilter").value;
      const status = $("statusFilter").value;
      return rowsAll.filter((row) => {
        if (year && row.year !== year) return false;
        if (industry && row.industry_l1 !== industry) return false;
        if (status && row.link_status !== status) return false;
        if (!q) return true;
        const hay = [row.filename,row.company_name,row.stock_code,row.industry_l2,row.target_path,row.final_path].join(" ").toLowerCase();
        return hay.includes(q);
      });
    }
    function renderRows() {
      const rows = filteredRows();
      const maxPage = Math.max(1, Math.ceil(rows.length / pageSize));
      page = Math.min(page, maxPage);
      const start = (page - 1) * pageSize;
      const visible = rows.slice(start, start + pageSize);
      $("resultScope").textContent = `${fmt(rows.length)} rows`;
      $("pageInfo").textContent = `${fmt(start + 1)}-${fmt(Math.min(start + visible.length, rows.length))} / ${fmt(rows.length)} · page ${fmt(page)} / ${fmt(maxPage)}`;
      $("prev").disabled = page <= 1;
      $("next").disabled = page >= maxPage;
      $("rows").innerHTML = `<thead><tr><th>Year</th><th>Status</th><th>Industry</th><th>Company</th><th>Filename</th><th>Final target</th></tr></thead><tbody>${visible.map((row) => `
        <tr>
          <td>${esc(row.year)}</td>
          <td><span class="badge ${badgeClass(row.link_status)}">${esc(row.link_status)}</span></td>
          <td>${esc(row.industry_l1)}<div class="muted">${esc(row.industry_l2)}</div></td>
          <td>${esc(row.company_name || "[行业总览]")}<div class="muted">${esc(row.stock_code)}</div></td>
          <td>${esc(row.filename)}<div class="muted">${esc(row.source_path)}</div></td>
          <td><code>${esc(row.final_path)}</code></td>
        </tr>`).join("")}</tbody>`;
    }
    function renderSummary() {
      $("summaryScope").textContent = `${fmt(summaryRows.length)} rows`;
      $("summary").innerHTML = `<thead><tr><th>Year</th><th>Industry</th><th>Expected</th><th>Linked</th><th>Missing</th><th>Conflicts</th></tr></thead><tbody>${summaryRows.map((row) => `<tr><td>${esc(row.year)}</td><td>${esc(row.industry_l1)}</td><td>${fmt(row.expected_links)}</td><td>${fmt(row.existing_correct_links)}</td><td>${fmt(row.missing_links)}</td><td>${fmt(row.conflict_links)}</td></tr>`).join("")}</tbody>`;
      $("checks").innerHTML = `<thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead><tbody>${checks.map((row) => `<tr><td>${esc(row.name)}</td><td><span class="badge ${badgeClass(row.status)}">${esc(row.status)}</span></td><td>${esc(row.detail)}</td></tr>`).join("")}</tbody>`;
    }
    setupFilters();
    renderRows();
    renderSummary();
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


def summary_fields() -> list[str]:
    return [
        "year",
        "industry_l1",
        "expected_links",
        "existing_correct_links",
        "missing_links",
        "conflict_links",
        "source_missing_rows",
    ]


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def relative_to_output(path: Path) -> str:
    try:
        return path.relative_to(OUTPUT_DIR).as_posix()
    except ValueError:
        return str(path)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def to_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


if __name__ == "__main__":
    main()
