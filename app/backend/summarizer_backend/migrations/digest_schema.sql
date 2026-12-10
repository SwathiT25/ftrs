-- Daily Digest subscription (settings) and run history.
-- Targets: shaktidb_news (NEWS_PG_* connection), same database as app_users/alert_sessions --
-- see alert_sessions_schema.sql's header for why this database, not a JSON file, is the source
-- of truth here: every user gets their own private settings row and history, keyed by
-- user_id, so one account's digest is never visible to another.
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE).

BEGIN;

-- One row per user: a user has at most one digest subscription, so user_id is the primary key
-- rather than a surrogate id. ON DELETE CASCADE (unlike alert_sessions.created_by's RESTRICT):
-- this is the user's own private config, not a shared audit trail another user's view depends
-- on, so it should simply disappear with the account.
CREATE TABLE IF NOT EXISTS digest_settings (
    user_id     BIGINT PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    keyword     TEXT NOT NULL,
    to_emails   TEXT[] NOT NULL,
    send_at_local TEXT NOT NULL DEFAULT '07:00',
    timezone    TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    enabled     BOOLEAN NOT NULL DEFAULT true,
    countries   TEXT[] NOT NULL DEFAULT '{}',
    root_codes  TEXT[] NOT NULL DEFAULT '{}',
    event_codes TEXT[] NOT NULL DEFAULT '{}',
    mode        TEXT NOT NULL DEFAULT 'current' CHECK (mode IN ('current', 'complete')),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- id stays a client-visible TEXT key (uuid4 hex, same shape the old JSON-file store minted)
-- rather than switching callers over to a new integer id.
CREATE TABLE IF NOT EXISTS digest_history (
    id      TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    date    TEXT NOT NULL,
    keyword TEXT NOT NULL,
    count   INTEGER NOT NULL DEFAULT 0,
    status  TEXT NOT NULL,
    error   TEXT,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS digest_history_user_sent_at ON digest_history(user_id, sent_at DESC);

-- v4 taxonomy selections (services/taxonomy_v4.py), searched alongside the keyword. Additive.
ALTER TABLE digest_settings ADD COLUMN IF NOT EXISTS taxonomy_codes TEXT[] NOT NULL DEFAULT '{}';

-- Per-run tracking (2026-10-18). All nullable and additive: older code neither reads nor writes them, nothing is
-- dropped, and rows written before this have NULLs (the UI shows what it has). The store reads them only when the
-- column exists (digest_store._history_columns), so a failed ALTER cannot break a run.
ALTER TABLE digest_history ADD COLUMN IF NOT EXISTS recipients     TEXT[];       -- who the mail was addressed to
ALTER TABLE digest_history ADD COLUMN IF NOT EXISTS scheduled_for  TIMESTAMPTZ;   -- the send-time slot this run belongs to
ALTER TABLE digest_history ADD COLUMN IF NOT EXISTS run_type       TEXT;          -- 'scheduled' | 'test'
ALTER TABLE digest_history ADD COLUMN IF NOT EXISTS attempt        INTEGER;       -- 1, 2, 3 ... within the slot
ALTER TABLE digest_history ADD COLUMN IF NOT EXISTS error_kind     TEXT;          -- machine category, see scheduler.classify_error

COMMIT;
