-- ============================================================
-- baidu_images: columns the translation / embedding / search stages need.
--
-- BaiduImage/sql/baidu_image_tables.sql creates the table with only the
-- scraper's own columns. The shared pipeline (translation/run.py,
-- app/ingestion/embed_ingest.py, update_faiss_index.py) additionally needs:
--
--   language, detected_language     set by translation/language_detector.py / run.py
--   translated_source_page_title    English translation of the page title (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval;
--                                   same definition as baidu_video_posts.text_search
--
-- Idempotent: every statement is guarded by an existence check, so re-running it
-- (db_scripts/run_all.py does, once per cycle) takes no table lock and changes
-- nothing once the columns exist. Skips quietly if baidu_images does not exist yet
-- (run BaiduImage/setup_db.py first).
-- ============================================================
DO $$
BEGIN
    IF to_regclass('public.baidu_images') IS NULL THEN
        RAISE NOTICE 'Skipping baidu_images schema - table not found';
        RETURN;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_images' AND column_name = 'language') THEN
        EXECUTE 'ALTER TABLE baidu_images ADD COLUMN language TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_images' AND column_name = 'detected_language') THEN
        EXECUTE 'ALTER TABLE baidu_images ADD COLUMN detected_language TEXT';
    END IF;

    -- must exist BEFORE text_search below (the generated column reads it)
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_images' AND column_name = 'translated_source_page_title') THEN
        EXECUTE 'ALTER TABLE baidu_images ADD COLUMN translated_source_page_title TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_images' AND column_name = 'embedding') THEN
        EXECUTE 'ALTER TABLE baidu_images ADD COLUMN embedding vector(1024)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_images' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE baidu_images ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_source_page_title, '') || ' ' || COALESCE(source_page_title, ''))
            ) STORED
        $ddl$;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_images' AND indexname = 'idx_baidu_images_text_search') THEN
        EXECUTE 'CREATE INDEX idx_baidu_images_text_search ON baidu_images USING gin (text_search)';
    END IF;
END $$;
