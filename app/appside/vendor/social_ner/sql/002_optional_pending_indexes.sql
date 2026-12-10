-- OPTIONAL, run by a DBA outside a transaction. Makes the 'pending rows' lookup instant on big tables
-- (instagram_posts has ~885k rows). Partial indexes only cover rows still waiting for NER, so they stay tiny.
-- CREATE INDEX CONCURRENTLY must not run inside a transaction block.

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_twitter_posts_ner_pending ON twitter_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_instagram_posts_ner_pending ON instagram_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_facebook_posts_ner_pending ON facebook_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_telegram_posts_ner_pending ON telegram_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_linkedin_posts_ner_pending ON linkedin_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_reddit_posts_ner_pending ON reddit_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_youtube_videos_ner_pending ON youtube_videos ("video_id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_snapchat_posts_ner_pending ON snapchat_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_snap_spotlight_metadata_ner_pending ON snap_spotlight_metadata ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_pinterest_posts_ner_pending ON pinterest_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_mastodon_posts_ner_pending ON mastodon_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_tiktok_posts_ner_pending ON tiktok_posts ("post_id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_whatsapp_posts_ner_pending ON whatsapp_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_facebook_profile_posts_ner_pending ON facebook_profile_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_truthsocial_posts_ner_pending ON truthsocial_posts ("post_id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_discord_posts_ner_pending ON discord_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_weibo_posts_ner_pending ON weibo_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_baidu_tieba_posts_ner_pending ON baidu_tieba_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_baidu_video_posts_ner_pending ON baidu_video_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_baidu_images_ner_pending ON baidu_images ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_rocketchat_messages_ner_pending ON rocketchat_messages ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_chirpwire_posts_ner_pending ON chirpwire_posts ("id") WHERE entities IS NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_kashmirfight_posts_ner_pending ON kashmirfight_posts ("id") WHERE entities IS NULL;
