# AGENTS.md

## Scope

This directory stores externalized configuration data for the research library.

## Rules

- Use dependency-free, reviewable files. Current `.yaml` files use JSON-compatible YAML so Python can parse them with the standard library.
- Do not put executable code, secrets, raw report data, or generated outputs here.
- Load config data only through `lib/config_loader.py`; root scripts should continue importing domain constants from `config.py`.
- Preserve key order when moving existing constants because some derived pattern lists rely on stable ordering for equal-length matches.
