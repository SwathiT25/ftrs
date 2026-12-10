"""Postgres helpers: read-only queries by default, plus opt-in DDL and write helpers for labelling."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Optional, Sequence

import psycopg2
import psycopg2.extensions
from psycopg2 import sql
from psycopg2.extras import execute_batch

from .config import PG


@contextmanager
def read_only_snapshot() -> Iterator[tuple[psycopg2.extensions.connection, psycopg2.extensions.cursor, datetime]]:
    """Open a REPEATABLE READ, read-only connection and yield (conn, cur, snapshot_ts).

    Always ROLLBACKs on exit — never commits.
    """
    conn = psycopg2.connect(
        host=PG["host"],
        port=PG["port"],
        user=PG["user"],
        password=PG["password"],
        dbname=PG["dbname"],
        connect_timeout=PG["connect_timeout"],
    )
    conn.set_session(readonly=True, autocommit=False)
    cur = conn.cursor()
    try:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;")
        # Belt-and-suspenders: session already readonly, reinforce at DB level if supported
        try:
            cur.execute("SET default_transaction_read_only = on;")
        except Exception:
            pass
        snapshot_ts = datetime.now(timezone.utc)
        yield conn, cur, snapshot_ts
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        cur.close()
        conn.close()


@contextmanager
def write_connection() -> Iterator[tuple[psycopg2.extensions.connection, psycopg2.extensions.cursor, datetime]]:
    """Open a read-write connection that commits on exit and rolls back on error."""
    conn = psycopg2.connect(
        host=PG["host"],
        port=PG["port"],
        user=PG["user"],
        password=PG["password"],
        dbname=PG["dbname"],
        connect_timeout=PG["connect_timeout"],
    )
    conn.set_session(readonly=False, autocommit=False)
    cur = conn.cursor()
    ts = datetime.now(timezone.utc)
    try:
        yield conn, cur, ts
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def ensure_topic_columns(table: str) -> None:
    """Create 'topic' and 'subtopic' columns on `table` if they do not exist."""
    query = sql.SQL(
        "ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS topic TEXT, ADD COLUMN IF NOT EXISTS subtopic TEXT;"
    ).format(tbl=sql.Identifier(table))
    with write_connection() as (conn, cur, _):
        cur.execute(query)


def update_post_labels(table: str, id_col: str, records: list[tuple[Optional[str], Optional[str], Any]]) -> int:
    """Batch update topic and subtopic for given records: [(topic, subtopic, post_id), ...]."""
    if not records:
        return 0
    query = sql.SQL(
        "UPDATE {tbl} SET topic = %s, subtopic = %s WHERE {id_col} = %s;"
    ).format(tbl=sql.Identifier(table), id_col=sql.Identifier(id_col))
    with write_connection() as (conn, cur, _):
        execute_batch(cur, query, records, page_size=200)
    return len(records)


def q(cur, sql: str, params: Optional[Sequence[Any]] = None) -> tuple[list[str], list[tuple]]:
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description] if cur.description else []
    rows = cur.fetchall()
    return cols, rows


def q1(cur, sql: str, params: Optional[Sequence[Any]] = None) -> Optional[tuple]:
    cur.execute(sql, params)
    return cur.fetchone()
