"""Trend analysis endpoints for change detection over time.

Provides endpoints to:
- Query trend data (changed area % over time for a location)
- Detect changepoints using PELT algorithm
- List all locations for region selection
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta
from typing import Any, Literal, Optional

import duckdb
import numpy as np
from fastapi import APIRouter, HTTPException, Query
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from geoint.platform.database import connect_duckdb
from geoint.platform.mosaic_catalog import catalog_changes, catalog_locations, catalog_mosaics

try:
    import ruptures as rpt
    HAS_RUPTURES = True
except ImportError:
    HAS_RUPTURES = False

logger = logging.getLogger(__name__)

from geoint.sdk import scope as _scope  # neutral request scope (region visibility)


# Database paths from environment
MOSAIC_DB_PATH = os.environ.get(
    "GEOINT_MOSAIC_DB_PATH",
    "/app/db/geoint_master.duckdb"
)


class LocationInfo(BaseModel):
    """Location information for region selection."""
    location_id: int
    location_name: str
    center_lat: float
    center_lon: float


class TrendDataPoint(BaseModel):
    """A single data point in the trend."""
    date: str  # ISO format date
    changed_area_percent: float
    changed_area_sq_m: float
    change_count: int


class ChangePoint(BaseModel):
    """A detected changepoint with metadata."""
    date: str
    index: int
    severity: float  # 0-1 scale


class TrendAnalysisResponse(BaseModel):
    """Complete trend analysis response."""
    location_id: int
    location_name: str
    start_date: str
    end_date: str
    data_points: list[TrendDataPoint]
    changepoints: list[ChangePoint]
    has_data: bool
    total_area_sq_m: float = 0.0
    message: str = ""


class TrendTimelineFrame(BaseModel):
    """One real imagery observation in the trend playback timeline."""

    mosaic_id: int | str
    mosaic_no: int | None = None
    date: str
    before_mosaic_id: int | str | None = None
    before_mosaic_no: int | None = None
    before_date: str | None = None
    before_source: str = "none"
    daily_change_area_sq_m: float = 0.0
    daily_change_percent: float = 0.0
    cumulative_change_area_sq_m: float = 0.0
    cumulative_change_percent: float = 0.0
    change_count: int = 0
    has_change: bool = False


class TrendTimelineResponse(BaseModel):
    """Imagery frames and synchronized change metrics for Trend Analysis."""

    location_id: int
    location_name: str
    start_date: str
    end_date: str
    total_area_sq_m: float = 0.0
    frames: list[TrendTimelineFrame] = Field(default_factory=list)
    changepoints: list[ChangePoint] = Field(default_factory=list)
    has_data: bool
    message: str = ""


def _detect_changepoints(
    values: list[float],
    dates: list[str],
    minimum: int = 1,
) -> list[ChangePoint]:
    """Detect meaningful level breaks in the observed change-area series.

    The trend values are percentages and are commonly much smaller than one
    (for example ``0.017``).  A fixed PELT penalty of ``10`` therefore treated
    every real series as noise.  Scale the penalty from the observed variance,
    keep a conservative upper bound on the number of breaks, and use a small
    deterministic fallback when ruptures cannot find a valid internal split.

    A flat series intentionally returns no changepoints.  This is a read-only
    interpretation of the existing observations; it never creates or changes
    database records.
    """
    if minimum <= 0 or len(values) < 4 or len(values) != len(dates):
        return []

    series = np.asarray(values, dtype=float)
    series = np.nan_to_num(series, nan=0.0, posinf=0.0, neginf=0.0)
    amplitude = float(np.ptp(series))
    if not np.isfinite(amplitude) or amplitude <= 1e-12:
        return []

    n = len(series)
    # Avoid one-point segments and excessive markers on long observation
    # windows.  The first acceptable PELT result is preferred because the
    # penalty list is ordered from conservative to more sensitive.
    min_segment = 2 if n < 12 else 3
    max_breaks = max(1, min(8, n // max(4, min_segment * 2)))
    variance = max(float(np.var(series)), (amplitude * 0.05) ** 2, 1e-12)
    base_penalty = variance * max(1.0, float(np.log(n)))
    candidates: list[int] = []

    if HAS_RUPTURES:
        try:
            signal = series.reshape(-1, 1)
            algo = rpt.Pelt(model="l2", min_size=min_segment, jump=1).fit(signal)
            # The fallback factors make the detector sensitive to sparse but
            # visible changes while still trying the statistically safer
            # penalty first.
            for factor in (8.0, 4.0, 2.0, 1.0, 0.5, 0.25, 0.1):
                penalty = max(1e-12, base_penalty * factor)
                breakpoints = [point for point in algo.predict(pen=penalty)[:-1] if min_segment <= point <= n - min_segment]
                if len(breakpoints) >= minimum:
                    candidates = breakpoints[:max_breaks]
                    break
        except Exception as exc:
            logger.warning("PELT changepoint detection failed: %s", exc)

    if not candidates:
        # A level-shift score is deliberately used only as a fallback.  It
        # compares the means on both sides of each candidate and rejects tiny
        # changes relative to the series' own noise and range.
        differences = np.abs(np.diff(series))
        noise = float(np.median(np.abs(differences - np.median(differences))) * 1.4826) if len(differences) else 0.0
        noise = max(noise, float(np.std(series)) * 0.05, amplitude * 0.01, 1e-12)
        split_scores: list[tuple[float, int]] = []
        for split in range(min_segment, n - min_segment + 1):
            left_mean = float(np.mean(series[:split]))
            right_mean = float(np.mean(series[split:]))
            separation = abs(right_mean - left_mean)
            score = separation / noise
            if separation >= max(noise, amplitude * 0.05):
                split_scores.append((score, split))
        split_scores.sort(reverse=True)
        candidates = [split for _score, split in split_scores[:max_breaks]]

    # Keep the returned markers ordered and unique.  A modest severity score
    # helps the UI distinguish a strong break from a small one without
    # exposing the internal penalty/score implementation.
    changepoints: list[ChangePoint] = []
    for index in sorted(set(candidates)):
        if not 0 < index < n:
            continue
        before = float(np.mean(series[max(0, index - min_segment):index]))
        after = float(np.mean(series[index:min(n, index + min_segment)]))
        severity = abs(after - before) / max(amplitude, 1e-12)
        changepoints.append(ChangePoint(date=dates[index], index=index, severity=min(1.0, max(0.0, severity))))
    return changepoints


# A canonical run is one comparison of one place between two dates. Import copies (``preingested``, area stored as 0) and the same pair stored
# twice (a scan and a chatbot answer, or a re-run) must not count twice: per place, before date and after date only the newest run is used.
_CURRENT_RUNS_SQL = """
    SELECT * FROM change_runs
     WHERE status = 'completed' AND COALESCE(model_name, '') <> 'preingested' AND after_date IS NOT NULL
       AND location_id = ? AND after_date >= ? AND after_date <= ?
    QUALIFY ROW_NUMBER() OVER (PARTITION BY location_id, after_date, before_date ORDER BY created_at DESC NULLS LAST, change_id) = 1
"""


def _canonical_series(conn: duckdb.DuckDBPyConnection, location_id: int, start: Any, end: Any) -> tuple[dict[str, list[float]], float]:
    """The daily changed area of a place from ``change_runs``, and the place's total area (the denominator of every percentage)."""
    rows = conn.execute(
        f"""SELECT CAST(after_date AS VARCHAR), COALESCE(SUM(COALESCE(changed_area_sq_m, 0)), 0), COUNT(*)
              FROM ({_CURRENT_RUNS_SQL}) GROUP BY 1 ORDER BY 1""",
        [location_id, start, end],
    ).fetchall()
    series = {str(day): [float(area or 0.0), float(count or 0)] for day, area, count in rows}
    # The region's true area is the same whichever dates are selected: some captures cover only part of it (cloud / tiling), so use the largest
    # area ever recorded for the place (its mosaics, else its runs, else the circle of its radius), not the dates inside the window.
    total = conn.execute(
        """SELECT COALESCE(
                    NULLIF((SELECT MAX(total_area_sq_m) FROM mosaics WHERE location_id = ?), 0),
                    NULLIF((SELECT MAX(total_area_sq_m) FROM change_runs WHERE location_id = ?), 0),
                    (SELECT PI() * POWER(COALESCE(radius_m, 0), 2) FROM locations WHERE location_id = ?), 0)""",
        [location_id, location_id, location_id],
    ).fetchone()[0]
    return series, float(total or 0.0)


def _timeline_period(
    days_back: int,
    start_date: Optional[str],
    end_date: Optional[str],
) -> tuple[datetime, datetime]:
    """Parse one timeline window without changing the stored date format."""
    try:
        end_dt = datetime.fromisoformat(end_date) if end_date else datetime.now()
        start_dt = datetime.fromisoformat(start_date) if start_date else end_dt - timedelta(days=days_back)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Dates must use YYYY-MM-DD internally") from exc
    if start_dt.date() > end_dt.date():
        raise HTTPException(status_code=400, detail="The start date must be before the end date")
    return start_dt, end_dt


def _timeline_geometry_series(
    conn: duckdb.DuckDBPyConnection,
    location_id: int,
    start_date: Any,
    end_date: Any,
    *,
    selected_date: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, float], dict[str, float], dict[str, int]]:
    """Build daily and cumulative unions from stored, cloud-filtered change shapes.

    ``feature_shapes.source_type = 'change'`` is the canonical change layer.
    Cloud polygons are deliberately not queried here, so cloud overlap can
    never become a trend change.  The union is calculated in memory only for
    this read request; no database rows are added or replaced.
    """
    try:
        from shapely import wkt as shapely_wkt
        from shapely.geometry import shape as shape_from_geojson
        from shapely.ops import transform, unary_union
        from pyproj import Transformer
    except ImportError as exc:  # pragma: no cover - production image includes both packages
        raise HTTPException(status_code=503, detail="Trend geometry support is unavailable") from exc

    location = conn.execute(
        "SELECT center_lat, center_lon FROM locations WHERE location_id = ?",
        [location_id],
    ).fetchone()
    center_lat = float(location[0]) if location and location[0] is not None else 0.0
    center_lon = float(location[1]) if location and location[1] is not None else 0.0
    # The polygons of the same current runs the daily series uses (never cloud polygons, so cloud overlap can not become a trend change).
    geometry_sql = f"""
        SELECT CAST(r.after_date AS VARCHAR), f.geometry_wkt
          FROM ({_CURRENT_RUNS_SQL}) r
          JOIN change_features f ON f.change_id = r.change_id AND f.feature_type = 'change' AND f.geometry_wkt IS NOT NULL
         WHERE 1 = 1
    """
    geometry_params: list[Any] = [location_id, start_date, end_date]
    if selected_date is not None:
        geometry_sql += " AND r.after_date = ?"
        geometry_params.append(selected_date)
    geometry_sql += " ORDER BY r.after_date"
    wkt_rows = conn.execute(geometry_sql, geometry_params).fetchall()

    by_date: dict[str, list[Any]] = {}
    for raw_date, raw_wkt in wkt_rows:
        try:
            geometry = shapely_wkt.loads(str(raw_wkt))
            if geometry.is_empty:
                continue
            if not geometry.is_valid:
                geometry = geometry.buffer(0)
            if not geometry.is_empty:
                by_date.setdefault(str(raw_date), []).append(geometry)
        except (TypeError, ValueError):
            logger.warning("Skipping invalid trend geometry for location %s", location_id)

    daily: dict[str, Any] = {}
    daily_counts: dict[str, int] = {}
    cumulative: dict[str, Any] = {}
    running: Any | None = None
    for date_key in sorted(by_date):
        day_union = unary_union(by_date[date_key])
        daily[date_key] = day_union
        daily_counts[date_key] = len(by_date[date_key])
        running = day_union if running is None else unary_union([running, day_union])
        cumulative[date_key] = running

    # Equal-area local projection keeps the cumulative percentage informative
    # for both small and large monitored places. The stored geom is WGS84.
    try:
        transformer = Transformer.from_crs(
            "EPSG:4326",
            f"+proj=laea +lat_0={center_lat} +lon_0={center_lon} +datum=WGS84 +units=m +no_defs",
            always_xy=True,
        )
        project = lambda geometry: transform(transformer.transform, geometry)
    except Exception:
        project = lambda geometry: geometry

    daily_areas: dict[str, float] = {}
    cumulative_areas: dict[str, float] = {}
    for date_key, geometry in daily.items():
        try:
            daily_areas[date_key] = abs(float(project(geometry).area))
        except Exception:
            daily_areas[date_key] = 0.0
    for date_key, geometry in cumulative.items():
        try:
            cumulative_areas[date_key] = abs(float(project(geometry).area))
        except Exception:
            cumulative_areas[date_key] = 0.0
    return daily, cumulative, daily_areas, cumulative_areas, daily_counts


# ---------------------------------------------------------------------------
# Geometry series cache
#
# Building the daily/cumulative unions reads every stored change shape for the
# location and runs shapely unions over all of them. The map asks for a new date
# every playback tick, so doing that per request made playback slow and hammered
# the database. The result for (database state, location, period start) is
# identical for every date, so it is computed once and reused. The key includes
# the database file's mtime (and its WAL), so new scans invalidate it at once.
# ---------------------------------------------------------------------------
_SERIES_FAR_FUTURE = date(2100, 1, 1)
_SERIES_EPOCH = date(1970, 1, 1)
_SERIES_CACHE_MAX = 8
_SERIES_CACHE_TTL_S = 600.0
_series_cache: "OrderedDict[tuple[Any, ...], tuple[float, Any]]" = OrderedDict()
_series_cache_lock = threading.Lock()


def _db_signature() -> tuple[float, float]:
    def mtime(path: str) -> float:
        try:
            return os.stat(path).st_mtime
        except OSError:
            return 0.0

    return mtime(MOSAIC_DB_PATH), mtime(f"{MOSAIC_DB_PATH}.wal")


def _cached_geometry_series(
    conn: duckdb.DuckDBPyConnection,
    location_id: int,
    start_date: date,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, float], dict[str, float], dict[str, int]]:
    """Return the geometry series from ``start_date`` onward, computing it once per DB state."""
    key = (MOSAIC_DB_PATH, _db_signature(), int(location_id), start_date)
    now = time.monotonic()
    with _series_cache_lock:
        hit = _series_cache.get(key)
        if hit and now - hit[0] < _SERIES_CACHE_TTL_S:
            _series_cache.move_to_end(key)
            return hit[1]
    series = _timeline_geometry_series(conn, location_id, start_date, _SERIES_FAR_FUTURE)
    with _series_cache_lock:
        _series_cache[key] = (now, series)
        _series_cache.move_to_end(key)
        while len(_series_cache) > _SERIES_CACHE_MAX:
            _series_cache.popitem(last=False)
    return series


def _latest_at_or_before(series: dict[str, Any], day: str) -> Any | None:
    eligible = [key for key in series if key <= day]
    return series[max(eligible)] if eligible else None


def _geometry_feature_collection(geometry: Any | None, properties: dict[str, Any]) -> dict[str, Any]:
    if geometry is None or geometry.is_empty:
        return {"type": "FeatureCollection", "features": []}
    from shapely.geometry import mapping

    return {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "properties": properties, "geometry": mapping(geometry)}],
    }


def _trend_geometry_payload(
    location_id: int,
    selected: date,
    date_text: str,
    mode: str,
    start: date,
) -> dict[str, Any]:
    conn = connect_duckdb(MOSAIC_DB_PATH)
    try:
        daily, cumulative, _daily_areas, _cumulative_areas, _daily_counts = _cached_geometry_series(
            conn, location_id, start
        )
    finally:
        conn.close()

    # A cumulative overlay must remain visible on imagery dates where no new
    # change was detected, so use the latest accumulated union at or before the
    # selected observation. It starts at ``start`` so it always matches the
    # "unique footprint" reported by the graph for the same period.
    features: list[dict[str, Any]] = []
    if mode in ("progressive", "both"):
        features += _geometry_feature_collection(
            daily.get(date_text), {"location_id": location_id, "date": date_text, "mode": "progressive"}
        )["features"]
    if mode in ("cumulative", "both"):
        features += _geometry_feature_collection(
            _latest_at_or_before(cumulative, date_text), {"location_id": location_id, "date": date_text, "mode": "cumulative"}
        )["features"]
    return {"type": "FeatureCollection", "features": features}


