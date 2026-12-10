"""Copy a module's access data between stores (e.g. DuckDB -> PostgreSQL when the customer moves databases).

A byte-faithful table copy: password hashes, sessions and the hash-chained audit log keep
working unchanged, so after the switch the same ``ACCESS_PEPPER`` still authenticate everyone
and ``verify-audit`` still passes. The destination must be empty (a fresh schema), and the service must be stopped.
"""
from __future__ import annotations

from typing import Callable, Optional

from .db import Store
from .errors import ConfigurationError

# Parents before children (PostgreSQL enforces the foreign keys; DuckDB/SQLite copies are order-insensitive).
TABLE_ORDER = (
    "users", "snsf_links", "roles", "permissions", "role_permissions", "region_groups", "region_group_members", "user_roles",
    "role_grant_requests", "user_region_grants", "user_group_grants", "password_history",
    "one_time_tokens", "sessions", "snsf_sessions", "login_attempts", "service_accounts",
    "alert_reads", "audit_log", "audit_head", "audit_anchor", "kv",
)


def copy_store(src: Store, dst: Store, *, progress: Optional[Callable[[str], None]] = None) -> dict[str, int]:
    """Copy every access table from ``src`` into the empty ``dst`` (created/migrated first). Returns row counts."""
    if src.engine == dst.engine and src.path == dst.path and src.dsn == dst.dsn:
        raise ConfigurationError("source and destination are the same store")
    src.migrate()
    dst.migrate()
    counts: dict[str, int] = {}
    with dst.read() as d:
        occupied = [t for t in ("users", "roles", "audit_log") if int(d.scalar(f"SELECT COUNT(*) FROM {t}") or 0) > 0]
    if occupied:
        raise ConfigurationError(f"the destination store is not empty ({', '.join(occupied)} have rows); use a fresh database/schema")
    with src.read() as s, dst.tx() as d:
        for table in TABLE_ORDER:
            rows = s.query(f"SELECT * FROM {table}")
            counts[table] = len(rows)
            for row in rows:
                cols = list(row)
                d.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", [row[c] for c in cols])
            if progress:
                progress(f"{table}: {len(rows)} rows")
    return counts
