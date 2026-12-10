"""
ingest.py
=========
Reads raw platform JSON/JSONL files + per-platform mapping configs,
validates against the unified social media schema, normalizes every
record, and upserts into 12 SEPARATE per-platform tables in PostgreSQL:

    facebook_posts, facebook_profile_posts, instagram_posts, linkedin_posts,
    pinterest_posts, reddit_posts, snapchat_posts, telegram_posts,
    whatsapp_posts, youtube_videos, youtube_comments, twitter_posts,
    twitter_profiles

ADDED IN THIS VERSION (v10 — twitter re-pointed at its new EnsembleData
shape + twitter_profiles, TWITTER ONLY, no other platform touched):
    - twitter/src/main.py (the EnsembleData-based collector, now run by
      main.py's Twitter worker) replaced the old scraper that used to
      produce the "search export" envelope shape (author.username,
      public_metrics, entities.hashtags, referenced_tweets,
      attachments.media_keys, _meta.*) this file's twitter branch was
      previously written against. That old shape no longer exists
      anywhere in output/twitter/ — every _twitter_* helper and normalize()
      branch built for it was effectively dead code. Replaced with logic
      for the new shape (twitter/src/database.py's `tweets` table,
      exported as output/twitter/tweets.json), which is already
      near-identical to twitter_posts' own columns — see mapping/twitter.json.
    - twitter_posts' column list in TABLE_SCHEMAS was previously "inferred,
      not copied from a provided DDL" (per the old comment above it) and
      turned out to be missing a real `entities` jsonb column that exists
      on the live table — confirmed against information_schema and added.
    - NEW: twitter_profiles table + "twitter_profile" pseudo-platform for
      output/twitter/profiles.json (twitter/src/database.py's `users`
      table) — modeled on facebook_profile: own mapping file
      (mapping/twitter_profile.json), own table, own row builder
      (_twprofile_row(), reads the raw record almost verbatim, same as
      _fbprofile_row()), sharing twitter's output directory via
      PLATFORM_OUTPUT_DIR_OVERRIDE. NOT wired into embed_ingest.py's
      TABLES list — this is structured profile data, not embedded RAG
      content, unlike twitter_posts (which already was, and needed no
      embedding-pipeline changes since its columns/table didn't move).
    - load_records(): twitter moved OFF the JSON_DIR_PLATFORMS multi-file
      glob (which now serves reddit only) onto the same fixed-filename
      PLATFORM_FILENAMES path every other single-file platform uses, plus
      a small envelope-unwrap step (TWITTER_ENVELOPE_KEY) since
      twitter/src/main.py wraps its records under a "tweets"/"profiles"
      key instead of writing a bare JSON list.

ADDED IN A PREVIOUS VERSION (v9 — facebook_profile_posts, FACEBOOK ONLY, no
other platform touched):
    - main.py's Facebook worker now runs a second pipeline,
      src/facebook_profile_data.py, alongside the existing keyword-search
      scraper — see main.py's module docstring. Its output
      (facebook_profile_posts.json) merges into the SAME output/facebook/
      directory as facebook_trending_posts.json, and is ingested into a
      NEW facebook_profile_posts table (DDL supplied by the user, then
      altered at the user's request so url is the real PRIMARY KEY instead
      of the serial `id` — `id` still exists as a plain BIGSERIAL column,
      just no longer the PK). Unlike facebook_posts/instagram_posts/
      reddit_posts/telegram_posts above (which still have no natural
      unique key and fall back to ON CONFLICT DO NOTHING), this table gets
      a real ON CONFLICT (url) DO UPDATE — re-running ingest against an
      unchanged output file updates the existing row in place instead of
      duplicating it.
    - Modeled as its own pseudo-platform, "facebook_profile", entirely
      separate from "facebook" (which keeps ingesting
      facebook_trending_posts.json into facebook_posts exactly as
      before) — NOT a second source file merged into the existing
      "facebook" platform branch. The raw record shape from
      danek/facebook-pages-posts-ppr (post_id, type, url, message,
      author.{id,name,url,profile_picture_url,delegate_page_id}, ...)
      shares almost no field names with the keyword-search actor's shape
      (postText, reactionsCount, author.profileUrl, ...), so keeping them
      as two independent platform entries — each with its own mapping
      file (mapping/facebook.json vs mapping/facebook_profile.json),
      table (facebook_posts vs facebook_profile_posts), and row builder
      (_fb_row vs _fbprofile_row) — avoids fragile raw-shape sniffing
      inside a single shared code path.
    - Because facebook_profile_posts.json physically lives under
      output/facebook/ (not output/facebook_profile/), load_records()
      now consults a new PLATFORM_OUTPUT_DIR_OVERRIDE dict to resolve the
      "facebook_profile" platform key to the "facebook" output subfolder
      — every other platform's load_records() path is unaffected.
    - facebook_profile_posts's columns already match the raw record
      almost 1:1 (unlike facebook_posts, which normalize() has to
      substantially reshape into the unified schema first), so
      _fbprofile_row() reads straight from the raw record rather than
      the normalized dict — normalize()'s new "facebook_profile" branch
      only exists to give dedupe_key_fn a stable post_id.

FIXED IN THIS VERSION (root cause of the "column ... does not exist"
errors on every platform):
    - The previous version assumed all 9 destination tables shared one
      universal 46-column layout (platform, post_id, post_url, ...) and
      built ONE generic INSERT statement for all of them. None of the
      real tables in SCHEMA_1.txt actually have that layout (e.g.
      telegram_posts has no "platform" column at all, facebook_posts
      calls its PK "url" not "post_url", etc). That mismatch is what
      threw `column "platform" of relation "telegram_posts" does not
      exist` and would have thrown an equivalent error on every other
      platform table as soon as it got to them.
    - Replaced with TABLE_SCHEMAS: a per-table registry of
      {columns, conflict_columns, row_fn} that maps the normalized
      record to EXACTLY the columns each real table has, in the order
      declared in SCHEMA_1.txt.
    - Only tables that actually have a UNIQUE/PRIMARY KEY in
      SCHEMA_1.txt (facebook_posts.url, linkedin_posts.post_url,
      pinterest_posts.pin_id, youtube_comments.comment_id) use
      ON CONFLICT ... DO UPDATE. The rest (instagram_posts,
      snapchat_posts, telegram_posts, reddit_posts) have no natural
      unique key today (only the serial `id`), so they get a plain
      INSERT. See OPTIONAL_UNIQUE_CONSTRAINT_MIGRATIONS below if you
      want real upsert behavior on those too.
    - Removed the old blanket "updated_at = NOW()" in every ON CONFLICT
      clause — most of these tables don't even have an updated_at
      column (only youtube_comments does), so that was a second,
      separate bug that would have fired right after the column bug
      was fixed.

FIXED IN *THIS* VERSION (v2 — the youtube_videos / FK problem):
    - `youtube_videos` was previously never populated at all (every
      record was routed straight to `youtube_comments`), but
      `youtube_comments.video_id` has a
      `FOREIGN KEY ... REFERENCES youtube_videos(video_id) ON DELETE
      CASCADE`. Since the parent video row never existed, EVERY
      YouTube comment batch failed with:
          insert or update on table "youtube_comments" violates
          foreign key constraint "fk_youtube_video"
    - Each raw YouTube record already carries full video-level
      metadata (video_id, video_title, video_url, video_description,
      channel_name, channel_id, video_view_count, video_like_count,
      video_comment_count_est, video_published_at) *alongside* the
      single comment it represents. The youtube branch of the main
      ingest loop now builds BOTH a `youtube_videos` row (deduped by
      video_id) and a `youtube_comments` row (deduped by comment_id)
      from every record.
    - Added TABLE_INSERT_PRIORITY so that, within a platform's batch,
      `youtube_videos` is always inserted+committed strictly before
      `youtube_comments` — satisfying the FK on every run, including
      the very first one where neither table has any rows yet.
    - youtube_videos.updated_at has `DEFAULT now()` (unlike
      youtube_comments.updated_at, which has no default). To respect
      that default on first insert while still bumping it forward on
      re-scrape, `updated_at` is deliberately left OUT of the
      youtube_videos insert column list, and build_insert_sql() now
      appends `updated_at = NOW()` to the ON CONFLICT SET clause via a
      new `touch_updated_at` schema flag instead.

FIXED IN *THIS* VERSION (v3 — twitter "search export" envelope files):
    - Some Twitter/X scrapes (hashtag/keyword search exports) are saved
      as a single JSON OBJECT wrapping the real tweets under a "posts"
      key, e.g.:
          {
            "exported_at": "...", "total_posts": 40, "keyword": "#asean",
            "type": "normal", "date_range": {...},
            "posts": [ {..one tweet..}, {..another tweet..}, ... ]
          }
      rather than being a bare JSON list of tweet objects (which is
      what reddit's *.json files, and OTHER twitter *.json files, look
      like). The previous loader's `data if isinstance(data, list)
      else [data]` line — shared with reddit via JSON_DIR_PLATFORMS —
      would treat that whole envelope object as ONE fake record, so
      none of the 40 real tweets inside "posts" ever reached
      normalize() at all (and the one fake "record" that WAS produced
      would have failed or produced garbage, since it has none of the
      fields _twitter_post_url/_twitter_hashtags/etc. expect).
    - Every individual tweet inside "posts" already matches the exact
      shape the existing twitter-specific helpers expect (_meta.post_url,
      _meta.scraped_at, author.username, entities.hashtags,
      public_metrics, attachments.media_keys, ...) — nothing about
      normalize() or the twitter row-builder needed to change.
    - Fix is isolated to load_records(): for platform == "twitter"
      ONLY, if the parsed JSON is a dict with a list under "posts",
      unwrap it so each tweet is treated as its own record (falling
      back to the envelope's own "keyword" field, stripped of a
      leading "#", if a per-tweet keyword is ever needed). Any twitter
      *.json file that is a bare list (the older/other format) still
      goes through the exact same code path as before. Reddit's
      loading branch is completely untouched.

FIXED IN *THIS* VERSION (v4 — snapchat field mapping, SNAPCHAT ONLY,
no other platform touched):
    Every snapchat-specific block in normalize() was written against
    field names that don't exist in the real scraper output
    (snapchat_posts.json). Concretely, against a real sample record
    (spotlight_url, platform, search_term, crawler_run_id,
    collected_at_utc, title, caption, language, creator, posted_at,
    hashtags, view_count, likes, comments, shares, embedded_comments,
    top_comments, scraped_at_utc):
    - post_id: old code looked for "spotlight_id"/"id"/"post_url"/
      "video_url", none of which exist — the id can only be recovered
      by regexing it out of "spotlight_url". Fixed in
      _snapchat_post_id().
    - author: old code read "creator_username"/"creator_display_name"
      (don't exist) and defaulted "is_verified" (doesn't exist) to
      False. The real "creator" field is a full profile URL
      ("https://www.snapchat.com/@handle"); the username is now
      extracted via _snapchat_username(), and is_author_verified is
      left as None (unknown) rather than a fabricated False.
    - dates: old code read "created_time"/"scraped_at" (don't exist).
      Real fields are "posted_at" (date-only, "%Y-%m-%d") and
      "scraped_at_utc".
    - engagement: old code hardcoded likes/comments_count to None and
      read "share_count"/"view_count" for shares (wrong name — the
      real field is "shares", not "share_count"). Real data has
      top-level "likes", "comments", "shares", "view_count" ints
      directly.
    - title/language: old code hardcoded BOTH to None even though the
      real scrape supplies both directly — every snapchat row was
      silently losing its title and language.
    - keyword: old code read "keyword_used" (doesn't exist); real
      field is "search_term".
    - post_url: old code read "post_url"/"video_url" (neither exists);
      real (and only) field is "spotlight_url".
    - hashtags: real "hashtags" field is a STRING (usually ""), not a
      list — old code's `record.get("hashtags") or []` would pass a
      raw string straight through. Fixed via _snapchat_hashtags().
    - platform_metadata: old code stored "duration_seconds"/
      "creator_id"/"avatar_used"/"top_comments_text", none of which
      exist in the real scrape (all always None). Replaced with the
      real "search_term"/"crawler_run_id"/"collected_at_utc", and
      "top_comments_text" is now DERIVED from the real "top_comments"
      list via _snapchat_top_comments_text() instead of read from a
      field that never existed.
    - _snap_row(): the "comments" column was hardcoded to None even
      though normalize() already computes a real comments_count from
      the raw "comments" field for the neighboring "comment_count"
      column — both now get that value.
    No other platform's logic (facebook/instagram/linkedin/reddit/
    youtube/pinterest/telegram/whatsapp/twitter) was changed.

FIXED IN *THIS* VERSION (v5 — snapchat top_comments_text JSONB type
mismatch, SNAPCHAT ONLY, no other platform touched):
    - The real snapchat_posts table declares top_comments_text as
      JSONB, not TEXT. _snap_row() was passing the plain Python string
      returned by _snapchat_top_comments_text() (e.g. "first comment |
      second comment") straight into that column with NO Json()
      wrapper — every other JSONB column in the same row
      (embedded_comments, top_comments, hashtags) WAS already wrapped
      in psycopg2's Json() adapter, this one column was the sole
      exception. A bare non-JSON string handed to a jsonb column makes
      Postgres run it through jsonb_in() as literal JSON source text,
      which raises "invalid input syntax for type json" for any row
      that actually has top comments — and because rows are sent via
      execute_values() in batches of up to 500, ONE such row rolled
      back the ENTIRE batch, silently losing every other snapchat row
      in it too (not just the bad one).
    - Fixed by wrapping the derived text in Json(...) the same way the
      other JSONB columns already are, so it's stored as a proper JSON
      string value; NULL is still written when there are no top
      comments, exactly as before.
    - Isolated to _snap_row() — nothing else in this file changed.

FIXED IN *THIS* VERSION (v7 — snapchat ingested_at never stored,
SNAPCHAT ONLY, no other platform touched):
    - The real snapchat_posts table has an ingested_at column
      (timestamp with time zone, nullable, no DEFAULT). It was missing
      from both the TABLE_SCHEMAS["snapchat_posts"]["columns"] list and
      the _snap_row() return tuple, so every INSERT left it NULL.
    - Fixed by appending "ingested_at" to the columns list and
      supplying datetime.now(timezone.utc).isoformat() as the last
      element of the _snap_row() tuple. No other platform's logic was
      changed.

FIXED IN *THIS* VERSION (v6 — reddit raw files moved into a
_yars_raw subfolder, REDDIT LOADING ONLY, no other platform touched):
    - Reddit's scraper output directory changed shape: files used to
      sit directly at output/reddit/*.json, but now land one level
      deeper at output/reddit/_yars_raw/*.json. The individual record
      shape inside those files is UNCHANGED (id, platform, title,
      body, url, author, source, keyword, published, collected_at) —
      normalize()'s reddit branch and _reddit_row() did not need any
      changes.
    - Without this fix, load_records("reddit") globbed
      output/reddit/*.json, found nothing (the files had moved), and
      silently returned an empty list — reddit_posts would receive
      ZERO rows with no hard error, just a
      "[WARN] No .json files found in output/reddit" log line.
    - Fixed via a new JSON_DIR_SUBFOLDER registry: platforms listed
      there get their base directory extended with the given
      subfolder before globbing for *.json files, inside the existing
      JSON_DIR_PLATFORMS branch of load_records(). Twitter (the other
      platform sharing that branch) is NOT in JSON_DIR_SUBFOLDER, so
      its files are still read directly from output/twitter/*.json,
      completely unaffected by this change.

FIXED IN *THIS* VERSION (v8 — telegram media_link and external_link,
TELEGRAM ONLY, no other platform touched):
    - The new telegram_pipeline.py (replacing the old inline Telethon
      scraper in main.py) writes a different record shape:
        OLD: media = {image_post_url, video_post_url, audio_post_url,
                      document_post_url}  (nested, keyed by type)
             urls  = [list of external URLs]
        NEW: media = {type: "photo"|"document", url: "..."}  or  {}
             media_link = "https://t.me/..." or null  (flat string)
             external_link = "https://..." or null    (flat string)
             urls  = []  (always empty — scraper now uses external_link)
    - _telegram_media(): old helper only checked the old nested keys
      (image_post_url, video_post_url, audio_post_url, document_post_url)
      — all absent in the new format — so media_link was always written
      as NULL to telegram_posts.media_link even for photo/document posts.
      Fixed by falling back to record["media_link"] (and the new
      media.type to route it to the right slot) when all old keys are
      absent.
    - ext_links (telegram branch of normalize()): old code read
      record.get("urls") which is always [] in the new format, so
      external_link was always written as NULL. Fixed by falling back
      to [record["external_link"]] when the urls list is empty and
      external_link is set.
    - No other platform's logic (facebook/instagram/linkedin/reddit/
      youtube/pinterest/snapchat/whatsapp/twitter) was changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse, unquote

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json, execute_values

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG  ←  Edit these if your layout / credentials differ
# ─────────────────────────────────────────────────────────────────────────────
SOCIAL_MEDIA_ROOT = Path(__file__).resolve().parent  # was hardcoded /home/sherya/rakshitha/social_media (previous machine)

OUTPUT_DIR  = str(SOCIAL_MEDIA_ROOT / "output")
MAPPING_DIR = str(SOCIAL_MEDIA_ROOT / "mapping")
SCHEMA_PATH = str(SOCIAL_MEDIA_ROOT / "unified_social_media_schema_v1_3.json")

# ─────────────────────────────────────────────────────────────────────────────
# LOGGING  ←  writes ingest.py's log output to
#             <project>/logs/ingest.log
#             (in addition to the console), so it survives past the run.
# ─────────────────────────────────────────────────────────────────────────────
LOG_DIR  = SOCIAL_MEDIA_ROOT / "logs"
LOG_PATH = str(LOG_DIR / "ingest.log")


def _build_logger() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("ingest")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # Avoid stacking duplicate handlers if this module/function is
    # imported and _build_logger() ends up called more than once.
    if not logger.handlers:
        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )

        file_handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
        file_handler.setFormatter(fmt)
        logger.addHandler(file_handler)

        console_handler = logging.StreamHandler()
        console_handler.setFormatter(fmt)
        logger.addHandler(console_handler)

    return logger


DB_CONFIG = {
    "host":     os.environ.get("PGHOST",     "10.10.180.241"),
    "port":     int(os.environ.get("PGPORT", "13366")),
    "database": os.environ.get("PGDATABASE", "shaktidb_social"),
    "user":     os.environ.get("PGUSER",     "social-media"),
    "password": os.environ.get("PGPASSWORD", "social-media"),
}

PLATFORMS = ["facebook", "facebook_profile", "instagram", "linkedin", "reddit", "youtube", "pinterest", "snapchat", "telegram", "whatsapp", "twitter", "twitter_profile", "mastodon", "truth_social", "tiktok", "baidu_video", "baidu_image", "baidu_tieba", "x_crawler", "weibo", "chirpwire", "kashmirfight", "rocketchat", "discord", "wechat"]

PLATFORM_FILENAMES = {
    "facebook":  "facebook_trending_posts.json",
    "facebook_profile": "facebook_profile_posts.json",
    "instagram": "instagram_posts.json",
    "pinterest": "pinterest_posts.json",
    "snapchat":  "snapchat_posts.json",
    "telegram":  "telegram_posts.json",
    "whatsapp":  "whatsapp_posts.json",
    "mastodon":  "mastodon_posts.json",
    # reddit/reddit_data.py (EnsembleData keyword search) appends new posts to
    # this single accumulated file via main.py's _reddit_worker(). The old
    # per-keyword output/reddit/_yars_raw/*.json files are no longer read.
    "reddit":    "reddit_posts.json",
    # main.py's _truth_social_worker() globs truth_social/output/<topic>/posts.json
    # and merges them (deduped by post_id) into this single accumulated file
    # under output/truth_social/, same fixed-filename shape as mastodon above.
    "truth_social": "truthsocial_posts.json",
    # main.py's _tiktok_worker() reads tiktok/output/all_posts.jsonl (single
    # accumulated JSONL file, own dedup by post_id) and merges it (deduped
    # again by post_id) into this single accumulated JSON file under
    # output/tiktok/, same fixed-filename shape as mastodon/truth_social above.
    "tiktok": "tiktok_posts.json",
    # main.py's _baidu_video_worker() reads BaiduVideo/data/baidu_video_posts.jsonl
    # (append-only archive of videos the scraper's own DB upsert accepted) and
    # writes the last 7 days of it (deduped by url) into this single JSON file under
    # output/BaiduVideo/ (see PLATFORM_OUTPUT_DIR_OVERRIDE), same fixed-filename
    # shape as tiktok above.
    "baidu_video": "baidu_video_posts.json",
    # main.py's _baidu_image_worker() runs BaiduImage/run.py (scrape) + push_to_db.py
    # (24h dedup, DB-first insert) and writes the images of this cycle's scrape
    # summaries (deduped by run_id + image_hash) into this single JSON file under
    # output/BaiduImage/ -- REPLACED every cycle, not accumulated (~18k images per
    # scrape). push_to_db.py already stored them, so load_records() drops every
    # record that is already in baidu_images (see _baidu_image_drop_stored).
    "baidu_image": "baidu_images.json",
    # main.py's _baidu_tieba_worker() runs BaiduTieba/src/baidu_tieba_data.py (DB-first
    # upsert into baidu_tieba_posts, posts also appended to data/YYYY-MM/
    # baidu_tieba_posts.json) and writes the posts collected in the last 7 days
    # (deduped by url) into this single JSON file under output/BaiduTieba/ -- REPLACED
    # every cycle, not accumulated. baidu_tieba_posts.post_url is UNIQUE, so the insert
    # is a plain back-fill (ON CONFLICT DO NOTHING).
    "baidu_tieba": "baidu_tieba_posts.json",
    # main.py's _x_crawler_worker() runs x-crawler/main.py in chunks (DB-first: the
    # scraper upserts into x_posts itself and exports output/tweets_<ts>.jsonl) and folds
    # the new exports (posts AND replies, deduped by tweet id, last 7 days) into this
    # single JSON file under output/x-crawler/. x_posts.tweet_id is the PRIMARY KEY, so
    # the insert is a plain back-fill (ON CONFLICT DO NOTHING).
    "x_crawler": "x_posts.json",
    # main.py's _weibo_worker() runs Weibo/main.py (Apify "Weibo Scraper" actor, keywords
    # from monitor_targets platform='weibo'; the scraper only appends to its own
    # Weibo/output/output.jsonl, it never writes weibo_posts itself) and folds that file
    # (deduped by weiboId, the first cycle in full, afterwards the last 7 days by fetch
    # time) into this single JSON file under output/Weibo/ -- REPLACED every cycle.
    # weibo_posts.weibo_id is UNIQUE, so the insert is ON CONFLICT DO NOTHING.
    "weibo": "weibo_posts.json",
    # main.py's _chirpwire_worker() runs ChirpWire/run_once.py (hashtag search of chirpwire.net,
    # hashtags from monitor_targets platform='chirpwire'; the scraper only appends to its own
    # ChirpWire/output/output.jsonl, one line per (post_id, hashtag_queried), and never writes
    # chirpwire_posts itself) and folds that file (one record per post_id, the first cycle in
    # full, afterwards the last 3 days by fetch time) into this single JSON file under
    # output/ChirpWire/ -- REPLACED every cycle. chirpwire_posts.post_id is UNIQUE, so the
    # insert is ON CONFLICT DO NOTHING.
    "chirpwire": "chirpwire_posts.json",
    # discord_scraper/ (Playwright keyword scraper over the Discord servers the logged-in account
    # joined) never touches the database: it writes one output/YYYY-MM/run_<ts>.json per run into
    # its own folder. main.py's _discord_worker() runs scrape.py and folds those run files (one
    # record per message_id, the first cycle in full, afterwards the last 3 days) into this single
    # JSON file under output/discord_scraper/ -- REPLACED every cycle. discord_posts.message_id is
    # UNIQUE, so the insert is ON CONFLICT DO NOTHING.
    "discord": "discord_posts.json",
    # kashmirfight/ is a Windows-only collector (pywinauto drives Element Desktop) that appends
    # Matrix room messages to kashmirfight/all_data.json; it cannot run on this server and never
    # touches the database. main.py's _kashmirfight_worker() validates that file (a copy the
    # operator drops here) and writes its de-duplicated records into this single JSON file under
    # output/kashmirfight/ -- REPLACED every cycle (the whole archive: it is small). ingest.py is
    # the loader; kashmirfight_posts.dedupe_key is UNIQUE, so the insert is ON CONFLICT DO NOTHING.
    "kashmirfight": "kashmirfight_posts.json",
    # main.py's _rocketchat_worker() runs RocketChat/rocketchat_data.py --hours 24 (Rocket.Chat REST
    # API: the last 24 h of the channels in its config/config.json; needs the token / user id in the
    # folder's .env). The collector saves new messages to Postgres itself AND writes
    # RocketChat/output/rocket_chat_research_data_last24h.json (channels -> messages), which main.py
    # flattens into this single JSON file under output/RocketChat/, ONE record per message,
    # accumulated across runs (a failed run never shrinks it). ingest.py is the safety-net loader:
    # rocketchat_messages.message_id is UNIQUE, so the insert is ON CONFLICT DO NOTHING and messages
    # the collector already stored are skipped (translated_text / embedding are never overwritten).
    "rocketchat": "rocketchat_messages.json",
    "wechat": "wechat_posts.json",
    # >>> CHANGED: twitter moved OFF the JSON_DIR_PLATFORMS multi-file glob
    # (see JSON_DIR_PLATFORMS below) now that twitter/src/main.py writes a
    # single accumulated file per dataset, same shape as every fixed-
    # filename platform here -- just wrapped in a {"tweets": [...]} /
    # {"profiles": [...]} envelope instead of a bare list, handled by the
    # dedicated branch in load_records() (see TWITTER_ENVELOPE_KEY below).
    "twitter":         "tweets.json",
    "twitter_profile": "profiles.json",
}

# facebook_profile isn't a real platform folder of its own — main.py's
# Facebook worker merges BOTH facebook_data.py's and
# facebook_profile_data.py's output into the same output/facebook/
# directory (see main.py's _facebook_worker() docstring), so
# facebook_profile_posts.json lives at output/facebook/facebook_profile_posts.json,
# not output/facebook_profile/facebook_profile_posts.json. Any platform
# listed here gets ITS OWN key substituted for the output subfolder name
# in load_records() below, instead of the platform key itself.
PLATFORM_OUTPUT_DIR_OVERRIDE: Dict[str, str] = {
    "facebook_profile": "facebook",
    # profiles.json lives alongside tweets.json in output/twitter/, not in
    # a separate output/twitter_profile/ — same reasoning as facebook_profile.
    "twitter_profile": "twitter",
    # the folder is output/BaiduImage/ (CamelCase, like the BaiduImage/ project
    # folder), not output/baidu_image/ like the platform key.
    "baidu_image": "BaiduImage",
    # same: output/BaiduTieba/ (CamelCase, like the BaiduTieba/ project folder).
    "baidu_tieba": "BaiduTieba",
    # same: output/BaiduVideo/ (CamelCase, like the BaiduVideo/ project folder).
    "baidu_video": "BaiduVideo",
    # the folder is output/x-crawler/ (hyphen, like the x-crawler/ project folder), not
    # output/x_crawler/ like the platform key.
    "x_crawler": "x-crawler",
    # the folder is output/Weibo/ (CamelCase, like the Weibo/ project folder), not
    # output/weibo/ like the platform key.
    "weibo": "Weibo",
    # the folder is output/ChirpWire/ (CamelCase, like the ChirpWire/ project folder), not
    # output/chirpwire/ like the platform key.
    "chirpwire": "ChirpWire",
    # the folder is output/discord_scraper/ (like the discord_scraper/ project folder), not
    # output/discord/ like the platform key.
    "discord": "discord_scraper",
    # the folder is output/RocketChat/ (CamelCase, like the RocketChat/ project folder), not
    # output/rocketchat/ like the platform key.
    "rocketchat": "RocketChat",
    "wechat": "WeChat",
}

JSONL_DIR_PLATFORMS = {"youtube", "linkedin"}
# reddit output is "however many *.json files happen to be in the platform
# folder" (one per keyword, under _yars_raw/ — see JSON_DIR_SUBFOLDER below),
# each a bare JSON list. twitter used to share this branch too (its old
# scraper wrote one file per search export), but as of the EnsembleData
# rewrite it writes a single accumulated file instead — see
# PLATFORM_FILENAMES / TWITTER_ENVELOPE_KEY.
JSON_DIR_PLATFORMS: set = set()  # reddit left this list: single accumulated file now, see PLATFORM_FILENAMES

# twitter/src/main.py writes tweets.json / profiles.json as a single JSON
# OBJECT wrapping the real records under a fixed key, e.g.
#   {"generated_at": "...", "tweet_count": 1255, "tweets": [ {...}, ... ]}
# rather than a bare JSON list — load_records() unwraps this for any
# platform listed here (see the dedicated branch below).
TWITTER_ENVELOPE_KEY: Dict[str, str] = {
    "twitter":         "tweets",
    "twitter_profile": "profiles",
}

# >>> CHANGED (v6): reddit's raw *.json files now live one directory
# level deeper than before — output/reddit/_yars_raw/*.json instead of
# output/reddit/*.json. Any platform listed here gets its base dir
# extended with the given subfolder before globbing, inside the
# JSON_DIR_PLATFORMS branch of load_records(). Twitter is deliberately
# NOT listed here — its files are still read directly from
# output/twitter/*.json, unaffected by this change. If a platform's
# raw-file location moves again in the future, update this dict rather
# than touching load_records() itself.
JSON_DIR_SUBFOLDER: Dict[str, str] = {
    "reddit": "_yars_raw",
}

# ─────────────────────────────────────────────────────────────
# DESTINATION TABLES — 9 separate per-platform tables
# ─────────────────────────────────────────────────────────────
TABLE_MAP: Dict[str, str] = {
    "facebook":  "facebook_posts",
    "facebook_profile": "facebook_profile_posts",
    "instagram": "instagram_posts",
    "linkedin":  "linkedin_posts",
    "pinterest": "pinterest_posts",
    "reddit":    "reddit_posts",
    "snapchat":  "snapchat_posts",
    "telegram":  "telegram_posts",
    "whatsapp":  "whatsapp_posts",
    "twitter":   "twitter_posts",
    "twitter_profile": "twitter_profiles",
    "mastodon":  "mastodon_posts",
    "truth_social": "truthsocial_posts",
    "tiktok":    "tiktok_posts",
    "baidu_video": "baidu_video_posts",
    "baidu_image": "baidu_images",
    "baidu_tieba": "baidu_tieba_posts",
    "x_crawler": "x_posts",
    "weibo":     "weibo_posts",
    "chirpwire": "chirpwire_posts",
    "discord":   "discord_posts",
    "kashmirfight": "kashmirfight_posts",
    "rocketchat": "rocketchat_messages",
    "wechat":     "wechat_posts",
}

DISPLAY_NAMES: Dict[str, str] = {
    "facebook_posts":         "Facebook",
    "facebook_profile_posts": "Facebook Profile",
    "instagram_posts":  "Instagram",
    "linkedin_posts":   "LinkedIn",
    "pinterest_posts":  "Pinterest",
    "reddit_posts":     "Reddit",
    "snapchat_posts":   "Snapchat",
    "telegram_posts":   "Telegram",
    "whatsapp_posts":   "WhatsApp",
    "youtube_videos":   "YouTube Videos",
    "youtube_comments": "YouTube Comments",
    "twitter_posts":    "Twitter/X",
    "twitter_profiles": "Twitter/X Profiles",
    "mastodon_posts":   "Mastodon",
    "truthsocial_posts": "Truth Social",
    "tiktok_posts":      "TikTok",
    "baidu_video_posts": "Baidu Video",
    "baidu_images":      "Baidu Image",
    "baidu_tieba_posts": "Baidu Tieba",
    "x_posts":           "X (x-crawler)",
    "weibo_posts":       "Weibo",
    "chirpwire_posts":   "ChirpWire",
    "discord_posts":     "Discord",
    "kashmirfight_posts": "KashmirFight",
    "rocketchat_messages": "Rocket.Chat",
    "wechat_posts": "WeChat",
}

# >>> CHANGED: governs the order tables are inserted/committed within a
# single platform's batch. youtube_videos MUST be fully inserted+committed
# before youtube_comments, because youtube_comments.video_id has a
# FK -> youtube_videos.video_id. Lower number = inserted first. Any table
# not listed here defaults to priority 0 (order among those doesn't matter,
# since only one non-youtube table is ever produced per platform anyway).
TABLE_INSERT_PRIORITY: Dict[str, int] = {
    "youtube_videos":   0,
    "youtube_comments": 10,
}

# OPTIONAL — run these once against your DB if you want real upsert/dedup
# behavior on the tables that currently have no unique key besides the
# serial `id` column. Not required for this script to work; without them
# those tables just get plain inserts (duplicates possible on re-run).
OPTIONAL_UNIQUE_CONSTRAINT_MIGRATIONS = """
ALTER TABLE instagram_posts ADD CONSTRAINT instagram_posts_post_url_key UNIQUE (post_url);
ALTER TABLE snapchat_posts  ADD CONSTRAINT snapchat_posts_spotlight_url_key UNIQUE (spotlight_url);
ALTER TABLE telegram_posts  ADD CONSTRAINT telegram_posts_channel_message_key UNIQUE (channel_id, message_id);
ALTER TABLE reddit_posts    ADD CONSTRAINT reddit_posts_url_key UNIQUE (url);
ALTER TABLE whatsapp_posts  ADD CONSTRAINT whatsapp_posts_message_id_key UNIQUE (message_id);
"""


def get_target_table(platform: str, normalized: Dict) -> Optional[str]:
    if platform == "youtube":
        return "youtube_comments" if normalized.get("content_type") in ("comment", "reply") else "youtube_videos"
    return TABLE_MAP.get(platform)


# ─────────────────────────────────────────────────────────────────────────────

IST_OFFSET   = timedelta(hours=5, minutes=30)
_HTML_TAG    = re.compile(r"<[^>]+>")
_HTML_ENTITY = re.compile(r"&#(\d+);|&amp;|&lt;|&gt;|&quot;|&#39;")
_REEL_RE     = re.compile(r"/reel/", re.IGNORECASE)
_SUBREDDIT   = re.compile(r"/r/([^/]+)/")
_FB_PFBID    = re.compile(r"/posts/(pfbid[^/?#]+)")
_FB_STORY    = re.compile(r"[?&]story_fbid=(\d+)")
_FB_REEL_ID  = re.compile(r"/reel/(\d+)")
_REDDIT_ID   = re.compile(r"/comments/([a-z0-9]+)/")
_REDDIT_FULLNAME_RE  = re.compile(r"(t[1-6]_[A-Za-z0-9]+)")
_REDDIT_RSS_FOOTER_RE = re.compile(
    r"\s*submitted by\s*/?u/\S+\s*to\s*r/\S+.*$", re.IGNORECASE | re.DOTALL
)
_REDDIT_IMG_RE = re.compile(r'src="([^"]+)"')
_SNAP_SPOTLIGHT_ID = re.compile(r"/spotlight/([A-Za-z0-9_-]+)")
_SNAP_CREATOR_USERNAME = re.compile(r"@([A-Za-z0-9_.\-]+)")
_HASHTAG_RE  = re.compile(r"#(\w+)")
_URL_RE      = re.compile(r"https?://[^\s\"'<>]+")
_LINKEDIN_ACTIVITY_URN_RE = re.compile(r"urn:li:activity:\d+")
_LINKEDIN_ACTIVITY_ID_RE  = re.compile(r"activity-(\d+)")


# ─── schema loading / validation ──────────────────────────────────────────────

def load_schema(schema_path: str = SCHEMA_PATH) -> Optional[Dict]:
    path = Path(schema_path)
    if not path.exists():
        print(f"[WARN] Schema file not found at {schema_path} — "
              f"proceeding without schema validation.")
        return None
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
        print(f"[INIT] Loaded schema '{schema.get('$id', schema_path)}' "
              f"version {schema.get('version', '?')}.")
        return schema
    except Exception as exc:
        print(f"[WARN] Could not parse schema at {schema_path}: {exc} — "
              f"proceeding without schema validation.")
        return None


def validate_against_schema(normalized: Dict, schema: Optional[Dict], platform: str, idx: int) -> List[str]:
    """
    Informational only — these warnings never block an insert. Note that
    the unified schema's `required` list (e.g. "text") is global across
    all platforms, so media-only messages on platforms like Telegram will
    legitimately trip a "missing required field 'text'" warning even
    though nothing is actually wrong. Safe to ignore, or narrow the
    schema's required list per-platform if the noise bothers you.

    On YouTube specifically, `created_at_utc` will legitimately be missing
    for very recently-posted comments where the scraper only resolved a
    relative time string (e.g. "5 seconds ago") and hasn't back-filled
    `published_date_est` yet — also safe to ignore.
    """
    if not schema:
        return []

    warnings: List[str] = []
    required = schema.get("required", [])
    for field in required:
        val = normalized.get(field)
        if val is None or (isinstance(val, str) and val.strip() == ""):
            warnings.append(f"{platform}#{idx}: missing required field '{field}'")

    platform_enum = schema.get("properties", {}).get("platform", {}).get("enum")
    if platform_enum and normalized.get("platform") not in platform_enum:
        warnings.append(f"{platform}#{idx}: platform '{normalized.get('platform')}' not in schema enum")

    return warnings


# ─── helpers ─────────────────────────────────────────────────────────────────

def _strip_html(text: str) -> str:
    if not text:
        return ""
    def _ent(m):
        if m.group(1):
            try: return chr(int(m.group(1)))
            except: return ""
        return {"&amp;": "&", "&lt;": "<", "&gt;": ">",
                "&quot;": '"', "&#39;": "'"}.get(m.group(0), "")
    text = _HTML_TAG.sub(" ", text)
    text = _HTML_ENTITY.sub(_ent, text)
    return re.sub(r"\s+", " ", text).strip()


def _get(record: Dict[str, Any], dotted: Optional[str]) -> Any:
    if not dotted:
        return None
    cur: Any = record
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _parse_dt(value: Any, fmt: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        if fmt in ("iso8601", None):
            s = str(value).replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
        else:
            dt = datetime.strptime(str(value), fmt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def _parse_reddit_dt(value: Any) -> Optional[str]:
    if not value:
        return None
    iso = _parse_dt(value, "iso8601")
    if iso:
        return iso
    try:
        dt = parsedate_to_datetime(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def _to_ist(utc_iso: Optional[str]) -> Optional[str]:
    if not utc_iso:
        return None
    try:
        dt = datetime.fromisoformat(utc_iso)
        return (dt + IST_OFFSET).isoformat()
    except Exception:
        return None


def _safe_int(value: Any) -> Optional[int]:
    """
    >>> CHANGED (new helper): numeric YouTube video counters
    (video_view_count, video_like_count, video_comment_count_est) come
    through as plain ints in the sample data but the scraper doesn't
    guarantee that (could be None, "", or a string) — coerce safely
    instead of letting a stray value blow up the whole batch insert.
    """
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce(value: Any, rule: Dict[str, Any]) -> Any:
    t       = rule.get("type", "string")
    default = rule.get("default")
    if t == "string":
        return str(value) if value is not None else (default or "")
    if t == "html_strip":
        return _strip_html(str(value)) if value is not None else (default or "")
    if t == "int":
        try: return int(value)
        except: return default
    if t == "float":
        try: return float(value)
        except: return default
    if t == "bool":
        if isinstance(value, bool): return value
        return str(value).lower() in ("true", "1", "yes") if value is not None else default
    if t == "list":
        if value is None: return default if default is not None else []
        return value if isinstance(value, list) else [value]
    if t == "list_from_scalar":
        return [value] if value else []
    if t == "list_from_delimited_string":
        if not value: return []
        if isinstance(value, list): return value
        delim = rule.get("delimiter", ",")
        sc    = rule.get("strip_chars", "")
        parts = str(value).split() if delim == "whitespace" else str(value).split(delim)
        result = []
        for p in parts:
            p = p.strip().lstrip(sc) if sc else p.strip()
            if p: result.append(p)
        return result
    if t == "datetime":
        return _parse_dt(value, rule.get("format"))
    return value if value is not None else default


def _make_hash(record: Dict, fields: List[str], platform: str) -> str:
    parts = [platform] + [str(_get(record, f) or "") for f in fields]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


# ─── platform-specific helpers ───────────────────────────────────────────────

def _facebook_post_id(record: Dict) -> str:
    native_id = record.get("postId")
    if native_id:
        return str(native_id)
    url = record.get("url") or record.get("post_url") or ""
    m = _FB_PFBID.search(url) or _FB_STORY.search(url) or _FB_REEL_ID.search(url)
    return m.group(1) if m else _make_hash(
        record, ["url", "posted_time", "author.name"], "facebook")


def _facebook_content_type(record: Dict) -> str:
    url = record.get("url") or record.get("post_url") or ""
    return "reel" if _REEL_RE.search(url) else "post"


def _facebook_hashtags(text: str) -> List[str]:
    return _HASHTAG_RE.findall(text or "")


def _facebook_external_links(text: str) -> Optional[List[str]]:
    urls = _URL_RE.findall(text or "")
    return urls or None


def _facebook_media(record: Dict) -> tuple:
    attachments = record.get("attachments")
    if not isinstance(attachments, list) or not attachments:
        return None, None
    media_url = None
    for att in attachments:
        if isinstance(att, dict) and att.get("type") == "photo" and att.get("url"):
            media_url = att["url"]
            break
    if media_url is None:
        first = attachments[0]
        media_url = first.get("url") if isinstance(first, dict) else None
    return media_url, attachments


# ── reddit ─────────────────────────────────────────────────────────────────

def _reddit_url(record: Dict) -> str:
    return str(record.get("url") or record.get("link") or "")


def _reddit_is_domain(url: str) -> bool:
    try:
        return "reddit.com" in urlparse(url).netloc.lower()
    except Exception:
        return "reddit.com" in url.lower()


def _reddit_post_id(record: Dict, url: str) -> str:
    raw_id = record.get("id")
    if raw_id:
        m = _REDDIT_FULLNAME_RE.search(str(raw_id))
        if m:
            return m.group(1)
        return str(raw_id)
    m = _REDDIT_ID.search(url)
    if m:
        return m.group(1)
    return _make_hash(record, ["url", "link", "title", "published"], "reddit")


def _reddit_content_type(url: str, is_reddit_domain: bool) -> str:
    if is_reddit_domain and "/comments/" in url:
        return "post"
    if is_reddit_domain:
        return "subreddit"
    return "external_link"


def _reddit_channel(url: str) -> Optional[str]:
    m = _SUBREDDIT.search(url)
    return m.group(1) if m else None


def _reddit_author_name(record: Dict) -> Optional[str]:
    author = record.get("author")
    if not author:
        return None
    author = str(author).strip()
    if author.startswith("/u/"):
        author = author[3:]
    elif author.startswith("u/"):
        author = author[2:]
    return author or None


def _reddit_text(record: Dict) -> str:
    body = record.get("body")
    if not body:
        return ""
    stripped = _strip_html(str(body))
    stripped = _REDDIT_RSS_FOOTER_RE.sub("", stripped).strip()
    return stripped


def _reddit_media_url(record: Dict) -> Optional[str]:
    body = record.get("body")
    if not body:
        return None
    m = _REDDIT_IMG_RE.search(str(body))
    return m.group(1) if m else None


def _instagram_post_id(record: Dict) -> str:
    shortcode = record.get("shortcode")
    if shortcode:
        return str(shortcode)
    url = record.get("post_url") or ""
    if "/p/" in url:
        derived = url.rstrip("/").split("/")[-1]
        if derived:
            return derived
    return _make_hash(record, ["post_url", "created_time", "username"], "instagram")


def _instagram_hashtags(record: Dict) -> List[str]:
    posthashtags = record.get("posthashtags") or ""
    return _HASHTAG_RE.findall(posthashtags) if posthashtags else []


def _linkedin_post_id(record: Dict) -> str:
    """
    linkedin_pipeline_v5.py no longer persists a separate "activity_urn"
    field in linkedin_results_*.jsonl -- it's only ever computed
    in-memory (via extract_activity_urn(url)) for run-time dedup, not
    written to the record. Re-derive it here from post_url using the
    same two regexes the scraper itself uses, so post_id stays stable
    and identical to what the scraper would have called it.
    """
    url = record.get("post_url", "") or ""
    decoded = unquote(url)

    m = _LINKEDIN_ACTIVITY_URN_RE.search(decoded)
    if m:
        return m.group(0)

    m = _LINKEDIN_ACTIVITY_ID_RE.search(decoded)
    if m:
        return f"urn:li:activity:{m.group(1)}"

    slug = url.rstrip("/").split("/")[-1]
    return f"derived-from-url:{slug}" if slug else _make_hash(
        record, ["post_url", "posted_at", "author_page"], "linkedin")


def _li_as_text(value) -> str:
    """linkedin_results_*.jsonl now stores hashtags / external_links as JSON
    lists (older files used one string). Accept both so the regexes below
    keep working - passing a list straight to re.findall() raised
    "expected string or bytes-like object, got 'list'" on ~1,900 records."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return " ".join(str(v) for v in value if v is not None)
    return str(value)


def _linkedin_hashtags(record: Dict) -> List[str]:
    return _HASHTAG_RE.findall(_li_as_text(record.get("hashtags")))


def _linkedin_external_links(record: Dict) -> Optional[List[str]]:
    urls = _URL_RE.findall(_li_as_text(record.get("external_links")))
    return urls or None


def _snapchat_post_id(record: Dict) -> str:
    """
    >>> UPDATED to match the real snapchat_posts.json shape: the raw
    scrape has NO "spotlight_id"/"id"/"post_url"/"video_url" field at
    all — the only unique identifier is embedded in "spotlight_url"
    (e.g. ".../spotlight/W7_EDlXWTBiXAEEniNoMPwAAY...AAAAAQ"). Legacy
    field names are still checked first in case an older/other export
    shape ever supplies them, but the primary path for real data is
    extracting the id out of spotlight_url via _SNAP_SPOTLIGHT_ID.
    """
    sid = record.get("spotlight_id") or record.get("id")
    if sid:
        return str(sid)
    url = record.get("spotlight_url") or record.get("post_url") or record.get("video_url") or ""
    m = _SNAP_SPOTLIGHT_ID.search(url)
    return m.group(1) if m else _make_hash(
        record, ["spotlight_url", "posted_at", "creator"], "snapchat")


def _snapchat_username(record: Dict) -> Optional[str]:
    """
    The real scrape has no "creator_username"/"creator_display_name"
    fields — the creator is only given as a full profile URL, e.g.
    "https://www.snapchat.com/@olivernordin1". Pull the @handle out of
    that URL; fall back to legacy field names if ever present.
    """
    creator = record.get("creator") or ""
    m = _SNAP_CREATOR_USERNAME.search(str(creator))
    if m:
        return m.group(1)
    legacy = record.get("creator_username") or record.get("creator_display_name")
    return str(legacy) if legacy else None


def _snapchat_hashtags(record: Dict) -> List[str]:
    """
    Real data's "hashtags" field is a plain (often empty) STRING, not a
    list — e.g. "hashtags": "". Parse it defensively: accept a list as-is
    (in case some other export shape supplies one), otherwise pull
    #tags out of the string with _HASHTAG_RE, falling back to a plain
    comma-split for a delimited-but-hashless string.
    """
    raw = record.get("hashtags")
    if isinstance(raw, list):
        return [str(h) for h in raw if h]
    if isinstance(raw, str) and raw.strip():
        tags = _HASHTAG_RE.findall(raw)
        if tags:
            return tags
        return [p.strip() for p in raw.split(",") if p.strip()]
    return []


def _snapchat_top_comments_text(top_comments: Any) -> Optional[str]:
    """
    Builds a flat, searchable string out of the "top_comments" list
    (each item: {author, text, published_at, likes, reply_count,
    reply_id}) since the raw scrape has no ready-made
    "top_comments_text" field of its own.
    """
    if not isinstance(top_comments, list):
        return None
    texts = [c.get("text") for c in top_comments if isinstance(c, dict) and c.get("text")]
    return " | ".join(texts) if texts else None


# ─────────────────────────────────────────────────────────────────────────────
# TELEGRAM HELPERS
# CHANGED (v8): _telegram_media() updated to support both the old nested
# media key format and the new telegram_pipeline.py flat format.
# No other platform helper was modified.
# ─────────────────────────────────────────────────────────────────────────────

def _telegram_media(record: Dict) -> Dict[str, Optional[str]]:
    """
    Build the normalised media dict for a Telegram record, supporting both
    the old and new scraper output shapes:

    OLD format (main.py inline Telethon scraper):
        media = {
            "image_post_url":    "https://t.me/..." | null,
            "video_post_url":    "https://t.me/..." | null,
            "audio_post_url":    "https://t.me/..." | null,
            "document_post_url": "https://t.me/..." | null,
        }

    NEW format (telegram_pipeline.py):
        media      = {"type": "photo"|"document", "url": "https://t.me/..."} | {}
        media_link = "https://t.me/..." | null   (flat field on the record)

    Strategy: try the old nested keys first (backward compat). If all four
    are absent, fall back to the new flat media_link field, using media.type
    to route it into the correct slot. This means old-format files already
    in output/telegram/ continue to ingest correctly alongside new ones.
    """
    tg_media = record.get("media") or {}

    image_url    = tg_media.get("image_post_url")
    video_url    = tg_media.get("video_post_url")
    audio_url    = tg_media.get("audio_post_url")
    document_url = tg_media.get("document_post_url")

    # >>> CHANGED (v8, TELEGRAM ONLY): new telegram_pipeline.py writes
    # media = {"type": "photo"|"document", "url": "..."} or {} and
    # a separate flat field media_link on the record. The old nested
    # _post_url keys are absent, so all four variables above are None.
    # Fall back to the flat media_link field and route by media.type.
    if not any([image_url, video_url, audio_url, document_url]):
        media_type = tg_media.get("type")
        flat_link  = record.get("media_link") or tg_media.get("url")
        if flat_link:
            if media_type == "photo":
                image_url = flat_link
            elif media_type in ("video", "animation", "video_note"):
                video_url = flat_link
            elif media_type in ("audio", "voice"):
                audio_url = flat_link
            else:
                # "document" or any unrecognised type goes to document_url
                document_url = flat_link

    return {
        "image_url":    image_url,
        "video_url":    video_url,
        "audio_url":    audio_url,
        "document_url": document_url,
    }


def _telegram_hashtags(text: str) -> List[str]:
    return _HASHTAG_RE.findall(text or "")


# ── whatsapp ───────────────────────────────────────────────────────────────
# WhatsApp scraper output shape (see whatsapp_posts.json): message_id,
# platform, channel, scraped_at ("YYYY-MM-DD HH:MM:SS.ffffff"), timestamp
# (native message time, often null), message_datetime (legacy/unused,
# usually the literal string "None"), language, content_language_confidence,
# text, caption (usually a near-duplicate of text), external_links (list),
# media ({image_url, video_url, audio_url, document_url} — note: unlike
# Telegram's media block these keys have NO "_post" infix).

def _whatsapp_media(record: Dict) -> Dict[str, Optional[str]]:
    wa_media = record.get("media") or {}
    return {
        "image_url":    wa_media.get("image_url"),
        "video_url":    wa_media.get("video_url"),
        "audio_url":    wa_media.get("audio_url"),
        "document_url": wa_media.get("document_url"),
    }


def _whatsapp_hashtags(text: str) -> List[str]:
    return _HASHTAG_RE.findall(text or "")


# ── twitter ────────────────────────────────────────────────────────────────
# twitter/src/main.py (the EnsembleData-based collector) writes records that
# already match twitter_posts' columns almost 1:1 (see mapping/twitter.json),
# so unlike the retired old-scraper shape this used to parse, there's very
# little to derive here — just the 0/1/null -> bool coercion these fields
# pick up round-tripping through twitter/src's local SQLite database (which
# has no native boolean type).

def _twitter_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    return bool(value)


# ─── main normalizer ──────────────────────────────────────────────────────────

def normalize(record: Dict, mapping: Dict) -> Dict:
    platform = mapping["platform"]
    fmap     = mapping["field_map"]

    def coerce(field: str) -> Any:
        rule   = fmap.get(field, {})
        source = rule.get("source")
        if source == "__whole_record": return record
        if source is None:            return rule.get("default")
        return _coerce(_get(record, source), rule)

    if platform == "facebook":
        post_id          = _facebook_post_id(record)
        content_type     = _facebook_content_type(record)
        author_id        = str(_get(record, "author.id") or "") or None
        platform_channel = None

    elif platform == "facebook_profile":
        # facebook_profile_posts is a near-verbatim passthrough table (see
        # _fbprofile_row below, which reads straight from the raw record
        # rather than this normalized dict) — the only thing actually
        # needed out of normalize() for this platform is a stable post_id
        # for dedupe_key_fn. Without this branch, the generic `else` below
        # would fall back to record.get("id") (doesn't exist in this raw
        # shape — the field is "post_id"), collapsing every row in a batch
        # to the same empty-string dedupe key.
        post_id          = str(record.get("post_id") or "")
        content_type     = "post"
        author_id        = str(_get(record, "author.id") or "") or None
        platform_channel = None

    elif platform == "instagram":
        post_id          = _instagram_post_id(record)
        content_type     = "post"
        author_id        = str(record.get("username") or "") or None
        platform_channel = None

    elif platform == "reddit":
        reddit_url        = _reddit_url(record)
        reddit_is_domain  = _reddit_is_domain(reddit_url)
        post_id          = _reddit_post_id(record, reddit_url)
        content_type     = _reddit_content_type(reddit_url, reddit_is_domain)
        author_id        = None
        platform_channel = _reddit_channel(reddit_url)

    elif platform == "linkedin":
        post_id          = _linkedin_post_id(record)
        content_type     = record.get("content_type") or "post"
        author_id        = None
        platform_channel = None

    elif platform == "youtube":
        post_id          = str(record.get("comment_id") or "")
        content_type     = "reply" if record.get("is_reply") else "comment"
        author_id        = str(record.get("author_channel_id") or "") or None
        platform_channel = str(record.get("channel_name") or "") or None

    elif platform == "pinterest":
        post_id          = str(record.get("pin_id") or "")
        content_type     = "pin"
        author_id        = None
        platform_channel = None

    elif platform == "snapchat":
        post_id          = _snapchat_post_id(record)
        content_type     = "spotlight"
        # Real scrape has no numeric/stable "creator_id" — only a
        # profile URL under "creator". Don't fabricate an id; the
        # username is captured separately as author_name below.
        author_id        = None
        platform_channel = None

    elif platform == "telegram":
        post_id          = str(record.get("message_id") or "")
        content_type     = "message"
        author_id        = str(record.get("channel") or "") or None
        platform_channel = str(record.get("channel") or "") or None

    elif platform == "whatsapp":
        post_id          = str(record.get("message_id") or "")
        content_type     = "message"
        author_id        = None
        platform_channel = str(record.get("channel") or "") or None

    elif platform == "twitter":
        post_id          = str(record.get("tweet_id") or "")
        content_type     = str(record.get("content_type") or "") or "tweet"
        author_id        = str(record.get("author_id") or "") or None
        platform_channel = None

    elif platform == "twitter_profile":
        # twitter_profiles is a near-verbatim passthrough table (see
        # _twprofile_row below, which reads straight from the raw record
        # rather than this normalized dict) — the only thing actually
        # needed out of normalize() for this platform is a stable post_id
        # (here: username) for dedupe_key_fn, same reasoning as
        # facebook_profile above.
        post_id          = str(record.get("username") or "")
        content_type     = "profile"
        author_id        = None
        platform_channel = None

    elif platform == "mastodon":
        # mastodon_posts is a near-verbatim passthrough table (see
        # _mastodon_row below, which reads straight from the raw record
        # rather than this normalized dict) — the only thing actually
        # needed out of normalize() for this platform is a stable post_id
        # for dedupe_key_fn, same reasoning as facebook_profile above.
        post_id          = str(record.get("id") or "")
        content_type     = "post"
        author_id        = str(_get(record, "account.id") or "") or None
        platform_channel = None

    elif platform == "truth_social":
        # truthsocial_posts is a near-verbatim passthrough table (see
        # _truthsocial_row below, which reads straight from the raw record
        # rather than this normalized dict) — the only thing actually
        # needed out of normalize() for this platform is a stable post_id
        # for dedupe_key_fn, same reasoning as mastodon above. The raw
        # record is common.make_post_record()-shaped, so the natural key
        # is "post_id" (not "id").
        post_id          = str(record.get("post_id") or "")
        content_type     = "post"
        author_id        = str(record.get("author_id") or "") or None
        platform_channel = None

    elif platform == "tiktok":
        # tiktok_posts is a near-verbatim passthrough table (see
        # _tiktok_row below, which reads straight from the raw record
        # rather than this normalized dict) — the only thing actually
        # needed out of normalize() for this platform is a stable post_id
        # for dedupe_key_fn, same reasoning as mastodon/truth_social above.
        post_id          = str(record.get("post_id") or "")
        content_type     = "post"
        author_id        = str(record.get("author_uid") or "") or None
        platform_channel = None

    elif platform == "baidu_video":
        # baidu_video_posts is a passthrough table (see _baidu_video_row
        # below, which reads straight from the raw record) — the only thing
        # needed out of normalize() is a stable post_id for dedupe_key_fn.
        # The table's natural key is video_url (the record's "url").
        post_id          = _bv_first(record, "url", "videoUrl", "link") or ""
        content_type     = "video"
        author_id        = None
        platform_channel = None

    elif platform == "baidu_image":
        # baidu_images is a passthrough table (see _baidu_image_row below,
        # which reads straight from the raw record) — the only thing needed
        # out of normalize() is a stable post_id for dedupe_key_fn. The same
        # image can legitimately be stored again once the 24h dedup window has
        # passed (a fresh sighting), so the key is the sighting: run_id + the
        # sha1 of the image url.
        post_id          = f"{record.get('run_id') or ''}:{record.get('image_hash') or ''}"
        content_type     = "image"
        author_id        = None
        platform_channel = str(record.get("source_site") or "") or None

    elif platform == "baidu_tieba":
        # baidu_tieba_posts is a passthrough table (see _baidu_tieba_row below,
        # which reads straight from the raw record) — the only thing needed out of
        # normalize() is a stable post_id for dedupe_key_fn. The table's natural key
        # is post_url (UNIQUE), i.e. the record's "url" (https://tieba.baidu.com/p/<tid>).
        post_id          = str(record.get("url") or "")
        content_type     = "post"
        author_id        = str(record.get("author_id") or "") or None
        platform_channel = str(record.get("forum") or "") or None

    elif platform == "x_crawler":
        # x_posts is a passthrough table (see _x_crawler_row below, which reads straight
        # from the raw record = x-crawler/processing/normalizer.py's normalize_tweet()
        # output) — the only thing needed out of normalize() is a stable post_id for
        # dedupe_key_fn. The table's PRIMARY KEY is tweet_id, i.e. the record's "id".
        post_id          = str(record.get("id") or "")
        content_type     = _x_crawler_reply_info(record)[3]
        author_id        = str(record.get("author_id") or "") or None
        platform_channel = str(record.get("author_username") or "") or None

    elif platform == "weibo":
        # weibo_posts is a passthrough table (see _weibo_row below, which reads straight
        # from the raw record = one line of Weibo/output/output.jsonl) — the only thing
        # needed out of normalize() is a stable post_id for dedupe_key_fn. The table's
        # natural key is weibo_id, i.e. the record's "weiboId" (identical to "id").
        post_id          = _weibo_id(record) or ""
        content_type     = "repost" if (record.get("retweetId") or record.get("retweet_id")) else "post"
        author_id        = str(record.get("userId") or record.get("user_id") or "") or None
        platform_channel = None

    elif platform == "rocketchat":
        # rocketchat_messages is a passthrough table (see _rocketchat_row below, which reads
        # straight from the raw record = one message of rocket_chat_research_data.json plus
        # channel_name / workspace_url / collected_at) — the only thing needed out of
        # normalize() is a stable post_id for dedupe_key_fn. The table's natural key is
        # message_id (UNIQUE), Rocket.Chat's own message _id.
        post_id          = str(record.get("message_id") or "")
        content_type     = str(record.get("message_type") or "") or "post"
        author_id        = str((record.get("person") or {}).get("user_id") or "") or None
        platform_channel = str(record.get("channel_name") or "") or None

    elif platform == "kashmirfight":
        # kashmirfight_posts is a passthrough table (see _kashmirfight_row below, which reads
        # straight from the raw record = one message of kashmirfight/all_data.json) — the only
        # thing needed out of normalize() is a stable post_id for dedupe_key_fn. The table's
        # natural key is dedupe_key (UNIQUE), the collector's own "h:<sha256>" of username +
        # timestamp + content + filename; the record's numeric "id" is just its position in the
        # file and must NOT be used (the generic fallback below would).
        post_id          = str(record.get("dedupe_key") or "")
        content_type     = str(record.get("message_type") or "") or "post"
        author_id        = str(record.get("username") or "") or None
        platform_channel = str(record.get("room_name") or "") or None

    elif platform == "chirpwire":
        # chirpwire_posts is a passthrough table (see _chirpwire_row below, which reads
        # straight from the raw record = one line of ChirpWire/output/output.jsonl) — the
        # only thing needed out of normalize() is a stable post_id for dedupe_key_fn. The
        # table's natural key is post_id (UNIQUE), ChirpWire's own numeric thread id.
        post_id          = str(record.get("post_id") or "")
        content_type     = "post"
        author_id        = str(record.get("author_handle") or "") or None
        platform_channel = None

    elif platform == "discord":
        # discord_posts is a passthrough table (see _discord_row below, which reads straight from
        # the raw record = one record of a discord_scraper run_*.json) — the only thing needed out
        # of normalize() is a stable post_id for dedupe_key_fn: Discord's own message snowflake
        # (unique across servers; discord_posts.message_id is UNIQUE).
        post_id          = str(record.get("message_id") or "")
        content_type     = str(record.get("kind") or "") or "post"
        author_id        = str(record.get("author") or "") or None
        platform_channel = str(record.get("channel_name") or "") or None

    elif platform == "wechat":
        post_id          = _wechat_article_key(record) or ""
        content_type     = "article"
        author_id        = str(record.get("accountId") or record.get("accountWeChatId") or "") or None
        platform_channel = str(record.get("accountName") or "") or None

    else:
        post_id          = str(record.get("id") or "")
        content_type     = "post"
        author_id        = None
        platform_channel = None

    if platform == "facebook":
        created_at_utc = _parse_dt(record.get("posted_time"),   "%Y-%m-%d %H:%M:%S")
        scraped_at     = _parse_dt(record.get("collected_time"), "%Y-%m-%d %H:%M:%S")
    elif platform == "instagram":
        created_at_utc = _parse_dt(record.get("created_time"),   "iso8601")
        scraped_at     = _parse_dt(record.get("collected_time"), "iso8601")
    elif platform == "reddit":
        created_at_utc = _parse_reddit_dt(record.get("published"))
        scraped_at     = _parse_dt(record.get("collected_at") or record.get("scrapedAt"), "iso8601")
    elif platform == "linkedin":
        created_at_utc = _parse_dt(record.get("posted_at"),  "%Y-%m-%d")
        scraped_at     = _parse_dt(record.get("scraped_at"), "iso8601")
    elif platform == "youtube":
        created_at_utc = _parse_dt(record.get("published_date_est"), "iso8601")
        scraped_at     = _parse_dt(record.get("extraction_time"),    "iso8601")
    elif platform == "pinterest":
        # >>> FIXED: real scraper output (pinterest_daily_scraper_v2.py)
        # has no "published_date" field at all -- the actual field is
        # "posted_at" (a str(datetime) value, e.g.
        # "2026-08-08 14:33:47.775588+00:00", or None when Pinterest's
        # page didn't expose a parseable date). The old key name meant
        # created_at_utc was silently None on every single pinterest row
        # ever ingested, regardless of what the scraper actually captured.
        created_at_utc = _parse_dt(record.get("posted_at"),  "iso8601")
        scraped_at     = _parse_dt(record.get("scraped_at"), "iso8601")
    elif platform == "snapchat":
        # >>> UPDATED to match the real snapchat_posts.json fields:
        # there is no "created_time" (only "posted_at", a date-only
        # string like "2026-05-09") and no "scraped_at" (only
        # "scraped_at_utc"); fall back to the legacy names in case an
        # older/other export shape ever supplies them instead.
        created_at_utc = (_parse_dt(record.get("posted_at"), "%Y-%m-%d")
                           or _parse_dt(record.get("created_time"), "iso8601"))
        scraped_at     = (_parse_dt(record.get("scraped_at_utc"), "iso8601")
                           or _parse_dt(record.get("scraped_at"), "iso8601"))
    elif platform == "telegram":
        created_at_utc = _parse_dt(record.get("created_at_utc"), "iso8601")
        scraped_at     = _parse_dt(record.get("scraped_at"),     "iso8601")
    elif platform == "whatsapp":
        # native message "timestamp" is frequently null in the raw scrape;
        # falls back to None (rather than mis-mapping scraped_at as the
        # post time) when that happens — same "don't guess" approach used
        # for youtube_videos elsewhere in this file.
        created_at_utc = _parse_dt(record.get("timestamp"), "iso8601")
        scraped_at     = _parse_dt(record.get("scraped_at"), "iso8601")
    elif platform == "twitter":
        created_at_utc = _parse_dt(record.get("created_at"), "%a %b %d %H:%M:%S %z %Y")
        # No true per-tweet scrape timestamp in this shape (unlike the old
        # retired scraper's _meta.scraped_at) — inserted_at (when this row
        # first landed in twitter/data/tweets.db) is the closest available
        # proxy for "when we captured this".
        scraped_at     = _parse_dt(record.get("inserted_at"), "%Y-%m-%d %H:%M:%S")
    elif platform == "truth_social":
        # common.make_post_record(): created_at is the post's real time
        # (ISO-8601, or RFC-822 on RSS-sourced records — try both);
        # collected_at is when collector.py captured it.
        created_at_utc = (_parse_dt(record.get("created_at"), "iso8601")
                           or _parse_reddit_dt(record.get("created_at")))
        scraped_at     = _parse_dt(record.get("collected_at"), "iso8601")
    elif platform == "tiktok":
        # src/flatten.py: create_time_local/collected_at are both naive
        # LOCAL-time strings ("%Y-%m-%d %H:%M:%S"), not UTC — same
        # already-established convention as facebook's posted_time/
        # collected_time above; stored as-is like every other platform here.
        created_at_utc = _parse_dt(record.get("create_time_local"), "%Y-%m-%d %H:%M:%S")
        scraped_at     = _parse_dt(record.get("collected_at"),      "%Y-%m-%d %H:%M:%S")
    elif platform == "baidu_video":
        # posted_time / collected_time are naive UTC "%Y-%m-%d %H:%M:%S"
        # strings written by BaiduVideo/src/baidu_video_data.py.
        created_at_utc = _parse_dt(record.get("posted_time"),    "%Y-%m-%d %H:%M:%S")
        scraped_at     = _parse_dt(record.get("collected_time"), "%Y-%m-%d %H:%M:%S")
    elif platform == "baidu_image":
        # BaiduImage/run.py writes both as ISO 8601 UTC ("...+00:00");
        # posted_time is the page's own date (bdImgnewsDate) and is empty on
        # practically every image, while the unified schema requires
        # created_at_utc -- so the normalized dict falls back to the collection
        # time (warning noise only: _baidu_image_row() reads the RAW posted_time,
        # so baidu_images.posted_time stays NULL rather than being made up).
        scraped_at     = _parse_dt(record.get("collected_time"), "iso8601")
        created_at_utc = _parse_dt(record.get("posted_time"),    "iso8601") or scraped_at
    elif platform == "baidu_tieba":
        # posted_time / collected_time are naive "%Y-%m-%d %H:%M:%S" strings in the
        # scraper host's LOCAL time (BaiduTieba/src/baidu_tieba_data.py _fmt()), not
        # UTC — same already-established convention as facebook/tiktok above; the
        # row builder stores them as-is, exactly like the scraper's own upsert.
        created_at_utc = _parse_dt(record.get("posted_time"),    "%Y-%m-%d %H:%M:%S")
        scraped_at     = _parse_dt(record.get("collected_time"), "%Y-%m-%d %H:%M:%S")
    elif platform == "x_crawler":
        # normalize_tweet() writes created_at (the tweet's own time) and scraped_at as
        # ISO 8601 with an explicit UTC offset.
        created_at_utc = _parse_dt(record.get("created_at"), "iso8601")
        scraped_at     = _parse_dt(record.get("scraped_at"), "iso8601")
    elif platform == "rocketchat":
        # timestamp is the message's "ts" (ISO 8601 UTC with a trailing Z); collected_at is
        # ISO 8601 with an explicit UTC offset.
        created_at_utc = _parse_dt(record.get("timestamp"),    "iso8601")
        scraped_at     = _parse_dt(record.get("collected_at"), "iso8601") or created_at_utc
    elif platform == "kashmirfight":
        # timestamp is Element's date separator + HH:MM as a naive local-time ISO string
        # ("2026-09-24T21:04:00"), or date only ("2026-09-24") when Element showed no time —
        # the collector's PC local time, not UTC; the row builder stores it as-is.
        created_at_utc = (_parse_dt(record.get("timestamp"), "%Y-%m-%dT%H:%M:%S")
                          or _parse_dt(record.get("timestamp"), "%Y-%m-%d"))
        # the collector records no scrape time (kashmirfight_posts.collected_at is the DB's
        # load time), so the normalized dict falls back to the message time.
        scraped_at     = created_at_utc
    elif platform == "chirpwire":
        # estimated_time_utc is the post's time ANCHORED to fetch time from a relative string
        # ("3 hours ago"), so only approximate; ISO 8601 with an explicit UTC offset, as is
        # fetched_at. None when the relative string could not be parsed.
        created_at_utc = _parse_dt(record.get("estimated_time_utc"), "iso8601")
        scraped_at     = _parse_dt(record.get("fetched_at"),         "iso8601")
    elif platform == "discord":
        # timestamp = the message's real time, ISO 8601 with an explicit UTC offset; collected_at is
        # the time of the discord_scraper run that found it (stamped by main.py's merge), also UTC.
        created_at_utc = _parse_dt(record.get("timestamp"),    "iso8601")
        scraped_at     = _parse_dt(record.get("collected_at"), "iso8601")
    elif platform == "weibo":
        # postedAt/created_at is "YYYY-MM-DD HH:MM" in China Standard Time (no marker in
        # the string); _fetchedAt/processedAt is ISO 8601 UTC ("...Z").
        _wb_posted  = _weibo_posted_at(record)
        _wb_scraped = _weibo_scraped_at(record)
        created_at_utc = _wb_posted.astimezone(timezone.utc).isoformat() if _wb_posted else None
        scraped_at     = _wb_scraped.astimezone(timezone.utc).isoformat() if _wb_scraped else None
    else:
        created_at_utc = None
        scraped_at = None

    created_at_ist = _to_ist(created_at_utc)

    if platform == "telegram":
        native_ist_raw = record.get("created_at_ist")
        if native_ist_raw:
            try:
                dt_native = datetime.fromisoformat(str(native_ist_raw).replace("Z", "+00:00"))
                created_at_ist = dt_native.replace(tzinfo=timezone.utc).isoformat()
            except Exception:
                pass

    if platform == "reddit":
        text = _reddit_text(record)
    elif platform == "instagram":
        text = str(record.get("caption") or "")
    elif platform == "facebook":
        text = str(record.get("postText") or record.get("text") or "")
    elif platform == "linkedin":
        text = str(record.get("main_text") or "")
    elif platform == "youtube":
        text = str(record.get("comment_text") or "")
    elif platform == "pinterest":
        text = str(record.get("description") or "")
    elif platform == "snapchat":
        # Real scrape only has "caption" (e.g. "1.5K 个点赞数、7 条评论...
        # Going places | 聚光灯创作者：..."); "description" is kept as a
        # legacy fallback only.
        text = str(record.get("caption") or record.get("description") or "")
    elif platform == "telegram":
        text = str(record.get("text") or "")
    elif platform == "whatsapp":
        text = str(record.get("text") or record.get("caption") or "")
    elif platform == "twitter":
        text = str(record.get("tweet_text") or "")
    elif platform == "truth_social":
        text = str(record.get("text_plain") or "")
    elif platform == "tiktok":
        text = str(record.get("desc") or "")
    elif platform == "baidu_video":
        text = str(record.get("title") or "")
    elif platform == "baidu_image":
        text = str(record.get("source_page_title") or "")
    elif platform == "baidu_tieba":
        text = str(record.get("content") or record.get("title") or "")
    elif platform == "weibo":
        text = str(record.get("text") or "").strip()
    elif platform == "chirpwire":
        text = str(record.get("text") or "")
    elif platform == "discord":
        text = str(record.get("content") or "")
    elif platform == "rocketchat":
        # system messages ('user joined', ...) and image-only messages have no text: fall back
        # to the first attachment's file name, then the message type (normalized dict only — the
        # row builder reads text itself, so the table keeps an empty/NULL there).
        _rc_att = next((a for a in (record.get("attachments") or []) if isinstance(a, dict)), {})
        text = str(record.get("text") or _rc_att.get("file_name")
                   or record.get("message_type") or "message")
    elif platform == "kashmirfight":
        # image/video/document messages have no text: fall back to the file name (normalized dict
        # only — the row builder reads message_content itself, so the table keeps NULL there).
        text = str(record.get("message_content") or record.get("media_filename")
                   or record.get("message_type") or "")
    else:
        text = str(record.get("text") or "")

    author_profile_picture = None
    if platform == "facebook":
        author_name = str(_get(record, "author.name") or _get(record, "author.userName") or "") or None
        author_url  = str(_get(record, "author.profileUrl") or "") or None
        author_profile_picture = str(_get(record, "author.profilePicture") or "") or None
        is_author_verified = bool(record.get("is_verified", False))
    elif platform == "instagram":
        username = record.get("username")
        author_name = str(username or "") or None
        author_url  = f"https://www.instagram.com/{username}/" if username else None
        is_author_verified = bool(record.get("is_verified", False))
    elif platform == "reddit":
        author_name = _reddit_author_name(record)
        author_url  = f"https://www.reddit.com/user/{author_name}/" if author_name else None
        is_author_verified = None
    elif platform == "linkedin":
        author_name = str(record.get("author_page") or "") or None
        author_url  = None
        is_author_verified = None
    elif platform == "youtube":
        author_name = str(record.get("author_display_name") or "") or None
        author_url  = None
        is_author_verified = bool(record.get("is_verified", False))
    elif platform == "pinterest":
        author_name = str(record.get("creator_name") or record.get("creator_username") or "") or None
        author_url  = None
        is_author_verified = None
    elif platform == "snapchat":
        # Real scrape gives the creator only as a profile URL, e.g.
        # "https://www.snapchat.com/@olivernordin1" — no separate
        # username/display-name fields, and no "is_verified" flag at
        # all (previously defaulted to False, which is misleading —
        # None means "unknown" rather than "confirmed not verified").
        author_name = _snapchat_username(record)
        author_url  = str(record.get("creator") or "") or None
        is_author_verified = None
    elif platform == "telegram":
        author_name = str(record.get("channel") or "") or None
        author_url  = None
        is_author_verified = None
    elif platform == "whatsapp":
        author_name = str(record.get("channel") or "") or None
        author_url  = None
        is_author_verified = None
    elif platform == "twitter":
        author_name = str(record.get("author_name") or "") or None
        author_url  = str(record.get("author_url") or "") or None
        author_profile_picture = str(record.get("author_profile_picture") or "") or None
        is_author_verified = _twitter_bool(record.get("is_verified"))
    elif platform == "x_crawler":
        username = str(record.get("author_username") or "") or None
        author_name = str(record.get("author_name") or "") or username
        author_url  = f"https://x.com/{username}" if username else None
        author_profile_picture = str(record.get("author_profile_picture") or record.get("author_avatar") or "") or None
        is_author_verified = _twitter_bool(record.get("is_verified"))
    elif platform == "weibo":
        author_name = str(record.get("screenName") or record.get("userName") or record.get("screen_name") or "") or None
        author_url  = str(record.get("userPageUrl") or "") or None
        is_author_verified = None
    elif platform == "rocketchat":
        _rc_person = record.get("person") or {}
        author_name = str(_rc_person.get("username") or _rc_person.get("name") or "") or None
        author_url  = str(_rc_person.get("profile_chat_url") or "") or None
        is_author_verified = None
    elif platform == "kashmirfight":
        author_name = str(record.get("username") or "") or None
        author_url  = None
        is_author_verified = None
    elif platform == "chirpwire":
        author_name = str(record.get("author_name") or record.get("author_handle") or "") or None
        author_url  = _chirpwire_profile_url(record)
        is_author_verified = None
    elif platform == "discord":
        author_name = str(record.get("author") or "") or None
        author_url  = None
        is_author_verified = None
    else:
        author_name = author_url = None
        is_author_verified = None

    reactions = None
    if platform == "instagram":
        likes          = int(record.get("likes")    or 0)
        comments_count = int(record.get("comments") or 0)
        shares_count   = int(record.get("shares")   or 0)
        views_count    = None
    elif platform == "facebook":
        likes          = int(record.get("reactionsCount") or 0)
        comments_count = int(record.get("commentsCount")  or 0)
        shares_count   = int(record.get("sharesCount")    or 0)
        views_count    = None
        reactions      = record.get("reactions") if isinstance(record.get("reactions"), dict) else None
    elif platform == "reddit":
        likes = comments_count = shares_count = views_count = None
    elif platform == "linkedin":
        rc = record.get("reaction_count")
        cc = record.get("comment_count")
        likes          = int(rc) if rc not in (None, "") else None
        comments_count = int(cc) if cc not in (None, "") else None
        shares_count   = None
        views_count    = None
    elif platform == "youtube":
        likes          = int(record.get("like_count")            or 0)
        comments_count = int(record.get("video_comment_count_est") or 0)
        shares_count   = None
        views_count    = int(record.get("video_view_count")      or 0)
    elif platform == "pinterest":
        likes          = None
        comments_count = int(record.get("comment_count") or 0)
        shares_count   = None
        views_count    = None
    elif platform == "snapchat":
        # >>> UPDATED: the real scrape carries "likes", "comments",
        # "shares", and "view_count" directly as top-level ints (any
        # of which may legitimately be null, e.g. when a spotlight has
        # comments disabled) — previously likes/comments_count were
        # hardcoded to None and shares/views were read from
        # nonexistent "share_count"/"view_count"... field names that
        # don't match ("share_count" vs the real "shares").
        lk = record.get("likes")
        cm = record.get("comments")
        sh = record.get("shares")
        vc = record.get("view_count")
        likes          = int(lk) if lk not in (None, "") else None
        comments_count = int(cm) if cm not in (None, "") else None
        shares_count   = int(sh) if sh not in (None, "") else None
        views_count    = int(vc) if vc not in (None, "") else None
    elif platform == "telegram":
        likes          = None
        comments_count = None
        fw = record.get("forwards")
        vw = record.get("views")
        shares_count   = int(fw) if fw not in (None, "") else None
        views_count    = int(vw) if vw not in (None, "") else None
    elif platform == "whatsapp":
        # WhatsApp scrape carries no engagement metrics at all today.
        likes = comments_count = shares_count = views_count = None
    elif platform == "twitter":
        likes          = _safe_int(record.get("likes_count")) or 0
        comments_count = _safe_int(record.get("replies_count")) or 0
        shares_count   = _safe_int(record.get("retweets_count")) or 0
        views_count    = _safe_int(record.get("views_count")) or 0
    elif platform == "x_crawler":
        likes          = _safe_int(record.get("likes_count")) or 0
        comments_count = _safe_int(record.get("replies_count")) or 0
        shares_count   = _safe_int(record.get("reposts_count")) or 0
        views_count    = _safe_int(record.get("views_count")) or 0
    elif platform == "weibo":
        # Weibo counters arrive as digit STRINGS ("0", "12"); attitudes = likes.
        likes          = _weibo_int(_bv_first(record, "attitudeCount", "attitudes_count"))
        comments_count = _weibo_int(_bv_first(record, "commentCount", "comments_count"))
        shares_count   = _weibo_int(_bv_first(record, "repostCount", "reposts_count"))
        views_count    = None
    else:
        likes = comments_count = shares_count = views_count = None

    if platform == "instagram":
        image_url   = record.get("image_url") or None
        media_url   = image_url
        attachments = [{"type": "photo", "id": None, "url": image_url,
                        "accessibilityCaption": None}] if image_url else None
        media_obj   = None
    elif platform == "facebook":
        media_url, attachments = _facebook_media(record)
        media_obj   = None
    elif platform == "reddit":
        media_url   = _reddit_media_url(record)
        attachments = None
        media_obj   = None
    elif platform == "linkedin":
        media_url   = record.get("media_url") or None
        attachments = None
        media_obj   = None
    elif platform == "youtube":
        media_url   = None
        attachments = None
        media_obj   = None
    elif platform == "pinterest":
        media_url   = record.get("media_url") or None
        attachments = None
        media_obj   = None
    elif platform == "snapchat":
        media_url   = record.get("thumbnail_url") or None
        attachments = None
        media_obj   = None
    elif platform == "telegram":
        media_obj   = _telegram_media(record)
        media_url   = (media_obj.get("image_url") or media_obj.get("video_url")
                        or media_obj.get("audio_url") or media_obj.get("document_url"))
        attachments = None
    elif platform == "whatsapp":
        media_obj   = _whatsapp_media(record)
        media_url   = (media_obj.get("image_url") or media_obj.get("video_url")
                        or media_obj.get("audio_url") or media_obj.get("document_url"))
        attachments = None
    elif platform == "twitter":
        media_url   = None
        attachments = record.get("attachments_list") or None
        media_obj   = None
    elif platform == "x_crawler":
        media_url   = next(iter(record.get("media_urls") or []), None)
        attachments = record.get("media") or None
        media_obj   = None
    elif platform == "weibo":
        _wb_pics    = [u for u in (record.get("pics") or []) if isinstance(u, str) and u]
        media_url   = _bv_first(record, "videoUrl", "video_url") or next(iter(_wb_pics), None)
        attachments = [{"type": "photo", "id": None, "url": u, "accessibilityCaption": None}
                       for u in _wb_pics] or None
        media_obj   = None
    elif platform == "rocketchat":
        _rc_media   = [a for a in (record.get("attachments") or []) if isinstance(a, dict) and a.get("file_url")]
        media_url   = next((a["file_url"] for a in _rc_media), None)
        attachments = _rc_media or None
        media_obj   = None
    elif platform == "kashmirfight":
        media_url   = _bv_first(record, "image_url", "video_url", "document_url", "source_url")
        attachments = None
        media_obj   = None
    elif platform == "chirpwire":
        _cw_media   = [m for m in (record.get("media") or []) if isinstance(m, dict) and m.get("url")]
        media_url   = next((m["url"] for m in _cw_media), None)
        attachments = _cw_media or None
        media_obj   = None
    elif platform == "discord":
        _dc_media   = [{"url": str(u)} for u in (record.get("attachments") or []) if u]
        media_url   = next((m["url"] for m in _dc_media), None)
        attachments = _dc_media or None
        media_obj   = None
    else:
        media_url   = None
        attachments = None
        media_obj   = None

    if platform == "linkedin":
        hashtags  = _linkedin_hashtags(record)
        ext_links = _linkedin_external_links(record)
    elif platform == "instagram":
        hashtags  = _instagram_hashtags(record)
        ext_links = None
    elif platform == "facebook":
        hashtags  = _facebook_hashtags(text)
        ext_links = _facebook_external_links(text)
    elif platform == "reddit":
        hashtags  = _HASHTAG_RE.findall(text) if text else []
        ext_links = [reddit_url] if (content_type == "external_link" and reddit_url) else None
    elif platform == "pinterest":
        hashtags  = record.get("hashtags") or []
        ext_links = [record["external_link"]] if record.get("external_link") else None
    elif platform == "youtube":
        hashtags  = []
        ext_links = None
    elif platform == "snapchat":
        # Real scrape's "hashtags" is a plain STRING (usually "") not
        # a list — `record.get("hashtags") or []` used to silently
        # pass that raw string straight into the hashtags column.
        hashtags  = _snapchat_hashtags(record)
        ext_links = None
    elif platform == "telegram":
        # >>> CHANGED (v8, TELEGRAM ONLY): old code read record.get("urls")
        # which is always [] in the new telegram_pipeline.py format, so
        # external_link was always written as NULL to the DB.
        # New pipeline stores external URLs as a flat string in
        # record["external_link"]. Fall back to that when the legacy
        # "urls" list is empty, wrapping it in a list so the rest of
        # normalize() and _tg_row() (which does ext_links[0]) work
        # unchanged. Old-format files that DO populate "urls" continue
        # to work exactly as before.
        hashtags  = _telegram_hashtags(text)
        _urls     = record.get("urls") or []
        if not _urls and record.get("external_link"):
            _urls = [record["external_link"]]
        ext_links = _urls or None
    elif platform == "whatsapp":
        hashtags  = _whatsapp_hashtags(text)
        ext_links = record.get("external_links") or None
    elif platform == "twitter":
        hashtags  = record.get("hashtags_list") or []
        ext_links = record.get("external_links_list") or None
    elif platform == "x_crawler":
        hashtags  = record.get("hashtags") or []
        ext_links = record.get("urls") or None
    elif platform == "weibo":
        # Weibo "topics" are the #话题# names the post carries.
        hashtags  = [str(t) for t in (record.get("topics") or []) if t]
        ext_links = None
    elif platform == "chirpwire":
        hashtags  = [str(t) for t in (record.get("hashtags") or []) if t]
        ext_links = None
    else:
        hashtags  = []
        ext_links = None

    if platform == "facebook":
        fb_url = record.get("url") or record.get("post_url") or ""
        is_video = bool(_REEL_RE.search(fb_url))
    elif platform == "instagram":
        is_video = None
    elif platform == "youtube":
        is_video = None
    elif platform == "pinterest":
        is_video = None
    elif platform == "snapchat":
        is_video = True
    elif platform == "telegram":
        is_video = bool(media_obj.get("video_url")) if media_obj else None
    elif platform == "whatsapp":
        is_video = bool(media_obj.get("video_url")) if media_obj else None
    elif platform == "twitter":
        is_video = _twitter_bool(record.get("is_video"))
    elif platform == "x_crawler":
        is_video = bool(record.get("has_video"))
    elif platform == "weibo":
        is_video = bool(_bv_first(record, "videoUrl", "video_url"))
    elif platform == "rocketchat":
        is_video = str(record.get("message_type") or "") == "videoconf"
    elif platform == "kashmirfight":
        is_video = str(record.get("message_type") or "") == "video"
    elif platform == "chirpwire":
        is_video = any(isinstance(m, dict) and m.get("kind") == "publication-video"
                       for m in (record.get("media") or []))
    else:
        is_video = None

    if platform == "instagram":
        title    = None
        language = None
        category = str(record.get("category") or "") or None
        keyword  = str(record.get("hashtags") or "") or None
        relevance_score  = record.get("relevance_score")
        matched_keywords = record.get("matched_keywords")
        location         = str(record.get("location") or "") or None
        post_url         = str(record.get("post_url") or "") or None

    elif platform == "facebook":
        title    = None
        language = None
        category = None
        keyword  = str(record.get("keyword_used") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("url") or record.get("post_url") or "") or None

    elif platform == "facebook_profile":
        # Only post_url is actually consumed downstream (dedupe_key_fn for
        # facebook_profile_posts, now that url is the table's real PRIMARY
        # KEY — see TABLE_SCHEMAS below) — _fbprofile_row() builds the
        # insert row straight from the raw record, same as the post_id
        # branch above.
        title    = None
        language = None
        category = None
        keyword  = None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("url") or "") or None

    elif platform == "reddit":
        title    = str(record.get("title") or "") or None
        language = None
        category = None
        keyword  = str(record.get("keyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(reddit_url or "") or None

    elif platform == "linkedin":
        title    = str(record.get("title") or "") or None
        language = None
        category = None
        keyword  = str(record.get("keyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("post_url") or "") or None

    elif platform == "youtube":
        title    = str(record.get("video_title") or "") or None
        language = None
        category = None
        keyword  = str(record.get("keyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("video_url") or "") or None

    elif platform == "pinterest":
        title    = str(record.get("title") or "") or None
        language = None
        category = None
        keyword  = str(record.get("keyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("pin_url") or "") or None

    elif platform == "snapchat":
        # >>> UPDATED: title and language were previously hardcoded to
        # None even though the real scrape supplies both directly
        # ("title", "language": "da"/"en"/...). "category" doesn't
        # exist in the real data (was always silently None anyway).
        # "keyword_used" doesn't exist either — the real field is
        # "search_term". "post_url" doesn't exist — the real (and
        # only) URL field is "spotlight_url".
        title    = str(record.get("title") or "") or None
        language = str(record.get("language") or "") or None
        category = str(record.get("category") or "") or None
        keyword  = str(record.get("search_term") or record.get("keyword_used") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("spotlight_url") or record.get("post_url")
                                or record.get("video_url") or "") or None

    elif platform == "telegram":
        title    = None
        language = str(record.get("language") or "") or None
        category = None
        keyword  = None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("telegram_post_url") or "") or None

    elif platform == "whatsapp":
        title    = None
        language = str(record.get("language") or "") or None
        category = None
        keyword  = None
        relevance_score  = None
        matched_keywords = None
        location         = None
        # WhatsApp channel messages have no shareable native URL in the
        # raw scrape (unlike telegram_post_url on Telegram), so this
        # stays None rather than being guessed at.
        post_url         = None

    elif platform == "twitter":
        title    = None
        language = str(record.get("language") or "") or None
        category = None
        # This is the tweet's own hashtag(s) reformatted with a leading
        # '#' (twitter/src/parser.py's _extract_keywords()), not a search
        # term — this collector runs per-username, not per-keyword.
        keyword  = str(record.get("keyword") or "").lstrip("#") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("post_url") or record.get("tweet_url") or "") or None

    elif platform == "truth_social":
        # truth_social falls through to _truthsocial_row() below for the
        # real column values; this branch just supplies the handful of
        # normalized fields that are genuinely useful (searchable text
        # keyword, citation url) and keeps schema-validation noise down.
        title    = None
        language = None
        category = None
        _mv = record.get("matched_variant")
        _mv_list = list(_mv) if isinstance(_mv, (list, tuple)) else ([_mv] if _mv else [])
        keyword  = (", ".join(str(v) for v in _mv_list)
                     or str(record.get("topic") or "")) or None
        relevance_score  = record.get("topic_score")
        matched_keywords = _mv_list or None
        location         = None
        post_url         = str(record.get("url") or "") or None

    elif platform == "tiktok":
        # tiktok falls through to _tiktok_row() below for the real column
        # values; this branch just supplies the handful of normalized
        # fields that are genuinely useful (search keyword, citation url)
        # and keeps schema-validation noise down, same reasoning as
        # mastodon/truth_social above.
        title    = None
        language = str(record.get("desc_language") or "") or None
        category = None
        keyword  = str(record.get("keyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = str(record.get("region") or "") or None
        post_url         = str(record.get("video_url") or "") or None

    elif platform == "baidu_video":
        # baidu_video falls through to _baidu_video_row() below for the real
        # column values; this branch only supplies the few normalized fields
        # that are useful (title, search keyword/category, citation url).
        title    = str(record.get("title") or "") or None
        language = None
        category = str(record.get("category") or "") or None
        keyword  = str(record.get("keyword") or record.get("keyword_used") or "") or None
        relevance_score  = None
        matched_keywords = record.get("keywords_matched") or None
        location         = None
        post_url         = _bv_first(record, "url", "videoUrl", "link")

    elif platform == "baidu_image":
        # baidu_image falls through to _baidu_image_row() below for the real
        # column values; this branch only supplies the few normalized fields
        # that are useful (page title, search keyword/category, citation url).
        title    = str(record.get("source_page_title") or "") or None
        language = None
        category = str(record.get("category") or "") or None
        keyword  = str(record.get("keyword_original") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = _bv_first(record, "source_page_url", "image_url", "thumb_url")

    elif platform == "baidu_tieba":
        # baidu_tieba falls through to _baidu_tieba_row() below for the real column
        # values; this branch only supplies the few normalized fields that are useful
        # (post title, search keyword/category, citation url).
        title    = str(record.get("title") or "") or None
        language = None
        category = str(record.get("category") or "") or None
        keyword  = str(record.get("keyword_used") or record.get("searchTerm") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("url") or "") or None

    elif platform == "x_crawler":
        # x_crawler falls through to _x_crawler_row() below for the real column values;
        # this branch only supplies the few normalized fields that are useful (language,
        # the keyword search that found the tweet, citation url).
        title    = None
        language = str(record.get("lang") or "") or None
        category = None
        keyword  = _x_crawler_keyword(record)
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("url") or "") or None

    elif platform == "weibo":
        # weibo falls through to _weibo_row() below for the real column values; this
        # branch only supplies the few normalized fields that are useful (the keyword
        # search that found the post, the geo tag, citation url).
        title    = None
        language = None
        category = None
        keyword  = str(record.get("_sourceKeyword") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = str(record.get("location") or "") or None
        post_url         = str(record.get("weiboPageUrl") or "") or None

    elif platform == "rocketchat":
        # rocketchat falls through to _rocketchat_row() below for the real column values; this
        # branch only supplies the few normalized fields that are useful (the channel the
        # message was posted in, citation url).
        title    = None
        language = None
        category = None
        keyword  = None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("channel_url") or "") or None

    elif platform == "kashmirfight":
        # kashmirfight falls through to _kashmirfight_row() below for the real column values;
        # this branch only supplies the few normalized fields that are useful (the room the
        # message was posted in, citation url).
        title    = None
        language = None
        category = None
        keyword  = None
        relevance_score  = None
        matched_keywords = None
        location         = None
        # no message permalink exists (message_id is always null): the attached media's url, else
        # the room's own matrix.to link — normalized dict only, not stored in kashmirfight_posts.
        post_url         = (_bv_first(record, "element_web_link", "source_url")
                            or (f"https://matrix.to/#/{record['room_id']}" if record.get("room_id") else None))

    elif platform == "chirpwire":
        # chirpwire falls through to _chirpwire_row() below for the real column values; this
        # branch only supplies the few normalized fields that are useful (the tracked hashtag
        # that found the post, citation url).
        title    = None
        language = None
        category = None
        keyword  = str(record.get("hashtag_queried") or "") or None
        relevance_score  = None
        matched_keywords = None
        location         = None
        post_url         = str(record.get("thread_url") or "") or None

    elif platform == "discord":
        # discord falls through to _discord_row() below for the real column values; this branch
        # only supplies the few normalized fields that are useful (the matched keyword groups of
        # keywords.json, the message permalink).
        _dc_groups = [str(k) for k in (record.get("matched") or {}) if k]
        title    = None
        language = None
        category = None
        keyword  = ",".join(_dc_groups) or None
        relevance_score  = None
        matched_keywords = _dc_groups or None
        location         = None
        post_url         = str(record.get("url") or "") or None

    else:
        # twitter_profile falls through here too — _twprofile_row() below
        # reads straight from the raw record, same reasoning as
        # facebook_profile's post_id-only branch above.
        title = language = category = keyword = None
        relevance_score = matched_keywords = location = post_url = None

    if platform == "instagram":
        platform_meta = {
            "shortcode":     record.get("shortcode"),
            "posthashtags":  record.get("posthashtags"),
            "comments_data": record.get("comments_data"),
        }
    elif platform == "facebook":
        platform_meta = {
            "reactions_breakdown": record.get("reactions"),
            "platform_label_raw":  record.get("Platform"),
            "timestamp_epoch_ms":  record.get("timestamp"),
        }
    elif platform == "reddit":
        platform_meta = {
            "raw_fullname_id":  record.get("id"),
            "rss_platform_tag": record.get("platform"),
            "source_feed":      record.get("source"),
            "is_reddit_domain": reddit_is_domain,
            "has_body":         bool(record.get("body")),
        }
    elif platform == "linkedin":
        # "comments"/"comments_extracted" are new in this schema
        # revision (linkedin_pipeline_v5.py now scrapes embedded
        # JSON-LD comment bodies directly, no login required) -- there
        # was no home for them in the old field_map, so they're
        # captured here alongside the pre-existing content_type/
        # date_confidence rather than dropped on the floor.
        platform_meta = {
            "content_type":      record.get("content_type"),
            "date_confidence":   record.get("date_confidence"),
            "comments":          record.get("comments") or None,
            "comments_extracted": record.get("comments_extracted"),
        }
    elif platform == "youtube":
        platform_meta = {
            "video_id":               record.get("video_id"),
            "video_published_at":     record.get("video_published_at"),
            "video_like_count":       record.get("video_like_count"),
            "video_comment_count_est":record.get("video_comment_count_est"),
            "channel_id":             record.get("channel_id"),
            "reply_count":            record.get("reply_count"),
            "reply_token":            record.get("reply_token"),
            "parent_id":              record.get("parent_id"),
            "published_time_text":    record.get("published_time_text"),
            "is_edited":              record.get("is_edited"),
            "is_creator":             record.get("is_creator"),
            "author_channel_id":      record.get("author_channel_id"),
        }
    elif platform == "pinterest":
        # >>> FIXED: "error" was always None -- process_row() in
        # pinterest_daily_scraper_v2.py pops "error" (and "screenshot_path")
        # off every row before it's written to the JSONL output, so a
        # successfully-inserted pin never carries that key at all.
        platform_meta = {
            "search_url":       record.get("search_url"),
            "comment_text":     record.get("comment_text"),
            "creator_username": record.get("creator_username"),
        }
    elif platform == "snapchat":
        # >>> UPDATED: "duration_seconds", "creator_id", "avatar_used",
        # and "top_comments_text" never appear in the real scrape (the
        # old dict was silently storing None for all four). Real
        # fields not otherwise mapped elsewhere are captured here
        # instead: "search_term" (also mapped to `keyword` above, kept
        # here too for full-fidelity platform_metadata), "crawler_run_id",
        # and "collected_at_utc" (the per-item collection timestamp,
        # distinct from the batch-level "scraped_at_utc" used for
        # `scraped_at`). "top_comments_text" is now derived from
        # "top_comments" via _snapchat_top_comments_text() at the
        # row-building stage instead of being read from a nonexistent
        # raw field.
        platform_meta = {
            "search_term":       record.get("search_term"),
            "crawler_run_id":    record.get("crawler_run_id"),
            "collected_at_utc":  record.get("collected_at_utc"),
            "embedded_comments": record.get("embedded_comments"),
            "top_comments":      record.get("top_comments"),
        }
    elif platform == "telegram":
        platform_meta = {
            "content_language_confidence": record.get("content_language_confidence"),
            "channel_id":   record.get("channel_id"),
            "channel_name": record.get("channel_name"),
        }
    elif platform == "whatsapp":
        platform_meta = {
            "content_language_confidence": record.get("content_language_confidence"),
            "channel":               record.get("channel"),
            "message_datetime_raw":  record.get("message_datetime"),
        }
    elif platform == "twitter":
        platform_meta = {
            "conversation_id": record.get("conversation_id"),
            "bookmark_count":  _safe_int(record.get("bookmark_count")),
            "quote_count":     _safe_int(record.get("quotes_count")),
            "mentions":        record.get("mentions_list") or [],
            "is_retweet":      _twitter_bool(record.get("is_retweet")),
            "is_quote":        _twitter_bool(record.get("is_quote")),
            "media_type":      record.get("media_type"),
        }
    else:
        platform_meta = {}

    flair           = record.get("content_type") if platform == "linkedin" else None
    date_confidence = record.get("date_confidence") if platform == "linkedin" else None
    if platform == "youtube":
        is_reply       = bool(record.get("is_reply"))
        parent_post_id = str(record.get("parent_id") or "") or None
    elif platform == "twitter":
        is_reply       = _twitter_bool(record.get("is_reply"))
        parent_post_id = str(record.get("parent_tweet_id") or "") or None
    elif platform == "x_crawler":
        is_reply, parent_post_id, _conv, _ctype = _x_crawler_reply_info(record)
    elif platform == "weibo":
        is_reply       = None
        parent_post_id = str(record.get("retweetId") or record.get("retweet_id") or "") or None
    else:
        is_reply       = None
        parent_post_id = None
    display_time    = record.get("display_time") if platform == "telegram" else None
    is_ad           = _twitter_bool(record.get("is_ad")) if platform == "twitter" else None

    if platform == "telegram":
        aggression_detected = record.get("aggression_detected")
        aggression_score    = record.get("aggression_score")
        violence_score      = record.get("violence_score")
        credibility_score   = record.get("credibility_score")
        entities            = record.get("entities") or None
    elif platform == "twitter":
        aggression_detected = None
        aggression_score    = None
        violence_score      = None
        credibility_score   = None
        entities            = record.get("entities") or None
    else:
        aggression_detected = None
        aggression_score    = None
        violence_score      = None
        credibility_score   = None
        entities            = None

    return {
        "platform":               platform,
        "post_id":                post_id,
        "post_url":               post_url,
        "content_type":           content_type,
        "author_id":              author_id,
        "author_name":            author_name,
        "author_url":             author_url,
        "author_profile_picture": author_profile_picture,
        "is_author_verified":     is_author_verified,
        "title":                  title,
        "text":                   text,
        "language":               language,
        "hashtags":               hashtags or [],
        "category":               category,
        "keyword":                keyword,
        "likes":                  likes,
        "comments_count":         comments_count,
        "shares_count":           shares_count,
        "views_count":            views_count,
        "reactions":              reactions,
        "vote_ratio":             None,
        "relevance_score":        relevance_score,
        "matched_keywords":       matched_keywords,
        "media_url":              media_url,
        "media":                  media_obj,
        "attachments":            attachments,
        "external_links":         ext_links,
        "created_at_utc":         created_at_utc,
        "created_at_ist":         created_at_ist,
        "display_time":           display_time,
        "scraped_at":             scraped_at,
        "updated_at":             None,
        "platform_channel":       platform_channel,
        "platform_channel_id":    None,
        "parent_post_id":         parent_post_id,
        "is_reply":               is_reply,
        "is_video":               is_video,
        "is_ad":                  is_ad,
        "flair":                  flair,
        "location":               location,
        "date_confidence":        date_confidence,
        "crawler_run_id":         None,
        "platform_metadata":      platform_meta,
        "aggression_detected":    aggression_detected,
        "aggression_score":       aggression_score,
        "violence_score":         violence_score,
        "credibility_score":      credibility_score,
        "entities":               entities,
    }


# ─── raw record loader ────────────────────────────────────────────────────────

INSTAGRAM_FILENAMES = ["instagram_posts.json", "profile_posts.json"]


def _flatten_reddit_record(rec: Any) -> Any:
    """
    output/reddit/reddit_posts.json holds two record shapes: the flat shape
    reddit_data.py writes today (id, title, body, url, author, source,
    keyword, published, collected_at) and an older nested one
    ({"author": {"username"}, "content": {"title","text","post_url"},
    "platform_metadata": {"published"}, ...}). Normalise the nested one to
    the flat one so normalize() only ever sees a single shape.
    """
    if not isinstance(rec, dict) or not isinstance(rec.get("content"), dict):
        return rec
    content = rec["content"]
    author = rec.get("author")
    meta = rec.get("platform_metadata") if isinstance(rec.get("platform_metadata"), dict) else {}
    return {
        "id":           rec.get("id"),
        "platform":     rec.get("platform"),
        "title":        content.get("title"),
        "body":         content.get("text"),
        "url":          content.get("post_url"),
        "author":       author.get("username") if isinstance(author, dict) else author,
        "source":       rec.get("source"),
        "keyword":      rec.get("keyword"),
        "published":    meta.get("published"),
        "collected_at": rec.get("collected_at"),
    }


def load_records(platform: str, output_dir: str = OUTPUT_DIR) -> List[Dict]:
    base = Path(output_dir) / PLATFORM_OUTPUT_DIR_OVERRIDE.get(platform, platform)

    if platform in JSONL_DIR_PLATFORMS:
        records = []
        jsonl_files = sorted(base.glob("*.jsonl"))
        if not jsonl_files:
            print(f"  [WARN] No .jsonl files found in {base}")
            return []
        for fpath in jsonl_files:
            count_before = len(records)
            with open(fpath, encoding="utf-8") as f:
                for lineno, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError as e:
                        print(f"  [WARN] {fpath.name} line {lineno}: {e}")
            print(f"  Loaded {len(records)-count_before:5d} records from {fpath.name}")
        return records

    if platform in JSON_DIR_PLATFORMS:
        records = []
        # >>> CHANGED (v6): reddit's raw *.json files now live under a
        # subfolder (see JSON_DIR_SUBFOLDER above) — e.g.
        # output/reddit/_yars_raw/*.json instead of output/reddit/*.json.
        base_dir = base / JSON_DIR_SUBFOLDER[platform] if platform in JSON_DIR_SUBFOLDER else base
        json_files = sorted(base_dir.glob("*.json"))
        if not json_files:
            print(f"  [WARN] No .json files found in {base_dir}")
            return []
        for fpath in json_files:
            try:
                with open(fpath, encoding="utf-8") as f:
                    data = json.load(f)
            except json.JSONDecodeError as e:
                print(f"  [WARN] {fpath.name}: {e}")
                continue

            file_records = data if isinstance(data, list) else [data]
            fallback_keyword = fpath.stem.replace("_", " ")

            for rec in file_records:
                if isinstance(rec, dict) and not rec.get("keyword"):
                    rec["keyword"] = fallback_keyword
            print(f"  Loaded {len(file_records):5d} records from {fpath.name}")
            records.extend(file_records)
        return records

    if platform in TWITTER_ENVELOPE_KEY:
        # twitter/src/main.py writes a single accumulated file per dataset,
        # rewritten in full every cycle — {"tweets": [...]} for tweets.json,
        # {"profiles": [...]} for profiles.json — rather than a bare JSON
        # list like every other fixed-filename platform below.
        fname = PLATFORM_FILENAMES.get(platform)
        fpath = base / fname
        if not fpath.exists():
            print(f"  [WARN] No file found at {fpath}")
            return []
        with open(fpath, encoding="utf-8") as f:
            data = json.load(f)
        key = TWITTER_ENVELOPE_KEY[platform]
        file_records = data.get(key) if isinstance(data, dict) else None
        if not isinstance(file_records, list):
            print(f"  [WARN] {fpath.name} has no '{key}' list (got {type(data).__name__}) — skipping")
            return []
        print(f"  Loaded {len(file_records):5d} records from {fname}")
        return file_records

    if platform == "instagram":
        records = []
        for fname in INSTAGRAM_FILENAMES:
            fpath = base / fname
            if not fpath.exists():
                print(f"  [WARN] No file found at {fpath}")
                continue
            with open(fpath, encoding="utf-8") as f:
                data = json.load(f)
            file_records = data if isinstance(data, list) else [data]
            print(f"  Loaded {len(file_records):5d} records from {fname}")
            records.extend(file_records)
        return records

    fname = PLATFORM_FILENAMES.get(platform)
    if not fname:
        return []
    fpath = base / fname
    if not fpath.exists():
        print(f"  [WARN] No file found at {fpath}")
        return []
    with open(fpath, encoding="utf-8") as f:
        data = json.load(f)
    records = data if isinstance(data, list) else [data]
    if platform == "reddit":
        records = [_flatten_reddit_record(r) for r in records]
    elif platform == "baidu_image":
        records = _baidu_image_drop_stored(records)
    return records


# ─────────────────────────────────────────────────────────────────────────────
# PER-TABLE SCHEMAS — columns/order copied verbatim from SCHEMA_1.txt
# (youtube_videos / youtube_comments copied verbatim from the live `\d+`
# output you provided, minus generated/defaulted columns — see below).
# Each row_fn(r, rec) takes the normalize()d dict `r` plus the original
# raw record `rec`, and returns a tuple in exactly the order of `columns`.
# `conflict_columns` is only set for tables that actually have a
# UNIQUE/PRIMARY KEY — those get ON CONFLICT DO UPDATE. Tables without one
# get a plain INSERT (see OPTIONAL_UNIQUE_CONSTRAINT_MIGRATIONS above to
# add real keys later).
# `dedupe_key_fn` is only used to collapse duplicate rows within a single
# ingest batch before sending to Postgres (avoids "ON CONFLICT DO UPDATE
# command cannot affect row a second time"). For youtube_videos /
# youtube_comments this is bypassed — see the special-cased handling in
# run_ingest() below, which dedupes by video_id / comment_id directly.
#
# twitter_posts is the ONE exception to "copied verbatim from a provided
# DDL": no CREATE TABLE for twitter_posts was provided alongside the
# other tables, so the column list below is inferred to match the same
# flattened, snake_case style as the other tables. Please diff this
# against the real twitter_posts DDL before relying on it in production —
# if column names or types differ, only this one table's
# `columns`/`row_fn` needs fixing.
#
# whatsapp_posts: columns/order copied verbatim from the real live DDL
# (supplied + confirmed against information_schema 2026-08-10): id
# BIGSERIAL PK, channel_id, message_id, language, caption, text,
# media_link, external_link, posted_at, scraped_at. `id` is excluded from
# the insert column list (auto-generated), same as every other table's
# serial PK. There is no platform_metadata/JSONB bag on this table, so
# content_language_confidence (computed by normalize() from the raw
# record's content_language_confidence field) has nowhere to land and is
# intentionally left out of the insert — see mapping/Whatsapp.json's
# field_map note. There are no engagement metrics (likes/views/forwards)
# in the raw WhatsApp scrape and no columns for them on this table either.
# message_id has NO unique/exclusion constraint on the live table (only
# the surrogate `id` is a PRIMARY KEY) — conflict_columns is None here,
# same reasoning/pattern as instagram_posts/snapchat_posts/telegram_posts/
# reddit_posts above (a real ON CONFLICT (message_id) target would raise
# "no unique or exclusion constraint matching ON CONFLICT specification").
# Add a UNIQUE constraint via OPTIONAL_UNIQUE_CONSTRAINT_MIGRATIONS below
# if you want real upsert behavior later.
#
# youtube_videos / youtube_comments columns NOT included in the INSERT
# lists below (left to their DB defaults / populated by a later
# enrichment step, not by this raw ingest):
#   - both tables: ingested_at (DEFAULT now()), embedding, text_search
#     (GENERATED ALWAYS)
#   - youtube_videos only: transcript_available, transcript_language,
#     transcript_word_count, transcript_length_chars, transcript_text,
#     importance_score, importance_bucket, transcript_fetch_status,
#     transcript_error, last_transcript_attempt, last_enrichment_attempt,
#     video_duration_seconds, video_duration_minutes, published_time_text
#     (none of these are present in the raw YouTube scrape — they belong
#     to a separate transcript/enrichment pipeline), is_verified (the
#     only "is_verified" field in the raw scrape describes the COMMENT
#     AUTHOR, not the channel, so mapping it onto the video row would be
#     actively misleading — left at its DB default of false instead).
#   - youtube_videos.updated_at: deliberately left OUT of the insert
#     column list (see touch_updated_at below).
#
# snapchat_posts: columns/order copied verbatim from the real live DDL
# (id BIGSERIAL PK, keyword, spotlight_url, title, caption, language,
# creator, view_count, likes, comments, shares, comment_count,
# embedded_comments JSONB, top_comments JSONB, top_comments_text JSONB,
# hashtags JSONB, posted_at, scraped_at, ingested_at). `id` (serial PK,
# auto-generated) is intentionally left out of the INSERT column list
# below. `ingested_at` IS included (>>> FIXED v7) and is populated with
# the current UTC wall-clock time at ingest via _snap_row().
# ─────────────────────────────────────────────────────────────────────────────

def _fb_row(r: Dict, rec: Dict) -> tuple:
    attachments = r.get("attachments") or []
    first = attachments[0] if attachments and isinstance(attachments[0], dict) else {}
    return (
        r["post_url"],                                                          # url
        r["created_at_utc"],                                                    # timestamp
        r["text"],                                                              # post_text
        r["likes"],                                                             # reactions_count
        Json(r["reactions"]) if r["reactions"] is not None else None,           # reactions
        r["comments_count"],                                                    # comments_count
        r["shares_count"],                                                      # shares_count
        r["post_id"],                                                           # post_id
        r["author_id"],                                                         # author_id
        r["author_name"],                                                       # author_name
        r["author_url"],                                                        # author_profile_url
        first.get("type"),                                                      # attachments_type
        Json([a.get("url") for a in attachments if isinstance(a, dict) and a.get("url")]),  # attachments_url
        Json([a.get("accessibilityCaption") or a.get("caption")
              for a in attachments if isinstance(a, dict)]),                    # attachments_captions
        r["created_at_utc"],                                                    # posted_time
        r["scraped_at"],                                                        # scraped_at
        r["keyword"],                                                           # keywords
        r["is_author_verified"],                                                # is_verified
    )


def _fbprofile_row(r: Dict, rec: Dict) -> tuple:
    """
    facebook_profile_posts.json (danek/facebook-pages-posts-ppr actor
    output, via src/facebook_profile_data.py) already matches the
    facebook_profile_posts table almost column-for-column, unlike the
    keyword-search scraper's raw shape that _fb_row() above has to
    reshape into the unified schema first. So this reads straight from
    the raw record `rec`, not the normalized `r` (see the
    platform == "facebook_profile" branch in normalize() above — its
    only real job is to give dedupe_key_fn a stable post_id).
    """
    author = rec.get("author") or {}
    return (
        rec.get("post_id"),                                                     # post_id
        rec.get("type"),                                                        # type
        rec.get("url"),                                                         # url
        rec.get("comments_id"),                                                 # comments_id
        rec.get("shares_id"),                                                   # shares_id
        rec.get("message"),                                                     # message
        rec.get("message_rich"),                                                # message_rich
        Json(rec["text_format_metadata"]) if rec.get("text_format_metadata") is not None else None,  # text_format_metadata
        _safe_int(rec.get("timestamp")),                                        # timestamp
        _parse_dt(rec.get("posted_time"), "%Y-%m-%d %H:%M:%S"),                  # posted_time
        _parse_dt(rec.get("collected_time"), "%Y-%m-%d %H:%M:%S"),               # collected_time
        _safe_int(rec.get("comments_count")) or 0,                              # comments_count
        _safe_int(rec.get("reactions_count")) or 0,                             # reactions_count
        _safe_int(rec.get("reshare_count")) or 0,                               # reshare_count
        Json(rec["reactions"]) if rec.get("reactions") is not None else None,   # reactions
        str(author.get("id") or "") or None,                                    # author_id
        author.get("name"),                                                     # author_name
        author.get("url"),                                                      # author_url
        author.get("profile_picture_url"),                                      # profile_picture_url
        author.get("delegate_page_id"),                                         # delegate_page_id
        Json(rec["authors"]) if rec.get("authors") is not None else None,       # authors
        rec.get("author_title"),                                                # author_title
        bool(rec.get("is_verified", False)),                                    # is_verified
        Json(rec["image"]) if rec.get("image") is not None else None,           # image
        rec.get("video"),                                                       # video
        _safe_int(rec.get("video_view_count")),                                 # video_view_count
        Json(rec["video_files"]) if rec.get("video_files") is not None else None,  # video_files
        rec.get("video_thumbnail"),                                             # video_thumbnail
        Json(rec["album_preview"]) if rec.get("album_preview") is not None else None,  # album_preview
        _safe_int(rec.get("images_count")),                                     # images_count
        rec.get("external_url"),                                                # external_url
        Json(rec["attached_event"]) if rec.get("attached_event") is not None else None,  # attached_event
        Json(rec["attached_group"]) if rec.get("attached_group") is not None else None,  # attached_group
        Json(rec["attached_post"]) if rec.get("attached_post") is not None else None,    # attached_post
        rec.get("attached_post_url"),                                           # attached_post_url
        rec.get("associated_group_id"),                                         # associated_group_id
        Json(rec["associated_group"]) if rec.get("associated_group") is not None else None,  # associated_group
        str(rec.get("Platform") or "Facebook"),                                 # platform
    )


def _ig_row(r: Dict, rec: Dict) -> tuple:
    pm = r.get("platform_metadata") or {}
    post_hashtags = _HASHTAG_RE.findall(str(pm.get("posthashtags") or ""))
    return (
        r["keyword"],
        r["author_name"],                                                       # user_name
        r["is_author_verified"],
        r["post_url"],
        r["text"],                                                              # caption
        r["media_url"],                                                         # image_url
        Json(r["hashtags"] or []),
        Json(post_hashtags),
        r["likes"],                                                             # likes_count
        r["comments_count"],                                                    # comment_count
        r["shares_count"],
        Json(pm.get("comments_data")) if pm.get("comments_data") is not None else None,
        r["created_at_utc"],                                                    # posted_at
        r["scraped_at"],
    )


def _li_row(r: Dict, rec: Dict) -> tuple:
    return (
        r["post_url"],
        r["keyword"],
        r["content_type"],
        r["title"],
        r["author_name"],                                                       # author_page
        r["text"],                                                              # main_text
        Json(r["hashtags"] or []),
        Json(r["external_links"]) if r["external_links"] is not None else Json([]),
        r["media_url"],
        r["created_at_utc"],                                                    # posted_at
        r["date_confidence"],
        r["comments_count"],                                                    # comment_count
        r["likes"],                                                             # reaction_count
        r["scraped_at"],
    )


def _pin_row(r: Dict, rec: Dict) -> tuple:
    pm = r.get("platform_metadata") or {}
    ext = r["external_links"][0] if r.get("external_links") else None
    return (
        r["keyword"],
        pm.get("search_url"),
        r["post_id"],                                                           # pin_id
        r["post_url"],                                                          # pin_url
        r["title"],
        r["text"],                                                              # description
        Json(r["hashtags"] or []),
        pm.get("comment_text"),
        r["comments_count"],
        r["author_name"],                                                       # creator_name
        pm.get("creator_username"),
        r["media_url"],
        ext,                                                                    # external_link
        r["created_at_utc"],                                                    # posted_at
        r["scraped_at"],
        # >>> FIXED: ingested_at has no DB-side DEFAULT (unlike e.g.
        # youtube_videos.updated_at), so it's supplied here at ingest
        # time -- same reasoning/fix already applied to _snap_row().
        datetime.now(timezone.utc).isoformat(),                                # ingested_at
    )


def _snap_row(r: Dict, rec: Dict) -> tuple:
    """
    >>> UPDATED for the real snapchat_posts.json shape:
    - "comments" was previously hardcoded to None even though the raw
      scrape has a real top-level "comments" count (same value that
      normalize() already puts in r["comments_count"] for the
      "comment_count" column) — both columns now get that value.
    - "top_comments_text" was previously read from a raw field
      (top_comments_text) that never exists, so it was always None;
      it's now derived from the real "top_comments" list via
      _snapchat_top_comments_text() so it's actually searchable.

    >>> FIXED (v5 — JSONB type mismatch): the real snapchat_posts table
    declares top_comments_text as JSONB, not TEXT. _snapchat_top_comments_text()
    returns a plain Python str (e.g. "first comment | second comment")
    or None — every OTHER JSONB column in this same row
    (embedded_comments, top_comments, hashtags) is already wrapped in
    psycopg2's Json() adapter; top_comments_text was the one column
    that wasn't. Handing psycopg2/Postgres a bare non-JSON string for a
    jsonb column makes Postgres run it through jsonb_in() as if it were
    JSON source text, which raises "invalid input syntax for type json"
    for any row that actually has top comments — and because rows are
    sent via execute_values() in batches of up to 500, ONE such row
    rolled back the ENTIRE batch, silently losing every other snapchat
    row in it too, not just the offending one. Wrapping it in Json(...)
    the same way the other JSONB columns already are fixes this; NULL
    is still written when there are no top comments, exactly as before.
    """
    pm = r.get("platform_metadata") or {}
    top_comments = pm.get("top_comments")
    top_comments_text = _snapchat_top_comments_text(top_comments)
    return (
        r["keyword"],
        r["post_url"],                                                          # spotlight_url
        r["title"],
        r["text"],                                                              # caption
        r["language"],
        r["author_name"],                                                       # creator
        r["views_count"],                                                       # view_count
        r["likes"],
        r["comments_count"],                                                    # comments
        r["shares_count"],                                                      # shares
        r["comments_count"],                                                    # comment_count
        Json(pm.get("embedded_comments")) if pm.get("embedded_comments") is not None else None,
        Json(top_comments) if top_comments is not None else None,
        Json(top_comments_text) if top_comments_text is not None else None,     # top_comments_text (JSONB!)
        Json(r["hashtags"] or []),
        r["created_at_utc"],                                                    # posted_at
        r["scraped_at"],
        # >>> FIXED (v7 — ingested_at): the snapchat_posts table has an
        # ingested_at column (timestamp with time zone, nullable, no DEFAULT)
        # that was previously missing from both this tuple and the columns
        # list in TABLE_SCHEMAS — so every row was written with ingested_at
        # = NULL. Supply the current UTC wall-clock time at ingest so the
        # column is populated on every insert going forward.
        datetime.now(timezone.utc).isoformat(),                                 # ingested_at
    )


def _tg_row(r: Dict, rec: Dict) -> tuple:
    pm = r.get("platform_metadata") or {}
    channel_id = pm.get("channel_id") or rec.get("channel_id") or rec.get("channel")
    channel_name = pm.get("channel_name") or rec.get("channel_name") or rec.get("channel")
    ext = r["external_links"][0] if r.get("external_links") else None
    return (
        channel_id,
        channel_name,
        r["post_id"],                                                           # message_id
        r["post_url"],
        r["text"],
        r["language"],
        r["views_count"],                                                       # views
        r["shares_count"],                                                      # forwards
        r["media_url"],                                                         # media_link
        ext,                                                                    # external_link
        r["created_at_utc"],                                                    # posted_at
        r["scraped_at"],
    )


def _wa_row(r: Dict, rec: Dict) -> tuple:
    ext = r["external_links"][0] if r.get("external_links") else None
    return (
        r["platform_channel"],                                                  # channel_id
        r["post_id"],                                                           # message_id
        r["language"],
        rec.get("caption"),                                                     # caption
        r["text"],
        r["media_url"],                                                         # media_link
        ext,                                                                    # external_link
        r["created_at_utc"],                                                    # posted_at
        r["scraped_at"],
    )


def _reddit_row(r: Dict, rec: Dict) -> tuple:
    pm = r.get("platform_metadata") or {}
    return (
        r["title"],
        r["text"],                                                              # body
        r["post_url"],                                                          # url
        r["author_name"],                                                       # author
        pm.get("source_feed") or "reddit_search_rss",                           # source
        r["scraped_at"],
        r["keyword"],
        r["created_at_utc"],                                                    # posted_at
    )


def _yt_video_row(r: Dict, rec: Dict) -> tuple:
    """
    >>> CHANGED (new function): builds the parent-video row for
    youtube_videos out of the *raw* record (rec), since every raw
    YouTube comment record already carries its parent video's full
    metadata. Reads straight from `rec` rather than `r["platform_metadata"]`
    for clarity/fidelity — `r["platform_metadata"]` only carries a subset.
    """
    return (
        rec.get("video_id"),                                                    # video_id
        rec.get("keyword"),                                                     # keyword
        rec.get("channel_name"),                                                # channel_name
        rec.get("channel_id"),                                                  # channel_id
        rec.get("video_title"),                                                 # video_title
        rec.get("video_url"),                                                   # video_url
        rec.get("video_description"),                                          # video_description
        _parse_dt(rec.get("video_published_at"), "iso8601"),                    # video_published_at
        _safe_int(rec.get("video_view_count")),                                 # video_view_count
        _safe_int(rec.get("video_like_count")),                                 # video_like_count
        _safe_int(rec.get("video_comment_count_est")),                          # video_comment_count
        r["scraped_at"],                                                        # scraped_at
    )


def _yt_comment_row(r: Dict, rec: Dict) -> tuple:
    pm = r.get("platform_metadata") or {}
    return (
        r["post_id"],                                                           # comment_id
        pm.get("video_id"),                                                     # video_id (FK)
        r["parent_post_id"],                                                    # parent_comment_id
        r["is_reply"],
        r["author_name"],                                                       # author_display_name
        r["author_id"],                                                         # author_channel_id
        r["text"],                                                              # comment_text
        r["likes"],                                                             # like_count
        r["created_at_utc"],                                                    # published_at
        None,                                                                   # updated_at (set via NOW() on conflict)
        pm.get("is_edited"),
        r["scraped_at"],
    )


def _tw_row(r: Dict, rec: Dict) -> tuple:
    pm = r.get("platform_metadata") or {}
    # author_username has no slot in normalize()'s unified dict (not a
    # concept shared across every platform) — read straight from the raw
    # record, same pattern _fb_row-style helpers use for platform-specific
    # fields. twitter/src/parser.py always sets "author_username", but
    # fall back to "username" (also present) defensively.
    username = rec.get("author_username") or rec.get("username")
    return (
        r["post_id"],                                                           # tweet_id
        r["post_url"],
        r["keyword"],
        r["content_type"],
        r["author_id"],
        username,                                                               # author_username
        r["author_name"],
        r["author_url"],
        r["author_profile_picture"],
        r["is_author_verified"],                                                # is_verified
        r["text"],
        r["language"],
        Json(r["hashtags"] or []),
        Json(pm.get("mentions") or []),
        Json(r["external_links"]) if r["external_links"] is not None else Json([]),
        Json(r["attachments"]) if r["attachments"] is not None else None,
        r["is_video"],
        r["likes"],                                                             # like_count
        r["shares_count"],                                                      # retweet_count
        r["comments_count"],                                                    # reply_count
        r["views_count"],                                                       # impression_count
        pm.get("bookmark_count"),
        pm.get("quote_count"),
        r["is_reply"],
        r["parent_post_id"],                                                    # parent_tweet_id
        r["is_ad"],
        r["created_at_utc"],                                                    # posted_at
        r["scraped_at"],
        Json(r["entities"]) if r.get("entities") is not None else None,         # entities
    )


def _twprofile_row(r: Dict, rec: Dict) -> tuple:
    """
    profiles.json (twitter/src/json_writer.py's write_profiles_json output)
    already matches twitter_profiles almost column-for-column — reads
    straight from the raw record `rec`, same pattern as _fbprofile_row()
    above. The platform == "twitter_profile" branch in normalize() only
    exists to give dedupe_key_fn a stable key (username).
    """
    return (
        rec.get("username"),
        rec.get("display_name"),
        _twitter_bool(rec.get("verified")),
        _safe_int(rec.get("followers_count")),
        _safe_int(rec.get("following_count")),
        rec.get("bio"),
        rec.get("location"),
        rec.get("join_date"),
        _parse_dt(rec.get("last_updated"), "%Y-%m-%d %H:%M:%S"),
    )


def _mastodon_row(r: Dict, rec: Dict) -> tuple:
    """
    output.jsonl (Mastodon_Social/src/mastodon.py's simplify_post() output)
    already matches the mastodon_posts table almost column-for-column,
    except account.* needs flattening — reads straight from the raw record
    `rec`, same pattern as _fbprofile_row()/_twprofile_row() above. The
    platform == "mastodon" branch in normalize() only exists to give
    dedupe_key_fn a stable id.
    """
    account = rec.get("account") or {}
    return (
        rec.get("id"),                                                         # id
        rec.get("url"),                                                        # url
        _parse_dt(rec.get("created_at"), "iso8601"),                           # created_at
        _parse_dt(rec.get("edited_at"), "iso8601"),                            # edited_at
        rec.get("language"),                                                   # language
        rec.get("visibility"),                                                 # visibility
        bool(rec.get("sensitive", False)),                                     # sensitive
        rec.get("spoiler_text"),                                               # spoiler_text
        rec.get("content_html"),                                               # content_html
        rec.get("content_text"),                                               # content_text
        _safe_int(rec.get("reblogs_count")) or 0,                              # reblogs_count
        _safe_int(rec.get("favourites_count")) or 0,                           # favourites_count
        _safe_int(rec.get("replies_count")) or 0,                              # replies_count
        Json(rec["tags"]) if rec.get("tags") is not None else Json([]),        # tags
        Json(rec["media_attachments"]) if rec.get("media_attachments") is not None else Json([]),  # media_attachments
        str(account.get("id") or "") or None,                                  # account_id
        account.get("acct"),                                                   # account_acct
        account.get("display_name"),                                          # account_display_name
        account.get("url"),                                                    # account_url
        bool(account.get("bot", False)),                                       # account_bot
        _safe_int(account.get("followers_count")),                             # account_followers_count
        rec.get("matched_hashtag"),                                            # matched_hashtag
        _parse_dt(rec.get("collected_at"), "iso8601"),                         # collected_at
    )


def _truthsocial_row(r: Dict, rec: Dict) -> tuple:
    """
    truth_social/output/<topic>/posts.json (common.make_post_record()
    output, merged by main.py's _truth_social_worker) already matches the
    truthsocial_posts table column-for-column — reads straight from the
    raw record `rec`, same pattern as _mastodon_row() above. The
    platform == "truth_social" branch in normalize() only exists to give
    dedupe_key_fn a stable post_id.

    Column list / order copied verbatim from the live DDL
    (truth_social/sql/truthsocial_tables_mastodon_style.sql): post_id
    VARCHAR(50) PRIMARY KEY, so a real natural key exists — ON CONFLICT
    (post_id) DO UPDATE, same as mastodon_posts. text_search (GENERATED
    ALWAYS from text_plain) and embedding are DB-managed and deliberately
    left OUT of the insert.
    """
    engagement = rec.get("engagement") or {}

    matched_variant = rec.get("matched_variant")
    if isinstance(matched_variant, (list, tuple)):
        matched_variant = ", ".join(str(v) for v in matched_variant) or None
    if matched_variant is not None:
        matched_variant = str(matched_variant)[:255]

    topic_score = rec.get("topic_score")
    try:
        topic_score = float(topic_score) if topic_score is not None else None
    except (TypeError, ValueError):
        topic_score = None

    created_at = (_parse_dt(rec.get("created_at"), "iso8601")
                   or _parse_reddit_dt(rec.get("created_at")))

    return (
        str(rec.get("post_id") or "") or None,                            # post_id
        rec.get("url"),                                                   # url
        created_at,                                                       # created_at
        rec.get("text_html"),                                             # text_html
        rec.get("text_plain") or "",                                      # text_plain
        str(rec.get("author_id") or "") or None,                          # author_id
        rec.get("author_handle"),                                         # author_handle
        rec.get("author_display_name"),                                   # author_display_name
        rec.get("topic"),                                                 # topic
        matched_variant,                                                  # matched_variant
        topic_score,                                                      # topic_score
        Json(rec["media"]) if rec.get("media") is not None else Json([]), # media
        _safe_int(engagement.get("replies")) or 0,                        # replies_count
        _safe_int(engagement.get("reblogs")) or 0,                        # reblogs_count
        _safe_int(engagement.get("favourites")) or 0,                     # favourites_count
        rec.get("source"),                                               # source
        _parse_dt(rec.get("collected_at"), "iso8601"),                    # collected_at
    )


def _clip(value, limit: int):
    """Cut an over-long string to the column's VARCHAR limit. One over-long value (e.g. a
    293-char music_author) makes Postgres reject the whole batch insert, so TikTok posts
    stopped reaching tiktok_posts on 2026-10-14."""
    return value[:limit] if isinstance(value, str) and len(value) > limit else value


def _tiktok_row(r: Dict, rec: Dict) -> tuple:
    """
    tiktok/output/all_posts.jsonl (tiktok/src/flatten.py's flatten_post()
    output, merged by main.py's _tiktok_worker) already matches the
    tiktok_posts table column-for-column, minus keyword_id (dropped at
    merge time — not a DB column) — reads straight from the raw record
    `rec`, same pattern as _truthsocial_row()/_mastodon_row() above. The
    platform == "tiktok" branch in normalize() only exists to give
    dedupe_key_fn a stable post_id.

    Column list / order copied verbatim from the live DDL: post_id
    VARCHAR(64) PRIMARY KEY is a real natural key, so ON CONFLICT
    (post_id) DO UPDATE, same as mastodon_posts/truthsocial_posts.
    text_search (GENERATED ALWAYS from "desc") and embedding are
    DB-managed and deliberately left OUT of the insert.
    """
    return (
        str(rec.get("post_id") or "") or None,                 # post_id
        rec.get("keyword"),                                    # keyword
        _safe_int(rec.get("create_time")),                      # create_time
        _parse_dt(rec.get("create_time_local"), "%Y-%m-%d %H:%M:%S"),  # create_time_local
        _parse_dt(rec.get("collected_at"), "%Y-%m-%d %H:%M:%S"),       # collected_at
        rec.get("desc"),                                       # desc
        _clip(rec.get("author_username"), 255),                # author_username
        _clip(rec.get("author_nickname"), 255),                 # author_nickname
        _safe_int(rec.get("author_followers")),                  # author_followers
        _safe_int(rec.get("play_count")),                        # play_count
        _safe_int(rec.get("digg_count")),                        # digg_count
        _safe_int(rec.get("comment_count")),                     # comment_count
        _safe_int(rec.get("share_count")),                       # share_count
        _safe_int(rec.get("collect_count")),                     # collect_count
        rec.get("music_title"),                                # music_title
        _clip(rec.get("music_author"), 255),                   # music_author
        rec.get("video_url"),                                  # video_url
        rec.get("region"),                                     # region
        rec.get("share_url"),                                  # share_url
        rec.get("desc_language"),                              # desc_language
        str(rec.get("author_uid") or "") or None,                # author_uid
        _safe_int(rec.get("author_following_count")),            # author_following_count
        _safe_int(rec.get("author_verification_type")),          # author_verification_type
        rec.get("author_signature"),                            # author_signature
        rec.get("author_region"),                               # author_region
        _safe_int(rec.get("download_count")),                    # download_count
        _safe_int(rec.get("forward_count")),                     # forward_count
        _safe_int(rec.get("repost_count")),                      # repost_count
        rec.get("is_delete") if isinstance(rec.get("is_delete"), bool) else None,           # is_delete
        rec.get("is_prohibited") if isinstance(rec.get("is_prohibited"), bool) else None,   # is_prohibited
        _safe_int(rec.get("private_status")),                    # private_status
        rec.get("allow_comment") if isinstance(rec.get("allow_comment"), bool) else None,   # allow_comment
        rec.get("allow_share") if isinstance(rec.get("allow_share"), bool) else None,       # allow_share
        Json(rec.get("hashtags") or []),                                                    # hashtags (JSONB)
        _clip(rec.get("keyword_group") or rec.get("group"), 255),                           # keyword_group
    )


# Fields BaiduVideo/scraper/posts.py (evaluate_item) derives on top of what it
# read from the Haokan page. Everything else in a record (lang, snippet, found_via,
# ...) is "raw" and goes into raw_data (JSONB), mirroring
# BaiduVideo/utils/baidu_video_db_insert.py's DERIVED_FIELDS.
_BV_DERIVED_FIELDS = frozenset({
    "posted_time", "posted_time_precision", "collected_time", "keyword_used",
    "category", "Platform", "keywords_matched", "categories_matched",
    "redirect_url", "duration_seconds",
})


def _bv_first(rec: Dict, *keys: str) -> Optional[Any]:
    """First present, non-empty value among candidate field names."""
    for k in keys:
        v = rec.get(k)
        if v not in (None, "", []):
            return v
    return None


def _bv_num(value: Any) -> Optional[float]:
    """Metric coercion that returns None (never 0) for missing/unparseable
    values; handles Baidu's 万 (1e4) / 亿 (1e8) and K/M suffixes."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    s = str(value).strip().replace(",", "").replace("，", "").replace(" ", "")
    if not s:
        return None
    mult = 1
    for suffix, m in (("亿", 10 ** 8), ("万", 10 ** 4), ("w", 10 ** 4), ("W", 10 ** 4),
                      ("k", 1000), ("K", 1000), ("m", 10 ** 6), ("M", 10 ** 6)):
        if s.endswith(suffix):
            s, mult = s[: -len(suffix)], m
            break
    try:
        return float(s) * mult
    except ValueError:
        return None


def _bv_int(value: Any) -> Optional[int]:
    n = _bv_num(value)
    return int(round(n)) if n is not None else None


def _bv_duration_seconds(value: Any) -> Optional[int]:
    """'30:28' -> 1828, '1:02:03' -> 3723; None if unparseable."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    parts = str(value).strip().split(":")
    if not 2 <= len(parts) <= 3 or not all(p.strip().isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    if len(nums) == 2:
        nums = [0] + nums
    h, m, sec = nums
    if m >= 60 or sec >= 60:
        return None
    return h * 3600 + m * 60 + sec


def _bv_clean(value: Any) -> Any:
    """Postgres rejects NUL (0x00) in text/JSONB; strip it recursively."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {k: _bv_clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_bv_clean(v) for v in value]
    return value


def _bv_clip(value: Any, limit: int) -> Optional[str]:
    if value is None:
        return None
    return str(_bv_clean(value))[:limit]


def _bv_list(value: Any) -> List[str]:
    seen, out = set(), []
    for v in (value if isinstance(value, list) else [value]):
        if v and v not in seen:
            seen.add(v)
            out.append(str(_bv_clean(v)))
    return out


def _baidu_video_row(r: Dict, rec: Dict) -> tuple:
    """
    BaiduVideo/data/baidu_video_posts.jsonl (the scraper's archive of rows its
    own DB upsert accepted; merged by main.py's _baidu_video_worker) holds the
    scraper's post dict (title, url, viewCount, publishedDate, source, ... plus
    its derived fields; the Playwright scraper never sets displayedUrl, redirect_url,
    likes/comments/shares, score or position, so those stay NULL). Maps it onto the
    baidu_video_posts columns the same way BaiduVideo/utils/
    baidu_video_db_insert.py's build_row() does — reads straight from the raw
    record `rec`, like _tiktok_row()/_mastodon_row() above.

    Missing metrics stay NULL (never 0). video_url is UNIQUE, and the scraper
    already upserted these rows itself, so this table uses ON CONFLICT DO
    NOTHING (this stage only back-fills rows the scraper's DB write missed;
    it must not overwrite fresher values or the translation columns).
    id, created_at, embedding and text_search are DB-managed and left out.
    """
    url = _bv_first(rec, "url", "videoUrl", "link")
    duration = _bv_first(rec, "duration")
    keywords = _bv_list(rec.get("keywords_matched") or [rec.get("keyword_used")])
    categories = _bv_list(rec.get("categories_matched") or [rec.get("category")])
    posted = _parse_dt(rec.get("posted_time"), "%Y-%m-%d %H:%M:%S")
    raw = {k: v for k, v in rec.items() if k not in _BV_DERIVED_FIELDS}
    return (
        _bv_clean(url),                                                          # video_url
        _bv_clean(rec.get("redirect_url")),                                      # redirect_url
        _bv_clean(rec.get("title")),                                             # title
        _bv_clean(rec.get("displayedUrl")),                                      # displayed_url
        _bv_clip(rec.get("domain"), 255),                                        # domain
        _bv_clip(rec.get("source"), 255),                                        # source
        _bv_clip(_bv_first(rec, "author", "authorName", "uploader"), 255),       # author
        _bv_clean(rec.get("thumbnail")),                                         # thumbnail
        _bv_clip(duration, 50),                                                  # duration
        _bv_duration_seconds(duration),                                          # duration_seconds
        _bv_int(rec.get("position")),                                            # position
        _bv_num(rec.get("score")),                                               # score
        _bv_int(_bv_first(rec, "viewCount", "views")),                           # view_count
        _bv_int(_bv_first(rec, "likes", "likeCount")),                           # likes
        _bv_int(_bv_first(rec, "commentCount", "comments")),                     # comment_count
        _bv_int(_bv_first(rec, "shareCount", "shares")),                         # share_count
        _bv_clip(rec.get("keyword_used") or (keywords[0] if keywords else None), 255),   # keyword_used
        _bv_clip(rec.get("category") or (categories[0] if categories else None), 255),   # category
        keywords,                                                                # keywords_matched
        categories,                                                              # categories_matched
        _bv_clip(_bv_first(rec, "publishedDate", "publishTime"), 50),            # published_date
        posted,                                                                  # posted_time
        _bv_clip(rec.get("posted_time_precision"), 10) if posted else None,      # posted_time_precision
        _parse_dt(rec.get("collected_time"), "%Y-%m-%d %H:%M:%S")
            or datetime.now(timezone.utc).isoformat(),                           # collected_time (NOT NULL)
        datetime.now(timezone.utc).isoformat(),                                  # last_seen_time
        _bv_clip(rec.get("Platform") or "Baidu Video", 50),                      # platform (NOT NULL)
        Json(_bv_clean(raw), dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str)),  # raw_data
    )


# ─── Baidu Image ──────────────────────────────────────────────────────────────
# Same window as BaiduImage/src/db.py's DEDUP_WINDOW_HOURS (.env DEDUP_WINDOW_HOURS).
_BAIDU_IMAGE_DEDUP_WINDOW = timedelta(hours=24)

_BAIDU_IMAGE_COLUMNS = [
    "run_id", "image_hash", "image_url", "thumb_url", "middle_url", "hover_url",
    "source_page_url", "source_page_title", "source_site", "image_type", "width",
    "height", "keyword_original", "keyword_chinese", "category", "posted_time",
    "local_path", "collected_time", "platform", "raw_data",
]


def _baidu_image_naive_utc(value: Any) -> Optional[datetime]:
    """ISO 8601 str/datetime -> naive UTC datetime (None if empty/unparseable).
    baidu_images.posted_time / collected_time are TIMESTAMP WITHOUT TIME ZONE
    holding UTC (same convention as BaiduImage/push_to_db.py's to_naive_utc);
    a naive input is taken to be UTC already."""
    if not value:
        return None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _baidu_image_drop_stored(records: List[Dict]) -> List[Dict]:
    """output/BaiduImage/baidu_images.json holds the images of this cycle's scrape
    summaries, and BaiduImage/push_to_db.py (which main.py runs right after the
    scrape) has ALREADY stored them in baidu_images with a 24h dedup — and
    baidu_images has no unique key besides its serial id, so a plain insert here
    (even ON CONFLICT DO NOTHING) would store every image a second time. Keep only
    the records that are genuinely missing: no row with the same image_hash exists
    within 24h before the record's collected_time. A record push_to_db.py stored
    is found as its own row; one it skipped as a 24h duplicate is found as the
    earlier sighting; one it never got to push (DB down, push killed) is kept and
    back-filled here. If the database cannot be queried NOTHING is inserted (the
    next cycle retries) — inserting unchecked would duplicate everything."""
    hashes = {str(r.get("image_hash")) for r in records if isinstance(r, dict) and r.get("image_hash")}
    if not hashes:
        return []
    times = [t for t in (_baidu_image_naive_utc(r.get("collected_time")) for r in records
                         if isinstance(r, dict)) if t]
    cutoff = (min(times) if times else datetime.now(timezone.utc).replace(tzinfo=None)) - _BAIDU_IMAGE_DEDUP_WINDOW

    stored: set = set()
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                wanted = sorted(hashes)
                for i in range(0, len(wanted), 5000):
                    cur.execute(
                        "SELECT DISTINCT image_hash FROM baidu_images "
                        "WHERE image_hash = ANY(%s) AND collected_time >= %s",
                        (wanted[i:i + 5000], cutoff),
                    )
                    stored.update(str(h).strip() for (h,) in cur.fetchall())
        finally:
            conn.close()
    except Exception as e:
        print(f"  [WARN] baidu_image: could not check baidu_images for already-stored images "
              f"({type(e).__name__}: {str(e).splitlines()[0][:150]}) - skipping the back-fill this run")
        return []

    kept = [r for r in records if isinstance(r, dict) and r.get("image_hash")
            and str(r["image_hash"]) not in stored]
    print(f"  Loaded {len(records):5d} records, {len(records) - len(kept):5d} already stored in "
          f"baidu_images -> {len(kept)} to back-fill")
    return kept


def _baidu_image_row(r: Dict, rec: Dict) -> tuple:
    """
    One image sighting from BaiduImage/run.py's summary (src/baidu_client.py
    build_record()), mapped onto the baidu_images columns the same way
    BaiduImage/src/db.py's insert_images() does — reads straight from the raw
    record `rec`, like _baidu_video_row() above. Missing values stay NULL.

    id, created_at, embedding, text_search, language, detected_language and
    translated_source_page_title are DB-managed and left out. raw_data is {} like
    push_to_db.py stores it (run.py drops the raw acjson item from its summary).
    """
    try:
        run_id = str(uuid.UUID(str(rec.get("run_id"))))
    except (ValueError, TypeError):
        run_id = None
    return (
        run_id,                                                                  # run_id
        _bv_clip(rec.get("image_hash"), 40),                                     # image_hash (NOT NULL, CHAR(40))
        _bv_clean(rec.get("image_url")),                                         # image_url
        _bv_clean(rec.get("thumb_url")),                                         # thumb_url
        _bv_clean(rec.get("middle_url")),                                        # middle_url
        _bv_clean(rec.get("hover_url")),                                         # hover_url
        _bv_clean(rec.get("source_page_url")),                                   # source_page_url
        _bv_clean(rec.get("source_page_title")),                                 # source_page_title
        _bv_clip(rec.get("source_site"), 255),                                   # source_site
        _bv_clip(rec.get("image_type"), 20),                                     # image_type
        _bv_int(rec.get("width")),                                               # width
        _bv_int(rec.get("height")),                                              # height
        _bv_clip(rec.get("keyword_original"), 255),                              # keyword_original
        _bv_clip(rec.get("keyword_chinese"), 255),                               # keyword_chinese
        _bv_clip(rec.get("category"), 255),                                      # category
        _baidu_image_naive_utc(rec.get("posted_time")),                          # posted_time
        _bv_clean(rec.get("local_path")),                                        # local_path
        _baidu_image_naive_utc(rec.get("collected_time"))
            or datetime.now(timezone.utc).replace(tzinfo=None),                  # collected_time (NOT NULL)
        _bv_clip(rec.get("platform") or "Baidu Images", 50),                     # platform (NOT NULL)
        Json(_bv_clean(rec.get("raw_data") or {}),
             dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str)),    # raw_data
    )


# ─── Baidu Tieba ──────────────────────────────────────────────────────────────
_BAIDU_TIEBA_COLUMNS = [
    "post_url", "forum", "author_name", "author_url", "is_verified", "title", "content",
    "keyword_used", "category", "like_count", "reply_count", "posted_time",
    "collected_time", "platform", "raw_data", "tid", "pid", "forum_id", "author_id",
    "engagement_score", "collection_filter", "log_month", "run_id",
]


def _baidu_tieba_dt(value: Any) -> Optional[datetime]:
    """Same formats as BaiduTieba/utils/baidu_tieba_db_insert.py _parse_posted_time():
    naive scraper-host LOCAL time, stored as-is (timestamp without time zone)."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


def _baidu_tieba_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    if value in (None, ""):
        return default
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return default


def _baidu_tieba_row(r: Dict, rec: Dict) -> tuple:
    """
    One post from BaiduTieba/data/YYYY-MM/baidu_tieba_posts.json (the scraper's own
    append-only file; merged by main.py's _baidu_tieba_worker), mapped onto the
    baidu_tieba_posts columns exactly the way BaiduTieba/utils/baidu_tieba_db_insert.py
    _build_params() does, so a back-filled row is identical to one the scraper stored
    itself — reads straight from the raw record `rec`, like _baidu_video_row() above.

    post_url is UNIQUE and the scraper already upserted these rows (refreshing the
    like/reply counts on every re-sighting), so this table uses ON CONFLICT DO NOTHING:
    this stage only back-fills posts the scraper's DB write missed and must not
    overwrite its fresher counts or the translation/embedding columns. id, created_at,
    embedding, text_search, language, detected_language and translated_title/content are
    DB-managed and left out.
    """
    collected = _baidu_tieba_dt(_bv_first(rec, "collected_time", "collectedTime")) or datetime.now()
    return (
        _bv_clean(_bv_first(rec, "url", "post_url", "postUrl", "link")),                  # post_url
        _bv_clip(_bv_first(rec, "forum", "forumName", "forum_name"), 255),                # forum
        _bv_clip(_bv_first(rec, "authorName", "author_name", "author", "nickname"), 255), # author_name
        _bv_clean(_bv_first(rec, "authorUrl", "author_url", "authorProfileUrl")),         # author_url
        bool(_bv_first(rec, "isVerified", "is_verified")),                                # is_verified
        _bv_clean(rec.get("title")),                                                      # title
        _bv_clean(_bv_first(rec, "content", "text")),                                     # content
        _bv_clip(rec.get("keyword_used") or rec.get("searchTerm"), 255),                  # keyword_used
        _bv_clip(rec.get("category"), 255),                                               # category
        _baidu_tieba_int(_bv_first(rec, "likeCount", "like_count", "likes"), 0),          # like_count
        _baidu_tieba_int(_bv_first(rec, "replyCount", "reply_count", "replies", "commentCount"), 0),  # reply_count
        _baidu_tieba_dt(_bv_first(rec, "posted_time", "postedTime")),                     # posted_time
        collected,                                                                        # collected_time
        _bv_clip(_bv_first(rec, "Platform", "platform") or "Baidu Tieba", 50),            # platform
        Json(_bv_clean(rec), dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str)),  # raw_data
        _baidu_tieba_int(rec.get("tid")),                                                 # tid
        _baidu_tieba_int(rec.get("pid")),                                                 # pid
        _baidu_tieba_int(rec.get("forum_id")),                                            # forum_id
        _baidu_tieba_int(rec.get("author_id")),                                           # author_id
        _baidu_tieba_int(rec.get("engagement_score")),                                    # engagement_score
        _bv_clean(rec.get("collection_filter")),                                          # collection_filter
        _bv_clip(rec.get("log_month") or collected.strftime("%Y-%m"), 7),                 # log_month
        _bv_clip(rec.get("run_id"), 16),                                                  # run_id
    )


# ─── X (x-crawler) ──────────────────────────────────────────────────
_X_CRAWLER_COLUMNS = [
    "tweet_id", "post_url", "keyword", "content_type", "author_username", "author_name",
    "author_url", "text", "language", "hashtags", "mentions", "external_links",
    "attachments", "is_video", "like_count", "retweet_count", "reply_count",
    "impression_count", "bookmark_count", "is_reply", "parent_tweet_id", "posted_at",
    "scraped_at", "entities", "conversation_id", "raw_json",
    "author_id", "author_profile_picture", "is_verified", "quote_count", "is_ad",
    "referenced_tweet_id", "referenced_full_text", "referenced_author_id",
]
_X_STATUS_ID_RE = re.compile(r"/status/(\d+)")
_X_INT_MAX = 2_147_483_647  # x-crawler/storage/database.py _cnt() caps counters at this


def _x_crawler_sources(rec: Dict) -> List[Dict]:
    return [s for s in (rec.get("sources") or []) if isinstance(s, dict)]


def _x_crawler_keyword(rec: Dict) -> Optional[str]:
    kw = next((s for s in _x_crawler_sources(rec) if s.get("type") == "keyword"), None)
    return str(kw.get("value") or "") or None if kw else None


def _x_crawler_reply_info(rec: Dict) -> tuple:
    """(is_reply, parent_tweet_id, conversation_id, content_type) — the same rules as
    x-crawler/storage/database.py to_row(): the API's in_reply_to_id / conversation_id
    when present, else the root post taken from the "reply" source's status url."""
    reply_src = next((s for s in _x_crawler_sources(rec) if s.get("type") == "reply"), None)
    parent = rec.get("in_reply_to_id")
    conv = rec.get("conversation_id")
    if reply_src:
        m = _X_STATUS_ID_RE.search(str(reply_src.get("value") or ""))
        root = m.group(1) if m else None
        parent = parent or root
        conv = conv or root
    is_reply = bool(parent) or bool(reply_src)
    if is_reply:
        ctype = "reply"
    elif rec.get("is_repost"):
        ctype = "repost"
    else:
        ctype = "post"
    return is_reply, (str(parent) if parent else None), (str(conv) if conv else None), ctype


def _x_crawler_cnt(value: Any) -> Optional[int]:
    n = _safe_int(value)
    return None if n is None else min(n, _X_INT_MAX)


def _x_crawler_row(r: Dict, rec: Dict) -> tuple:
    """
    One tweet (post, reply or repost) from output/x-crawler/x_posts.json — the
    normalized records x-crawler/processing/normalizer.py writes to its exports, merged
    by main.py's _x_crawler_worker — mapped onto the x_posts columns exactly the way
    x-crawler/storage/database.py to_row() does, so a back-filled row is identical to
    one the scraper stored itself. Reads straight from the raw record `rec`.

    tweet_id is the PRIMARY KEY and the scraper already upserted these rows (refreshing
    counts, last_seen_at and the availability flags on every re-sighting), so this table
    uses ON CONFLICT DO NOTHING: this stage only back-fills tweets the scraper's DB write
    missed and must not overwrite its fresher data or the translated_text / embedding
    columns. first_seen_at / last_seen_at / is_deleted / availability_status / created_at /
    updated_at (DB defaults) and embedding, text_search, detected_language,
    translated_text (added by db_scripts/x_posts_schema.sql / translation/run.py) are left out.
    """
    is_reply, parent, conv, ctype = _x_crawler_reply_info(rec)
    username = _bv_clean(rec.get("author_username"))
    hashtags = rec.get("hashtags") or []
    mentions = rec.get("mentions") or []
    urls     = rec.get("urls") or []
    jdumps   = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    return (
        str(rec["id"]),                                                         # tweet_id
        _bv_clean(rec.get("url")),                                              # post_url
        _bv_clean(_x_crawler_keyword(rec)),                                     # keyword
        ctype,                                                                  # content_type
        username,                                                               # author_username
        _bv_clean(rec.get("author_name")),                                      # author_name
        f"https://x.com/{username}" if username else None,                      # author_url
        _bv_clean(rec.get("text")),                                             # text
        _bv_clean(rec.get("lang")),                                             # language
        Json(_bv_clean(hashtags), dumps=jdumps),                                # hashtags
        Json(_bv_clean(mentions), dumps=jdumps),                                # mentions
        Json(_bv_clean(urls), dumps=jdumps),                                    # external_links
        Json(_bv_clean(rec.get("media") or []), dumps=jdumps),                  # attachments
        bool(rec.get("has_video")),                                             # is_video
        _x_crawler_cnt(rec.get("likes_count")),                                 # like_count
        _x_crawler_cnt(rec.get("reposts_count")),                               # retweet_count
        _x_crawler_cnt(rec.get("replies_count")),                               # reply_count
        _x_crawler_cnt(rec.get("views_count")),                                 # impression_count
        _x_crawler_cnt(rec.get("bookmarks_count")),                             # bookmark_count
        is_reply,                                                               # is_reply
        parent,                                                                 # parent_tweet_id
        r["created_at_utc"],                                                    # posted_at
        r["scraped_at"],                                                        # scraped_at
        Json({"hashtags": _bv_clean(hashtags), "mentions": _bv_clean(mentions),
              "urls": _bv_clean(urls),
              "media_urls": _bv_clean(rec.get("media_urls") or [])}, dumps=jdumps),  # entities
        conv,                                                                   # conversation_id
        Json(_bv_clean(rec), dumps=jdumps),                                     # raw_json
        _bv_clean(rec.get("author_id")),                                        # author_id
        _bv_clean(rec.get("author_profile_picture") or rec.get("author_avatar")),  # author_profile_picture
        rec.get("is_verified"),                                                 # is_verified
        _x_crawler_cnt(rec.get("quotes_count")),                                # quote_count
        rec.get("is_ad"),                                                       # is_ad
        _bv_clean(rec.get("referenced_tweet_id") or rec.get("quoted_tweet_id")),  # referenced_tweet_id
        _bv_clean(rec.get("referenced_full_text")),                             # referenced_full_text
        _bv_clean(rec.get("referenced_author_id")),                             # referenced_author_id
    )


# ─── Weibo ──────────────────────────────────────────────────────────
_WEIBO_COLUMNS = [
    "weibo_id", "bid", "keyword", "author_id", "author_name", "author_profile_url",
    "post_url", "text", "posted_at", "source", "forwarded", "video_url", "pics",
    "topics", "at_users", "retweet_id", "reposts_count", "comments_count",
    "attitudes_count", "location", "scraped_at", "raw_json",
]
_WEIBO_TZ = timezone(timedelta(hours=8))  # China Standard Time (no DST): Weibo's own post times
_WEIBO_INT_MAX = 2_147_483_647            # weibo_posts counters are INTEGER


def _weibo_id(rec: Dict) -> Optional[str]:
    """Same key as Weibo/src/storage.py _get_post_id(): weiboId, falling back to id."""
    v = rec.get("weiboId") or rec.get("id")
    return str(v) if v else None


def _weibo_int(value: Any) -> Optional[int]:
    n = _safe_int(value)
    return None if n is None else max(min(n, _WEIBO_INT_MAX), -_WEIBO_INT_MAX)


def _weibo_posted_at(rec: Dict) -> Optional[datetime]:
    """postedAt / created_at ("2026-09-13 21:14") carries no timezone marker; it is China
    Standard Time (Weibo/scripts/backfill_posts_to_db.py _parse_posted_at()). Returns an
    aware datetime, stored in the timestamptz column."""
    value = rec.get("postedAt") or rec.get("created_at")
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=_WEIBO_TZ)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=_WEIBO_TZ)
    except ValueError:
        return None


def _weibo_scraped_at(rec: Dict) -> Optional[datetime]:
    """_fetchedAt / processedAt are ISO 8601 UTC strings with a 'Z' suffix."""
    value = rec.get("_fetchedAt") or rec.get("processedAt")
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _weibo_row(r: Dict, rec: Dict) -> tuple:
    """
    One post from output/Weibo/weibo_posts.json — the lines of Weibo/output/output.jsonl
    (the Apify Weibo Scraper actor's items plus _sourceKeyword/_fetchedAt, deduped by
    weiboId) merged by main.py's _weibo_worker — mapped onto the weibo_posts columns
    exactly the way Weibo/scripts/backfill_posts_to_db.py build_post_params() does (field
    mapping table in Weibo/README.md), so a row loaded here is identical to one that
    script would insert. Reads straight from the raw record `rec`.

    The scraper never writes weibo_posts itself, so this stage IS the loader; weibo_id is
    UNIQUE, and the table uses ON CONFLICT DO NOTHING so re-reading the same posts every
    cycle never overwrites the translated_text / embedding columns. id / inserted_at (DB
    defaults) and embedding, text_search, detected_language, translated_text (added by
    db_scripts/weibo_schema.sql / translation/run.py) are left out.
    """
    jdumps = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    return (
        _weibo_id(rec),                                                           # weibo_id
        _bv_clean(rec.get("bid")),                                                # bid
        _bv_clean(rec.get("_sourceKeyword")),                                     # keyword
        _bv_clean(str(rec.get("userId") or rec.get("user_id") or "") or None),    # author_id
        _bv_clean(rec.get("screenName") or rec.get("userName") or rec.get("screen_name")),  # author_name
        _bv_clean(rec.get("userPageUrl")),                                        # author_profile_url
        _bv_clean(rec.get("weiboPageUrl")),                                       # post_url
        _bv_clean(rec.get("text")),                                               # text
        _weibo_posted_at(rec),                                                    # posted_at
        _bv_clean(rec.get("source")),                                             # source
        rec.get("forwarded") if isinstance(rec.get("forwarded"), bool) else None, # forwarded
        _bv_clean(rec.get("videoUrl") or rec.get("video_url")),                   # video_url
        Json(_bv_clean(rec.get("pics") or []), dumps=jdumps),                     # pics
        Json(_bv_clean(rec.get("topics") or []), dumps=jdumps),                   # topics
        Json(_bv_clean(rec.get("atUsers") or []), dumps=jdumps),                  # at_users
        _bv_clean(str(rec.get("retweetId") or rec.get("retweet_id") or "") or None),  # retweet_id
        _weibo_int(rec.get("reposts_count") or rec.get("repostCount")),           # reposts_count
        _weibo_int(rec.get("comments_count") or rec.get("commentCount")),         # comments_count
        _weibo_int(rec.get("attitudes_count") or rec.get("attitudeCount")),       # attitudes_count
        _bv_clean(rec.get("location")),                                           # location
        _weibo_scraped_at(rec),                                                   # scraped_at
        Json(_bv_clean(rec), dumps=jdumps),                                       # raw_json
    )


# ─── ChirpWire ──────────────────────────────────────────────────────
_CHIRPWIRE_COLUMNS = [
    "post_id", "thread_url", "author_handle", "author_name", "author_profile_url",
    "post_text", "hashtags", "media", "relative_time_text", "posted_at", "fetched_at",
    "hashtag_queried", "raw_html",
]
# ChirpWire/scripts/backfill_posts_to_db.py _author_profile_url(): the first link inside
# <div class="post-username"> of the record's own raw_html (checked identical to the
# BeautifulSoup selector ".post-username a[href]" on every stored record).
_CHIRPWIRE_PROFILE_RE = re.compile(r'class="post-username"[^>]*>.*?<a\b[^>]*?\bhref="([^"]*)"', re.S)


def _chirpwire_profile_url(rec: Dict) -> Optional[str]:
    explicit = rec.get("author_profile_url")
    if explicit:
        return str(explicit)
    m = _CHIRPWIRE_PROFILE_RE.search(rec.get("raw_html") or "")
    return m.group(1) if m else None


def _chirpwire_dt(value: Any) -> Optional[datetime]:
    """estimated_time_utc / fetched_at: ISO 8601 with an explicit UTC offset."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _chirpwire_row(r: Dict, rec: Dict) -> tuple:
    """
    One post from output/ChirpWire/chirpwire_posts.json — the lines of
    ChirpWire/output/output.jsonl (ChirpWire/chirpwire_collector/parser.py ParsedPost +
    hashtag_queried + fetched_at), merged by main.py's _chirpwire_worker with one record per
    post_id (the hashtag that found a post first wins, exactly like the table's UNIQUE
    post_id) — mapped onto the chirpwire_posts columns the way
    ChirpWire/scripts/backfill_posts_to_db.py _to_row() does (field mapping table in
    ChirpWire/README.md). Reads straight from the raw record `rec`.

    The scraper never writes chirpwire_posts itself, so this stage IS the loader;
    chirpwire_posts.post_id is UNIQUE and the table uses ON CONFLICT DO NOTHING so
    re-reading the same post every cycle never overwrites its translated_post_text /
    embedding. id (DB default), comments_count / likes_count / reposts_count (the site never
    exposes them: always NULL) and embedding, text_search, detected_language,
    translated_post_text (added by db_scripts/chirpwire_schema.sql / translation/run.py) are
    left out. posted_at is only approximate (relative text anchored to fetch time).
    """
    jdumps = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    return (
        _bv_clean(str(rec.get("post_id") or "") or None),                         # post_id
        _bv_clean(rec.get("thread_url")),                                         # thread_url
        _bv_clean(rec.get("author_handle")),                                      # author_handle
        _bv_clean(rec.get("author_name")),                                        # author_name
        _bv_clean(_chirpwire_profile_url(rec)),                                   # author_profile_url
        _bv_clean(rec.get("text")),                                               # post_text
        Json(_bv_clean(rec.get("hashtags") or []), dumps=jdumps),                 # hashtags
        Json(_bv_clean(rec.get("media") or []), dumps=jdumps),                    # media
        _bv_clean(rec.get("relative_time_text")),                                 # relative_time_text
        _chirpwire_dt(rec.get("estimated_time_utc")),                             # posted_at
        _chirpwire_dt(rec.get("fetched_at")),                                     # fetched_at
        _bv_clean(rec.get("hashtag_queried")),                                    # hashtag_queried
        _bv_clean(rec.get("raw_html")),                                           # raw_html
    )


# ─── Discord (discord_scraper/ Playwright keyword scraper) ─────────
# Columns of discord_posts in the order _discord_row() returns them. id (DB default), the
# translation/embedding/search columns (db_scripts/discord_schema.sql, translation/run.py) are
# left out of the insert.
_DISCORD_COLUMNS = [
    "message_id", "is_matched", "keyword_used", "author", "server_id", "server_name",
    "channel_id", "channel_name", "url", "content", "timestamp", "collected_time",
    "raw_json", "kind", "parent_channel_id", "matched", "attachments", "embed_count",
]


def _discord_aware_utc(value: Any) -> Optional[datetime]:
    """ISO 8601 (with an explicit offset, or naive = UTC) -> timezone-aware UTC datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _discord_row(r: Dict, rec: Dict) -> tuple:
    """
    One message from output/discord_scraper/discord_posts.json — a record of
    discord_scraper/output/YYYY-MM/run_<ts>.json (discord_scraper/dscrape/output.py make_record():
    server/channel ids + names, kind text|forum_post|thread, parent_channel_id, message_id, author,
    timestamp, url, content, matched {keyword group: [matched phrases]}, attachments [urls],
    embed_count) plus collected_at (the run's generated_at, stamped by main.py's merge) — mapped
    onto the existing discord_posts columns (the table the earlier Discord scraper filled):

      * timestamp      the message time as a NAIVE UTC wall clock (the column is `timestamp without
                       time zone` and holds UTC message times).
      * collected_time the run's time as a NAIVE IST wall clock — the backend reads
                       discord_posts.collected_time as IST (discord_statistics_service.py).
      * keyword_used   the matched keyword GROUP names of config/keywords.json, comma separated
                       (the statistics split it on ','); NULL when nothing matched
                       (config matched_only=false). is_matched = at least one group matched.
      * raw_json       the whole raw record.

    discord_posts.message_id is UNIQUE (and so is (message_id, keyword_used)), the table uses
    ON CONFLICT DO NOTHING, so a re-read message never overwrites its translated_content /
    embedding. The scraper never writes the database: this stage IS the loader.
    """
    jdumps = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    matched = rec.get("matched") if isinstance(rec.get("matched"), dict) else {}
    groups = []
    for g in matched:
        g = str(g).strip().replace(",", " ")
        if g and g not in groups:
            groups.append(g)
    msg_utc = _discord_aware_utc(rec.get("timestamp"))
    run_utc = _discord_aware_utc(rec.get("collected_at")) or datetime.now(timezone.utc)
    atts = [str(u) for u in (rec.get("attachments") or []) if u]
    try:
        embeds = int(rec.get("embed_count") or 0)
    except (TypeError, ValueError):
        embeds = 0
    return (
        _bv_clean(str(rec.get("message_id") or "") or None),                       # message_id
        bool(groups),                                                              # is_matched
        _bv_clean(",".join(groups) or None),                                       # keyword_used
        _bv_clean(rec.get("author")),                                              # author
        _bv_clean(str(rec.get("server_id") or "") or None),                        # server_id
        _bv_clean(rec.get("server_name")),                                         # server_name
        _bv_clean(str(rec.get("channel_id") or "") or None),                       # channel_id
        _bv_clean(rec.get("channel_name")),                                        # channel_name
        _bv_clean(rec.get("url")),                                                 # url
        _bv_clean(rec.get("content")),                                             # content
        msg_utc.replace(tzinfo=None) if msg_utc else None,                         # timestamp (naive UTC)
        (run_utc + IST_OFFSET).replace(tzinfo=None),                               # collected_time (naive IST)
        Json(_bv_clean(rec), dumps=jdumps),                                        # raw_json
        _bv_clean(rec.get("kind")),                                                # kind
        _bv_clean(str(rec.get("parent_channel_id") or "") or None),                # parent_channel_id
        Json(_bv_clean(matched), dumps=jdumps),                                    # matched
        Json(_bv_clean(atts), dumps=jdumps),                                       # attachments
        embeds,                                                                    # embed_count
    )


# ─── WeChat (WeChat/ Apify wechat-articles-scraper) ───────────────
_WECHAT_COLUMNS = [
    "article_key", "title", "summary", "content_text", "content_markdown",
    "keyword", "account_name", "account_wechat_id", "account_id",
    "account_description", "account_avatar_url", "account_verified",
    "author", "article_url", "permanent_url", "cover_url", "read_more_url",
    "biz", "message_id", "index_in_message", "sn",
    "ip_region", "hashtags", "topics", "images", "links",
    "image_count", "link_count", "video_count", "character_count",
    "is_original", "is_paid", "published_at", "scraped_at", "raw_json",
]


def _wechat_clean_highlights(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).replace("\ue40a", "").replace("\ue40b", "").strip()
    return _bv_clean(s) if s else None


def _wechat_article_key(rec: Dict) -> Optional[str]:
    val = rec.get("articleKey")
    if val:
        return "articleKey:" + str(val).strip().lower()
    biz = str(rec.get("biz") or "").strip().lower()
    mid = str(rec.get("messageId") or rec.get("mid") or "").strip().lower()
    idx = str(rec.get("indexInMessage") or rec.get("idx") or "").strip().lower()
    if biz and mid:
        return f"wechat:{biz}|{mid}|{idx}"
    url = rec.get("permanentUrl") or rec.get("articleUrl") or rec.get("url")
    if url:
        return "url:" + str(url).strip().lower()
    return None


def _wechat_row(r: Dict, rec: Dict) -> tuple:
    jdumps = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    kw = rec.get("query") or rec.get("keyword")
    if not kw:
        batch_kws = (rec.get("_pipeline") or {}).get("batchKeywords") or []
        if len(batch_kws) == 1:
            kw = batch_kws[0]
    idx_msg = _safe_int(rec.get("indexInMessage"))
    return (
        _wechat_article_key(rec),
        _wechat_clean_highlights(rec.get("title")),
        _wechat_clean_highlights(rec.get("summary")),
        _wechat_clean_highlights(rec.get("contentText")),
        _bv_clean(rec.get("contentMarkdown")),
        _bv_clean(kw),
        _bv_clean(rec.get("accountName")),
        _bv_clean(rec.get("accountWeChatId")),
        _bv_clean(rec.get("accountId")),
        _bv_clean(rec.get("accountDescription")),
        _bv_clean(rec.get("accountAvatarUrl")),
        rec.get("accountVerified") if isinstance(rec.get("accountVerified"), bool) else None,
        _bv_clean(rec.get("author")),
        _bv_clean(rec.get("articleUrl") or rec.get("permanentUrl")),
        _bv_clean(rec.get("permanentUrl")),
        _bv_clean(rec.get("coverUrl")),
        _bv_clean(rec.get("readMoreUrl")),
        _bv_clean(rec.get("biz")),
        _bv_clean(str(rec.get("messageId") or "") or None),
        idx_msg,
        _bv_clean(rec.get("sn")),
        Json(_bv_clean(rec.get("ipRegion")), dumps=jdumps) if rec.get("ipRegion") is not None else None,
        Json(_bv_clean(rec.get("hashtags") or []), dumps=jdumps),
        Json(_bv_clean(rec.get("topics") or []), dumps=jdumps),
        Json(_bv_clean(rec.get("images") or []), dumps=jdumps),
        Json(_bv_clean(rec.get("links") or []), dumps=jdumps),
        _safe_int(rec.get("imageCount")) or 0,
        _safe_int(rec.get("linkCount")) or 0,
        _safe_int(rec.get("videoCount")) or 0,
        _safe_int(rec.get("characterCount")) or 0,
        rec.get("isOriginal") if isinstance(rec.get("isOriginal"), bool) else None,
        rec.get("isPaid") if isinstance(rec.get("isPaid"), bool) else None,
        _chirpwire_dt(rec.get("publishedAt")),
        _chirpwire_dt(rec.get("scrapedAt")),
        Json(_bv_clean(rec), dumps=jdumps),
    )


# ─── KashmirFight (Matrix rooms via Element Desktop) ───────────────
_KASHMIRFIGHT_COLUMNS = [
    "dedupe_key", "room_id", "room_name", "username", "message_id", "message_content",
    "message_type", "posted_at", "time_text", "image_url", "video_url", "document_url",
    "source_url", "media_filename", "media_type", "file_size", "links", "local_path",
    "element_web_link", "element_app_link", "raw_data",
]


def _kashmirfight_dt(value: Any) -> Optional[datetime]:
    """timestamp: naive local-time ISO string ('2026-09-24T21:04:00'), or date only
    ('2026-09-24') when Element showed no time — stored as-is (timestamp without time zone)."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _kashmirfight_int(value: Any) -> Optional[int]:
    """file_size is an int for 107 of 482 messages, None for most, and (once) a string
    such as '1.2 MB' — only a clean integer is stored; the original stays in raw_data."""
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return None


def _kashmirfight_row(r: Dict, rec: Dict) -> tuple:
    """
    One Matrix message from output/kashmirfight/kashmirfight_posts.json — the records of
    kashmirfight/all_data.json (kashmirfight/src/storage.py, README "Structure"), merged by
    main.py's _kashmirfight_worker (one record per dedupe_key). Reads straight from the raw
    record `rec`; the column names are the record keys, except timestamp -> posted_at.

    The collector never writes the database, so this stage IS the loader; the table's UNIQUE
    key is dedupe_key and it uses ON CONFLICT DO NOTHING so re-reading the same messages every
    cycle never overwrites a row's translated_message_content / embedding. id (DB default),
    collected_at (DB default = load time) and language, detected_language,
    translated_message_content, embedding, text_search (added by db_scripts/kashmirfight_schema.sql
    / translation/run.py) are left out. The record's own numeric "id" is its position in the file
    (renumbered by the collector's clean-up) and is only kept inside raw_data.
    """
    jdumps = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    links = rec.get("links")
    return (
        _bv_clean(str(rec.get("dedupe_key") or "") or None),                      # dedupe_key
        _bv_clean(rec.get("room_id")),                                            # room_id
        _bv_clean(rec.get("room_name")),                                          # room_name
        _bv_clean(rec.get("username")),                                           # username
        _bv_clean(str(rec.get("message_id") or "") or None),                      # message_id
        _bv_clean(rec.get("message_content")),                                    # message_content
        _bv_clean(rec.get("message_type")),                                       # message_type
        _kashmirfight_dt(rec.get("timestamp")),                                   # posted_at
        _bv_clean(rec.get("time_text")),                                          # time_text
        _bv_clean(rec.get("image_url")),                                          # image_url
        _bv_clean(rec.get("video_url")),                                          # video_url
        _bv_clean(rec.get("document_url")),                                       # document_url
        _bv_clean(rec.get("source_url")),                                         # source_url
        _bv_clean(rec.get("media_filename")),                                     # media_filename
        _bv_clean(rec.get("media_type")),                                         # media_type
        _kashmirfight_int(rec.get("file_size")),                                  # file_size
        Json(_bv_clean(links if isinstance(links, list) else []), dumps=jdumps),  # links
        _bv_clean(rec.get("local_path")),                                         # local_path
        _bv_clean(rec.get("element_web_link")),                                   # element_web_link
        _bv_clean(rec.get("element_app_link")),                                   # element_app_link
        Json(_bv_clean(rec), dumps=jdumps),                                       # raw_data
    )


# ─── Rocket.Chat (REST API collection) ─────────────────────────────
_ROCKETCHAT_COLUMNS = [
    "message_id", "channel_id", "channel_name", "channel_url", "workspace_url", "text",
    "message_type", "author_user_id", "author_name", "author_username", "author_nickname",
    "author_bio", "author_profile_url", "attachments", "attachment_count", "research",
    "posted_at", "collected_at", "raw_data",
]


def _rocketchat_dt(value: Any) -> Optional[datetime]:
    """ts / collected_at: ISO 8601 with a trailing Z or an explicit UTC offset (a real UTC instant)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _rocketchat_row(r: Dict, rec: Dict) -> tuple:
    """
    One Rocket.Chat message from output/RocketChat/rocketchat_messages.json — a message of
    RocketChat/output/rocket_chat_research_data_last24h.json (rocketchat_data.py: message_id, text,
    timestamp, message_type, channel_id, channel_url, person{user_id, name, username, nickname, bio,
    profile_chat_url}, attachments, research) plus channel_name, workspace_url and collected_at added
    by main.py's _rocketchat_worker when it flattens channels -> messages. Reads straight from the
    raw record `rec`.

    The collector already writes most rows itself, so this stage is the safety-net loader; the
    table's UNIQUE key is message_id and it uses ON CONFLICT DO NOTHING so re-reading the same
    messages every cycle never overwrites a row's translated_text / embedding. id (DB default),
    run_id (set by the collector) and language, detected_language,
    translated_text, embedding, text_search (added by db_scripts/rocketchat_schema.sql /
    translation/run.py) are left out. message_type is Rocket.Chat's "t" (NULL for a regular
    message); text of system messages is empty.
    """
    jdumps = lambda o: json.dumps(o, ensure_ascii=False, default=str)
    person = rec.get("person") if isinstance(rec.get("person"), dict) else {}
    attachments = rec.get("attachments") if isinstance(rec.get("attachments"), list) else []
    research = rec.get("research") if isinstance(rec.get("research"), dict) else None
    return (
        _bv_clean(str(rec.get("message_id") or "") or None),                      # message_id
        _bv_clean(rec.get("channel_id")),                                         # channel_id
        _bv_clean(rec.get("channel_name")),                                       # channel_name
        _bv_clean(rec.get("channel_url")),                                        # channel_url
        _bv_clean(rec.get("workspace_url")),                                      # workspace_url
        _bv_clean(rec.get("text")),                                               # text
        _bv_clean(rec.get("message_type")),                                       # message_type
        _bv_clean(person.get("user_id")),                                         # author_user_id
        _bv_clean(person.get("name")),                                            # author_name
        _bv_clean(person.get("username")),                                        # author_username
        _bv_clean(person.get("nickname")),                                        # author_nickname
        _bv_clean(person.get("bio")),                                             # author_bio
        _bv_clean(person.get("profile_chat_url")),                                # author_profile_url
        Json(_bv_clean(attachments), dumps=jdumps),                               # attachments
        len(attachments),                                                         # attachment_count
        Json(_bv_clean(research), dumps=jdumps) if research is not None else None,  # research
        _rocketchat_dt(rec.get("timestamp")),                                     # posted_at
        _rocketchat_dt(rec.get("collected_at")) or datetime.now(timezone.utc),    # collected_at
        Json(_bv_clean(rec), dumps=jdumps),                                       # raw_data
    )


TABLE_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "facebook_posts": {
        "columns": ["url", "timestamp", "post_text", "reactions_count", "reactions",
                    "comments_count", "shares_count", "post_id", "author_id", "author_name",
                    "author_profile_url", "attachments_type", "attachments_url",
                    "attachments_captions", "posted_time", "scraped_at", "keywords", "is_verified"],
        # >>> CHANGED: was ("url",) with ON CONFLICT DO UPDATE, but the
        # live DB has no unique/exclusion constraint on facebook_posts.url
        # — Postgres rejected every batch with "no unique or exclusion
        # constraint matching the ON CONFLICT specification", which is why
        # facebook_posts showed 0 inserted despite errors=0 at the
        # record-build stage. None here makes build_insert_sql emit a
        # bare "ON CONFLICT DO NOTHING", which is valid regardless of
        # whether a constraint exists (same pattern already fixing
        # reddit_posts/instagram_posts/telegram_posts). If facebook_posts
        # gets a real unique constraint added later, change this back to
        # ("url",) to get upsert (DO UPDATE) behavior instead of skip.
        "conflict_columns": None,
        "row_fn": _fb_row,
        "dedupe_key_fn": lambda r: r["post_url"],
    },
    # facebook_profile_posts: columns/order copied verbatim from the DDL the
    # user provided (id BIGSERIAL and inserted_at TIMESTAMPTZ DEFAULT NOW()
    # are both excluded from the insert column list below, same as every
    # other table's serial/DB-defaulted bookkeeping column).
    # >>> CHANGED: url is now a real PRIMARY KEY on this table (moved off
    # the serial `id` — `id` still exists as a plain BIGSERIAL column, just
    # no longer the PK) specifically so re-scraping the same post upserts
    # in place instead of duplicating — unlike facebook_posts/
    # instagram_posts/reddit_posts/telegram_posts above, which still have
    # no natural unique key and fall back to ON CONFLICT DO NOTHING.
    "facebook_profile_posts": {
        "columns": ["post_id", "type", "url", "comments_id", "shares_id", "message",
                    "message_rich", "text_format_metadata", "timestamp", "posted_time",
                    "collected_time", "comments_count", "reactions_count", "reshare_count",
                    "reactions", "author_id", "author_name", "author_url",
                    "profile_picture_url", "delegate_page_id", "authors", "author_title",
                    "is_verified", "image", "video", "video_view_count", "video_files",
                    "video_thumbnail", "album_preview", "images_count", "external_url",
                    "attached_event", "attached_group", "attached_post", "attached_post_url",
                    "associated_group_id", "associated_group", "platform"],
        "conflict_columns": ("url",),
        "row_fn": _fbprofile_row,
        "dedupe_key_fn": lambda r: r["post_url"],
    },
    "instagram_posts": {
        "columns": ["keyword", "user_name", "is_verified", "post_url", "caption", "image_url",
                    "hashtags", "post_hashtags", "likes_count", "comment_count", "shares_count",
                    "comments_data", "posted_at", "scraped_at"],
        "conflict_columns": None,  # no unique key in SCHEMA_1.txt today — see migrations above
        "row_fn": _ig_row,
        "dedupe_key_fn": lambda r: r["post_url"],
    },
    "linkedin_posts": {
        "columns": ["post_url", "keyword", "content_type", "title", "author_page", "main_text",
                    "hashtags", "external_links", "media_url", "posted_at", "date_confidence",
                    "comment_count", "reaction_count", "scraped_at"],
        # linkedin_posts.post_url IS a real PRIMARY KEY (confirmed against
        # the live DDL 2026-08-06), so re-scraping the same post_url (e.g.
        # comment_count/reaction_count changing on a later run) now
        # updates the existing row via ON CONFLICT (post_url) DO UPDATE
        # instead of silently skipping it forever.
        # NOTE: the live table no longer has UNIQUE (post_url) - its unique
        # key is uq_linkedin_posturl_keyword = (post_url, keyword) (PK is the
        # surrogate id). ON CONFLICT (post_url) therefore failed every batch
        # with "no unique or exclusion constraint matching the ON CONFLICT
        # specification". The same post can legitimately appear once per
        # keyword, so dedupe on the same pair.
        "conflict_columns": ("post_url", "keyword"),
        "row_fn": _li_row,
        "dedupe_key_fn": lambda r: (r["post_url"], r["keyword"]),
    },
    "pinterest_posts": {
        # >>> FIXED: real DDL (supplied 2026-08-10) has an ingested_at
        # column (TIMESTAMPTZ, nullable, no DEFAULT) that was missing from
        # this columns list -- same gap already fixed for snapchat_posts
        # in v7, applied here the same way (see _pin_row).
        "columns": ["keyword", "search_url", "pin_id", "pin_url", "title", "description",
                    "hashtags", "comment_text", "comment_count", "creator_name", "creator_username",
                    "media_url", "external_link", "posted_at", "scraped_at", "ingested_at"],
        "conflict_columns": ("pin_id",),
        "row_fn": _pin_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    "snapchat_posts": {
        # >>> FIXED (v7 — ingested_at): added "ingested_at" to the column
        # list so the ingest pipeline now populates it on every INSERT
        # (previously omitted, causing the column to remain NULL on every row).
        "columns": ["keyword", "spotlight_url", "title", "caption", "language", "creator",
                    "view_count", "likes", "comments", "shares", "comment_count",
                    "embedded_comments", "top_comments", "top_comments_text", "hashtags",
                    "posted_at", "scraped_at", "ingested_at"],
        "conflict_columns": None,  # no unique key in the real DDL today — see migrations above
        "row_fn": _snap_row,
        "dedupe_key_fn": lambda r: r["post_url"],
    },
    "telegram_posts": {
        "columns": ["channel_id", "channel_name", "message_id", "post_url", "text", "language",
                    "views", "forwards", "media_link", "external_link", "posted_at", "scraped_at"],
        "conflict_columns": None,  # no unique key in SCHEMA_1.txt today — see migrations above
        "row_fn": _tg_row,
        "dedupe_key_fn": lambda r: (r.get("platform_channel"), r["post_id"]),
    },
    "whatsapp_posts": {
        # >>> FIXED 2026-08-10: real DDL confirmed against information_schema
        # has NO content_language_confidence column and no "channel" column
        # (it's channel_id), and adds a "caption" column not previously
        # inserted at all — the old columns list here would have thrown
        # "column channel of relation whatsapp_posts does not exist" on
        # every single row. message_id is NOT backed by a unique/exclusion
        # constraint on the live table (only the surrogate `id` is a
        # PRIMARY KEY), so the previous ON CONFLICT (message_id) target
        # would also have thrown "no unique or exclusion constraint
        # matching ON CONFLICT specification" even once the column list
        # was fixed — conflict_columns is now None (plain INSERT), same
        # pattern already used for instagram_posts/snapchat_posts/
        # telegram_posts/reddit_posts above.
        "columns": ["channel_id", "message_id", "language", "caption", "text",
                    "media_link", "external_link", "posted_at", "scraped_at"],
        "conflict_columns": None,
        "row_fn": _wa_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    "reddit_posts": {
        "columns": ["title", "body", "url", "author", "source", "scraped_at", "keyword", "posted_at"],
        "conflict_columns": None,  # no unique key in SCHEMA_1.txt today — see migrations above
        "row_fn": _reddit_row,
        "dedupe_key_fn": lambda r: r["post_url"],
    },
    # >>> CHANGED: youtube_videos is now wired up (see _yt_video_row above
    # and the note above TABLE_SCHEMAS for exactly which real columns
    # were left out and why). "touch_updated_at" tells build_insert_sql()
    # to append `updated_at = NOW()` to the ON CONFLICT SET clause even
    # though `updated_at` isn't in the insert column list (so its
    # DEFAULT now() applies cleanly on first insert).
    "youtube_videos": {
        "columns": ["video_id", "keyword", "channel_name", "channel_id", "video_title",
                    "video_url", "video_description", "video_published_at",
                    "video_view_count", "video_like_count", "video_comment_count", "scraped_at"],
        "conflict_columns": ("video_id",),
        "row_fn": _yt_video_row,
        "touch_updated_at": True,
    },
    "youtube_comments": {
        "columns": ["comment_id", "video_id", "parent_comment_id", "is_reply",
                    "author_display_name", "author_channel_id", "comment_text", "like_count",
                    "published_at", "updated_at", "is_edited", "scraped_at"],
        "conflict_columns": ("comment_id",),
        "row_fn": _yt_comment_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    "twitter_posts": {
        # >>> CONFIRMED against live information_schema (2026-08-11) — the
        # "inferred, not copied from a provided DDL" caveat that used to be
        # here no longer applies; this column list (now including
        # `entities`, previously missing) matches the real table exactly.
        # tweet_id is Twitter's own numeric snowflake id, so it's a
        # trustworthy natural key (unlike the platforms above that had
        # to fall back to a serial `id`) — used for ON CONFLICT here.
        "columns": ["tweet_id", "post_url", "keyword", "content_type", "author_id",
                    "author_username", "author_name", "author_url", "author_profile_picture",
                    "is_verified", "text", "language", "hashtags", "mentions", "external_links",
                    "attachments", "is_video", "like_count", "retweet_count", "reply_count",
                    "impression_count", "bookmark_count", "quote_count", "is_reply",
                    "parent_tweet_id", "is_ad", "posted_at", "scraped_at", "entities"],
        "conflict_columns": ("tweet_id",),
        "row_fn": _tw_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    "twitter_profiles": {
        # NEW table (2026-08-11) — twitter/src/database.py's `users` table,
        # mirrored into Postgres so profile data (bio/location/follower
        # counts/join date) is queryable alongside twitter_posts. username
        # has a real UNIQUE constraint (see the CREATE TABLE run alongside
        # this change), so re-ingesting profiles.json updates existing rows
        # instead of duplicating them.
        "columns": ["username", "display_name", "verified", "followers_count",
                    "following_count", "bio", "location", "join_date", "last_updated"],
        "conflict_columns": ("username",),
        "row_fn": _twprofile_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # mastodon_posts: columns/order copied verbatim from the real live DDL
    # (id VARCHAR(50) PRIMARY KEY, so a real natural key exists — unlike
    # snapchat_posts/reddit_posts/etc. above — giving ON CONFLICT DO UPDATE
    # instead of a plain insert).
    "mastodon_posts": {
        "columns": ["id", "url", "created_at", "edited_at", "language", "visibility",
                    "sensitive", "spoiler_text", "content_html", "content_text",
                    "reblogs_count", "favourites_count", "replies_count", "tags",
                    "media_attachments", "account_id", "account_acct",
                    "account_display_name", "account_url", "account_bot",
                    "account_followers_count", "matched_hashtag", "collected_at"],
        "conflict_columns": ("id",),
        "row_fn": _mastodon_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # truthsocial_posts: columns/order copied verbatim from the live DDL
    # (truth_social/sql/truthsocial_tables_mastodon_style.sql). post_id
    # VARCHAR(50) PRIMARY KEY is a real natural key, so ON CONFLICT
    # (post_id) DO UPDATE. text_search (GENERATED ALWAYS) and embedding
    # are DB-managed and left out of the insert column list.
    "truthsocial_posts": {
        "columns": ["post_id", "url", "created_at", "text_html", "text_plain",
                    "author_id", "author_handle", "author_display_name",
                    "topic", "matched_variant", "topic_score", "media",
                    "replies_count", "reblogs_count", "favourites_count",
                    "source", "collected_at"],
        "conflict_columns": ("post_id",),
        "row_fn": _truthsocial_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # tiktok_posts: columns/order copied verbatim from the live DDL.
    # post_id VARCHAR(64) PRIMARY KEY is a real natural key, so ON
    # CONFLICT (post_id) DO UPDATE, same as mastodon_posts/
    # truthsocial_posts. text_search (GENERATED ALWAYS from "desc") and
    # embedding are DB-managed and left out of the insert column list.
    "tiktok_posts": {
        "columns": ["post_id", "keyword", "create_time", "create_time_local",
                    "collected_at", "desc", "author_username", "author_nickname",
                    "author_followers", "play_count", "digg_count", "comment_count",
                    "share_count", "collect_count", "music_title", "music_author",
                    "video_url", "region", "share_url", "desc_language", "author_uid",
                    "author_following_count", "author_verification_type",
                    "author_signature", "author_region", "download_count",
                    "forward_count", "repost_count", "is_delete", "is_prohibited",
                    "private_status", "allow_comment", "allow_share", "hashtags",
                    "keyword_group"],
        "conflict_columns": ("post_id",),
        "row_fn": _tiktok_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # baidu_video_posts: columns copied from BaiduVideo/sql/baidu_video_tables.sql.
    # video_url is UNIQUE but the scraper has already upserted these rows
    # itself, so conflict_columns=None -> bare ON CONFLICT DO NOTHING (a
    # back-fill that never overwrites the scraper's fresher row or the
    # translated_title/detected_language columns). id/created_at (DB
    # defaults), embedding and text_search are left out of the insert.
    "baidu_video_posts": {
        "columns": ["video_url", "redirect_url", "title", "displayed_url", "domain",
                    "source", "author", "thumbnail", "duration", "duration_seconds",
                    "position", "score", "view_count", "likes", "comment_count",
                    "share_count", "keyword_used", "category", "keywords_matched",
                    "categories_matched", "published_date", "posted_time",
                    "posted_time_precision", "collected_time", "last_seen_time",
                    "platform", "raw_data"],
        "conflict_columns": None,
        "row_fn": _baidu_video_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # baidu_images: columns copied from BaiduImage/sql/baidu_image_tables.sql.
    # The table has NO unique key besides the serial id (the same image is
    # stored again as a fresh sighting once the 24h window has passed), so
    # conflict_columns=None -> bare ON CONFLICT DO NOTHING is only a safety net;
    # the real duplicate protection is _baidu_image_drop_stored() in
    # load_records(). id/created_at (DB defaults), embedding, text_search,
    # language, detected_language and translated_source_page_title (added by
    # db_scripts/baidu_images_schema.sql / translation/run.py) are left out.
    "baidu_images": {
        "columns": _BAIDU_IMAGE_COLUMNS,
        "conflict_columns": None,
        "row_fn": _baidu_image_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # baidu_tieba_posts: columns copied from BaiduTieba/utils/baidu_tieba_db_insert.py
    # UPSERT_SQL (the first 15 are the original table, the last 8 are its NEW_COLUMNS).
    # post_url is UNIQUE (uq_baidu_tieba_posts_url) but the scraper has already upserted
    # these rows itself, so conflict_columns=None -> bare ON CONFLICT DO NOTHING (a
    # back-fill that never overwrites the scraper's fresher like/reply counts or the
    # translated_*/embedding columns). id/created_at (DB defaults), embedding,
    # text_search, language, detected_language, translated_title and translated_content
    # are left out of the insert.
    "baidu_tieba_posts": {
        "columns": _BAIDU_TIEBA_COLUMNS,
        "conflict_columns": None,
        "row_fn": _baidu_tieba_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # x_posts: columns copied from x-crawler/storage/database.py (COLS = BASE_COLS +
    # OPTIONAL_COLS). tweet_id is the PRIMARY KEY, but the scraper has already upserted
    # these rows itself, so conflict_columns=None -> bare ON CONFLICT DO NOTHING (a
    # back-fill that never overwrites the scraper's fresher counts / availability flags
    # or the translated_text / embedding columns). first_seen_at, last_seen_at,
    # is_deleted, deletion_detected_at, availability_status, last_checked_at,
    # missing_since_at, missing_observations, created_at, updated_at (DB defaults),
    # embedding, text_search, detected_language and translated_text are left out.
    "x_posts": {
        "columns": _X_CRAWLER_COLUMNS,
        "conflict_columns": None,
        "row_fn": _x_crawler_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # weibo_posts: columns copied from the DDL in Weibo/README.md (created, together with
    # the translation/embedding/search columns, by db_scripts/weibo_schema.sql). weibo_id
    # is UNIQUE, so conflict_columns=None -> bare ON CONFLICT DO NOTHING: Weibo's scraper
    # only appends to its own output.jsonl, so this stage is the only writer, and a
    # re-read of the same post must never overwrite its translated_text / embedding.
    # id / inserted_at (DB defaults), embedding, text_search, detected_language and
    # translated_text are left out of the insert.
    "weibo_posts": {
        "columns": _WEIBO_COLUMNS,
        "conflict_columns": None,
        "row_fn": _weibo_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # chirpwire_posts: columns copied from the DDL in ChirpWire/README.md (created, together with
    # the translation/embedding/search columns, by db_scripts/chirpwire_schema.sql). post_id is
    # UNIQUE, so conflict_columns=None -> bare ON CONFLICT DO NOTHING: ChirpWire's scraper only
    # appends to its own output.jsonl, so this stage is the only writer, and a re-read of the same
    # post must never overwrite its translated_post_text / embedding. id (DB default),
    # comments_count / likes_count / reposts_count (always NULL), embedding, text_search,
    # detected_language and translated_post_text are left out of the insert.
    "chirpwire_posts": {
        "columns": _CHIRPWIRE_COLUMNS,
        "conflict_columns": None,
        "row_fn": _chirpwire_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # kashmirfight_posts: columns copied from the DDL in db_scripts/kashmirfight_schema.sql
    # (which also adds the translation/embedding/search columns). dedupe_key is UNIQUE, so
    # conflict_columns=None -> bare ON CONFLICT DO NOTHING: the collector never writes the
    # database, so this stage is the only writer, and a re-read of the same message must never
    # overwrite its translated_message_content / embedding. id, collected_at (DB defaults),
    # language, detected_language, translated_message_content, embedding and text_search are
    # left out of the insert.
    "kashmirfight_posts": {
        "columns": _KASHMIRFIGHT_COLUMNS,
        "conflict_columns": None,
        "row_fn": _kashmirfight_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # rocketchat_messages: columns copied from the DDL in db_scripts/rocketchat_schema.sql (which
    # also adds the translation/embedding/search columns). message_id is UNIQUE, so
    # conflict_columns=None -> bare ON CONFLICT DO NOTHING: the scraper never writes the database,
    # so this stage is the only writer, and a re-read of the same message must never overwrite its
    # translated_text / embedding. id (DB default), language, detected_language, translated_text,
    # embedding and text_search are left out of the insert.
    "rocketchat_messages": {
        "columns": _ROCKETCHAT_COLUMNS,
        "conflict_columns": None,
        "row_fn": _rocketchat_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    # discord_posts: the existing live table (filled by the earlier Discord scraper, 5.5k rows) —
    # columns/order as created by db_scripts/discord_schema.sql, which also adds the translation/
    # embedding/search columns. message_id is UNIQUE, so conflict_columns=None -> bare ON CONFLICT
    # DO NOTHING: the discord_scraper never writes the database, so this stage is the only writer,
    # and a re-read of the same message must never overwrite its translated_content / embedding.
    # id (DB default), detected_language, translated_content, embedding and text_search are left
    # out of the insert.
    "discord_posts": {
        "columns": _DISCORD_COLUMNS,
        "conflict_columns": None,
        "row_fn": _discord_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
    "wechat_posts": {
        "columns": _WECHAT_COLUMNS,
        "conflict_columns": None,
        "row_fn": _wechat_row,
        "dedupe_key_fn": lambda r: r["post_id"],
    },
}


def build_insert_sql(table: str) -> sql.Composed:
    schema = TABLE_SCHEMAS[table]
    columns = schema["columns"]
    conflict_cols = schema["conflict_columns"]

    base = sql.SQL("INSERT INTO {table} ({fields}) VALUES %s").format(
        table=sql.Identifier(table),
        fields=sql.SQL(", ").join(sql.Identifier(c) for c in columns),
    )

    if not conflict_cols:
        # >>> CHANGED: was a bare INSERT here. These tables (reddit_posts,
        # instagram_posts, telegram_posts) don't have a conflict target
        # wired up in code, but the live DB has since grown real unique
        # constraints on them (see reddit_posts' "uq_reddit_url_keyword",
        # for example). Without ON CONFLICT, a single row that collides
        # with an existing DB row makes execute_values roll back the
        # WHOLE batch (up to 500 rows), even though every row was built
        # successfully — this is why raw counts and errors=0 could still
        # produce 0 inserted. "ON CONFLICT DO NOTHING" with no target
        # applies to ANY constraint violation on the table, so it doesn't
        # require knowing the constraint's exact name/columns. This means
        # colliding rows are silently skipped rather than updated — swap
        # to a real ON CONFLICT (col) DO UPDATE per table once you confirm
        # the actual constraint definitions and want upsert instead of
        # skip behavior.
        return base + sql.SQL(" ON CONFLICT DO NOTHING")

    update_cols = [c for c in columns if c not in conflict_cols]
    set_parts = []
    for c in update_cols:
        if c == "updated_at":
            set_parts.append(sql.SQL("updated_at = NOW()"))
        else:
            set_parts.append(sql.SQL("{col} = EXCLUDED.{col}").format(col=sql.Identifier(c)))

    # >>> CHANGED: tables like youtube_videos deliberately leave
    # "updated_at" OUT of the insert column list entirely (so its
    # DEFAULT now() applies on first insert), but should still be bumped
    # to NOW() whenever a conflict (re-scrape of the same row) fires an
    # UPDATE. touch_updated_at covers exactly that case.
    if schema.get("touch_updated_at") and "updated_at" not in columns:
        set_parts.append(sql.SQL("updated_at = NOW()"))

    set_clause = sql.SQL(", ").join(set_parts)

    return base + sql.SQL(" ON CONFLICT ({conflict}) DO UPDATE SET {set_clause}").format(
        conflict=sql.SQL(", ").join(sql.Identifier(c) for c in conflict_cols),
        set_clause=set_clause,
    )


def get_connection():
    return psycopg2.connect(
        host=DB_CONFIG["host"],
        port=DB_CONFIG["port"],
        dbname=DB_CONFIG["database"],
        user=DB_CONFIG["user"],
        password=DB_CONFIG["password"],
    )


# ─── main ─────────────────────────────────────────────────────────────────────

def run_ingest(
    output_dir: str = OUTPUT_DIR,
    mapping_dir: str = MAPPING_DIR,
    schema_path: str = SCHEMA_PATH,
    logger=None,
) -> Dict[str, int]:
    if logger is None:
        logger = _build_logger()
    log_info  = logger.info  if logger else print
    log_warn  = logger.warning if logger else print
    log_error = logger.error if logger else print

    schema = load_schema(schema_path)

    conn = get_connection()
    conn.autocommit = False
    log_info(
        f"[INIT] Connected to {DB_CONFIG['host']}:{DB_CONFIG['port']}/"
        f"{DB_CONFIG['database']} as {DB_CONFIG['user']}."
    )

    table_stats: Dict[str, Dict[str, int]] = {
        t: {"raw": 0, "inserted_or_updated": 0, "errors": 0}
        for t in set(TABLE_MAP.values()) | {"youtube_videos", "youtube_comments"}
    }
    total_errors = 0
    total_schema_warnings = 0

    for platform in PLATFORMS:
        mapping_path = Path(mapping_dir) / f"{platform}.json"
        if not mapping_path.exists():
            log_warn(f"[SKIP] No mapping file: {mapping_path}")
            continue

        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        log_info(f"[LOAD] {platform}")
        records = load_records(platform, output_dir)

        if not records:
            log_info(f"[SKIP] No records found for {platform}")
            continue

        rows_by_table: Dict[str, Dict[Any, tuple]] = {}
        raw_counts_by_table: Dict[str, int] = {}
        errors = 0
        for i, rec in enumerate(records):
            try:
                norm = normalize(rec, mapping)
                warnings = validate_against_schema(norm, schema, platform, i)
                if warnings:
                    total_schema_warnings += len(warnings)
                    for w in warnings:
                        log_warn(f"  [SCHEMA] {w}")

                # >>> CHANGED: YouTube gets special-cased handling. Every
                # raw record represents ONE comment, but also carries the
                # FULL metadata of its parent video. We build a row for
                # BOTH youtube_videos (deduped by video_id) and
                # youtube_comments (deduped by comment_id) from the same
                # record, instead of routing to exactly one destination
                # table as every other platform does.
                if platform == "youtube":
                    video_id = rec.get("video_id")
                    if video_id:
                        try:
                            video_row = TABLE_SCHEMAS["youtube_videos"]["row_fn"](norm, rec)
                            rows_by_table.setdefault("youtube_videos", {})[video_id] = video_row
                            raw_counts_by_table["youtube_videos"] = raw_counts_by_table.get("youtube_videos", 0) + 1
                        except Exception as e:
                            log_warn(f"  [WARN] {platform}#{i}: failed building youtube_videos row: {e}")
                    else:
                        log_warn(f"  [SKIP] {platform}#{i}: record has no video_id — cannot satisfy "
                                 f"youtube_comments FK, and comment will also be skipped")

                    comment_id = rec.get("comment_id")
                    if comment_id and video_id:
                        comment_row = TABLE_SCHEMAS["youtube_comments"]["row_fn"](norm, rec)
                        rows_by_table.setdefault("youtube_comments", {})[comment_id] = comment_row
                        raw_counts_by_table["youtube_comments"] = raw_counts_by_table.get("youtube_comments", 0) + 1
                    elif not comment_id:
                        log_warn(f"  [SKIP] {platform}#{i}: no comment_id, cannot insert into youtube_comments")
                    continue

                table = get_target_table(platform, norm)
                if table is None:
                    log_warn(f"  [SKIP] {platform}#{i}: no destination table configured for this platform")
                    continue
                if table not in TABLE_SCHEMAS:
                    log_warn(f"  [SKIP] {platform}#{i}: '{table}' has no wired-up column mapping yet")
                    continue

                schema_def = TABLE_SCHEMAS[table]
                row = schema_def["row_fn"](norm, rec)
                key = schema_def["dedupe_key_fn"](norm)

                rows_by_table.setdefault(table, {})[key] = row
                raw_counts_by_table[table] = raw_counts_by_table.get(table, 0) + 1
            except Exception as e:
                errors += 1
                total_errors += 1
                log_error(f"  [ERROR] {platform} record #{i}: {e}")

        # >>> CHANGED: insert tables in TABLE_INSERT_PRIORITY order so that,
        # for YouTube specifically, youtube_videos is fully inserted AND
        # committed before youtube_comments is attempted — otherwise the
        # comments batch trips fk_youtube_video on every single row.
        insert_order = sorted(rows_by_table.keys(), key=lambda t: TABLE_INSERT_PRIORITY.get(t, 0))
        for table in insert_order:
            rows_by_key = rows_by_table[table]
            rows = list(rows_by_key.values())
            insert_sql = build_insert_sql(table)
            batch_size = 500
            table_errors = 0
            try:
                for start in range(0, len(rows), batch_size):
                    batch = rows[start:start + batch_size]
                    with conn.cursor() as cur:
                        execute_values(cur, insert_sql, batch)
                    conn.commit()
            except Exception as e:
                conn.rollback()
                table_errors += 1
                total_errors += 1
                log_error(f"  [ERROR] Batch insert into {table} failed: {e}")
                continue

            table_stats[table]["raw"] += raw_counts_by_table.get(table, 0)
            table_stats[table]["inserted_or_updated"] += len(rows)
            table_stats[table]["errors"] += table_errors

        log_info(
            f"[OK]  {platform:12s}  raw={len(records):5d}  "
            f"routed_to={insert_order}  errors={errors}"
        )

    conn.close()

    log_info("─" * 55)
    total_inserted = 0
    ordered_tables = [
        "facebook_posts", "facebook_profile_posts", "instagram_posts", "linkedin_posts",
        "pinterest_posts", "reddit_posts", "snapchat_posts", "telegram_posts", "whatsapp_posts",
        "youtube_videos", "youtube_comments", "twitter_posts", "twitter_profiles",
        "mastodon_posts", "truthsocial_posts", "tiktok_posts", "baidu_video_posts",
        "baidu_images", "baidu_tieba_posts", "x_posts", "weibo_posts", "chirpwire_posts",
        "kashmirfight_posts", "rocketchat_messages", "discord_posts", "wechat_posts",
    ]
    print("-" * 35)
    for table in ordered_tables:
        stats = table_stats.get(table, {"inserted_or_updated": 0})
        label = DISPLAY_NAMES.get(table, table)
        print(f"{label}: {stats['inserted_or_updated']} inserted")
        total_inserted += stats["inserted_or_updated"]
    print("-" * 35)
    print(f"Total inserted: {total_inserted}")

    log_info(
        f"Done.  total inserted/updated = {total_inserted}  "
        f"total errors = {total_errors}  schema warnings = {total_schema_warnings}"
    )

    return {
        "inserted": total_inserted,
        "errors": total_errors,
        "schema_warnings": total_schema_warnings,
    }


def main():
    run_ingest()


if __name__ == "__main__":
    main()