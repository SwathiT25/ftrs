"""Find aircraft by where they actually flew: a country or region, over a chosen time window.

Why not registration country or the stored airspace/origin fields: registration is the aircraft's nationality (often only predicted), and the
stored origin/destination and `current_airspace` fields are filled on a small share of rows. Position is always there, so everything here is
decided from the sightings (tactical_flight_history) tested against polygons:

  area      a country (land + 12 nautical miles of sea, as the military rules use) together with that country's EEZ and ADIZ zones, or a
            region = several countries. Optional `near_km` widens it by a margin around the country edge.
  visit     consecutive in-area sightings of one aircraft with no gap of VISIT_GAP_MIN minutes or more
  roles     inside        any airborne sighting in the area
            landed        airborne, then on the ground, inside the area
            took_off      on the ground, then airborne, inside the area
            departed_from first sighting of a sortie is low or on the ground inside the area (nothing seen in the VISIT_GAP_MIN before)
            arrived_at    last sighting of a sortie is low or on the ground inside the area (nothing seen in the VISIT_GAP_MIN after)
            passed_through  sighted before and after the visit, and neither end is low/on the ground in the area
            near          only outside the area but within near_km of it
Pure functions plus one DB function; the endpoint is in main_v3.py.
"""
import asyncio
import math
from datetime import datetime, timedelta, timezone

try:
    from . import mil_airspace as ma
    from . import zones_data
    from .mil_rules import is_grounded
except ImportError:
    import mil_airspace as ma
    import zones_data
    from mil_rules import is_grounded

VISIT_GAP_MIN = 60
LOW_FT = 6000                      # at or below this the aircraft is taking off / landing rather than cruising
MAX_WINDOW_HOURS = 24 * 365
MAX_ROWS = 600_000
ROLES = ("inside", "landed", "took_off", "departed_from", "arrived_at", "passed_through", "near")

REGIONS = {
    "South Asia": ["India", "Pakistan", "Bangladesh", "Sri Lanka", "Nepal", "Bhutan", "Maldives", "Afghanistan"],
    "Middle East": ["Iran", "Iraq", "Israel", "Jordan", "Kuwait", "Lebanon", "Oman", "Qatar", "Saudi Arabia", "Syria", "Turkey",
                    "United Arab Emirates", "Yemen", "Bahrain", "Palestine"],
    "Central Asia": ["Kazakhstan", "Uzbekistan", "Turkmenistan", "Kyrgyzstan", "Tajikistan"],
    "East Asia": ["China", "Japan", "South Korea", "North Korea", "Mongolia", "Taiwan"],
    "South-East Asia": ["Myanmar", "Thailand", "Vietnam", "Laos", "Cambodia", "Malaysia", "Singapore", "Indonesia", "Philippines", "Brunei",
                        "Timor-Leste"],
    "Caucasus": ["Georgia", "Armenia", "Azerbaijan"],
    "Eastern Europe": ["Russia", "Ukraine", "Belarus", "Poland", "Romania", "Moldova"],
}
_REGION_PREFIX = "region:"


def _norm(name):
    return str(name or "").strip().lower()


def _countries():
    ma._load()
    return sorted({p[4] for p in ma._parts})


def _iso_by_country():
    idx = zones_data.get_index()
    out = {}
    for f in idx.features.values():
        p = f["properties"]
        if p.get("layer") in ("EEZ", "ADIZ") and p.get("country") and p.get("iso"):
            out.setdefault(_norm(ma._canon(p["country"])), set()).add(p["iso"])
    return out


def catalog():
    """For the picker: regions and countries, each with whether it also carries EEZ / ADIZ zones."""
    iso = _iso_by_country()
    idx = zones_data.get_index()
    layers = {}
    for f in idx.features.values():
        p = f["properties"]
        if p.get("iso"):
            layers.setdefault(p["iso"], set()).add(p.get("layer"))
    countries = []
    for name in _countries():
        isos = iso.get(_norm(name), set())
        has = set().union(*[layers.get(i, set()) for i in isos]) if isos else set()
        countries.append({"id": name, "name": name, "eez": "EEZ" in has, "adiz": "ADIZ" in has})
    known = {c["name"] for c in countries}
    regions = [{"id": _REGION_PREFIX + r, "name": r, "countries": [c for c in cs if c in known]} for r, cs in REGIONS.items()]
    return {"regions": regions, "countries": countries}


def resolve_area(ids):
    """ids: country names and/or 'region:<name>'. -> {countries: set, zone_ids: [...], bbox: (min_lat, max_lat, min_lon, max_lon)}"""
    names = set()
    known = {_norm(c): c for c in _countries()}
    for raw in ids:
        raw = str(raw).strip()
        if raw.lower().startswith(_REGION_PREFIX):
            region = next((r for r in REGIONS if _norm(r) == _norm(raw[len(_REGION_PREFIX):])), None)
            if not region:
                raise ValueError(f"Unknown region: {raw}")
            names |= {known[_norm(c)] for c in REGIONS[region] if _norm(c) in known}
        elif _norm(raw) in known:
            names.add(known[_norm(raw)])
        else:
            raise ValueError(f"Unknown country: {raw}")
    if not names:
        raise ValueError("Pick at least one country or region.")
    iso = _iso_by_country()
    isos = set().union(*[iso.get(_norm(n), set()) for n in names])
    idx = zones_data.get_index()
    zone_ids = [zid for zid, f in idx.features.items() if f["properties"].get("iso") in isos and f["properties"].get("layer") in ("EEZ", "ADIZ")]
    boxes = [(p[0], p[1], p[2], p[3]) for p in ma._parts if p[4] in names]
    for zid in zone_ids:
        boxes += [(s[0], s[1], s[2], s[3]) for s in idx._shapes.get(zid, ())]
    bbox = (min(b[0] for b in boxes), max(b[1] for b in boxes), min(b[2] for b in boxes), max(b[3] for b in boxes))
    return {"countries": names, "zone_ids": zone_ids, "bbox": bbox}


def inside_area(area, lat, lon):
    if ma.airspace_of(lat, lon) in area["countries"]:
        return True
    return bool(area["zone_ids"]) and bool(zones_data.get_index().containing(lat, lon, area["zone_ids"]))


def _edge_km(area, lat, lon, limit_km):
    """Distance from the point to the nearest selected country's land edge, or None if farther than limit_km."""
    pad = limit_km / 111.0 + 0.05
    best = None
    for mn_la, mx_la, mn_lo, mx_lo, name, rings in ma._parts:
        if name not in area["countries"]:
            continue
        w = pad / max(0.2, math.cos(math.radians(lat)))
        if mn_la - pad <= lat <= mx_la + pad and mn_lo - w <= lon <= mx_lo + w:
            d = ma._ring_dist_km(lat, lon, rings[0])
            if best is None or d < best:
                best = d
    return best if best is not None and best <= limit_km else None


def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _low(row):
    if is_grounded(row):
        return True
    alt = _num(row.get("alt_geom") if row.get("alt_geom") is not None else row.get("alt_baro"))
    return alt is not None and alt <= LOW_FT


def classify(sightings, area, near_km=0, gap_min=VISIT_GAP_MIN):
    """sightings: one aircraft's rows sorted by time [{timestamp, lat, lon, alt_baro, alt_geom, ground_speed}, ...].
    Returns (visits, roles). Each visit: {start, end, roles, first, last}. 'departed_from' / 'arrived_at' / 'passed_through' also need the
    neighbouring sightings, so this returns for each visit the data to ask for them: `needs_before` / `needs_after` timestamps."""
    gap = timedelta(minutes=gap_min)
    tagged = []
    for r in sightings:
        la, lo = _num(r.get("lat")), _num(r.get("lon"))
        if la is None or lo is None:
            continue
        ins = inside_area(area, la, lo)
        near = False
        if not ins and near_km:
            near = _edge_km(area, la, lo, near_km) is not None
        tagged.append((r, ins, near))
    visits, cur = [], None
    for r, ins, near in tagged:
        if not (ins or near):
            continue
        ts = r["timestamp"]
        if cur is None or ts - cur["end_ts"] >= gap:
            cur = {"rows": [], "start_ts": ts, "end_ts": ts}
            visits.append(cur)
        cur["rows"].append((r, ins))
        cur["end_ts"] = ts
    out = []
    for v in visits:
        rows = v["rows"]
        inside_rows = [r for r, ins in rows if ins]
        roles = set()
        if inside_rows:
            roles.add("inside")
            grounded = [is_grounded(r) for r in inside_rows]
            if any(grounded):
                for a, b in zip(grounded, grounded[1:]):
                    if not a and b:
                        roles.add("landed")
                    if a and not b:
                        roles.add("took_off")
        else:
            roles.add("near")
        out.append({"start": v["start_ts"], "end": v["end_ts"], "roles": roles, "inside_rows": inside_rows, "first_row": rows[0][0], "last_row": rows[-1][0],
                    "first_inside": rows[0][1], "last_inside": rows[-1][1], "first_low": _low(rows[0][0]), "last_low": _low(rows[-1][0])})
    return out


def finish_roles(visit, had_before, had_after):
    """Add the roles that depend on neighbouring sightings (anything seen in the gap_min before/after the visit)."""
    roles = set(visit["roles"])
    if visit["first_inside"] and visit["first_low"] and not had_before:
        roles.add("departed_from")
    if visit["last_inside"] and visit["last_low"] and not had_after:
        roles.add("arrived_at")
    if "inside" in roles and had_before and had_after and not ({"departed_from", "arrived_at", "landed", "took_off"} & roles):
        roles.add("passed_through")
    return roles


def parse_window(hours=None, start=None, end=None, now=None):
    now = now or datetime.now(timezone.utc)
    is_custom = bool(start or end)
    if is_custom:
        try:
            ws = datetime.fromisoformat(str(start).replace("Z", "+00:00")) if start else None
            we = datetime.fromisoformat(str(end).replace("Z", "+00:00")) if end else now
        except ValueError:
            raise ValueError("Start and end must be ISO date-times, for example 2026-10-16T00:00:00Z.")
        ws = ws or (we - timedelta(hours=24))
        ws = ws if ws.tzinfo else ws.replace(tzinfo=timezone.utc)
        we = we if we.tzinfo else we.replace(tzinfo=timezone.utc)
    else:
        h = float(hours or 24)
        we, ws = now, now - timedelta(hours=h)
    if we <= ws:
        raise ValueError("The end of the time window must be after its start.")
    if not is_custom and we - ws > timedelta(hours=MAX_WINDOW_HOURS):
        raise ValueError(f"The preset time window can be at most {MAX_WINDOW_HOURS // 24} days.")
    return ws.astimezone(timezone.utc), min(we.astimezone(timezone.utc), now)


async def search(conn, area, ws, we, roles=None, near_km=0, category=None, reg_country=None, limit=300):
    """Run the search. Returns {"aircraft": [...], "window": {...}, "truncated": bool}."""
    roles = set(roles or ROLES)
    mn_la, mx_la, mn_lo, mx_lo = area["bbox"]
    pad = near_km / 111.0 + 0.1
    rows = await conn.fetch(
        """
        SELECT hex, timestamp, lat, lon, alt_baro, alt_geom, ground_speed, callsign, registration, reg_country, aircraft_category, aircraft_subcategory,
               aircraft_type
        FROM flight_tracking_adsb.tactical_flight_history
        WHERE timestamp >= $1 AND timestamp <= $2 AND lat BETWEEN $3 AND $4 AND lon BETWEEN $5 AND $6
        ORDER BY hex, timestamp
        LIMIT $7
        """,
        ws, we, mn_la - pad, mx_la + pad, mn_lo - pad, mx_lo + pad, MAX_ROWS)
    truncated = len(rows) >= MAX_ROWS
    by_hex = {}
    for r in rows:
        by_hex.setdefault(r["hex"], []).append(dict(r))
    def _classify_all():                # CPU-bound: keep it off the event loop
        found = {}
        for hx, sightings in by_hex.items():
            visits = classify(sightings, area, near_km)
            if visits:
                found[hx] = (sightings, visits)
        return found
    per_hex = await asyncio.to_thread(_classify_all)
    pending = [(hx, v) for hx, (_s, visits) in per_hex.items() for v in visits]      # need the neighbour lookup
    gap = timedelta(minutes=VISIT_GAP_MIN)
    before, after = {}, {}
    if pending:
        hexes = [p[0] for p in pending]
        starts = [p[1]["start"] for p in pending]
        ends = [p[1]["end"] for p in pending]
        # anything seen in the gap before a visit starts / after it ends, anywhere (index on hex, timestamp)
        b = await conn.fetch(
            """SELECT v.i, EXISTS (SELECT 1 FROM flight_tracking_adsb.tactical_flight_history h WHERE h.hex = v.hex AND h.timestamp < v.t0
                                    AND h.timestamp >= v.t0 - $3::interval AND h.timestamp >= $4) AS seen
               FROM unnest($1::text[], $2::timestamptz[]) WITH ORDINALITY AS v(hex, t0, i)""", hexes, starts, gap, ws)
        a = await conn.fetch(
            """SELECT v.i, EXISTS (SELECT 1 FROM flight_tracking_adsb.tactical_flight_history h WHERE h.hex = v.hex AND h.timestamp > v.t1
                                    AND h.timestamp <= v.t1 + $3::interval AND h.timestamp <= $4) AS seen
               FROM unnest($1::text[], $2::timestamptz[]) WITH ORDINALITY AS v(hex, t1, i)""", hexes, ends, gap, we)
        before = {r["i"] - 1: r["seen"] for r in b}
        after = {r["i"] - 1: r["seen"] for r in a}
    results = []
    k = 0
    for hx, (sightings, visits) in per_hex.items():
        agg_roles, out_visits = set(), []
        for v in visits:
            # a visit that starts at the very start of the window (or ends at its end) may continue outside it: do not call it a departure/arrival
            hb = before.get(k, True) or v["start"] - ws < gap
            ha = after.get(k, True) or we - v["end"] < gap
            k += 1
            rl = finish_roles(v, hb, ha)
            agg_roles |= rl
            out_visits.append({"start": v["start"].isoformat(), "end": v["end"].isoformat(), "roles": sorted(rl),
                               "first": {"lat": _num(v["first_row"]["lat"]), "lon": _num(v["first_row"]["lon"]), "at": v["first_row"]["timestamp"].isoformat()},
                               "last": {"lat": _num(v["last_row"]["lat"]), "lon": _num(v["last_row"]["lon"]), "at": v["last_row"]["timestamp"].isoformat()}})
        if not (agg_roles & roles):
            continue
        last = sightings[-1]
        info = next((s for s in reversed(sightings) if s.get("callsign")), last)
        cat = info.get("aircraft_category") or ""
        if category and category != "any" and category.lower() not in str(cat).lower() + " " + str(info.get("aircraft_subcategory") or "").lower():
            continue
        if reg_country and reg_country.strip().lower() not in str(info.get("reg_country") or "").lower():
            continue
        lv = max(out_visits, key=lambda x: x["end"])
        results.append({"hex": hx, "callsign": info.get("callsign"), "registration": info.get("registration"), "reg_country": info.get("reg_country"),
                        "category": cat, "aircraft_type": info.get("aircraft_type"), "roles": sorted(agg_roles & roles),
                        "visits": out_visits, "last_seen_in_area": lv["end"], "lat": lv["last"]["lat"], "lon": lv["last"]["lon"]})
    results.sort(key=lambda r: r["last_seen_in_area"], reverse=True)
    return {"aircraft": results[:limit], "total": len(results), "truncated": truncated or len(results) > limit,
            "window": {"start": ws.isoformat(), "end": we.isoformat()}}


# ── fast path: read the visits kept by area_tracker (no scan of the raw history) ──────────────────────────────────────
DEFAULT_ROLES = tuple(r for r in ROLES if r != "near")


def visit_roles(v, ws, we):
    """Roles of one stored visit within the window [ws, we]."""
    roles = {"inside"}
    if v["landed"]:
        roles.add("landed")
    if v["took_off"]:
        roles.add("took_off")
    if v["first_low"] and not v["had_before"] and v["first_seen"] >= ws:
        roles.add("departed_from")
    if v["closed"] and v["last_low"] and v["had_after"] is False and v["last_seen"] <= we:
        roles.add("arrived_at")
    if v["closed"] and v["had_before"] and v["had_after"] and not (roles & {"departed_from", "arrived_at", "landed", "took_off"}):
        roles.add("passed_through")
    return roles


async def search_visits(conn, area, ws, we, roles=None, category=None, reg_country=None, limit=300):
    wanted = set(roles or DEFAULT_ROLES) - {"near"}
    rows = await conn.fetch(
        """SELECT * FROM flight_tracking_adsb.aircraft_area_visits
           WHERE country = ANY($1::text[]) AND last_seen >= $2 AND first_seen <= $3 ORDER BY hex, first_seen""",
        sorted(area["countries"]), ws, we)
    coverage = await conn.fetchval("SELECT min(first_seen) FROM flight_tracking_adsb.aircraft_area_visits")
    by_hex = {}
    for r in rows:
        by_hex.setdefault(r["hex"], []).append(dict(r))
    results = []
    for hx, visits in by_hex.items():
        agg, out = set(), []
        for v in visits:
            rl = visit_roles(v, ws, we)
            agg |= rl
            out.append({"start": v["first_seen"].isoformat(), "end": v["last_seen"].isoformat(), "country": v["country"], "roles": sorted(rl),
                        "first": {"lat": v["first_lat"], "lon": v["first_lon"], "at": v["first_seen"].isoformat()},
                        "last": {"lat": v["last_lat"], "lon": v["last_lon"], "at": v["last_seen"].isoformat()}})
        if not (agg & wanted):
            continue
        info = next((v for v in reversed(visits) if v.get("callsign")), visits[-1])
        cat = info.get("category") or ""
        if category and category != "any" and category.lower() not in str(cat).lower():
            continue
        if reg_country and reg_country.strip().lower() not in str(info.get("reg_country") or "").lower():
            continue
        lv = max(out, key=lambda x: x["end"])
        results.append({"hex": hx, "callsign": info.get("callsign"), "registration": info.get("registration"), "reg_country": info.get("reg_country"),
                        "category": cat, "aircraft_type": info.get("aircraft_type"), "roles": sorted(agg & wanted), "visits": out[-8:],
                        "last_seen_in_area": lv["end"], "lat": lv["last"]["lat"], "lon": lv["last"]["lon"]})
    results.sort(key=lambda r: r["last_seen_in_area"], reverse=True)
    return {"aircraft": results[:limit], "total": len(results), "truncated": len(results) > limit,
            "window": {"start": ws.isoformat(), "end": we.isoformat()}, "covers_from": coverage.isoformat() if coverage else None}
