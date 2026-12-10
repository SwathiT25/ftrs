-- Run this connected to shaktidb_social, schema "public"
-- (same schema mastodon_posts / mastodon_pipeline_run live in --
-- these tables are unqualified, so they land in public just like those).
--
--   Host: 10.10.116.215   Port: 13366   Database: shaktidb_social
--   User: social-media    Password: <redacted>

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
    item_type               VARCHAR(30) NOT NULL DEFAULT 'KEYWORD',
    items_enabled_total     INTEGER,
    items_in_batch          INTEGER,
    items_processed         INTEGER,
    api_requests_made       INTEGER DEFAULT 0,
    rate_limit_remaining    INTEGER,
    rate_limit_reset_at     TIMESTAMP WITHOUT TIME ZONE,
    pagination_cap_hits     INTEGER DEFAULT 0,
    posts_new               INTEGER DEFAULT 0,
    posts_stored_total      BIGINT,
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
