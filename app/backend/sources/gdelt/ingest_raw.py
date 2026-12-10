"""Minimal local stand-in for the real Gdelt project's ingest_raw.py.

S2_Grid/app.py imports resolve_dsn() and _read_env_file() from here. This stub reproduces
just those two, reading Gdelt/.env (next to this file), so S2_Grid can run without the full
Gdelt ingestion pipeline checked out.
"""

from pathlib import Path

HERE = Path(__file__).resolve().parent


def _read_env_file():
    path = HERE / ".env"
    env = {}
    if not path.exists():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip()
    return env


def resolve_dsn(dsn=None):
    if dsn:
        return dsn
    env = _read_env_file()
    host = env.get("PRIMARY_POSTGRES_HOST", "localhost")
    port = env.get("PRIMARY_POSTGRES_PORT", "5432")
    dbname = env.get("PRIMARY_POSTGRES_DB", "postgres")
    user = env.get("PRIMARY_POSTGRES_USER", "")
    password = env.get("PRIMARY_POSTGRES_PASSWORD", "")
    return f"host={host} port={port} dbname={dbname} user={user} password={password}"
