from dotenv import load_dotenv
import os
from pathlib import Path
import psycopg2

# Load the .env at the project root (same file backend/database.py
# reads), regardless of which directory this script is run from.
BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")

conn = psycopg2.connect(
    host=os.getenv("DB_HOST"),
    port=os.getenv("DB_PORT"),
    dbname=os.getenv("DB_NAME"),
    user=os.getenv("DB_USER"),
    password=os.getenv("DB_PASSWORD"),
)

cur = conn.cursor()

#
# Exact schema as provided — channel_id (channel name), message_id,
# language, caption, text, media_link (single combined media URL),
# external_link (combined external links), posted_at (was
# message_datetime), scraped_at.
#
# NOTE: message_id has no UNIQUE constraint here, as given. The
# scraper still dedupes in Python (existing_message_ids, loaded from
# whatsapp-data.json) before ever calling INSERT, so duplicates should
# only reach the DB if that JSON file is deleted/reset while old rows
# remain in Postgres. If you'd rather have the DB enforce it too, run:
#     ALTER TABLE whatsapp_posts ADD CONSTRAINT whatsapp_posts_message_id_key UNIQUE (message_id);
# and the scraper will automatically start using ON CONFLICT DO NOTHING
# instead of a plain INSERT (see insert_message_to_db in whatsapp_scraper.py).
#

cur.execute("""
CREATE TABLE IF NOT EXISTS whatsapp_posts (
    id BIGSERIAL PRIMARY KEY,

    -- Channel Information
    channel_id TEXT,

    -- Message Information
    message_id TEXT,
    language TEXT,
    caption TEXT,
    text TEXT,

    -- Media & Links
    media_link TEXT,
    external_link TEXT,

    -- Timestamps
    posted_at TIMESTAMPTZ,
    scraped_at TIMESTAMPTZ
);
""")

#
# Mirrors linkedin_pipeline_runs / snapchat_pipeline_runs so the
# Overview / Pipelines / Statistics pages work the same way once the
# data team wires the scheduled WhatsApp scraper into this table.
#

cur.execute("""
CREATE TABLE IF NOT EXISTS whatsapp_pipeline_runs (
    id SERIAL PRIMARY KEY,
    pipeline_name TEXT DEFAULT 'whatsapp_channel_monitor',
    item_type TEXT,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    duration_seconds INTEGER,
    status TEXT,
    items_loaded INTEGER DEFAULT 0,
    items_processed INTEGER DEFAULT 0,
    rows_collected INTEGER DEFAULT 0,
    rows_inserted INTEGER DEFAULT 0,
    duplicates_skipped INTEGER DEFAULT 0,
    warnings INTEGER DEFAULT 0,
    warning_summary TEXT,
    errors INTEGER DEFAULT 0,
    error_summary TEXT,
    status_message TEXT,
    channels_attempted INTEGER DEFAULT 0,
    channels_succeeded INTEGER DEFAULT 0,
    channels_failed INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
""")

conn.commit()
cur.close()
conn.close()

print("WhatsApp tables created successfully.")
