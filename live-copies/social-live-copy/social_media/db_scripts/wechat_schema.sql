-- ============================================================
-- wechat_posts: WeChat Official Account articles scraped via Apify
-- (dami_studio/wechat-articles-scraper) + shared translation / embedding /
-- hybrid search columns.
--
-- Idempotent: every statement is guarded (IF NOT EXISTS / existence checks),
-- so re-running it (via db_scripts/run_all.py or scraper startup) is safe.
-- ============================================================

CREATE TABLE IF NOT EXISTS wechat_posts (
    id                  BIGSERIAL PRIMARY KEY,
    article_key         TEXT NOT NULL UNIQUE,
    title               TEXT,
    summary             TEXT,
    content_text        TEXT,
    content_markdown    TEXT,
    keyword             TEXT,
    account_name        TEXT,
    account_wechat_id   TEXT,
    account_id          TEXT,
    account_description TEXT,
    account_avatar_url  TEXT,
    account_verified    BOOLEAN,
    author              TEXT,
    article_url         TEXT,
    permanent_url       TEXT,
    cover_url           TEXT,
    read_more_url       TEXT,
    biz                 TEXT,
    message_id          TEXT,
    index_in_message    INTEGER,
    sn                  TEXT,
    ip_region           JSONB,
    hashtags            JSONB DEFAULT '[]'::jsonb,
    topics              JSONB DEFAULT '[]'::jsonb,
    images              JSONB DEFAULT '[]'::jsonb,
    links               JSONB DEFAULT '[]'::jsonb,
    image_count         INTEGER DEFAULT 0,
    link_count          INTEGER DEFAULT 0,
    video_count         INTEGER DEFAULT 0,
    character_count     INTEGER DEFAULT 0,
    is_original         BOOLEAN,
    is_paid             BOOLEAN,
    published_at        TIMESTAMPTZ,
    scraped_at          TIMESTAMPTZ,
    collected_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_run_id       UUID,
    raw_json            JSONB
);

CREATE INDEX IF NOT EXISTS idx_wechat_posts_keyword ON wechat_posts (keyword);
CREATE INDEX IF NOT EXISTS idx_wechat_posts_account_name ON wechat_posts (account_name);
CREATE INDEX IF NOT EXISTS idx_wechat_posts_published_at ON wechat_posts (published_at DESC);
CREATE INDEX IF NOT EXISTS idx_wechat_posts_collected_at ON wechat_posts (collected_at DESC);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'wechat_posts' AND column_name = 'language') THEN
        EXECUTE 'ALTER TABLE wechat_posts ADD COLUMN language TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'wechat_posts' AND column_name = 'detected_language') THEN
        EXECUTE 'ALTER TABLE wechat_posts ADD COLUMN detected_language TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'wechat_posts' AND column_name = 'translated_title') THEN
        EXECUTE 'ALTER TABLE wechat_posts ADD COLUMN translated_title TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'wechat_posts' AND column_name = 'translated_content_text') THEN
        EXECUTE 'ALTER TABLE wechat_posts ADD COLUMN translated_content_text TEXT';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'wechat_posts' AND column_name = 'embedding') THEN
        EXECUTE 'ALTER TABLE wechat_posts ADD COLUMN embedding vector(1024)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'wechat_posts' AND column_name = 'text_search') THEN
        EXECUTE $ddl$
            ALTER TABLE wechat_posts ADD COLUMN text_search tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig,
                    COALESCE(translated_title, '') || ' ' ||
                    COALESCE(translated_content_text, '') || ' ' ||
                    COALESCE(title, '') || ' ' ||
                    COALESCE(content_text, ''))
            ) STORED
        $ddl$;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE schemaname = 'public' AND tablename = 'wechat_posts' AND indexname = 'idx_wechat_posts_text_search') THEN
        EXECUTE 'CREATE INDEX idx_wechat_posts_text_search ON wechat_posts USING gin (text_search)';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'wechat_posts' AND column_name = 'entities') THEN
        EXECUTE 'ALTER TABLE wechat_posts ADD COLUMN entities jsonb';
    END IF;
END $$;
