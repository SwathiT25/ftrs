"""Keep a monitored place in every table that must know it.

A place lives in three tables: ``monitoring_locations`` (+ its AOI) for scans, ``catalog_locations`` for the map and the timeline, and the canonical ``locations``
table that the chatbot reads and that results point at. ``api._add_location`` writes all three when a place is added; this module notices when one of them is
missing a place (a crash between the writes, a restored backup, a hand-edit) and repairs it, so a new place shows in both dashboards without anybody touching the
database. Idempotent, quick, and run at start-up and then at most once an hour by the scheduler.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from geoint.sdk.core.ops_schema import with_ops_read, with_ops_write

logger = logging.getLogger("geoint.fortress.places_sync")

_lock = threading.Lock()
_last_run = 0.0
INTERVAL_SECONDS = 3600.0


def _table(conn: Any, name: str) -> bool:
    return int(conn.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [name]).fetchone()[0]) > 0


def drift(conn: Any) -> dict[str, list[dict[str, Any]]]:
    """Active monitored places (never border blocks) that a table does not know. Reads only."""
    places = conn.execute(
        """SELECT l.location_id, l.location_name, a.center_lat, a.center_lon, a.radius_m
             FROM monitoring_locations l JOIN monitoring_location_aois a ON a.location_id = l.location_id AND a.active = true
            WHERE l.active = true AND COALESCE(l.source, '') <> 'border' ORDER BY l.location_id""").fetchall()
    known_catalog = {int(r[0]) for r in conn.execute("SELECT location_id FROM catalog_locations").fetchall()} if _table(conn, "catalog_locations") else None
    known_canonical = {int(r[0]) for r in conn.execute("SELECT location_id FROM locations").fetchall()} if _table(conn, "locations") else None
    out: dict[str, list[dict[str, Any]]] = {"missing_catalog": [], "missing_canonical": []}
    for location_id, name, lat, lon, radius in places:
        row = {"location_id": int(location_id), "location_name": name, "center_lat": lat, "center_lon": lon, "radius_m": radius}
        if known_catalog is not None and int(location_id) not in known_catalog:
            out["missing_catalog"].append(row)
        if known_canonical is not None and int(location_id) not in known_canonical:
            out["missing_canonical"].append(row)
    return out


def health() -> dict[str, int]:
    """Counts for the data summary: how many places a table is missing."""
    found = with_ops_read(drift)
    return {"places_missing_catalog": len(found["missing_catalog"]), "places_missing_canonical": len(found["missing_canonical"])}


def reconcile() -> dict[str, int]:
    """Repair whatever ``drift`` finds. Returns what was repaired."""
    from geoint.sdk.core.master_db import ensure_canonical_locations
    from geoint.sdk.core.mosaic_catalog import register_location

    found = with_ops_read(drift)
    repaired = {"catalog": 0, "canonical": 0}
    for row in found["missing_catalog"]:
        try:
            register_location(location_id=row["location_id"], name=row["location_name"], lat=row["center_lat"], lon=row["center_lon"], radius_m=row["radius_m"])
            repaired["catalog"] += 1
        except Exception:  # noqa: BLE001 - one place failing must not stop the others; the next round tries again
            logger.exception("Could not add place %s to the catalog", row["location_id"])
    if found["missing_canonical"]:
        try:
            repaired["canonical"] = int(with_ops_write(ensure_canonical_locations) or 0)
        except Exception:  # noqa: BLE001
            logger.exception("Could not add places to the canonical locations table")
    if repaired["catalog"] or repaired["canonical"]:
        logger.warning("Place sync repaired %s", repaired)
    return repaired


def reconcile_if_due(force: bool = False) -> dict[str, int] | None:
    """Called on every scheduler tick; does the work at most once an hour (and at start-up, the first time)."""
    global _last_run
    with _lock:
        if not force and time.time() - _last_run < INTERVAL_SECONDS:
            return None
        _last_run = time.time()
    return reconcile()
