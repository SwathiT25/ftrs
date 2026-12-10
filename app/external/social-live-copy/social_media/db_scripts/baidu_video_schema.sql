-- ============================================================
-- baidu_video_posts: columns the translation / embedding / search stages need.
--
-- BaiduVideo/sql/baidu_video_tables.sql (create_tables.py) creates the table with only
-- the scraper's own columns. The shared pipeline (translation/run.py,
-- app/ingestion/embed_ingest.py, update_faiss_index.py) additionally needs:
--
--   language, detected_language     set by translation/language_detector.py / run.py
--   translated_title                English translation of the (Chinese) title (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--                                   (translated_title first, then the original title)
--
-- The live table already has all of these (added when the platform was first wired,
-- 2026-10); this file makes a fresh database / a re-created table come out the same
-- without a manual step, like baidu_images_schema.sql does for baidu_images.
--
-- Idempotent: every statement is guarded by an existence check, so re-running it
-- (db_scripts/run_all.py does, once per cycle) takes no table lock and changes
-- nothing once the columns exist. Skips quietly if baidu_video_posts does not exist yet
-- (run BaiduVideo/create_tables.py first). Needs the pgvector extension, like
-- every other embedded table.
-- ============================================================
DO $$
BEGIN
    IF to_regclass('public.baidu_video_posts') IS NULL THEN
        RAISE NOTICE 'Skipping baidu_video_posts schema - table not found';
        RETURN;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_video_posts' AND column_name = 'language') THEN
        EXECUTE 'ALTER TABLE baidu_video_posts ADD COLUMN language TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_video_posts' AND column_name = 'detected_language') THEN
        EXECUTE 'ALTER TABLE baidu_video_posts ADD COLUMN detected_language TEXT';
    END IF;

    -- must exist BEFORE text_search below (the generated column reads it)
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_video_posts' AND column_name = 'translated_title') THEN
        EXECUTE 'ALTER TABLE baidu_video_posts ADD COLUMN translated_title TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_video_posts' AND column_name = 'embedding') THEN
        EXECUTE 'ALTER TABLE baidu_video_posts ADD COLUMN embedding vector(1024)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_video_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE baidu_video_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_title, '') || ' ' || COALESCE(title, ''))
            ) STORED
        $ddl$;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_video_posts' AND indexname = 'idx_baidu_video_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_baidu_video_posts_text_search ON baidu_video_posts USING gin (text_search)';
    END IF;
END $$;
