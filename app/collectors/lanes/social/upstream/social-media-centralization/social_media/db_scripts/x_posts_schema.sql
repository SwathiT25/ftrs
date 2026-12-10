-- ============================================================
-- x_posts: columns the translation / embedding / search stages need.
--
-- x-crawler/storage/database.py creates x_posts (and x_profiles) with only the
-- scraper's own columns and deliberately never writes anything else ("columns this
-- crawler doesn't own ... are never written, so other pipelines keep owning them").
-- The shared pipeline (translation/run.py, app/ingestion/embed_ingest.py,
-- update_faiss_index.py) additionally needs:
--
--   detected_language               set by translation/language_detector.py / run.py
--   translated_text                 English translation of `text` (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--
-- Idempotent: every statement is guarded by an existence check, so re-running it
-- (db_scripts/run_all.py does, once per cycle) takes no table lock and changes
-- nothing once the columns exist. Skips quietly if x_posts does not exist yet (the
-- scraper creates it on its first run).
-- ============================================================
DO $$
BEGIN
    IF to_regclass('public.x_posts') IS NULL THEN
        RAISE NOTICE 'Skipping x_posts schema - table not found';
        RETURN;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'x_posts' AND column_name = 'detected_language') THEN
        EXECUTE 'ALTER TABLE x_posts ADD COLUMN detected_language TEXT';
    END IF;

    -- must exist BEFORE text_search below (the generated column reads it)
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'x_posts' AND column_name = 'translated_text') THEN
        EXECUTE 'ALTER TABLE x_posts ADD COLUMN translated_text TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'x_posts' AND column_name = 'embedding') THEN
        EXECUTE 'ALTER TABLE x_posts ADD COLUMN embedding vector(1024)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'x_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE x_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_text, '') || ' ' || COALESCE(text, ''))
            ) STORED
        $ddl$;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'x_posts' AND indexname = 'idx_x_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_x_posts_text_search ON x_posts USING gin (text_search)';
    END IF;
END $$;
