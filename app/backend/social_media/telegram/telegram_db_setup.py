"""
telegram/telegram_db_setup.py
==============================
Creates the dedicated `telegram_posts` table in the target PostgreSQL database.

Run this ONCE before first use:
    python telegram_db_setup.py

Uses the same DB credentials as the rest of the social_media framework
(reads from environment variables / .env, matching ingest.py).
"""

import os

import psycopg2
from dotenv import load_dotenv

load_dotenv()

POSTGRES_HOST = os.environ.get("PGHOST",     "10.10.116.170")
POSTGRES_PORT = int(os.environ.get("PGPORT", "35432"))
POSTGRES_DB   = os.environ.get("PGDATABASE", "fortress_ntxx_db")
POSTGRES_USER = os.environ.get("PGUSER",     "rakshitha")
POSTGRES_PASS = os.environ["PGPASSWORD"]  # required -- no hardcoded default

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS telegram_posts (
    id          BIGSERIAL PRIMARY KEY,

    -- Channel Information
    channel_id   TEXT,
    channel_name TEXT,

    -- Message Information
    message_id  TEXT,
    post_url    TEXT,
    text        TEXT,
    language    TEXT,

    -- Engagement Metrics
    views       INTEGER,
    forwards    INTEGER,

    -- Media
    media_link  TEXT,
    external_link TEXT,

    -- Timestamps
    posted_at   TIMESTAMPTZ,
    scraped_at  TIMESTAMPTZ
);

ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS channel_id TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS channel_name TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS message_id TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS post_url TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS text TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS language TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS views INTEGER;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS forwards INTEGER;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS media_link TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS external_link TEXT;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS posted_at TIMESTAMPTZ;
ALTER TABLE telegram_posts ADD COLUMN IF NOT EXISTS scraped_at TIMESTAMPTZ;

DO $$ 
BEGIN 
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_telegram_channel_message') THEN 
        ALTER TABLE telegram_posts ADD CONSTRAINT uq_telegram_channel_message UNIQUE (channel_name, message_id); 
    END IF; 
END $$;

CREATE INDEX IF NOT EXISTS idx_tg_channel_name ON telegram_posts (channel_name);
CREATE INDEX IF NOT EXISTS idx_tg_posted_at    ON telegram_posts (posted_at);
CREATE INDEX IF NOT EXISTS idx_tg_scraped_at   ON telegram_posts (scraped_at);
CREATE INDEX IF NOT EXISTS idx_tg_language     ON telegram_posts (language);
"""


def main():
    conn = psycopg2.connect(
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        dbname=POSTGRES_DB,
        user=POSTGRES_USER,
        password=POSTGRES_PASS,
    )
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute(CREATE_TABLE_SQL)
        conn.commit()
        print("[OK] telegram_posts table and indexes created (or already exist).")
    except Exception as exc:
        conn.rollback()
        print(f"[ERROR] Could not create telegram_posts table: {exc}")
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
