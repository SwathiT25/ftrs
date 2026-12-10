"""
excel_writer.py
---------------
Writes the final tweets.xlsx from whatever's currently in SQLite, so the
Excel export always reflects the full deduped dataset, not just the
current run's batch.
"""

import pandas as pd

from config import TWEETS_EXCEL_FILE, PROFILES_EXCEL_FILE
from logger import get_logger

log = get_logger(__name__)

TWEET_COLUMNS = [
    "username", "tweet_id", "tweet_text", "created_at", "language", "tweet_url", "post_url",
    "conversation_id", "likes_count", "replies_count", "retweets_count",
    "quotes_count", "views_count", "bookmark_count", "hashtags", "keyword", "mentions", "urls",
    "media_urls", "media_type", "hashtags_list", "mentions_list", "external_links_list",
    "attachments_list", "entities", "is_reply", "is_retweet", "is_quote", "is_video", "is_ad",
    "parent_tweet_id", "content_type", "author_id", "author_username", "author_name",
    "author_url", "author_profile_picture", "is_verified",
]

PROFILE_COLUMNS = [
    "username", "display_name", "bio", "location", "join_date",
    "verified", "followers_count", "following_count", "last_updated",
]


def write_tweets_excel(tweet_rows: list) -> None:
    """Write the full set of tweet rows (dicts) to output/tweets.xlsx."""
    if not tweet_rows:
        log.warning("No tweet rows to write to Excel.")
        df = pd.DataFrame(columns=TWEET_COLUMNS)
    else:
        df = pd.DataFrame(tweet_rows)
        # Keep a stable column order; tolerate extra/missing columns gracefully
        for col in TWEET_COLUMNS:
            if col not in df.columns:
                df[col] = None
        df = df[TWEET_COLUMNS]

    with pd.ExcelWriter(TWEETS_EXCEL_FILE, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="tweets")

    log.info("Wrote %d row(s) to %s", len(df), TWEETS_EXCEL_FILE)


def write_profiles_excel(user_rows: list) -> None:
    """Write the full set of user profiles (bio, location, join_date, ...) to
    output/profiles.xlsx."""
    if not user_rows:
        log.warning("No profile rows to write to Excel.")
        df = pd.DataFrame(columns=PROFILE_COLUMNS)
    else:
        df = pd.DataFrame(user_rows)
        for col in PROFILE_COLUMNS:
            if col not in df.columns:
                df[col] = None
        df = df[PROFILE_COLUMNS]

    with pd.ExcelWriter(PROFILES_EXCEL_FILE, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="profiles")

    log.info("Wrote %d row(s) to %s", len(df), PROFILES_EXCEL_FILE)
