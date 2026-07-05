# -*- coding: utf-8 -*-
"""Typed loaders for externalized config data.

The project avoids global dependencies, so `.yaml` config files currently use
the JSON-compatible subset of YAML and are parsed with Python's stdlib `json`.
"""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from lib.paths import CONFIG_DIR


BROKERS_CONFIG_PATH = CONFIG_DIR / "brokers.yaml"


@dataclass(frozen=True)
class BrokerConfig:
    broker_aliases: dict[str, str]


@lru_cache(maxsize=1)
def brokers_config(path: Path = BROKERS_CONFIG_PATH) -> BrokerConfig:
    payload = read_json_compatible_yaml(path)
    aliases = payload.get("broker_aliases")
    if not isinstance(aliases, dict):
        raise ValueError(f"{path} must contain a broker_aliases object")

    broker_aliases: dict[str, str] = {}
    for key, value in aliases.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError(f"{path} broker_aliases keys and values must be strings")
        if not key:
            raise ValueError(f"{path} broker_aliases contains an empty key")
        broker_aliases[key] = value
    return BrokerConfig(broker_aliases=broker_aliases)


def read_json_compatible_yaml(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Config file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} must be valid JSON-compatible YAML: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a top-level object")
    return payload
