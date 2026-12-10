"""
utils/truthsocial_db_insert.py
================================
Reads collector.py's output/<topic>/posts.json files (the exact shape
produced by common.make_post_record()) and upserts each post into the
public.truthsocial_posts table created by
sql/truthsocial_tables_mastodon_style.sql.

Uses the SAME DB_* env vars and SQLAlchemy engine pattern as
utils/TruthSocialPipelineLogger.py, so it points at the same
shaktidb_social / public schema without any extra config.

Usage:
    python -m utils.truthsocial_db_insert                # all topics under output/
    python -m utils.truthsocial_db_insert bangladesh_military_defence   # one topic only

Safe to re-run: post_id is the primary key, so ON CONFLICT (post_id)
DO UPDATE refreshes engagement counts / topic_score on posts you've
already inserted instead of erroring or duplicating.
"""

import os
import sys
import json
import logging
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

BASE_DIR = Path(__file__).resolve().parent.parent   # project root (where collector.py lives)
OUTPUT_DIR = BASE_DIR / "output"

load_dotenv(BASE_DIR / ".env")

DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("DB_PORT")
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

DATABASE_URL = (
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

ENGINE = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    connect_args={"connect_timeout": 10},
)

logger = logging.getLogger("truthsocial_db_insert")
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

UPSERT_SQL = text("""
    INSERT INTO truthsocial_posts (
        post_id, url, created_at, text_html, text_plain,
        author_id, author_handle, author_display_name,
        topic, matched_variant, topic_score, media,
        replies_count, reblogs_count, favourites_count,
        source, collected_at
    ) VALUES (
        :post_id, :url, :created_at, :text_html, :text_plain,
        :author_id, :author_handle, :author_display_name,
        :topic, :matched_variant, :topic_score, :media,
        :replies_count, :reblogs_count, :favourites_count,
        :source, :collected_at
    )
    ON CONFLICT (post_id) DO UPDATE SET
        topic_score       = EXCLUDED.topic_score,
        matched_variant   = EXCLUDED.matched_variant,
        replies_count     = EXCLUDED.replies_count,
        reblogs_count     = EXCLUDED.reblogs_count,
        favourites_count  = EXCLUDED.favourites_count,
        collected_at      = EXCLUDED.collected_at
""")


def _row_from_post(post: dict) -> dict:
    """Map a common.make_post_record()-shaped dict onto truthsocial_posts columns."""
    engagement = post.get("engagement") or {}
    return {
        "post_id": post.get("post_id"),
        "url": post.get("url"),
        "created_at": post.get("created_at"),
        "text_html": post.get("text_html"),
        "text_plain": post.get("text_plain", ""),
        "author_id": post.get("author_id"),
        "author_handle": post.get("author_handle"),
        "author_display_name": post.get("author_display_name"),
        "topic": post.get("topic"),
        "matched_variant": post.get("matched_variant"),
        "topic_score": post.get("topic_score", 0.0),
        "media": json.dumps(post.get("media") or []),
        "replies_count": engagement.get("replies", 0),
        "reblogs_count": engagement.get("reblogs", 0),
        "favourites_count": engagement.get("favourites", 0),
        "source": post.get("source"),
        "collected_at": post.get("collected_at"),
    }


def insert_posts_from_file(path: Path) -> dict:
    """Upserts every post in one output/<topic>/posts.json file. Returns counts."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            posts = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.error(f"Could not read {path}: {e}")
        return {"attempted": 0, "inserted_or_updated": 0, "skipped_missing_id": 0}

    attempted = 0
    ok = 0
    skipped = 0

    with ENGINE.begin() as conn:
        for post in posts:
            if not post.get("post_id"):
                skipped += 1
                continue
            attempted += 1
            conn.execute(UPSERT_SQL, _row_from_post(post))
            ok += 1

    logger.info(f"{path.parent.name}: {ok} upserted, {skipped} skipped (missing post_id)")
    return {"attempted": attempted, "inserted_or_updated": ok, "skipped_missing_id": skipped}


def insert_all(topic_filter: str = None) -> dict:
    """Walks output/<topic>/posts.json for every topic (or just one, if
    topic_filter is given) and upserts everything found."""
    if not OUTPUT_DIR.exists():
        logger.error(f"No output/ directory found at {OUTPUT_DIR}")
        return {"attempted": 0, "inserted_or_updated": 0, "skipped_missing_id": 0}

    totals = {"attempted": 0, "inserted_or_updated": 0, "skipped_missing_id": 0}

    for topic_dir in sorted(OUTPUT_DIR.iterdir()):
        if not topic_dir.is_dir():
            continue
        if topic_filter and topic_dir.name != topic_filter:
            continue
        posts_path = topic_dir / "posts.json"
        if not posts_path.exists():
            continue
        counts = insert_posts_from_file(posts_path)
        for k in totals:
            totals[k] += counts[k]

    logger.info(
        f"DONE: {totals['inserted_or_updated']} upserted across all topics, "
        f"{totals['skipped_missing_id']} skipped (missing post_id)"
    )
    return totals


if __name__ == "__main__":
    topic_arg = sys.argv[1] if len(sys.argv) > 1 else None
    insert_all(topic_filter=topic_arg)