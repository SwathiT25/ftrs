"""
json_writer.py
--------------
Writes the final tweets.json from whatever's currently in SQLite, so the
JSON export always reflects the full deduped dataset (same source of
truth as excel_writer.write_tweets_excel), not just the current run's
batch.

Output shape:
{
    "generated_at": "2026-08-05T09:14:00",
    "tweet_count": 1234,
    "tweets": [ {...}, {...}, ... ]
}
"""

import json
from datetime import datetime

from config import TWEETS_JSON_FILE, PROFILES_JSON_FILE
from database import STRUCTURED_TWEET_FIELDS
from logger import get_logger

log = get_logger(__name__)


def _decode_structured_fields(row: dict) -> dict:
    """
    database.insert_tweets() stores hashtags_list/mentions_list/
    external_links_list/attachments_list/entities as JSON-encoded TEXT,
    since SQLite has no native list/dict column type. Decode them back into
    real lists/dicts here so tweets.json contains proper nested JSON instead
    of an escaped JSON string.
    """
    decoded = dict(row)
    for field in STRUCTURED_TWEET_FIELDS:
        value = decoded.get(field)
        if isinstance(value, str):
            try:
                decoded[field] = json.loads(value)
            except (ValueError, TypeError):
                pass  # leave as-is if it somehow isn't valid JSON
    return decoded


def write_tweets_json(tweet_rows: list) -> None:
    """Write the full set of tweet rows (dicts) to output/tweets.json."""
    rows = [_decode_structured_fields(row) for row in tweet_rows]
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "tweet_count": len(rows),
        "tweets": rows,
    }

    with open(TWEETS_JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)

    log.info("Wrote %d row(s) to %s", len(rows), TWEETS_JSON_FILE)


def write_profiles_json(user_rows: list) -> None:
    """Write the full set of user profiles (username, bio, location, join_date, ...)
    to output/profiles.json."""
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "profile_count": len(user_rows),
        "profiles": user_rows,
    }

    with open(PROFILES_JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)

    log.info("Wrote %d row(s) to %s", len(user_rows), PROFILES_JSON_FILE)
