"""Environment-driven configuration for the EVG read API. Validation happens at the point of use, never at import
(unified_api imports every child with no .env in the offline tests)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SCHEMA = os.environ.get("EVG_SCHEMA", "evg_implementation_testing")
PROGRESS_FILE = os.environ.get("EVG_PROGRESS_FILE", "/home/sherya/Sharan/Complete_pipeline_test/evg_worker/state/progress.json")


class ConfigError(RuntimeError):
    pass


def dev_noauth() -> bool:
    """Local testing only: EVG_DEV_NOAUTH=1 skips the bearer-token check. Off by default."""
    return os.environ.get("EVG_DEV_NOAUTH", "").strip() == "1"


def dsn() -> dict:
    keys = {"host": "NEWS_PG_HOST", "port": "NEWS_PG_PORT", "user": "NEWS_PG_USER", "password": "NEWS_PG_PASSWORD", "dbname": "NEWS_PG_DBNAME"}
    out, missing = {}, []
    for k, env in keys.items():
        v = os.environ.get(env)
        if not v or not v.strip():
            missing.append(env)
        out[k] = v
    if missing:
        raise ConfigError("missing DB settings: " + ", ".join(missing))
    return out
