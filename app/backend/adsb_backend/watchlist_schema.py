"""Schema for the per-user watchlist + its on-task history. Idempotent; run by the API (asyncpg) and the ingestor
(psycopg2) at start-up, whichever comes first.

Ownership model
  * visibility 'shared'  : added by an admin (and every row that existed before 2026-10-12): visible to everyone,
                           alerts go to everyone.
  * visibility 'private' : added by a non-admin: visible to its owner and to admins only; alerts go to the owner
                           and the admins.
  * owner_email          : lower-cased account e-mail of whoever added the row.

On-task history
  * watch_sightings: one row per continuous period an ADS-B emission matching a watchlist entry was seen (a new
    row starts after SIGHTING_GAP_MINUTES without an emission).
"""
SIGHTING_GAP_MINUTES = 30

STATEMENTS = [
    """ALTER TABLE flight_tracking_adsb.adsb_watchlist
         ADD COLUMN IF NOT EXISTS owner_email TEXT,
         ADD COLUMN IF NOT EXISTS visibility TEXT NOT NULL DEFAULT 'shared',
         ADD COLUMN IF NOT EXISTS suggested_hex TEXT,
         ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW()""",
    # uniqueness is per owner now: two users may watch the same aircraft without touching each other's row
    "ALTER TABLE flight_tracking_adsb.adsb_watchlist DROP CONSTRAINT IF EXISTS uq_watchlist_hex_callsign",
    """CREATE UNIQUE INDEX IF NOT EXISTS uq_watchlist_owner_hex_callsign
         ON flight_tracking_adsb.adsb_watchlist (COALESCE(icao_hex, ''), COALESCE(callsign, ''), COALESCE(owner_email, ''))""",
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.watch_sightings (
         id          BIGSERIAL PRIMARY KEY,
         watch_id    INTEGER NOT NULL,
         ident       TEXT NOT NULL,
         hex         TEXT,
         callsign    TEXT,
         first_seen  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         last_seen   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         reports     INTEGER NOT NULL DEFAULT 1,
         first_lat   DOUBLE PRECISION, first_lon DOUBLE PRECISION,
         last_lat    DOUBLE PRECISION, last_lon  DOUBLE PRECISION,
         max_alt     INTEGER,
         source      TEXT
       )""",
    "CREATE INDEX IF NOT EXISTS idx_watch_sightings_watch_seen ON flight_tracking_adsb.watch_sightings (watch_id, last_seen DESC)",
    "CREATE INDEX IF NOT EXISTS idx_watch_sightings_seen ON flight_tracking_adsb.watch_sightings (last_seen DESC)",
]


def apply_sync(cur):
    for sql in STATEMENTS:
        cur.execute(sql)


async def apply_async(conn):
    for sql in STATEMENTS:
        await conn.execute(sql)
