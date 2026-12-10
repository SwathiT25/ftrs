"""Area visits, kept up to date as aircraft are processed, so "who flew in / landed in / took off from / left <country>" is a lookup.

Searching the raw history for this meant reading millions of rows (a 7-day search timed out). Instead every sighting is tagged with the country
it is in (land + 12 nm of sea, else that country's EEZ / ADIZ) and consecutive sightings in one country form a *visit*, stored in
`aircraft_area_visits`. A visit records what the area search needs:

  first_low / last_low   the first / last sighting was low (<= 6,000 ft) or on the ground
  landed / took_off      airborne then grounded / grounded then airborne inside the visit
  had_before             the aircraft was sighted (anywhere) in the hour before the visit began   -> not "departed from" if true
  had_after              ... in the hour after it ended (NULL while the visit is open)            -> not "arrived at" if true
A visit ends when the aircraft is seen in another country or over open sea (had_after = true) or is not seen for 60 minutes (had_after = false).

One tracker class serves the ingestor (live) and the replay/backfill over history, so both give identical answers.
"""
import math
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import psycopg2.extras

try:
    from . import mil_airspace as ma
    from . import zones_data
    from .mil_rules import is_grounded
except ImportError:
    import mil_airspace as ma
    import zones_data
    from mil_rules import is_grounded

SCHEMA = "flight_tracking_adsb"
GAP = timedelta(minutes=60)
LOW_FT = 6000

STATEMENTS = [
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.aircraft_area_visits (
          id          BIGSERIAL PRIMARY KEY,
          hex         TEXT NOT NULL,
          country     TEXT NOT NULL,
          first_seen  TIMESTAMPTZ NOT NULL,
          last_seen   TIMESTAMPTZ NOT NULL,
          closed      BOOLEAN NOT NULL DEFAULT FALSE,
          first_lat   DOUBLE PRECISION, first_lon DOUBLE PRECISION,
          last_lat    DOUBLE PRECISION, last_lon  DOUBLE PRECISION,
          points      INTEGER NOT NULL DEFAULT 1,
          first_low   BOOLEAN NOT NULL DEFAULT FALSE,
          last_low    BOOLEAN NOT NULL DEFAULT FALSE,
          landed      BOOLEAN NOT NULL DEFAULT FALSE,
          took_off    BOOLEAN NOT NULL DEFAULT FALSE,
          had_before  BOOLEAN NOT NULL DEFAULT FALSE,
          had_after   BOOLEAN,
          callsign TEXT, registration TEXT, reg_country TEXT, category TEXT, aircraft_type TEXT,
          UNIQUE (hex, country, first_seen)
        )""",
    f"CREATE INDEX IF NOT EXISTS idx_area_visits_country_last ON {SCHEMA}.aircraft_area_visits (country, last_seen DESC)",
    f"CREATE INDEX IF NOT EXISTS idx_area_visits_hex_last ON {SCHEMA}.aircraft_area_visits (hex, last_seen DESC)",
    f"CREATE INDEX IF NOT EXISTS idx_area_visits_open ON {SCHEMA}.aircraft_area_visits (closed) WHERE NOT closed",
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.area_tracker_state (id INTEGER PRIMARY KEY, last_ts TIMESTAMPTZ NOT NULL)""",
]


def apply_sync(cur):
    for s in STATEMENTS:
        cur.execute(s)


# ── which country a point belongs to ────────────────────────────────────────────────────────────────────────────────
_zone_country = None


def _zone_index():
    """[(min_lat, max_lat, min_lon, max_lon, zone_id, country)] for every EEZ / ADIZ, built once."""
    global _zone_country
    if _zone_country is None:
        idx = zones_data.get_index()
        out = []
        for zid, f in idx.features.items():
            p = f["properties"]
            if p.get("layer") in ("EEZ", "ADIZ") and p.get("country"):
                for s in idx._shapes.get(zid, ()):
                    out.append((s[0], s[1], s[2], s[3], zid, ma._canon(p["country"])))
        _zone_country = out
    return _zone_country


@lru_cache(maxsize=262144)
def _tag_rounded(lat, lon):
    name = ma.airspace_of(lat, lon)
    if name:
        return name
    idx = zones_data.get_index()
    for mn_la, mx_la, mn_lo, mx_lo, zid, country in _zone_index():
        if mn_la <= lat <= mx_la and mn_lo <= lon <= mx_lo and idx.containing(lat, lon, [zid]):
            return country
    return None


def area_tag(lat, lon):
    """Country of the point: its land or 12 nm of sea, else the country whose EEZ / ADIZ contains it, else None (open sea / invalid)."""
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if la != la or lo != lo or not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None
    return _tag_rounded(round(la, 2), round(lo, 2))        # 0.01 degree (~1 km) cells: aircraft move through few distinct cells


def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _low(alt_baro, alt_geom, gs):
    rec = {"alt_baro": alt_baro, "alt_geom": alt_geom, "ground_speed": gs}
    if is_grounded(rec):
        return True, True
    alt = _num(alt_geom if alt_geom is not None else alt_baro)
    return (alt is not None and alt <= LOW_FT), False


def _aware(ts):
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


class AreaTracker:
    def __init__(self):
        self.open = {}          # hex -> visit dict
        self.last_any = {}      # hex -> last sighting time anywhere
        self.dirty = {}         # (hex, country, first_seen) -> visit dict, to write
        self.last_ts = None

    # --- state ---
    def load_open(self, rows):
        """rows: dict rows of unclosed visits from the table (after a restart)."""
        for r in rows:
            v = dict(r)
            v["_g"] = None
            self.open[v["hex"]] = v
            self.last_any[v["hex"]] = v["last_seen"]

    def _touch(self, v):
        self.dirty[(v["hex"], v["country"], v["first_seen"])] = v

    def _close(self, v, had_after):
        v["closed"], v["had_after"] = True, had_after
        self._touch(v)
        self.open.pop(v["hex"], None)

    # --- one sighting ---
    def feed(self, hx, ts, lat, lon, alt_baro=None, alt_geom=None, gs=None, meta=None):
        hx = str(hx or "").strip().lower()
        if not hx:
            return
        ts = _aware(ts)
        self.last_ts = ts if self.last_ts is None or ts > self.last_ts else self.last_ts
        tag = area_tag(lat, lon)
        v = self.open.get(hx)
        if v and ts - v["last_seen"] >= GAP:                       # silent for an hour: it ended where it was last seen
            self._close(v, False)
            v = None
        prev_any = self.last_any.get(hx)
        had_before = prev_any is not None and ts - prev_any < GAP
        if v and tag != v["country"]:                              # still seen, now somewhere else
            self._close(v, True)
            v = None
        self.last_any[hx] = ts
        if tag is None:
            return
        low, grounded = _low(alt_baro, alt_geom, gs)
        la, lo = _num(lat), _num(lon)
        meta = meta or {}
        if v is None:
            v = {"hex": hx, "country": tag, "first_seen": ts, "last_seen": ts, "closed": False, "first_lat": la, "first_lon": lo, "last_lat": la,
                 "last_lon": lo, "points": 1, "first_low": low, "last_low": low, "landed": False, "took_off": False, "had_before": had_before,
                 "had_after": None, "_g": grounded}
            self.open[hx] = v
        else:
            v["last_seen"], v["last_lat"], v["last_lon"], v["last_low"] = ts, la, lo, low
            v["points"] += 1
            prev = v.get("_g")
            if prev is not None:
                if not prev and grounded:
                    v["landed"] = True
                if prev and not grounded:
                    v["took_off"] = True
            v["_g"] = grounded
        for k_db, k_meta in (("callsign", "callsign"), ("registration", "registration"), ("reg_country", "reg_country"), ("category", "aircraft_category"),
                             ("aircraft_type", "aircraft_type")):
            val = meta.get(k_meta)
            if val not in (None, "", "N/A"):
                v[k_db] = str(val)[:80]
        self._touch(v)

    def sweep(self, now):
        """Close visits not refreshed for an hour (the aircraft went silent)."""
        now = _aware(now)
        for v in [v for v in self.open.values() if now - v["last_seen"] >= GAP]:
            self._close(v, False)

    def take_dirty(self):
        out = list(self.dirty.values())
        self.dirty = {}
        return out


_COLS = ("hex", "country", "first_seen", "last_seen", "closed", "first_lat", "first_lon", "last_lat", "last_lon", "points", "first_low", "last_low",
         "landed", "took_off", "had_before", "had_after", "callsign", "registration", "reg_country", "category", "aircraft_type")


def flush(cur, visits):
    """Write visits (insert or update)."""
    if not visits:
        return 0
    rows = [tuple(v.get(c) for c in _COLS) for v in visits]
    psycopg2.extras.execute_values(
        cur, f"""INSERT INTO {SCHEMA}.aircraft_area_visits ({', '.join(_COLS)}) VALUES %s
                 ON CONFLICT (hex, country, first_seen) DO UPDATE SET
                   last_seen = EXCLUDED.last_seen, closed = EXCLUDED.closed, last_lat = EXCLUDED.last_lat, last_lon = EXCLUDED.last_lon,
                   points = EXCLUDED.points, last_low = EXCLUDED.last_low, landed = EXCLUDED.landed, took_off = EXCLUDED.took_off,
                   had_after = EXCLUDED.had_after,
                   callsign = COALESCE(EXCLUDED.callsign, {SCHEMA}.aircraft_area_visits.callsign),
                   registration = COALESCE(EXCLUDED.registration, {SCHEMA}.aircraft_area_visits.registration),
                   reg_country = COALESCE(EXCLUDED.reg_country, {SCHEMA}.aircraft_area_visits.reg_country),
                   category = COALESCE(EXCLUDED.category, {SCHEMA}.aircraft_area_visits.category),
                   aircraft_type = COALESCE(EXCLUDED.aircraft_type, {SCHEMA}.aircraft_area_visits.aircraft_type)""", rows, page_size=500)
    return len(rows)


def save_state(cur, tracker):
    if tracker.last_ts:
        cur.execute(f"INSERT INTO {SCHEMA}.area_tracker_state (id, last_ts) VALUES (1, %s) ON CONFLICT (id) DO UPDATE SET last_ts = GREATEST({SCHEMA}.area_tracker_state.last_ts, EXCLUDED.last_ts)",
                    (tracker.last_ts,))


def load_tracker(conn):
    """Tracker with the unclosed visits from the table; also returns where the stored coverage ends (None on first run)."""
    t = AreaTracker()
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(f"SELECT * FROM {SCHEMA}.aircraft_area_visits WHERE NOT closed")
        t.load_open(cur.fetchall())
        cur.execute(f"SELECT last_ts FROM {SCHEMA}.area_tracker_state WHERE id = 1")
        r = cur.fetchone()
    return t, (r["last_ts"] if r else None)


def replay(conn, tracker, start, end, progress=None, chunk_hours=6):
    """Feed history between start and end through the tracker (oldest first), writing as it goes. Returns the number of sightings fed."""
    fed = 0
    t0 = _aware(start)
    end = _aware(end)
    while t0 < end:
        t1 = min(t0 + timedelta(hours=chunk_hours), end)
        with conn.cursor(name=f"area_replay_{int(t0.timestamp())}", cursor_factory=psycopg2.extras.DictCursor) as cur:
            cur.itersize = 20000
            cur.execute(f"""SELECT hex, timestamp, lat, lon, alt_baro, alt_geom, ground_speed, callsign, registration, reg_country, aircraft_category, aircraft_type
                            FROM {SCHEMA}.tactical_flight_history WHERE timestamp >= %s AND timestamp < %s AND lat IS NOT NULL AND lon IS NOT NULL
                            ORDER BY timestamp""", (t0, t1))
            for r in cur:
                tracker.feed(r["hex"], r["timestamp"], r["lat"], r["lon"], r["alt_baro"], r["alt_geom"], r["ground_speed"], r)
                fed += 1
        tracker.sweep(t1)
        with conn.cursor() as cur:
            flush(cur, tracker.take_dirty())
            save_state(cur, tracker)
        conn.commit()
        if progress:
            progress(t1, fed)
        t0 = t1
    return fed
