"""Pattern of Life v2 (spec: docs/ADSB_POL_DEFINITION.md).

Baselines are learned from repetition across distinct UTC days in a 30-day
window, built per aircraft with SQL aggregates (no rows pulled into Python).

Simplification: the profile table does not persist D (distinct active days),
so the spec's run-conditions "D >= 7" (weekday check) and "D >= 5" (hour
check) are not re-evaluated at detection time. Eligibility already guarantees
D >= 3; the weekday check runs whenever the profile has weekdays and the hour
check whenever it has hours.
"""
import math
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional
try:
    from .nationality import classify_aircraft_nationality, is_india_entry
    from .india_geo import is_inside_india
except ImportError:
    from nationality import classify_aircraft_nationality, is_india_entry
    from india_geo import is_inside_india

logger = logging.getLogger("uvicorn.error")

# ---- thresholds (spec sections 2-7) ----
PROFILE_WINDOW_DAYS = 30
MIN_ACTIVE_DAYS = 3
MIN_POINTS = 50
MAX_PROFILE_AGE_DAYS = 14
WEEKDAY_MIN_DAYS = 2
WEEKDAY_MIN_FRACTION = 0.15
HOUR_MIN_DAYS = 2
HOUR_MIN_FRACTION = 0.20
LEVEL_MAX_VRATE_FPM = 300
LEVEL_MIN_SPEED_KT = 120
LEVEL_MIN_ALT_FT = 2000
MIN_LEVEL_POINTS = 20
BAND_LOWER_PCT = 0.05
BAND_UPPER_PCT = 0.95
BAND_MARGIN_FT = 1000
CORRIDOR_CELL_DEG = 0.05
CORRIDOR_MIN_DAYS = 2
MAX_CORRIDOR_CELLS = 500
HOUR_TOLERANCE_H = 2
CORRIDOR_MIN_CELLS_FOR_CHECK = 5
CORRIDOR_MAX_DISTANCE_KM = 15.0
CANDIDATE_LOOKBACK_MIN = 60
REPROFILE_INTERVAL_H = 24
MAX_CANDIDATES_PER_RUN = 1000
# Aircraft found ineligible are not re-checked for this long. Without it, never-profiled
# low-history aircraft sort first (NULLS FIRST) and fill every run, starving the rest.
INELIGIBLE_RETRY_H = 24
_ineligible_until: Dict[str, float] = {}  # hex as stored -> monotonic deadline (per process)
AIRCRAFT_STATEMENT_TIMEOUT = "20s"
NOT_ENOUGH_HISTORY = "Not enough history (needs \u22653 active days and \u226550 reports in 30 days)"
_HEX6_RE = re.compile(r"^[0-9A-Fa-f]{6}$")

def parse_alt(alt_val) -> int:
    if alt_val is None:
        return 0
    if isinstance(alt_val, int) or isinstance(alt_val, float):
        return int(alt_val)
    s = str(alt_val).strip().lower()
    if s == 'ground' or not s:
        return 0
    try:
        clean = ''.join(c for c in s if c.isdigit() or c == '-')
        if clean:
            return int(clean)
    except:
        pass
    return 0

def parse_spd(spd_val) -> float:
    if spd_val is None:
        return 0.0
    try:
        return float(spd_val)
    except:
        return 0.0

def get_grid_key(lat: float, lon: float) -> tuple:
    """Round latitude/longitude to 0.05 degree grid box precision (~5 km)."""
    return (round(lat * 20) / 20, round(lon * 20) / 20)

def get_grid_bounds(grid_lat: float, grid_lon: float) -> List[List[float]]:
    """Return Leaflet-compatible bounding box coordinates for a grid box."""
    half_grid = 0.025
    return [
        [grid_lat - half_grid, grid_lon - half_grid],
        [grid_lat - half_grid, grid_lon + half_grid],
        [grid_lat + half_grid, grid_lon + half_grid],
        [grid_lat + half_grid, grid_lon - half_grid]
    ]

def is_icao_hex(value) -> bool:
    """True only for a 6-character ICAO address (8-char feed ids are not profiled)."""
    return isinstance(value, str) and bool(_HEX6_RE.match(value))


def build_profile(agg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Pure: turn SQL aggregates into a baseline (spec sections 3-4), or None if ineligible.

    agg keys: days, points, weekday_days {0=Mon..6: n}, hour_days {0..23: n},
    level_n, level_p05, level_p95, cells [(lat, lon, days, points), ...].
    """
    days = int(agg.get("days") or 0)
    points = int(agg.get("points") or 0)
    if days < MIN_ACTIVE_DAYS or points < MIN_POINTS:
        return None

    weekdays = sorted(
        int(w) for w, n in (agg.get("weekday_days") or {}).items()
        if 0 <= int(w) <= 6 and (n >= WEEKDAY_MIN_DAYS or n >= WEEKDAY_MIN_FRACTION * days)
    )
    hour_threshold = max(HOUR_MIN_DAYS, HOUR_MIN_FRACTION * days)
    hours = sorted(
        int(h) for h, n in (agg.get("hour_days") or {}).items()
        if 0 <= int(h) <= 23 and n >= hour_threshold
    )

    min_alt = max_alt = None
    p05, p95 = agg.get("level_p05"), agg.get("level_p95")
    if int(agg.get("level_n") or 0) >= MIN_LEVEL_POINTS and p05 is not None and p95 is not None:
        min_alt = int(math.floor(float(p05))) - BAND_MARGIN_FT
        max_alt = int(math.ceil(float(p95))) + BAND_MARGIN_FT

    cells = [c for c in (agg.get("cells") or []) if int(c[2]) >= CORRIDOR_MIN_DAYS]
    cells.sort(key=lambda c: (-int(c[2]), -int(c[3])))
    corridors = [[float(c[0]), float(c[1])] for c in cells[:MAX_CORRIDOR_CELLS]]

    return {
        "standard_weekdays": weekdays,
        "typical_departure_hours": hours,
        "min_cruise_altitude": min_alt,
        "max_cruise_altitude": max_alt,
        "spatial_corridors": corridors,
        "active_days": days,
        "points": points,
    }


_CANDIDATE_SQL = """
SELECT c.hex
FROM (
    SELECT DISTINCT hex FROM tactical_flight_history
    WHERE timestamp >= now() - ($1::int * interval '1 minute')
      AND hex IS NOT NULL AND length(hex) = 6 AND hex ~ '^[0-9A-Fa-f]{6}$'
) c
LEFT JOIN pol_aircraft_profiles p ON p.hex = upper(c.hex)
WHERE (p.last_profiled_at IS NULL
       OR p.last_profiled_at < now() - ($2::int * interval '1 hour'))
  AND NOT (c.hex = ANY($4::text[]))
ORDER BY p.last_profiled_at ASC NULLS FIRST
LIMIT $3
"""

# One scan of the aircraft's 30-day window via (hex, timestamp); all grouping in SQL.
_AGG_SQL = """
WITH w AS MATERIALIZED (
    SELECT (timestamp AT TIME ZONE 'UTC')::date AS d,
           extract(hour FROM timestamp AT TIME ZONE 'UTC')::int AS h,
           extract(isodow FROM timestamp AT TIME ZONE 'UTC')::int - 1 AS wd,
           lat, lon, vertical_rate AS vr, ground_speed AS gs,
           COALESCE(alt_geom, CASE WHEN alt_baro ~ '^-?[0-9]+$' THEN alt_baro::int END) AS alt
    FROM tactical_flight_history
    WHERE hex = $1 AND timestamp >= now() - ($2::int * interval '1 day')
), lvl AS (
    SELECT alt FROM w
    WHERE abs(vr) <= $3 AND gs > $4 AND alt > $5
)
SELECT
    (SELECT count(DISTINCT d) FROM w) AS days,
    (SELECT count(*) FROM w) AS points,
    (SELECT COALESCE(json_object_agg(wd, n), '{}'::json)
       FROM (SELECT wd, count(DISTINCT d) AS n FROM w GROUP BY wd) x) AS weekday_days,
    (SELECT COALESCE(json_object_agg(h, n), '{}'::json)
       FROM (SELECT h, count(DISTINCT d) AS n FROM w GROUP BY h) x) AS hour_days,
    (SELECT count(*) FROM lvl) AS level_n,
    (SELECT percentile_cont(0.05) WITHIN GROUP (ORDER BY alt) FROM lvl) AS level_p05,
    (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY alt) FROM lvl) AS level_p95,
    (SELECT COALESCE(json_agg(json_build_array(clat, clon, n, pts) ORDER BY n DESC, pts DESC), '[]'::json)
       FROM (SELECT round(lat * 20) / 20 AS clat, round(lon * 20) / 20 AS clon,
                    count(DISTINCT d) AS n, count(*) AS pts
             FROM w WHERE lat IS NOT NULL AND lon IS NOT NULL
             GROUP BY 1, 2
             HAVING count(DISTINCT d) >= $6
             ORDER BY n DESC, pts DESC
             LIMIT $7) y) AS cells
"""

_UPSERT_SQL = """
INSERT INTO pol_aircraft_profiles (
    hex, standard_weekdays, typical_departure_hours,
    min_cruise_altitude, max_cruise_altitude, spatial_corridors, last_profiled_at
) VALUES ($1, $2, $3, $4, $5, $6, NOW())
ON CONFLICT (hex) DO UPDATE SET
    standard_weekdays = EXCLUDED.standard_weekdays,
    typical_departure_hours = EXCLUDED.typical_departure_hours,
    min_cruise_altitude = EXCLUDED.min_cruise_altitude,
    max_cruise_altitude = EXCLUDED.max_cruise_altitude,
    spatial_corridors = EXCLUDED.spatial_corridors,
    last_profiled_at = NOW()
"""


def _load_json(v, default):
    if v is None:
        return default
    return json.loads(v) if isinstance(v, (str, bytes)) else v


def _agg_from_row(row) -> Dict[str, Any]:
    return {
        "days": row["days"],
        "points": row["points"],
        "weekday_days": {int(k): int(v) for k, v in _load_json(row["weekday_days"], {}).items()},
        "hour_days": {int(k): int(v) for k, v in _load_json(row["hour_days"], {}).items()},
        "level_n": row["level_n"],
        "level_p05": row["level_p05"],
        "level_p95": row["level_p95"],
        "cells": _load_json(row["cells"], []),
    }


async def compile_all_pol_profiles(conn) -> int:
    """Build/refresh PoL v2 profiles for recently seen, not-recently-profiled aircraft.

    Returns the number of profiles written.
    """
    t0 = time.monotonic()
    candidates = profiled = skipped = errors = 0
    try:
        now_m = time.monotonic()
        for h in [h for h, until in _ineligible_until.items() if until <= now_m]:
            del _ineligible_until[h]
        rows = await conn.fetch(
            _CANDIDATE_SQL, CANDIDATE_LOOKBACK_MIN, REPROFILE_INTERVAL_H, MAX_CANDIDATES_PER_RUN,
            list(_ineligible_until),
        )
        candidates = len(rows)
        for r in rows:
            hex_raw = r["hex"]  # used exactly as stored for the history query
            try:
                async with conn.transaction():
                    await conn.execute(f"SET LOCAL statement_timeout = '{AIRCRAFT_STATEMENT_TIMEOUT}'")
                    row = await conn.fetchrow(
                        _AGG_SQL, hex_raw, PROFILE_WINDOW_DAYS, LEVEL_MAX_VRATE_FPM,
                        LEVEL_MIN_SPEED_KT, LEVEL_MIN_ALT_FT, CORRIDOR_MIN_DAYS, MAX_CORRIDOR_CELLS,
                    )
                    prof = build_profile(_agg_from_row(row)) if row else None
                    if prof is None:
                        skipped += 1
                        _ineligible_until[hex_raw] = time.monotonic() + INELIGIBLE_RETRY_H * 3600
                        continue
                    await conn.execute(
                        _UPSERT_SQL, hex_raw.upper(), prof["standard_weekdays"],
                        prof["typical_departure_hours"], prof["min_cruise_altitude"],
                        prof["max_cruise_altitude"], json.dumps(prof["spatial_corridors"]),
                    )
                    profiled += 1
            except Exception as e:
                errors += 1
                logger.warning(f"PoL profile failed for {hex_raw}: {e}")
    except Exception as e:
        logger.error(f"Error compiling Pattern-of-Life profiles: {e}", exc_info=True)
    logger.info(
        f"PoL compile: candidates={candidates} profiled={profiled} skipped={skipped} "
        f"errors={errors} elapsed={time.monotonic() - t0:.1f}s"
    )
    return profiled


def _as_utc(ts) -> datetime:
    """Coerce datetime/ISO string to an aware UTC datetime (naive = UTC; bad/None = now UTC)."""
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        except ValueError:
            ts = None
    if not isinstance(ts, datetime):
        return datetime.now(timezone.utc)
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def circular_hour_distance(a: int, b: int) -> int:
    d = abs(int(a) - int(b)) % 24
    return min(d, 24 - d)


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))


def profile_age_days(profile: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> Optional[float]:
    """Age of the profile in days, or None if it has no last_profiled_at."""
    lp = (profile or {}).get("last_profiled_at")
    if lp is None:
        return None
    now = now or datetime.now(timezone.utc)
    return (now - _as_utc(lp)).total_seconds() / 86400.0


def is_profile_fresh(profile: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> bool:
    age = profile_age_days(profile, now)
    return age is not None and age <= MAX_PROFILE_AGE_DAYS


def pol_evaluation_status(profile: Optional[Dict[str, Any]], latest_record: Optional[Dict[str, Any]]):
    """(evaluated, reason) for the API/UI. reason is '' when evaluated."""
    if not profile:
        return False, NOT_ENOUGH_HISTORY
    age = profile_age_days(profile)
    if age is None or age > MAX_PROFILE_AGE_DAYS:
        n = "unknown age" if age is None else f"{int(age)} days old"
        return False, f"Not evaluated: profile {n}"
    if latest_record and _should_exclude(latest_record):
        return False, "Not evaluated: India-related flight (excluded by policy)"
    return True, ""


WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

def _is_indian_aircraft(record: dict) -> bool:
    return classify_aircraft_nationality(record) == "India"

def _should_exclude(record: dict) -> bool:
    if not record or not isinstance(record, dict):
        return True
    if _is_indian_aircraft(record):
        return True
    orig = str(record.get('origin') or record.get('origin_airport_icao') or record.get('origin_country_code') or '').strip().lower()
    dest = str(record.get('destination') or record.get('destination_airport_icao') or record.get('destination_country_code') or '').strip().lower()
    if orig in ('india', 'in', 'ind') or dest in ('india', 'in', 'ind'):
        return True
    if any(orig.startswith(prefix) for prefix in ('va', 'vi', 'vo', 've')) and len(orig) == 4:
        return True
    if any(dest.startswith(prefix) for prefix in ('va', 'vi', 'vo', 've')) and len(dest) == 4:
        return True
    # Inside India's official outline (india_geo) -- same rule as rules.should_exclude_flight_from_rules.
    lat = record.get('lat') if record.get('lat') is not None else record.get('detected_lat')
    lon = record.get('lon') if record.get('lon') is not None else record.get('detected_lon')
    if lat is not None and lon is not None:
        try:
            float(lat), float(lon)
            return is_inside_india(lat, lon)
        except (ValueError, TypeError):
            pass
    return bool(record.get('in_india_airspace') or record.get('in_inner_zone'))

def detect_pol_deviations(record: Dict[str, Any], profile: Dict[str, Any], previous_record: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
    """Compare a live flight update against its PoL profile baseline and return deviations."""
    border_events = []
    if (
        previous_record
        and not _is_indian_aircraft(record)
        and is_india_entry(previous_record, record)
    ):
        # Resolve at evaluation time to avoid the rules/pol_engine import cycle.
        try:
            from .rules import get_rule_by_code
        except ImportError:
            from rules import get_rule_by_code
        rule = get_rule_by_code('RULE-005')
        if rule and rule.get('enabled', True):
            country = classify_aircraft_nationality(record)
            border_events.append({
                "type": "boundary_violation",
                "desc": f"{country} aircraft entered India airspace.",
                "rule_code": "RULE-005",
                "severity_level": rule.get('severity_level') or 'medium',
            })
    if _should_exclude(record):
        return border_events
    deviations = border_events
    if not profile or not is_profile_fresh(profile):
        return deviations  # stale/missing profile: not evaluated (never "normal")

    ts = _as_utc(record.get("timestamp"))
    cur_weekday, cur_hour = ts.weekday(), ts.hour
    standard_weekdays = list(profile.get("standard_weekdays") or [])
    typical_hours = list(profile.get("typical_departure_hours") or [])

    # Atypical day (D>=7 not persisted; see module docstring)
    if standard_weekdays and cur_weekday not in standard_weekdays:
        deviations.append({
            "type": "temporal_deviation",
            "desc": f"Operating on atypical day of week ({ts.strftime('%A')}, UTC).",
            "value": ts.strftime('%A'),
            "baseline": [WEEKDAY_NAMES[w] for w in sorted(standard_weekdays) if 0 <= w <= 6],
        })

    # Atypical hour (circular distance)
    if typical_hours:
        min_diff = min(circular_hour_distance(cur_hour, h) for h in typical_hours)
        if min_diff > HOUR_TOLERANCE_H:
            deviations.append({
                "type": "temporal_deviation",
                "desc": f"Operating at atypical hour ({cur_hour:02d}:00 UTC), {min_diff} h from nearest typical hour.",
                "value": cur_hour,
                "baseline": sorted(typical_hours),
            })

    # Atypical altitude: only in level flight, only if a band exists
    min_alt, max_alt = profile.get("min_cruise_altitude"), profile.get("max_cruise_altitude")
    if min_alt is not None and max_alt is not None:
        alt = parse_alt(record.get("alt_geom") or record.get("alt_baro"))
        spd = parse_spd(record.get("ground_speed"))
        vr = record.get("vertical_rate")
        if vr is None:
            vr = record.get("baro_rate")
        try:
            level = vr is not None and abs(float(vr)) <= LEVEL_MAX_VRATE_FPM
        except (TypeError, ValueError):
            level = False
        if level and spd > LEVEL_MIN_SPEED_KT and alt > LEVEL_MIN_ALT_FT and (alt < min_alt or alt > max_alt):
            deviations.append({
                "type": "kinematic_deviation",
                "desc": f"Cruising at atypical altitude ({alt:,} ft). Typical: {min_alt:,} - {max_alt:,} ft.",
                "value": alt,
                "baseline": [min_alt, max_alt],
            })

    # Off corridor (great-circle km to nearest cell centre)
    lat, lon = record.get("lat"), record.get("lon")
    try:
        grids = _load_json(profile.get("spatial_corridors"), [])
        if lat is not None and lon is not None and len(grids) >= CORRIDOR_MIN_CELLS_FOR_CHECK:
            lat, lon = float(lat), float(lon)
            min_dist = min(haversine_km(lat, lon, float(g[0]), float(g[1])) for g in grids)
            if min_dist > CORRIDOR_MAX_DISTANCE_KM:
                deviations.append({
                    "type": "spatial_deviation",
                    "desc": f"Diverging from historical routing corridor by {round(min_dist, 1)} km.",
                    "value": round(min_dist, 1),
                    "baseline": f"{len(grids)} cells, limit {CORRIDOR_MAX_DISTANCE_KM:g} km",
                })
    except Exception as e:
        logger.error(f"Error evaluating spatial corridor: {e}")

    return deviations
