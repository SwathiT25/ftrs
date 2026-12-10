-- ============================================================
-- kashmirfight_posts: the table ingest.py loads kashmirfight/all_data.json into, plus the
-- columns the translation / embedding / search stages need.
--
-- kashmirfight/ is a Windows-only collector (pywinauto drives Element Desktop) that appends
-- Matrix room messages to kashmirfight/all_data.json. It never touches the database:
-- main.py's _kashmirfight_worker copies that file to output/kashmirfight/kashmirfight_posts.json
-- and ingest.py is the loader (ON CONFLICT DO NOTHING on dedupe_key), so the table has to
-- exist before the first cycle's ingest -- this file creates it. It also adds what the shared
-- pipeline (translation/run.py, app/ingestion/embed_ingest.py, update_faiss_index.py) needs:
--
--   language, detected_language     set by translation/language_detector.py / run.py
--   translated_message_content      English translation of message_content (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--                                   (translated_message_content first, then the original)
--
-- Column notes:
--   dedupe_key     the collector's own "h:<sha256>" of username + timestamp + content +
--                  filename (message_id is always null: Element does not show the Matrix event
--                  id). UNIQUE: the natural key.
--   posted_at      Element's date separator + HH:MM, naive local time of the collector's PC (a
--                  date-only message is midnight); NULL when the collector could not read it.
--   collected_at   when this row was loaded here (the collector records no scrape time).
--   links, raw_data  JSONB; raw_data is the complete record as the collector wrote it.
--   local_path     path of the downloaded file on the collector's PC (media/ is not copied here).
--
-- Idempotent: every statement is guarded by an existence check, so re-running it
-- (db_scripts/run_all.py does, once per cycle) takes no table lock and changes nothing once
-- everything exists. Needs the pgvector extension, like every other embedded table. The
-- clean_before_write trigger is installed by auto_clean_triggers.sql.
-- ============================================================
DO $$
DECLARE
    col RECORD;
BEGIN
    IF to_regclass('public.kashmirfight_posts') IS NULL THEN
        CREATE TABLE public.kashmirfight_posts (
            id                   BIGSERIAL PRIMARY KEY,
            dedupe_key           TEXT NOT NULL,
            room_id              TEXT,
            room_name            TEXT,
            username             TEXT,
            message_id           TEXT,
            message_content      TEXT,
            message_type         TEXT,
            posted_at            TIMESTAMP,
            time_text            TEXT,
            image_url            TEXT,
            video_url            TEXT,
            document_url         TEXT,
            source_url           TEXT,
            media_filename       TEXT,
            media_type           TEXT,
            file_size            BIGINT,
            links                JSONB,
            local_path           TEXT,
            element_web_link     TEXT,
            element_app_link     TEXT,
            raw_data             JSONB,
            collected_at         TIMESTAMP NOT NULL DEFAULT now()
        );
    END IF;

    -- every column except the generated text_search (added last, it reads message_content)
    FOR col IN
        SELECT * FROM (VALUES
            ('language',                     'TEXT'),
            ('detected_language',            'TEXT'),
            ('translated_message_content',   'TEXT'),
            ('embedding',                    'vector(1024)')
        ) AS t(name, type)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                       WHERE table_schema = 'public' AND table_name = 'kashmirfight_posts'
                         AND column_name = col.name) THEN
            EXECUTE format('ALTER TABLE public.kashmirfight_posts ADD COLUMN %I %s', col.name, col.type);
        END IF;
    END LOOP;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'kashmirfight_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE public.kashmirfight_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_message_content, '') || ' ' || COALESCE(message_content, ''))
            ) STORED
        $ddl$;
    END IF;

    -- ingest.py back-fills ON CONFLICT DO NOTHING; the unique key is the collector's dedupe_key
    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'kashmirfight_posts' AND indexname = 'uq_kashmirfight_posts_dedupe_key') THEN
        EXECUTE 'CREATE UNIQUE INDEX uq_kashmirfight_posts_dedupe_key ON public.kashmirfight_posts (dedupe_key)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'kashmirfight_posts' AND indexname = 'idx_kashmirfight_posts_posted_at') THEN
        EXECUTE 'CREATE INDEX idx_kashmirfight_posts_posted_at ON public.kashmirfight_posts (posted_at)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'kashmirfight_posts' AND indexname = 'idx_kashmirfight_posts_room_id') THEN
        EXECUTE 'CREATE INDEX idx_kashmirfight_posts_room_id ON public.kashmirfight_posts (room_id)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'kashmirfight_posts' AND indexname = 'idx_kashmirfight_posts_username') THEN
        EXECUTE 'CREATE INDEX idx_kashmirfight_posts_username ON public.kashmirfight_posts (username)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'kashmirfight_posts' AND indexname = 'idx_kashmirfight_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_kashmirfight_posts_text_search ON public.kashmirfight_posts USING gin (text_search)';
    END IF;
END $$;
