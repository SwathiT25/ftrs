"""Weather DB-backed tiles and metadata.

Supports PostGIS (raster ST_Clip/ST_Value) and DuckDB (timeline/point metadata,
and any precomputed tables). PostGIS remains the path for raster tile rendering
when weather rasters are stored as PostGIS rasters.
"""
from __future__ import annotations

import io
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import psycopg
from PIL import Image

from ..domain.variables import COLOR_RAMPS, VALID_VARIABLE_IDS, variable_meta
from . import config

NODATA = -9999.0
TILE_SIZE = 256

EXTRA_META: dict[str, dict[str, str]] = {
    "pressure_msl": {"name": "Pressure (MSL)", "unit": "hPa"},
    "wind_direction_10m": {"name": "Wind direction", "unit": "°"},
    "wind_gusts_10m": {"name": "Wind gusts", "unit": "km/h"},
    "wind_u_10m": {"name": "Wind U", "unit": "m/s"},
    "wind_v_10m": {"name": "Wind V", "unit": "m/s"},
}

_conn: Any = None
_conn_dsn: str | None = None
_conn_fail_at: float = 0.0


def configured() -> bool:
    return bool(config.db_dsn())


def _is_duckdb_dsn(dsn: str) -> bool:
    return dsn.startswith("duckdb:///") or dsn.endswith(".duckdb")


def _connection() -> Any:
    global _conn, _conn_dsn, _conn_fail_at
    dsn = config.db_dsn()
    if not dsn:
        return None
    if _conn is not None and _conn_dsn == dsn:
        try:
            if _is_duckdb_dsn(dsn):
                return _conn
            if not _conn.closed:
                return _conn
        except Exception:  # noqa: BLE001
            pass
    if _conn is None and _conn_dsn == dsn and (time.monotonic() - _conn_fail_at) < 30:
        return None
    try:
        if _conn is not None:
            _conn.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        if _is_duckdb_dsn(dsn):
            import duckdb  # type: ignore

            path = dsn[len("duckdb:///"):] if dsn.startswith("duckdb:///") else dsn
            _conn = duckdb.connect(path, read_only=False)
            _conn_dsn = dsn
        else:
            _conn = psycopg.connect(dsn, connect_timeout=6, autocommit=True)
            _conn_dsn = dsn
        _conn_fail_at = 0.0
    except Exception:  # noqa: BLE001
        _conn, _conn_dsn = None, dsn
        _conn_fail_at = time.monotonic()
        return None
    return _conn


def _as_utc(value: str | None) -> datetime:
    """Parse the overlay's hour token (``YYYY-MM-DDTHH``) as UTC."""
    s = (value or "")[:13]
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


def _tile_polygon(z: int, x: int, y: int) -> str:
    n = float(2 ** z)
    west, east = x / n * 360.0 - 180.0, (x + 1) / n * 360.0 - 180.0

    def latitude(tile_y: float) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * tile_y / n))))

    north, south = latitude(y), latitude(y + 1)
    return f"POLYGON(({west} {south},{east} {south},{east} {north},{west} {north},{west} {south}))"


def _fill_gaps(grid: np.ndarray) -> np.ndarray:
    """Fill nodata holes so bilinear resizing cannot smear transparency into tile seams."""
    out = grid.copy()
    height, width = out.shape
    valid_rows = np.isfinite(out).any(axis=1)
    if not valid_rows.any():
        return out
    cols = np.arange(width)
    for i in range(height):
        row = out[i]
        good = np.isfinite(row)
        if not good.any():
            continue
        if not good.all():
            row[~good] = np.interp(cols[~good], cols[good], row[good])
    good_rows = np.flatnonzero(valid_rows)
    for i in np.flatnonzero(~valid_rows):
        out[i] = out[good_rows[np.argmin(np.abs(good_rows - i))]]
    return out


def _colorize(values: np.ndarray, layer: str) -> np.ndarray:
    """Map a float grid to RGBA using the canonical weather ramps."""
    stops = COLOR_RAMPS.get(layer) or COLOR_RAMPS["temperature_2m"]
    out = np.zeros((*values.shape, 4), dtype=np.uint8)
    valid = np.isfinite(values) & (values > NODATA + 1.0)
    if not valid.any():
        return out
    v = values[valid]
    lo = np.array([s[0] for s in stops], dtype=np.float64)
    rgba = np.array([[c for c in s[1]] for s in stops], dtype=np.float64)
    idx = np.clip(np.searchsorted(lo, v, side="right") - 1, 0, len(stops) - 1)
    hi_idx = np.clip(idx + 1, 0, len(stops) - 1)
    span = lo[hi_idx] - lo[idx]
    frac = np.divide(v - lo[idx], span, out=np.zeros_like(v), where=span != 0)
    frac = np.clip(frac, 0.0, 1.0)
    colored = rgba[idx] * (1.0 - frac[:, None]) + rgba[hi_idx] * frac[:, None]
    out[valid] = np.clip(colored, 0, 255).astype(np.uint8)
    return out


def render_tile(*, layer: str, z: int, x: int, y: int, time_str: str, profile: str = "global", model: str = "gfs") -> bytes | None:
    """Return a 256x256 RGBA weather PNG, or None when the DB has nothing there."""
    conn = _connection()
    if conn is None or layer not in COLOR_RAMPS:
        return None
    # PostGIS raster functions required for on-the-fly tile rendering.
    if _is_duckdb_dsn(config.db_dsn()):
        return None
    sql = """
        WITH pick AS (
            SELECT rast FROM weather_rasters
            WHERE model = %s AND profile = %s AND variable = %s
            ORDER BY abs(extract(epoch FROM (valid_time - %s::timestamptz)))
            LIMIT 1
        ), clipped AS (
            SELECT ST_Clip(rast, 1, ST_GeomFromText(%s, 4326), %s, true, true) AS r FROM pick
        )
        SELECT ST_Width(r), ST_Height(r), ST_DumpValues(r, 1) FROM clipped
    """
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (model, profile, layer, _as_utc(time_str), _tile_polygon(z, x, y), NODATA))
            row = cur.fetchone()
    except psycopg.Error:
        return None
    if not row or not row[0] or not row[1] or not row[2]:
        return None
    width, height, flat = row
    try:
        grid = _fill_gaps(np.asarray(flat, dtype=np.float64).reshape(int(height), int(width)))
        resized = np.asarray(
            Image.fromarray(grid.astype(np.float32), mode="F").resize((TILE_SIZE, TILE_SIZE), Image.Resampling.BILINEAR),
            dtype=np.float64,
        )
    except (ValueError, TypeError):
        return None
    png = io.BytesIO()
    Image.fromarray(_colorize(resized, layer), mode="RGBA").save(png, format="PNG")
    return png.getvalue()


def timeline(*, model: str = "gfs", profile: str = "global") -> dict[str, Any] | None:
    conn = _connection()
    if conn is None:
        return None
    dsn = config.db_dsn()
    try:
        if _is_duckdb_dsn(dsn):
            rows = conn.execute(
                "SELECT valid_time FROM weather_rasters WHERE model = ? AND profile = ? GROUP BY valid_time ORDER BY valid_time",
                [model, profile],
            ).fetchall()
        else:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT valid_time FROM weather_rasters WHERE model = %s AND profile = %s GROUP BY valid_time ORDER BY valid_time",
                    (model, profile),
                )
                rows = cur.fetchall()
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    times = [r[0].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for r in rows]
    now = datetime.now(timezone.utc)
    # The slider only needs the recent past and the forecast horizon, not years of rasters.
    window = [t for t in times if now - timedelta(hours=6) <= datetime.fromisoformat(t.replace("Z", "+00:00")) <= now + timedelta(hours=120)]
    shown = window or times[-72:]
    current = min(times, key=lambda t: abs((datetime.fromisoformat(t.replace("Z", "+00:00")) - now).total_seconds()))
    return {"timeline": shown, "current_time": current, "horizon_hours": len(shown), "model": model}


def point_values(*, lat: float, lon: float, time_str: str, model: str = "gfs", profile: str = "global") -> dict[str, Any] | None:
    conn = _connection()
    if conn is None:
        return None
    if _is_duckdb_dsn(config.db_dsn()):
        # PostGIS ST_Value on raster not available in DuckDB; fall back to upstream.
        return None
    sql = """
        WITH pick AS (
            SELECT valid_time FROM weather_rasters WHERE model = %s AND profile = %s
            ORDER BY abs(extract(epoch FROM (valid_time - %s::timestamptz))) LIMIT 1
        )
        SELECT variable, ST_Value(rast, 1, ST_GeomFromText(%s, 4326)), pick.valid_time
        FROM weather_rasters, pick
        WHERE model = %s AND profile = %s AND weather_rasters.valid_time = pick.valid_time
        ORDER BY variable
    """
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (model, profile, _as_utc(time_str), f"POINT({lon} {lat})", model, profile))
            rows = cur.fetchall()
    except psycopg.Error:
        return None
    variables: dict[str, Any] = {}
    chosen: str | None = None
    for variable, value, valid_time in rows:
        chosen = valid_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if value is None or float(value) <= NODATA + 1.0:
            continue
        meta = variable_meta(variable) if variable in VALID_VARIABLE_IDS else EXTRA_META.get(variable, {})
        variables[variable] = {
            "name": meta.get("name", variable),
            "value": round(float(value), 2),
            "unit": meta.get("unit", ""),
        }
    if not variables:
        return None
    return {"location_name": f"{lat:.2f}, {lon:.2f}", "time": chosen, "variables": variables, "outside_bounds": False}


def point_series(*, lat: float, lon: float, model: str = "gfs", profile: str = "global") -> dict[str, Any] | None:
    conn = _connection()
    if conn is None:
        return None
    if _is_duckdb_dsn(config.db_dsn()):
        return None
    sql = """
        SELECT valid_time, variable, ST_Value(rast, 1, ST_GeomFromText(%s, 4326))
        FROM weather_rasters
        WHERE model = %s AND profile = %s
          AND variable IN ('temperature_2m','precipitation','wind_speed_10m')
          AND valid_time >= now() - interval '6 hours' AND valid_time <= now() + interval '120 hours'
        ORDER BY valid_time, variable
    """
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (f"POINT({lon} {lat})", model, profile))
            rows = cur.fetchall()
    except psycopg.Error:
        return None
    series: dict[str, dict[str, Any]] = {}
    for valid_time, variable, value in rows:
        key = valid_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        entry = series.setdefault(key, {"valid_time": key})
        if value is not None and float(value) > NODATA + 1.0:
            entry[variable] = round(float(value), 2)
    return {
        "location_name": f"{lat:.2f}, {lon:.2f}",
        "lat": lat,
        "lon": lon,
        "series": [series[k] for k in sorted(series)],
    }

def wind_uv_png(*, time_str: str, model: str = "gfs", profile: str = "global", vmax: float = 40.0) -> bytes | None:
    """Build R=u,G=v,A wind texture PNG from PostGIS wind_u_10m/wind_v_10m rasters."""
    conn = _connection()
    if conn is None or _is_duckdb_dsn(config.db_dsn()):
        return None
    sql = """
        WITH pick AS (
            SELECT valid_time FROM weather_rasters
            WHERE model = %s AND profile = %s AND variable = 'wind_u_10m'
            ORDER BY abs(extract(epoch FROM (valid_time - %s::timestamptz))) LIMIT 1
        )
        SELECT variable, ST_Width(rast), ST_Height(rast), ST_DumpValues(rast, 1)
        FROM weather_rasters, pick
        WHERE model = %s AND profile = %s AND weather_rasters.valid_time = pick.valid_time
          AND variable IN ('wind_u_10m','wind_v_10m')
        ORDER BY variable
    """
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (model, profile, _as_utc(time_str), model, profile))
            rows = cur.fetchall()
    except Exception:  # noqa: BLE001
        return None
    arrays: dict[str, np.ndarray] = {}
    for variable, width, height, flat in rows:
        if not width or not height or not flat:
            continue
        try:
            grid = np.asarray(flat, dtype=np.float64).reshape(int(height), int(width))
            grid = np.where(np.isfinite(grid) & (grid > NODATA + 1.0), grid, 0.0)
            arrays[variable] = grid
        except Exception:  # noqa: BLE001
            continue
    u = arrays.get("wind_u_10m")
    v = arrays.get("wind_v_10m")
    if u is None or v is None:
        return None
    r = np.clip(np.round(((u + vmax) / (2.0 * vmax)) * 255.0), 0, 255).astype(np.uint8)
    g = np.clip(np.round(((v + vmax) / (2.0 * vmax)) * 255.0), 0, 255).astype(np.uint8)
    b = np.zeros_like(r, dtype=np.uint8)
    a = np.full_like(r, 255, dtype=np.uint8)
    out = io.BytesIO()
    Image.fromarray(np.dstack([r, g, b, a]), mode="RGBA").save(out, format="PNG", compress_level=1)
    return out.getvalue()


def wind_meta(*, time_str: str, model: str = "gfs", profile: str = "global") -> dict[str, Any] | None:
    conn = _connection()
    if conn is None or _is_duckdb_dsn(config.db_dsn()):
        return None
    sql = """
        WITH pick AS (
            SELECT valid_time FROM weather_rasters
            WHERE model = %s AND profile = %s AND variable = 'wind_u_10m'
            ORDER BY abs(extract(epoch FROM (valid_time - %s::timestamptz))) LIMIT 1
        )
        SELECT ST_Width(rast), ST_Height(rast), ST_ScaleX(rast), ST_ScaleY(rast), ST_UpperLeftX(rast), ST_UpperLeftY(rast), pick.valid_time
        FROM weather_rasters, pick
        WHERE model = %s AND profile = %s AND weather_rasters.valid_time = pick.valid_time AND variable = 'wind_u_10m'
        LIMIT 1
    """
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (model, profile, _as_utc(time_str), model, profile))
            row = cur.fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row or not row[0] or not row[1]:
        return None
    width, height, scale_x, scale_y, ulx, uly, valid_time = row
    west = float(ulx)
    north = float(uly)
    east = west + float(scale_x) * int(width)
    south = north + float(scale_y) * int(height)  # scale_y usually negative
    lo, hi = min(south, north), max(south, north)
    return {
        "bbox": [west, lo, east, hi],
        "u_min": -40.0, "u_max": 40.0, "v_min": -40.0, "v_max": 40.0,
        "width": int(width), "height": int(height), "vmax": 40.0,
        "units": "m/s", "convention": "meteorological",
        "date": valid_time.astimezone(timezone.utc).strftime("%Y-%m-%d"),
        "hour": valid_time.astimezone(timezone.utc).strftime("%H"),
    }
