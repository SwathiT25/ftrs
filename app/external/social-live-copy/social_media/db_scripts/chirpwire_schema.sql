-- ============================================================
-- chirpwire_posts / chirpwire_pipeline_runs: tables + the columns the translation /
-- embedding / search stages need.
--
-- ChirpWire/ (the chirpwire.net hashtag collector) only ever INSERTs into
-- chirpwire_pipeline_runs and never creates it (scripts/create_chirpwire_pipeline_runs_table.py
-- is a manual one-time step); chirpwire_posts is not written by the collector at all (it only
-- appends to its own ChirpWire/output/output.jsonl; scripts/backfill_posts_to_db.py is a manual
-- one-time loader) -- ingest.py loads output/ChirpWire/chirpwire_posts.json into it. Both tables
-- therefore have to exist before the first cycle's ingest, so this file creates them (DDL copied
-- from ChirpWire/README.md and scripts/create_chirpwire_pipeline_runs_table.py) and adds what the
-- shared pipeline (translation/run.py, app/ingestion/embed_ingest.py, update_faiss_index.py)
-- additionally needs on chirpwire_posts:
--
--   detected_language               set by translation/language_detector.py / run.py
--   translated_post_text            English translation of `post_text` (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--
-- Idempotent: every statement is guarded (IF NOT EXISTS / existence checks), so re-running it
-- (db_scripts/run_all.py does, once per cycle) changes nothing once everything exists. If a table
-- was already created by hand from ChirpWire/README.md it is left exactly as it is and only the
-- missing extra columns are added.
-- ============================================================
CREATE TABLE IF NOT EXISTS chirpwire_posts (
    id                  BIGSERIAL PRIMARY KEY,
    post_id             TEXT NOT NULL UNIQUE,
    thread_url          TEXT,
    author_handle       TEXT,
    author_name         TEXT,
    author_profile_url  TEXT,
    post_text           TEXT,
    hashtags            JSONB DEFAULT '[]'::jsonb,
    media               JSONB DEFAULT '[]'::jsonb,
    relative_time_text  TEXT,
    posted_at           TIMESTAMPTZ,
    fetched_at          TIMESTAMPTZ DEFAULT now(),
    hashtag_queried     TEXT,
    comments_count      INTEGER,
    likes_count         INTEGER,
    reposts_count       INTEGER,
    raw_html            TEXT
);

CREATE TABLE IF NOT EXISTS chirpwire_pipeline_runs (
    id                 BIGSERIAL PRIMARY KEY,
    run_id             TEXT NOT NULL,
    pipeline_name      TEXT NOT NULL,
    item_type          TEXT,
    started_at         TIMESTAMPTZ NOT NULL,
    finished_at        TIMESTAMPTZ,
    duration_seconds   NUMERIC,
    status             TEXT,
    items_loaded       INTEGER,
    items_processed    INTEGER,
    rows_collected     INTEGER,
    rows_inserted      INTEGER,
    duplicates_skipped INTEGER,
    warnings           INTEGER,
    errors             INTEGER,
    inserted_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    error_messages     JSONB,
    warning_messages   JSONB
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'chirpwire_posts' AND column_name = 'detected_language') THEN
        EXECUTE 'ALTER TABLE chirpwire_posts ADD COLUMN detected_language TEXT';
    END IF;

    -- must exist BEFORE text_search below (the generated column reads it)
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'chirpwire_posts' AND column_name = 'translated_post_text') THEN
        EXECUTE 'ALTER TABLE chirpwire_posts ADD COLUMN translated_post_text TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'chirpwire_posts' AND column_name = 'embedding') THEN
        EXECUTE 'ALTER TABLE chirpwire_posts ADD COLUMN embedding vector(1024)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'chirpwire_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE chirpwire_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_post_text, '') || ' ' || COALESCE(post_text, ''))
            ) STORED
        $ddl$;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'chirpwire_posts' AND indexname = 'idx_chirpwire_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_chirpwire_posts_text_search ON chirpwire_posts USING gin (text_search)';
    END IF;
END $$;
