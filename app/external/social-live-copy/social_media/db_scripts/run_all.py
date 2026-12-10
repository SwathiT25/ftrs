# -*- coding: utf-8 -*-
"""
Single entry point: installs/updates the cleaning function + triggers,
then backfills existing rows in one run.

Step 1: auto_clean_triggers.sql - creates clean_text_content() + the
                                   per-table BEFORE INSERT/UPDATE triggers
                                   (safe to re-run, uses CREATE OR REPLACE)
Step 2: watermark backfill      - cleans rows that existed BEFORE the
                                   trigger was installed. Tracks a
                                   per-table watermark (highest id /
                                   scraped_at already processed) in a
                                   backfill_watermark table, so a second
                                   run only processes rows added since
                                   the last run - not the whole table
                                   again. New data is already cleaned
                                   in real time by the trigger anyway;
                                   this just makes re-running this
                                   script cheap and safe if it ever
                                   happens by accident.

Credentials loaded from an env file (default: .env).

Usage:
    python run_all.py
    python run_all.py --env-file .env.other
"""
import argparse
import datetime
import logging
import os
import psycopg2
from dotenv import dotenv_values

SCRIPT_DIR = os.path.dirname(__file__)
TRIGGERS_SQL_FILE = os.path.join(SCRIPT_DIR, 'auto_clean_triggers.sql')
BAIDU_IMAGES_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'baidu_images_schema.sql')
BAIDU_VIDEO_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'baidu_video_schema.sql')
BAIDU_TIEBA_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'baidu_tieba_schema.sql')
X_POSTS_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'x_posts_schema.sql')
WEIBO_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'weibo_schema.sql')
CHIRPWIRE_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'chirpwire_schema.sql')
KASHMIRFIGHT_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'kashmirfight_schema.sql')
ROCKETCHAT_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'rocketchat_schema.sql')
DISCORD_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'discord_schema.sql')
WECHAT_SCHEMA_SQL_FILE = os.path.join(SCRIPT_DIR, 'wechat_schema.sql')
LOGS_DIR = os.path.join(SCRIPT_DIR, 'logs')

# table -> (watermark column, columns to clean)
BACKFILL_CONFIG = {
    'facebook_posts':         ('id', ['post_text']),
    'facebook_profile_posts': ('id', ['message', 'message_rich']),
    'instagram_posts':        ('id', ['caption']),
    'linkedin_posts':         ('id', ['title', 'main_text']),
    'pinterest_posts':        ('id', ['title', 'description', 'comment_text']),
    'reddit_posts':           ('id', ['title', 'body']),
    'snapchat_posts':         ('id', ['title', 'caption']),
    'telegram_posts':         ('id', ['text']),
    'twitter_posts':          ('id', ['text']),
    'twitter_profiles':       ('id', ['bio']),
    'whatsapp_posts':         ('id', ['caption', 'text']),
    'youtube_comments':       ('scraped_at', ['comment_text']),
    'youtube_videos':         ('scraped_at', ['video_title', 'video_description']),
    # watermark is collected_at, not id: mastodon_posts.id is Mastodon's own
    # status id (VARCHAR(50)), not a sortable serial like every other
    # table's `id` above - same reasoning youtube_comments/youtube_videos
    # use scraped_at instead of their own non-serial string ids.
    'mastodon_posts':         ('collected_at', ['content_text', 'spoiler_text']),
    # truthsocial_posts.post_id is Truth Social's own status id (VARCHAR(50)),
    # same non-serial-string-id situation as mastodon_posts above, so the
    # watermark is collected_at. Only text_plain is cleaned: text_html is
    # deliberately left untouched (clean_text_content() strips HTML tags,
    # which would destroy the point of keeping the raw HTML) - same reasoning
    # as mastodon_posts only cleaning content_text, not content_html.
    'truthsocial_posts':      ('collected_at', ['text_plain']),
    # tiktok_posts.post_id is TikTok's own aweme_id (VARCHAR(64)), same
    # non-serial-string-id situation as mastodon_posts/truthsocial_posts
    # above, so the watermark is collected_at. "desc" (the caption) is the
    # only prose column - no raw-HTML sibling to leave untouched.
    'tiktok_posts':           ('collected_at', ['desc']),
    # baidu_video_posts has a serial `id`, but rows are upserted in
    # arbitrary order (re-seen videos keep their original id), so the
    # watermark is collected_time. Only title (the Chinese video title) is
    # cleaned: displayed_url/domain/thumbnail are machine strings and
    # raw_data is JSONB, none of which should be rewritten.
    'baidu_video_posts':      ('collected_time', ['title']),
    # baidu_images has a serial `id` too, but push_to_db.py / ingest.py insert in
    # batches, so the watermark is collected_time like baidu_video_posts. Only
    # source_page_title (the Chinese page title) is cleaned: image/thumb/page urls
    # are machine strings and raw_data is JSONB.
    'baidu_images':           ('collected_time', ['source_page_title']),
    # baidu_tieba_posts has a serial `id` too, but the scraper upserts in arbitrary
    # order, so the watermark is collected_time like baidu_video_posts. title and
    # content (the Chinese thread title / opening text) are the prose columns;
    # forum / author_name / urls are labels or machine strings and raw_data is JSONB.
    'baidu_tieba_posts':      ('collected_time', ['title', 'content']),
    # x_posts.tweet_id is the tweet's own id (TEXT PRIMARY KEY), a non-serial string id
    # like mastodon_posts / tiktok_posts above, so the watermark is created_at (DEFAULT
    # now(), set once on insert; scraped_at is re-written on every re-sighting and
    # nullable). text is the only prose column; later re-writes are cleaned by the
    # trigger itself.
    'x_posts':                ('created_at', ['text']),
    # weibo_posts has a serial `id` and ingest.py inserts it in batches (ON CONFLICT DO NOTHING,
    # never updated in place), so the watermark is id. text (the Chinese post body) is the only
    # prose column; author_name/source/location are labels, urls are machine strings and the
    # JSONB columns (pics, topics, at_users, raw_json) must not be rewritten.
    'weibo_posts':            ('id', ['text']),
    # chirpwire_posts has a serial `id` and ingest.py inserts it in batches (ON CONFLICT DO NOTHING,
    # never updated in place), so the watermark is id. post_text is the only prose column;
    # author_*/hashtag_queried are labels, urls are machine strings, raw_html must stay raw and
    # hashtags/media are JSONB.
    'chirpwire_posts':        ('id', ['post_text']),
    # discord_posts has a serial `id` and ingest.py inserts it in batches (ON CONFLICT DO NOTHING on
    # message_id, never updated in place), so the watermark is id. content (the Discord message text)
    # is the only prose column; author/server_name/channel_name are labels, url/*_id are machine
    # strings, and raw_json/matched/attachments are JSONB that must not be rewritten. The trigger
    # (trg_clean_discord_posts) unwraps <https://...> links before the generic clean, so the
    # backfill (SET content = content) keeps them.
    'discord_posts':          ('id', ['content']),
    # kashmirfight_posts has a serial `id` and ingest.py inserts it in batches (ON CONFLICT DO NOTHING
    # on dedupe_key, never updated in place), so the watermark is id. message_content (the Matrix
    # chat message) is the only prose column; username/room_name are labels, urls/paths are machine
    # strings and links/raw_data are JSONB.
    'kashmirfight_posts':     ('id', ['message_content']),
    # rocketchat_messages has a serial `id` and ingest.py inserts it in batches (ON CONFLICT DO NOTHING
    # on message_id, never updated in place), so the watermark is id. text (the chat message) is the
    # only prose column; author_*/channel_name are labels, urls are machine strings and attachments/
    # research/raw_data are JSONB.
    'rocketchat_messages':    ('id', ['text']),
    'wechat_posts':           ('id', ['title', 'content_text']),
}

parser = argparse.ArgumentParser()
parser.add_argument('--env-file', default='.env')
args = parser.parse_args()

env_path = os.path.join(SCRIPT_DIR, args.env_file)
if not os.path.isfile(env_path):
    raise SystemExit(f'Env file not found: {env_path}\n'
                      f'Make sure a file named "{args.env_file}" exists next to run_all.py.')

config = dotenv_values(env_path)
REQUIRED_KEYS = ['DST_HOST', 'DST_PORT', 'DST_DB', 'DST_USER', 'DST_PASSWORD']
missing_or_empty = [k for k in REQUIRED_KEYS if not config.get(k)]
if missing_or_empty:
    raise SystemExit(
        f'{env_path} is missing a value for: {", ".join(missing_or_empty)}\n'
        f'Expected all 5 lines present and filled in, e.g.:\n'
        f'  DST_HOST=localhost\n  DST_PORT=5432\n  DST_DB=mydb\n  DST_USER=myuser\n  DST_PASSWORD=mypass'
    )

DB_HOST = config['DST_HOST']
DB_PORT = config['DST_PORT']
DB_NAME = config['DST_DB']
DB_USER = config['DST_USER']
DB_PASSWORD = config['DST_PASSWORD']

os.makedirs(LOGS_DIR, exist_ok=True)
log_filename = os.path.join(LOGS_DIR, f'run_all_{datetime.datetime.now():%Y%m%d_%H%M%S}.log')
logger = logging.getLogger('run_all')
logger.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s  %(message)s')
file_handler = logging.FileHandler(log_filename, encoding='utf-8')
file_handler.setFormatter(formatter)
console_handler = logging.StreamHandler()
console_handler.setFormatter(logging.Formatter('%(message)s'))
logger.addHandler(file_handler)
logger.addHandler(console_handler)


def install_baidu_images_schema(conn):
    """Adds the translation/embedding/search columns baidu_images needs (see
    baidu_images_schema.sql; every statement is guarded, so this is a no-op once
    they exist). A failure here is logged and rolled back on its own - it must not
    stop the other platforms' trigger install / backfill below."""
    logger.info('=== Step 0/2: Ensuring baidu_images translation/embedding/search columns ===')
    try:
        with open(BAIDU_IMAGES_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('baidu_images schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('baidu_images schema step failed (continuing with the other tables) -- '
                         'embedding for baidu_images will fail until this is fixed.')


def install_baidu_video_schema(conn):
    """Adds the translation/embedding/search columns baidu_video_posts needs (see
    baidu_video_schema.sql; every statement is guarded, so this is a no-op once they
    exist). Same isolation as install_baidu_images_schema(): a failure is logged and
    rolled back on its own and never stops the other platforms' trigger install / backfill."""
    logger.info('=== Step 0/2: Ensuring baidu_video_posts translation/embedding/search columns ===')
    try:
        with open(BAIDU_VIDEO_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('baidu_video_posts schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('baidu_video_posts schema step failed (continuing with the other tables) -- '
                         'embedding for baidu_video_posts will fail until this is fixed.')


def install_baidu_tieba_schema(conn):
    """Creates baidu_tieba_posts if it is missing and adds the translation/embedding/search
    columns it needs (see baidu_tieba_schema.sql; every statement is guarded, so this is a
    no-op once everything exists). Same isolation as install_baidu_video_schema(): a failure
    is logged and rolled back on its own and never stops the other platforms' trigger
    install / backfill."""
    logger.info('=== Step 0/2: Ensuring baidu_tieba_posts table and translation/embedding/search columns ===')
    try:
        with open(BAIDU_TIEBA_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('baidu_tieba_posts schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('baidu_tieba_posts schema step failed (continuing with the other tables) -- '
                         'embedding for baidu_tieba_posts will fail until this is fixed.')


def install_x_posts_schema(conn):
    """Adds the translation/embedding/search columns x_posts needs (see
    x_posts_schema.sql; every statement is guarded, so this is a no-op once they exist).
    Same isolation as install_baidu_images_schema(): a failure is logged and rolled back
    on its own and never stops the other platforms' trigger install / backfill."""
    logger.info('=== Step 0/2: Ensuring x_posts translation/embedding/search columns ===')
    try:
        with open(X_POSTS_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('x_posts schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('x_posts schema step failed (continuing with the other tables) -- '
                         'embedding for x_posts will fail until this is fixed.')


def install_weibo_schema(conn):
    """Creates weibo_posts / weibo_pipeline_runs if they are missing and adds the
    translation/embedding/search columns weibo_posts needs (see weibo_schema.sql; every
    statement is guarded, so this is a no-op once they exist). Same isolation as
    install_x_posts_schema(): a failure is logged and rolled back on its own and never
    stops the other platforms' trigger install / backfill."""
    logger.info('=== Step 0/2: Ensuring weibo_posts / weibo_pipeline_runs tables + translation/embedding/search columns ===')
    try:
        with open(WEIBO_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('weibo schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('weibo schema step failed (continuing with the other tables) -- '
                         'ingest/embedding for weibo_posts will fail until this is fixed.')


def install_chirpwire_schema(conn):
    """Creates chirpwire_posts / chirpwire_pipeline_runs if they are missing and adds the
    translation/embedding/search columns chirpwire_posts needs (see chirpwire_schema.sql; every
    statement is guarded, so this is a no-op once they exist). Same isolation as
    install_weibo_schema(): a failure is logged and rolled back on its own and never stops the
    other platforms' trigger install / backfill."""
    logger.info('=== Step 0/2: Ensuring chirpwire_posts / chirpwire_pipeline_runs tables + translation/embedding/search columns ===')
    try:
        with open(CHIRPWIRE_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('chirpwire schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('chirpwire schema step failed (continuing with the other tables) -- '
                         'ingest/embedding for chirpwire_posts will fail until this is fixed.')


def install_kashmirfight_schema(conn):
    """Creates kashmirfight_posts if it is missing and adds the translation/embedding/search
    columns it needs (see kashmirfight_schema.sql; every statement is guarded, so this is a
    no-op once everything exists). Same isolation as install_chirpwire_schema(): a failure is
    logged and rolled back on its own and never stops the other platforms' trigger install /
    backfill."""
    logger.info('=== Step 0/2: Ensuring kashmirfight_posts table + translation/embedding/search columns ===')
    try:
        with open(KASHMIRFIGHT_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('kashmirfight schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('kashmirfight schema step failed (continuing with the other tables) -- '
                         'ingest/embedding for kashmirfight_posts will fail until this is fixed.')


def install_rocketchat_schema(conn):
    """Creates rocketchat_messages if it is missing and adds the translation/embedding/search
    columns it needs (see rocketchat_schema.sql; every statement is guarded, so this is a no-op
    once everything exists). Same isolation as install_kashmirfight_schema(): a failure is logged
    and rolled back on its own and never stops the other platforms' trigger install / backfill."""
    logger.info('=== Step 0/2: Ensuring rocketchat_messages table + translation/embedding/search columns ===')
    try:
        with open(ROCKETCHAT_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('rocketchat schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('rocketchat schema step failed (continuing with the other tables) -- '
                         'ingest/embedding for rocketchat_messages will fail until this is fixed.')


def install_discord_schema(conn):
    """Creates discord_posts / discord_pipeline_run if they are missing and adds the
    translation/embedding/search columns discord_posts needs (see discord_schema.sql; every
    statement is guarded, so this is a no-op once they exist). Same isolation as
    install_chirpwire_schema(): a failure is logged and rolled back on its own and never stops the
    other platforms' trigger install / backfill."""
    logger.info('=== Step 0/2: Ensuring discord_posts / discord_pipeline_run tables + translation/embedding/search columns ===')
    try:
        with open(DISCORD_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")  # never queue behind another session's lock for long
        cur.execute(sql)
        conn.commit()
        logger.info('discord schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('discord schema step failed (continuing with the other tables) -- '
                         'ingest/embedding for discord_posts will fail until this is fixed.')


def install_wechat_schema(conn):
    """Creates wechat_posts if it is missing and adds translation/embedding/search columns."""
    logger.info('=== Step 0/2: Ensuring wechat_posts table + translation/embedding/search columns ===')
    try:
        with open(WECHAT_SCHEMA_SQL_FILE, 'r', encoding='utf-8') as f:
            sql = f.read()
        cur = conn.cursor()
        cur.execute("SET LOCAL lock_timeout = '30s'")
        cur.execute(sql)
        conn.commit()
        logger.info('wechat schema OK.')
    except Exception:
        conn.rollback()
        logger.exception('wechat schema step failed (continuing with the other tables) -- '
                         'ingest/embedding for wechat_posts will fail until this is fixed.')


def install_triggers(conn):
    logger.info('=== Step 1/2: Installing cleaning function + triggers ===')
    with open(TRIGGERS_SQL_FILE, 'r', encoding='utf-8') as f:
        sql = f.read()
    cur = conn.cursor()
    cur.execute(sql)
    conn.commit()

    cur.execute("""
        SELECT DISTINCT event_object_table
        FROM information_schema.triggers
        WHERE trigger_schema = 'public' AND trigger_name = 'clean_before_write'
        ORDER BY event_object_table;
    """)
    rows = cur.fetchall()
    logger.info(f'Triggers installed/updated on {len(rows)} tables:')
    for (table,) in rows:
        logger.info(f'  - {table}')


def run_backfill(conn):
    logger.info('=== Step 2/2: Backfilling rows not yet cleaned (watermark-based) ===')
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS backfill_watermark (
            table_name text PRIMARY KEY,
            last_watermark text
        );
    """)

    total_rows = 0
    total_tables = len(BACKFILL_CONFIG)
    for i, (table, (watermark_col, columns)) in enumerate(BACKFILL_CONFIG.items(), start=1):
        cur.execute("SELECT to_regclass(%s)", (f'public.{table}',))
        if cur.fetchone()[0] is None:
            logger.info(f'[{i}/{total_tables}] "{table}": table not found, skipping')
            continue

        cur.execute("SELECT last_watermark FROM backfill_watermark WHERE table_name = %s", (table,))
        row = cur.fetchone()
        last_watermark = row[0] if row else None

        cur.execute(f'SELECT max("{watermark_col}") FROM "{table}"')
        current_max = cur.fetchone()[0]

        if current_max is None:
            logger.info(f'[{i}/{total_tables}] "{table}": empty table, skipping')
            continue

        set_clause = ', '.join(f'"{c}" = "{c}"' for c in columns)
        if last_watermark is None:
            logger.info(f'[{i}/{total_tables}] "{table}": first run, cleaning all existing rows (watermark <= {current_max}) ...')
            cur.execute(f'UPDATE "{table}" SET {set_clause} WHERE "{watermark_col}" <= %s', (current_max,))
        else:
            logger.info(f'[{i}/{total_tables}] "{table}": cleaning rows added since last run '
                        f'({watermark_col} > {last_watermark} and <= {current_max}) ...')
            cur.execute(
                f'UPDATE "{table}" SET {set_clause} WHERE "{watermark_col}" > %s AND "{watermark_col}" <= %s',
                (last_watermark, current_max),
            )

        rows_affected = cur.rowcount
        total_rows += rows_affected
        cur.execute("""
            INSERT INTO backfill_watermark (table_name, last_watermark) VALUES (%s, %s)
            ON CONFLICT (table_name) DO UPDATE SET last_watermark = EXCLUDED.last_watermark
        """, (table, str(current_max)))
        logger.info(f'[{i}/{total_tables}] Completed "{table}": {rows_affected} rows cleaned, watermark now {current_max}')

    conn.commit()
    logger.info(f'Total: {total_rows} rows cleaned across {total_tables} tables.')


def main():
    logger.info(f'Log file: {log_filename}')
    logger.info(f'Target: {DB_HOST}:{DB_PORT}/{DB_NAME}')
    conn = psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD, connect_timeout=10,
    )
    conn.autocommit = False
    try:
        install_baidu_images_schema(conn)
        install_baidu_video_schema(conn)
        install_baidu_tieba_schema(conn)
        install_x_posts_schema(conn)
        install_weibo_schema(conn)
        install_chirpwire_schema(conn)
        install_kashmirfight_schema(conn)
        install_rocketchat_schema(conn)
        install_discord_schema(conn)
        install_wechat_schema(conn)
        install_triggers(conn)
        run_backfill(conn)
        logger.info(f'All done. {DB_HOST}:{DB_PORT}/{DB_NAME} is fully cleaned and future-proofed.')
    except Exception:
        conn.rollback()
        logger.exception('Error occurred -- backfill changes rolled back (trigger install, if it completed, stays since it was already committed).')
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    main()
