"""Host services a customer module may use: the stable seam to GeoInt's engine layer.

A customer module imports **only** ``geoint.sdk``. Everything it needs from the host (settings,
the shared DuckDB handle and its lock, the operations database, a few engine entry points) is exposed here as
thin, lazily-importing functions, so the engines can move or be refactored without touching any customer.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, ContextManager, Optional, TypeVar

T = TypeVar("T")


def settings() -> Any:
    from ..platform.config import get_settings

    return get_settings()


# ----------------------------------------------------------------------------------------- DuckDB
def master_db_path() -> Path:
    from ..platform.master_db import master_db_path as _path

    return _path()


def ops_db_path() -> Path:
    """The operations database (scan runs, locations, settings). Defaults to the master DuckDB."""
    from geoint.modules.medium_resolution.store.schema import ops_db_path as _path

    return _path()


def get_shared_duckdb(db_path: str, load_spatial: bool = True, read_only: bool = False) -> Any:
    from ..platform.database import get_shared_duckdb as _get

    return _get(db_path, load_spatial=load_spatial, read_only=read_only)


def shared_duckdb_lock(db_path: "str | Path") -> Any:
    from ..platform.database import shared_duckdb_lock as _lock

    return _lock(db_path)


def locked_shared_duckdb(db_path: "str | Path") -> ContextManager[None]:
    from ..platform.database import locked_shared_duckdb as _locked

    return _locked(db_path)


def connect_duckdb(db_path: "str | Path | None" = None, read_only: bool = False, load_spatial: bool = True, guarded: bool = True) -> Any:
    from ..platform.database import connect_duckdb as _connect

    return _connect(db_path, read_only=read_only, load_spatial=load_spatial, guarded=guarded)


def ops_lock(path: "str | Path") -> ContextManager[None]:
    from geoint.modules.medium_resolution.store.schema import ops_lock as _lock

    return _lock(path)


def ops_read(callback: Callable[[Any], T], path: "Path | None" = None) -> T:
    from geoint.modules.medium_resolution.store.schema import with_ops_read

    return with_ops_read(callback, path)


def ops_write(callback: Callable[[Any], T], path: "Path | None" = None) -> T:
    from geoint.modules.medium_resolution.store.schema import with_ops_write

    return with_ops_write(callback, path)


def nightlight_read(callback: Callable[[Any], T]) -> T:
    """Read from the night-light database (its own DuckDB file, apart from the operations database)."""
    from geoint.modules.nightlight.infrastructure.db import nl_read

    return nl_read(callback)


def nightlight_write(callback: Callable[[Any], T]) -> T:
    """Write to the night-light database (one transaction)."""
    from geoint.modules.nightlight.infrastructure.db import nl_write

    return nl_write(callback)


def mosaic_file_date(path: Any) -> "Any":
    """The date in a mosaic file name (``mosaic_YYYY-MM-DD_...``) or ``None``: the date people see on the NAS."""
    from ..platform.mosaic_dates import file_date

    return file_date(path)


def drop_phantom_mosaic_rows(rows: "list[dict[str, Any]]") -> "list[dict[str, Any]]":
    """Remove catalogue rows that only alias a picture already held under the date in its file name (one picture, one date)."""
    from ..platform.mosaic_dates import drop_phantom_rows

    return drop_phantom_rows(rows)


def backfill_border_clouds() -> "dict[str, int]":
    """Store the cloud outlines of border results made before they were kept in the database (idempotent)."""
    from geoint.modules.imagery.cloud_store.nas import backfill_border_clouds as _b

    return _b()


def ensure_canonical_locations(conn: Any) -> int:
    """Make every screen-added place known to the canonical ``locations`` table (the chatbot and the result storage need it); inside the caller's write transaction, idempotent."""
    from ..platform.master_db import ensure_canonical_locations as _ensure

    return _ensure(conn)


def scan_busy() -> "dict[str, Any] | None":
    """The currently queued/running scan run (``{run_id, status}``) or ``None``."""
    def read(conn: Any):
        row = conn.execute("SELECT run_id, status FROM monitoring_scan_runs WHERE status IN ('queued', 'running') ORDER BY scheduled_for_utc DESC LIMIT 1").fetchone()
        return {"run_id": row[0], "status": row[1]} if row else None

    return ops_read(read)


def alerts_connect(read_only: bool = True) -> Any:
    from geoint.modules.medium_resolution.alerts import evaluator as alerts

    return alerts._connect(read_only=read_only)


# --------------------------------------------------------------------------------- engine entry points
def run_migrations(db_path: str) -> Any:
    from ..infrastructure.database.schema import run_migrations as _run

    return _run(db_path)


def sync_canonical_change_run(*args: Any, **kwargs: Any) -> Any:
    from ..platform.master_db import sync_canonical_change_run as _sync

    return _sync(*args, **kwargs)


def normalize_mosaic_to_aoi(*args: Any, **kwargs: Any) -> Any:
    from geoint.modules.imagery.infrastructure.planet_adapter import normalize_mosaic_to_aoi as _n

    return _n(*args, **kwargs)
