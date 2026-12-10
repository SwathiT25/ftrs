-- Run this connected to shaktidb_social, schema "public"
-- (same schema mastodon_posts / mastodon_pipeline_run live in --
-- these tables are unqualified, so they land in public just like those).
--
--   Host: 10.10.116.215   Port: 13366   Database: shaktidb_social
--   User: social-media    Password: <redacted>

-- ============================================================
-- 1. truthsocial_posts -- same shape/spirit as mastodon_posts,
--    field names swapped to match collector.py's actual JSON
--    output (post_id, author_handle, text_html, text_plain,
--    topic, matched_variant, topic_score, engagement.*, source).
-- ============================================================
CREATE TABLE IF NOT EXISTS truthsocial_posts (
    post_id                 VARCHAR(50)  PRIMARY KEY,
    url                     TEXT,
    created_at              TIMESTAMPTZ,

    text_html               TEXT,
    text_plain               TEXT,

    author_id               VARCHAR(50),
    author_handle           TEXT,
    author_display_name     TEXT,

    topic                   TEXT,
    matched_variant         VARCHAR(255),
    topic_score             NUMERIC(4,3),

    media                   JSONB        DEFAULT '[]',

    replies_count            INTEGER      DEFAULT 0,
    reblogs_count            INTEGER      DEFAULT 0,
    favourites_count         INTEGER      DEFAULT 0,

    source                  VARCHAR(50),
    collected_at             TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_tsp_topic          ON truthsocial_posts (topic);
CREATE INDEX IF NOT EXISTS idx_tsp_author_handle  ON truthsocial_posts (author_handle);
CREATE INDEX IF NOT EXISTS idx_tsp_created_at     ON truthsocial_posts (created_at);
CREATE INDEX IF NOT EXISTS idx_tsp_collected_at   ON truthsocial_posts (collected_at);
CREATE INDEX IF NOT EXISTS idx_tsp_matched_variant ON truthsocial_posts (matched_variant);

-- ============================================================
-- 2. truthsocial_pipeline_run -- same column shape as
--    mastodon_pipeline_run, item_type default swapped to KEYWORD
--    since collector.py batches by topic/keyword variant, not
--    hashtag.
-- ============================================================
CREATE TABLE IF NOT EXISTS truthsocial_pipeline_run (
    id                      BIGSERIAL PRIMARY KEY,
    run_id                  UUID NOT NULL,
    pipeline_name           VARCHAR(100) NOT NULL,
    started_at              TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at             TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds        INTEGER,

    status                  VARCHAR(20) NOT NULL DEFAULT 'running'
                                 CHECK (status IN (
                                     'running',
                                     'success',
                                     'partial_success',
                                     'failed',
                                     'skipped'
                                 )),

    -- item type and batch bookkeeping
    item_type               VARCHAR(30) NOT NULL DEFAULT 'KEYWORD',
    items_enabled_total     INTEGER,   -- e.g. "30 of 233 enabled"
    items_in_batch          INTEGER,   -- how many were actually selected this run
    items_processed         INTEGER,   -- how many finished their collect loop

    -- API activity
    api_requests_made       INTEGER DEFAULT 0,
    rate_limit_remaining    INTEGER,   -- last-seen "remaining=" value
    rate_limit_reset_at     TIMESTAMP WITHOUT TIME ZONE,
    pagination_cap_hits     INTEGER DEFAULT 0,  -- items that hit max_pages_per_run

    -- post counters
    posts_new               INTEGER DEFAULT 0,  -- this run's total
    posts_stored_total      BIGINT,             -- cumulative snapshot at end of run

    -- lock / config guardrails
    lock_conflict           BOOLEAN DEFAULT FALSE,
    lock_stale_cleared      BOOLEAN DEFAULT FALSE,
    config_valid             BOOLEAN DEFAULT TRUE,

    warnings                INTEGER DEFAULT 0,
    warning_summary         JSONB,
    errors                  INTEGER DEFAULT 0,
    error_summary           JSONB,

    status_message          TEXT,
    created_at              TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_truthsocial_pipeline_run_run_id UNIQUE (run_id)
);

CREATE INDEX IF NOT EXISTS idx_tspr_pipeline_name ON truthsocial_pipeline_run (pipeline_name);
CREATE INDEX IF NOT EXISTS idx_tspr_started_at    ON truthsocial_pipeline_run (started_at);
CREATE INDEX IF NOT EXISTS idx_tspr_status        ON truthsocial_pipeline_run (status);