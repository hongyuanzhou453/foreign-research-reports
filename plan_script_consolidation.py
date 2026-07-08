#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only Phase 3 script-consolidation plan.

The plan groups root scripts by workflow family, identifies the first safe
families to probe, and emits concrete affected-path refresh probes. It writes
only under output/script_consolidation/ and does not modify PDFs, formal
metadata JSONL, catalogue symlinks, or rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import ast
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from lib.io_utils import clean, to_int, write_csv, write_json
from lib.paths import BASE_DIR, OUTPUT_DIR, relative_to_output, resolve_workspace_path
from refresh_research_library import first_affected_command_index, workflow_commands


DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "script_consolidation"

READINESS_FILENAME = "script_consolidation_readiness.json"
FAMILIES_FILENAME = "script_family_inventory.csv"
CANDIDATES_FILENAME = "script_consolidation_candidates.csv"
PROBES_FILENAME = "script_consolidation_probes.csv"
INDEX_FILENAME = "script_consolidation_index.csv"
REPORT_FILENAME = "script_consolidation.md"
HTML_FILENAME = "script_consolidation.html"

READINESS_FIELDS = ["file", "rows", "description"]
FAMILY_FIELDS = [
    "family_id",
    "title",
    "status",
    "phase",
    "script_count",
    "root_lines",
    "function_count",
    "refresh_label_count",
    "output_count",
    "scripts",
    "refresh_labels",
    "outputs",
    "rationale",
]
CANDIDATE_FIELDS = [
    "priority",
    "family_id",
    "title",
    "status",
    "script_count",
    "root_lines",
    "target_entrypoint",
    "consolidation_move",
    "risk_level",
    "blockers",
    "first_probe",
    "verification",
]
PROBE_FIELDS = [
    "priority",
    "family_id",
    "affected_path",
    "selected_label",
    "selected_suffix_size",
    "dry_run_command",
    "write_probe_command",
    "safety_note",
]

NO_WRITE_TARGETS = [
    "2025年/",
    "2026年/",
    "整理后/",
    "output/2025_report_meta.jsonl",
    "output/2026_report_meta.jsonl",
    "rag_data/reports.db",
]

FAMILY_DEFS = [
    {
        "family_id": "fast_lane_review",
        "title": "Fast lane review pipeline",
        "phase": "phase3_wrapper_ready",
        "status": "wrapper_ready",
        "priority": 1,
        "target_entrypoint": "build_fast_lane_workflow.py",
        "scripts": [
            "build_fast_lane_workflow.py",
            "build_fast_lane_approval_preview.py",
            "build_fast_lane_risk_audit.py",
            "build_fast_lane_risk_gated_preview.py",
            "build_fast_lane_low_risk_spot_check.py",
            "build_fast_lane_low_risk_apply_preflight.py",
            "build_fast_lane_non_low_review.py",
        ],
        "probe_paths": [
            "output/fast_lane_approval_preview/",
            "output/fast_lane_risk_audit/",
            "output/fast_lane_risk_gated_preview/",
        ],
        "rationale": "Linear generated-artifact chain now routed through a unified wrapper while old stage scripts remain compatibility entrypoints.",
        "consolidation_move": "Fold stage implementations behind build_fast_lane_workflow.py, then convert old CLIs into compatibility shims after output diffs stay byte-stable.",
        "risk_level": "medium",
        "blockers": "Must preserve low/medium/high decision gates and confirmation wording.",
        "verification": "Wrapper dry-runs, targeted affected-path probe, then full refresh and static view validation.",
    },
    {
        "family_id": "rag_extract",
        "title": "RAG extraction planning pipeline",
        "phase": "phase3_wrapper_ready",
        "status": "wrapper_ready",
        "priority": 2,
        "target_entrypoint": "build_rag_extract_workflow.py",
        "scripts": [
            "build_rag_extract_workflow.py",
            "build_rag_text_coverage.py",
            "build_rag_extract_plan.py",
            "build_rag_extract_preflight.py",
            "build_rag_execution_packet.py",
        ],
        "probe_paths": [
            "output/rag_text_coverage/",
            "output/rag_extract_plan/",
            "output/rag_extract_preflight/",
        ],
        "rationale": "Planner-only chain around the RAG DB now routed through a unified wrapper, with explicit redline guard before actual extraction.",
        "consolidation_move": "Keep build_rag_extract_workflow.py as the planning entrypoint and keep the DB-writing extraction pipeline separate.",
        "risk_level": "medium",
        "blockers": "Must not blur read-only planning with the extraction command that writes rag_data/reports.db.",
        "verification": "Wrapper dry-runs, targeted affected-path probe, DB mtime guard, health and static validation.",
    },
    {
        "family_id": "review_packet",
        "title": "Rule review evidence and packets",
        "phase": "phase3_wrapper_ready",
        "status": "wrapper_ready",
        "priority": 3,
        "target_entrypoint": "build_review_workflow.py",
        "scripts": [
            "build_review_workflow.py",
            "build_rule_candidates.py",
            "build_review_evidence.py",
            "build_review_packets.py",
        ],
        "probe_paths": ["output/rule_candidates/", "output/review_evidence/"],
        "rationale": "Manual review UX and evidence samples now route through a unified wrapper while old builder scripts remain compatibility entrypoints.",
        "consolidation_move": "Keep build_review_workflow.py as the stable refresh entrypoint, then extract shared evidence/index helpers before slimming old CLIs.",
        "risk_level": "medium",
        "blockers": "Manual workbench and review packet CSVs are user-facing; output equivalence matters more than script count.",
        "verification": "Wrapper dry-runs, review packet row counts, workbench embedded payload, and affected output probes.",
    },
    {
        "family_id": "status_hub",
        "title": "Status, actions, and redline hubs",
        "phase": "phase3_wrapper_ready",
        "status": "wrapper_ready",
        "priority": 4,
        "target_entrypoint": "build_status_hub.py",
        "scripts": [
            "build_status_hub.py",
            "build_next_actions.py",
            "build_manual_review_worklist.py",
            "build_confirmation_impact.py",
            "build_redline_actions.py",
            "build_project_status.py",
        ],
        "probe_paths": ["output/next_actions/", "output/confirmation_impact/"],
        "rationale": "Status, action, and redline views now route through a unified wrapper while preserving post-summary refresh order.",
        "consolidation_move": "Keep build_status_hub.py as the stable refresh entrypoint, then extract display helpers without changing redline semantics.",
        "risk_level": "high",
        "blockers": "Redline action text and confirmation queue must remain exact and auditable.",
        "verification": "Wrapper dry-runs, static view validation, redline action critical IDs, project status row counts.",
    },
    {
        "family_id": "catalogue",
        "title": "Catalogue audit and sync preflight",
        "phase": "phase3_wrapper_ready",
        "status": "wrapper_ready",
        "priority": 5,
        "target_entrypoint": "build_catalogue_workflow.py",
        "scripts": [
            "build_catalogue_workflow.py",
            "build_catalogue_audit.py",
            "build_catalogue_sync_preflight.py",
        ],
        "probe_paths": ["output/catalogue_audit/"],
        "rationale": "Audit and sync preflight route through a unified wrapper; legacy root entrypoints are compatibility shims while actual 整理后/ symlink writes remain outside the wrapper.",
        "consolidation_move": "Catalogue root entrypoints are shimmed; future work can extract shared link-plan readers and HTML helpers if the catalogue surface grows.",
        "risk_level": "medium",
        "blockers": "Must preserve symlink guardrails and explicit confirmation boundary.",
        "verification": "Wrapper dry-runs, catalogue audit counts, preflight guard rows, and affected output probes.",
    },
    {
        "family_id": "global_views",
        "title": "Global dashboard, manifest, and architecture views",
        "phase": "phase3_keep_separate",
        "status": "keep_separate",
        "priority": 6,
        "target_entrypoint": "",
        "scripts": [
            "build_dashboard.py",
            "build_artifact_manifest.py",
            "build_architecture_audit.py",
            "plan_script_consolidation.py",
        ],
        "probe_paths": ["output/manifest/", "output/architecture_audit/"],
        "rationale": "These are cross-cutting views that intentionally aggregate the whole workspace.",
        "consolidation_move": "Do not merge now; only extract shared static-page helpers if repeated markup becomes a blocker.",
        "risk_level": "low",
        "blockers": "Merging would create unnecessary coupling across independent status surfaces.",
        "verification": "Manifest completeness, dashboard payload, architecture audit readiness.",
    },
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only Phase 3 script-consolidation plan.")
    parser.add_argument("--dry-run", action="store_true", help="Print plan summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    script_rows = inspect_root_scripts()
    refresh_rows = inspect_refresh_commands()
    families = build_families(script_rows, refresh_rows)
    probes = build_probes()
    candidates = build_candidates(families, probes)
    readiness = build_readiness(output_dir, script_rows, refresh_rows, families, candidates, probes)
    index_rows = build_index(families, candidates, probes)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "script_consolidation="
            f"status={readiness['status']} "
            f"families={readiness['family_rows']} "
            f"probe_ready={readiness['probe_ready_rows']} "
            f"candidates={readiness['candidate_rows']} "
            f"probes={readiness['probe_rows']} "
            f"fail={readiness['fail_rows']}"
        )
        for row in candidates[:4]:
            print(f"  - P{row['priority']} {row['family_id']} {row['status']}: {row['consolidation_move']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / FAMILIES_FILENAME, families, FAMILY_FIELDS)
    write_csv(output_dir / CANDIDATES_FILENAME, candidates, CANDIDATE_FIELDS)
    write_csv(output_dir / PROBES_FILENAME, probes, PROBE_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, READINESS_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, families, candidates, probes, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, families, candidates, probes)

    print(f"wrote {output_dir}")
    print(
        "script_consolidation="
        f"status={readiness['status']} "
        f"families={readiness['family_rows']} "
        f"probe_ready={readiness['probe_ready_rows']} "
        f"candidates={readiness['candidate_rows']} "
        f"probes={readiness['probe_rows']} "
        f"fail={readiness['fail_rows']}"
    )


def inspect_root_scripts() -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for path in sorted(BASE_DIR.glob("*.py")):
        if path.name.startswith("._"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        functions: list[str] = []
        imports_lib = False
        has_main = "__main__" in text
        try:
            tree = ast.parse(text)
        except SyntaxError:
            pass
        else:
            functions = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
            imports_lib = any(
                isinstance(node, ast.ImportFrom) and str(node.module or "").startswith("lib.")
                for node in tree.body
            )
        rows[path.name] = {
            "file": path.name,
            "lines": len(text.splitlines()),
            "function_count": len(functions),
            "imports_lib": "yes" if imports_lib else "no",
            "has_main_guard": "yes" if has_main else "no",
        }
    return rows


def inspect_refresh_commands() -> list[dict]:
    decisions = OUTPUT_DIR / "review_packets" / "review_decisions_template.csv"
    rows: list[dict] = []
    for group in ("dry_run", "write", "post_summary", "final_consistency"):
        for order, command in enumerate(workflow_commands(group, decisions)):
            rows.append(
                {
                    "group": group,
                    "order": order,
                    "label": command["label"],
                    "script": command_script(command.get("cmd", [])),
                    "outputs": "|".join(command.get("outputs", [])),
                    "inputs": "|".join(command.get("inputs", [])),
                }
            )
    return rows


def command_script(cmd: list[str]) -> str:
    for part in cmd:
        if part.endswith(".py"):
            return Path(part).name
    return ""


def build_families(script_rows: dict[str, dict], refresh_rows: list[dict]) -> list[dict]:
    labels_by_script: dict[str, list[str]] = defaultdict(list)
    outputs_by_script: dict[str, list[str]] = defaultdict(list)
    for row in refresh_rows:
        script = row["script"]
        if not script:
            continue
        labels_by_script[script].append(row["label"])
        for output in str(row["outputs"]).split("|"):
            if output:
                outputs_by_script[script].append(output)

    rows: list[dict] = []
    for family in FAMILY_DEFS:
        scripts = [script for script in family["scripts"] if script in script_rows]
        root_lines = sum(to_int(script_rows[script].get("lines")) for script in scripts)
        function_count = sum(to_int(script_rows[script].get("function_count")) for script in scripts)
        refresh_labels = sorted({label for script in scripts for label in labels_by_script.get(script, [])})
        outputs = sorted({output for script in scripts for output in outputs_by_script.get(script, [])})
        rows.append(
            {
                "family_id": family["family_id"],
                "title": family["title"],
                "status": family["status"],
                "phase": family["phase"],
                "script_count": len(scripts),
                "root_lines": root_lines,
                "function_count": function_count,
                "refresh_label_count": len(refresh_labels),
                "output_count": len(outputs),
                "scripts": "|".join(scripts),
                "refresh_labels": "|".join(refresh_labels),
                "outputs": "|".join(outputs),
                "rationale": family["rationale"],
            }
        )
    return rows


def build_probes() -> list[dict]:
    decisions = OUTPUT_DIR / "review_packets" / "review_decisions_template.csv"
    write_commands = workflow_commands("write", decisions)
    rows: list[dict] = []
    for family in FAMILY_DEFS:
        for path_index, affected_path in enumerate(family["probe_paths"], start=1):
            selected_index = first_affected_command_index(write_commands, [affected_path.rstrip("/")])
            selected_label = write_commands[selected_index]["label"] if selected_index is not None else ""
            suffix_size = len(write_commands) - selected_index if selected_index is not None else 0
            rows.append(
                {
                    "priority": f"{family['priority']}.{path_index}",
                    "family_id": family["family_id"],
                    "affected_path": affected_path,
                    "selected_label": selected_label,
                    "selected_suffix_size": suffix_size,
                    "dry_run_command": "python3 refresh_research_library.py --group write --affected-by "
                    f"{affected_path} --skip-fresh",
                    "write_probe_command": "python3 refresh_research_library.py --write --group write --affected-by "
                    f"{affected_path} --skip-fresh",
                    "safety_note": "Writes only declared derived outputs and refresh summary; protected-file guard covers PDFs, formal JSONL, catalogue, and DB.",
                }
            )
    return rows


def build_candidates(families: list[dict], probes: list[dict]) -> list[dict]:
    probes_by_family = defaultdict(list)
    for row in probes:
        probes_by_family[row["family_id"]].append(row)
    family_by_id = {row["family_id"]: row for row in families}
    rows: list[dict] = []
    for family in FAMILY_DEFS:
        family_row = family_by_id[family["family_id"]]
        first_probe = probes_by_family[family["family_id"]][0]["write_probe_command"]
        rows.append(
            {
                "priority": family["priority"],
                "family_id": family["family_id"],
                "title": family["title"],
                "status": family["status"],
                "script_count": family_row["script_count"],
                "root_lines": family_row["root_lines"],
                "target_entrypoint": family["target_entrypoint"],
                "consolidation_move": family["consolidation_move"],
                "risk_level": family["risk_level"],
                "blockers": family["blockers"],
                "first_probe": first_probe,
                "verification": family["verification"],
            }
        )
    return rows


def build_readiness(
    output_dir: Path,
    script_rows: dict[str, dict],
    refresh_rows: list[dict],
    families: list[dict],
    candidates: list[dict],
    probes: list[dict],
) -> dict:
    statuses = Counter(row["status"] for row in candidates)
    root_builders = [name for name in script_rows if name.startswith("build_")]
    recommended = next((row for row in candidates if row["status"] == "probe_ready"), {})
    relative_output_dir = relative_to_output(output_dir)
    fail_rows = sum(1 for row in probes if not row["selected_label"])
    active_rows = statuses.get("probe_ready", 0) + statuses.get("wrapper_ready", 0)
    if fail_rows:
        status = "blocked"
    elif statuses.get("probe_ready", 0):
        status = "ready_for_phase3_probe"
    elif statuses.get("wrapper_ready", 0):
        status = "phase3_wrapper_pass_ready_for_shims"
    else:
        status = "blocked"
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "ready": fail_rows == 0,
        "family_rows": len(families),
        "candidate_rows": len(candidates),
        "probe_rows": len(probes),
        "wrapper_ready_rows": statuses.get("wrapper_ready", 0),
        "probe_ready_rows": statuses.get("probe_ready", 0),
        "defer_rows": statuses.get("defer", 0),
        "keep_separate_rows": statuses.get("keep_separate", 0),
        "fail_rows": fail_rows,
        "root_script_rows": len(script_rows),
        "builder_script_rows": len(root_builders),
        "refresh_command_rows": len(refresh_rows),
        "recommended_family_id": recommended.get("family_id", ""),
        "recommended_probe_command": recommended.get("first_probe", ""),
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "families_file": f"{relative_output_dir}/{FAMILIES_FILENAME}",
        "candidates_file": f"{relative_output_dir}/{CANDIDATES_FILENAME}",
        "probes_file": f"{relative_output_dir}/{PROBES_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "no_write_targets": NO_WRITE_TARGETS,
    }


def build_index(families: list[dict], candidates: list[dict], probes: list[dict]) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable script consolidation readiness."},
        {"file": FAMILIES_FILENAME, "rows": len(families), "description": "Script families, lines, refresh labels, and outputs."},
        {"file": CANDIDATES_FILENAME, "rows": len(candidates), "description": "Phase 3 consolidation candidates and boundaries."},
        {"file": PROBES_FILENAME, "rows": len(probes), "description": "Concrete affected-path probes before merging scripts."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable Phase 3 consolidation plan."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static browser plan page."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for script consolidation artifacts."})
    return rows


def write_report(
    path: Path,
    readiness: dict,
    families: list[dict],
    candidates: list[dict],
    probes: list[dict],
    index_rows: list[dict],
) -> None:
    lines = [
        "# Script Consolidation Plan",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- root_scripts: {readiness['root_script_rows']:,}",
        f"- builder_scripts: {readiness['builder_script_rows']:,}",
        f"- families: {readiness['family_rows']:,}",
        f"- wrapper_ready: {readiness['wrapper_ready_rows']:,}",
        f"- probe_ready: {readiness['probe_ready_rows']:,}",
        f"- recommended_family: `{readiness['recommended_family_id']}`",
        f"- recommended_probe: `{readiness['recommended_probe_command']}`",
        "",
        "## Candidates",
        "",
        "| P | Family | Status | Scripts | Lines | Move | First probe |",
        "|---:|---|---|---:|---:|---|---|",
    ]
    for row in candidates:
        lines.append(
            f"| {row['priority']} | `{row['family_id']}` {row['title']} | `{row['status']}` | "
            f"{row['script_count']} | {row['root_lines']} | {row['consolidation_move']} | `{row['first_probe']}` |"
        )
    lines.extend(["", "## Families", "", "| Family | Phase | Scripts | Labels | Outputs | Rationale |", "|---|---|---:|---:|---:|---|"])
    for row in families:
        lines.append(
            f"| `{row['family_id']}` | `{row['phase']}` | {row['script_count']} | {row['refresh_label_count']} | "
            f"{row['output_count']} | {row['rationale']} |"
        )
    lines.extend(["", "## Probes", "", "| P | Family | Affected path | First selected | Suffix | Command |", "|---:|---|---|---|---:|---|"])
    for row in probes:
        lines.append(
            f"| {row['priority']} | `{row['family_id']}` | `{row['affected_path']}` | `{row['selected_label']}` | "
            f"{row['selected_suffix_size']} | `{row['write_probe_command']}` |"
        )
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(path: Path, readiness: dict, families: list[dict], candidates: list[dict], probes: list[dict]) -> None:
    payload_json = json.dumps(
        {"readiness": readiness, "families": families, "candidates": candidates, "probes": probes},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Script Consolidation Plan</title>
  <style>
    :root {{ color-scheme: light; --bg:#f7f8f5; --panel:#fff; --border:#d7ded5; --text:#182131; --muted:#5f6d83; --accent:#12685f; --warn:#a15c00; --line:#1f2937; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; line-height:1.45; letter-spacing:0; }}
    header {{ padding:20px 22px 15px; border-bottom:2px solid var(--line); background:#fbfcfa; }}
    h1 {{ margin:0; font-size:24px; line-height:1.15; }}
    h2 {{ margin:0; font-size:15px; }}
    main {{ padding:16px 22px 24px; }}
    .meta {{ color:var(--muted); font-size:13px; margin-top:6px; }}
    .grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin:14px 0; }}
    .metric {{ border:1px solid var(--border); background:var(--panel); padding:10px; }}
    .metric strong {{ display:block; font-size:22px; }}
    .panel {{ border:1px solid var(--border); background:var(--panel); margin:14px 0; }}
    .panel h2 {{ padding:10px 12px; border-bottom:1px solid var(--border); background:#eef3ef; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th,td {{ padding:8px 10px; border-bottom:1px solid var(--border); vertical-align:top; text-align:left; }}
    th {{ background:#f4f7f3; color:#344055; }}
    code {{ font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:12px; overflow-wrap:anywhere; }}
    .badge {{ display:inline-block; padding:2px 6px; border:1px solid var(--border); background:#f8faf7; font-weight:800; }}
    @media (max-width:900px) {{ .grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} table {{ font-size:12px; }} }}
  </style>
</head>
<body>
  <header>
    <h1>Script Consolidation Plan</h1>
    <div class="meta">generated_at {readiness['generated_at']} · status {readiness['status']}</div>
  </header>
  <main>
    <section class="grid">
      <div class="metric"><span>Families</span><strong>{readiness['family_rows']}</strong></div>
      <div class="metric"><span>Probe ready</span><strong>{readiness['probe_ready_rows']}</strong></div>
      <div class="metric"><span>Builder scripts</span><strong>{readiness['builder_script_rows']}</strong></div>
      <div class="metric"><span>Probes</span><strong>{readiness['probe_rows']}</strong></div>
    </section>
    <section class="panel">
      <h2>Candidates</h2>
      <table>
        <thead><tr><th>P</th><th>Family</th><th>Status</th><th>Scripts</th><th>Move</th><th>First probe</th></tr></thead>
        <tbody>
          {''.join(candidate_row_html(row) for row in candidates)}
        </tbody>
      </table>
    </section>
    <section class="panel">
      <h2>Affected-path probes</h2>
      <table>
        <thead><tr><th>P</th><th>Family</th><th>Affected path</th><th>First selected</th><th>Suffix</th><th>Command</th></tr></thead>
        <tbody>
          {''.join(probe_row_html(row) for row in probes)}
        </tbody>
      </table>
    </section>
  </main>
  <script id="payload" type="application/json">{payload_json}</script>
</body>
</html>
"""
    path.write_text(html, encoding="utf-8")


def candidate_row_html(row: dict) -> str:
    return (
        "<tr>"
        f"<td>{clean(row['priority'])}</td>"
        f"<td><code>{html_escape(row['family_id'])}</code><br>{html_escape(row['title'])}</td>"
        f"<td><span class=\"badge\">{html_escape(row['status'])}</span></td>"
        f"<td>{to_int(row['script_count'])}</td>"
        f"<td>{html_escape(row['consolidation_move'])}</td>"
        f"<td><code>{html_escape(row['first_probe'])}</code></td>"
        "</tr>"
    )


def probe_row_html(row: dict) -> str:
    return (
        "<tr>"
        f"<td>{clean(row['priority'])}</td>"
        f"<td><code>{html_escape(row['family_id'])}</code></td>"
        f"<td><code>{html_escape(row['affected_path'])}</code></td>"
        f"<td><code>{html_escape(row['selected_label'])}</code></td>"
        f"<td>{to_int(row['selected_suffix_size'])}</td>"
        f"<td><code>{html_escape(row['write_probe_command'])}</code></td>"
        "</tr>"
    )


def html_escape(value: object) -> str:
    return (
        clean(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


if __name__ == "__main__":
    main()
