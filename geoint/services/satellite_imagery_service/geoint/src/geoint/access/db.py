"""Store abstraction: one portable SQL dialect over DuckDB (default), SQLite and PostgreSQL.

* DuckDB: the access tables live in their own ``access`` schema inside the module's DuckDB database (the Fortress
  operations database by default), reached through the process-wide shared connection/lock that every other DuckDB
  user in the app already goes through. PostgreSQL is the planned migration target; the SQL stays portable so the
  move is a configuration change plus a data copy.

* SQL is written with ``?`` placeholders and portable types (TEXT/INTEGER); the PostgreSQL adapter rewrites
  the placeholders. Timestamps are ISO-8601 UTC strings, booleans are 0/1.
* ``tx()`` is re-entrant per thread (inner calls join the outer transaction), so a service method can wrap a
  change *and* its audit row in one atomic unit.
* The SQLite file and its directory are created private to the runtime user (0600/0700).
"""
from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from .errors import ConfigurationError

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_STATEMENT_SPLIT = re.compile(r";\s*\n")
_FK_CLAUSE = re.compile(r"\s+REFERENCES\s+\w+\s*\(\w+\)(\s+ON\s+DELETE\s+CASCADE)?", re.I)
_DML = re.compile(r"\s*(INSERT|UPDATE|DELETE)\b", re.I)
DUCKDB_SCHEMA = "access"


class Conn:
    """Thin wrapper giving both engines the same tiny API."""

    def __init__(self, raw: Any, dialect: str):
        self.raw = raw
        self.dialect = dialect

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.dialect == "postgres" else sql

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        if self.dialect == "duckdb":
            res = self.raw.execute(sql, list(params))
            if _DML.match(sql):  # DuckDB reports the affected row count as a one-row result
                row = res.fetchone()
                return int(row[0]) if row else 0
            return 0
        cur = self.raw.execute(self._sql(sql), tuple(params))
        try:
            return cur.rowcount
        finally:
            cur.close()

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        if self.dialect == "duckdb":
            res = self.raw.execute(sql, list(params))
            names = [d[0] for d in res.description]
            return [dict(zip(names, row)) for row in res.fetchall()]
        cur = self.raw.execute(self._sql(sql), tuple(params))
        try:
            rows = cur.fetchall()
        finally:
            cur.close()
        return [dict(r) for r in rows]

    def one(self, sql: str, params: Sequence[Any] = ()) -> Optional[dict[str, Any]]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = self.one(sql, params)
        return next(iter(row.values())) if row else None

    @property
    def for_update(self) -> str:
        return " FOR UPDATE" if self.dialect == "postgres" else ""


class Store:
    def __init__(self, engine: str, *, path: Optional[Path] = None, dsn: Optional[str] = None):
        self.engine = engine
        self.path = path
        self.dsn = dsn
        self._local = threading.local()
        self._migrate_lock = threading.Lock()
        if engine == "duckdb":
            if path is None:
                raise ConfigurationError("DuckDB access store requires a database path")
            path.parent.mkdir(parents=True, exist_ok=True)
        elif engine == "sqlite":
            if path is None:
                raise ConfigurationError("SQLite access store requires a path")
            path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(path.parent, 0o700)
        elif engine == "postgres":
            if not dsn:
                raise ConfigurationError("PostgreSQL access store requires GEOINT_ACCESS_DSN")
            try:
                import psycopg  # noqa: F401
            except Exception as exc:  # pragma: no cover
                raise ConfigurationError("psycopg is required for the PostgreSQL access store") from exc
        else:
            raise ConfigurationError(f"Unsupported access store engine {engine!r}")

    # ------------------------------------------------------------------ connections
    def _connect(self) -> Conn:
        if self.engine == "sqlite":
            raw = sqlite3.connect(str(self.path), timeout=30, isolation_level=None, check_same_thread=False)
            raw.row_factory = sqlite3.Row
            raw.execute("PRAGMA journal_mode=WAL")
            raw.execute("PRAGMA synchronous=FULL")
            raw.execute("PRAGMA foreign_keys=ON")
            raw.execute("PRAGMA busy_timeout=30000")
            for suffix in ("", "-wal", "-shm"):
                with contextlib.suppress(OSError):
                    os.chmod(str(self.path) + suffix, 0o600)
            return Conn(raw, "sqlite")
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row)
        return Conn(raw, "postgres")

    def _open_duckdb(self) -> tuple[Conn, Any]:
        """A cursor on the shared connection plus the held process-wide lock (released by the caller)."""
        from ..platform.database import get_shared_duckdb, shared_duckdb_lock

        lock = shared_duckdb_lock(self.path)
        lock.acquire()
        try:
            cur = get_shared_duckdb(str(self.path), load_spatial=False).cursor()
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {DUCKDB_SCHEMA}")
            cur.execute(f"SET schema = '{DUCKDB_SCHEMA}'")
        except BaseException:
            lock.release()
            raise
        return Conn(cur, "duckdb"), lock

    def _conn(self) -> Conn:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
            self._local.depth = 0
        return conn

    @contextlib.contextmanager
    def read(self) -> Iterator[Conn]:
        if self.engine == "duckdb":
            if getattr(self._local, "conn", None) is not None:  # inside an open read/transaction
                yield self._local.conn
                return
            conn, lock = self._open_duckdb()
            self._local.conn, self._local.depth = conn, 0
            try:
                yield conn
            finally:
                self._local.conn = None
                with contextlib.suppress(Exception):
                    conn.raw.close()
                lock.release()
            return
        yield self._conn()

    @contextlib.contextmanager
    def tx(self) -> Iterator[Conn]:
        if self.engine == "duckdb":
            with self._duckdb_tx() as c:
                yield c
            return
        conn = self._conn()
        if self._local.depth > 0:  # join the outer transaction
            self._local.depth += 1
            try:
                yield conn
            finally:
                self._local.depth -= 1
            return
        conn.raw.execute("BEGIN IMMEDIATE" if conn.dialect == "sqlite" else "BEGIN")
        self._local.depth = 1
        try:
            yield conn
        except BaseException as exc:
            self._local.depth = 0
            if isinstance(exc, Exception) and getattr(exc, "commit_tx", False):
                conn.raw.execute("COMMIT")      # the failure itself must be recorded (see AccessError.commit_tx)
            else:
                conn.raw.execute("ROLLBACK")
            raise
        else:
            self._local.depth = 0
            conn.raw.execute("COMMIT")

    @contextlib.contextmanager
    def _duckdb_tx(self) -> Iterator[Conn]:
        existing = getattr(self._local, "conn", None)
        if existing is not None and getattr(self._local, "depth", 0) > 0:  # join the outer transaction
            self._local.depth += 1
            try:
                yield existing
            finally:
                self._local.depth -= 1
            return
        if existing is not None:  # a read() is open on this thread: run the transaction on its cursor
            conn, lock, owned = existing, None, False
        else:
            (conn, lock), owned = self._open_duckdb(), True
        self._local.conn, self._local.depth = conn, 1
        conn.raw.execute("BEGIN TRANSACTION")
        try:
            yield conn
        except BaseException as exc:
            if isinstance(exc, Exception) and getattr(exc, "commit_tx", False):
                conn.raw.execute("COMMIT")      # the failure itself must be recorded (see AccessError.commit_tx)
            else:
                conn.raw.execute("ROLLBACK")
            raise
        else:
            conn.raw.execute("COMMIT")
        finally:
            self._local.depth = 0
            if owned:
                self._local.conn = None
                with contextlib.suppress(Exception):
                    conn.raw.close()
                lock.release()

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.raw.close()
            self._local.conn = None

    # ------------------------------------------------------------------ migrations
    def migrate(self) -> int:
        """Apply numbered migrations in order; returns the resulting schema version."""
        with self._migrate_lock:
            files = sorted(_MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
            with self.tx() as c:
                c.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
                current = c.scalar("SELECT MAX(version) FROM schema_version") or 0
                for f in files:
                    version = int(f.name[:4])
                    if version <= current:
                        continue
                    for stmt in _STATEMENT_SPLIT.split(f.read_text(encoding="utf-8")):
                        stmt = stmt.strip()
                        stmt = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip().rstrip(";")
                        if stmt and c.dialect == "duckdb":
                            stmt = _FK_CLAUSE.sub("", stmt)  # DuckDB has no ON DELETE CASCADE; the services delete children explicitly
                        if stmt:
                            c.execute(stmt)
                    c.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
                    current = version
                return int(current)

    # ------------------------------------------------------------------ backup (sqlite only)
    def restore_from(self, src: Path) -> int:
        """DuckDB only: replace the access tables' contents from a ``backup_to`` directory (service stopped)."""
        if self.engine != "duckdb":
            raise ConfigurationError("restore_from is only for the DuckDB store")
        files = sorted(src.glob("*.parquet"))
        if not files:
            raise ConfigurationError(f"{src} contains no access backup files")
        self.migrate()
        with self.tx() as c:
            known = {r["table_name"] for r in c.query("SELECT table_name FROM information_schema.tables WHERE table_schema = ?", (DUCKDB_SCHEMA,))}
            for f in files:
                if f.stem not in known:
                    raise ConfigurationError(f"backup table {f.stem!r} is not part of this schema")
            for f in files:
                path = str(f).replace("'", "''")
                c.execute(f"DELETE FROM {f.stem}")
                c.execute(f"INSERT INTO {f.stem} SELECT * FROM read_parquet('{path}')")
        return len(files)

    def backup_to(self, dest: Path) -> None:
        if self.engine == "duckdb":
            # One Parquet file per access table in the directory `dest` (the shared database also holds non-access
            # data, so a whole-file copy would be both huge and inconsistent while the app is writing).
            from ..platform.database import get_shared_duckdb, shared_duckdb_lock

            dest.mkdir(parents=True, exist_ok=True)
            with shared_duckdb_lock(self.path):
                cur = get_shared_duckdb(str(self.path), load_spatial=False).cursor()
                try:
                    tables = [r[0] for r in cur.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = ?", [DUCKDB_SCHEMA]).fetchall()]
                    for t in tables:
                        out = str(dest / f"{t}.parquet").replace("'", "''")
                        cur.execute(f"COPY {DUCKDB_SCHEMA}.{t} TO '{out}' (FORMAT PARQUET)")
                finally:
                    cur.close()
            return
        if self.engine != "sqlite":
            raise ConfigurationError("Online backup is built in for DuckDB and SQLite; use pg_dump for PostgreSQL")
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(str(self.path))
        try:
            out = sqlite3.connect(str(dest))
            try:
                src.backup(out)
            finally:
                out.close()
        finally:
            src.close()
        with contextlib.suppress(OSError):
            os.chmod(dest, 0o600)
