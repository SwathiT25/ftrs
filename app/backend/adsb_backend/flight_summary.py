"""One row per aircraft per UTC day (`flight_day_summary`) with resolved origin / destination / registration country.

Why: `tactical_flight_history` holds ~2.5M observation rows a day (52 GB). The Statistics page asked it for counts, category
breakdowns and country filters on columns that are mostly empty (origin/destination country is not stored there at all), so a
history view scanned millions of rows (> 5 min). This table is the roll-up the page reads instead: a few thousand rows a day,
indexed on the filter columns, rebuilt per day from the observations (idempotent) and kept current for today every few minutes.

Countries are resolved once, here:
  origin       = country of the origin airport (airport_country), else the country the aircraft was first seen over
  destination  = country of the destination airport, else the country it was last seen over
  registration = country stored on the observations, else the ICAO hex block
The `*_basis` columns say which rule produced the value ('airport' | 'position' | 'registry' | 'hex-block').

Sync (psycopg2) on purpose: used by the ingestor, the backfill CLI and the API start-up.
Run a backfill:  python -m adsb_backend.flight_summary --backfill [--days N]    (resumable; skips days already built)
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone

import psycopg2.extras

try:
    from . import mil_airspace
except ImportError:                                  # ingestor imports its modules flat
    import mil_airspace

S = "flight_tracking_adsb"
HIST = f"{S}.tactical_flight_history"
BAD_AIRPORTS = ("", "----", "NAN", "NONE", "N/A")

STATEMENTS = [
    f"""CREATE TABLE IF NOT EXISTS {S}.airport_country (
          ident   TEXT PRIMARY KEY,
          country TEXT NOT NULL
        )""",
    f"""CREATE TABLE IF NOT EXISTS {S}.flight_day_summary (
          day                 DATE NOT NULL,
          hex                 TEXT NOT NULL,
          callsign            TEXT, registration TEXT, aircraft_type TEXT,
          aircraft_category   TEXT NOT NULL DEFAULT 'Unknown',
          aircraft_subcategory TEXT NOT NULL DEFAULT 'Unknown',
          reg_country         TEXT, reg_basis TEXT,
          origin_country      TEXT, origin_basis TEXT, origin_airport TEXT,
          destination_country TEXT, destination_basis TEXT, destination_airport TEXT,
          first_ts TIMESTAMPTZ, last_ts TIMESTAMPTZ,
          first_lat DOUBLE PRECISION, first_lon DOUBLE PRECISION,
          last_lat DOUBLE PRECISION, last_lon DOUBLE PRECISION,
          last_alt DOUBLE PRECISION, last_speed DOUBLE PRECISION, last_heading DOUBLE PRECISION, last_squawk TEXT,
          source              TEXT,
          obs_count           INTEGER NOT NULL DEFAULT 0,
          built_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          PRIMARY KEY (day, hex)
        )""",
    f"CREATE INDEX IF NOT EXISTS idx_fds_origin ON {S}.flight_day_summary (lower(origin_country), day)",
    f"CREATE INDEX IF NOT EXISTS idx_fds_dest ON {S}.flight_day_summary (lower(destination_country), day)",
    f"CREATE INDEX IF NOT EXISTS idx_fds_reg ON {S}.flight_day_summary (lower(reg_country), day)",
    f"CREATE INDEX IF NOT EXISTS idx_fds_cat ON {S}.flight_day_summary (aircraft_category, day)",
    f"CREATE INDEX IF NOT EXISTS idx_fds_hex ON {S}.flight_day_summary (hex, day)",
    f"CREATE INDEX IF NOT EXISTS idx_fds_last ON {S}.flight_day_summary (day, last_ts DESC)",
    # per-day ingestion totals for the Data Health tab (counting the observation table live took minutes)
    f"""CREATE TABLE IF NOT EXISTS {S}.daily_ingest_stats (
          day DATE PRIMARY KEY, records BIGINT NOT NULL, unique_hexes INTEGER NOT NULL,
          adsb BIGINT NOT NULL DEFAULT 0, fr24 BIGINT NOT NULL DEFAULT 0, opensky BIGINT NOT NULL DEFAULT 0,
          last_ts TIMESTAMPTZ, built_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )""",
]


def apply_sync(cur):
    for sql in STATEMENTS:
        cur.execute(sql)


async def apply_async(conn):
    for sql in STATEMENTS:
        await conn.execute(sql)


def _hex_block_country(hex_code):
    try:
        try:
            from . import nationality
        except ImportError:
            import nationality
        return nationality._hex_block_country(hex_code)
    except Exception:
        return None


# ── airports → country (by the airport's own coordinates, so names match the country polygons everywhere else) ──
def build_airport_countries(conn, force=False):
    """Fill airport_country from master_airport_locations. Cheap to re-run: only airports not yet mapped."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {S}.airport_country")
        have = cur.fetchone()[0]
        cur.execute(f"""SELECT ident, gps_code, iata_code, latitude_deg, longitude_deg FROM {S}.master_airport_locations
                         WHERE latitude_deg IS NOT NULL AND longitude_deg IS NOT NULL""")
        rows = cur.fetchall()
        if have and not force and have >= len(rows) * 0.9:
            return have
        out = {}
        for ident, gps, iata, lat, lon in rows:
            c = mil_airspace.airspace_of(lat, lon)
            if not c:
                continue
            for key in (ident, gps, iata):
                k = str(key or "").strip().upper()
                if k and k not in BAD_AIRPORTS and k not in out:
                    out[k] = c
        psycopg2.extras.execute_values(
            cur, f"INSERT INTO {S}.airport_country (ident, country) VALUES %s ON CONFLICT (ident) DO UPDATE SET country = EXCLUDED.country",
            list(out.items()), page_size=5000)
    conn.commit()
    return len(out)


def load_airport_countries(conn):
    with conn.cursor() as cur:
        cur.execute(f"SELECT ident, country FROM {S}.airport_country")
        return dict(cur.fetchall())


# ── per-day build ──
_BUILD_SQL = f"""
WITH b AS MATERIALIZED (
    SELECT hex, timestamp, lat, lon, callsign, registration, aircraft_type, aircraft_category, aircraft_subcategory, reg_country,
           origin_airport_icao, destination_airport_icao, last_seen_source, alt_baro, alt_geom, ground_speed, heading, squawk
      FROM {HIST}
     WHERE timestamp >= %(t0)s AND timestamp < %(t1)s
       AND (aircraft_category IS NULL OR aircraft_category <> 'Private')
       AND (aircraft_type IS NULL OR LOWER(aircraft_type) NOT IN ('private', 'private_jet'))
       AND (%(hexes)s::text[] IS NULL OR hex = ANY(%(hexes)s::text[]))
), agg AS (
    SELECT hex, count(*) AS obs, min(timestamp) AS first_ts, max(timestamp) AS last_ts,
           mode() WITHIN GROUP (ORDER BY upper(origin_airport_icao)) FILTER (WHERE upper(origin_airport_icao) NOT IN ('', '----', 'NAN')) AS o_icao,
           mode() WITHIN GROUP (ORDER BY upper(destination_airport_icao)) FILTER (WHERE upper(destination_airport_icao) NOT IN ('', '----', 'NAN')) AS d_icao,
           mode() WITHIN GROUP (ORDER BY reg_country) FILTER (WHERE reg_country IS NOT NULL AND lower(reg_country) NOT IN ('', 'unknown', 'foreign')) AS reg_c,
           mode() WITHIN GROUP (ORDER BY last_seen_source) AS src
      FROM b GROUP BY hex
), f AS (
    SELECT DISTINCT ON (hex) hex, lat AS f_lat, lon AS f_lon FROM b WHERE lat IS NOT NULL AND lon IS NOT NULL ORDER BY hex, timestamp
), l AS (
    SELECT DISTINCT ON (hex) hex, lat AS l_lat, lon AS l_lon, callsign, registration, aircraft_type,
           COALESCE(aircraft_category, 'Unknown') AS cat, COALESCE(aircraft_subcategory, 'Unknown') AS sub,
           alt_baro, alt_geom, ground_speed, heading, squawk
      FROM b ORDER BY hex, timestamp DESC
)
SELECT agg.hex, agg.obs, agg.first_ts, agg.last_ts, agg.o_icao, agg.d_icao, agg.reg_c, agg.src,
       f.f_lat, f.f_lon, l.l_lat, l.l_lon, l.callsign, l.registration, l.aircraft_type, l.cat, l.sub,
       l.alt_baro, l.alt_geom, l.ground_speed, l.heading, l.squawk
  FROM agg JOIN l USING (hex) LEFT JOIN f USING (hex)
"""

_UPSERT_SQL = f"""
INSERT INTO {S}.flight_day_summary
 (day, hex, callsign, registration, aircraft_type, aircraft_category, aircraft_subcategory, reg_country, reg_basis,
  origin_country, origin_basis, origin_airport, destination_country, destination_basis, destination_airport,
  first_ts, last_ts, first_lat, first_lon, last_lat, last_lon, last_alt, last_speed, last_heading, last_squawk, source, obs_count)
VALUES %s
ON CONFLICT (day, hex) DO UPDATE SET
  callsign = EXCLUDED.callsign, registration = EXCLUDED.registration, aircraft_type = EXCLUDED.aircraft_type,
  aircraft_category = EXCLUDED.aircraft_category, aircraft_subcategory = EXCLUDED.aircraft_subcategory,
  reg_country = EXCLUDED.reg_country, reg_basis = EXCLUDED.reg_basis,
  origin_country = EXCLUDED.origin_country, origin_basis = EXCLUDED.origin_basis, origin_airport = EXCLUDED.origin_airport,
  destination_country = EXCLUDED.destination_country, destination_basis = EXCLUDED.destination_basis, destination_airport = EXCLUDED.destination_airport,
  first_ts = EXCLUDED.first_ts, last_ts = EXCLUDED.last_ts, first_lat = EXCLUDED.first_lat, first_lon = EXCLUDED.first_lon,
  last_lat = EXCLUDED.last_lat, last_lon = EXCLUDED.last_lon, last_alt = EXCLUDED.last_alt, last_speed = EXCLUDED.last_speed,
  last_heading = EXCLUDED.last_heading, last_squawk = EXCLUDED.last_squawk, source = EXCLUDED.source,
  obs_count = EXCLUDED.obs_count, built_at = NOW()
"""


def _alt(alt_geom, alt_baro):
    if alt_geom:
        return float(alt_geom)
    try:
        return float(alt_baro)
    except (TypeError, ValueError):
        return 0.0


def resolve(row, airports):
    """(reg_country, reg_basis, origin, origin_basis, origin_airport, dest, dest_basis, dest_airport) for one aggregated flight."""
    o_icao, d_icao = row["o_icao"], row["d_icao"]
    reg, reg_basis = row["reg_c"], "registry"
    if not reg:
        reg = _hex_block_country(row["hex"])
        reg_basis = "hex-block" if reg else None
    origin = airports.get(o_icao) if o_icao else None
    o_basis = "airport" if origin else None
    if not origin and row["f_lat"] is not None:
        origin = mil_airspace.airspace_of(row["f_lat"], row["f_lon"])
        o_basis = "position" if origin else None
    dest = airports.get(d_icao) if d_icao else None
    d_basis = "airport" if dest else None
    if not dest and row["l_lat"] is not None:
        dest = mil_airspace.airspace_of(row["l_lat"], row["l_lon"])
        d_basis = "position" if dest else None
    return reg, reg_basis, origin, o_basis, o_icao, dest, d_basis, d_icao


def build_day(conn, day, airports, hexes=None):
    """(Re)build the summary rows of one UTC day (or only the given hexes of it). Returns the number of flights written."""
    t0 = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=1)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SET LOCAL statement_timeout = 0")
        cur.execute(_BUILD_SQL, {"t0": t0, "t1": t1, "hexes": list(hexes) if hexes else None})
        rows = cur.fetchall()
    out = []
    for r in rows:
        reg, rb, oc, ob, oa, dc, db, da = resolve(r, airports)
        out.append((day, r["hex"], r["callsign"], r["registration"], r["aircraft_type"], r["cat"], r["sub"], reg, rb, oc, ob, oa, dc, db, da,
                    r["first_ts"], r["last_ts"], r["f_lat"], r["f_lon"], r["l_lat"], r["l_lon"], _alt(r["alt_geom"], r["alt_baro"]),
                    r["ground_speed"], r["heading"], r["squawk"], r["src"] or "ADSB", r["obs"]))
    with conn.cursor() as cur:
        if out:
            psycopg2.extras.execute_values(cur, _UPSERT_SQL, out, page_size=2000)
        if not hexes:                                    # full day rebuild: drop flights that no longer have rows
            cur.execute(f"DELETE FROM {S}.flight_day_summary WHERE day = %s AND hex <> ALL(%s::text[])", (day, [o[1] for o in out] or ["-"]))
    conn.commit()
    return len(out)


def refresh_recent(conn, airports, minutes=20):
    """Keep today current: recompute today's row of every aircraft seen in the last `minutes` (plus yesterday's near midnight)."""
    now = datetime.now(timezone.utc)
    with conn.cursor() as cur:
        cur.execute(f"SELECT DISTINCT hex FROM {HIST} WHERE timestamp >= %s", (now - timedelta(minutes=minutes),))
        hexes = [r[0] for r in cur.fetchall()]
    conn.commit()
    n = 0
    refresh_daily_stats(conn)
    if hexes:
        n += build_day(conn, now.date(), airports, hexes)
        if (now - timedelta(minutes=minutes)).date() != now.date():
            n += build_day(conn, (now - timedelta(minutes=minutes)).date(), airports, hexes)
    return n


def build_daily_stats(conn, day):
    """(Re)build one day of daily_ingest_stats from the observations."""
    t0 = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = 0")
        cur.execute(f"""
            INSERT INTO {S}.daily_ingest_stats (day, records, unique_hexes, adsb, fr24, opensky, last_ts)
            SELECT %s::date, COUNT(*), COUNT(DISTINCT hex),
                   COUNT(*) FILTER (WHERE UPPER(last_seen_source) LIKE 'ADSB%%' OR UPPER(last_seen_source) LIKE 'ADS-B%%'), COUNT(*) FILTER (WHERE UPPER(last_seen_source) = 'FR24' OR UPPER(last_seen_source) = 'FLIGHTRADAR24'),
                   COUNT(*) FILTER (WHERE UPPER(last_seen_source) LIKE 'OPEN%%'), MAX(timestamp)
              FROM {HIST} WHERE timestamp >= %s AND timestamp < %s
            ON CONFLICT (day) DO UPDATE SET records = EXCLUDED.records, unique_hexes = EXCLUDED.unique_hexes, adsb = EXCLUDED.adsb,
                   fr24 = EXCLUDED.fr24, opensky = EXCLUDED.opensky, last_ts = EXCLUDED.last_ts, built_at = NOW()""",
                    (day, t0, t0 + timedelta(days=1)))
    conn.commit()


def refresh_daily_stats(conn, keep_days=8):
    """Today is always rebuilt; each of the last `keep_days` days is built once."""
    today = datetime.now(timezone.utc).date()
    with conn.cursor() as cur:
        cur.execute(f"SELECT day FROM {S}.daily_ingest_stats WHERE day >= %s", (today - timedelta(days=keep_days),))
        have = {r[0] for r in cur.fetchall()}
    conn.commit()
    for i in range(keep_days + 1):
        d = today - timedelta(days=i)
        if d == today or d not in have or (i == 1):          # yesterday is redone once more after midnight
            build_daily_stats(conn, d)


def days_built(conn):
    with conn.cursor() as cur:
        cur.execute(f"SELECT day, count(*) FROM {S}.flight_day_summary GROUP BY day")
        return {d: c for d, c in cur.fetchall()}


def backfill(conn, days=None, log=print):
    """Build every missing past day that has history (today is always rebuilt). Resumable; one day per transaction."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT (min(timestamp) AT TIME ZONE 'UTC')::date FROM {HIST}")
        first = cur.fetchone()[0]
    conn.commit()
    today = datetime.now(timezone.utc).date()
    if first is None:
        return 0
    if days:
        first = max(first, today - timedelta(days=days - 1))
    airports = load_airport_countries(conn)
    have = days_built(conn)
    total, d = 0, first
    while d <= today:
        if d == today or d not in have:
            t = datetime.now()
            n = build_day(conn, d, airports)
            total += n
            log(f"[flight_summary] {d}: {n} flights in {(datetime.now() - t).total_seconds():.0f}s")
        d += timedelta(days=1)
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--days", type=int, default=None)
    ap.add_argument("--airports", action="store_true", help="rebuild the airport -> country table")
    args = ap.parse_args()
    sys.path.insert(0, ".")
    import ingest_shakti as ing                      # run from the ingestor directory / container
    conn = ing.get_conn()
    with conn.cursor() as cur:
        apply_sync(cur)
    conn.commit()
    print(f"airports mapped: {build_airport_countries(conn, force=args.airports)}")
    if args.backfill:
        print(f"flights written: {backfill(conn, args.days)}")


if __name__ == "__main__":
    main()
