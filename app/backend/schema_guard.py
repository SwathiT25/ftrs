"""Alert-table schema guard: one source of truth for the renamed watermark columns and the mail-claim flag columns.

WHY. Several deployments share the same databases (the live app, teammates' test stacks, other servers). Older code has
no cross-process lock and a different window logic, so the same alert / digest / S2 alert is mailed once per copy.
Nothing in the database can stop an old process from sending, EXCEPT making its first query fail. Every scheduler
reads one control column before it searches or mails anything. This module renames that column. Code that knows both
names ("tolerant" code, everything in this repo) keeps working before and after the rename; older code fails on its
first query, logs an error and sends nothing.

TWO PARTS.
 * RENAMES: the control column each scheduler reads first. Applied by scripts/alert_schema_guard.py (apply / rollback).
 * FLAGS:   a claim column checked AFTER the report is generated and BEFORE the mail is sent. Whoever sets it first
            (one atomic UPDATE ... WHERE flag IS NULL) sends; everybody else skips.

The resolution helpers are pure (they take the set of existing columns), so they are tested without a database.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Iterable

# (database key, table, OLD name, NEW name). "news" = shaktidb_news, "gdelt" = the S2 database.
RENAMES = (
    ("news", "alert_sessions", "last_window_end", "window_watermark"),
    ("news", "digest_settings", "send_time", "send_at_local"),
    ("gdelt", "alerts.poller_state", "last_checked_bucket", "watermark_bucket"),
)

# (database key, table, column, sql type): additive, safe to create before the cut-over.
FLAGS = (
    ("news", "alert_session_runs", "mail_claimed_at", "TIMESTAMPTZ"),
    ("news", "alert_session_runs", "mail_claimed_by", "TEXT"),
    ("news", "digest_settings", "send_claimed_for", "TIMESTAMPTZ"),
    ("news", "digest_settings", "send_claimed_at", "TIMESTAMPTZ"),
    ("gdelt", "alerts.log", "mail_claimed_at", "TIMESTAMPTZ"),
)

CACHE_SECONDS = 15.0


def pick(existing: Iterable[str], old: str, new: str) -> str:
    """The name to use for a column that may have been renamed: the new name when the table has it, else the old one
    (also when the table could not be inspected, i.e. ``existing`` is empty: behave exactly like before the rename)."""
    cols = set(existing)
    return new if new in cols else old


def has_column(existing: Iterable[str], column: str) -> bool:
    return column in set(existing)


class ColumnCache:
    """Per-table column sets with a short TTL, so a rename done while the app runs is noticed within seconds.

    ``loader(table) -> iterable of column names`` does the actual inspection; a loader that raises yields an empty set
    (and is retried on the next call), which ``pick`` / ``has_column`` treat as "unknown, behave as before"."""

    def __init__(self, loader: Callable[[str], Iterable[str]], ttl: float = CACHE_SECONDS, clock=time.monotonic):
        self._loader, self._ttl, self._clock = loader, ttl, clock
        self._data: dict[str, tuple[float, frozenset]] = {}
        self._lock = threading.Lock()

    def columns(self, table: str) -> frozenset:
        now = self._clock()
        with self._lock:
            hit = self._data.get(table)
            if hit is not None and now - hit[0] < self._ttl:
                return hit[1]
        try:
            cols = frozenset(self._loader(table))
        except Exception:  # noqa: BLE001 -- inspection is best effort
            return frozenset()
        with self._lock:
            self._data[table] = (now, cols)
        return cols

    def invalidate(self) -> None:
        with self._lock:
            self._data.clear()

    def name(self, table: str, old: str, new: str) -> str:
        return pick(self.columns(table), old, new)

    def has(self, table: str, column: str) -> bool:
        return has_column(self.columns(table), column)


def alias_select(column_in_db: str, logical: str) -> str:
    """'window_watermark AS last_window_end' when the database name differs from the name the rest of the code uses."""
    return logical if column_in_db == logical else f"{column_in_db} AS {logical}"


def make_column_loader(get_pool: Callable, get_conn: Callable, release: Callable) -> Callable[[str], list]:
    """A ``ColumnCache`` loader over a store's own pool: ``get_pool()`` -> pool, ``get_conn(pool)`` -> live connection,
    ``release(pool, conn)``. Shared by every store that reads a renamed column (alert sessions, daily digest)."""
    def load(table: str) -> list:
        pool = get_pool()
        conn = get_conn(pool)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = %s", (table,))
                return [r[0] for r in cur.fetchall()]
        finally:
            conn.rollback()
            release(pool, conn)
    return load


def schema_retry(cache: "ColumnCache"):
    """Decorator factory. A rename done while the process runs makes one statement fail with 'column does not exist':
    refresh what we know about the tables (``cache.invalidate()``) and run the function once more. Only wrap functions
    that are safe to repeat (each opens its own connection and rolls back / commits on its own)."""
    import functools

    import psycopg2.errors

    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except psycopg2.errors.UndefinedColumn:
                cache.invalidate()
                return fn(*args, **kwargs)
        return wrapper
    return decorate
