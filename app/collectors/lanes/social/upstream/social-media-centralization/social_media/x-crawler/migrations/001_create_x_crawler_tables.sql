-- Creates two NEW tables owned by x-crawler. Does not alter or delete legacy tables.
-- Run against the PostgreSQL database configured in .env.

CREATE TABLE IF NOT EXISTS x_crawler_posts (
    tweet_id TEXT PRIMARY KEY, post_url TEXT, keyword TEXT,
    content_type TEXT NOT NULL DEFAULT 'post', author_username TEXT, author_name TEXT, author_url TEXT,
    text TEXT, language TEXT, hashtags JSONB NOT NULL DEFAULT '[]'::jsonb,
    mentions JSONB NOT NULL DEFAULT '[]'::jsonb, external_links JSONB NOT NULL DEFAULT '[]'::jsonb,
    attachments JSONB NOT NULL DEFAULT '[]'::jsonb, is_video BOOLEAN NOT NULL DEFAULT FALSE,
    like_count BIGINT, retweet_count BIGINT, reply_count BIGINT, impression_count BIGINT, bookmark_count BIGINT,
    is_reply BOOLEAN NOT NULL DEFAULT FALSE, parent_tweet_id TEXT, posted_at TIMESTAMPTZ, scraped_at TIMESTAMPTZ,
    entities JSONB NOT NULL DEFAULT '{}'::jsonb, conversation_id TEXT, raw_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    author_id TEXT, author_profile_picture TEXT, is_verified BOOLEAN, quote_count BIGINT, is_ad BOOLEAN,
    referenced_tweet_id TEXT, referenced_full_text TEXT, referenced_author_id TEXT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(), last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE, deletion_detected_at TIMESTAMPTZ,
    availability_status TEXT NOT NULL DEFAULT 'available', last_checked_at TIMESTAMPTZ,
    missing_since_at TIMESTAMPTZ, missing_observations INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_x_crawler_posts_parent_reply ON x_crawler_posts (parent_tweet_id) WHERE is_reply = TRUE;
CREATE INDEX IF NOT EXISTS idx_x_crawler_posts_availability ON x_crawler_posts (availability_status, is_deleted);
CREATE INDEX IF NOT EXISTS idx_x_crawler_posts_author ON x_crawler_posts (lower(author_username));

CREATE TABLE IF NOT EXISTS x_crawler_profiles (
    username TEXT PRIMARY KEY, display_name TEXT, verified BOOLEAN, followers_count BIGINT, following_count BIGINT,
    bio TEXT, location TEXT, join_date TEXT, last_updated TIMESTAMPTZ NOT NULL DEFAULT now(),
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(), user_id TEXT, profile_image_url TEXT,
    status TEXT NOT NULL DEFAULT 'active', last_scraped_at TIMESTAMPTZ, posts_last_run INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_x_crawler_profiles_username_lower ON x_crawler_profiles (lower(username));
