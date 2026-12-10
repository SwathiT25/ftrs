"""Isolated chat test deployment: no legacy startup DDL or background jobs.

The normal deployment keeps its existing entry point. Auth still uses the
existing database, credentials, and live permission checks; readiness is
validated read-only rather than bootstrapping or changing its schema.
"""
import asyncio
from contextlib import asynccontextmanager
import logging

logging.basicConfig(level=logging.INFO)

import unified_api
from app.config import NEWS_PG
from auth.deps import set_auth_ready
import psycopg2


def _validate_auth_schema():
    with psycopg2.connect(
        **NEWS_PG.as_dsn_kwargs(), connect_timeout=5,
        options="-c statement_timeout=5000 -c lock_timeout=2000",
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SELECT to_regclass('app_users'), to_regclass('login_sessions')")
            if not all(cursor.fetchone()):
                raise RuntimeError("Existing authentication schema is required")


@asynccontextmanager
async def _test_lifespan(_app):
    # Imports can install logger levels. Enforce the unified privacy gate after
    # imports, without changing logging in the existing deployment.
    for name, logger in logging.Logger.manager.loggerDict.items():
        if isinstance(logger, logging.Logger) and ("yukta" in name.lower()):
            logger.setLevel(logging.INFO)
    await asyncio.to_thread(_validate_auth_schema)
    set_auth_ready(True)
    from social_media_service.api import init_tracing
    init_tracing()
    logging.getLogger(__name__).info(
        "Unified chat test ready; legacy startup DDL and background schedulers disabled"
    )
    try:
        yield
    finally:
        set_auth_ready(False)


unified_api._lifespan_app.router.lifespan_context = _test_lifespan
app = unified_api.app
