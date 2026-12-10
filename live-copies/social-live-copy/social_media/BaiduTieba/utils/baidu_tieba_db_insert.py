
"""
baidu_tieba_db_insert.py
========================
Upserts Baidu Tieba posts into PostgreSQL table baidu_tieba_posts.

Features:
- Deduplication by post_url
- Connection retries
- Adds missing scraper columns
- Row-level error handling
- Loads the correct BaiduTieba .env
"""

import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import InterfaceError, OperationalError

logger = logging.getLogger("BaiduTiebaScraper.db")

# ------------------------------------------------------------
# PATHS AND ENVIRONMENT
# Supports both:
#   social_media/utils/baidu_tieba_db_insert.py
#   social_media/BaiduTieba/utils/baidu_tieba_db_insert.py
# ------------------------------------------------------------

UTILS_DIR = Path(__file__).resolve().parent

if UTILS_DIR.name.lower() == "utils":
    PARENT_DIR = UTILS_DIR.parent

    if PARENT_DIR.name.lower() == "social_media":
        SOCIAL_MEDIA_DIR = PARENT_DIR
        PROJECT_DIR = SOCIAL_MEDIA_DIR / "BaiduTieba"
    elif PARENT_DIR.name.lower() == "baidutieba":
        PROJECT_DIR = PARENT_DIR
        SOCIAL_MEDIA_DIR = PROJECT_DIR.parent
    else:
        # Fallback for a nonstandard directory layout.
        PROJECT_DIR = PARENT_DIR / "BaiduTieba"
        SOCIAL_MEDIA_DIR = PROJECT_DIR.parent
else:
    SOCIAL_MEDIA_DIR = UTILS_DIR.parent
    PROJECT_DIR = SOCIAL_MEDIA_DIR / "BaiduTieba"

PROJECT_ENV = PROJECT_DIR / ".env"
SHARED_ENV = SOCIAL_MEDIA_DIR.parent / ".env"

# Load shared defaults first.
if SHARED_ENV.is_file():
    load_dotenv(SHARED_ENV, override=False)

# The project-specific .env takes precedence.
if PROJECT_ENV.is_file():
    load_dotenv(PROJECT_ENV, override=True)


def _required_env(name, aliases=()):
    """Return a non-empty environment value, ignoring literal 'None'."""
    for key in (name, *aliases):
        value = os.getenv(key)

        if value is None:
            continue

        value = value.strip()

        if value and value.lower() not in {"none", "null"}:
            return value

    return None


DB_HOST = _required_env("DB_HOST", ("TARGETS_DB_HOST",))
DB_PORT_RAW = _required_env("DB_PORT", ("TARGETS_DB_PORT",))
DB_NAME = _required_env("DB_NAME", ("TARGETS_DB_NAME",))
DB_USER = _required_env("DB_USER", ("TARGETS_DB_USER",))
DB_PASSWORD = _required_env("DB_PASSWORD", ("TARGETS_DB_PASSWORD",))

_missing = [
    name
    for name, value in (
        ("DB_HOST", DB_HOST),
        ("DB_PORT", DB_PORT_RAW),
        ("DB_NAME", DB_NAME),
        ("DB_USER", DB_USER),
        ("DB_PASSWORD", DB_PASSWORD),
    )
    if not value
]

if _missing:
    raise RuntimeError(
        "Missing database settings: "
        + ", ".join(_missing)
        + "\nChecked environment files:"
        + f"\n  Project: {PROJECT_ENV}"
        + f"\n  Shared:  {SHARED_ENV}"
        + "\nCheck the variable names in your .env files."
    )

try:
    DB_PORT = int(DB_PORT_RAW)

    if not 1 <= DB_PORT <= 65535:
        raise ValueError
except (TypeError, ValueError) as exc:
    raise RuntimeError(
        f"Invalid database port {DB_PORT_RAW!r}. "
        f"Expected a number from 1 to 65535. "
        f"Project .env: {PROJECT_ENV}"
    ) from exc

# Never print DB_PASSWORD or the complete connection URL.
logger.info("Baidu Tieba project directory: %s", PROJECT_DIR)
logger.info("Baidu Tieba environment file: %s", PROJECT_ENV)
logger.info("PostgreSQL port configured: %s", DB_PORT)

DATABASE_URL = URL.create(
    drivername="postgresql+psycopg2",
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=DB_PORT,
    database=DB_NAME,
)

ENGINE = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    pool_timeout=30,
    connect_args={
        "connect_timeout": 15,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    },
)

CONN_RETRIES = 3
CONN_RETRY_WAIT = 3.0

NEW_COLUMNS = {
    "tid": "BIGINT",
    "pid": "BIGINT",
    "forum_id": "BIGINT",
    "author_id": "BIGINT",
    "engagement_score": "INTEGER",
    "collection_filter": "TEXT",
    "log_month": "VARCHAR(7)",
    "run_id": "VARCHAR(16)",
}

_columns_ready = False


class DatabaseUnavailable(Exception):
    """Database cannot be reached after retries."""


def _short(exc):
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0] if lines else ''}"


def _retry_connection(func, label):
    last = None

    for attempt in range(1, CONN_RETRIES + 1):
        try:
            return func()

        except (OperationalError, InterfaceError) as exc:
            last = exc

            logger.warning(
                "[DB] %s: connection problem (attempt %d/%d): %s",
                label,
                attempt,
                CONN_RETRIES,
                _short(exc),
            )

            ENGINE.dispose()

            if attempt < CONN_RETRIES:
                time.sleep(CONN_RETRY_WAIT * attempt)

    raise DatabaseUnavailable(
        f"{label}: {_short(last)}"
    ) from last


def _ensure_columns_once():
    with ENGINE.begin() as conn:
        for col, typ in NEW_COLUMNS.items():
            # Column names/types come from the fixed dictionary above.
            conn.execute(
                text(
                    f"ALTER TABLE baidu_tieba_posts "
                    f"ADD COLUMN IF NOT EXISTS {col} {typ}"
                )
            )

        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS "
                "idx_baidu_tieba_posts_log_month "
                "ON baidu_tieba_posts (log_month)"
            )
        )


def ensure_columns():
    global _columns_ready

    if _columns_ready:
        return

    _retry_connection(_ensure_columns_once, "ensure_columns")
    _columns_ready = True


UPSERT_SQL = text("""
INSERT INTO baidu_tieba_posts (
    post_url, forum, author_name, author_url, is_verified,
    title, content, keyword_used, category,
    like_count, reply_count, posted_time, collected_time,
    platform, raw_data,
    tid, pid, forum_id, author_id, engagement_score,
    collection_filter, log_month, run_id
) VALUES (
    :post_url, :forum, :author_name, :author_url, :is_verified,
    :title, :content, :keyword_used, :category,
    :like_count, :reply_count, :posted_time, :collected_time,
    :platform, CAST(:raw_data AS JSONB),
    :tid, :pid, :forum_id, :author_id, :engagement_score,
    :collection_filter, :log_month, :run_id
)
ON CONFLICT (post_url) DO UPDATE SET
    like_count = EXCLUDED.like_count,
    reply_count = EXCLUDED.reply_count,
    engagement_score = EXCLUDED.engagement_score,
    raw_data = EXCLUDED.raw_data
""")


def _first(post, *keys, default=None):
    for key in keys:
        value = post.get(key)

        if value not in (None, "", []):
            return value

    return default


def _parse_posted_time(value):
    if not value:
        return None

    if isinstance(value, datetime):
        return value

    if not isinstance(value, str):
        return None

    # Support common timestamp formats.
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
    ):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None
        )
    except (ValueError, TypeError):
        return None


def _as_int(value, default=0):
    if value in (None, ""):
        return default

    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return default


def _optional_int(value):
    if value in (None, ""):
        return None

    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return None


def _build_params(post, url):
    collected_time = (
        _parse_posted_time(
            _first(post, "collected_time", "collectedTime")
        )
        or datetime.now()
    )

    return {
        "post_url": str(url),
        "forum": _first(post, "forum", "forumName", "forum_name"),
        "author_name": _first(
            post, "authorName", "author_name", "author", "nickname"
        ),
        "author_url": _first(
            post, "authorUrl", "author_url", "authorProfileUrl"
        ),
        "is_verified": bool(
            _first(post, "isVerified", "is_verified", default=False)
        ),
        "title": _first(post, "title"),
        "content": _first(post, "content", "text"),
        "keyword_used": post.get("keyword_used"),
        "category": post.get("category"),
        "like_count": _as_int(
            _first(post, "likeCount", "like_count", "likes", default=0)
        ),
        "reply_count": _as_int(
            _first(
                post,
                "replyCount",
                "reply_count",
                "replies",
                "commentCount",
                default=0,
            )
        ),
        "posted_time": _parse_posted_time(
            _first(post, "posted_time", "postedTime")
        ),
        "collected_time": collected_time,
        "platform": _first(
            post, "Platform", "platform", default="Baidu Tieba"
        ),
        "raw_data": json.dumps(post, ensure_ascii=False, default=str),
        "tid": _optional_int(post.get("tid")),
        "pid": _optional_int(post.get("pid")),
        "forum_id": _optional_int(post.get("forum_id")),
        "author_id": _optional_int(post.get("author_id")),
        "engagement_score": _optional_int(post.get("engagement_score")),
        "collection_filter": post.get("collection_filter"),
        "log_month": (
            post.get("log_month")
            or collected_time.strftime("%Y-%m")
        ),
        "run_id": post.get("run_id"),
    }


def _upsert_one(params):
    with ENGINE.begin() as conn:
        conn.execute(UPSERT_SQL, params)


def upsert_posts(posts):
    upserted = 0
    errors = 0
    skipped = 0

    ensure_columns()

    for post in posts:
        if not isinstance(post, dict):
            skipped += 1
            logger.warning("[DB] Skipping a post that is not a JSON object.")
            continue

        url = _first(post, "url", "post_url", "postUrl", "link")

        if not url:
            skipped += 1
            continue

        try:
            params = _build_params(post, url)

            _retry_connection(
                lambda p=params: _upsert_one(p),
                f"upsert {url}",
            )

            upserted += 1

        except DatabaseUnavailable:
            logger.error(
                "[DB] Database unavailable. "
                "Aborting batch after %d successful upserts.",
                upserted,
            )
            raise

        except Exception as exc:
            errors += 1
            logger.error(
                "[DB] Failed to upsert %s: %s",
                url,
                _short(exc),
            )

    return {
        "upserted": upserted,
        "errors": errors,
        "skipped": skipped,
    }


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    path = (
        Path(sys.argv[1]).resolve()
        if len(sys.argv) > 1
        else PROJECT_DIR / "data" / "baidu_tieba_posts.json"
    )

    if not path.is_file():
        print(f"JSON file not found: {path}")
        sys.exit(1)

    with path.open("r", encoding="utf-8") as file:
        data = json.load(file)

    if not isinstance(data, list):
        print("Expected the JSON file to contain a list of posts.")
        sys.exit(1)

    try:
        result = upsert_posts(data)
    except DatabaseUnavailable as exc:
        print(f"Database unavailable: {exc}")
        sys.exit(1)

    print(
        f"Upserted {result['upserted']} posts "
        f"({result['errors']} errors, {result['skipped']} skipped) "
        f"from {path}"
    )
