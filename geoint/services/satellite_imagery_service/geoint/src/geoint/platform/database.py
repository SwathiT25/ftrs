"""Database access and guarded connections for DuckDB and spatial engines.

Provides safe, read-only and guarded read-write DuckDB connection factories
with automatic spatial extension installation/loading and misuse protection.
"""

from __future__ import annotations

import logging
import os
import re
import time
import contextlib
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional

import duckdb
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from .config import get_settings
from .errors import DependencyError, ProtectedTableWriteError

logger = logging.getLogger(__name__)

# The satellite-data warehouse tables -- never mutated or deleted by the running app.
PROTECTED_TABLES = frozenset({
    "locations",
    "mosaics",
    "change_detection",
    "feature_shapes",
    "timeline_images_standard",
    "timeline_images_cloud",
    "cloud_shp",
})

_MUTATION_RE = re.compile(
    r"^\s*(UPDATE|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE|TRUNCATE\s+TABLE)"
    r"\s+(?:IF\s+EXISTS\s+)?[\"'`]?(\w+)",
    re.IGNORECASE,
)


def check_statement(sql: str) -> None:
    """Raise if `sql` is an UPDATE/ALTER/DELETE/DROP/TRUNCATE against a protected table."""
    match = _MUTATION_RE.match(sql)
    if match and match.group(2).lower() in PROTECTED_TABLES:
        raise ProtectedTableWriteError(
            f"Blocked {match.group(1).split()[0].upper()} against protected table "
            f"'{match.group(2)}' -- core satellite data is not writable by the app."
        )


class GuardedConnection:
    """Thin proxy over a DuckDB connection that runs every statement through
    ``check_statement`` before executing it."""

    def __init__(self, conn: duckdb.DuckDBPyConnection, query_lock: threading.RLock | None = None):
        self._conn = conn
        self._query_lock = query_lock
        self._lock_released = False

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        check_statement(sql)
        return self._conn.execute(sql, *args, **kwargs)

    def executemany(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        check_statement(sql)
        return self._conn.executemany(sql, *args, **kwargs)

    def close(self) -> None:
        try:
            self._conn.close()
        finally:
            if self._query_lock is not None and not self._lock_released:
                self._lock_released = True
                self._query_lock.release()

    def cursor(self) -> Any:
        return self._conn.cursor()

    def __enter__(self) -> "GuardedConnection":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


_master_connections: Dict[str, duckdb.DuckDBPyConnection] = {}
_master_lock = threading.Lock()
_master_query_locks: Dict[str, threading.RLock] = {}


def shared_duckdb_lock(db_path: str | Path) -> threading.RLock:
    """Return the process-wide lock for a shared DuckDB connection.

    DuckDB cursors created from one connection are not safe to execute from
    concurrent application threads. The file lock alone only serializes
    processes; this lock protects the in-process API, scheduler, and NAS
    ingestion threads from invalidating one another's shared connection.
    """
    key = str(Path(db_path).expanduser().resolve()) if str(db_path) != ":memory:" else ":memory:"
    with _master_lock:
        return _master_query_locks.setdefault(key, threading.RLock())


@contextlib.contextmanager
def locked_shared_duckdb(db_path: str | Path):
    lock = shared_duckdb_lock(db_path)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


def _duckdb_connect_with_retry(db_path: str, read_only: bool, max_retries: int = 5) -> duckdb.DuckDBPyConnection:
    last_exc = None
    for attempt in range(max_retries):
        try:
            return duckdb.connect(db_path, read_only=read_only)
        except Exception as exc:
            last_exc = exc
            if ("lock" in str(exc).lower() or "io error" in str(exc).lower()) and attempt < max_retries - 1:
                time.sleep(0.08 * (attempt + 1))
                continue
            break
    if last_exc:
        raise last_exc
    return duckdb.connect(db_path, read_only=read_only)


def get_shared_duckdb(db_path: str, load_spatial: bool = True, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Return one process-wide DuckDB connection for a database file with lock retry.

    DuckDB rejects opening the same file with mixed ``read_only`` settings in
    one process. Reusing one writable connection when possible keeps the
    warehouse readers compatible with the assistant and alert writers.
    """
    with _master_lock:
        key = db_path if db_path == ":memory:" else str(Path(db_path).expanduser().resolve())
        if key not in _master_connections:
            conn = None
            if not read_only:
                try:
                    conn = _duckdb_connect_with_retry(db_path, read_only=False, max_retries=4)
                except Exception as exc:
                    logger.warning("Opening %s read-write failed: %s; falling back to read-only with retry", db_path, exc)
            if conn is None:
                if read_only:
                    conn = _duckdb_connect_with_retry(db_path, read_only=True, max_retries=5)
                else:
                    # A write caller must never receive a read-only handle.
                    # The previous fallback made a transient lock look like a
                    # valid connection and deferred the failure until an
                    # INSERT/UPDATE much later in the request.
                    raise RuntimeError(f"Could not open DuckDB for writing: {db_path}")
            if load_spatial:
                try:
                    conn.execute("LOAD spatial;")
                except Exception:
                    try:
                        conn.execute("INSTALL spatial; LOAD spatial;")
                    except Exception as spatial_exc:
                        logger.debug("DuckDB spatial extension load skipped/failed: %s", spatial_exc)
            _master_connections[key] = conn
        return _master_connections[key]


def connect_duckdb(
    db_path: str | Path | None = None,
    read_only: bool = False,
    load_spatial: bool = True,
    guarded: bool = True,
) -> GuardedConnection | duckdb.DuckDBPyConnection:
    """Open a DuckDB cursor with automatic spatial extension loading and table guarding."""
    settings = get_settings()
    target_path = str(db_path or settings.mosaic_db_path)

    query_lock = shared_duckdb_lock(target_path)
    query_lock.acquire()
    try:
        master = get_shared_duckdb(target_path, load_spatial=load_spatial, read_only=read_only)
        cur = master.cursor()
    except Exception as exc:
        query_lock.release()
        logger.error("Failed to connect to DuckDB at %s: %s", target_path, exc)
        raise DependencyError(f"Could not connect to DuckDB at '{target_path}': {exc}") from exc

    if guarded:
        return GuardedConnection(cur, query_lock)
    query_lock.release()
    return cur


def guarded_connect(*args: Any, **kwargs: Any) -> GuardedConnection:
    """Drop-in replacement for duckdb.connect with mutation guarding and cursor sharing."""
    settings = get_settings()
    target_path = str(args[0]) if args else str(kwargs.get("database") or settings.mosaic_db_path)
    read_only = kwargs.get("read_only", False)
    # If in-memory, create standalone connection
    if target_path == ":memory:" or target_path == "":
        return GuardedConnection(duckdb.connect(*args, **kwargs))
    query_lock = shared_duckdb_lock(target_path)
    query_lock.acquire()
    try:
        master = get_shared_duckdb(target_path, load_spatial=False, read_only=read_only)
        return GuardedConnection(master.cursor(), query_lock)
    except Exception:
        query_lock.release()
        raise


_sql_engines: Dict[str, Engine] = {}


def get_sqlalchemy_engine(db_path: str | Path | None = None, read_only: bool = False) -> Engine:
    """Return a SQLAlchemy Engine for DuckDB using NullPool so file locks are freed immediately."""
    settings = get_settings()
    target_path = str(db_path or settings.mosaic_db_path)
    key = f"{target_path}:{read_only}"

    if key not in _sql_engines:
        url = f"duckdb:///{target_path}"
        _sql_engines[key] = create_engine(
            url,
            connect_args={"read_only": read_only},
            poolclass=NullPool,
        )
    return _sql_engines[key]
