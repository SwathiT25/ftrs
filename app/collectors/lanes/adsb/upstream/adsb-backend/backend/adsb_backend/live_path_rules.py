"""Tuned live detectors for RULE-010 / 011 / 012 / 021 (pattern-of-life + altitude).

pol_engine / rules.detect_path_anomalies evaluate these on a single point against a stored baseline. Run live
over every trusted-military aircraft they flagged 25-30 % of the fleet in 90 minutes (RULE-010: 73 of 268
aircraft off a 15 km corridor; RULE-011/012: ~40 aircraft in 20 minutes; RULE-021: 55 alerts in 2 hours, because
fighter / helicopter climbs routinely exceed 3,000 ft in 5 minutes). The per-flight track view keeps the
original single-point rules; these are the stricter versions that may raise a *persisted alert*:

  * the baseline must be substantial (enough corridor cells / typical hours),
  * the deviation must be large (not just past a lenient tolerance),
  * and it must persist over consecutive airborne points (not a single glitchy report).

All functions are pure: rows are oldest-first dicts (tactical_flight_history columns), `profile` is a
pol_aircraft_profiles row or None. They return a list of finding dicts {anomaly_type, rule_code, at, description}.
"""
import math
from datetime import datetime, timezone

DEFAULTS = {
    # RULE-010
    "corridor_min_cells": 200,       # a rich baseline: a regular flyer, not a handful of past cells
    "corridor_min_km": 150.0,        # the old limit was 15 km (73 of 268 trusted-military aircraft in 90 min)
    "persist_points": 5,
    "spatial_persist_minutes": 30.0,
    "persist_minutes": 10.0,
    "regular_min_hours": 0,          # RULE-010: only aircraft whose profile shows a regular schedule (>= this many typical hours)
    # RULE-011
    "hour_min_diff_h": 6,            # was 2 h
    "typical_hours_min": 6,          # needs a regular schedule to deviate from
    # RULE-012
    "band_min_margin_ft": 5000,
    "band_min_level_points": 8,
    # RULE-021
    "alt_fpm_limit": 10000.0,
    "alt_fpm_limit_fast_jets": 60000.0,
    "alt_confirm_ft": 1500,
}
_FAST_JET_SUBCATS = ("fighter", "trainer", "attack")


def _ts(row):
    t = row.get("timestamp")
    if isinstance(t, datetime):
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(t).replace("Z", "+00:00"))


def _alt(row):
    for k in ("alt_geom", "alt_baro"):
        v = row.get(k)
        try:
            if v is None or str(v).strip().lower() in ("ground", "gnd", ""):
                continue
            return float(v)
        except (TypeError, ValueError):
            continue
    return None


def _gs(row):
    try:
        return float(row.get("ground_speed") or 0)
    except (TypeError, ValueError):
        return 0.0


def _airborne(row):
    a = _alt(row)
    return a is not None and a > 2000 and _gs(row) > 100


def _haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))


def _sustained(flags, rows, n, minutes):
    """Index of the last row ending a run of >= n consecutive True flags spanning >= `minutes`, else None."""
    start, best = None, None
    for i, f in enumerate(flags):
        if f:
            start = i if start is None else start
            if i - start + 1 >= n and (_ts(rows[i]) - _ts(rows[start])).total_seconds() / 60.0 >= minutes:
                best = i
        else:
            start = None
    return best


# ── RULE-010 ─────────────────────────────────────────────────────────────────────────────────
def spatial_deviation(rows, profile, p=DEFAULTS):
    cells = (profile or {}).get("spatial_corridors") or []
    if isinstance(cells, str):
        import json
        cells = json.loads(cells)
    if len(cells) < p["corridor_min_cells"] or len((profile or {}).get("typical_departure_hours") or []) < p["regular_min_hours"]:
        return []
    flags = []
    dist = {}
    for i, r in enumerate(rows):
        try:
            lat, lon = float(r["lat"]), float(r["lon"])
        except (TypeError, ValueError, KeyError):
            flags.append(False)
            continue
        d = min(_haversine(lat, lon, float(c[0]), float(c[1])) for c in cells) if _airborne(r) else 0.0
        dist[i] = d
        flags.append(d > p["corridor_min_km"])
    end = _sustained(flags, rows, p["persist_points"], p["spatial_persist_minutes"])
    if end is None:
        return []
    return [{"anomaly_type": "spatial_deviation", "rule_code": "RULE-010", "at": _ts(rows[end]),
             "description": f"Sustained departure from its historical routing corridor: {round(dist[end])} km from the nearest "
                            f"usual cell (limit {p['corridor_min_km']:g} km, held for {p['spatial_persist_minutes']:g}+ min)."}]


# ── RULE-011 ─────────────────────────────────────────────────────────────────────────────────
def temporal_deviation(rows, profile, p=DEFAULTS):
    if not profile or not rows:
        return []
    hours = sorted(profile.get("typical_departure_hours") or [])
    weekdays = list(profile.get("standard_weekdays") or [])
    if len(hours) < p["typical_hours_min"] or not weekdays:
        return []
    airborne = [r for r in rows if _airborne(r)]
    if len(airborne) < p["persist_points"]:
        return []
    last = airborne[-1]
    t = _ts(last)
    diff = min(min((t.hour - h) % 24, (h - t.hour) % 24) for h in hours)
    if diff >= p["hour_min_diff_h"] and t.weekday() not in weekdays:       # BOTH an unusual day and an unusual hour
        return [{"anomaly_type": "temporal_deviation", "rule_code": "RULE-011", "at": t,
                 "description": f"Operating on an unusual day ({t.strftime('%A')}) and {diff} h from any usual hour "
                                f"({t.hour:02d}:00 UTC; usual: {', '.join(f'{h:02d}' for h in hours)})."}]
    return []


# ── RULE-012 ─────────────────────────────────────────────────────────────────────────────────
def kinematic_deviation(rows, profile, p=DEFAULTS):
    lo, hi = (profile or {}).get("min_cruise_altitude"), (profile or {}).get("max_cruise_altitude")
    if lo is None or hi is None:
        return []
    flags = []
    for r in rows:
        a = _alt(r)
        level = a is not None and a > 5000 and _gs(r) > 150 and abs(float(r.get("vertical_rate") or 0)) <= 300
        flags.append(bool(level and (a < lo - p["band_min_margin_ft"] or a > hi + p["band_min_margin_ft"])))
    end = _sustained(flags, rows, p["band_min_level_points"], p["persist_minutes"])
    if end is None:
        return []
    a = _alt(rows[end])
    return [{"anomaly_type": "kinematic_deviation", "rule_code": "RULE-012", "at": _ts(rows[end]),
             "description": f"Level cruise at {round(a):,} ft, more than {p['band_min_margin_ft']:,} ft outside its usual "
                            f"band ({lo:,}-{hi:,} ft), held for {p['persist_minutes']:g}+ min."}]


# ── RULE-021 ─────────────────────────────────────────────────────────────────────────────────
def altitude_jump(rows, profile=None, p=DEFAULTS):
    """Implied climb/descent rate beyond what the airframe class can do, and the new level holds (not a spike)."""
    out = []
    sub = str(rows[-1].get("aircraft_subcategory") or "").lower() if rows else ""
    limit = p["alt_fpm_limit_fast_jets"] if any(s in sub for s in _FAST_JET_SUBCATS) else p["alt_fpm_limit"]
    for i in range(2, len(rows) - 1):
        a_pre, a0, a1, a2 = _alt(rows[i - 2]), _alt(rows[i - 1]), _alt(rows[i]), _alt(rows[i + 1])
        if None in (a_pre, a0, a1, a2) or min(a0, a1) < 500 or max(a0, a1) > 65000:
            continue
        dt = (_ts(rows[i]) - _ts(rows[i - 1])).total_seconds() / 60.0
        if not 0 < dt <= 5:
            continue
        fpm = abs(a1 - a0) / dt
        # a real jump leaves an established level and settles at a new one; a single glitchy report
        # (and its return to the old level) does neither
        if fpm > limit and abs(a0 - a_pre) <= p["alt_confirm_ft"] and abs(a2 - a1) <= p["alt_confirm_ft"]:
            out.append({"anomaly_type": "extreme_altitude_change", "rule_code": "RULE-021", "at": _ts(rows[i]),
                        "description": f"Altitude jumped {round(a0):,} -> {round(a1):,} ft in {dt * 60:.0f} s "
                                       f"(implied {round(fpm):,} ft/min, beyond what this aircraft class does)."})
    return out[-1:]


def evaluate_all(rows, profile, p=DEFAULTS):
    found = []
    for fn in (spatial_deviation, temporal_deviation, kinematic_deviation, altitude_jump):
        found.extend(fn(rows, profile, p))
    return found
