"""Tables for user areas and per-user AIR-001 airport choices (idempotent; run by the API and the ingestor)."""
S = "flight_tracking_adsb"
STATEMENTS = [
    f"""CREATE TABLE IF NOT EXISTS {S}.user_areas (
         id            SERIAL PRIMARY KEY,
         owner_user_id INTEGER,
         owner_email   TEXT NOT NULL,
         name          TEXT NOT NULL,
         shape         TEXT NOT NULL CHECK (shape IN ('circle', 'polygon')),
         geometry      JSONB NOT NULL,
         center_lat    DOUBLE PRECISION NOT NULL,
         center_lon    DOUBLE PRECISION NOT NULL,
         radius_km     DOUBLE PRECISION,
         bbox          JSONB NOT NULL,
         area_km2      DOUBLE PRECISION NOT NULL,
         source        TEXT NOT NULL DEFAULT 'drawn',            -- drawn | imported | migrated
         import_file   TEXT,
         created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
       )""",
    f"CREATE INDEX IF NOT EXISTS idx_user_areas_owner ON {S}.user_areas (owner_email)",
    # an area's alerts come from one zone alert rule linked to it
    f"ALTER TABLE {S}.user_zone_alert_rules ADD COLUMN IF NOT EXISTS area_id INTEGER",
    f"CREATE UNIQUE INDEX IF NOT EXISTS idx_zone_rules_area ON {S}.user_zone_alert_rules (area_id) WHERE area_id IS NOT NULL",
    # effective dates / times of an area's alerts (geofence_schedule.py); NULL = always active
    f"ALTER TABLE {S}.user_zone_alert_rules ADD COLUMN IF NOT EXISTS schedule JSONB",
    # a user's own changes to the system AIR-001 airport list: action 'add' (also watch) or 'remove' (do not tell me about)
    f"""CREATE TABLE IF NOT EXISTS {S}.user_airport_overrides (
         owner_user_id INTEGER NOT NULL,
         ident         TEXT NOT NULL,
         action        TEXT NOT NULL CHECK (action IN ('add', 'remove')),
         updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         PRIMARY KEY (owner_user_id, ident)
       )""",
    # a user's own version of a core rule (see rule_overrides.py): only what they changed, plus which alert streams they want
    f"""CREATE TABLE IF NOT EXISTS {S}.user_rule_overrides (
         owner_user_id    INTEGER NOT NULL,
         rule_code        TEXT NOT NULL,
         owner_email      TEXT NOT NULL DEFAULT '',
         mode             TEXT NOT NULL DEFAULT 'both' CHECK (mode IN ('original', 'edited', 'both')),
         thresholds       JSONB NOT NULL DEFAULT '{{}}'::jsonb,
         add_countries    JSONB NOT NULL DEFAULT '[]'::jsonb,
         remove_countries JSONB NOT NULL DEFAULT '[]'::jsonb,
         add_airports     JSONB NOT NULL DEFAULT '[]'::jsonb,
         remove_airports  JSONB NOT NULL DEFAULT '[]'::jsonb,
         severity         TEXT,
         channels         JSONB NOT NULL DEFAULT '{{}}'::jsonb,
         base_snapshot    JSONB NOT NULL DEFAULT '{{}}'::jsonb,
         created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         PRIMARY KEY (owner_user_id, rule_code)
       )""",
    # airports chosen with the first version of the per-user AIR-001 list move over (idempotent; they keep getting only their own list)
    f"""INSERT INTO {S}.user_rule_overrides (owner_user_id, rule_code, mode, add_airports, remove_airports)
        SELECT owner_user_id, 'AIR-001', 'edited',
               COALESCE(jsonb_agg(ident) FILTER (WHERE action = 'add'), '[]'::jsonb),
               COALESCE(jsonb_agg(ident) FILTER (WHERE action = 'remove'), '[]'::jsonb)
          FROM {S}.user_airport_overrides GROUP BY owner_user_id
        ON CONFLICT DO NOTHING""",
]


def apply_sync(cur):
    for s in STATEMENTS:
        cur.execute(s)


async def apply_async(conn):
    for s in STATEMENTS:
        await conn.execute(s)
