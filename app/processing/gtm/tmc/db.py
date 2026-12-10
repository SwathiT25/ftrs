"""Database access.

Two connection modes, deliberately distinct (same idea as Gdelt-Hybrid-Metrics/database/connection.py):
  * read_only() -- server-enforced read-only transaction; used for every statement touching raw.*.
  * connect()   -- read/write; callers must confine writes to the pipeline schema (tmc).
"""

import contextlib
import time

import psycopg
from psycopg.rows import dict_row

from config.settings import STATEMENT_TIMEOUT_MS, get_logger

log = get_logger("db")

# The database is reached through NAT; an idle timer silently drops quiet connections, which shows up
# as "server closed the connection unexpectedly" during long statements. Probe early.
KEEPALIVE = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 5}


@contextlib.contextmanager
def connect(dsn, autocommit=False):
    conn = psycopg.connect(dsn, autocommit=autocommit, row_factory=dict_row, **KEEPALIVE)
    try:
        if STATEMENT_TIMEOUT_MS:
            with conn.cursor() as cur:
                cur.execute(f"SET statement_timeout = {int(STATEMENT_TIMEOUT_MS)}")
            if not autocommit:
                conn.commit()
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def read_only(dsn):
    conn = psycopg.connect(dsn, row_factory=dict_row, **KEEPALIVE)
    try:
        conn.read_only = True
        yield conn
    finally:
        conn.close()


def fetch(dsn, sql, params=None):
    with read_only(dsn) as conn, conn.cursor() as cur:
        cur.execute(sql, params or None)    # empty params must be None, or a literal % in sql is parsed
        return cur.fetchall()


def fetch_one(dsn, sql, params=None):
    rows = fetch(dsn, sql, params)
    return rows[0] if rows else None


def execute(conn, sql, params=None, label=None):
    t0 = time.time()
    with conn.cursor() as cur:
        cur.execute(sql, params) if params is not None else cur.execute(sql)
        n = cur.rowcount
    if label:
        log.debug("%s: %s rows in %.1fs", label, f"{max(n, 0):,}", time.time() - t0)
    return n


def server_info(dsn):
    """Connection facts worth logging -- never includes the password."""
    return fetch_one(dsn, """
        SELECT current_database() AS db, current_user AS usr,
               inet_server_addr()::text AS host, inet_server_port() AS port,
               version() AS version""") or {}
