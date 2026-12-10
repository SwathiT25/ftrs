"""SQLAlchemy engine/session for the social media monitoring backend.

Changed from the standalone version in one way: the engine and the credential
check are now **lazy**. Standalone, this module raised RuntimeError at import
time when DB_USER/DB_PASSWORD were unset, which is fine for a process that exists
only to serve this API. Inside the unified backend, ``unified_api`` imports every
child app at process start -- so an import-time raise here would take down the
social RAG and news backends too, and would break the offline test suite, which
imports ``unified_api`` with no database configured at all.

The credentials are therefore validated on first session use instead. A
misconfigured deployment now fails on the first request to ``/api/socialmon/*``
with a clear error, rather than at startup for everyone.

``.env`` also moved: it is ``backend/.env``, the one file every backend in this
process shares, not a private one next to this module.
"""

import os
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# socialmon_backend/ -> backend/. One level up from the standalone layout, where
# this file sat at the backend root.
BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def database_url() -> str:
    """Build the DSN, raising if credentials are missing.

    Read at call time, not import time, so a late-loaded .env still counts.
    """
    db_user = os.getenv("DB_USER") or os.getenv("PGUSER")
    db_pass = os.getenv("DB_PASSWORD") or os.getenv("PGPASSWORD")
    db_host = os.getenv("DB_HOST") or os.getenv("PGHOST") or "localhost"
    db_port = os.getenv("DB_PORT") or os.getenv("PGPORT") or "5432"
    db_name = os.getenv("DB_NAME") or os.getenv("PGDATABASE") or "DemoDB"

    if not db_user or not db_pass:
        raise RuntimeError(
            "DB_USER and DB_PASSWORD must be set in backend/.env - no default "
            "credentials are provided. These configure the social media "
            "monitoring database (/api/socialmon/*)."
        )

    # URL-encode user/password in case they contain special characters
    # (@, :, /, #, %, etc. would otherwise break the DSN)
    return (
        f"postgresql+psycopg2://{quote_plus(db_user)}:{quote_plus(db_pass)}"
        f"@{db_host}:{db_port}/{db_name}"
    )


_engine = None
_session_factory = None


def get_engine():
    """The process-wide engine, created on first use."""
    global _engine
    if _engine is None:
        _engine = create_engine(
            database_url(),
            pool_pre_ping=True,
            connect_args={"connect_timeout": 5},
        )
    return _engine


class _LazyEngine:
    """Stands in for the module-level ``engine`` the services import.

    Roughly forty modules do ``from socialmon_backend.database import engine`` and
    then ``with engine.begin() as conn``. Exporting a real Engine would mean
    building it -- and so requiring credentials -- the moment any of those modules
    is imported, which is exactly what this file is avoiding. This proxy forwards
    every attribute to the real engine, created on first touch.
    """

    def __getattr__(self, name):
        return getattr(get_engine(), name)

    def __repr__(self):
        state = "unconnected" if _engine is None else repr(_engine)
        return f"<LazyEngine {state}>"


engine = _LazyEngine()


def SessionLocal(*args, **kwargs):  # noqa: N802 - kept as a callable named like the old sessionmaker
    """Drop-in replacement for the module-level ``sessionmaker`` this file used to
    export. Callers still write ``db = SessionLocal()``; the engine is built on the
    first such call rather than at import."""
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            autocommit=False,
            autoflush=False,
            bind=get_engine(),
        )
    return _session_factory(*args, **kwargs)
