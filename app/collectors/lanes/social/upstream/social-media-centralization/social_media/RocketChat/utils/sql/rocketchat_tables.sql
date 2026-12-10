-- ============================================================
-- Rocket.Chat tables for the social monitoring database
-- Safe to re-run. Matches the LIVE layout (author_*, text, posted_at, ...).
-- Run: psql "postgresql://USER:PASSWORD@HOST:PORT/DBNAME" -f utils/sql/rocketchat_tables.sql
-- ============================================================

-- 1) Shared run table (also used by the other platform scrapers)
CREATE TABLE IF NOT EXISTS scraper_runs (
    run_id              UUID PRIMARY KEY,
    platform            VARCHAR(50)  NOT NULL,
    scraper_name        VARCHAR(100) NOT NULL,
    target_type         VARCHAR(30),
    started_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    finished_at         TIMESTAMPTZ,
    status              VARCHAR(20)  NOT NULL DEFAULT 'RUNNING',
    targets_loaded      INTEGER DEFAULT 0,
    targets_processed   INTEGER DEFAULT 0,
    items_processed     INTEGER DEFAULT 0,
    items_saved         INTEGER DEFAULT 0,
    duplicates          INTEGER DEFAULT 0,
    errors              INTEGER DEFAULT 0,
    error_summary       JSONB,
    status_message      TEXT
);
CREATE INDEX IF NOT EXISTS idx_scraper_runs_platform_started
    ON scraper_runs (platform, started_at DESC);

-- 2) Messages table (live layout). Only created if it does not exist yet.
--    embedding (pgvector) is NOT created here: it already exists on the live table,
--    and the vector dimension is owned by your embedding job.
CREATE TABLE IF NOT EXISTS rocketchat_messages (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID,
    message_id          TEXT NOT NULL,               -- Rocket.Chat message _id
    channel_id          TEXT,
    channel_name        TEXT,
    channel_url         TEXT,
    workspace_url       TEXT NOT NULL,
    text                TEXT,
    message_type        TEXT,                        -- Rocket.Chat "t" (NULL = regular message)
    author_user_id      TEXT,
    author_name         TEXT,
    author_username     TEXT,
    author_nickname     TEXT,
    author_bio          TEXT,
    author_profile_url  TEXT,
    attachments         JSONB,
    attachment_count    INTEGER NOT NULL DEFAULT 0,
    research            JSONB,
    posted_at           TIMESTAMPTZ,
    collected_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    raw_data            JSONB,
    language            TEXT,
    detected_language   TEXT,
    translated_text     TEXT,
    text_search         TSVECTOR
);

-- 3) Columns / indexes that may be missing on the live table
ALTER TABLE rocketchat_messages ADD COLUMN IF NOT EXISTS run_id UUID;

CREATE UNIQUE INDEX IF NOT EXISTS uq_rocketchat_messages_ws_msg
    ON rocketchat_messages (workspace_url, message_id);       -- dedup key (live data has 0 duplicates)
CREATE INDEX IF NOT EXISTS idx_rocketchat_messages_posted_at
    ON rocketchat_messages (posted_at DESC);
CREATE INDEX IF NOT EXISTS idx_rocketchat_messages_collected_at
    ON rocketchat_messages (collected_at DESC);
CREATE INDEX IF NOT EXISTS idx_rocketchat_messages_channel_name
    ON rocketchat_messages (channel_name);
CREATE INDEX IF NOT EXISTS idx_rocketchat_messages_author
    ON rocketchat_messages (author_username);
CREATE INDEX IF NOT EXISTS idx_rocketchat_messages_type
    ON rocketchat_messages (message_type);
CREATE INDEX IF NOT EXISTS idx_rocketchat_messages_run
    ON rocketchat_messages (run_id);
CREATE INDEX IF NOT EXISTS idx_rocketchat_messages_tsv
    ON rocketchat_messages USING GIN (text_search);

-- 4) Per-platform run view (same 12 columns the dashboard reads)
--    items_loaded    = messages fetched from the API
--    items_processed = saved + duplicates
--    rows_inserted   = new rows saved
CREATE OR REPLACE VIEW rocketchat_pipeline_run AS
SELECT
    run_id,
    scraper_name                 AS pipeline_name,
    status,
    started_at,
    finished_at,
    items_processed              AS items_loaded,
    (items_saved + duplicates)   AS items_processed,
    items_saved                  AS rows_inserted,
    duplicates                   AS duplicates_skipped,
    errors,
    error_summary,
    status_message
FROM scraper_runs
WHERE LOWER(platform) IN ('rocket-chat', 'rocket_chat', 'rocketchat', 'rocket.chat');