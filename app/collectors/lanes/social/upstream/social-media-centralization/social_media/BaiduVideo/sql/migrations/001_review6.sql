-- ============================================================
-- Migration 001 -- changes from code review 6.  Idempotent: safe to
-- run more than once.   python create_tables.py --migrate
-- ============================================================

ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS redirect_url          TEXT;
ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS duration_seconds      INTEGER;
ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS comment_count         BIGINT;
ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS share_count           BIGINT;
ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS keywords_matched      TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS categories_matched    TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS posted_time_precision VARCHAR(10);
ALTER TABLE baidu_video_posts ADD COLUMN IF NOT EXISTS last_seen_time        TIMESTAMP WITHOUT TIME ZONE;

-- "No data" must not look like "zero views": drop the DEFAULT 0 and turn
-- the zeros the old code wrote for missing metrics back into NULL.
ALTER TABLE baidu_video_posts ALTER COLUMN view_count DROP DEFAULT;
ALTER TABLE baidu_video_posts ALTER COLUMN likes      DROP DEFAULT;

UPDATE baidu_video_posts
   SET view_count = NULL
 WHERE view_count = 0
   AND NOT (raw_data ? 'viewCount' OR raw_data ? 'views');

UPDATE baidu_video_posts
   SET likes = NULL
 WHERE likes = 0
   AND NOT (raw_data ? 'likes' OR raw_data ? 'likeCount');

-- Seed the multi-keyword arrays from what we already have.
UPDATE baidu_video_posts
   SET keywords_matched = ARRAY[keyword_used]
 WHERE keyword_used IS NOT NULL AND keywords_matched = '{}';

UPDATE baidu_video_posts
   SET categories_matched = ARRAY[category]
 WHERE category IS NOT NULL AND categories_matched = '{}';

-- Timestamps are naive UTC from now on.
ALTER TABLE baidu_video_posts
    ALTER COLUMN collected_time SET DEFAULT (NOW() AT TIME ZONE 'utc'),
    ALTER COLUMN created_at     SET DEFAULT (NOW() AT TIME ZONE 'utc');

CREATE INDEX IF NOT EXISTS idx_baidu_video_posts_collected_time ON baidu_video_posts (collected_time);
CREATE INDEX IF NOT EXISTS idx_baidu_video_posts_keywords_gin   ON baidu_video_posts USING GIN (keywords_matched);

-- NOTE: rows written by the old code have collected_time in the scraping
-- machine's LOCAL time, and posted_time NULL.  Re-derive posted_time with:
--   python scripts/backfill_posted_time.py
