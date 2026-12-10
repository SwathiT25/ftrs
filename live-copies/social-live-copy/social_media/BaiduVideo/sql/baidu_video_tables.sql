-- ============================================================
-- Baidu Video tables for shaktidb_social   (schema v2, review 6)
-- Single source of truth for the schema -- create_tables.py just runs
-- this file.  Existing databases: run sql/migrations/001_review6.sql
-- instead (it is idempotent).
--
-- Run once against the target database, e.g.:
--   python create_tables.py
--   psql "$DATABASE_URL" -f sql/baidu_video_tables.sql
--
-- All timestamps are stored as naive UTC.
-- ============================================================

CREATE TABLE IF NOT EXISTS baidu_video_posts (
    id                    BIGSERIAL PRIMARY KEY,
    video_url             TEXT NOT NULL,          -- dedupe key (resolved URL if RESOLVE_REDIRECT_URLS, else baidu.com/link redirect)
    redirect_url          TEXT,                   -- original baidu.com/link?url=... when video_url was resolved
    title                 TEXT,
    displayed_url         TEXT,
    domain                VARCHAR(255),
    source                VARCHAR(255),           -- platform (哔哩哔哩 / 好看视频), NOT the author
    author                VARCHAR(255),           -- NULL unless the actor returns it
    thumbnail             TEXT,                   -- URL carries an expiry token; metadata only
    duration              VARCHAR(50),            -- raw text, e.g. '30:28'
    duration_seconds      INTEGER,
    position              INTEGER,
    score                 DOUBLE PRECISION,
    -- Engagement: NULL = "actor gave us nothing", 0 = a real zero (no DEFAULT 0).
    view_count            BIGINT,
    likes                 BIGINT,
    comment_count         BIGINT,
    share_count           BIGINT,
    keyword_used          VARCHAR(255),           -- first keyword that found it (kept for compatibility)
    category              VARCHAR(255),
    keywords_matched      TEXT[]  NOT NULL DEFAULT '{}',   -- every keyword that found it
    categories_matched    TEXT[]  NOT NULL DEFAULT '{}',
    published_date        VARCHAR(50),            -- raw text from the actor, e.g. '1个月前'
    posted_time           TIMESTAMP WITHOUT TIME ZONE,     -- parsed, UTC
    posted_time_precision VARCHAR(10),            -- minute/hour/day/week/month/year/date
    collected_time        TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    last_seen_time        TIMESTAMP WITHOUT TIME ZONE,
    platform              VARCHAR(50) NOT NULL DEFAULT 'Baidu Video',
    raw_data              JSONB,                  -- the actor's item exactly as received
    created_at            TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    CONSTRAINT uq_baidu_video_posts_url UNIQUE (video_url)
);

CREATE INDEX IF NOT EXISTS idx_baidu_video_posts_keyword        ON baidu_video_posts (keyword_used);
CREATE INDEX IF NOT EXISTS idx_baidu_video_posts_category       ON baidu_video_posts (category);
CREATE INDEX IF NOT EXISTS idx_baidu_video_posts_posted_time    ON baidu_video_posts (posted_time);
CREATE INDEX IF NOT EXISTS idx_baidu_video_posts_collected_time ON baidu_video_posts (collected_time);
CREATE INDEX IF NOT EXISTS idx_baidu_video_posts_keywords_gin   ON baidu_video_posts USING GIN (keywords_matched);

CREATE TABLE IF NOT EXISTS baidu_video_pipeline_run (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID NOT NULL,
    pipeline_name       VARCHAR(100) NOT NULL DEFAULT 'baidu_video_keyword_scraper',
    started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at         TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds    INTEGER,
    status              VARCHAR(20) NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'success', 'partial_success', 'failed')),
    item_type           VARCHAR(30) NOT NULL DEFAULT 'KEYWORD',
    items_loaded        INTEGER DEFAULT 0,
    items_processed     INTEGER DEFAULT 0,
    rows_collected      INTEGER DEFAULT 0,
    rows_inserted       INTEGER DEFAULT 0,
    duplicates_skipped  INTEGER DEFAULT 0,
    rows_filtered       INTEGER DEFAULT 0,
    api_limit_hit       BOOLEAN DEFAULT FALSE,
    warnings            INTEGER DEFAULT 0,
    warning_summary     JSONB,
    errors              INTEGER DEFAULT 0,
    error_summary       JSONB,
    status_message      TEXT,
    created_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_baidu_video_pipeline_run_run_id UNIQUE (run_id)
);
