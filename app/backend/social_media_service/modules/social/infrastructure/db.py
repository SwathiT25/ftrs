"""Read-only Postgres access for the query-time retrieval path, pooled since
retrieval now happens from concurrent tool calls / parallel subqueries.

Uses the same `social-media` role as ingestion for now (see architecture doc
open question about provisioning a dedicated read-only role). Every query
issued from this module must be a SELECT.
"""
import threading

import psycopg2
import psycopg2.extras as extras
import psycopg2.pool

from social_media_service.platform.config import PG

_pool_lock = threading.Lock()
_pool: psycopg2.pool.ThreadedConnectionPool | None = None


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=1, maxconn=16, **PG.as_dsn_kwargs()
                )
    return _pool


class PooledConnection:
    """Context manager that checks a connection out of the pool and back in,
    so callers can keep using `with get_connection() as conn:` / `conn.close()`
    idioms without caring that it's pooled underneath.
    """

    def __init__(self):
        self._pool = _get_pool()
        self._conn = self._pool.getconn()
        self._conn.set_session(readonly=True, autocommit=True)

    def cursor(self, *args, **kwargs):
        return self._conn.cursor(*args, **kwargs)

    def close(self):
        self._pool.putconn(self._conn)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def get_connection() -> PooledConnection:
    return PooledConnection()


def dict_cursor(conn):
    return conn.cursor(cursor_factory=extras.RealDictCursor)
