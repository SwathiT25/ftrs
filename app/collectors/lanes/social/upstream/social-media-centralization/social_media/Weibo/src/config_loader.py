"""Loads and validates config/keywords.json."""

import json
from datetime import datetime
from pathlib import Path


class ConfigError(Exception):
    pass


def load_keywords(config_path):
    path = Path(config_path)
    if not path.exists():
        raise ConfigError(f"Keywords config not found: {path}")

    with path.open("r", encoding="utf-8") as f:
        try:
            raw_entries = json.load(f)
        except json.JSONDecodeError as e:
            raise ConfigError(f"Invalid JSON in {path}: {e}") from e

    if not isinstance(raw_entries, list):
        raise ConfigError(f"{path} must contain a JSON array of keyword entries")

    entries = []
    seen_ids = set()
    for i, raw in enumerate(raw_entries):
        if not isinstance(raw, dict):
            raise ConfigError(f"Entry #{i} in {path} is not a JSON object")
        if "id" not in raw or "keyword" not in raw:
            raise ConfigError(
                f"Entry #{i} in {path} is missing required 'id' or 'keyword' field"
            )

        entry_id = raw["id"]
        if entry_id in seen_ids:
            raise ConfigError(
                f"Duplicate id {entry_id!r} found in {path} (entry #{i}); "
                "ids must be unique (required for batch-mode resumption)"
            )
        seen_ids.add(entry_id)

        enabled = _to_bool(raw.get("enabled", True), entry_id, path)
        start_date = _parse_date(raw.get("startDate") or None, "startDate", entry_id, path)
        end_date = _parse_date(raw.get("endDate") or None, "endDate", entry_id, path)
        if start_date and end_date and start_date > end_date:
            raise ConfigError(
                f"Entry id={entry_id!r} in {path} has startDate={start_date!r} "
                f"after endDate={end_date!r}; startDate must not be after endDate"
            )

        entries.append(
            {
                "id": entry_id,
                "keyword": raw["keyword"],
                "enabled": enabled,
                "startDate": start_date,
                "endDate": end_date,
            }
        )

    return entries


def _to_bool(value, entry_id, path):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
        raise ConfigError(
            f"Entry id={entry_id!r} in {path} has invalid enabled={value!r}; "
            "must be true or false (unrecognized string, possibly a typo)"
        )
    raise ConfigError(
        f"Entry id={entry_id!r} in {path} has invalid enabled={value!r} "
        f"(type {type(value).__name__}); must be true or false"
    )


def _parse_date(value, field_name, entry_id, path):
    """Returns value unchanged if it's a valid 'YYYY-MM-DD' string, or None if
    not provided. Raises ConfigError for anything else (wrong type or format)
    so a bad date fails loudly at config-load time instead of being silently
    passed through to the actor, where it would be ignored or misinterpreted."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(
            f"Entry id={entry_id!r} in {path} has invalid {field_name}={value!r} "
            f"(type {type(value).__name__}); must be a 'YYYY-MM-DD' string"
        )
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as e:
        raise ConfigError(
            f"Entry id={entry_id!r} in {path} has invalid {field_name}={value!r}; "
            "must be in 'YYYY-MM-DD' format"
        ) from e
    return value


def get_enabled_keywords(entries):
    return [e for e in entries if e["enabled"]]


def find_keyword(entries, identifier):
    """Match by id first, then by exact keyword text. Returns None if no match."""
    for e in entries:
        if str(e["id"]) == str(identifier):
            return e
    for e in entries:
        if e["keyword"] == identifier:
            return e
    return None
