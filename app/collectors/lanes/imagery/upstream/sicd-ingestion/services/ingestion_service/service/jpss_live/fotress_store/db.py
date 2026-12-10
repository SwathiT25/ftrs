"""The night-light database: its own DuckDB file (`nightlight.duckdb`), the same tables as Fotress's geoint night-light module (copied DDL), standalone.

The file is `$JPSS_NIGHTLIGHT_DB`, or `<project>/data/nightlight.duckdb`. The schema is created on first use. One connection is kept per file and closed after IDLE_SECONDS without use
(which checkpoints it), so a backup or a script can open the file whenever the ui is quiet; every use is under one lock, one at a time.
Needs the `duckdb` package (it is not in every environment: `enabled()` callers should expect an ImportError with a plain message)."""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")
log = logging.getLogger(__name__)

NIGHTLIGHT_DDL = """
CREATE TABLE IF NOT EXISTS nightlight_nights (
    night_date DATE NOT NULL, satellite VARCHAR NOT NULL, version VARCHAR NOT NULL, tif_path VARCHAR NOT NULL,
    granules INTEGER NOT NULL DEFAULT 0, valid_cells BIGINT NOT NULL DEFAULT 0, mean_radiance DOUBLE NOT NULL DEFAULT 0,
    west DOUBLE, south DOUBLE, east DOUBLE, north DOUBLE,
    display_png VARCHAR, cloud_png VARCHAR, quality_png VARCHAR, qa_path VARCHAR, registered_at TIMESTAMP NOT NULL,
    PRIMARY KEY (night_date, satellite)
);
CREATE INDEX IF NOT EXISTS idx_nl_nights_date ON nightlight_nights (night_date);

-- Watching: what Fotress calls "places". Same table names and columns as Fotress's night-light module (see ops DDL in db.py there), trimmed to what a single-team ui needs.
-- Not ported on purpose (multi-user / reporting extras): nightlight_region_groups(+_members), nightlight_user_regions, nightlight_manual_trends, nightlight_reference_layers,
-- monitoring_nightlight_calibrations (here a calibration is only a recommendation computed from the feedback, never stored).
CREATE SEQUENCE IF NOT EXISTS nl_region_seq START 1;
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
    region_id INTEGER PRIMARY KEY DEFAULT nextval('nl_region_seq'), name VARCHAR NOT NULL, kind VARCHAR NOT NULL, geometry_json VARCHAR NOT NULL,
    center_lat DOUBLE NOT NULL, center_lon DOUBLE NOT NULL, watched BOOLEAN NOT NULL DEFAULT FALSE,
    created_by VARCHAR, created_at TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_runs (
    run_id VARCHAR PRIMARY KEY, night_date DATE NOT NULL, version VARCHAR, status VARCHAR NOT NULL,
    places_checked INTEGER NOT NULL DEFAULT 0, alerts_raised INTEGER NOT NULL DEFAULT 0, quiet BOOLEAN NOT NULL DEFAULT FALSE,
    error_message VARCHAR, started_at TIMESTAMP NOT NULL, finished_at TIMESTAMP
);
-- event_id is "<region>-<night>-<rule>": one event per place, night and rule, so a night judged twice never raises twice. level / message are added here (Fotress computes them on read).
CREATE TABLE IF NOT EXISTS monitoring_nightlight_events (
    event_id VARCHAR PRIMARY KEY, run_id VARCHAR NOT NULL, location_id INTEGER NOT NULL, night_date DATE NOT NULL, rule VARCHAR NOT NULL,
    mean_radiance DOUBLE, baseline_radiance DOUBLE, change_percent DOUBLE, observed_percent DOUBLE, alert_id INTEGER, created_at TIMESTAMP NOT NULL,
    level VARCHAR, message VARCHAR
);
CREATE TABLE IF NOT EXISTS monitoring_nightlight_feedback (
    event_id VARCHAR PRIMARY KEY, location_id INTEGER NOT NULL, night_date DATE NOT NULL, rule VARCHAR NOT NULL,
    level VARCHAR NOT NULL, label VARCHAR NOT NULL, reason VARCHAR, note VARCHAR,
    change_percent DOUBLE, mean_radiance DOUBLE, baseline_radiance DOUBLE, observed_percent DOUBLE,
    reviewed_by VARCHAR, reviewed_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nl_stats_region_night ON nightlight_place_stats (location_id, night_date);
CREATE INDEX IF NOT EXISTS idx_nl_events_region_night ON monitoring_nightlight_events (location_id, night_date);
CREATE INDEX IF NOT EXISTS idx_nl_feedback_region ON monitoring_nightlight_feedback (location_id, night_date);
"""

_LOCK = threading.RLock()
_READY: set[Path] = set()
IDLE_SECONDS = 20.0
_CONN: Any = None
_CONN_PATH: Path | None = None
_CONN_USED = 0.0
_REAPER: threading.Thread | None = None


def _duckdb():
    try:
        import duckdb
    except ImportError as exc:  # noqa: BLE001
        raise ImportError("the Fotress night-light database needs the 'duckdb' package (pip install duckdb) in the environment that runs the ui") from exc
    return duckdb


def nightlight_db_path() -> Path:
    env = os.environ.get("JPSS_NIGHTLIGHT_DB")
    if env:
        return Path(env).expanduser()
    root = Path(os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).resolve().parents[3]))
    return root / "data" / "nightlight.duckdb"


def ensure_schema(path: Path | None = None) -> Path:
    target = (path or nightlight_db_path()).expanduser().resolve()
    with _LOCK:
        if target in _READY and target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = _duckdb().connect(str(target))
        try:
            conn.execute(NIGHTLIGHT_DDL)
            conn.commit()
        finally:
            conn.close()
        _READY.add(target)
    return target


def _connection(target: Path) -> Any:
    global _CONN, _CONN_PATH, _CONN_USED, _REAPER
    if _CONN is not None and _CONN_PATH != target:
        _close_connection()
    if _CONN is None:
        _CONN = _duckdb().connect(str(target))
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
        _READY.clear()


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


def init() -> Path:
    """Create the database file and its tables when they are not there (nothing is changed when they are). Returns the path."""
    return ensure_schema()
