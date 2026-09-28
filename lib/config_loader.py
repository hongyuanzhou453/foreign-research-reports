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
CLASSIFICATION_RULES_CONFIG_PATH = CONFIG_DIR / "classification_rules.yaml"
ENTITIES_CONFIG_PATH = CONFIG_DIR / "entities.yaml"
REFRESH_WORKFLOW_CONFIG_PATH = CONFIG_DIR / "refresh_workflow.yaml"


@dataclass(frozen=True)
class BrokerConfig:
    broker_aliases: dict[str, str]


@dataclass(frozen=True)
class ClassificationRulesConfig:
    industry_taxonomy: dict[str, dict]
    keyword_weights: dict[str, float]
    ticker_industry: dict[str, str]
    rating_keywords: dict[str, str]
    rating_action_keywords: dict[str, str]
    industry_order: list[str]
    exclude_keywords: set[str]


@dataclass(frozen=True)
class EntitiesConfig:
    known_companies: dict[str, str]
    company_noise_prefixes: set[str]
    ambiguous_text_tickers: set[str]
    non_company_tickers: set[str]
    generic_ticker_context_patterns: list[str]
    ticker_company_aliases: dict[str, str]
    company_alias_canonical: dict[str, str]
    company_sub_industry: dict[str, str] = None


@dataclass(frozen=True)
class RefreshWorkflowConfig:
    python_files: list[str]
    command_groups: dict[str, list[dict[str, object]]]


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


@lru_cache(maxsize=1)
def classification_rules_config(path: Path = CLASSIFICATION_RULES_CONFIG_PATH) -> ClassificationRulesConfig:
    payload = read_json_compatible_yaml(path)
    return ClassificationRulesConfig(
        industry_taxonomy=string_keyed_dict(payload, "industry_taxonomy", path),
        keyword_weights=float_value_dict(payload, "keyword_weights", path),
        ticker_industry=string_value_dict(payload, "ticker_industry", path),
        rating_keywords=string_value_dict(payload, "rating_keywords", path),
        rating_action_keywords=string_value_dict(payload, "rating_action_keywords", path),
        industry_order=string_list(payload, "industry_order", path),
        exclude_keywords=set(string_list(payload, "exclude_keywords", path)),
    )


@lru_cache(maxsize=1)
def entities_config(path: Path = ENTITIES_CONFIG_PATH) -> EntitiesConfig:
    payload = read_json_compatible_yaml(path)
    return EntitiesConfig(
        known_companies=string_value_dict(payload, "known_companies", path),
        company_noise_prefixes=set(string_list(payload, "company_noise_prefixes", path)),
        ambiguous_text_tickers=set(string_list(payload, "ambiguous_text_tickers", path)),
        non_company_tickers=set(string_list(payload, "non_company_tickers", path)),
        generic_ticker_context_patterns=string_list(payload, "generic_ticker_context_patterns", path),
        ticker_company_aliases=string_value_dict(payload, "ticker_company_aliases", path),
        company_alias_canonical=string_value_dict(payload, "company_alias_canonical", path),
        company_sub_industry=string_value_dict(payload, "company_sub_industry", path) if "company_sub_industry" in payload else {},
    )


@lru_cache(maxsize=1)
def refresh_workflow_config(path: Path = REFRESH_WORKFLOW_CONFIG_PATH) -> RefreshWorkflowConfig:
    payload = read_json_compatible_yaml(path)
    return RefreshWorkflowConfig(
        python_files=string_list(payload, "python_files", path),
        command_groups=command_groups(payload, "command_groups", path),
    )


def command_groups(payload: dict, key: str, path: Path) -> dict[str, list[dict[str, object]]]:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a {key} object")

    groups: dict[str, list[dict[str, object]]] = {}
    for group_name, commands in value.items():
        if not isinstance(group_name, str) or not group_name:
            raise ValueError(f"{path} {key} group names must be non-empty strings")
        if not isinstance(commands, list):
            raise ValueError(f"{path} {key}.{group_name} must be a list")
        groups[group_name] = [command_template(command, f"{key}.{group_name}[{index}]", path) for index, command in enumerate(commands)]
    return groups


def command_template(value: object, location: str, path: Path) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{path} {location} must be an object")
    label = value.get("label")
    cmd = value.get("cmd")
    if not isinstance(label, str) or not label:
        raise ValueError(f"{path} {location}.label must be a non-empty string")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(part, str) for part in cmd):
        raise ValueError(f"{path} {location}.cmd must be a non-empty string list")
    return {
        "label": label,
        "cmd": list(cmd),
        "inputs": command_string_list(value, "inputs", location, path, allow_empty=False),
        "outputs": command_string_list(value, "outputs", location, path, allow_empty=True),
        "redline_targets": command_string_list(value, "redline_targets", location, path, allow_empty=False),
    }


def command_string_list(payload: dict, key: str, location: str, path: Path, allow_empty: bool) -> list[str]:
    if key not in payload:
        raise ValueError(f"{path} {location}.{key} is required")
    value = payload.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{path} {location}.{key} must be a string list")
    if not allow_empty and not value:
        raise ValueError(f"{path} {location}.{key} must not be empty")
    return list(value)


def string_keyed_dict(payload: dict, key: str, path: Path) -> dict:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a {key} object")
    if not all(isinstance(item_key, str) for item_key in value):
        raise ValueError(f"{path} {key} keys must be strings")
    return value


def string_value_dict(payload: dict, key: str, path: Path) -> dict[str, str]:
    value = string_keyed_dict(payload, key, path)
    if not all(isinstance(item_value, str) for item_value in value.values()):
        raise ValueError(f"{path} {key} values must be strings")
    return dict(value)


def float_value_dict(payload: dict, key: str, path: Path) -> dict[str, float]:
    value = string_keyed_dict(payload, key, path)
    weights: dict[str, float] = {}
    for item_key, item_value in value.items():
        if not isinstance(item_value, int | float):
            raise ValueError(f"{path} {key}.{item_key} must be numeric")
        weights[item_key] = float(item_value)
    return weights


def string_list(payload: dict, key: str, path: Path) -> list[str]:
    value = payload.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{path} must contain a {key} string list")
    return list(value)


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
