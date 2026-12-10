-- =============================================================================
-- create_tables_youtube1.sql
-- =============================================================================
-- Schema for the three Postgres tables YOUTUBE1's pipelines read/write.
-- Derived directly from the actual SQL statements in:
--   scripts/keywordScraper_v2.py        (insert_comments, upsert_video_metadata)
--   scripts/channel_monitor_v2.py       (insert_comments, upsert_video_metadata)
--   scripts/video_metadata_enricher_v2.py (SELECT_SQL, UPDATE_SQL)
--   utils/PipelineRunLogger.py          (_insert_run, _update_run)
--
-- Safe to re-run: every statement is idempotent (IF NOT EXISTS).
-- Run with, e.g.:
--   psql "postgresql://rakshitha:<password>@10.10.116.170:35432/fortress_ntxx_db" \
--        -f create_tables_youtube1.sql
-- =============================================================================


-- =============================================================================
-- TABLE 1: youtube_monitoring_data
-- -----------------------------------------------------------------------------
-- One row per comment (or reply). Written by insert_comments() in both
-- keywordScraper_v2.py and channel_monitor_v2.py via:
--   INSERT INTO youtube_monitoring_data (...) VALUES (...)
--   ON CONFLICT (comment_id) DO NOTHING
-- comment_id must therefore be the PRIMARY KEY (or otherwise UNIQUE) for that
-- ON CONFLICT target to work.
-- =============================================================================
CREATE TABLE IF NOT EXISTS youtube_monitoring_data (
    comment_id              TEXT PRIMARY KEY,

    -- Discovery context
    keyword_group            TEXT,               -- keyword (Pipeline 1) or channel name (Pipeline 2) this row came from
    source                   TEXT,                -- always 'YouTube'

    -- Channel info
    channel_name              TEXT,
    channel_id                 TEXT,

    -- Video info (denormalized onto every comment row)
    video_id                    TEXT,
    video_title                  TEXT,
    video_description             TEXT,
    video_url                      TEXT,
    video_published_at              TEXT,          -- stored as the raw ISO string from YouTube, not parsed
    video_view_count                 BIGINT,
    video_like_count                  BIGINT,
    video_comment_count               BIGINT,       -- estimated comment count from the video page (video_comment_count_est)

    -- Comment thread structure
    parent_id                          TEXT,        -- NULL for top-level comments, parent comment_id for replies
    is_reply                            BOOLEAN,
    reply_count                          INTEGER,

    -- Comment author
    author_display_name                   TEXT,
    author_channel_id                      TEXT,

    -- Comment content
    comment_text                            TEXT,
    like_count                               INTEGER,

    -- Comment timing
    published_at                              TIMESTAMPTZ,   -- currently always written as NULL by both pipelines (reserved column)
    updated_at                                 TIMESTAMPTZ,  -- currently always written as NULL by both pipelines (reserved column)
    published_date_est                          TIMESTAMPTZ, -- best-effort estimate parsed from published_time_text
    published_time_text                          TEXT,        -- raw relative text from YouTube, e.g. "3 days ago"
    extraction_time                               TIMESTAMPTZ,-- when this row was scraped

    -- Comment flags
    is_edited                                      BOOLEAN,
    is_verified                                     BOOLEAN,
    is_creator                                       BOOLEAN
);

CREATE INDEX IF NOT EXISTS idx_ymd_video_id        ON youtube_monitoring_data (video_id);
CREATE INDEX IF NOT EXISTS idx_ymd_channel_id       ON youtube_monitoring_data (channel_id);
CREATE INDEX IF NOT EXISTS idx_ymd_keyword_group     ON youtube_monitoring_data (keyword_group);
CREATE INDEX IF NOT EXISTS idx_ymd_parent_id          ON youtube_monitoring_data (parent_id);
CREATE INDEX IF NOT EXISTS idx_ymd_extraction_time     ON youtube_monitoring_data (extraction_time);


-- =============================================================================
-- TABLE 2: youtube_video_metadata
-- -----------------------------------------------------------------------------
-- One row per unique video. Written by TWO different steps:
--   1. upsert_video_metadata() in keywordScraper_v2.py / channel_monitor_v2.py
--      — inserts a new row (or updates the view/like/comment counts on an
--      existing one) via:
--        INSERT INTO youtube_video_metadata (...) VALUES (...)
--        ON CONFLICT (video_id) DO UPDATE SET ...
--      video_id must therefore be the PRIMARY KEY (or otherwise UNIQUE).
--      transcript_fetch_status is intentionally left NULL on insert (no
--      DEFAULT below) — that NULL is exactly what video_metadata_enricher_v2.py
--      looks for to know a row is pending enrichment:
--        SELECT * FROM youtube_video_metadata WHERE transcript_fetch_status IS NULL
--   2. video_metadata_enricher_v2.py's UPDATE_SQL — fills in the
--      transcript_*/importance_*/duration_* columns and sets
--      transcript_fetch_status to a non-NULL value once processed, via:
--        UPDATE youtube_video_metadata SET ... WHERE video_id = :video_id
-- =============================================================================
CREATE TABLE IF NOT EXISTS youtube_video_metadata (
    video_id                    TEXT PRIMARY KEY,

    -- Written by Pipeline 1 / 2 (upsert_video_metadata)
    keyword_group                 TEXT,
    source                          TEXT DEFAULT 'YouTube',
    channel_name                     TEXT,
    channel_id                        TEXT,
    video_title                        TEXT,
    video_url                           TEXT,
    video_description                    TEXT,
    video_published_at                    TEXT,     -- raw ISO string from YouTube, not parsed
    video_view_count                       BIGINT,
    video_like_count                        BIGINT,
    video_comment_count                      BIGINT,
    created_at                                TIMESTAMPTZ DEFAULT NOW(),
    updated_at                                 TIMESTAMPTZ DEFAULT NOW(),

    -- Written by Pipeline 3 (video_metadata_enricher_v2 — UPDATE_SQL)
    -- Left NULL until enrichment runs; transcript_fetch_status IS NULL is
    -- the enricher's own "pending work" queue, so do NOT give it a DEFAULT.
    video_duration_seconds       INTEGER,
    video_duration_minutes        NUMERIC(10, 2),

    transcript_available            BOOLEAN,
    transcript_language              TEXT,
    transcript_word_count             INTEGER,
    transcript_length_chars            INTEGER,
    transcript_text                     TEXT,        -- can be long; TEXT has no practical size limit in Postgres

    importance_score                     NUMERIC(10, 4),
    importance_bucket                     TEXT,       -- 'HIGH' | 'MEDIUM' | 'LOW'

    last_transcript_attempt                TIMESTAMPTZ,
    last_enrichment_attempt                 TIMESTAMPTZ,

    -- Possible values seen in video_metadata_enricher_v2.py:
    --   NULL            -> pending, not yet processed (the enricher's queue)
    --   'SUCCESS'
    --   'NO_TRANSCRIPT'
    --   'ERROR'
    --   'IP_BLOCKED'
    --   'NETWORK_ERROR'
    --   'PROCESSING'
    --   'PRIVATE_VIDEO'
    --   'VIDEO_UNAVAILABLE'
    --   'VIDEO_REMOVED'
    --   'COPYRIGHT_BLOCKED'
    --   'AGE_RESTRICTED'
    --   'COUNTRY_BLOCKED'
    --   'GOVERNMENT_BLOCKED'
    transcript_fetch_status                  TEXT,
    transcript_error                          TEXT
);

CREATE INDEX IF NOT EXISTS idx_yvm_channel_id              ON youtube_video_metadata (channel_id);
CREATE INDEX IF NOT EXISTS idx_yvm_keyword_group             ON youtube_video_metadata (keyword_group);
CREATE INDEX IF NOT EXISTS idx_yvm_updated_at                 ON youtube_video_metadata (updated_at);
-- Most important index for this table: video_metadata_enricher_v2.py's core
-- query is "WHERE transcript_fetch_status IS NULL" (or IN (...) for
-- --retry-ip-blocked mode) every single run — without this index that
-- becomes a full table scan as the table grows.
CREATE INDEX IF NOT EXISTS idx_yvm_transcript_fetch_status      ON youtube_video_metadata (transcript_fetch_status);


-- =============================================================================
-- TABLE 3: pipeline_runs
-- -----------------------------------------------------------------------------
-- One row per pipeline invocation (Pipeline 1, 2, or 3 each create their own
-- run row). Written by utils/PipelineRunLogger.py:
--   _insert_run() -> INSERT INTO pipeline_runs (...) VALUES (...)          [no ON CONFLICT — run_id is always new, from uuid.uuid4()]
--   _update_run() -> UPDATE pipeline_runs SET ... WHERE run_id = :run_id   [called when the run finishes]
-- =============================================================================
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id                    UUID PRIMARY KEY,     -- generated client-side via uuid.uuid4() in PipelineRunLogger.__init__

    -- Written at run start (_insert_run)
    pipeline_name               TEXT NOT NULL,       -- e.g. 'keywordscraper_v2', 'channel_monitor_v2', 'video_metadata_enricher_v2' (lower-cased by PipelineRunLogger)
    item_type                    TEXT NOT NULL,       -- upper-cased by PipelineRunLogger, e.g. 'KEYWORD', 'CHANNEL', 'VIDEO'
    started_at                    TIMESTAMPTZ NOT NULL,
    status                         TEXT NOT NULL,      -- 'RUNNING' at insert time, updated to a final status at finish

    -- Written at run finish (_update_run)
    finished_at                     TIMESTAMPTZ,
    duration_seconds                 NUMERIC(12, 3),

    items_loaded                      INTEGER DEFAULT 0,
    items_processed                    INTEGER DEFAULT 0,

    rows_collected                      INTEGER DEFAULT 0,
    rows_inserted                        INTEGER DEFAULT 0,
    video_metadata_upserted               INTEGER DEFAULT 0,
    duplicates_skipped                     INTEGER DEFAULT 0,

    warnings                                INTEGER DEFAULT 0,   -- warning COUNT for this run
    warning_summary                          JSONB,               -- structured breakdown, cast from JSON text by the app
    errors                                    INTEGER DEFAULT 0,  -- error COUNT for this run
    error_summary                              JSONB,

    status_message                              TEXT
);

CREATE INDEX IF NOT EXISTS idx_pr_pipeline_name    ON pipeline_runs (pipeline_name);
CREATE INDEX IF NOT EXISTS idx_pr_started_at         ON pipeline_runs (started_at);
CREATE INDEX IF NOT EXISTS idx_pr_status              ON pipeline_runs (status);


-- =============================================================================
-- Done. Verify with:
--   \dt youtube_monitoring_data youtube_video_metadata pipeline_runs
--   \d youtube_video_metadata
-- =============================================================================