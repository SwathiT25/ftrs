"""
utils/db.py
===========
Single place for DB configuration. Previously the .env loading, URL
building and create_engine() call were copy-pasted into both
baidu_video_db_insert.py and BaiduVideoPipelineRunLogger.py (review §6).

The engine is created lazily, so importing this module (or anything that
imports it) never touches the network or requires DB_* to be set.

Connection settings come from .env (DB_HOST / DB_PORT / DB_NAME / DB_USER /
DB_PASSWORD). A full SQLAlchemy URL in DATABASE_URL takes precedence --
handy for tests and for pointing at a unix socket.
"""

import os
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import create_engine

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")

_engine = None


def build_database_url():
    explicit = os.getenv("DATABASE_URL")
    if explicit:
        return explicit

    host = os.getenv("DB_HOST")
    port = os.getenv("DB_PORT")
    name = os.getenv("DB_NAME")
    user = os.getenv("DB_USER")
    password = os.getenv("DB_PASSWORD")

    missing = [k for k, v in (("DB_HOST", host), ("DB_PORT", port), ("DB_NAME", name),
                              ("DB_USER", user), ("DB_PASSWORD", password)) if not v]
    if missing:
        raise RuntimeError(f"Missing DB settings in .env: {', '.join(missing)}")

    # quote_plus escapes URL-reserved characters ('@', ':', '/') that are
    # valid in a Postgres password but would break the URL's delimiters.
    return (
        f"postgresql+psycopg2://{quote_plus(user)}:{quote_plus(password)}"
        f"@{host}:{port}/{name}"
    )


def get_engine():
    """Return the shared Engine, creating it on first use."""
    global _engine
    if _engine is None:
        _engine = create_engine(
            build_database_url(),
            pool_pre_ping=True,
            pool_recycle=3600,
            connect_args={"connect_timeout": 10},
        )
    return _engine


def reset_engine():
    """Dispose and forget the shared Engine (used by tests)."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None
