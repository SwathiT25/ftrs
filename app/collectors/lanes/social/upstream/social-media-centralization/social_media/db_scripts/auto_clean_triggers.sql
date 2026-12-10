-- ============================================================
-- Automatic text-cleaning triggers for platform post tables
-- Trial target: shaktidb_social_dummy (NOT applied to production
-- until validated here and explicitly approved).
--
-- Rules implemented (agreed rule set, rule #6 dropped, rule #7
-- (dedup) NOT included here - see note at bottom of file):
--   1. collapse repeated spaces -> single space
--   2. trim leading/trailing whitespace
--   3. strip markdown syntax: **, *, and underscore-emphasis
--      pairs only (standalone underscores in @handles/#hashtags/
--      filenames are left untouched), and leading #/## headers
--   4. strip HTML tags, keep inner text, keep <a href> URL as
--      "text (url)", decode common HTML entities
--   5. empty string -> NULL
--   6. strip a leading "- " bullet dash at the very start of the
--      content only (e.g. "- NEW: ..." -> "NEW: ..."); dashes
--      elsewhere in the text (hyphenated words, em-dashes, etc.)
--      are left untouched
-- Emojis/pictographs are never touched by any of the above.
--
-- Each table's trigger is only created if that table actually
-- exists in the target database - tables not present are skipped
-- (with a NOTICE), so this script also works on a partial DB that
-- only has some of the 15 tables.
-- ============================================================

CREATE OR REPLACE FUNCTION clean_text_content(input text)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    t text := input;
BEGIN
    IF t IS NULL THEN
        RETURN NULL;
    END IF;

    t := replace(t, '&amp;', '&');
    t := replace(t, '&lt;', '<');
    t := replace(t, '&gt;', '>');
    t := replace(t, '&quot;', '"');
    t := replace(t, '&#39;', '''');
    t := replace(t, '&apos;', '''');
    t := replace(t, '&nbsp;', ' ');

    -- <a href="URL">TEXT</a>  ->  TEXT (URL)
    t := regexp_replace(t, '<a\s+[^>]*href\s*=\s*["'']([^"'']*)["''][^>]*>(.*?)</a>', '\2 (\1)', 'gi');
    -- strip all remaining HTML tags, keep inner text
    t := regexp_replace(t, '<[^>]+>', '', 'g');

    -- markdown bold/italic double/single asterisk wrappers
    t := regexp_replace(t, '\*\*+', '', 'g');
    t := replace(t, '*', '');

    -- underscore-emphasis pairs only (_word_), not standalone underscores
    -- inside @handles / #hashtags / file_names
    t := regexp_replace(t, '(?<![\w])_([^_\n]+)_(?![\w])', '\1', 'g');

    -- leading markdown headers at start of a line
    t := regexp_replace(t, '^#{1,6}\s+', '', 'gn');

    -- collapse repeated horizontal whitespace
    t := regexp_replace(t, '[ \t]{2,}', ' ', 'g');

    t := btrim(t);

    -- leading bullet dash at the very start of content only
    -- (e.g. "- NEW: ..." or "— NEW: ..." -> "NEW: ..."), covers plain
    -- hyphen plus en-dash/em-dash/other unicode dash variants;
    -- dashes elsewhere mid-text are left untouched
    t := regexp_replace(t, '^[-‐‑‒–—―]+\s*', '');
    t := btrim(t);

    IF t = '' THEN
        RETURN NULL;
    END IF;

    RETURN t;
EXCEPTION WHEN OTHERS THEN
    -- Safety net: if cleaning ever fails on an unexpected input, keep the
    -- original text unchanged and let the insert/update succeed, rather
    -- than losing or blocking the write.
    RETURN input;
END;
$$;

-- ------------------------------------------------------------
-- Per-table trigger functions: only the prose/content columns
-- are cleaned. IDs, URLs, author names, hashtags(jsonb), and all
-- translated_* columns are left untouched.
-- ------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_clean_facebook_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.post_text := clean_text_content(NEW.post_text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.facebook_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON facebook_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON facebook_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_facebook_posts()';
    ELSE
        RAISE NOTICE 'Skipping facebook_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_facebook_profile_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.message := clean_text_content(NEW.message);
    NEW.message_rich := clean_text_content(NEW.message_rich);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.facebook_profile_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON facebook_profile_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON facebook_profile_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_facebook_profile_posts()';
    ELSE
        RAISE NOTICE 'Skipping facebook_profile_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_instagram_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.caption := clean_text_content(NEW.caption);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.instagram_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON instagram_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON instagram_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_instagram_posts()';
    ELSE
        RAISE NOTICE 'Skipping instagram_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_linkedin_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.title := clean_text_content(NEW.title);
    NEW.main_text := clean_text_content(NEW.main_text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.linkedin_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON linkedin_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON linkedin_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_linkedin_posts()';
    ELSE
        RAISE NOTICE 'Skipping linkedin_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_pinterest_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.title := clean_text_content(NEW.title);
    NEW.description := clean_text_content(NEW.description);
    NEW.comment_text := clean_text_content(NEW.comment_text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.pinterest_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON pinterest_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON pinterest_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_pinterest_posts()';
    ELSE
        RAISE NOTICE 'Skipping pinterest_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_reddit_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.title := clean_text_content(NEW.title);
    NEW.body := clean_text_content(NEW.body);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.reddit_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON reddit_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON reddit_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_reddit_posts()';
    ELSE
        RAISE NOTICE 'Skipping reddit_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_snapchat_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.title := clean_text_content(NEW.title);
    NEW.caption := clean_text_content(NEW.caption);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.snapchat_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON snapchat_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON snapchat_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_snapchat_posts()';
    ELSE
        RAISE NOTICE 'Skipping snapchat_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_telegram_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.text := clean_text_content(NEW.text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.telegram_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON telegram_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON telegram_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_telegram_posts()';
    ELSE
        RAISE NOTICE 'Skipping telegram_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_twitter_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.text := clean_text_content(NEW.text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.twitter_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON twitter_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON twitter_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_twitter_posts()';
    ELSE
        RAISE NOTICE 'Skipping twitter_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_twitter_profiles() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.bio := clean_text_content(NEW.bio);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.twitter_profiles') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON twitter_profiles';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON twitter_profiles FOR EACH ROW EXECUTE FUNCTION trg_clean_twitter_profiles()';
    ELSE
        RAISE NOTICE 'Skipping twitter_profiles - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_whatsapp_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.caption := clean_text_content(NEW.caption);
    NEW.text := clean_text_content(NEW.text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.whatsapp_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON whatsapp_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON whatsapp_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_whatsapp_posts()';
    ELSE
        RAISE NOTICE 'Skipping whatsapp_posts - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_youtube_comments() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.comment_text := clean_text_content(NEW.comment_text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.youtube_comments') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON youtube_comments';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON youtube_comments FOR EACH ROW EXECUTE FUNCTION trg_clean_youtube_comments()';
    ELSE
        RAISE NOTICE 'Skipping youtube_comments - table not found';
    END IF;
END $$;

CREATE OR REPLACE FUNCTION trg_clean_youtube_videos() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.video_title := clean_text_content(NEW.video_title);
    NEW.video_description := clean_text_content(NEW.video_description);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.youtube_videos') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON youtube_videos';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON youtube_videos FOR EACH ROW EXECUTE FUNCTION trg_clean_youtube_videos()';
    ELSE
        RAISE NOTICE 'Skipping youtube_videos - table not found';
    END IF;
END $$;

-- content_html is deliberately NOT cleaned here - clean_text_content()
-- strips HTML tags (rule #4), which would destroy the point of keeping
-- the raw HTML around. Only content_text (already HTML-stripped by the
-- collector) and spoiler_text (the content-warning line) are prose/
-- display text, same reasoning as every other table above only touching
-- its own prose columns and leaving raw/structured ones untouched.
CREATE OR REPLACE FUNCTION trg_clean_mastodon_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.content_text := clean_text_content(NEW.content_text);
    NEW.spoiler_text := clean_text_content(NEW.spoiler_text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.mastodon_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON mastodon_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON mastodon_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_mastodon_posts()';
    ELSE
        RAISE NOTICE 'Skipping mastodon_posts - table not found';
    END IF;
END $$;

-- text_html is deliberately NOT cleaned here - same reasoning as
-- mastodon_posts.content_html above (clean_text_content() strips HTML
-- tags, rule #4, which would defeat the point of keeping the raw HTML).
-- Only text_plain (already HTML-stripped by truth_social/collector.py's
-- strip_html()) is prose/display text. text_search is GENERATED ALWAYS
-- from text_plain, so the DB recomputes it automatically when the
-- trigger rewrites text_plain.
CREATE OR REPLACE FUNCTION trg_clean_truthsocial_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.text_plain := clean_text_content(NEW.text_plain);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.truthsocial_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON truthsocial_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON truthsocial_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_truthsocial_posts()';
    ELSE
        RAISE NOTICE 'Skipping truthsocial_posts - table not found';
    END IF;
END $$;

-- "desc" is tiktok_posts' only prose/display text column (the video
-- caption, plain text from the EnsembleData API - no raw-HTML sibling to
-- preserve, unlike mastodon_posts.content_html / truthsocial_posts.text_html
-- above). text_search is GENERATED ALWAYS from "desc", so the DB recomputes
-- it automatically when the trigger rewrites it. Quoted throughout because
-- desc is a reserved word.
CREATE OR REPLACE FUNCTION trg_clean_tiktok_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW."desc" := clean_text_content(NEW."desc");
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.tiktok_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON tiktok_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON tiktok_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_tiktok_posts()';
    ELSE
        RAISE NOTICE 'Skipping tiktok_posts - table not found';
    END IF;
END $$;

-- title is baidu_video_posts' only prose/display text column (the Chinese
-- video title from the Baidu SERP). displayed_url / domain / thumbnail are
-- machine strings and raw_data is JSONB, so none of them are rewritten.
-- clean_text_content() is CJK-safe (it only touches HTML entities/tags,
-- markdown markers and whitespace). translated_title is written later by
-- translation/run.py and is not cleaned here.
CREATE OR REPLACE FUNCTION trg_clean_baidu_video_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.title := clean_text_content(NEW.title);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.baidu_video_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON baidu_video_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON baidu_video_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_baidu_video_posts()';
    ELSE
        RAISE NOTICE 'Skipping baidu_video_posts - table not found';
    END IF;
END $$;

-- source_page_title is baidu_images' only prose/display text column (the
-- Chinese title of the web page the image was found on). image_url / thumb_url /
-- source_page_url / source_site are machine strings, keyword_* / category are
-- the scraper's own search terms and raw_data is JSONB, so none of them are
-- rewritten. clean_text_content() is CJK-safe (it only touches HTML entities/
-- tags, markdown markers and whitespace). text_search is GENERATED ALWAYS, so
-- the DB recomputes it when the trigger rewrites the title; the
-- translated_source_page_title column is written later by translation/run.py
-- and is not cleaned here.
CREATE OR REPLACE FUNCTION trg_clean_baidu_images() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.source_page_title := clean_text_content(NEW.source_page_title);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.baidu_images') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON baidu_images';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON baidu_images FOR EACH ROW EXECUTE FUNCTION trg_clean_baidu_images()';
    ELSE
        RAISE NOTICE 'Skipping baidu_images - table not found';
    END IF;
END $$;

-- title and content are baidu_tieba_posts' prose columns (the thread title and its
-- opening text, Chinese). forum / author_name / keyword_used / category are short
-- labels, post_url / author_url are machine strings and raw_data is JSONB, so none of
-- them are rewritten. clean_text_content() is CJK-safe (it only touches HTML entities/
-- tags, markdown markers and whitespace). text_search is GENERATED ALWAYS from
-- title + content, so the DB recomputes it when the trigger rewrites them;
-- translated_title / translated_content are written later by translation/run.py and
-- are not cleaned here. NOTE: this trigger + function already exist in the live DB
-- (installed by an earlier script); this block adds the identical definition to the
-- repo so a fresh DB / re-run gets it too (CREATE OR REPLACE, DROP+CREATE TRIGGER).
CREATE OR REPLACE FUNCTION trg_clean_baidu_tieba_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.title := clean_text_content(NEW.title);
    NEW.content := clean_text_content(NEW.content);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.baidu_tieba_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON baidu_tieba_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON baidu_tieba_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_baidu_tieba_posts()';
    ELSE
        RAISE NOTICE 'Skipping baidu_tieba_posts - table not found';
    END IF;
END $$;

-- text is x_posts' only prose column (the tweet / reply body, same treatment as
-- twitter_posts.text). author_name, urls and the JSONB columns (hashtags, mentions,
-- external_links, attachments, entities, raw_json) are labels / machine data and are not
-- rewritten. text_search is GENERATED ALWAYS from translated_text + text, so the DB
-- recomputes it when the trigger rewrites text; translated_text is written later by
-- translation/run.py and is not cleaned here. The scraper re-writes text on every
-- re-sighting (UPDATE), which this BEFORE INSERT OR UPDATE trigger covers too.
CREATE OR REPLACE FUNCTION trg_clean_x_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.text := clean_text_content(NEW.text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.x_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON x_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON x_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_x_posts()';
    ELSE
        RAISE NOTICE 'Skipping x_posts - table not found';
    END IF;
END $$;

-- text is weibo_posts' only prose column (the Chinese post body; the actor pads it with
-- leading/trailing blanks, which rules 1-2 collapse/trim). author_name, source, location
-- and the urls are labels / machine strings and the JSONB columns (pics, topics, at_users,
-- raw_json) are machine data, so none of them are rewritten. text_search is GENERATED
-- ALWAYS from translated_text + text, so the DB recomputes it when the trigger rewrites
-- text; translated_text is written later by translation/run.py and is not cleaned here.
CREATE OR REPLACE FUNCTION trg_clean_weibo_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.text := clean_text_content(NEW.text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.weibo_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON weibo_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON weibo_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_weibo_posts()';
    ELSE
        RAISE NOTICE 'Skipping weibo_posts - table not found';
    END IF;
END $$;

-- post_text is chirpwire_posts' only prose column (the Arabic/English/Bengali/... post body).
-- author_handle / author_name / hashtag_queried / relative_time_text are labels, thread_url /
-- author_profile_url are machine strings, raw_html is the stored source fragment that must stay
-- raw (clean_text_content() would strip its tags) and hashtags / media are JSONB, so none of
-- them are rewritten. text_search is GENERATED ALWAYS from translated_post_text + post_text, so
-- the DB recomputes it when the trigger rewrites post_text; translated_post_text is written
-- later by translation/run.py and is not cleaned here.
CREATE OR REPLACE FUNCTION trg_clean_chirpwire_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.post_text := clean_text_content(NEW.post_text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.chirpwire_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON chirpwire_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON chirpwire_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_chirpwire_posts()';
    ELSE
        RAISE NOTICE 'Skipping chirpwire_posts - table not found';
    END IF;
END $$;

-- content is discord_posts' only prose column (the Discord message text: English, Bengali, Arabic,
-- ... with Discord markdown, <@id> mentions, <:emoji:id> custom emojis). author / server_name /
-- channel_name / keyword_used are labels, url and the *_id columns are machine strings and raw_json /
-- matched / attachments are JSONB, so none of them are rewritten. Discord wraps a link in <...> to
-- suppress its embed preview; the generic HTML-tag strip in clean_text_content() would delete the whole
-- link, so <http(s)://...> is unwrapped to the bare URL first (mentions/emojis are still stripped).
-- text_search is GENERATED ALWAYS from translated_content + content, so the DB recomputes it when the
-- trigger rewrites content; translated_content is written later by translation/run.py and is not
-- cleaned here.
CREATE OR REPLACE FUNCTION trg_clean_discord_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.content := clean_text_content(regexp_replace(NEW.content, '<(https?://[^>[:space:]]+)>', '\1', 'g'));
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.discord_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON discord_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON discord_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_discord_posts()';
    ELSE
        RAISE NOTICE 'Skipping discord_posts - table not found';
    END IF;
END $$;

-- ------------------------------------------------------------
-- NOTE on rule #7 (dedup): dropped per agreement - not included
-- in this preprocessing pass at all.
-- ------------------------------------------------------------

-- kashmirfight_posts: Matrix chat messages (kashmirfight/all_data.json). Only the prose column
-- message_content is cleaned; username/room_name are labels, urls/paths are machine strings and
-- links/raw_data are JSONB. text_search is GENERATED, so the DB recomputes it when the trigger
-- rewrites message_content; translated_message_content is written later by translation/run.py
-- and is not cleaned here.
CREATE OR REPLACE FUNCTION trg_clean_kashmirfight_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.message_content := clean_text_content(NEW.message_content);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.kashmirfight_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON kashmirfight_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON kashmirfight_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_kashmirfight_posts()';
    ELSE
        RAISE NOTICE 'Skipping kashmirfight_posts - table not found';
    END IF;
END $$;

-- rocketchat_messages: Rocket.Chat channel messages (RocketChat/). Only
-- the prose column text is cleaned; author_*/channel_* are labels, urls are machine strings and
-- attachments/research/raw_data are JSONB. text_search is GENERATED, so the DB recomputes it when
-- the trigger rewrites text; translated_text is written later by translation/run.py and is not
-- cleaned here.
CREATE OR REPLACE FUNCTION trg_clean_rocketchat_messages() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.text := clean_text_content(NEW.text);
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.rocketchat_messages') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON rocketchat_messages';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON rocketchat_messages FOR EACH ROW EXECUTE FUNCTION trg_clean_rocketchat_messages()';
    ELSE
        RAISE NOTICE 'Skipping rocketchat_messages - table not found';
    END IF;
END $$;

-- wechat_posts: WeChat Official Account articles (WeChat/). Clean title, summary and content_text
-- (also strips Sogou/WeChat search highlight markers \uE40A / \uE40B if present).
CREATE OR REPLACE FUNCTION trg_clean_wechat_posts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.title IS NOT NULL THEN
        NEW.title := clean_text_content(replace(replace(NEW.title, chr(58378), ''), chr(58379), ''));
    END IF;
    IF NEW.summary IS NOT NULL THEN
        NEW.summary := clean_text_content(replace(replace(NEW.summary, chr(58378), ''), chr(58379), ''));
    END IF;
    IF NEW.content_text IS NOT NULL THEN
        NEW.content_text := clean_text_content(replace(replace(NEW.content_text, chr(58378), ''), chr(58379), ''));
    END IF;
    RETURN NEW;
END; $$;
DO $$
BEGIN
    IF to_regclass('public.wechat_posts') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS clean_before_write ON wechat_posts';
        EXECUTE 'CREATE TRIGGER clean_before_write BEFORE INSERT OR UPDATE ON wechat_posts FOR EACH ROW EXECUTE FUNCTION trg_clean_wechat_posts()';
    ELSE
        RAISE NOTICE 'Skipping wechat_posts - table not found';
    END IF;
END $$;
