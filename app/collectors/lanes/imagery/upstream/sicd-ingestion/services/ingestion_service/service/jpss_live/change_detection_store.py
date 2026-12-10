"""Unified `change_detection` table in DuckDB (`data/nightlight.duckdb`) for both preset regions and user-drawn AOIs.

Provides idempotent schema migration + backfill from existing preset regions and `data/aoi_monitors.json`,
plus CRUD operations and GeoJSON Polygon [lng, lat] helpers.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).resolve().parents[2]))
DEFAULT_DB = Path(os.environ.get("JPSS_NIGHTLIGHT_DB", str(ROOT / "data" / "nightlight.duckdb")))
AOI_FILE = ROOT / "data" / "aoi_monitors.json"
_LOCK = threading.RLock()
_INITIALIZED = False

DDL = """
CREATE TABLE IF NOT EXISTS change_detection (
    id VARCHAR PRIMARY KEY,
    user_id VARCHAR NOT NULL DEFAULT 'default',
    name VARCHAR NOT NULL,
    type VARCHAR NOT NULL CHECK (type IN ('region', 'aoi')),
    parent_region_id VARCHAR,
    geometry_json VARCHAR NOT NULL,
    min_lng DOUBLE NOT NULL,
    min_lat DOUBLE NOT NULL,
    max_lng DOUBLE NOT NULL,
    max_lat DOUBLE NOT NULL,
    use_custom_aoi BOOLEAN NOT NULL DEFAULT FALSE,
    is_daily_monitor BOOLEAN NOT NULL DEFAULT FALSE,
    status VARCHAR NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused')),
    last_run_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cd_user_id ON change_detection (user_id);
CREATE INDEX IF NOT EXISTS idx_cd_type ON change_detection (type);
CREATE INDEX IF NOT EXISTS idx_cd_parent_region ON change_detection (parent_region_id);
CREATE INDEX IF NOT EXISTS idx_cd_daily_monitor ON change_detection (is_daily_monitor);
CREATE INDEX IF NOT EXISTS idx_cd_bbox ON change_detection (min_lng, min_lat, max_lng, max_lat);
"""


def _now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _conn(db_path: Path = DEFAULT_DB) -> duckdb.DuckDBPyConnection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(db_path))


def _bbox_geojson_from_center(lat: float, lon: float, radius_km: float = 20.0) -> tuple[dict[str, Any], tuple[float, float, float, float]]:
    d_lat = radius_km / 111.32
    d_lon = radius_km / (111.32 * max(0.1, math.cos(math.radians(lat))))
    s, n = round(lat - d_lat, 5), round(lat + d_lat, 5)
    w, e = round(lon - d_lon, 5), round(lon + d_lon, 5)
    ring = [[w, s], [e, s], [e, n], [w, n], [w, s]]
    return {"type": "Polygon", "coordinates": [ring]}, (w, s, e, n)


def latlngs_to_geojson(latlngs: list[list[float]]) -> tuple[dict[str, Any], tuple[float, float, float, float]]:
    """Convert [[lat, lon], ...] into a closed GeoJSON Polygon ([lng, lat] order) + (min_lng, min_lat, max_lng, max_lat)."""
    ring = [[round(float(p[1]), 5), round(float(p[0]), 5)] for p in latlngs]
    if ring and ring[0] != ring[-1]:
        ring.append(list(ring[0]))
    lons = [p[0] for p in ring]
    lats = [p[1] for p in ring]
    return {"type": "Polygon", "coordinates": [ring]}, (min(lons), min(lats), max(lons), max(lats))


def normalize_geometry(geom: dict[str, Any]) -> tuple[dict[str, Any], tuple[float, float, float, float]]:
    """Validate & close a GeoJSON Polygon ring and return (geojson, bbox)."""
    if not isinstance(geom, dict) or geom.get("type") != "Polygon":
        raise ValueError("geometry must be a GeoJSON Polygon")
    coords = geom.get("coordinates") or []
    if not coords or not isinstance(coords[0], list) or len(coords[0]) < 3:
        raise ValueError("Polygon must have at least 3 coordinates")
    ring = [[round(float(p[0]), 5), round(float(p[1]), 5)] for p in coords[0]]
    if ring[0] != ring[-1]:
        ring.append(list(ring[0]))
    lons = [p[0] for p in ring]
    lats = [p[1] for p in ring]
    return {"type": "Polygon", "coordinates": [ring]}, (min(lons), min(lats), max(lons), max(lats))


def _row_to_dict(row: tuple[Any, ...], cols: list[str]) -> dict[str, Any]:
    d = dict(zip(cols, row))
    geom = json.loads(d.pop("geometry_json"))
    d["geometry"] = geom
    d["bbox"] = [d["min_lng"], d["min_lat"], d["max_lng"], d["max_lat"]]
    for k in ("last_run_at", "created_at", "updated_at"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat(timespec="seconds") + "Z"
    return d


def _preset_regions() -> list[tuple[str, float, float]]:
    try:
        sp = str(ROOT / "tools")
        if sp not in sys.path:
            sys.path.insert(0, sp)
        import region_night_quality as rq
        return [(str(r[0]), float(r[1]), float(r[2])) for r in rq.REGIONS]
    except Exception:
        return []


def ensure_ready(db_path: Path = DEFAULT_DB) -> None:
    """Create the change_detection table, indexes, and backfill existing regions & AOIs once."""
    global _INITIALIZED
    with _LOCK:
        if _INITIALIZED and db_path == DEFAULT_DB:
            return
        con = _conn(db_path)
        try:
            con.execute(DDL)
            now = _now_utc()
            # Backfill preset regions
            for name, lat, lon in _preset_regions():
                rid = "reg-" + name.lower().replace(" ", "_")
                exists = con.execute("SELECT 1 FROM change_detection WHERE id = ?", [rid]).fetchone()
                if not exists:
                    geom, (min_lng, min_lat, max_lng, max_lat) = _bbox_geojson_from_center(lat, lon, 20.0)
                    con.execute(
                        """INSERT INTO change_detection
                           (id, user_id, name, type, parent_region_id, geometry_json,
                            min_lng, min_lat, max_lng, max_lat, use_custom_aoi, is_daily_monitor,
                            status, last_run_at, created_at, updated_at)
                           VALUES (?, 'default', ?, 'region', NULL, ?, ?, ?, ?, ?, FALSE, TRUE, 'active', NULL, ?, ?)""",
                        [rid, name, json.dumps(geom), min_lng, min_lat, max_lng, max_lat, now, now],
                    )
            # Backfill existing AOIs from data/aoi_monitors.json
            if AOI_FILE.is_file():
                try:
                    raw = json.loads(AOI_FILE.read_text(encoding="utf-8"))
                    for e in raw.get("aois", []):
                        aid = e.get("id")
                        poly = e.get("polygon") or []
                        if not aid or len(poly) < 3:
                            continue
                        exists = con.execute("SELECT 1 FROM change_detection WHERE id = ?", [aid]).fetchone()
                        if not exists:
                            geom, (min_lng, min_lat, max_lng, max_lat) = latlngs_to_geojson(poly)
                            nm = (e.get("name") or aid).strip()
                            con.execute(
                                """INSERT INTO change_detection
                                   (id, user_id, name, type, parent_region_id, geometry_json,
                                    min_lng, min_lat, max_lng, max_lat, use_custom_aoi, is_daily_monitor,
                                    status, last_run_at, created_at, updated_at)
                                   VALUES (?, 'default', ?, 'aoi', NULL, ?, ?, ?, ?, ?, TRUE, ?, 'active', NULL, ?, ?)""",
                                [aid, nm, json.dumps(geom), min_lng, min_lat, max_lng, max_lat, bool(e.get("monitor")), now, now],
                            )
                except Exception:
                    pass
            if db_path == DEFAULT_DB:
                _INITIALIZED = True
        finally:
            con.close()


def list_items(
    user_id: str | None = None,
    item_type: str | None = None,
    is_daily_monitor: bool | None = None,
    db_path: Path = DEFAULT_DB,
) -> list[dict[str, Any]]:
    ensure_ready(db_path)
    clauses, params = [], []
    if user_id:
        clauses.append("user_id = ?")
        params.append(user_id)
    if item_type:
        clauses.append("type = ?")
        params.append(item_type)
    if is_daily_monitor is not None:
        clauses.append("is_daily_monitor = ?")
        params.append(bool(is_daily_monitor))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with _LOCK:
        con = _conn(db_path)
        try:
            cur = con.execute(f"SELECT * FROM change_detection {where} ORDER BY type DESC, created_at ASC", params)
            cols = [d[0] for d in cur.description]
            return [_row_to_dict(r, cols) for r in cur.fetchall()]
        finally:
            con.close()


def get_item(item_id: str, db_path: Path = DEFAULT_DB) -> dict[str, Any] | None:
    ensure_ready(db_path)
    with _LOCK:
        con = _conn(db_path)
        try:
            cur = con.execute("SELECT * FROM change_detection WHERE id = ?", [item_id])
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return _row_to_dict(row, cols)
        finally:
            con.close()


def upsert_item(
    *,
    item_id: str | None = None,
    user_id: str = "default",
    name: str,
    item_type: str = "aoi",
    parent_region_id: str | None = None,
    geometry: dict[str, Any],
    use_custom_aoi: bool = True,
    is_daily_monitor: bool = False,
    status: str = "active",
    db_path: Path = DEFAULT_DB,
) -> dict[str, Any]:
    ensure_ready(db_path)
    clean_name = " ".join((name or "").split())
    if not clean_name:
        raise ValueError("Name is required")
    geom, (min_lng, min_lat, max_lng, max_lat) = normalize_geometry(geometry)
    aid = item_id or ("aoi-" + hashlib.sha1(json.dumps(geom).encode()).hexdigest()[:8])
    now = _now_utc()
    with _LOCK:
        con = _conn(db_path)
        try:
            dup = con.execute(
                "SELECT id FROM change_detection WHERE user_id = ? AND lower(name) = lower(?) AND id != ?",
                [user_id, clean_name, aid],
            ).fetchone()
            if dup:
                raise ValueError(f"The name '{clean_name}' is already used by another region or AOI.")
            cur = con.execute("SELECT 1 FROM change_detection WHERE id = ?", [aid]).fetchone()
            if cur:
                con.execute(
                    """UPDATE change_detection
                       SET name = ?, type = ?, parent_region_id = ?, geometry_json = ?,
                           min_lng = ?, min_lat = ?, max_lng = ?, max_lat = ?,
                           use_custom_aoi = ?, is_daily_monitor = ?, status = ?, updated_at = ?
                       WHERE id = ?""",
                    [clean_name, item_type, parent_region_id, json.dumps(geom),
                     min_lng, min_lat, max_lng, max_lat, bool(use_custom_aoi), bool(is_daily_monitor), status, now, aid],
                )
            else:
                con.execute(
                    """INSERT INTO change_detection
                       (id, user_id, name, type, parent_region_id, geometry_json,
                        min_lng, min_lat, max_lng, max_lat, use_custom_aoi, is_daily_monitor,
                        status, last_run_at, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)""",
                    [aid, user_id, clean_name, item_type, parent_region_id, json.dumps(geom),
                     min_lng, min_lat, max_lng, max_lat, bool(use_custom_aoi), bool(is_daily_monitor), status, now, now],
                )
        finally:
            con.close()
    return get_item(aid, db_path)  # type: ignore[return-value]


def update_item(item_id: str, patch: dict[str, Any], db_path: Path = DEFAULT_DB) -> dict[str, Any] | None:
    ensure_ready(db_path)
    existing = get_item(item_id, db_path)
    if not existing:
        return None
    name = " ".join((patch.get("name", existing["name"]) or "").split())
    if not name:
        raise ValueError("Name cannot be empty")
    geom = patch.get("geometry", existing["geometry"])
    geom_norm, (min_lng, min_lat, max_lng, max_lat) = normalize_geometry(geom)
    now = _now_utc()
    with _LOCK:
        con = _conn(db_path)
        try:
            dup = con.execute(
                "SELECT id FROM change_detection WHERE user_id = ? AND lower(name) = lower(?) AND id != ?",
                [existing["user_id"], name, item_id],
            ).fetchone()
            if dup:
                raise ValueError(f"The name '{name}' is already used.")
            con.execute(
                """UPDATE change_detection
                   SET name = ?, parent_region_id = ?, geometry_json = ?,
                       min_lng = ?, min_lat = ?, max_lng = ?, max_lat = ?,
                       use_custom_aoi = ?, is_daily_monitor = ?, status = ?, updated_at = ?
                   WHERE id = ?""",
                [
                    name,
                    patch.get("parent_region_id", existing["parent_region_id"]),
                    json.dumps(geom_norm),
                    min_lng, min_lat, max_lng, max_lat,
                    bool(patch.get("use_custom_aoi", existing["use_custom_aoi"])),
                    bool(patch.get("is_daily_monitor", existing["is_daily_monitor"])),
                    patch.get("status", existing["status"]),
                    now,
                    item_id,
                ],
            )
        finally:
            con.close()
    return get_item(item_id, db_path)


def delete_item(item_id: str, db_path: Path = DEFAULT_DB) -> bool:
    ensure_ready(db_path)
    with _LOCK:
        con = _conn(db_path)
        try:
            cur = con.execute("DELETE FROM change_detection WHERE id = ?", [item_id])
            return cur.rowcount > 0
        finally:
            con.close()
