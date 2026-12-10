"""DB access for the EVG worker.

Rules (see the plan):
* Credentials come from the Fotress backend ``.env`` (NEWS_PG_* keys only) or from the process environment.
  They are held in memory and are NEVER printed or logged.
* ``src_conn()``  : read-only session for raw.* (default_transaction_read_only=on, statement_timeout 60 s).
* ``evg_conn()``  : read-write session whose search_path is pinned to the EVG schema. Every write helper in this
  package refuses SQL that names another schema (see ``assert_evg_sql``).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# psycopg2 is installed into a separate target folder so the shared TME venv is not modified.
_VENDOR = Path(__file__).resolve().parent / "vendor_pg"
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

import psycopg2  # noqa: E402

EVG_SCHEMA = os.environ.get("EVG_SCHEMA", "evg_implementation_testing")
ENV_FILE = Path(os.environ.get("EVG_ENV_FILE") or Path(__file__).resolve().parent / "news_pg.env")   # process env (NEWS_PG_*) wins over this file
_KEYS = ("NEWS_PG_HOST", "NEWS_PG_PORT", "NEWS_PG_USER", "NEWS_PG_PASSWORD", "NEWS_PG_DBNAME")

_cfg: dict | None = None


def _load() -> dict:
    """Read only the NEWS_PG_* keys (process env wins). Nothing is printed."""
    global _cfg
    if _cfg is not None:
        return _cfg
    vals: dict[str, str] = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k in _KEYS:
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                vals[k] = v
    for k in _KEYS:
        if os.environ.get(k):
            vals[k] = os.environ[k]
    missing = [k for k in _KEYS if not vals.get(k)]
    if missing:
        raise RuntimeError(f"missing DB settings (names only): {', '.join(missing)}")
    _cfg = vals
    return _cfg


def _connect(options: str, app: str):
    c = _load()
    return psycopg2.connect(
        host=c["NEWS_PG_HOST"], port=c["NEWS_PG_PORT"], user=c["NEWS_PG_USER"],
        password=c["NEWS_PG_PASSWORD"], dbname=c["NEWS_PG_DBNAME"],
        application_name=app, connect_timeout=15, options=options)


def src_conn():
    """Read-only connection for raw.* and other source schemas."""
    conn = _connect("-c default_transaction_read_only=on -c statement_timeout=60000", "evg_src_ro")
    conn.autocommit = True
    return conn


def evg_conn():
    """Read-write connection pinned to the EVG schema (search_path only that schema + pg_catalog)."""
    conn = _connect(f"-c search_path={EVG_SCHEMA},pg_catalog -c statement_timeout=120000", "evg_worker_rw")
    return conn


_FOREIGN = re.compile(r"\b(?:raw|public|tmc|news_media|gdelt|filtered|ref|alerts|alerts_v41)\s*\.\s*\w+", re.I)
_DDL_OTHER = re.compile(r"\b(?:drop|alter|truncate|create)\s+(?:schema|database|role|user)\b", re.I)


def assert_evg_sql(sql: str) -> None:
    """Guard for the read-write connection: no statement may name a foreign schema or touch schema/role DDL.
    CREATE SCHEMA of the EVG schema itself is done only by migrate.py, which bypasses this check explicitly."""
    if _FOREIGN.search(sql) or _DDL_OTHER.search(sql):
        raise PermissionError("EVG write connection refused SQL naming another schema")
