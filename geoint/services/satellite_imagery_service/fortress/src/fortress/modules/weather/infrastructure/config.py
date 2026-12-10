"""Configuration loader for the native Weather module (reads weather/config/weather_config.json + env overrides)."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any


def _repo_root() -> Path:
    # .../services/satellite_imagery_service/fortress/src/fortress/modules/weather/infrastructure/config.py
    return Path(__file__).resolve().parents[8]


def config_path() -> Path | None:
    raw = os.environ.get("FORTRESS_WEATHER_CONFIG_PATH", "").strip()
    if raw:
        p = Path(raw)
        return p if p.is_file() else None
    default_p = _repo_root() / "weather" / "config" / "weather_config.json"
    return default_p if default_p.is_file() else None


@lru_cache(maxsize=1)
def _load_json_config() -> dict[str, Any]:
    p = config_path()
    if p is None:
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def database_config() -> dict[str, Any]:
    """Return DB connection settings from weather_config.json with env overrides."""
    db = dict(_load_json_config().get("database") or {})
    if os.environ.get("FORTRESS_WEATHER_DB_HOST", "").strip():
        db["host"] = os.environ["FORTRESS_WEATHER_DB_HOST"].strip()
    if os.environ.get("FORTRESS_WEATHER_DB_PORT", "").strip():
        db["port"] = int(os.environ["FORTRESS_WEATHER_DB_PORT"].strip())
    return db


def data_dir() -> Path | None:
    raw = os.environ.get("FORTRESS_WEATHER_DATA_DIR", "").strip()
    return Path(raw) if raw else None


def rendered_tiles_dir() -> Path | None:
    explicit = os.environ.get("FORTRESS_WEATHER_CACHE_DIR", "").strip()
    if explicit:
        return Path(explicit)
    base = data_dir()
    return (base / "cache" / "rendered_tiles") if base else None


def duckdb_path() -> str:
    explicit = os.environ.get("FORTRESS_WEATHER_DUCKDB_PATH", "").strip()
    if explicit:
        return explicit
    base = data_dir()
    if base:
        candidate = base / "weather.duckdb"
        if candidate.exists():
            return str(candidate)
    return ""


def db_dsn() -> str:
    # Prefer DuckDB for weather DB access when configured.
    duck = duckdb_path()
    if duck:
        return f"duckdb:///{duck}"
    explicit = os.environ.get("FORTRESS_WEATHER_DB_DSN", "").strip()
    if explicit:
        return explicit
    db = database_config()
    if db.get("enabled") and db.get("host") and db.get("dbname") and db.get("user"):
        port = db.get("port", 5432)
        pw = db.get("password", "")
        return f"postgresql://{db['user']}:{pw}@{db['host']}:{port}/{db['dbname']}"
    return ""


def upstream_url() -> str:
    return os.environ.get("FORTRESS_WEATHER_UPSTREAM_URL", "").strip().rstrip("/")
