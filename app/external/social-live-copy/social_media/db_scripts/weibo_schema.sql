-- ============================================================
-- weibo_posts / weibo_pipeline_runs: tables + the columns the translation /
-- embedding / search stages need.
--
-- Weibo/ (the Apify "Weibo Scraper" project) only ever INSERTs into
-- weibo_pipeline_runs and never creates it; weibo_posts is not written by the scraper
-- at all (it only appends to its own Weibo/output/output.jsonl) -- ingest.py loads
-- output/Weibo/weibo_posts.json into it. Both tables therefore have to exist before the
-- first cycle's scrape/ingest, so this file creates them (DDL copied from Weibo/README.md)
-- and adds what the shared pipeline (translation/run.py, app/ingestion/embed_ingest.py,
-- update_faiss_index.py) additionally needs on weibo_posts:
--
--   detected_language               set by translation/language_detector.py / run.py
--   translated_text                 English translation of `text` (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--
-- Idempotent: every statement is guarded (IF NOT EXISTS / existence checks), so
-- re-running it (db_scripts/run_all.py does, once per cycle) changes nothing once
-- everything exists. If a table was already created by hand from Weibo/README.md it is
-- left exactly as it is and only the missing extra columns are added.
-- ============================================================
CREATE TABLE IF NOT EXISTS weibo_posts (
    id                  bigserial PRIMARY KEY,
    weibo_id            text NOT NULL UNIQUE,
    bid                 text,
    keyword             text,
    author_id           text,
    author_name         text,
    author_profile_url  text,
    post_url            text,
    text                text,
    posted_at           timestamptz,
    source              text,
    forwarded           boolean,
    video_url           text,
    pics                jsonb DEFAULT '[]'::jsonb,
    topics              jsonb DEFAULT '[]'::jsonb,
    at_users            jsonb DEFAULT '[]'::jsonb,
    retweet_id          text,
    reposts_count       integer,
    comments_count      integer,
    attitudes_count     integer,
    location            text,
    scraped_at          timestamptz,
    inserted_at         timestamptz NOT NULL DEFAULT now(),
    raw_json            jsonb
);

CREATE TABLE IF NOT EXISTS weibo_pipeline_runs (
    id                  bigserial PRIMARY KEY,
    run_id              text NOT NULL,
    pipeline_name       text NOT NULL,
    item_type           text,
    started_at          timestamptz NOT NULL,
    finished_at         timestamptz,
    duration_seconds    numeric,
    status              text,
    items_loaded        integer,
    items_processed     integer,
    rows_collected      integer,
    rows_inserted       integer,
    duplicates_skipped  integer,
    warnings            integer,
    errors              integer,
    inserted_at         timestamptz NOT NULL DEFAULT now(),
    error_messages      jsonb,
    warning_messages    jsonb
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'weibo_posts' AND column_name = 'detected_language') THEN
        EXECUTE 'ALTER TABLE weibo_posts ADD COLUMN detected_language TEXT';
    END IF;

    -- must exist BEFORE text_search below (the generated column reads it)
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'weibo_posts' AND column_name = 'translated_text') THEN
        EXECUTE 'ALTER TABLE weibo_posts ADD COLUMN translated_text TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'weibo_posts' AND column_name = 'embedding') THEN
        EXECUTE 'ALTER TABLE weibo_posts ADD COLUMN embedding vector(1024)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'weibo_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE weibo_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_text, '') || ' ' || COALESCE(text, ''))
            ) STORED
        $ddl$;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'weibo_posts' AND indexname = 'idx_weibo_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_weibo_posts_text_search ON weibo_posts USING gin (text_search)';
    END IF;
END $$;
