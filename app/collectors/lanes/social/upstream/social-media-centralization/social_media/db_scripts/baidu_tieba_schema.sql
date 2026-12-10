-- ============================================================
-- baidu_tieba_posts: the table the Baidu Tieba scraper writes to, plus the columns the
-- translation / embedding / search stages need.
--
-- BaiduTieba/utils/baidu_tieba_db_insert.py upserts into baidu_tieba_posts
-- (ON CONFLICT (post_url)) and only adds its own NEW_COLUMNS (tid, pid, forum_id,
-- author_id, engagement_score, collection_filter, log_month, run_id); it does NOT create
-- the table. The shared pipeline (translation/run.py, app/ingestion/embed_ingest.py,
-- update_faiss_index.py) additionally needs:
--
--   language, detected_language     set by translation/language_detector.py / run.py
--   translated_title, translated_content
--                                   English translations of the (Chinese) title / content
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--                                   (title + content, as in the live table)
--
-- The live table already has all of this; this file makes a fresh database / a
-- re-created table come out the same without a manual step (like baidu_images_schema.sql
-- and baidu_video_schema.sql do for their tables). BaiduTieba/pending/ can hold
-- posts for a table that did not exist yet; they are pushed on the next run.
--
-- Idempotent: every statement is guarded by an existence check, so re-running it
-- (db_scripts/run_all.py does, once per cycle) takes no table lock and changes
-- nothing once everything exists. Needs the pgvector extension, like every other
-- embedded table. The clean_before_write trigger is installed by auto_clean_triggers.sql.
-- ============================================================
DO $$
DECLARE
    col RECORD;
BEGIN
    IF to_regclass('public.baidu_tieba_posts') IS NULL THEN
        CREATE TABLE public.baidu_tieba_posts (
            id                  BIGSERIAL PRIMARY KEY,
            post_url            TEXT NOT NULL,
            forum               VARCHAR(255),
            author_name         VARCHAR(255),
            author_url          TEXT,
            is_verified         BOOLEAN DEFAULT FALSE,
            title               TEXT,
            content             TEXT,
            keyword_used        VARCHAR(255),
            category            VARCHAR(255),
            like_count          INTEGER DEFAULT 0,
            reply_count         INTEGER DEFAULT 0,
            posted_time         TIMESTAMP,
            collected_time      TIMESTAMP NOT NULL DEFAULT now(),
            platform            VARCHAR(50) NOT NULL DEFAULT 'Baidu Tieba',
            raw_data            JSONB,
            created_at          TIMESTAMP NOT NULL DEFAULT now()
        );
    END IF;

    -- every column except the generated text_search (added last, it reads title/content)
    FOR col IN
        SELECT * FROM (VALUES
            ('tid',                'BIGINT'),
            ('pid',                'BIGINT'),
            ('forum_id',           'BIGINT'),
            ('author_id',          'BIGINT'),
            ('engagement_score',   'INTEGER'),
            ('collection_filter',  'TEXT'),
            ('log_month',          'VARCHAR(7)'),
            ('run_id',             'VARCHAR(16)'),
            ('language',           'TEXT'),
            ('detected_language',  'TEXT'),
            ('translated_title',   'TEXT'),
            ('translated_content', 'TEXT'),
            ('embedding',          'vector(1024)')
        ) AS t(name, type)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                       WHERE table_schema = 'public' AND table_name = 'baidu_tieba_posts'
                         AND column_name = col.name) THEN
            EXECUTE format('ALTER TABLE public.baidu_tieba_posts ADD COLUMN %I %s', col.name, col.type);
        END IF;
    END LOOP;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'baidu_tieba_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE public.baidu_tieba_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(title, '') || ' ' || COALESCE(content, ''))
            ) STORED
        $ddl$;
    END IF;

    -- the scraper's upsert is ON CONFLICT (post_url); ingest.py back-fills ON CONFLICT DO NOTHING
    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_tieba_posts' AND indexname = 'uq_baidu_tieba_posts_url') THEN
        EXECUTE 'CREATE UNIQUE INDEX uq_baidu_tieba_posts_url ON public.baidu_tieba_posts (post_url)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_tieba_posts' AND indexname = 'idx_baidu_tieba_posts_keyword') THEN
        EXECUTE 'CREATE INDEX idx_baidu_tieba_posts_keyword ON public.baidu_tieba_posts (keyword_used)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_tieba_posts' AND indexname = 'idx_baidu_tieba_posts_category') THEN
        EXECUTE 'CREATE INDEX idx_baidu_tieba_posts_category ON public.baidu_tieba_posts (category)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_tieba_posts' AND indexname = 'idx_baidu_tieba_posts_posted_time') THEN
        EXECUTE 'CREATE INDEX idx_baidu_tieba_posts_posted_time ON public.baidu_tieba_posts (posted_time)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_tieba_posts' AND indexname = 'idx_baidu_tieba_posts_log_month') THEN
        EXECUTE 'CREATE INDEX idx_baidu_tieba_posts_log_month ON public.baidu_tieba_posts (log_month)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'baidu_tieba_posts' AND indexname = 'idx_baidu_tieba_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_baidu_tieba_posts_text_search ON public.baidu_tieba_posts USING gin (text_search)';
    END IF;
END $$;
