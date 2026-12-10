"""
database.py
-----------
SQLite persistence layer.

Two tables:
    users  (username PRIMARY KEY)
    tweets (tweet_id PRIMARY KEY)  -- INSERT OR IGNORE gives us dedup for free

Kept deliberately simple (raw sqlite3, no ORM) since the schema is small
and stable; swap in SQLAlchemy later if the project grows.
"""

import json
import sqlite3
from contextlib import contextmanager
from typing import Iterable

from config import SQLITE_DB_FILE
from logger import get_logger

log = get_logger(__name__)

# Tweet fields that are Python lists/dicts in the parsed row (parser.py) but
# have no native SQLite column type -- stored here as JSON-encoded TEXT, and
# decoded back into real lists/dicts by json_writer.py when building
# tweets.json. excel_writer.py leaves them as JSON text (a spreadsheet cell
# can't hold a nested structure either way).
STRUCTURED_TWEET_FIELDS = (
    "hashtags_list", "mentions_list", "external_links_list", "attachments_list", "entities",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username         TEXT PRIMARY KEY,
    display_name     TEXT,
    verified         INTEGER,
    followers_count  INTEGER,
    following_count  INTEGER,
    bio              TEXT,
    location         TEXT,
    join_date        TEXT,
    last_updated     TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tweets (
    tweet_id                TEXT PRIMARY KEY,
    username                TEXT NOT NULL,
    tweet_text               TEXT,
    created_at                TEXT,
    language                   TEXT,
    tweet_url                   TEXT,
    post_url                     TEXT,
    conversation_id                TEXT,
    likes_count                     INTEGER,
    replies_count                    INTEGER,
    retweets_count                    INTEGER,
    quotes_count                       INTEGER,
    views_count                         INTEGER,
    bookmark_count                       INTEGER,
    hashtags                              TEXT,
    keyword                                TEXT,
    mentions                                TEXT,
    urls                                     TEXT,
    media_urls                                TEXT,
    media_type                                 TEXT,
    hashtags_list                               TEXT,
    mentions_list                                TEXT,
    external_links_list                           TEXT,
    attachments_list                               TEXT,
    entities                                        TEXT,
    is_reply                                         INTEGER,
    is_retweet                                        INTEGER,
    is_quote                                           INTEGER,
    is_video                                            INTEGER,
    is_ad                                                INTEGER,
    parent_tweet_id                                       TEXT,
    content_type                                           TEXT,
    author_id                                               TEXT,
    author_username                                          TEXT,
    author_name                                               TEXT,
    author_url                                                 TEXT,
    author_profile_picture                                      TEXT,
    is_verified                                                  INTEGER,
    inserted_at              TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (username) REFERENCES users(username)
);

CREATE INDEX IF NOT EXISTS idx_tweets_username ON tweets(username);
"""


@contextmanager
def get_connection():
    conn = sqlite3.connect(SQLITE_DB_FILE)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create tables/indexes if they don't already exist. Safe to call every run."""
    with get_connection() as conn:
        conn.executescript(_SCHEMA)
        _migrate_add_missing_columns(conn)
    log.info("SQLite database ready at %s", SQLITE_DB_FILE)


def _migrate_add_missing_columns(conn: sqlite3.Connection) -> None:
    """
    Lightweight migration for databases created before certain columns
    existed. CREATE TABLE IF NOT EXISTS won't add columns to an already-existing
    table, so we add them here if missing. Safe to run every startup.
    """
    users_existing = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
    for column in ("bio", "location", "join_date"):
        if column not in users_existing:
            conn.execute(f"ALTER TABLE users ADD COLUMN {column} TEXT")
            log.info("Migrated: added missing column users.%s", column)

    tweets_existing = {row["name"] for row in conn.execute("PRAGMA table_info(tweets)")}
    tweets_text_columns = (
        "keyword", "post_url", "hashtags_list", "mentions_list", "external_links_list",
        "attachments_list", "entities", "parent_tweet_id", "content_type", "author_id",
        "author_username", "author_name", "author_url", "author_profile_picture",
    )
    for column in tweets_text_columns:
        if column not in tweets_existing:
            conn.execute(f"ALTER TABLE tweets ADD COLUMN {column} TEXT")
            log.info("Migrated: added missing column tweets.%s", column)

    tweets_integer_columns = ("bookmark_count", "is_video", "is_ad", "is_verified")
    for column in tweets_integer_columns:
        if column not in tweets_existing:
            conn.execute(f"ALTER TABLE tweets ADD COLUMN {column} INTEGER")
            log.info("Migrated: added missing column tweets.%s", column)


def upsert_user(user_row: dict) -> None:
    """Insert or update a user's profile info."""
    if not user_row.get("username"):
        return
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (
                username, display_name, verified, followers_count, following_count,
                bio, location, join_date
            )
            VALUES (
                :username, :display_name, :verified, :followers_count, :following_count,
                :bio, :location, :join_date
            )
            ON CONFLICT(username) DO UPDATE SET
                display_name=excluded.display_name,
                verified=excluded.verified,
                followers_count=excluded.followers_count,
                following_count=excluded.following_count,
                bio=excluded.bio,
                location=excluded.location,
                join_date=excluded.join_date,
                last_updated=CURRENT_TIMESTAMP
            """,
            user_row,
        )


def insert_tweets(tweet_rows: Iterable[dict]) -> int:
    """
    Insert tweets, skipping any tweet_id already present (dedup).
    Returns the number of *new* rows actually inserted.

    Binds fresh per-row dicts for the SQL parameters rather than mutating
    the caller's row objects in place -- the same rows are also handed to
    postgres_writer.upsert_posts() right after this call (see main.py), and
    that path needs STRUCTURED_TWEET_FIELDS (hashtags_list, entities, etc.)
    as real Python lists/dicts, not the JSON-encoded text this function
    stores them as in SQLite.
    """
    rows = list(tweet_rows)
    if not rows:
        return 0

    bind_rows = []
    for row in rows:
        bind_row = dict(row)
        for field in STRUCTURED_TWEET_FIELDS:
            default = {} if field == "entities" else []
            bind_row[field] = json.dumps(row.get(field) if row.get(field) is not None else default)
        bind_rows.append(bind_row)

    with get_connection() as conn:
        cursor = conn.executemany(
            """
            INSERT OR IGNORE INTO tweets (
                tweet_id, username, tweet_text, created_at, language, tweet_url,
                post_url, conversation_id, likes_count, replies_count, retweets_count,
                quotes_count, views_count, bookmark_count, hashtags, keyword, mentions,
                urls, media_urls, media_type, hashtags_list, mentions_list,
                external_links_list, attachments_list, entities, is_reply, is_retweet,
                is_quote, is_video, is_ad, parent_tweet_id, content_type, author_id,
                author_username, author_name, author_url, author_profile_picture, is_verified
            ) VALUES (
                :tweet_id, :username, :tweet_text, :created_at, :language, :tweet_url,
                :post_url, :conversation_id, :likes_count, :replies_count, :retweets_count,
                :quotes_count, :views_count, :bookmark_count, :hashtags, :keyword, :mentions,
                :urls, :media_urls, :media_type, :hashtags_list, :mentions_list,
                :external_links_list, :attachments_list, :entities, :is_reply, :is_retweet,
                :is_quote, :is_video, :is_ad, :parent_tweet_id, :content_type, :author_id,
                :author_username, :author_name, :author_url, :author_profile_picture, :is_verified
            )
            """,
            bind_rows,
        )
        return cursor.rowcount


def get_existing_tweet_ids(tweet_ids: Iterable[str]) -> set:
    """Given a batch of tweet_ids, return which ones already exist in the DB."""
    ids = list(tweet_ids)
    if not ids:
        return set()
    placeholders = ",".join("?" for _ in ids)
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT tweet_id FROM tweets WHERE tweet_id IN ({placeholders})", ids
        ).fetchall()
        return {r["tweet_id"] for r in rows}


def fetch_all_tweets() -> list:
    """Return every stored tweet as a list of dicts (used by excel_writer)."""
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM tweets ORDER BY username, created_at DESC").fetchall()
        return [dict(r) for r in rows]


def fetch_all_users() -> list:
    """Return every stored user profile as a list of dicts (used for the profiles export)."""
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY username").fetchall()
        return [dict(r) for r in rows]
