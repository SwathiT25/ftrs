"""Coordinate handling shared by both flows: DMS->decimal conversion and
nearest-AOI resolution.

The DB stores center_lat/center_lon in DECIMAL degrees. Users, however, may type
coordinates in DMS ("33°24'30\"N 79°46'38\"E") or with degree symbols. This module
converts any such input to decimal deterministically (no LLM), then resolves it to
a real `locations` row -- exact-cover first (point within an AOI's own radius),
else the NEAREST known AOI. All matching is haversine in Python, mirroring Flow
1's resolve_location_by_coords so both flows resolve coordinates identically.
"""
from __future__ import annotations

import logging
import math
import re
from typing import Any, Dict, List, Optional, Tuple

from geoint.modules.assistant.infrastructure.config import DBConfig
from geoint.modules.assistant.infrastructure.db import _run_readonly

logger = logging.getLogger(__name__)

# Same tolerance Flow 1 uses: added on top of each AOI's own radius_m when testing
# whether a point "falls inside" that AOI. Kept small -- AOIs sit a few km apart.
COORD_MATCH_BUFFER_KM = 2.0


class CoordinateParseError(ValueError):
    """Raised when a coordinate string can't be parsed to decimal degrees."""


# --- DMS / degree parsing ----------------------------------------------------

# Matches one DMS component, e.g. 33°24'30.5"N  /  79 46 38 E  /  -33.4
_DMS_RE = re.compile(
    r"""(?P<deg>-?\d+(?:\.\d+)?)\s*(?:°|d|deg|\s)?\s*
        (?:(?P<min>\d+(?:\.\d+)?)\s*(?:'|′|m|min|\s)?\s*)?
        (?:(?P<sec>\d+(?:\.\d+)?)\s*(?:"|″|s|sec)?\s*)?
        (?P<hemi>[NSEW])?""",
    re.VERBOSE | re.IGNORECASE,
)


def dms_to_decimal(value: str) -> float:
    """Convert a single DMS/degree coordinate component to decimal degrees.

    Accepts already-decimal ("33.4085", "-79.78"), degrees+minutes+seconds with
    symbols ("33°24'30.5\"N"), or space-separated ("33 24 30 N"). Hemisphere
    letters N/E -> positive, S/W -> negative; a leading '-' is also honoured.
    Raises CoordinateParseError if nothing numeric is found.
    """
    s = str(value).strip()
    # Fast path: a plain decimal number.
    try:
        return float(s)
    except ValueError:
        pass
    m = _DMS_RE.search(s)
    if not m or m.group("deg") is None:
        raise CoordinateParseError(f"Could not parse coordinate {value!r}")
    deg = float(m.group("deg"))
    minutes = float(m.group("min")) if m.group("min") else 0.0
    seconds = float(m.group("sec")) if m.group("sec") else 0.0
    sign = -1.0 if deg < 0 else 1.0
    dec = sign * (abs(deg) + minutes / 60.0 + seconds / 3600.0)
    hemi = (m.group("hemi") or "").upper()
    if hemi in ("S", "W"):
        dec = -abs(dec)
    elif hemi in ("N", "E"):
        dec = abs(dec)
    return round(dec, 8)


def parse_latlon(lat_raw: Any, lon_raw: Any) -> Tuple[float, float]:
    """Parse a (lat, lon) pair that may be decimal or DMS into decimal degrees."""
    return dms_to_decimal(lat_raw), dms_to_decimal(lon_raw)


# --- nearest-AOI resolution --------------------------------------------------

def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _all_locations(config: DBConfig) -> List[Dict[str, Any]]:
    return _run_readonly(
        config,
        "SELECT location_id, location_name, center_lat, center_lon, radius_m FROM geoint_locations",
        {},
    )


def resolve_nearest_location(config: DBConfig, latitude: float, longitude: float,
                             buffer_km: float = COORD_MATCH_BUFFER_KM) -> Dict[str, Any]:
    """Resolve a decimal (lat, lon) to a `locations` row.

    Preference order (mirrors Flow 1): among AOIs whose own radius (+buffer)
    actually covers the point, return the closest; if none cover it, fall back to
    the single NEAREST AOI overall (so an approximate coordinate still resolves to
    something, per the requirement that inexact coords snap to the nearby AOI).
    The returned dict carries a `_match` note ('within-radius' or 'nearest') and
    `_distance_km` so the caller/answer can be transparent about approximate hits.
    """
    rows = _all_locations(config)
    if not rows:
        raise CoordinateParseError("No locations in the database to match against.")
    best_cover: Optional[Dict[str, Any]] = None
    best_cover_km: Optional[float] = None
    nearest: Optional[Dict[str, Any]] = None
    nearest_km: Optional[float] = None
    for row in rows:
        if row.get("center_lat") is None or row.get("center_lon") is None:
            continue
        d = _haversine_km(latitude, longitude, row["center_lat"], row["center_lon"])
        if nearest_km is None or d < nearest_km:
            nearest, nearest_km = row, d
        radius_km = (row.get("radius_m") or 0.0) / 1000.0
        if d <= radius_km + buffer_km and (best_cover_km is None or d < best_cover_km):
            best_cover, best_cover_km = row, d
    if best_cover is not None:
        best_cover = dict(best_cover)
        best_cover["_match"] = "within-radius"
        best_cover["_distance_km"] = round(best_cover_km, 3)
        logger.info("resolve_nearest_location(%s,%s) -> %r [within-radius, %.3f km]",
                    latitude, longitude, best_cover["location_name"], best_cover_km)
        return best_cover
    nearest = dict(nearest)
    nearest["_match"] = "nearest"
    nearest["_distance_km"] = round(nearest_km, 3)
    logger.info("resolve_nearest_location(%s,%s) -> %r [nearest, %.3f km]",
                latitude, longitude, nearest["location_name"], nearest_km)
    return nearest
