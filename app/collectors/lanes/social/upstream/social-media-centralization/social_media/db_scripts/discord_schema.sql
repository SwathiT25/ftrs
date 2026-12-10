-- ============================================================
-- discord_posts / discord_pipeline_run: tables + the columns the translation / embedding /
-- search stages need.
--
-- Both tables already exist on the live database (created for the earlier Discord scraper:
-- discord_posts has ~5.5k rows, discord_pipeline_run a few). The current scraper
-- (discord_scraper/, Playwright) never touches the database: main.py's _discord_worker() records
-- one discord_pipeline_run row per run, and ingest.py loads output/discord_scraper/discord_posts.json
-- into discord_posts. This file therefore (a) creates both tables when they are missing (DDL
-- copied from the live tables) and (b) adds what the shared pipeline
-- (translation/run.py, app/ingestion/embed_ingest.py, update_faiss_index.py) additionally needs on
-- discord_posts:
--
--   detected_language               set by translation/language_detector.py / run.py
--   translated_content              English translation of `content` (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--
-- Idempotent: every statement is guarded (IF NOT EXISTS / existence checks), so re-running it
-- (db_scripts/run_all.py does, once per cycle) changes nothing once everything exists. Existing
-- columns, rows and indexes are never altered.
-- ============================================================
CREATE TABLE IF NOT EXISTS discord_posts (
    id                BIGSERIAL PRIMARY KEY,
    message_id        TEXT NOT NULL,
    is_matched        BOOLEAN NOT NULL DEFAULT true,
    keyword_used      TEXT,
    author            TEXT,
    server_id         TEXT,
    server_name       TEXT,
    channel_id        TEXT,
    channel_name      TEXT,
    url               TEXT,
    content           TEXT,
    "timestamp"       TIMESTAMP WITHOUT TIME ZONE,
    collected_time    TIMESTAMP WITHOUT TIME ZONE DEFAULT (now() AT TIME ZONE 'utc'),
    raw_json          JSONB,
    kind              TEXT,
    parent_channel_id TEXT,
    matched           JSONB,
    attachments       JSONB,
    embed_count       INTEGER DEFAULT 0
);

-- message_id (Discord's snowflake) is the natural key ingest.py's ON CONFLICT DO NOTHING relies on.
CREATE UNIQUE INDEX IF NOT EXISTS discord_posts_message_id_uniq ON discord_posts (message_id);
CREATE UNIQUE INDEX IF NOT EXISTS discord_posts_message_id_keyword_used_key ON discord_posts (message_id, keyword_used);
CREATE INDEX IF NOT EXISTS idx_discord_posts_collected ON discord_posts (collected_time DESC);

CREATE TABLE IF NOT EXISTS discord_pipeline_run (
    run_id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pipeline_name      TEXT NOT NULL DEFAULT 'discord_keyword_scraper',
    item_type          TEXT DEFAULT 'SERVER',
    status             TEXT,
    started_at         TIMESTAMP WITHOUT TIME ZONE,
    finished_at        TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds   DOUBLE PRECISION,
    items_loaded       INTEGER DEFAULT 0,
    items_processed    INTEGER DEFAULT 0,
    rows_collected     INTEGER DEFAULT 0,
    rows_inserted      INTEGER DEFAULT 0,
    duplicates_skipped INTEGER DEFAULT 0,
    rows_filtered      INTEGER DEFAULT 0,
    api_limit_hit      BOOLEAN DEFAULT false,
    warnings           INTEGER DEFAULT 0,
    warning_summary    TEXT,
    errors             INTEGER DEFAULT 0,
    error_summary      TEXT,
    status_message     TEXT,
    stats_json         JSONB
);
CREATE INDEX IF NOT EXISTS idx_discord_run_started ON discord_pipeline_run (started_at DESC);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'discord_posts' AND column_name = 'detected_language') THEN
        EXECUTE 'ALTER TABLE discord_posts ADD COLUMN detected_language TEXT';
    END IF;

    -- must exist BEFORE text_search below (the generated column reads it)
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'discord_posts' AND column_name = 'translated_content') THEN
        EXECUTE 'ALTER TABLE discord_posts ADD COLUMN translated_content TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'discord_posts' AND column_name = 'embedding') THEN
        EXECUTE 'ALTER TABLE discord_posts ADD COLUMN embedding vector(1024)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'discord_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE discord_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_content, '') || ' ' || COALESCE(content, ''))
            ) STORED
        $ddl$;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'discord_posts' AND indexname = 'idx_discord_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_discord_posts_text_search ON discord_posts USING gin (text_search)';
    END IF;
END $$;
