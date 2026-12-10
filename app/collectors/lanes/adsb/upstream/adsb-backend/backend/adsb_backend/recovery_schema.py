"""Tables for aircraft verification requests and Flightradar24 flight recovery (idempotent; run at API startup).

They were created by hand on the live database when the features shipped (PR #18 Flight Recovery, PR #20 verification
queue), so a fresh database had none of them and those routes failed. Each statement mirrors the live definition and
changes nothing on a database that already has the table. Same SQL as DB/migrations/2026-11-26_verification_recovery_tables.sql.
"""
S = "flight_tracking_adsb"
STATEMENTS = [
    # a non-admin's edit to the Master Aircraft Registry waits here until an admin approves or rejects it
    f"""CREATE TABLE IF NOT EXISTS {S}.aircraft_verification_requests (
         id                    SERIAL PRIMARY KEY,
         hex                   VARCHAR(16) NOT NULL,
         registration          VARCHAR(64),
         reg_country           VARCHAR(100),
         aircraft_category     VARCHAR(64),
         aircraft_subcategory  VARCHAR(64),
         aircraft_model        VARCHAR(128),
         manufacturer          VARCHAR(128),
         registered_owner      VARCHAR(256),
         operator_code         VARCHAR(64),
         verification_notes    TEXT,
         submitted_by_id       INTEGER,
         submitted_by_username VARCHAR(128),
         submitted_by_email    VARCHAR(128),
         submitted_by_role     VARCHAR(32),
         source                VARCHAR(64) DEFAULT 'manual',
         status                VARCHAR(32) DEFAULT 'pending',
         reviewed_by           VARCHAR(128),
         reviewed_at           TIMESTAMPTZ,
         rejection_reason      TEXT,
         created_at            TIMESTAMPTZ DEFAULT NOW(),
         updated_at            TIMESTAMPTZ DEFAULT NOW()
       )""",
    f"CREATE INDEX IF NOT EXISTS idx_aircraft_ver_req_hex ON {S}.aircraft_verification_requests (UPPER(hex))",
    f"CREATE INDEX IF NOT EXISTS idx_aircraft_ver_req_status ON {S}.aircraft_verification_requests (status)",
    # one row: the Flightradar24 API credits left, refreshed from each FR24 response
    f"""CREATE TABLE IF NOT EXISTS {S}.fr24_credit_balance (
         id            INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
         balance       INTEGER NOT NULL DEFAULT 0,
         last_updated  TIMESTAMPTZ DEFAULT NOW()
       )""",
    # every flight recovery request: who asked, what was fetched, credits used, approval
    f"""CREATE TABLE IF NOT EXISTS {S}.fr24_recovery_audit_log (
         id                SERIAL PRIMARY KEY,
         user_id           TEXT,
         username          TEXT NOT NULL,
         user_role         TEXT DEFAULT 'user',
         query_val         TEXT NOT NULL,
         target_date       DATE NOT NULL,
         flight_id         TEXT,
         aircraft_reg      TEXT,
         aircraft_hex      TEXT,
         aircraft_type     TEXT,
         route             TEXT,
         waypoints_count   INTEGER DEFAULT 0,
         credits_consumed  INTEGER DEFAULT 0,
         credits_remaining INTEGER,
         status            TEXT NOT NULL,
         error_message     TEXT,
         created_at        TIMESTAMPTZ DEFAULT NOW()
       )""",
    # added with the approval workflow (PR #20)
    f"ALTER TABLE {S}.fr24_recovery_audit_log ADD COLUMN IF NOT EXISTS callsign TEXT",
    f"ALTER TABLE {S}.fr24_recovery_audit_log ADD COLUMN IF NOT EXISTS approved_by TEXT",
    f"ALTER TABLE {S}.fr24_recovery_audit_log ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ",
    f"CREATE INDEX IF NOT EXISTS idx_fr24_audit_created ON {S}.fr24_recovery_audit_log (created_at DESC)",
    f"CREATE INDEX IF NOT EXISTS idx_fr24_audit_user ON {S}.fr24_recovery_audit_log (username)",
]


def apply_sync(cur):
    for s in STATEMENTS:
        cur.execute(s)


async def apply_async(conn):
    for s in STATEMENTS:
        await conn.execute(s)
