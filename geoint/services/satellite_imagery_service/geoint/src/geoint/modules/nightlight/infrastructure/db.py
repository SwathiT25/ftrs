"""The night-light database: its own DuckDB file, apart from the medium-resolution operations database.

Night light and medium resolution share nothing but the login: different data, different tables, different lifetimes (a night-light backup or reset never touches a scan, and the other way
round). The file defaults to `nightlight.duckdb` beside the operations database (`GEOINT_NIGHTLIGHT_DB_PATH` overrides it). The schema is created on first use. Rows an earlier build kept
in the operations database are copied over once, only into tables that are still empty, and left in place (nothing is deleted from the old file).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

import duckdb

T = TypeVar("T")
log = logging.getLogger(__name__)

NIGHTLIGHT_DDL = """
CREATE TABLE IF NOT EXISTS nightlight_nights (
    night_date DATE NOT NULL, satellite VARCHAR NOT NULL, version VARCHAR NOT NULL, tif_path VARCHAR NOT NULL,
    granules INTEGER NOT NULL DEFAULT 0, valid_cells BIGINT NOT NULL DEFAULT 0, mean_radiance DOUBLE NOT NULL DEFAULT 0,
    west DOUBLE, south DOUBLE, east DOUBLE, north DOUBLE,
    display_png VARCHAR, cloud_png VARCHAR, quality_png VARCHAR, qa_path VARCHAR,
    registered_at TIMESTAMP NOT NULL,
    PRIMARY KEY (night_date, satellite)
);
CREATE TABLE IF NOT EXISTS nightlight_place_stats (
    location_id INTEGER NOT NULL, night_date DATE NOT NULL, satellite VARCHAR NOT NULL, version VARCHAR NOT NULL,
    observed_cells INTEGER NOT NULL, total_cells INTEGER NOT NULL,
    mean_radiance DOUBLE, median_radiance DOUBLE, p90_radiance DOUBLE, max_radiance DOUBLE, sum_radiance DOUBLE,
    low_cells INTEGER NOT NULL DEFAULT 0, average_cells INTEGER NOT NULL DEFAULT 0, high_cells INTEGER NOT NULL DEFAULT 0,
    computed_at TIMESTAMP NOT NULL,
    PRIMARY KEY (location_id, night_date, satellite)
);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_settings (setting_key VARCHAR PRIMARY KEY, setting_value VARCHAR NOT NULL);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_regions (
    region_id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, kind VARCHAR NOT NULL, geometry_json VARCHAR NOT NULL,
    center_lat DOUBLE NOT NULL, center_lon DOUBLE NOT NULL, watched BOOLEAN NOT NULL DEFAULT FALSE,
    created_by VARCHAR, created_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_runs (
    run_id VARCHAR PRIMARY KEY, night_date DATE NOT NULL, version VARCHAR, status VARCHAR NOT NULL,
    places_checked INTEGER NOT NULL DEFAULT 0, alerts_raised INTEGER NOT NULL DEFAULT 0, quiet BOOLEAN NOT NULL DEFAULT FALSE,
    error_message VARCHAR, started_at TIMESTAMP NOT NULL, finished_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_events (
    event_id VARCHAR PRIMARY KEY, run_id VARCHAR NOT NULL, location_id INTEGER NOT NULL, night_date DATE NOT NULL, rule VARCHAR NOT NULL,
    mean_radiance DOUBLE, baseline_radiance DOUBLE, change_percent DOUBLE, observed_percent DOUBLE, alert_id INTEGER, created_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_feedback (
    event_id VARCHAR PRIMARY KEY, location_id INTEGER NOT NULL, night_date DATE NOT NULL, rule VARCHAR NOT NULL,
    level VARCHAR NOT NULL, label VARCHAR NOT NULL, reason VARCHAR, note VARCHAR,
    change_percent DOUBLE, mean_radiance DOUBLE, baseline_radiance DOUBLE, observed_percent DOUBLE,
    reviewed_by VARCHAR, reviewed_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_calibrations (
    calibration_id VARCHAR PRIMARY KEY, created_at TIMESTAMP NOT NULL, created_by VARCHAR,
    sample_count INTEGER NOT NULL, confirmed_count INTEGER NOT NULL, rejected_count INTEGER NOT NULL,
    precision_before DOUBLE, precision_after DOUBLE,
    old_drop_percent DOUBLE NOT NULL, old_surge_percent DOUBLE NOT NULL, old_min_observed_percent DOUBLE NOT NULL,
    new_drop_percent DOUBLE NOT NULL, new_surge_percent DOUBLE NOT NULL, new_min_observed_percent DOUBLE NOT NULL,
    applied BOOLEAN NOT NULL DEFAULT FALSE, notes VARCHAR
);
CREATE TABLE IF NOT EXISTS nightlight_region_groups (
    group_id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, description VARCHAR, created_by VARCHAR, created_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS nightlight_region_group_members (
    group_id INTEGER NOT NULL, region_id INTEGER NOT NULL, PRIMARY KEY (group_id, region_id)
);
CREATE TABLE IF NOT EXISTS nightlight_user_regions (
    user_id VARCHAR NOT NULL, kind VARCHAR NOT NULL, ref_id INTEGER NOT NULL, granted_by VARCHAR, granted_at TIMESTAMP NOT NULL,
    PRIMARY KEY (user_id, kind, ref_id)
);
CREATE TABLE IF NOT EXISTS nightlight_manual_trends (
    target_key VARCHAR PRIMARY KEY, label VARCHAR, baseline_nw DOUBLE, slope_nw_per_day DOUBLE DEFAULT 0.0,
    altimetry_status VARCHAR NOT NULL DEFAULT 'absent', points_json VARCHAR NOT NULL DEFAULT '[]',
    notes VARCHAR, updated_by VARCHAR, updated_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS nightlight_reference_layers (
    name VARCHAR PRIMARY KEY, filename VARCHAR NOT NULL, geojson VARCHAR NOT NULL, updated_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nl_stats_region_night ON nightlight_place_stats (location_id, night_date);
CREATE INDEX IF NOT EXISTS idx_nl_events_region_night ON monitoring_nightlight_events (location_id, night_date);
CREATE INDEX IF NOT EXISTS idx_nl_feedback_region ON monitoring_nightlight_feedback (location_id, night_date);
CREATE INDEX IF NOT EXISTS idx_nl_nights_date ON nightlight_nights (night_date);
CREATE INDEX IF NOT EXISTS idx_nl_user_regions_user ON nightlight_user_regions (user_id);
"""
TABLES = ("nightlight_nights", "nightlight_place_stats", "monitoring_nightlight_settings", "monitoring_nightlight_regions", "monitoring_nightlight_runs", "monitoring_nightlight_events")

_LOCK = threading.RLock()
_READY: set[Path] = set()


def nightlight_db_path() -> Path:
    env = os.environ.get("GEOINT_NIGHTLIGHT_DB_PATH")
    if env:
        return Path(env).expanduser()
    from geoint.modules.medium_resolution.store.schema import ops_db_path

    return ops_db_path().with_name("nightlight.duckdb")


def _copy_from_operations(conn: Any) -> None:
    """One-time copy of rows an earlier build kept in the operations database (only into empty tables; never deletes there)."""
    from geoint.modules.medium_resolution.store.schema import with_ops_read

    empty = [t for t in TABLES if conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0]
    if not empty:
        return

    def read(c: Any) -> dict[str, tuple[list[str], list[tuple]]]:
        have = {r[0] for r in c.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        out: dict[str, tuple[list[str], list[tuple]]] = {}
        for t in empty:
            if t in have:
                cur = c.execute(f"SELECT * FROM {t}")
                out[t] = ([d[0] for d in cur.description], cur.fetchall())
        return out

    try:
        found = with_ops_read(read)
    except Exception:  # noqa: BLE001  the operations database is not reachable (a worker without it): start empty
        log.warning("night-light: could not read the old tables from the operations database; starting empty", exc_info=True)
        return
    for t, (cols, rows) in found.items():
        if rows:
            marks = ", ".join("?" for _ in cols)
            conn.executemany(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({marks})", rows)
            log.info("night-light: copied %d rows of %s from the operations database", len(rows), t)


def ensure_schema(path: Path | None = None) -> Path:
    target = (path or nightlight_db_path()).expanduser().resolve()
    with _LOCK:
        if target in _READY:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = duckdb.connect(str(target))
        try:
            conn.execute(NIGHTLIGHT_DDL)
            _copy_from_operations(conn)
            conn.commit()
        finally:
            conn.close()
        _READY.add(target)
    return target


# One kept connection per database file. Opening a DuckDB file costs ~100 ms and a history of 12 nights makes ~35 reads, so a connection per call made every region trend take seconds;
# a cursor on a kept connection costs ~1 ms. The connection is closed after IDLE_SECONDS without use (which also checkpoints it), so a backup or a maintenance script can open the file
# whenever the server is quiet. Every use is under _LOCK, one at a time, exactly as before.
IDLE_SECONDS = 20.0
_CONN: Any = None
_CONN_PATH: Path | None = None
_CONN_USED = 0.0
_REAPER: threading.Thread | None = None


def _connection(target: Path) -> Any:
    global _CONN, _CONN_PATH, _CONN_USED, _REAPER
    if _CONN is not None and _CONN_PATH != target:
        _close_connection()
    if _CONN is None:
        _CONN = duckdb.connect(str(target))
        _CONN_PATH = target
    _CONN_USED = time.monotonic()
    if _REAPER is None or not _REAPER.is_alive():
        _REAPER = threading.Thread(target=_reap, name="nightlight-db-idle", daemon=True)
        _REAPER.start()
    return _CONN


def _close_connection() -> None:
    global _CONN, _CONN_PATH
    if _CONN is not None:
        try:
            _CONN.close()
        except Exception:  # noqa: BLE001 - closing is best effort
            log.warning("night-light: could not close the database connection", exc_info=True)
    _CONN, _CONN_PATH = None, None


def _reap() -> None:
    while True:
        time.sleep(max(1.0, IDLE_SECONDS / 4))
        with _LOCK:
            if _CONN is None:
                return
            if time.monotonic() - _CONN_USED >= IDLE_SECONDS:
                _close_connection()
                return


def close_connection() -> None:
    """Close the kept connection now (a test, a backup, a shutdown)."""
    with _LOCK:
        _close_connection()


def nl_write(callback: Callable[[Any], T]) -> T:
    target = ensure_schema()
    with _LOCK:
        cur = _connection(target).cursor()
        try:
            result = callback(cur)
            cur.commit()
            return result
        finally:
            cur.close()


def nl_read(callback: Callable[[Any], T]) -> T:
    target = ensure_schema()
    with _LOCK:
        cur = _connection(target).cursor()
        try:
            return callback(cur)
        finally:
            cur.close()
