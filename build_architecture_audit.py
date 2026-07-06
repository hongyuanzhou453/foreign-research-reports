#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only architecture audit for Phase 2/3 planning.

The audit quantifies config externalization, refresh DAG explicitness, script
consolidation, and lib adoption status. It writes only under
output/architecture_audit/ and does not modify classification rules, formal
metadata JSONL, PDFs, catalogue symlinks, or rag_data/reports.db.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

from lib.io_utils import clean, read_json, to_int, write_csv, write_json
from lib.paths import BASE_DIR, OUTPUT_DIR, relative_to_output, resolve_workspace_path


DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "architecture_audit"

READINESS_FILENAME = "architecture_audit_readiness.json"
PHASES_FILENAME = "architecture_phase_readiness.csv"
SCRIPTS_FILENAME = "architecture_script_inventory.csv"
CONFIG_FILENAME = "architecture_config_inventory.csv"
CONFIG_TARGETS_FILENAME = "architecture_config_targets.csv"
REFRESH_FILENAME = "architecture_refresh_commands.csv"
RECOMMENDATIONS_FILENAME = "architecture_recommendations.csv"
INDEX_FILENAME = "architecture_audit_index.csv"
REPORT_FILENAME = "architecture_audit.md"
HTML_FILENAME = "architecture_audit.html"

HEALTH_JSON = OUTPUT_DIR / "health" / "library_health.json"
REFRESH_JSON = OUTPUT_DIR / "refresh" / "last_refresh.json"
SCRIPT_CONSOLIDATION_JSON = OUTPUT_DIR / "script_consolidation" / "script_consolidation_readiness.json"

PHASE_FIELDS = ["phase", "area", "status", "metric", "value", "detail", "next_step"]
SCRIPT_FIELDS = ["file", "kind", "lines", "top_level_functions", "imports_lib", "has_main_guard", "local_helper_defs"]
CONFIG_FIELDS = ["name", "kind", "size", "line", "externalization_candidate", "target_file", "note"]
CLASSIFICATION_RULE_TARGETS = {
    "INDUSTRY_TAXONOMY": "industry_taxonomy",
    "KEYWORD_WEIGHTS": "keyword_weights",
    "TICKER_INDUSTRY": "ticker_industry",
    "RATING_KEYWORDS": "rating_keywords",
    "RATING_ACTION_KEYWORDS": "rating_action_keywords",
    "INDUSTRY_ORDER": "industry_order",
    "EXCLUDE_KEYWORDS": "exclude_keywords",
}
ENTITY_TARGETS = {
    "KNOWN_COMPANIES": "known_companies",
    "COMPANY_NOISE_PREFIXES": "company_noise_prefixes",
    "AMBIGUOUS_TEXT_TICKERS": "ambiguous_text_tickers",
    "NON_COMPANY_TICKERS": "non_company_tickers",
    "GENERIC_TICKER_CONTEXT_PATTERNS": "generic_ticker_context_patterns",
    "TICKER_COMPANY_ALIASES": "ticker_company_aliases",
    "COMPANY_ALIAS_CANONICAL": "company_alias_canonical",
}
CONFIG_TARGET_FIELDS = [
    "migration_order",
    "target_file",
    "candidate_count",
    "total_entries",
    "constants",
    "suggested_loader",
    "validation_strategy",
    "risk_level",
    "first_step",
]
REFRESH_FIELDS = ["group", "order", "label", "command", "inputs", "outputs", "redline_targets"]
RECOMMENDATION_FIELDS = ["priority", "area", "title", "why", "recommended_next_step", "writes_target", "requires_confirmation"]
INDEX_FIELDS = ["file", "rows", "description"]

HELPER_NAMES = {
    "clean",
    "count_pdfs",
    "load_meta_jsonl",
    "protected_summary_stats",
    "read_csv",
    "read_csv_rows",
    "read_json",
    "relative_to_output",
    "resolve_workspace_path",
    "scan_pdfs",
    "to_int",
    "valid_sha256",
    "write_csv",
    "write_csv_auto",
    "write_json",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only architecture audit.")
    parser.add_argument("--dry-run", action="store_true", help="Print audit summary without writing files.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = resolve_workspace_path(args.output_dir)
    health = read_json(HEALTH_JSON)
    refresh = read_json(REFRESH_JSON)
    script_consolidation = read_json(SCRIPT_CONSOLIDATION_JSON)
    scripts = inspect_scripts()
    config_rows = inspect_config()
    config_targets = build_config_targets(config_rows)
    refresh_rows = inspect_refresh_commands()
    phases = build_phases(health, refresh, script_consolidation, scripts, config_rows, refresh_rows)
    recommendations = build_recommendations(
        phases,
        scripts,
        config_rows,
        config_targets,
        refresh_rows,
        script_consolidation,
    )
    readiness = build_readiness(
        output_dir,
        health,
        refresh,
        script_consolidation,
        scripts,
        config_rows,
        config_targets,
        refresh_rows,
        phases,
        recommendations,
    )
    index_rows = build_index(phases, scripts, config_rows, config_targets, refresh_rows, recommendations)

    if args.dry_run:
        print("dry-run: no files written")
        print(
            "architecture_audit="
            f"status={readiness['status']} "
            f"scripts={readiness['root_script_rows']} "
            f"config_candidates={readiness['config_externalization_candidates']} "
            f"refresh_commands={readiness['refresh_command_rows']} "
            f"recommendations={readiness['recommendation_rows']} "
            f"fail={readiness['fail_rows']}"
        )
        for row in phases:
            print(f"  - {row['phase']} {row['area']} {row['status']}: {row['metric']}={row['value']}")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / READINESS_FILENAME, readiness)
    write_csv(output_dir / PHASES_FILENAME, phases, PHASE_FIELDS)
    write_csv(output_dir / SCRIPTS_FILENAME, scripts, SCRIPT_FIELDS)
    write_csv(output_dir / CONFIG_FILENAME, config_rows, CONFIG_FIELDS)
    write_csv(output_dir / CONFIG_TARGETS_FILENAME, config_targets, CONFIG_TARGET_FIELDS)
    write_csv(output_dir / REFRESH_FILENAME, refresh_rows, REFRESH_FIELDS)
    write_csv(output_dir / RECOMMENDATIONS_FILENAME, recommendations, RECOMMENDATION_FIELDS)
    write_csv(output_dir / INDEX_FILENAME, index_rows, INDEX_FIELDS)
    write_report(output_dir / REPORT_FILENAME, readiness, phases, config_targets, recommendations, index_rows)
    write_html(output_dir / HTML_FILENAME, readiness, phases, config_targets, recommendations, scripts)

    print(f"wrote {output_dir}")
    print(
        "architecture_audit="
        f"status={readiness['status']} "
        f"scripts={readiness['root_script_rows']} "
        f"config_candidates={readiness['config_externalization_candidates']} "
        f"refresh_commands={readiness['refresh_command_rows']} "
        f"recommendations={readiness['recommendation_rows']} "
        f"fail={readiness['fail_rows']}"
    )


def inspect_scripts() -> list[dict]:
    rows: list[dict] = []
    for path in sorted(BASE_DIR.glob("*.py")):
        if path.name.startswith("._"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            functions = []
            imports_lib = False
            has_main = False
        else:
            functions = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
            imports_lib = any(
                isinstance(node, ast.ImportFrom) and str(node.module or "").startswith("lib.")
                for node in tree.body
            )
            has_main = "__main__" in text
        helper_defs = sorted(name for name in functions if name in HELPER_NAMES)
        rows.append(
            {
                "file": path.name,
                "kind": script_kind(path.name),
                "lines": len(text.splitlines()),
                "top_level_functions": len(functions),
                "imports_lib": "yes" if imports_lib else "no",
                "has_main_guard": "yes" if has_main else "no",
                "local_helper_defs": "|".join(helper_defs),
            }
        )
    return rows


def script_kind(name: str) -> str:
    if name in {"config.py", "classify_reports.py", "organize_files.py"}:
        return "core"
    if name.startswith("validate_"):
        return "validator"
    if name.startswith("build_"):
        return "builder"
    if name.startswith("import_") or name.startswith("formalize_") or name.startswith("plan_"):
        return "workflow"
    if name.startswith("refresh_"):
        return "orchestrator"
    return "script"


def inspect_config() -> list[dict]:
    path = BASE_DIR / "config.py"
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []

    rows: list[dict] = []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = [target.id for target in node.targets if isinstance(target, ast.Name) and target.id.isupper()]
        if not names:
            continue
        value_kind, size = literal_shape(node.value)
        for name in names:
            candidate = value_kind in {"dict", "list", "set", "tuple"} and size >= 3
            externalized_target = externalized_config_target(name, node.value)
            rows.append(
                {
                    "name": name,
                    "kind": value_kind,
                    "size": size,
                    "line": node.lineno,
                    "externalization_candidate": "done" if externalized_target else ("yes" if candidate else "no"),
                    "target_file": externalized_target or (config_target_file(name) if candidate else ""),
                    "note": (
                        "externalized via lib.config_loader"
                        if externalized_target
                        else ("candidate for YAML/config split" if candidate else "keep in Python unless churn grows")
                    ),
                }
            )
    return rows


def externalized_config_target(name: str, node: ast.AST) -> str:
    if name == "BROKER_ALIASES" and is_loader_attribute(node, "brokers_config", "broker_aliases"):
        return "config/brokers.yaml"
    if name in CLASSIFICATION_RULE_TARGETS and is_name_attribute(
        node,
        "_classification_rules",
        CLASSIFICATION_RULE_TARGETS[name],
    ):
        return "config/classification_rules.yaml"
    if name in ENTITY_TARGETS and is_name_attribute(
        node,
        "_entities",
        ENTITY_TARGETS[name],
    ):
        return "config/entities.yaml"
    return ""


def is_loader_attribute(node: ast.AST, loader_name: str, attribute_name: str) -> bool:
    if not isinstance(node, ast.Attribute) or node.attr != attribute_name:
        return False
    value = node.value
    return isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == loader_name


def is_name_attribute(node: ast.AST, object_name: str, attribute_name: str) -> bool:
    if not isinstance(node, ast.Attribute) or node.attr != attribute_name:
        return False
    return isinstance(node.value, ast.Name) and node.value.id == object_name


def literal_shape(node: ast.AST) -> tuple[str, int]:
    if isinstance(node, ast.Dict):
        return "dict", len(node.keys)
    if isinstance(node, ast.List):
        return "list", len(node.elts)
    if isinstance(node, ast.Set):
        return "set", len(node.elts)
    if isinstance(node, ast.Tuple):
        return "tuple", len(node.elts)
    if isinstance(node, ast.Constant):
        return type(node.value).__name__, 1
    return type(node).__name__, 0


def config_target_file(name: str) -> str:
    lower = name.lower()
    if "broker" in lower:
        return "config/brokers.yaml"
    if "industry" in lower or "keyword" in lower:
        return "config/classification_rules.yaml"
    if "compan" in lower or "ticker" in lower or "alias" in lower:
        return "config/entities.yaml"
    return "config/settings.yaml"


def build_config_targets(config_rows: list[dict]) -> list[dict]:
    candidates = [row for row in config_rows if row["externalization_candidate"] == "yes"]
    by_target: dict[str, list[dict]] = {}
    for row in candidates:
        by_target.setdefault(row["target_file"], []).append(row)
    order = {
        "config/brokers.yaml": 1,
        "config/classification_rules.yaml": 2,
        "config/entities.yaml": 3,
        "config/settings.yaml": 4,
    }
    rows: list[dict] = []
    for target, target_rows in sorted(by_target.items(), key=lambda item: order.get(item[0], 99)):
        constants = sorted(row["name"] for row in target_rows)
        total_entries = sum(to_int(row.get("size")) for row in target_rows)
        rows.append(
            {
                "migration_order": order.get(target, 99),
                "target_file": target,
                "candidate_count": len(target_rows),
                "total_entries": total_entries,
                "constants": "|".join(constants),
                "suggested_loader": suggested_config_loader(target),
                "validation_strategy": validation_strategy(target),
                "risk_level": config_target_risk(target, total_entries),
                "first_step": first_config_step(target),
            }
        )
    return rows


def suggested_config_loader(target: str) -> str:
    stem = Path(target).stem
    return f"lib/config_loader.py::{stem}_config()"


def validation_strategy(target: str) -> str:
    if target == "config/brokers.yaml":
        return "assert BROKER_ALIASES and derived BROKER_PATTERNS_SORTED remain byte-equivalent"
    if target == "config/classification_rules.yaml":
        return "classify golden titles before/after and assert no formal JSONL drift"
    if target == "config/entities.yaml":
        return "assert ticker/company alias lookup equality and sample diagnostics counts"
    return "assert imported constants equal config.py snapshots"


def config_target_risk(target: str, total_entries: int) -> str:
    if target == "config/entities.yaml" or total_entries >= 1000:
        return "high"
    if target == "config/classification_rules.yaml":
        return "medium"
    return "low"


def first_config_step(target: str) -> str:
    if target == "config/brokers.yaml":
        return "start here; lowest blast radius and validates YAML loader pattern"
    if target == "config/classification_rules.yaml":
        return "move only after broker loader has equality tests"
    if target == "config/entities.yaml":
        return "split last; largest surface and highest diagnostic impact"
    return "move after typed loader and equality snapshot exist"


def inspect_refresh_commands() -> list[dict]:
    rows: list[dict] = []
    try:
        module = importlib.import_module("refresh_research_library")
        groups = [
            ("dry_run", module.dry_run_commands(Path("output/review_packets/review_decisions_template.csv"))),
            ("write", module.write_commands(Path("output/review_packets/review_decisions_template.csv"))),
            ("post_summary", module.post_summary_commands()),
            ("final_consistency", module.final_consistency_commands()),
        ]
    except Exception as exc:  # pragma: no cover - surfaced in output rows
        return [{"group": "error", "order": 0, "label": "refresh_import_error", "command": str(exc)}]
    for group_name, commands in groups:
        for index, item in enumerate(commands, 1):
            rows.append(
                {
                    "group": group_name,
                    "order": index,
                    "label": item.get("label", ""),
                    "command": " ".join(str(part) for part in item.get("cmd", [])),
                    "inputs": "|".join(str(part) for part in item.get("inputs", [])),
                    "outputs": "|".join(str(part) for part in item.get("outputs", [])),
                    "redline_targets": "|".join(str(part) for part in item.get("redline_targets", [])),
                }
            )
    return rows


def build_phases(
    health: dict,
    refresh: dict,
    script_consolidation: dict,
    scripts: list[dict],
    config_rows: list[dict],
    refresh_rows: list[dict],
) -> list[dict]:
    lib = health.get("lib_adoption") or {}
    config_candidates = [row for row in config_rows if row["externalization_candidate"] == "yes"]
    externalized_configs = [row for row in config_rows if row["externalization_candidate"] == "done"]
    builder_rows = [row for row in scripts if row["kind"] == "builder"]
    refresh_write = [row for row in refresh_rows if row["group"] == "write"]
    refresh_total = [row for row in refresh_rows if row["group"] != "error"]
    refresh_externalized = refresh_dag_externalized()
    refresh_selective_controls = refresh_has_selective_controls()
    refresh_affected_controls = refresh_has_affected_controls()
    refresh_stale_planning = refresh_has_stale_planning()
    refresh_metadata_rows = sum(1 for row in refresh_total if row.get("inputs") and row.get("redline_targets"))
    refresh_generated_inputs = refresh_generated_input_count(refresh_total)
    refresh_dependency_coverage = refresh_generated_inputs >= 300
    protected_changed = any(
        refresh.get(key) is True
        for key in ("db_mtime_changed", "pdf_count_changed", "metadata_count_changed", "protected_file_changed")
    )
    script_plan_ready = script_consolidation.get("ready") and to_int(script_consolidation.get("fail_rows")) == 0
    probe_ready_rows = to_int(script_consolidation.get("probe_ready_rows"))
    recommended_family = script_consolidation.get("recommended_family_id") or "none"
    rows = [
        {
            "phase": "Phase 1",
            "area": "lib_adoption",
            "status": "ok" if to_int(lib.get("violation_count")) == 0 else "fail",
            "metric": "helper_copy_violations",
            "value": to_int(lib.get("violation_count")),
            "detail": f"allowed_local={lib.get('allowed_local_helper_count', 0)} scanned={lib.get('scanned_root_python_files', 0)}",
            "next_step": "Keep validate_library.py and static validation as the guard.",
        },
        {
            "phase": "Phase 2",
            "area": "config_externalization",
            "status": "ready_for_plan" if config_candidates else "ok",
            "metric": "config_candidates",
            "value": len(config_candidates),
            "detail": (
                f"Large mapping/list constants still pending typed loaders; "
                f"externalized={len(externalized_configs)}."
            ),
            "next_step": "Move the next lowest-risk target with equality tests before broad rule edits.",
        },
        {
            "phase": "Phase 2",
            "area": "refresh_dag",
            "status": "ok" if refresh_externalized else ("ready_for_plan" if len(refresh_write) >= 20 else "ok"),
            "metric": "write_commands",
            "value": len(refresh_write),
            "detail": (
                f"total_declared_commands={len(refresh_total)}; manifest=config/refresh_workflow.yaml; selectors=group/from-step/affected/skip-fresh; metadata={refresh_metadata_rows}/{len(refresh_total)}; generated_inputs={refresh_generated_inputs}."
                if refresh_externalized and refresh_selective_controls and refresh_affected_controls and refresh_stale_planning and refresh_dependency_coverage
                else f"total_declared_commands={len(refresh_total)}; manifest=config/refresh_workflow.yaml; selectors=group/from-step/affected/skip-fresh; metadata={refresh_metadata_rows}/{len(refresh_total)}."
                if refresh_externalized and refresh_selective_controls and refresh_affected_controls and refresh_stale_planning
                else
                f"total_declared_commands={len(refresh_total)}; manifest=config/refresh_workflow.yaml; selectors=group/from-step/affected; metadata={refresh_metadata_rows}/{len(refresh_total)}."
                if refresh_externalized and refresh_selective_controls and refresh_affected_controls
                else f"total_declared_commands={len(refresh_total)}; manifest=config/refresh_workflow.yaml; selectors=group/from-step; metadata={refresh_metadata_rows}/{len(refresh_total)}."
                if refresh_externalized and refresh_selective_controls
                else f"total_declared_commands={len(refresh_total)}; manifest=config/refresh_workflow.yaml."
                if refresh_externalized
                else f"total_declared_commands={len(refresh_total)}; orchestration is still list-based Python."
            ),
            "next_step": (
                "Probe one builder family with --affected-by and --skip-fresh before merging scripts."
                if refresh_dependency_coverage
                else "Tighten hidden dependency coverage before merging builder families."
                if refresh_stale_planning
                else "Add stale-output planning so affected runs can skip commands whose outputs are already current."
                if refresh_affected_controls
                else "Add command input/output metadata to support dependency-aware partial refresh."
                if refresh_selective_controls
                else "Add group/from-step selectors after the manifest has enough run history."
                if refresh_externalized
                else "Promote command graph to a declarative DAG spec with explicit inputs/outputs."
            ),
        },
        {
            "phase": "Phase 3",
            "area": "script_consolidation",
            "status": "plan_ready" if script_plan_ready else ("needs_plan" if len(builder_rows) > 10 else "ok"),
            "metric": "builder_scripts",
            "value": len(builder_rows),
            "detail": (
                f"root_scripts={len(scripts)}; builder_scripts={len(builder_rows)}; plan=ready; "
                f"probe_ready={probe_ready_rows}; recommended_family={recommended_family}."
                if script_plan_ready
                else f"root_scripts={len(scripts)}; target is fewer entrypoints with shared render/table helpers."
            ),
            "next_step": (
                "Run the recommended affected-path probe before any script merge."
                if script_plan_ready
                else "Group builders by workflow family before merging entrypoints."
            ),
        },
        {
            "phase": "Safety",
            "area": "protected_boundaries",
            "status": "ok" if not protected_changed else "fail",
            "metric": "protected_changed",
            "value": int(protected_changed),
            "detail": "Checks DB mtime, PDF count, formal metadata count, and protected file hashes from last refresh.",
            "next_step": "If this fails, stop and inspect refresh/last_refresh.json before any further writes.",
        },
    ]
    return rows


def refresh_dag_externalized() -> bool:
    try:
        module = importlib.import_module("refresh_research_library")
    except Exception:
        return False
    return bool(getattr(module, "REFRESH_WORKFLOW_EXTERNALIZED", False))


def refresh_has_selective_controls() -> bool:
    try:
        module = importlib.import_module("refresh_research_library")
    except Exception:
        return False
    return bool(getattr(module, "REFRESH_SELECTIVE_CONTROLS", False))


def refresh_has_affected_controls() -> bool:
    try:
        module = importlib.import_module("refresh_research_library")
    except Exception:
        return False
    return bool(getattr(module, "REFRESH_AFFECTED_CONTROLS", False))


def refresh_has_stale_planning() -> bool:
    try:
        module = importlib.import_module("refresh_research_library")
    except Exception:
        return False
    return bool(getattr(module, "REFRESH_STALE_OUTPUT_PLANNING", False))


def refresh_generated_input_count(refresh_rows: list[dict]) -> int:
    return sum(
        1
        for row in refresh_rows
        for value in str(row.get("inputs", "")).split("|")
        if value.startswith("output/") and not value.endswith("_report_meta.jsonl")
    )


def build_recommendations(
    phases: list[dict],
    scripts: list[dict],
    config_rows: list[dict],
    config_targets: list[dict],
    refresh_rows: list[dict],
    script_consolidation: dict,
) -> list[dict]:
    config_candidates = [row for row in config_rows if row["externalization_candidate"] == "yes"]
    externalized_configs = [row for row in config_rows if row["externalization_candidate"] == "done"]
    next_config_target = config_targets[0]["target_file"] if config_targets else "none"
    next_config_step = (
        f"Move {next_config_target} next with typed loader and equality tests."
        if config_targets
        else "No large config constants remain queued for externalization."
    )
    write_commands = [row for row in refresh_rows if row["group"] == "write"]
    refresh_externalized = refresh_dag_externalized()
    refresh_selective_controls = refresh_has_selective_controls()
    refresh_affected_controls = refresh_has_affected_controls()
    refresh_stale_planning = refresh_has_stale_planning()
    refresh_generated_inputs = refresh_generated_input_count([row for row in refresh_rows if row["group"] != "error"])
    refresh_dependency_coverage = refresh_generated_inputs >= 300
    builders = [row for row in scripts if row["kind"] == "builder"]
    script_plan_ready = script_consolidation.get("ready") and to_int(script_consolidation.get("fail_rows")) == 0
    probe_ready_rows = to_int(script_consolidation.get("probe_ready_rows"))
    recommended_probe = clean(script_consolidation.get("recommended_probe_command"))
    rows = [
        {
            "priority": 1,
            "area": "configuration",
            "title": "Freeze config data contract before moving constants",
            "why": (
                f"{len(config_candidates)} config constants across {len(config_targets)} target files are pending; "
                f"{len(externalized_configs)} constants already externalized."
            ),
            "recommended_next_step": next_config_step,
            "writes_target": "code only; no formal metadata",
            "requires_confirmation": "no",
        },
        {
            "priority": 2,
            "area": "orchestration",
            "title": "Probe builder-family consolidation",
            "why": (
                f"{len(write_commands)} write-mode commands declare {refresh_generated_inputs} generated-artifact inputs and support --skip-fresh."
                if refresh_dependency_coverage
                else f"{len(write_commands)} write-mode commands support stale-output planning via --skip-fresh."
                if refresh_stale_planning
                else f"{len(write_commands)} write-mode commands support affected-path selectors."
                if refresh_affected_controls
                else f"{len(write_commands)} write-mode commands support group/from-step selectors."
                if refresh_selective_controls
                else f"{len(write_commands)} write-mode commands are declared in config/refresh_workflow.yaml."
                if refresh_externalized
                else f"{len(write_commands)} write-mode commands are currently ordered as Python lists."
            ),
            "recommended_next_step": (
                "Use targeted --affected-by/--skip-fresh probes on the fast-lane builder family before merging entrypoints."
                if refresh_dependency_coverage
                else "Make implicit generated-artifact dependencies explicit before script consolidation."
                if refresh_stale_planning
                else "Compare command inputs/outputs by mtime or fingerprint before running affected suffixes."
                if refresh_affected_controls
                else "Annotate manifest commands with inputs, outputs, and redline targets."
                if refresh_selective_controls
                else "Add --group and --from-step selectors with the existing protected-file guard."
                if refresh_externalized
                else "Introduce a small workflow spec for label, command, inputs, outputs, redline targets."
            ),
            "writes_target": "code and output/ derived artifacts",
            "requires_confirmation": "no",
        },
        {
            "priority": 3,
            "area": "script_surface",
            "title": "Run the Phase 3 script-family probe",
            "why": (
                f"{len(builders)} root builder scripts still exist; script-consolidation plan has {probe_ready_rows} probe-ready families."
                if script_plan_ready
                else f"{len(builders)} root builder scripts still exist."
            ),
            "recommended_next_step": (
                recommended_probe
                if script_plan_ready and recommended_probe
                else "Merge only families with identical IO/rendering contracts; keep redline packets separate."
            ),
            "writes_target": "code only",
            "requires_confirmation": "no",
        },
    ]
    return rows


def build_readiness(
    output_dir: Path,
    health: dict,
    refresh: dict,
    script_consolidation: dict,
    scripts: list[dict],
    config_rows: list[dict],
    config_targets: list[dict],
    refresh_rows: list[dict],
    phases: list[dict],
    recommendations: list[dict],
) -> dict:
    statuses = Counter(row["status"] for row in phases)
    relative_output_dir = relative_to_output(output_dir)
    script_plan_ready = script_consolidation.get("ready") and to_int(script_consolidation.get("fail_rows")) == 0
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": (
            "ready_for_phase3_probe"
            if script_plan_ready and statuses.get("fail", 0) == 0
            else ("ready_for_phase2_planning" if statuses.get("fail", 0) == 0 else "blocked")
        ),
        "ready": statuses.get("fail", 0) == 0,
        "phase_rows": len(phases),
        "root_script_rows": len(scripts),
        "script_consolidation_status": script_consolidation.get("status", "missing"),
        "script_consolidation_probe_ready_rows": to_int(script_consolidation.get("probe_ready_rows")),
        "script_consolidation_family_rows": to_int(script_consolidation.get("family_rows")),
        "script_consolidation_file": script_consolidation.get("html_file", ""),
        "config_rows": len(config_rows),
        "config_externalization_candidates": sum(row["externalization_candidate"] == "yes" for row in config_rows),
        "config_externalized_rows": sum(row["externalization_candidate"] == "done" for row in config_rows),
        "config_target_rows": len(config_targets),
        "config_target_files": [row["target_file"] for row in config_targets],
        "refresh_command_rows": len(refresh_rows),
        "refresh_metadata_rows": sum(1 for row in refresh_rows if row.get("inputs") and row.get("redline_targets")),
        "refresh_output_rows": sum(1 for row in refresh_rows if row.get("outputs")),
        "recommendation_rows": len(recommendations),
        "ok_rows": statuses.get("ok", 0),
        "warn_rows": statuses.get("warn", 0)
        + statuses.get("ready_for_plan", 0)
        + statuses.get("needs_plan", 0)
        + statuses.get("plan_ready", 0),
        "fail_rows": statuses.get("fail", 0),
        "health_generated_at": health.get("generated_at"),
        "refresh_generated_at": refresh.get("generated_at"),
        "output_dir": relative_output_dir,
        "readiness_file": f"{relative_output_dir}/{READINESS_FILENAME}",
        "phases_file": f"{relative_output_dir}/{PHASES_FILENAME}",
        "scripts_file": f"{relative_output_dir}/{SCRIPTS_FILENAME}",
        "config_file": f"{relative_output_dir}/{CONFIG_FILENAME}",
        "config_targets_file": f"{relative_output_dir}/{CONFIG_TARGETS_FILENAME}",
        "refresh_file": f"{relative_output_dir}/{REFRESH_FILENAME}",
        "recommendations_file": f"{relative_output_dir}/{RECOMMENDATIONS_FILENAME}",
        "index_file": f"{relative_output_dir}/{INDEX_FILENAME}",
        "report_file": f"{relative_output_dir}/{REPORT_FILENAME}",
        "html_file": f"{relative_output_dir}/{HTML_FILENAME}",
        "no_write_targets": [
            "2025年/",
            "2026年/",
            "整理后/",
            "output/2025_report_meta.jsonl",
            "output/2026_report_meta.jsonl",
            "rag_data/reports.db",
        ],
    }


def build_index(
    phases: list[dict],
    scripts: list[dict],
    config_rows: list[dict],
    config_targets: list[dict],
    refresh_rows: list[dict],
    recommendations: list[dict],
) -> list[dict]:
    rows = [
        {"file": READINESS_FILENAME, "rows": 1, "description": "Machine-readable architecture audit status."},
        {"file": PHASES_FILENAME, "rows": len(phases), "description": "Phase 1/2/3 architecture readiness rows."},
        {"file": SCRIPTS_FILENAME, "rows": len(scripts), "description": "Root script inventory."},
        {"file": CONFIG_FILENAME, "rows": len(config_rows), "description": "config.py constant inventory."},
        {"file": CONFIG_TARGETS_FILENAME, "rows": len(config_targets), "description": "Grouped config externalization target plan."},
        {"file": REFRESH_FILENAME, "rows": len(refresh_rows), "description": "refresh_research_library command inventory."},
        {"file": RECOMMENDATIONS_FILENAME, "rows": len(recommendations), "description": "Prioritized architecture recommendations."},
        {"file": REPORT_FILENAME, "rows": 1, "description": "Human-readable architecture audit report."},
        {"file": HTML_FILENAME, "rows": 1, "description": "Static architecture audit browser page."},
    ]
    rows.append({"file": INDEX_FILENAME, "rows": len(rows) + 1, "description": "Index for architecture audit artifacts."})
    return rows


def write_report(
    path: Path,
    readiness: dict,
    phases: list[dict],
    config_targets: list[dict],
    recommendations: list[dict],
    index_rows: list[dict],
) -> None:
    lines = [
        "# Architecture Audit",
        "",
        f"- generated_at: {readiness['generated_at']}",
        f"- status: {readiness['status']}",
        f"- root_scripts: {readiness['root_script_rows']:,}",
        f"- script_consolidation_status: {readiness['script_consolidation_status']}",
        f"- script_consolidation_probe_ready_rows: {readiness['script_consolidation_probe_ready_rows']:,}",
        f"- config_externalization_candidates: {readiness['config_externalization_candidates']:,}",
        f"- config_externalized_rows: {readiness['config_externalized_rows']:,}",
        f"- config_target_files: {readiness['config_target_rows']:,}",
        f"- refresh_command_rows: {readiness['refresh_command_rows']:,}",
        f"- refresh_metadata_rows: {readiness['refresh_metadata_rows']:,}",
        f"- refresh_output_rows: {readiness['refresh_output_rows']:,}",
        "",
        "## Phase Readiness",
        "",
        "| Phase | Area | Status | Metric | Value | Detail | Next step |",
        "|---|---|---|---|---:|---|---|",
    ]
    for row in phases:
        lines.append(
            f"| {row['phase']} | {row['area']} | `{row['status']}` | `{row['metric']}` | {row['value']} | {row['detail']} | {row['next_step']} |"
        )
    lines.extend(
        [
            "",
            "## Config Targets",
            "",
            "| Order | Target | Constants | Entries | Risk | First step |",
            "|---:|---|---|---:|---|---|",
        ]
    )
    for row in config_targets:
        lines.append(
            f"| {row['migration_order']} | `{row['target_file']}` | {row['candidate_count']} | {row['total_entries']} | `{row['risk_level']}` | {row['first_step']} |"
        )
    lines.extend(["", "## Recommendations", "", "| P | Area | Title | Why | Next step |", "|---:|---|---|---|---|"])
    for row in recommendations:
        lines.append(
            f"| {row['priority']} | {row['area']} | {row['title']} | {row['why']} | {row['recommended_next_step']} |"
        )
    lines.extend(["", "## Files", "", "| File | Rows | Description |", "|---|---:|---|"])
    for row in index_rows:
        lines.append(f"| `{row['file']}` | {to_int(row['rows']):,} | {row['description']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html(
    path: Path,
    readiness: dict,
    phases: list[dict],
    config_targets: list[dict],
    recommendations: list[dict],
    scripts: list[dict],
) -> None:
    payload_json = json.dumps(
        {
            "readiness": readiness,
            "phases": phases,
            "configTargets": config_targets,
            "recommendations": recommendations,
            "scripts": scripts,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    html = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Architecture Audit</title>
  <style>
    :root { color-scheme: light; --bg:#f7f8f5; --panel:#fff; --border:#d7ded5; --text:#182131; --muted:#5f6d83; --accent:#12685f; --warn:#a15c00; --danger:#a02535; }
    * { box-sizing:border-box; }
    body { margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif; line-height:1.45; letter-spacing:0; }
    header { padding:20px 22px 15px; border-bottom:1px solid var(--border); background:#fbfcfa; }
    h1 { margin:0; font-size:22px; line-height:1.2; }
    h2 { margin:0; font-size:15px; }
    main { padding:16px 22px 24px; }
    .meta { color:var(--muted); font-size:13px; margin-top:5px; }
    .stats { display:grid; grid-template-columns:repeat(4,minmax(130px,1fr)); gap:10px; margin-bottom:12px; }
    .stat,.panel { background:var(--panel); border:1px solid var(--border); border-radius:8px; }
    .stat { min-height:76px; padding:12px; }
    .stat span { display:block; color:var(--muted); font-size:12px; font-weight:800; }
    .stat strong { display:block; margin-top:5px; font-size:24px; line-height:1; font-variant-numeric:tabular-nums; }
    .panel { margin-bottom:12px; overflow:hidden; }
    .panel-head { padding:12px; border-bottom:1px solid var(--border); background:#fbfcfa; display:flex; justify-content:space-between; gap:8px; align-items:center; }
    .table-wrap { overflow:auto; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    .wide { min-width:980px; }
    th,td { padding:8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }
    th { color:var(--muted); background:#fbfcfa; position:sticky; top:0; z-index:1; }
    .badge { display:inline-flex; border:1px solid var(--border); border-radius:999px; padding:2px 8px; font-size:12px; font-weight:850; white-space:nowrap; }
    .ok { color:var(--accent); background:#eef8f3; border-color:#b9d7c8; }
    .warn { color:var(--warn); background:#fff8ed; border-color:#edc993; }
    .fail { color:var(--danger); background:#fff0f2; border-color:#efbbc1; }
    code { font-family:"SFMono-Regular",Consolas,monospace; overflow-wrap:anywhere; }
    @media (max-width:900px) { main { padding:12px; } header { padding:16px 12px; } .stats { grid-template-columns:1fr 1fr; } }
  </style>
</head>
<body>
  <header>
    <h1>Architecture Audit</h1>
    <div class="meta" id="subtitle"></div>
  </header>
  <main>
    <section class="stats" id="stats"></section>
    <section class="panel">
      <div class="panel-head"><h2>Phase Readiness</h2><span class="meta" id="phaseScope"></span></div>
      <div class="table-wrap"><table id="phases" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Recommendations</h2><span class="meta" id="recScope"></span></div>
      <div class="table-wrap"><table id="recommendations" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Config Targets</h2><span class="meta" id="configScope"></span></div>
      <div class="table-wrap"><table id="configTargets" class="wide"></table></div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Largest Scripts</h2><span class="meta" id="scriptScope"></span></div>
      <div class="table-wrap"><table id="scripts" class="wide"></table></div>
    </section>
  </main>
  <script id="payload" type="application/json">__PAYLOAD__</script>
  <script>
    const DATA = JSON.parse(document.getElementById("payload").textContent);
    const r = DATA.readiness || {};
    const fmt = (value) => Number(value || 0).toLocaleString("en-US");
    const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    const statusClass = (status) => status === "ok" || status === "ready_for_phase2_planning" ? "ok" : (status === "fail" || status === "blocked" ? "fail" : "warn");
    const badge = (status) => `<span class="badge ${statusClass(status)}">${esc(status)}</span>`;
    document.getElementById("subtitle").textContent = `${r.status || "missing"} · generated ${r.generated_at || ""}`;
    document.getElementById("stats").innerHTML = [
      ["Root scripts", r.root_script_rows],
      ["Config candidates", r.config_externalization_candidates],
      ["Externalized config", r.config_externalized_rows],
      ["Config targets", r.config_target_rows],
      ["Refresh commands", r.refresh_command_rows],
    ].map(([label, value]) => `<div class="stat"><span>${esc(label)}</span><strong>${fmt(value)}</strong></div>`).join("");
    const phases = DATA.phases || [];
    const configTargets = DATA.configTargets || [];
    const recs = DATA.recommendations || [];
    const scripts = [...(DATA.scripts || [])].sort((a,b) => Number(b.lines || 0) - Number(a.lines || 0)).slice(0, 12);
    document.getElementById("phaseScope").textContent = `${fmt(phases.length)} rows`;
    document.getElementById("configScope").textContent = `${fmt(configTargets.length)} rows`;
    document.getElementById("recScope").textContent = `${fmt(recs.length)} rows`;
    document.getElementById("scriptScope").textContent = `${fmt(scripts.length)} shown`;
    document.getElementById("phases").innerHTML = `<thead><tr><th>Phase</th><th>Area</th><th>Status</th><th>Metric</th><th>Value</th><th>Next step</th></tr></thead><tbody>${phases.map((row) => `<tr><td>${esc(row.phase)}</td><td>${esc(row.area)}</td><td>${badge(row.status)}</td><td><code>${esc(row.metric)}</code></td><td>${fmt(row.value)}</td><td>${esc(row.next_step)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("recommendations").innerHTML = `<thead><tr><th>P</th><th>Area</th><th>Title</th><th>Why</th><th>Next step</th></tr></thead><tbody>${recs.map((row) => `<tr><td>${esc(row.priority)}</td><td>${esc(row.area)}</td><td><strong>${esc(row.title)}</strong></td><td>${esc(row.why)}</td><td>${esc(row.recommended_next_step)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("configTargets").innerHTML = `<thead><tr><th>Order</th><th>Target</th><th>Constants</th><th>Entries</th><th>Risk</th><th>Validation</th></tr></thead><tbody>${configTargets.map((row) => `<tr><td>${esc(row.migration_order)}</td><td><code>${esc(row.target_file)}</code></td><td>${fmt(row.candidate_count)}<div class="meta">${esc(row.constants)}</div></td><td>${fmt(row.total_entries)}</td><td>${badge(row.risk_level)}</td><td>${esc(row.validation_strategy)}</td></tr>`).join("")}</tbody>`;
    document.getElementById("scripts").innerHTML = `<thead><tr><th>File</th><th>Kind</th><th>Lines</th><th>Functions</th><th>Lib</th><th>Local helpers</th></tr></thead><tbody>${scripts.map((row) => `<tr><td><code>${esc(row.file)}</code></td><td>${esc(row.kind)}</td><td>${fmt(row.lines)}</td><td>${fmt(row.top_level_functions)}</td><td>${esc(row.imports_lib)}</td><td>${esc(row.local_helper_defs)}</td></tr>`).join("")}</tbody>`;
  </script>
</body>
</html>
"""
    path.write_text(html.replace("__PAYLOAD__", payload_json), encoding="utf-8")


if __name__ == "__main__":
    main()
