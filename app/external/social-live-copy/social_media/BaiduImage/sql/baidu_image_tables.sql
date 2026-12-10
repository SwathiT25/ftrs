-- ============================================================
-- Baidu Images tables for shaktidb_social
-- Run once:  python setup_db.py
--   or: psql "postgresql://social-media:<redacted>@10.10.116.215:13366/shaktidb_social" -f sql/baidu_image_tables.sql
-- ============================================================

CREATE TABLE IF NOT EXISTS baidu_images (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID,
    image_hash          CHAR(40) NOT NULL,          -- sha1 of image_url (fallback thumb_url)
    image_url           TEXT,                        -- decoded objURL (original image)
    thumb_url           TEXT,
    middle_url          TEXT,
    hover_url           TEXT,
    source_page_url     TEXT,                        -- decoded fromURL
    source_page_title   TEXT,
    source_site         VARCHAR(255),
    image_type          VARCHAR(20),
    width               INTEGER,
    height              INTEGER,
    keyword_original    VARCHAR(255),
    keyword_chinese     VARCHAR(255),
    category            VARCHAR(255),
    posted_time         TIMESTAMP WITHOUT TIME ZONE,
    local_path          TEXT,
    collected_time      TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    platform            VARCHAR(50) NOT NULL DEFAULT 'Baidu Images',
    raw_data            JSONB,
    created_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

-- 24h dedup lookup: (image_hash, collected_time)
CREATE INDEX IF NOT EXISTS idx_baidu_images_hash_time ON baidu_images (image_hash, collected_time);
CREATE INDEX IF NOT EXISTS idx_baidu_images_keyword   ON baidu_images (keyword_original);
CREATE INDEX IF NOT EXISTS idx_baidu_images_category  ON baidu_images (category);
CREATE INDEX IF NOT EXISTS idx_baidu_images_run       ON baidu_images (run_id);
CREATE INDEX IF NOT EXISTS idx_baidu_images_collected ON baidu_images (collected_time);

CREATE TABLE IF NOT EXISTS baidu_image_pipeline_run (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID NOT NULL,
    pipeline_name       VARCHAR(100) NOT NULL DEFAULT 'baidu_image_acjson_scraper',
    started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at         TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds    INTEGER,
    status              VARCHAR(20) NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'success', 'partial_success', 'failed', 'skipped')),
    item_type           VARCHAR(30) NOT NULL DEFAULT 'KEYWORD',
    items_loaded        INTEGER DEFAULT 0,
    items_processed     INTEGER DEFAULT 0,
    api_requests_made   INTEGER DEFAULT 0,
    pages_fetched       INTEGER DEFAULT 0,
    images_collected    INTEGER DEFAULT 0,
    images_inserted     INTEGER DEFAULT 0,
    duplicates_skipped  INTEGER DEFAULT 0,
    images_downloaded   INTEGER DEFAULT 0,
    translation_failures INTEGER DEFAULT 0,
    api_limit_hit       BOOLEAN DEFAULT FALSE,
    blocked_hits        INTEGER DEFAULT 0,
    lock_conflict       BOOLEAN DEFAULT FALSE,
    lock_stale_cleared  BOOLEAN DEFAULT FALSE,
    config_valid        BOOLEAN DEFAULT TRUE,
    output_file         TEXT,
    warnings            INTEGER DEFAULT 0,
    warning_summary     JSONB,
    errors              INTEGER DEFAULT 0,
    error_summary       JSONB,
    status_message      TEXT,
    created_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_baidu_image_pipeline_run_run_id UNIQUE (run_id)
);
CREATE INDEX IF NOT EXISTS idx_baidu_image_run_started ON baidu_image_pipeline_run (started_at);
