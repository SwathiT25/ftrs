-- Aircraft verification queue (PR #20) and Flightradar24 flight recovery tables (PR #18).
-- Created by hand on the live DB when those features shipped; this file (and recovery_schema.py, which runs the same
-- statements at API startup) creates them on a fresh database. Idempotent: no effect where the tables already exist.

CREATE TABLE IF NOT EXISTS flight_tracking_adsb.aircraft_verification_requests (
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
       );

CREATE INDEX IF NOT EXISTS idx_aircraft_ver_req_hex ON flight_tracking_adsb.aircraft_verification_requests (UPPER(hex));

CREATE INDEX IF NOT EXISTS idx_aircraft_ver_req_status ON flight_tracking_adsb.aircraft_verification_requests (status);

CREATE TABLE IF NOT EXISTS flight_tracking_adsb.fr24_credit_balance (
         id            INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
         balance       INTEGER NOT NULL DEFAULT 0,
         last_updated  TIMESTAMPTZ DEFAULT NOW()
       );

CREATE TABLE IF NOT EXISTS flight_tracking_adsb.fr24_recovery_audit_log (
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
       );

ALTER TABLE flight_tracking_adsb.fr24_recovery_audit_log ADD COLUMN IF NOT EXISTS callsign TEXT;

ALTER TABLE flight_tracking_adsb.fr24_recovery_audit_log ADD COLUMN IF NOT EXISTS approved_by TEXT;

ALTER TABLE flight_tracking_adsb.fr24_recovery_audit_log ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_fr24_audit_created ON flight_tracking_adsb.fr24_recovery_audit_log (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_fr24_audit_user ON flight_tracking_adsb.fr24_recovery_audit_log (username);
