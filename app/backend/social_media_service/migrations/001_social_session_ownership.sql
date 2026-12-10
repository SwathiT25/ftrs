-- Social session ownership (idempotent, additive, forward-only).
-- Ported from Revamp's 004_social_session_ownership.sql.
-- Adds a caller-scoped owner_id to social_sessions so SessionStore can
-- enforce that a caller only reads, writes, or deletes their own Social
-- sessions. Never edits app/migrations/social_history.sql, which already
-- created this table under the old app/ implementation.
-- Existing rows are deliberately left NULL: their owner cannot be inferred
-- from the old schema and they are quarantined from authenticated API calls
-- until SessionStore's ownership check treats a NULL owner_id as forbidden.

BEGIN;

ALTER TABLE social_sessions
    ADD COLUMN IF NOT EXISTS owner_id TEXT;

CREATE INDEX IF NOT EXISTS social_sessions_owner ON social_sessions(owner_id);

COMMIT;
