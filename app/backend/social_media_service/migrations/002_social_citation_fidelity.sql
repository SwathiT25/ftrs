-- Social citation fidelity (idempotent and non-destructive).
-- Ported from Revamp's 005_social_citation_fidelity.sql.
--
-- The legacy app/ session_store.py persisted citations by reading id/title/
-- snippet off a Citation object that actually carries pk/author/timestamp/
-- quote_or_summary (see application/schemas.py::Citation) -- those field
-- names never matched, so every persisted citation silently lost its id,
-- author, timestamp and quote text (url/platform were the only fields that
-- happened to share a name and so survived). This migration adds the real
-- columns; session_store.py now writes and reads them directly, while
-- keeping citation_id/title/snippet as populated legacy aliases so any
-- existing consumer of the old shape keeps working.

BEGIN;

ALTER TABLE social_citations
    ADD COLUMN IF NOT EXISTS pk TEXT,
    ADD COLUMN IF NOT EXISTS author TEXT,
    ADD COLUMN IF NOT EXISTS timestamp TEXT,
    ADD COLUMN IF NOT EXISTS quote_or_summary TEXT;

-- Existing rows have no modern citation object to recover. The primary key
-- alias is deterministic, and snippet is the closest legacy equivalent of
-- quote_or_summary; later writes populate every modern field explicitly.
UPDATE social_citations
SET pk = citation_id
WHERE pk IS NULL;

UPDATE social_citations
SET quote_or_summary = snippet
WHERE quote_or_summary IS NULL
  AND snippet IS NOT NULL;

COMMIT;
