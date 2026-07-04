#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a preflight package for applying the low-risk fast-lane decisions.

This workflow is read-only. It recomputes the import plan for the low-risk
decisions, checks it against the risk-gated and spot-check readiness files, and
writes an auditable preflight package under output/. It does not apply review
decisions, edit classification rules, touch PDFs, or write the RAG database.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import import_review_decisions as review_import


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
QUEUE_CSV = OUTPUT_DIR / "rule_candidates" / "rule_candidate_review_queue.csv"
LOW_DECISIONS_CSV = OUTPUT_DIR / "fast_lane_risk_gated_preview" / "low_risk_decisions_preview.csv"
RISK_GATED_READINESS = OUTPUT_DIR / "fast_lane_risk_gated_preview" / "risk_gated_readiness.json"
SPOT_CHECK_READINESS = OUTPUT_DIR / "fast_lane_low_risk_spot_check" / "low_risk_spot_check_readiness.json"
SPOT_CHECK_SAMPLE = OUTPUT_DIR / "fast_lane_low_risk_spot_check" / "low_risk_spot_check_sample.csv"
LOW_P2_READINESS = OUTPUT_DIR / "fast_lane_risk_gated_preview" / "low_risk_p2_actions" / "p2_readiness.json"
PREFLIGHT_DIR = OUTPUT_DIR / "fast_lane_low_risk_apply_preflight"

READINESS_FILENAME = "low_risk_apply_preflight_readiness.json"
INDEX_FILENAME = "low_risk_apply_preflight_index.csv"
READY_ROWS_FILENAME = "low_risk_apply_ready_rows.csv"
NO_CHANGE_ROWS_FILENAME = "low_risk_apply_no_change_rows.csv"
GUARDRAILS_FILENAME = "low_risk_apply_guardrails.csv"
REPORT_FILENAME = "low_risk_apply_preflight.md"
HTML_FILENAME = "low_risk_apply_preflight.html"
IMPORT_DIRNAME = "import_plan"

GUARD_FIELDS = ["check", "status", "detail"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build low-risk fast-lane apply preflight artifacts.")
    parser.add_argument("--dry-run", action="store_true", help="Print preflight summary without writing files.")
    parser.add_argument("--decisions", type=Path, default=LOW_DECISIONS_CSV, help="Low-risk decisions CSV.")
    parser.add_argument("--queue", type=Path, default=QUEUE_CSV, help="Review queue CSV.")
    parser.add_argument("--output-dir", type=Path, default=PREFLIGHT_DIR, help="Preflight output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    decisions_path = resolve_workspace_path(args.decisions)
    queue_path = resolve_workspace_path(args.queue)
    output_dir = resolve_workspace_path(args.output_dir)
    import_dir = output_dir / IMPORT_DIRNAME

    queue_rows = read_csv(queue_path)
    decision_rows = read_csv(decisions_path)
    import_plan = review_import.build_import_plan(queue_rows, decision_rows, queue_path, decisions_path, import_dir)
    gated_readiness = read_json(RISK_GATED_READINESS)
    spot_readiness = read_json(SPOT_CHECK_READINESS)
    p2_readiness = read_json(LOW_P2_READINESS)
    spot_sample_rows = read_csv(SPOT_CHECK_SAMPLE)

    guard_rows = build_guard_rows(decision_rows, import_plan["readiness"], gated_readiness, spot_readiness, p2_readiness, spot_sample_rows)
    ready_rows = [row for row in import_plan["plan_rows"] if row.get("plan_status") == "ready"]
    no_change_rows = [row for row in import_plan["plan_rows"] if row.get("plan_status") == "no_change"]
    readiness = build_readiness(output_dir, import_dir, decisions_path, queue_path, decision_rows, ready_rows, no_change_rows, import_plan, guard_rows)
    index_rows = build_index(readiness)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "low_risk_apply_preflight="
            f"status={readiness['status']} "
            f"ready={readiness['ready']} "
            f"decisions={readiness['decision_rows']} "
            f"changed={readiness['changed_rows']} "
            f"guards_ok={readiness['guard_ok_rows']} "
            f"guards_warn={readiness['guard_warn_rows']} "
            f"guards_fail={readiness['guard_fail_rows']}"
        )
        for row in guard_rows:
            print(f"  - {row['check']} {row['status']}: {row['detail']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    import_dir.mkdir(parents=True, exist_ok=True)
    review_import.write_plan_artifacts(import_dir, import_plan)
    write_csv(output_dir / READY_ROWS_FILENAME, ready_rows, review_import.plan_fields())
    write_csv(output_dir / NO_CHANGE_ROWS_FILENAME, no_change_rows, review_import.plan_fields())
    write_csv(output_dir / GUARDRAILS_FILENAME, guard_rows, GUARD_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, ["file", "rows", "description"])
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_report(output_dir / REPORT_FILENAME, readiness, guard_rows)
    write_html(output_dir / HTML_FILENAME, readiness, guard_rows, ready_rows)
    print(f"wrote {output_dir}")
    print(
        "low_risk_apply_preflight="
        f"status={readiness['status']} "
        f"ready={readiness['ready']} "
        f"decisions={readiness['decision_rows']} "
        f"changed={readiness['changed_rows']} "
        f"guards_fail={readiness['guard_fail_rows']}"
    )


def resolve_workspace_path(path: Path) -> Path:
    return path if path.is_absolute() else BASE_DIR / path


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"error": str(exc)}


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_guard_rows(
    decision_rows: list[dict],
    import_readiness: dict,
    gated_readiness: dict,
    spot_readiness: dict,
    p2_readiness: dict,
    spot_sample_rows: list[dict],
) -> list[dict]:
    rows = []

    def add(check: str, ok: bool, detail: str, warn: bool = False) -> None:
        rows.append({"check": check, "status": "ok" if ok else "warn" if warn else "fail", "detail": detail})

    decision_count = len(decision_rows)
    risk_levels = Counter(row.get("risk_level", "") for row in decision_rows)
    statuses = Counter(row.get("review_status", "") for row in decision_rows)
    missing_required = [
        row.get("review_id", "")
        for row in decision_rows
        if row.get("review_status") == "approved" and not (clean(row.get("approved_action")) and clean(row.get("canonical_value")))
    ]

    add(
        "decision_count_matches_gated_low",
        decision_count == int(gated_readiness.get("low_risk_rows") or -1),
        f"decisions={decision_count} gated_low={gated_readiness.get('low_risk_rows', 'missing')}",
    )
    add(
        "only_low_risk_decisions",
        set(risk_levels) == {"low"},
        f"risk_levels={dict(risk_levels)}",
    )
    add(
        "all_decisions_approved_preview",
        set(statuses) == {"approved"},
        f"review_statuses={dict(statuses)}",
    )
    add(
        "approval_required_fields_present",
        not missing_required,
        f"missing_required={len(missing_required)} ids={'|'.join(missing_required[:10])}",
    )
    add(
        "import_plan_apply_ready",
        import_readiness.get("apply_ready") is True
        and import_readiness.get("changed_rows") == decision_count
        and import_readiness.get("validation_issue_rows") == 0,
        f"status={import_readiness.get('status')} changed={import_readiness.get('changed_rows')} issues={import_readiness.get('validation_issue_rows')}",
    )
    add(
        "spot_check_ready",
        spot_readiness.get("ready") is True and spot_readiness.get("blocking_issue_rows") == 0,
        f"status={spot_readiness.get('status')} sample={spot_readiness.get('spot_check_rows')} blocking={spot_readiness.get('blocking_issue_rows')}",
    )
    add(
        "spot_check_sample_present",
        len(spot_sample_rows) == int(spot_readiness.get("spot_check_rows") or -1) and len(spot_sample_rows) >= 1,
        f"sample_rows={len(spot_sample_rows)} readiness_sample={spot_readiness.get('spot_check_rows', 'missing')}",
    )
    add(
        "low_p2_preview_ready",
        p2_readiness.get("ready") is True
        and p2_readiness.get("action_rows") == decision_count
        and p2_readiness.get("actions_needing_details") == 0,
        f"status={p2_readiness.get('status')} actions={p2_readiness.get('action_rows')} needs_details={p2_readiness.get('actions_needing_details')}",
    )
    add(
        "requires_explicit_user_confirmation",
        False,
        "apply command intentionally not run; user confirmation is required before writing review queue",
        warn=True,
    )
    return rows


def build_readiness(
    output_dir: Path,
    import_dir: Path,
    decisions_path: Path,
    queue_path: Path,
    decision_rows: list[dict],
    ready_rows: list[dict],
    no_change_rows: list[dict],
    import_plan: dict,
    guard_rows: list[dict],
) -> dict:
    relative = output_dir.relative_to(OUTPUT_DIR).as_posix()
    import_relative = import_dir.relative_to(OUTPUT_DIR).as_posix()
    guard_counts = Counter(row["status"] for row in guard_rows)
    hard_fail = guard_counts.get("fail", 0)
    ready = hard_fail == 0 and import_plan["readiness"].get("apply_ready") is True
    status = "ready_for_explicit_apply_confirmation" if ready else "blocked_by_preflight"
    action_counts = Counter(row.get("approved_action", "") for row in decision_rows)
    candidate_counts = Counter(row.get("candidate_set", "") for row in decision_rows)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "ready": ready,
        "requires_explicit_confirmation": True,
        "applied": False,
        "decision_rows": len(decision_rows),
        "changed_rows": len(ready_rows),
        "no_change_rows": len(no_change_rows),
        "guard_ok_rows": guard_counts.get("ok", 0),
        "guard_warn_rows": guard_counts.get("warn", 0),
        "guard_fail_rows": hard_fail,
        "import_status": import_plan["readiness"].get("status"),
        "import_apply_ready": bool(import_plan["readiness"].get("apply_ready")),
        "import_issue_rows": int(import_plan["readiness"].get("validation_issue_rows") or 0),
        "candidate_sets": dict(candidate_counts),
        "approved_actions": dict(action_counts),
        "queue_file": str(queue_path),
        "decisions_file": decisions_path.relative_to(OUTPUT_DIR).as_posix() if decisions_path.is_relative_to(OUTPUT_DIR) else str(decisions_path),
        "output_dir": relative,
        "readiness_file": f"{relative}/{READINESS_FILENAME}",
        "index_file": f"{relative}/{INDEX_FILENAME}",
        "ready_rows_file": f"{relative}/{READY_ROWS_FILENAME}",
        "no_change_rows_file": f"{relative}/{NO_CHANGE_ROWS_FILENAME}",
        "guardrails_file": f"{relative}/{GUARDRAILS_FILENAME}",
        "report_file": f"{relative}/{REPORT_FILENAME}",
        "html_file": f"{relative}/{HTML_FILENAME}",
        "import_readiness_file": f"{import_relative}/{review_import.READINESS_FILENAME}",
        "import_plan_file": f"{import_relative}/{review_import.PLAN_FILENAME}",
        "import_issues_file": f"{import_relative}/{review_import.VALIDATION_FILENAME}",
        "apply_dry_run_command": f"python3 import_review_decisions.py --decisions {decisions_path.relative_to(BASE_DIR).as_posix() if decisions_path.is_relative_to(BASE_DIR) else decisions_path}",
        "apply_plan_command": f"python3 import_review_decisions.py --decisions {decisions_path.relative_to(BASE_DIR).as_posix() if decisions_path.is_relative_to(BASE_DIR) else decisions_path} --write-plan",
        "apply_command_requires_confirmation": f"python3 import_review_decisions.py --decisions {decisions_path.relative_to(BASE_DIR).as_posix() if decisions_path.is_relative_to(BASE_DIR) else decisions_path} --apply",
    }


def build_index(readiness: dict) -> list[dict]:
    return [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable low-risk apply preflight readiness."},
        {"file": READY_ROWS_FILENAME, "rows": readiness["changed_rows"], "description": "Focused rows that would change if the low-risk batch is applied."},
        {"file": NO_CHANGE_ROWS_FILENAME, "rows": readiness["no_change_rows"], "description": "Review queue rows unaffected by the low-risk decisions file."},
        {"file": GUARDRAILS_FILENAME, "rows": readiness["guard_ok_rows"] + readiness["guard_warn_rows"] + readiness["guard_fail_rows"], "description": "Preflight guardrail checks."},
        {"file": f"{IMPORT_DIRNAME}/{review_import.READINESS_FILENAME}", "rows": 1, "description": "Recomputed import readiness for the low-risk decisions."},
        {"file": f"{IMPORT_DIRNAME}/{review_import.PLAN_FILENAME}", "rows": readiness["changed_rows"] + readiness["no_change_rows"], "description": "Full import merge plan against the current review queue."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable low-risk apply preflight report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Local static low-risk apply preflight dashboard."},
    ]


def write_report(path: Path, readiness: dict, guard_rows: list[dict]) -> None:
    lines = [
        "# Fast lane low-risk apply preflight",
        "",
        f"- status: `{readiness['status']}`",
        f"- ready: `{readiness['ready']}`",
        f"- requires_explicit_confirmation: `{readiness['requires_explicit_confirmation']}`",
        f"- decisions: {readiness['decision_rows']}",
        f"- changed_rows: {readiness['changed_rows']}",
        f"- guard ok/warn/fail: {readiness['guard_ok_rows']} / {readiness['guard_warn_rows']} / {readiness['guard_fail_rows']}",
        "",
        "This preflight does not apply decisions. The apply command below writes the derived review queue and must be explicitly confirmed before use.",
        "",
        "## Guardrails",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for row in guard_rows:
        lines.append(f"| {row['check']} | {row['status']} | {row['detail']} |")
    lines.extend(
        [
            "",
            "## Commands",
            "",
            "```bash",
            readiness["apply_dry_run_command"],
            readiness["apply_plan_command"],
            "# Requires explicit user confirmation before running:",
            readiness["apply_command_requires_confirmation"],
            "python3 refresh_research_library.py --write",
            "```",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, guard_rows: list[dict], ready_rows: list[dict]) -> None:
    payload = {
        "readiness": readiness,
        "guards": guard_rows,
        "readyRows": ready_rows,
    }
    html = HTML_TEMPLATE.replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    path.write_text(html, encoding="utf-8")


def clean(value: object) -> str:
    return str(value or "").strip()


HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>Low Risk Apply Preflight</title>
  <style>
    :root { color-scheme: light; --bg:#f7f8f6; --panel:#fff; --line:#d9e0d8; --text:#18212f; --muted:#637086; --accent:#0f766e; --warn:#a16207; --danger:#be123c; --soft:#eef7f4; }
    * { box-sizing: border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; }
    header { padding:18px 22px 14px; background:var(--panel); border-bottom:1px solid var(--line); }
    h1 { margin:0 0 6px; font-size:21px; letter-spacing:0; }
    .sub { color:var(--muted); }
    .wrap { padding:14px 22px 24px; display:grid; gap:12px; }
    .stats { display:grid; grid-template-columns:repeat(4,minmax(130px,1fr)); gap:10px; }
    .stat,.panel { background:var(--panel); border:1px solid var(--line); border-radius:8px; }
    .stat { padding:10px 12px; }
    .stat span { display:block; color:var(--muted); font-size:12px; font-weight:740; }
    .stat strong { display:block; margin-top:4px; font-size:24px; }
    .toolbar { display:flex; flex-wrap:wrap; gap:8px; background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:10px; }
    .button { display:inline-flex; align-items:center; min-height:32px; padding:6px 10px; border:1px solid var(--line); border-radius:7px; background:#fff; color:#075985; font-weight:760; text-decoration:none; }
    .layout { display:grid; grid-template-columns:minmax(360px,.8fr) minmax(460px,1.2fr); gap:12px; align-items:start; }
    .panel-head { display:flex; justify-content:space-between; gap:12px; padding:10px 12px; border-bottom:1px solid var(--line); color:var(--muted); font-weight:780; }
    .list { max-height:70vh; overflow:auto; }
    .row { padding:10px 12px; border-bottom:1px solid var(--line); cursor:pointer; }
    .row.active { background:var(--soft); }
    .row-title { display:flex; justify-content:space-between; gap:12px; font-weight:820; }
    .meta { margin-top:4px; color:var(--muted); font-size:12px; overflow-wrap:anywhere; }
    .badge { display:inline-flex; align-items:center; min-height:22px; padding:2px 7px; border-radius:999px; border:1px solid var(--line); background:#fff; font-size:12px; font-weight:760; margin:0 5px 5px 0; }
    .badge.ok { color:var(--accent); border-color:rgba(15,118,110,.28); background:#ecfdf5; }
    .badge.warn { color:var(--warn); border-color:rgba(161,98,7,.32); background:#fffbeb; }
    .badge.fail { color:var(--danger); border-color:rgba(190,18,60,.28); background:#fff1f2; }
    .detail { padding:12px; }
    .detail h2 { margin:0 0 8px; font-size:22px; }
    .kv { display:grid; grid-template-columns:170px 1fr; gap:8px 10px; margin-top:10px; }
    .k { color:var(--muted); font-weight:760; }
    .v { overflow-wrap:anywhere; }
    pre { white-space:pre-wrap; overflow-wrap:anywhere; border:1px solid var(--line); border-radius:8px; padding:10px; background:#fbfcfb; }
    @media (max-width:980px){ .stats{grid-template-columns:repeat(2,minmax(130px,1fr));} .layout{grid-template-columns:1fr;} .list{max-height:none;} }
    @media (max-width:560px){ header,.wrap{padding-left:12px;padding-right:12px;} .stats{grid-template-columns:1fr;} .kv{grid-template-columns:1fr;} }
  </style>
</head>
<body>
  <header>
    <h1>Low Risk Apply Preflight</h1>
    <div class="sub" id="scope"></div>
  </header>
  <div class="wrap">
    <section class="stats">
      <div class="stat"><span>Decisions</span><strong id="decisionCount">0</strong></div>
      <div class="stat"><span>Changed</span><strong id="changedCount">0</strong></div>
      <div class="stat"><span>Guard Fail</span><strong id="failCount">0</strong></div>
      <div class="stat"><span>Requires Confirmation</span><strong id="confirmCount">Yes</strong></div>
    </section>
    <section class="toolbar">
      <a class="button" href="low_risk_apply_ready_rows.csv" download>ready_rows</a>
      <a class="button" href="low_risk_apply_guardrails.csv" download>guardrails</a>
      <a class="button" href="import_plan/merge_plan.csv" download>merge_plan</a>
      <a class="button" href="low_risk_apply_preflight.md" target="_blank" rel="noreferrer">report</a>
    </section>
    <section class="layout">
      <div class="panel">
        <div class="panel-head"><span>Guardrails</span><span id="guardScope"></span></div>
        <div class="list" id="guards"></div>
      </div>
      <div class="panel">
        <div class="panel-head"><span>Ready Rows</span><span id="rowScope"></span></div>
        <div class="detail" id="detail"></div>
      </div>
    </section>
  </div>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const PAYLOAD = JSON.parse(document.getElementById("payload").textContent);
    const READINESS = PAYLOAD.readiness;
    const GUARDS = PAYLOAD.guards;
    const READY_ROWS = PAYLOAD.readyRows;
    const $ = (id) => document.getElementById(id);
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    function esc(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
      })[char]);
    }
    function render() {
      $("scope").textContent = `${READINESS.status} · explicit confirmation required · import ${READINESS.import_status}`;
      $("decisionCount").textContent = fmt(READINESS.decision_rows);
      $("changedCount").textContent = fmt(READINESS.changed_rows);
      $("failCount").textContent = fmt(READINESS.guard_fail_rows);
      $("guardScope").textContent = `${fmt(GUARDS.length)} checks`;
      $("rowScope").textContent = `${fmt(READY_ROWS.length)} rows`;
      $("guards").innerHTML = GUARDS.map((row) => `
        <div class="row">
          <div class="row-title"><strong>${esc(row.check)}</strong><span class="badge ${esc(row.status)}">${esc(row.status)}</span></div>
          <div class="meta">${esc(row.detail)}</div>
        </div>
      `).join("");
      $("detail").innerHTML = `
        <h2>Apply is not executed</h2>
        <div><span class="badge warn">requires confirmation</span><span class="badge ok">${esc(READINESS.status)}</span></div>
        <div class="kv">
          <div class="k">decision_rows</div><div class="v">${fmt(READINESS.decision_rows)}</div>
          <div class="k">changed_rows</div><div class="v">${fmt(READINESS.changed_rows)}</div>
          <div class="k">candidate_sets</div><div class="v">${esc(JSON.stringify(READINESS.candidate_sets))}</div>
          <div class="k">approved_actions</div><div class="v">${esc(JSON.stringify(READINESS.approved_actions))}</div>
        </div>
        <pre>${esc(READINESS.apply_dry_run_command)}
${esc(READINESS.apply_plan_command)}
# Requires explicit user confirmation before running:
${esc(READINESS.apply_command_requires_confirmation)}
python3 refresh_research_library.py --write</pre>
      `;
    }
    render();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
