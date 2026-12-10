-- ============================================================
-- rocketchat_messages: the table ingest.py loads the Rocket.Chat collection into, plus the
-- columns the translation / embedding / search stages need.
--
-- RocketChat/ (rocketchat_data.py --hours 24) collects the last 24 hours of the channels listed in
-- RocketChat/config/config.json through the Rocket.Chat REST API, saves new messages to this table
-- itself (utils/db_writer.py, deduped on (workspace_url, message_id) / message_id), logs the run to
-- scraper_runs and writes RocketChat/output/rocket_chat_research_data_last24h.json. main.py's
-- _rocketchat_worker flattens that file (one record per message, accumulated across runs) into
-- output/RocketChat/rocketchat_messages.json and ingest.py loads it as a safety net
-- (ON CONFLICT DO NOTHING on message_id), so the table has to exist before the first cycle's
-- scrape and ingest -- this file creates / completes it. It also adds what the collector and the
-- shared pipeline (translation/run.py, app/ingestion/embed_ingest.py, update_faiss_index.py) need:
--
--   run_id UUID                     the collector's run (utils/db_writer.py writes it and its post-run
--                                   verification counts rows WHERE run_id = ...; without the column
--                                   that check fails with "column run_id does not exist")
--   language, detected_language     set by translation/language_detector.py / run.py
--   translated_text                 English translation of text (run.py)
--   embedding vector(1024)          embed_ingest.py selects ... WHERE embedding IS NULL
--                                   and FAILS for the table if the column is missing
--   text_search tsvector (generated) + GIN index   keyword side of hybrid retrieval
--                                   (translated_text first, then the original text)
--
-- Column notes:
--   message_id     Rocket.Chat's own message _id: the natural key (UNIQUE).
--   message_type   Rocket.Chat's "t": NULL for a regular message, otherwise a system message
--                  ('uj' user joined, 'ul' user left, 'rm' message removed, 'videoconf', ...).
--   posted_at      the message's "ts" (a real UTC instant, '...Z').
--   collected_at   when the collector fetched it (collected_at of the data file).
--   author_*       the sender, from users.info / the message's "u" object.
--   attachments    JSONB list of {file_name, file_url, type, download_status, local_path, ...};
--                  the downloaded image files themselves are not loaded.
--   research       JSONB {topic, relevance, verification_status} - the collector's review stub.
--   raw_data       the complete record as the collector / main.py merged it.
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
    IF to_regclass('public.rocketchat_messages') IS NULL THEN
        CREATE TABLE public.rocketchat_messages (
            id                   BIGSERIAL PRIMARY KEY,
            run_id               UUID,
            message_id           TEXT NOT NULL,
            channel_id           TEXT,
            channel_name         TEXT,
            channel_url          TEXT,
            workspace_url        TEXT,
            text                 TEXT,
            message_type         TEXT,
            author_user_id       TEXT,
            author_name          TEXT,
            author_username      TEXT,
            author_nickname      TEXT,
            author_bio           TEXT,
            author_profile_url   TEXT,
            attachments          JSONB,
            attachment_count     INTEGER,
            research             JSONB,
            posted_at            TIMESTAMPTZ,
            collected_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
            raw_data             JSONB
        );
    END IF;

    -- every column except the generated text_search (added last, it reads text)
    FOR col IN
        SELECT * FROM (VALUES
            ('run_id',            'UUID'),
            ('language',          'TEXT'),
            ('detected_language', 'TEXT'),
            ('translated_text',   'TEXT'),
            ('embedding',         'vector(1024)')
        ) AS t(name, type)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                       WHERE table_schema = 'public' AND table_name = 'rocketchat_messages'
                         AND column_name = col.name) THEN
            EXECUTE format('ALTER TABLE public.rocketchat_messages ADD COLUMN %I %s', col.name, col.type);
        END IF;
    END LOOP;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'rocketchat_messages' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE public.rocketchat_messages ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                            COALESCE(translated_text, '') || ' ' || COALESCE(text, ''))
            ) STORED
        $ddl$;
    END IF;

    -- ingest.py back-fills ON CONFLICT DO NOTHING; the unique key is Rocket.Chat's message _id
    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'rocketchat_messages' AND indexname = 'uq_rocketchat_messages_message_id') THEN
        EXECUTE 'CREATE UNIQUE INDEX uq_rocketchat_messages_message_id ON public.rocketchat_messages (message_id)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'rocketchat_messages' AND indexname = 'idx_rocketchat_messages_posted_at') THEN
        EXECUTE 'CREATE INDEX idx_rocketchat_messages_posted_at ON public.rocketchat_messages (posted_at)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'rocketchat_messages' AND indexname = 'idx_rocketchat_messages_run_id') THEN
        EXECUTE 'CREATE INDEX idx_rocketchat_messages_run_id ON public.rocketchat_messages (run_id)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'rocketchat_messages' AND indexname = 'idx_rocketchat_messages_channel_id') THEN
        EXECUTE 'CREATE INDEX idx_rocketchat_messages_channel_id ON public.rocketchat_messages (channel_id)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'rocketchat_messages' AND indexname = 'idx_rocketchat_messages_author_username') THEN
        EXECUTE 'CREATE INDEX idx_rocketchat_messages_author_username ON public.rocketchat_messages (author_username)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'rocketchat_messages' AND indexname = 'idx_rocketchat_messages_text_search') THEN
        EXECUTE 'CREATE INDEX idx_rocketchat_messages_text_search ON public.rocketchat_messages USING gin (text_search)';
    END IF;
END $$;

-- Per-platform run view the dashboard reads (RocketChat/utils/sql/rocketchat_tables.sql): only when
-- the shared scraper_runs table exists (the collector creates it on its first run).
DO $$
BEGIN
    IF to_regclass('public.scraper_runs') IS NOT NULL
       AND to_regclass('public.rocketchat_pipeline_run') IS NULL THEN
        EXECUTE $v$
            CREATE VIEW public.rocketchat_pipeline_run AS
            SELECT run_id, scraper_name AS pipeline_name, status, started_at, finished_at,
                   items_processed AS items_loaded, (items_saved + duplicates) AS items_processed,
                   items_saved AS rows_inserted, duplicates AS duplicates_skipped, errors,
                   error_summary, status_message
            FROM scraper_runs
            WHERE LOWER(platform) IN ('rocket-chat', 'rocket_chat', 'rocketchat', 'rocket.chat')
        $v$;
    END IF;
END $$;
