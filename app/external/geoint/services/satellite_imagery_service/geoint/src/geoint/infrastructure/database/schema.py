"""Canonical DuckDB schema bootstrap."""
from pathlib import Path

from ...platform.master_db import ensure_master_runtime


def run_migrations(db_path: str) -> None:
    """Ensure the one production database exists.

    The previous multi-file migration dispatcher is intentionally gone. Every
    runtime caller now resolves to the same master file, so a fresh deployment
    cannot recreate legacy satellite, catalog, operations, or alerts DBs.
    """
    if db_path == ":memory:":
        return
    ensure_master_runtime(Path(db_path).expanduser())
