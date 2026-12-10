"""Standalone PostgreSQL SQLAlchemy engine for the processing/social_analytics zone.

Zero dependency on ``socialmon_backend``. Reads standard processing-zone env vars
(``PGHOST``/``PGPORT``/``PGDATABASE``/``PGUSER``/``PGPASSWORD``) with fallback to
``DB_*`` or ``DATABASE_URL``.
"""
from __future__ import annotations

import os
from urllib.parse import quote_plus

from sqlalchemy import create_engine


def _build_database_url() -> str:
    direct = os.getenv("SOCIAL_ANALYTICS_DATABASE_URL") or os.getenv("DATABASE_URL")
    if direct:
        return direct
    host = os.getenv("PGHOST") or os.getenv("DB_HOST") or "landing-pg"
    port = os.getenv("PGPORT") or os.getenv("DB_PORT") or "5432"
    dbname = os.getenv("PGDATABASE") or os.getenv("DB_NAME") or "landing_social"
    user = os.getenv("PGUSER") or os.getenv("DB_USER") or "preproc"
    password = os.getenv("PGPASSWORD") or os.getenv("DB_PASSWORD") or ""
    return (
        f"postgresql+psycopg2://{quote_plus(user)}:{quote_plus(password)}"
        f"@{host}:{port}/{dbname}"
    )


DATABASE_URL = _build_database_url()

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=int(os.getenv("SOCIAL_ANALYTICS_POOL_SIZE", "4")),
    max_overflow=int(os.getenv("SOCIAL_ANALYTICS_MAX_OVERFLOW", "4")),
)
