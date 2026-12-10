"""Database access for the hybrid build.

Two connection modes, deliberately distinct:
  * connect()      -- read/write, but ONLY ever used against the hybrid_metrics schema.
  * read_only()    -- an explicitly read-only transaction, used for every statement that
                      touches raw.*, ref.* or the Set 1 metrics.* baseline. The read-only
                      flag is set on the connection, so a coding mistake that tried to
                      write to a source table fails at the database rather than corrupting
                      someone else's data.
"""

import contextlib
import time

import psycopg
from psycopg.rows import dict_row

from tmc.metrics.hybrid.hsettings import STATEMENT_TIMEOUT_MS, get_logger

log = get_logger("db")

# TCP keepalives, on every connection this project opens.
#
# Build statements legitimately run for minutes with no traffic on the socket. The database
# here is reached through NAT (the server reports an RFC1918 address), and a NAT/firewall
# idle timer silently drops a connection that goes quiet -- which surfaces as
# "server closed the connection unexpectedly" partway through a long statement.
#
# Worse, the SERVER does not notice: it keeps executing the orphaned statement and keeps its
# locks, so the next run's DROP TABLE blocks behind a query whose client is already gone.
# Both failures were observed during development before these were added.
KEEPALIVE = {
    "keepalives": 1,
    "keepalives_idle": 30,      # start probing after 30s of silence
    "keepalives_interval": 10,  # probe every 10s
    "keepalives_count": 5,      # give up after 5 failed probes
}


@contextlib.contextmanager
def connect(dsn, autocommit=False):
    """Read/write connection. Callers must confine writes to hybrid_metrics.*."""
    conn = psycopg.connect(dsn, autocommit=autocommit, **KEEPALIVE)
    try:
        with conn.cursor() as cur:                       # [tmc port] GDELT timestamps are UTC: never parse them in another zone
            cur.execute("SET TIME ZONE 'UTC'")
            cur.execute("SET idle_in_transaction_session_timeout = 0")
        if not autocommit:
            conn.commit()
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
    """Read-only connection: enforced by the server, not by convention."""
    conn = psycopg.connect(dsn, row_factory=dict_row, **KEEPALIVE)
    try:
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")
            cur.execute("SET idle_in_transaction_session_timeout = 0")
        conn.commit()
        conn.read_only = True
        yield conn
    finally:
        conn.close()


def fetch(dsn, sql, params=()):
    """One read-only SELECT, returned as a list of dicts."""
    with read_only(dsn) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_one(dsn, sql, params=()):
    rows = fetch(dsn, sql, params)
    return rows[0] if rows else None


def execute(conn, sql, params=None, label=None):
    """Run one statement on an open read/write connection, logging duration and rowcount."""
    t0 = time.time()
    with conn.cursor() as cur:
        cur.execute(sql, params) if params is not None else cur.execute(sql)
        n = cur.rowcount
    if label:
        log.debug("%s: %s rows in %.1fs", label, f"{max(n, 0):,}", time.time() - t0)
    return n


def table_exists(dsn, qualified_name):
    row = fetch_one(dsn, "SELECT to_regclass(%s) AS t", (qualified_name,))
    return bool(row and row["t"])


def server_info(dsn):
    """Connection facts worth logging at build start -- never includes the password."""
    row = fetch_one(dsn, """
        SELECT current_database() AS db, current_user AS usr,
               inet_server_addr()::text AS host, inet_server_port() AS port,
               version() AS version
    """)
    return row or {}
