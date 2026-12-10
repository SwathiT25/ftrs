-- Prepared migration for authenticated News chat session ownership.
-- Intentionally NOT applied by this remediation. Legacy NULL-owner sessions
-- stay inaccessible to ordinary callers; this script does not claim/delete them.
BEGIN;

ALTER TABLE news_sessions
    ADD COLUMN IF NOT EXISTS owner_id TEXT;

CREATE INDEX IF NOT EXISTS news_sessions_owner_updated
    ON news_sessions (owner_id, updated_at DESC);

COMMIT;
