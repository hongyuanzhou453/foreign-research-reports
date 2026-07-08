# AGENTS.md

## Scope

This workspace is a local library for external broker research reports. The priority is to keep raw PDFs auditable while generating usable indexes, classification views, and RAG data as derived artifacts.

## Directory Contract

- `2025年/`, `2026年/`: raw source report directories. Do not move, rename, delete, or rewrite files here unless the user explicitly confirms that batch operation.
- `output/`: generated classification metadata and Markdown indexes from `classify_reports.py`.
- `整理后/`: generated classified catalogue. Prefer symbolic links to raw PDFs instead of copying or moving originals.
- `config/`: externalized configuration data. Keep files human-reviewable, dependency-free, and loaded through `lib/config_loader.py`.
- `lib/`: shared library (`paths.py` path constants, `io_utils.py` IO/type helpers, `fast_lane.py` review workflow helpers, `rag_planning.py` read-only RAG planning helpers, `integrity.py` fingerprint checks). All root scripts import from here — never copy helper functions into a script again.
- `rag_system/`: code for PDF text extraction, SQLite import, search, and summarization.
- `rag_data/`: generated SQLite database and summaries. Do not change schema, migrate data, or remove records without explicit confirmation.
- Ignore macOS metadata and runtime artifacts: `._*`, `.DS_Store`, `__pycache__/`, `.accelerate/`, `.workbuddy/`.

## Workflow

- Start multi-file work by confirming `pwd` and reading this file.
- For any batch file operation, run a dry-run first and report planned counts, missing files, conflicts, and sample paths.
- Keep source reports immutable by default; build indexes and symlink catalogues around them.
- Do not delete files or directories, clean AppleDouble files, install global dependencies, modify secrets, edit `.env`, or publish/deploy without explicit user approval.
- Prefer focused validation over broad reruns: compare raw PDF counts excluding `._*`, metadata JSONL line counts, catalogue link counts, and a few representative sample paths.

## Standard Commands

```bash
pwd
find 2025年 2026年 -type f -iname '*.pdf' ! -name '._*' | wc -l
wc -l output/2025_report_meta.jsonl output/2026_report_meta.jsonl
python3 classify_reports.py --year 2026
python3 organize_files.py --year all --dry-run
```
