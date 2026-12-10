from __future__ import annotations

import logging
import os

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from .client import ChirpWireError
from .config import DEFAULT_LOOKBACK_HOURS, DEFAULT_MAX_PAGES, PROJECT_ROOT, HashtagConfig

logger = logging.getLogger("chirpwire.hashtag_db")

# ChirpWire shares the monitor_targets table with other platforms' collectors
# (platform/target_type columns). The table's own auto-increment `id` is a
# single sequence shared across every platform, so it isn't meaningful to us
# as a stable per-hashtag label. Our own numbering instead lives in
# extra->>'src_id' (same convention already used by other platforms in this
# table) - see plan.md / conversation history for the full reasoning.
PLATFORM = "chirpwire"
TARGET_TYPE = "hashtag"

REQUIRED_DB_ENV_VARS = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")


def get_connection() -> psycopg.Connection:
    load_dotenv(PROJECT_ROOT / ".env")
    missing = [var for var in REQUIRED_DB_ENV_VARS if not os.environ.get(var)]
    if missing:
        raise ChirpWireError(
            f"Missing required .env variable(s): {', '.join(missing)} - see .env.example"
        )
    try:
        return psycopg.connect(
            host=os.environ["DB_HOST"],
            port=os.environ["DB_PORT"],
            dbname=os.environ["DB_NAME"],
            user=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"],
            row_factory=dict_row,
        )
    except psycopg.OperationalError as exc:
        raise ChirpWireError(f"Could not connect to the database: {exc}") from exc


def load_hashtags_from_db() -> list[HashtagConfig]:
    """Load enabled ChirpWire hashtag targets from monitor_targets, ordered
    by sort_order (which mirrors our own src_id numbering).
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT value, sort_order, extra
                FROM monitor_targets
                WHERE platform = %s AND target_type = %s AND enabled = true
                ORDER BY sort_order
                """,
                (PLATFORM, TARGET_TYPE),
            )
            rows = cur.fetchall()

    hashtags: list[HashtagConfig] = []
    for row in rows:
        extra = row["extra"] or {}
        src_id = extra.get("src_id")
        if src_id is None:
            logger.warning(
                "Skipping monitor_targets row with value=%r: no extra.src_id set.",
                row["value"],
            )
            continue
        hashtags.append(
            HashtagConfig(
                id=int(src_id),
                tag=row["value"].lstrip("#"),
                lookback_hours=DEFAULT_LOOKBACK_HOURS,
                max_pages=DEFAULT_MAX_PAGES,
            )
        )
    # TEST ONLY: SCRAPER_TEST_TARGET_LIMIT=N keeps the first N hashtags.
    try:
        _limit = int(os.environ.get("SCRAPER_TEST_TARGET_LIMIT", "") or 0)
    except ValueError:
        _limit = 0
    return hashtags[:_limit] if _limit > 0 else hashtags
