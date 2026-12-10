"""Configuration for the standalone pipeline.

Resolution order for every setting: process environment, then <project root>/.env, then the default
below. Nothing is read from any other project. The DSN has no default on purpose: a missing DSN must
fail loudly rather than fall back to some other database.
"""

import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Reports, run records and operator-facing output are in UTC (the owner converts to IST, UTC+05:30, when reading). Stored instants are
# timestamptz and watermark STATE is UTC (watermarks are compared as strings, so mixed offsets would break their ordering).
# IST / now_ist_iso remain only as a helper; nothing writes them by default.
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def now_utc_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def now_ist_iso():
    return datetime.now(IST).isoformat(timespec="seconds")


ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
REPORTS_DIR = ROOT / "reports"
LOGS_DIR = ROOT / "logs"

# Versions stamped on every prediction row so heads/taxonomy can be swapped without schema change.
MODEL_VERSION = "A0r-frozen-bge-m3-linear-5seed"
TAXONOMY_VERSION = "v4.1"
SEEDS = (42, 43, 44, 45, 46)
TIERS = ("domain", "topic", "category", "subtopic")
EXPECTED_TIER_COUNTS = {"domain": 10, "topic": 38, "category": 105, "subtopic": 297}
EMBED_MODEL = "BAAI/bge-m3"
EMBED_DIM = 1024
# Embedding policy (reports/embedding_parity.md): the stored OpenSearch vector is primary; a fresh encode is the
# fallback and must use 8192 tokens -- the 1024-token recipe does not reproduce the vectors the heads were trained on.
FALLBACK_MAX_SEQ = 8192
EMBED_SOURCES = ("opensearch", "8192_fallback")
MIN_CONTENT_CHARS = 300                     # same floor as the training data

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")


def _parse_env_file(path):
    out = {}
    if not path.is_file():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip("'\"")
    return out


_FILE_ENV = _parse_env_file(ROOT / ".env")


def reload_env():
    """Re-read <root>/.env in place. A long-running process (the monitor) calls this on every pass: the live monitor read the DB address
    once at startup and kept reporting CRITICAL for days after the database host moved. Process env still wins."""
    _FILE_ENV.clear()
    _FILE_ENV.update(_parse_env_file(ROOT / ".env"))


def get(name, default=None):
    v = os.environ.get(name)
    if v is None or v == "":
        v = _FILE_ENV.get(name)
    return default if v is None or v == "" else v


def get_bool(name, default=False):
    v = get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


def resolve_dsn(cli_dsn=None):
    dsn = cli_dsn or get("TMC_PG_DSN")
    if not dsn:
        raise RuntimeError("TMC_PG_DSN is not set (env or <project>/.env); refusing to guess a database")
    return dsn


def advisory_lock(n, schema=None):
    """Postgres advisory-lock key for lock number n. Advisory locks are per DATABASE, not per schema, so a staging run would otherwise
    collide with the live pipeline (and could make the live hourly cycle or metrics build skip a run). Production keeps the historical
    keys (7411, n) unchanged; any other schema gets keys of its own."""
    import zlib
    sch = schema or schema_name()
    return (7411, n) if sch == "tmc" else (7412 + zlib.crc32(sch.encode()) % 100000, n)


def schema_name():
    s = get("TMC_SCHEMA", "tmc")
    if not _SCHEMA_RE.match(s):
        raise ValueError(f"invalid TMC_SCHEMA {s!r}")
    return s


def opensearch_settings():
    url = get("TMC_OS_URL")
    if not url:
        raise RuntimeError("TMC_OS_URL is not set (env or <project>/.env)")
    return dict(
        url=url,
        index=get("TMC_OS_INDEX", "full-articles"),
        user=get("TMC_OS_USER"),
        password=get("TMC_OS_PASSWORD"),
        verify_tls=get_bool("TMC_OS_VERIFY_TLS", False),
        timeout_s=int(get("TMC_OS_TIMEOUT_S", "120")),
    )


STATEMENT_TIMEOUT_MS = int(get("TMC_STATEMENT_TIMEOUT_MS", "0"))


def get_logger(name):
    logging.basicConfig(
        level=getattr(logging, get("TMC_LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return logging.getLogger(name)
