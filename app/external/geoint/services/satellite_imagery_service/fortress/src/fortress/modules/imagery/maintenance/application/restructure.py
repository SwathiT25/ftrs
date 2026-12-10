"""Pictures live in one read-write NAS folder, ``GeoInt/``: ``locations/`` (monitored places) and ``regions/<region>/`` (border corridors).

This file points the database at that layout. The pictures themselves were copied and moved on the NAS first (by the person deploying);
here only the stored paths are rewritten, once, in one transaction. It is safe to run on every start: when no stored path has an old prefix,
nothing happens.

Old prefix                                                  ->  new prefix
``<border root>/places/``                                   ->  ``<live root>/``                (the monitored places of the first NAS layout)
``<border root>/borders/<operation>_<id8>/``                ->  ``<border root>/<region>/``     (one folder per border region)
The ``<region>`` of an operation is ``roots.region_folder`` of its saved settings; an operation that cannot be found keeps ``unassigned``.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from geoint.sdk.core import roots

logger = logging.getLogger("geoint.fortress.restructure")

# (table, columns) that store a picture path (base tables only; ``geoint_mosaics`` is a view over ``mosaics``).
PATH_COLUMNS = [
    ("monitoring_imagery_runs", ["artifact_root"]),
    ("monitoring_imagery_tiles", ["file_path"]),
    ("catalog_mosaics", ["mosaic_path", "preview_path", "worldfile_path", "cog_path"]),
    ("mosaics", ["mosaic_path", "preview_path", "worldfile_path", "cog_path"]),
]


def _existing_columns(conn: Any, table: str, columns: list[str]) -> list[str]:
    have = {r[0] for r in conn.execute(
        "SELECT c.column_name FROM information_schema.columns c JOIN information_schema.tables t USING (table_schema, table_name) "
        "WHERE c.table_name = ? AND t.table_type = 'BASE TABLE'", [table]).fetchall()}
    return [c for c in columns if c in have]


def _old_operation_folders(conn: Any, border: str) -> list[str]:
    found: set[str] = set()
    start = len(border) + len("/borders/") + 1
    for table, columns in PATH_COLUMNS[:2]:
        for column in _existing_columns(conn, table, columns)[:1]:
            rows = conn.execute(f"SELECT DISTINCT split_part(substr({column}, {start}), '/', 1) FROM {table} WHERE {column} LIKE ?", [border + "/borders/%"]).fetchall()
            found.update(str(r[0]) for r in rows if r[0])
    return sorted(found)


def _stored_under(conn: Any, prefix: str) -> bool:
    for table, columns in PATH_COLUMNS:
        for column in _existing_columns(conn, table, columns):
            if conn.execute(f"SELECT 1 FROM {table} WHERE {column} LIKE ? LIMIT 1", [prefix + "%"]).fetchone():
                return True
    return False


def _region_for(conn: Any, operation_folder: str) -> str:
    """``<operation-name>_<id8>`` -> the region folder of that operation."""
    short = operation_folder.rsplit("_", 1)[-1]
    try:
        row = conn.execute("SELECT params_json, name, operation_id FROM fortress_operations WHERE operation_id LIKE ? LIMIT 1", [short + "%"]).fetchone()
    except Exception:  # noqa: BLE001
        row = None
    return roots.region_folder(row[0], row[1], row[2]) if row else roots.UNASSIGNED_GROUP


def plan(conn: Any, live: Path | None = None, border: Path | None = None) -> dict[str, str]:
    """Old path prefix -> new path prefix, for everything still stored in an old layout."""
    live_s, border_s = str(live or roots.live_root()), str(border or roots.border_root())
    moves: dict[str, str] = {}
    try:
        for folder in _old_operation_folders(conn, border_s):
            moves[f"{border_s}/borders/{folder}/"] = f"{border_s}/{_region_for(conn, folder)}/"
        if _stored_under(conn, f"{border_s}/places/"):
            moves[f"{border_s}/places/"] = f"{live_s}/"
    except Exception:  # noqa: BLE001 - tables not created yet
        return {}
    return moves


def migrate(conn: Any, live: Path | None = None, border: Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Rewrite the stored picture paths (inside the caller's write transaction). Returns ``{"prefixes": n, ...}``."""
    moves = plan(conn, live, border)
    result: dict[str, Any] = {"prefixes": len(moves), "dry_run": dry_run}
    if not moves or dry_run:
        return result
    for old, new in moves.items():
        for table, columns in PATH_COLUMNS:
            for column in _existing_columns(conn, table, columns):
                conn.execute(f"UPDATE {table} SET {column} = ? || substr({column}, {len(old) + 1}) WHERE {column} LIKE ?", [new, old + "%"])
    logger.info("Picture paths now follow the GeoInt/locations and GeoInt/regions layout: %s prefixes", len(moves))
    return result
