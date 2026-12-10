"""Application services for globe-only weather overlays, legends, timeline, isobars, and point queries."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from ..domain.variables import COLOR_RAMPS, VALID_VARIABLE_IDS, WEATHER_VARIABLES, variable_meta
from ..infrastructure import config, db_tiles, tile_store

DEFAULT_PROFILE = "global"

_GEOCODE_CACHE: dict[str, str] = {}


def _reverse_geocode_name(lat: float, lon: float) -> str | None:
    key = f"{lat:.3f},{lon:.3f}"
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key] or None
    base = os.environ.get("FORTRESS_GEOCODING_BASE_URL", "").strip().rstrip("/") or os.environ.get("VITE_GEOCODING_BASE_URL", "").strip().rstrip("/")
    if not base:
        return None
    # Support Nominatim-style reverse endpoint (/reverse?format=json&lat=&lon=) and simple proxies.
    candidates = [
        f"{base}/reverse?format=jsonv2&lat={lat}&lon={lon}&zoom=10&addressdetails=1",
        f"{base}/reverse?format=json&lat={lat}&lon={lon}",
    ]
    for url in candidates:
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "GeoInt-Weather/1.0"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:  # noqa: S310
                if resp.status != 200:
                    continue
                data = json.loads(resp.read().decode("utf-8"))
                name = data.get("display_name") if isinstance(data, dict) else None
                if isinstance(name, str) and name.strip():
                    # Keep it short/readable for popup.
                    short = name.strip()
                    parts = [p.strip() for p in short.split(",") if p.strip()]
                    if len(parts) > 4:
                        short = ", ".join(parts[:4])
                    if len(_GEOCODE_CACHE) > 1024:
                        _GEOCODE_CACHE.clear()
                    _GEOCODE_CACHE[key] = short
                    return short
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
            continue
    _GEOCODE_CACHE[key] = ""
    return None


def current_hour_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")


def status_view() -> dict[str, Any]:
    tiles_dir = config.rendered_tiles_dir()
    db_cfg = config.database_config()
    db_dsn_set = db_tiles.configured() or bool(db_cfg.get("enabled"))
    db_reachable = False
    if db_dsn_set:
        try:
            db_reachable = db_tiles._connection() is not None
        except Exception:  # noqa: BLE001
            db_reachable = False
    return {
        "configured": bool(tiles_dir and tiles_dir.exists()) or bool(config.upstream_url()) or db_reachable,
        "db_configured": db_dsn_set,
        "db_reachable": db_reachable,
        "db_host": db_cfg.get("host"),
        "db_port": db_cfg.get("port"),
        "db_name": db_cfg.get("dbname"),
        "current_hour_utc": current_hour_str(),
        "profiles": [DEFAULT_PROFILE],
        "default_profile": DEFAULT_PROFILE,
        "model": "gfs",
    }


def variables_view() -> dict[str, Any]:
    return {
        "current_hour_utc": current_hour_str(),
        "variables": list(WEATHER_VARIABLES),
    }


def legend_view(layer: str) -> dict[str, Any]:
    if layer not in VALID_VARIABLE_IDS:
        raise ValueError(f"Unsupported weather variable: {layer!r}")
    upstream = tile_store.fetch_upstream_json(f"/weather/legend/{layer}")
    meta = variable_meta(layer)
    if upstream and isinstance(upstream.get("stops"), list):
        return {
            "variable": layer,
            "name": upstream.get("name") or meta["name"],
            "short": meta["short"],
            "unit": upstream.get("unit") or meta["unit"],
            "display_range": upstream.get("display_range") or meta["display_range"],
            "log": bool(upstream.get("log", meta["log"])),
            "stops": upstream["stops"],
        }
    stops = [[val, list(rgba)] for val, rgba in COLOR_RAMPS.get(layer, COLOR_RAMPS["temperature_2m"])]
    return {
        "variable": layer,
        "name": meta["name"],
        "short": meta["short"],
        "unit": meta["unit"],
        "display_range": meta["display_range"],
        "log": meta["log"],
        "stops": stops,
    }


def timeline_view(model: str = "gfs") -> dict[str, Any]:
    upstream = tile_store.fetch_upstream_json("/api/timeline", {"profile": DEFAULT_PROFILE, "model": model})
    if upstream and isinstance(upstream.get("timeline"), list):
        return upstream
    stored = db_tiles.timeline(model=model, profile=DEFAULT_PROFILE)
    if stored:
        return stored
    cur = current_hour_str()
    return {"timeline": [f"{cur}:00"], "current_time": f"{cur}:00", "horizon_hours": 0, "model": model}


def point_view(lat: float, lon: float, time_str: str | None = None, model: str = "gfs") -> dict[str, Any]:
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValueError("Invalid lat/lon coordinates")
    clean_time = current_hour_str() if not time_str or time_str == "current" else time_str[:13]
    place_name = _reverse_geocode_name(lat, lon)
    upstream = tile_store.fetch_upstream_json(
        "/weather/point",
        {"lat": lat, "lon": lon, "time": clean_time, "profile": DEFAULT_PROFILE, "model": model},
    )
    if upstream and upstream.get("variables"):
        if place_name and (not upstream.get("location_name") or upstream.get("location_name") == f"{lat:.2f}, {lon:.2f}"):
            upstream["location_name"] = place_name
        return upstream
    stored = db_tiles.point_values(lat=lat, lon=lon, time_str=clean_time, model=model, profile=DEFAULT_PROFILE)
    if stored:
        if place_name:
            stored["location_name"] = place_name
        return stored
    return {"outside_bounds": True, "location_name": place_name or f"{lat:.2f}, {lon:.2f}", "time": clean_time, "variables": {}}


def point_series_view(lat: float, lon: float, model: str = "gfs") -> dict[str, Any]:
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValueError("Invalid lat/lon coordinates")
    place_name = _reverse_geocode_name(lat, lon)
    upstream = tile_store.fetch_upstream_json(
        "/weather/point/series",
        {"lat": lat, "lon": lon, "profile": DEFAULT_PROFILE, "model": model},
    )
    if upstream and upstream.get("series"):
        if place_name:
            upstream["location_name"] = place_name
        return upstream
    stored = db_tiles.point_series(lat=lat, lon=lon, model=model, profile=DEFAULT_PROFILE)
    if stored:
        if place_name:
            stored["location_name"] = place_name
        return stored
    return {"location_name": place_name or f"{lat:.2f}, {lon:.2f}", "lat": lat, "lon": lon, "series": []}


def isobars_view(time_str: str | None = None, model: str = "gfs") -> dict[str, Any]:
    clean_time = current_hour_str() if not time_str or time_str == "current" else time_str[:13]
    upstream = tile_store.fetch_upstream_json(
        f"/v1/isobars/{DEFAULT_PROFILE}/{clean_time}.geojson",
        {"model": model},
    )
    if upstream and upstream.get("type") == "FeatureCollection":
        return upstream
    return {"type": "FeatureCollection", "features": []}


def wind_meta_view(date_str: str, hour_str: str, model: str = "gfs") -> dict[str, Any]:
    clean_date = current_hour_str()[:10] if date_str == "current" else date_str[:10]
    clean_hour = current_hour_str()[11:13] if hour_str == "current" else hour_str[:2]
    upstream = tile_store.fetch_upstream_json(
        f"/weather/wind/{clean_date}/{clean_hour}.json",
        {"profile": DEFAULT_PROFILE, "model": model},
    )
    if upstream:
        return upstream
    stored = db_tiles.wind_meta(time_str=f"{clean_date}T{clean_hour}", model=model, profile=DEFAULT_PROFILE)
    if stored:
        return stored
    return {
        "bbox": [-180.0, -90.0, 180.0, 90.0],
        "u_min": -40.0, "u_max": 40.0, "v_min": -40.0, "v_max": 40.0,
        "width": 1440, "height": 721, "vmax": 40.0, "units": "m/s",
        "convention": "meteorological", "date": clean_date, "hour": clean_hour,
    }


def wind_uv_png(date_str: str, hour_str: str, model: str = "gfs") -> tuple[bytes, str]:
    clean_date = current_hour_str()[:10] if date_str == "current" else date_str[:10]
    clean_hour = current_hour_str()[11:13] if hour_str == "current" else hour_str[:2]
    return tile_store.read_wind_uv_png(f"{clean_date}T{clean_hour}", model=model)


def tile_png(
    *,
    layer: str,
    z: int,
    x: int,
    y: int,
    time_str: str | None = None,
    profile: str = DEFAULT_PROFILE,
    model: str = "gfs",
) -> tuple[bytes, str]:
    if layer not in VALID_VARIABLE_IDS:
        raise ValueError(f"Unsupported weather variable: {layer!r}")
    if z < 0 or z > 22 or x < 0 or y < 0:
        raise ValueError("Invalid XYZ tile coordinates")
    if time_str and time_str != "current":
        clean_time = time_str.split(":")[0] if ":" in time_str else time_str
    else:
        clean_time = current_hour_str()
    return tile_store.read_tile_png(
        layer=layer,
        time_str=clean_time,
        z=z,
        x=x,
        y=y,
        profile=DEFAULT_PROFILE,
        model=model or "gfs",
    )
