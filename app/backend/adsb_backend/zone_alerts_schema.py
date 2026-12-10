"""Tables for user-specific zone alert rules (idempotent; run by the API and the ingestor)."""
STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.user_zone_alert_rules (
         id              SERIAL PRIMARY KEY,
         owner_email     TEXT NOT NULL,
         name            TEXT NOT NULL,
         enabled         BOOLEAN NOT NULL DEFAULT TRUE,
         zone_ids        TEXT[] NOT NULL,
         events          TEXT[] NOT NULL,
         dwell_minutes   INTEGER NOT NULL DEFAULT 10,
         categories      TEXT[] NOT NULL DEFAULT ARRAY['military'],
         country_mode    TEXT NOT NULL DEFAULT 'any',          -- any | foreign | list
         countries       TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
         min_alt_ft      INTEGER,
         max_alt_ft      INTEGER,
         min_speed_kts   INTEGER,
         severity        TEXT NOT NULL DEFAULT 'high',
         notify_email    BOOLEAN NOT NULL DEFAULT TRUE,
         cooldown_minutes INTEGER NOT NULL DEFAULT 60,
         max_per_hour    INTEGER NOT NULL DEFAULT 20,
         created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
       )""",
    "CREATE INDEX IF NOT EXISTS idx_zone_rules_owner ON flight_tracking_adsb.user_zone_alert_rules (owner_email)",
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.zone_alert_state (
         rule_id    INTEGER NOT NULL,
         hex        TEXT NOT NULL,
         state      JSONB NOT NULL,
         updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         PRIMARY KEY (rule_id, hex)
       )""",
]


def apply_sync(cur):
    for s in STATEMENTS:
        cur.execute(s)


async def apply_async(conn):
    for s in STATEMENTS:
        await conn.execute(s)
