"""
postgres_writer.py
-------------------
Pushes parsed tweet rows into an EXISTING Postgres/Supabase `twitter_posts`
table (this code does not create the table -- it assumes you already have
one matching the schema below, and just writes into it).

Expected table shape (from the schema you provided):

    id                       bigint / integer, PK, auto (never written by us)
    tweet_id                 text NOT NULL      <- needs a UNIQUE constraint,
                                                    see REQUIRED SETUP below
    post_url                 text
    keyword                  text
    content_type             text                  "tweet" | "reply" | "retweet" | "quote"
    author_id                text
    author_username          text
    author_name               text
    author_url                text
    author_profile_picture    text
    is_verified                boolean
    text                        text
    language                    text
    hashtags                    jsonb   e.g. ["Neet", "Education"]
    mentions                    jsonb   e.g. ["someuser"]
    external_links               jsonb   e.g. ["https://..."]
    attachments                   jsonb   e.g. [{"type": "photo", "url": "..."}]
    is_video                       boolean
    like_count / retweet_count / reply_count / impression_count /
        bookmark_count / quote_count                integer
    is_reply                        boolean
    parent_tweet_id                  text
    is_ad                             boolean
    posted_at                          timestamptz
    scraped_at                          timestamptz
    inserted_at                          timestamptz NOT NULL DEFAULT now()  <- never written by us
    entities                              jsonb (full raw hashtags/mentions/urls/media bundle)

NOT written by this module (see README "Postgres / Supabase sync" section
for why):
    id            -- Postgres generates this
    inserted_at   -- Postgres default now() handles this on first insert
    embedding     -- needs a separate embedding-model API call; left NULL
    text_search   -- assumed to be a generated/trigger-maintained tsvector;
                     writing to it directly would error if it's GENERATED

REQUIRED ONE-TIME SETUP (run this once in your Supabase/Postgres SQL editor,
if you haven't already -- ON CONFLICT below needs it):

    ALTER TABLE twitter_posts ADD CONSTRAINT twitter_posts_tweet_id_key UNIQUE (tweet_id);
"""

from datetime import datetime, timezone
from typing import Optional

import psycopg2
import psycopg2.extras

from config import DATABASE_URL
from logger import get_logger

log = get_logger(__name__)


class PostgresNotConfiguredError(Exception):
    """Raised when DATABASE_URL isn't set but a Postgres write was attempted."""


# Columns we actually INSERT/UPDATE. Deliberately excludes id, inserted_at,
# embedding, text_search -- see module docstring for why.
_COLUMNS = [
    "tweet_id", "post_url", "keyword", "content_type",
    "author_id", "author_username", "author_name", "author_url", "author_profile_picture",
    "is_verified", "text", "language",
    "hashtags", "mentions", "external_links", "attachments", "is_video",
    "like_count", "retweet_count", "reply_count", "impression_count",
    "bookmark_count", "quote_count",
    "is_reply", "parent_tweet_id", "is_ad",
    "posted_at", "scraped_at", "entities",
]

# On a re-scraped tweet_id, only refresh the fields that actually change
# over time (engagement numbers) -- leave text/author/etc alone.
_UPDATE_ON_CONFLICT = [
    "like_count", "retweet_count", "reply_count", "impression_count",
    "bookmark_count", "quote_count", "scraped_at",
]


def _get_connection():
    if not DATABASE_URL:
        raise PostgresNotConfiguredError(
            "DATABASE_URL is not set in .env -- add your Postgres/Supabase "
            "connection string to enable syncing to twitter_posts."
        )
    return psycopg2.connect(DATABASE_URL)


def _parse_twitter_date(date_str: Optional[str]) -> Optional[datetime]:
    """
    Twitter's raw created_at looks like 'Wed Aug 05 09:00:00 +0000 2026'.
    Postgres' timestamptz columns need a real datetime, not that string.
    Returns None (-> SQL NULL) if it can't be parsed, rather than raising --
    one malformed date shouldn't fail an entire batch insert.
    """
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, "%a %b %d %H:%M:%S %z %Y")
    except (ValueError, TypeError):
        log.debug("Could not parse tweet date %r for Postgres -- storing NULL.", date_str)
        return None


def _row_to_values(row: dict, scraped_at: datetime) -> tuple:
    return (
        row.get("tweet_id"),
        row.get("post_url") or row.get("tweet_url"),
        row.get("keyword"),
        row.get("content_type"),
        row.get("author_id"),
        row.get("author_username") or row.get("username"),
        row.get("author_name"),
        row.get("author_url"),
        row.get("author_profile_picture"),
        row.get("is_verified"),
        row.get("tweet_text"),
        row.get("language"),
        psycopg2.extras.Json(row.get("hashtags_list") or []),
        psycopg2.extras.Json(row.get("mentions_list") or []),
        psycopg2.extras.Json(row.get("external_links_list") or []),
        psycopg2.extras.Json(row.get("attachments_list") or []),
        row.get("is_video"),
        row.get("likes_count"),
        row.get("retweets_count"),
        row.get("replies_count"),
        row.get("views_count"),
        row.get("bookmark_count"),
        row.get("quotes_count"),
        row.get("is_reply"),
        row.get("parent_tweet_id"),
        row.get("is_ad"),
        _parse_twitter_date(row.get("created_at")),
        scraped_at,
        psycopg2.extras.Json(row.get("entities") or {}),
    )


def upsert_posts(tweet_rows: list) -> int:
    """
    Insert/refresh a batch of parsed tweet rows into twitter_posts.

    Returns the number of rows processed (inserted or updated). Returns 0
    for an empty input without touching the database. Raises
    PostgresNotConfiguredError if DATABASE_URL isn't set -- callers (main.py)
    should catch that once, log it, and skip Postgres sync for the run
    rather than crashing the whole pipeline.
    """
    if not tweet_rows:
        return 0

    scraped_at = datetime.now(timezone.utc)
    values = [_row_to_values(row, scraped_at) for row in tweet_rows]

    update_clause = ", ".join(f"{col} = EXCLUDED.{col}" for col in _UPDATE_ON_CONFLICT)
    sql = f"""
        INSERT INTO twitter_posts ({", ".join(_COLUMNS)})
        VALUES %s
        ON CONFLICT (tweet_id) DO UPDATE SET {update_clause}
    """

    conn = _get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, sql, values)
                affected = cur.rowcount
        log.info("Postgres: upserted %d row(s) into twitter_posts", affected)
        return affected
    finally:
        conn.close()
