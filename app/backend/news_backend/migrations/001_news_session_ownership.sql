-- News session ownership (idempotent, additive, forward-only).
-- Mirrors social_media_service/migrations/001_social_session_ownership.sql.
-- Adds a caller-scoped owner_id to news_sessions so SessionStore can
-- enforce that a caller only reads, writes, or deletes their own News
-- sessions, and so a caller with no session_id cached locally (a fresh
-- browser, a different device, or cleared storage) can recover their own
-- most recently active session instead of starting a new, disconnected one.
-- Existing rows are deliberately left NULL: their owner cannot be inferred
-- from the old schema. A NULL owner_id on a session row is treated as
-- "unowned" and allowed through rather than forbidden, matching social's
-- SessionStore._assert_owner (a caller only gets 403 when the session has a
-- *recorded* owner that differs from them, never for an unowned one).

BEGIN;

ALTER TABLE news_sessions
    ADD COLUMN IF NOT EXISTS owner_id TEXT;

CREATE INDEX IF NOT EXISTS news_sessions_owner ON news_sessions(owner_id);

COMMIT;
