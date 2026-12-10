"""Semantic analytics layer: curated, pre-joined tables for NL-to-SQL.

The LLM never sees the raw schema. It sees four small, documented tables whose
units are already converted and whose join/fan-out traps are already resolved:

  v_change_events   one row per completed change-detection run
  v_acquisitions    one row per (location, acquisition date) -- zoom levels deduplicated
  v_locations       one row per active monitored location
  v_region_groups   named bounding boxes ("Eastern Ladakh", "Bhutan border regions", ...)
  v_change_items    keyword-tagged change results and fixes (processing/region/scan/border/scn/fix)
  v_change_items    keyword-tagged change results and fixes (processing/region/scan/border/scn/fix)

Isolation: DuckDB refuses a read-only handle on a file this process already has
open read-write (see platform/database.py), so the tables are materialised into
a private in-memory database. That database is then locked down -- external
file/network access disabled, extensions frozen, configuration locked -- so
even a query that slipped past the SQL guard could only read these tables.
The snapshot is rebuilt after `ASSISTANT_SNAPSHOT_TTL_S` seconds.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional

import duckdb

from geoint.modules.assistant.infrastructure.config import DBConfig
from geoint.modules.assistant.domain.regions import _groups

logger = logging.getLogger(__name__)

SNAPSHOT_TTL_S = int(os.environ.get("ASSISTANT_SNAPSHOT_TTL_S", "300"))

# Tables copied from the master's geoint_* projection (SELECTs run there).
#
# One row per comparison (location, before_date, after_date). Most historical
# comparisons are stored twice -- the original run (model 'historical') and a
# 'preingested' copy with the same polygons but a stored area of 0 -- so rows
# are deduplicated per date pair, preferring a non-preingested run. Counting
# both doubled every total (the legacy templates still do).
#
# Changed area of the kept run: the sum of its 'change' polygons, falling back
# to the stored changed_area_sq_m when it has no polygons.
_TABLE_SQL: Dict[str, str] = {
    "v_change_events": """
        WITH shape_area AS (
            SELECT change_id,
                   SUM(CASE WHEN source_type = 'change' THEN area_sq_m ELSE 0 END) AS shapes_area_sq_m,
                   COUNT(*) FILTER (WHERE source_type = 'change')                  AS shape_count,
                   SUM(CASE WHEN source_type = 'cloud' THEN area_sq_m ELSE 0 END)  AS cloud_area_sq_m
            FROM geoint_feature_shapes
            WHERE change_id IS NOT NULL
            GROUP BY change_id
        ), loc_area AS (
            SELECT location_id, MAX(total_area_sq_m) AS max_area_sq_m FROM geoint_mosaics GROUP BY location_id
        ), ev AS (
            SELECT e.*, l.location_name, s.shape_count, s.cloud_area_sq_m,
                   CASE WHEN COALESCE(s.shape_count, 0) > 0 THEN s.shapes_area_sq_m
                        ELSE COALESCE(e.changed_area_sq_m, 0) END                   AS chg_sq_m,
                   COALESCE(NULLIF(e.valid_area_sq_m, 0), NULLIF(e.total_area_sq_m, 0),
                            la.max_area_sq_m)                                       AS denom_sq_m
            FROM geoint_change_events e
            JOIN geoint_locations l ON l.location_id = e.location_id
            LEFT JOIN shape_area s ON s.change_id = e.change_id
            LEFT JOIN loc_area la ON la.location_id = e.location_id
            WHERE e.status = 'completed'
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY e.location_id, e.before_date, e.after_date
                ORDER BY (e.model_name = 'preingested'), (chg_sq_m > 0) DESC, e.change_id DESC
            ) = 1
        )
        SELECT
            change_id,
            location_id,
            location_name,
            before_date,
            after_date,
            CAST(year(after_date) AS INTEGER)                            AS after_year,
            CAST(month(after_date) AS INTEGER)                           AS after_month,
            CAST(date_diff('day', before_date, after_date) AS INTEGER)   AS interval_days,
            ROUND(chg_sq_m / 1e6, 6)                                     AS changed_area_km2,
            ROUND(CASE WHEN COALESCE(changed_area_percent, 0) > 0 THEN changed_area_percent
                       WHEN chg_sq_m > 0 THEN chg_sq_m / NULLIF(denom_sq_m, 0) * 100
                       ELSE 0 END, 4)                                    AS changed_area_pct,
            ROUND(total_area_sq_m / 1e6, 4)                              AS total_area_km2,
            ROUND(valid_area_sq_m / 1e6, 4)                              AS valid_area_km2,
            ROUND(cloud_before_percent, 2)                               AS cloud_before_pct,
            ROUND(cloud_after_percent, 2)                                AS cloud_after_pct,
            ROUND(cloud_union_percent, 2)                                AS cloud_union_pct,
            ROUND(COALESCE(cloud_area_sq_m, 0) / 1e6, 6)                 AS cloud_area_km2,
            CAST(CASE WHEN COALESCE(feature_count, 0) > 0 THEN feature_count
                      ELSE COALESCE(shape_count, 0) END AS INTEGER)      AS feature_count,
            (chg_sq_m > 0)                                               AS has_change,
            model_name,
            source
        FROM ev
    """,
    "v_acquisitions": """
        SELECT
            m.location_id,
            l.location_name,
            m.acquisition_date,
            CAST(year(m.acquisition_date) AS INTEGER)  AS acq_year,
            CAST(month(m.acquisition_date) AS INTEGER) AS acq_month,
            CAST(COUNT(*) AS INTEGER)                  AS mosaic_count,
            ROUND(MAX(m.total_area_sq_m) / 1e6, 4)     AS area_km2
        FROM geoint_mosaics m
        JOIN geoint_locations l ON l.location_id = m.location_id
        GROUP BY m.location_id, l.location_name, m.acquisition_date
    """,
    "v_change_items": """
        SELECT item_id, keyword, owner, location_id, location_name, title, summary,
               parent_item_id, created_at,
               CASE WHEN geojson IS NOT NULL THEN true ELSE false END AS has_geojson,
               CASE WHEN artifact_path IS NOT NULL THEN true ELSE false END AS has_download
        FROM monitoring_change_items
    """,
    "v_change_items": """
        SELECT item_id, keyword, owner, location_id, location_name, title, summary,
               parent_item_id, created_at,
               CASE WHEN geojson IS NOT NULL THEN true ELSE false END AS has_geojson,
               CASE WHEN artifact_path IS NOT NULL THEN true ELSE false END AS has_download
        FROM monitoring_change_items
    """,
    "_loc_base": """
        SELECT l.location_id, l.location_name, l.center_lat, l.center_lon, l.radius_m,
               COALESCE(c.cloud_sq_m, 0) AS cloud_sq_m
        FROM geoint_locations l
        LEFT JOIN (SELECT location_id, SUM(coverage_sq_m) AS cloud_sq_m
                   FROM geoint_coverage GROUP BY location_id) c ON c.location_id = l.location_id
    """,
}

# Built inside the snapshot from the copied tables, so location totals use the
# exact same per-run area as v_change_events.
_DERIVED_SQL: Dict[str, str] = {
    "v_locations": """
        WITH acq AS (
            SELECT location_id, COUNT(*) AS n, MIN(acquisition_date) AS first_d,
                   MAX(acquisition_date) AS last_d, MAX(area_km2) AS area_km2
            FROM v_acquisitions GROUP BY location_id
        ), ev AS (
            SELECT location_id, COUNT(*) AS n, SUM(changed_area_km2) AS km2
            FROM v_change_events GROUP BY location_id
        )
        SELECT
            b.location_id,
            b.location_name,
            b.center_lat,
            b.center_lon,
            ROUND(b.radius_m / 1000.0, 3)                AS radius_km,
            CAST(COALESCE(a.n, 0) AS INTEGER)            AS acquisition_count,
            a.first_d                                    AS first_acquisition,
            a.last_d                                     AS latest_acquisition,
            a.area_km2                                   AS monitored_area_km2,
            CAST(COALESCE(ev.n, 0) AS INTEGER)           AS change_event_count,
            ROUND(COALESCE(ev.km2, 0), 6)                AS total_changed_km2,
            ROUND(b.cloud_sq_m / 1e6, 6)                 AS total_cloud_area_km2
        FROM _loc_base b
        LEFT JOIN acq a ON a.location_id = b.location_id
        LEFT JOIN ev ON ev.location_id = b.location_id
    """,
}

# Column documentation shown to the LLM. Keep in sync with _TABLE_SQL; the
# schema check in tests fails if a documented column is missing.
SCHEMA_DOC: Dict[str, Dict[str, str]] = {
    "v_change_events": {
        "_": "One row per change-detection comparison between two acquisitions of one location "
             "(duplicate stored runs of the same date pair are already merged).",
        "change_id": "Unique run id",
        "location_id": "Location id (join key)",
        "location_name": "Canonical location name",
        "before_date": "DATE of the earlier image (T1)",
        "after_date": "DATE of the later image (T2); use this for 'when' questions",
        "after_year": "INTEGER year of after_date",
        "after_month": "INTEGER month (1-12) of after_date",
        "interval_days": "Days between before_date and after_date",
        "changed_area_km2": "Detected changed area in km2 = sum of the run's change polygons (0 = no change)",
        "changed_area_pct": "Changed area as % of the valid (cloud-free) analysed area",
        "total_area_km2": "Analysed frame area in km2 (may be NULL for imported historical runs)",
        "valid_area_km2": "Cloud-free analysed area in km2 (may be NULL for imported historical runs)",
        "cloud_before_pct": "Cloud cover % in the T1 image",
        "cloud_after_pct": "Cloud cover % in the T2 image",
        "cloud_union_pct": "% of frame clouded in either image",
        "cloud_area_km2": "Cloud/snow area masked out in this run, km2",
        "feature_count": "Number of delineated change polygons",
        "has_change": "BOOLEAN, changed_area_km2 > 0",
        "model_name": "Change-detection model used",
        "source": "Storage pool of the run",
    },
    "v_acquisitions": {
        "_": "One row per location per imagery acquisition date (zoom levels already deduplicated).",
        "location_id": "Location id",
        "location_name": "Canonical location name",
        "acquisition_date": "DATE of the satellite pass",
        "acq_year": "INTEGER year",
        "acq_month": "INTEGER month (1-12)",
        "mosaic_count": "Number of stored mosaics for that date (one per zoom level)",
        "area_km2": "Mosaic footprint area in km2",
    },
    "v_locations": {
        "_": "One row per active monitored location (AOI).",
        "location_id": "Location id",
        "location_name": "Canonical location name",
        "center_lat": "AOI centre latitude (decimal degrees)",
        "center_lon": "AOI centre longitude (decimal degrees)",
        "radius_km": "AOI radius in km",
        "acquisition_count": "Number of distinct acquisition dates",
        "first_acquisition": "DATE of first acquisition",
        "latest_acquisition": "DATE of latest acquisition",
        "monitored_area_km2": "Monitored area in km2",
        "change_event_count": "Number of completed change-detection runs",
        "total_changed_km2": "Sum of changed_area_km2 over all runs",
        "total_cloud_area_km2": "Sum of cloud/snow area masked out over all runs, km2 (cloud coverage ranking)",
    },
    "v_region_groups": {
        "_": "Named geographic groups as lat/lon bounding boxes. Filter locations with "
             "center_lat BETWEEN min_lat AND max_lat AND center_lon BETWEEN min_lon AND max_lon.",
        "region_group": "Lower-case group name, e.g. 'eastern ladakh'",
        "min_lat": "", "max_lat": "", "min_lon": "", "max_lon": "",
    },
    "v_change_items": {
        "_": "One keyword-tagged change result or fix, newest first. Use keyword to identify the kind of work: "
             "'processing', 'region', 'scan', 'border', 'scn', or 'fix'. A fix points at its result via parent_item_id.",
        "item_id": "Unique id of the result or fix (used to download it)",
        "keyword": "Kind of item: processing, region, scan, border, scn or fix",
        "owner": "Person who produced the item (user:<email>, or 'local')",
        "location_id": "Monitored place id (join key, NULL for a place-independent result)",
        "location_name": "Name of the place, when one is attached",
        "title": "Short human title",
        "summary": "Plain-language summary of the result or fix",
        "parent_item_id": "For a fix, the item_id of the result it corrects",
        "created_at": "When the item was recorded (TIMESTAMP)",
        "has_geojson": "BOOLEAN, polygons are stored with this item",
        "has_download": "BOOLEAN, a downloadable artifact is attached",
    },
}

ALLOWED_TABLES = frozenset(SCHEMA_DOC)


@dataclass
class Snapshot:
    conn: duckdb.DuckDBPyConnection
    built_at: float
    as_of: str
    catalog_min: Optional[date]
    catalog_max: Optional[date]
    location_names: List[str]
    row_counts: Dict[str, int]

    def cursor(self) -> duckdb.DuckDBPyConnection:
        return self.conn.cursor()


def _read_master(sql: str) -> tuple[list, list]:
    """Run one SELECT on the process-shared master handle; returns (columns, rows)."""
    from geoint.platform.database import get_shared_duckdb, shared_duckdb_lock
    from geoint.platform.master_db import master_db_path

    db_path = str(master_db_path())
    with shared_duckdb_lock(db_path):
        cur = get_shared_duckdb(db_path, load_spatial=True, read_only=False).cursor()
        try:
            result = cur.execute(sql)
            cols = [d[0] for d in result.description]
            return cols, result.fetchall()
        finally:
            cur.close()


def _read_master_direct(db_path: str, sql: str) -> tuple[list, list]:
    """Fallback for CLI/tests when the platform shared handle is unavailable."""
    conn = duckdb.connect(db_path, read_only=True)
    try:
        result = conn.execute(sql)
        return [d[0] for d in result.description], result.fetchall()
    finally:
        conn.close()


def _materialise(mem: duckdb.DuckDBPyConnection, name: str, cols: list, rows: list) -> None:
    import pandas as pd

    frame = pd.DataFrame.from_records(rows, columns=cols)
    mem.register("_incoming", frame)
    try:
        mem.execute(f"CREATE TABLE {name} AS SELECT * FROM _incoming")
    finally:
        mem.unregister("_incoming")


def build_snapshot(db_config: DBConfig) -> Snapshot:
    t0 = time.time()
    mem = duckdb.connect(":memory:", config={
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
    })
    counts: Dict[str, int] = {}
    for name, sql in _TABLE_SQL.items():
        try:
            cols, rows = _read_master(sql)
        except Exception as exc:
            logger.info("Shared master handle unavailable (%s); reading %s directly", type(exc).__name__, name)
            cols, rows = _read_master_direct(db_config.db_path, sql)
        _materialise(mem, name, cols, rows)
        counts[name] = len(rows)
    for name, sql in _DERIVED_SQL.items():
        mem.execute(f"CREATE TABLE {name} AS {sql}")
        counts[name] = mem.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
    mem.execute("DROP TABLE _loc_base")
    counts.pop("_loc_base", None)

    groups = _groups()
    mem.execute("CREATE TABLE v_region_groups (region_group VARCHAR, min_lat DOUBLE, max_lat DOUBLE, "
                "min_lon DOUBLE, max_lon DOUBLE)")
    for gname, bbox in groups.items():
        mem.execute("INSERT INTO v_region_groups VALUES (?, ?, ?, ?, ?)",
                    [gname, bbox["min_lat"], bbox["max_lat"], bbox["min_lon"], bbox["max_lon"]])
    counts["v_region_groups"] = len(groups)

    bounds = mem.execute("SELECT MIN(acquisition_date), MAX(acquisition_date) FROM v_acquisitions").fetchone()
    names = [r[0] for r in mem.execute("SELECT location_name FROM v_locations ORDER BY location_name").fetchall()]

    # Lock down: after this, the connection can only read what is already in it.
    mem.execute("SET enable_external_access = false")
    mem.execute("SET memory_limit = '512MB'")
    mem.execute("SET threads = 2")
    mem.execute("SET lock_configuration = true")

    snap = Snapshot(
        conn=mem,
        built_at=time.time(),
        as_of=time.strftime("%Y-%m-%d %H:%M"),
        catalog_min=bounds[0],
        catalog_max=bounds[1],
        location_names=names,
        row_counts=counts,
    )
    logger.info("Analytics snapshot built in %.2fs: %s", time.time() - t0, counts)
    return snap


class SnapshotManager:
    """Process-wide holder; rebuilds lazily when the TTL has passed. A failed
    rebuild keeps serving the previous snapshot rather than failing queries."""

    def __init__(self, db_config: Optional[DBConfig] = None, ttl_s: int = SNAPSHOT_TTL_S):
        self.db_config = db_config or DBConfig()
        self.ttl_s = ttl_s
        self._snap: Optional[Snapshot] = None
        self._lock = threading.Lock()

    def get(self) -> Snapshot:
        snap = self._snap
        if snap is not None and time.time() - snap.built_at < self.ttl_s:
            return snap
        with self._lock:
            snap = self._snap
            if snap is not None and time.time() - snap.built_at < self.ttl_s:
                return snap
            try:
                new = build_snapshot(self.db_config)
            except Exception:
                if snap is None:
                    raise
                logger.exception("Analytics snapshot refresh failed; serving snapshot from %s", snap.as_of)
                snap.built_at = time.time()  # back off for one TTL before retrying
                return snap
            old, self._snap = self._snap, new
        if old is not None:
            try:
                old.conn.close()
            except Exception:
                pass
        return new

    def get_for_scope(self) -> Snapshot:
        """The snapshot the *current caller* may see: the global one for unrestricted callers, otherwise a
        location-filtered copy. NL-to-SQL, the schema prompt and the location list all come from this one object, so a
        restricted caller can never reach (or even learn the names of) locations outside their scope."""
        from geoint.sdk import scope

        base = self.get()
        allowed = scope.visible_locations()
        return base if allowed is None else _scoped_snapshot(base, allowed)

    def invalidate(self) -> None:
        with self._lock:
            if self._snap is not None:
                self._snap.built_at = 0.0


_manager: Optional[SnapshotManager] = None
_manager_lock = threading.Lock()


_SCOPED_SNAPSHOTS: "OrderedDict[tuple, tuple[float, float, Snapshot]]" = None  # initialised lazily below
_scoped_lock = threading.Lock()


def _scoped_snapshot(base: Snapshot, allowed: frozenset[int]) -> Snapshot:
    """A copy of ``base`` holding only rows of ``allowed`` locations (the three location-bearing tables); region
    aliases (``v_region_groups``) are static bounding boxes and are copied as-is. Cached per (scope, base build)."""
    global _SCOPED_SNAPSHOTS
    from collections import OrderedDict

    key = (tuple(sorted(int(i) for i in allowed)), base.built_at)
    with _scoped_lock:
        if _SCOPED_SNAPSHOTS is None:
            _SCOPED_SNAPSHOTS = OrderedDict()
        hit = _SCOPED_SNAPSHOTS.get(key)
        if hit is not None:
            _SCOPED_SNAPSHOTS.move_to_end(key)
            return hit[2]
    ids = ",".join(str(int(i)) for i in sorted(allowed)) or "NULL"
    mem = duckdb.connect(":memory:", config={"autoinstall_known_extensions": False, "autoload_known_extensions": False})
    counts: Dict[str, int] = {}
    src = base.cursor()
    try:
        for name in ("v_change_events", "v_acquisitions", "v_locations", "v_change_items"):
            res = src.execute(f"SELECT * FROM {name} WHERE location_id IN ({ids})")
            cols = [d[0] for d in res.description]
            rows = res.fetchall()
            _materialise(mem, name, cols, rows)
            counts[name] = len(rows)
        res = src.execute("SELECT * FROM v_region_groups")
        _materialise(mem, "v_region_groups", [d[0] for d in res.description], res.fetchall())
        counts["v_region_groups"] = mem.execute("SELECT COUNT(*) FROM v_region_groups").fetchone()[0]
    finally:
        src.close()
    bounds = mem.execute("SELECT MIN(acquisition_date), MAX(acquisition_date) FROM v_acquisitions").fetchone()
    names = [r[0] for r in mem.execute("SELECT location_name FROM v_locations ORDER BY location_name").fetchall()]
    mem.execute("SET enable_external_access = false")
    mem.execute("SET memory_limit = '256MB'")
    mem.execute("SET threads = 1")
    mem.execute("SET lock_configuration = true")
    scoped = Snapshot(conn=mem, built_at=base.built_at, as_of=base.as_of, catalog_min=bounds[0], catalog_max=bounds[1],
                      location_names=names, row_counts=counts)
    with _scoped_lock:
        _SCOPED_SNAPSHOTS[key] = (time.time(), base.built_at, scoped)
        while len(_SCOPED_SNAPSHOTS) > 16:
            _, (_, _, evicted) = _SCOPED_SNAPSHOTS.popitem(last=False)
            try:
                evicted.conn.close()
            except Exception:
                pass
    return scoped


def get_snapshot_manager(db_config: Optional[DBConfig] = None) -> SnapshotManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = SnapshotManager(db_config)
        return _manager


def schema_prompt(snap: Snapshot) -> str:
    """Compact schema documentation for the system prompt, with live row counts."""
    lines = []
    for table, cols in SCHEMA_DOC.items():
        lines.append(f"TABLE {table} ({snap.row_counts.get(table, '?')} rows) -- {cols['_']}")
        for col, doc in cols.items():
            if col == "_":
                continue
            lines.append(f"  {col}" + (f": {doc}" if doc else ""))
    return "\n".join(lines)


def describe_columns(snap: Snapshot) -> Dict[str, List[str]]:
    cur = snap.cursor()
    try:
        out: Dict[str, List[str]] = {}
        for table in ALLOWED_TABLES:
            out[table] = [r[0] for r in cur.execute(f"DESCRIBE {table}").fetchall()]
        return out
    finally:
        cur.close()


def as_jsonable(value: Any) -> Any:
    from decimal import Decimal

    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        return round(value, 6)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value
