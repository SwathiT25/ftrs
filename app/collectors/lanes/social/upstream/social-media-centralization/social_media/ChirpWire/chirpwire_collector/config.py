from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
LOG_DIR = PROJECT_ROOT / "logs"
OUTPUT_DIR = PROJECT_ROOT / "output"

DEFAULT_LOOKBACK_HOURS = 24
DEFAULT_MAX_PAGES = 20
PAGE_SIZE = 30


@dataclass
class HashtagConfig:
    id: int
    tag: str
    lookback_hours: float
    max_pages: int


def load_env() -> str | None:
    """Load .env (if present) and return the ChirpWire cookie string, if configured."""
    load_dotenv(PROJECT_ROOT / ".env")
    return os.environ.get("CHIRPWIRE_COOKIE") or None


def load_hashtags() -> list[HashtagConfig]:
    """Load enabled ChirpWire hashtags from the monitor_targets DB table.

    config/hashtags.json is no longer read at runtime - it was migrated into
    the DB (see scripts/migrate_hashtags_to_db.py) and is kept only as a
    historical snapshot. Imported lazily to avoid a circular import, since
    hashtag_db.py imports HashtagConfig/defaults from this module.
    """
    from .hashtag_db import load_hashtags_from_db

    return load_hashtags_from_db()
