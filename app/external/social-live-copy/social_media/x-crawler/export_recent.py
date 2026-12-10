"""Export rows inserted into the DB in the last N hours to an Excel file.

Usage:
    python export_recent.py                  # last 24 hours
    python export_recent.py --hours 6        # last 6 hours
    python export_recent.py --out my.xlsx    # custom file name
"""
import argparse
import json
import os
import re
from datetime import datetime

import pandas as pd
import psycopg2
from dotenv import load_dotenv

LOCAL_TZ = "Asia/Kolkata"
ILLEGAL_XL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")   # control chars Excel rejects

# big/internal columns (embedding, text_search, raw_json, ner_entities) are left out on purpose
POST_COLS = ["tweet_id", "post_url", "keyword", "content_type", "author_id",
             "author_username", "author_name", "author_url", "author_profile_picture",
             "is_verified", "text", "language", "hashtags", "mentions", "external_links",
             "attachments", "is_video", "like_count", "retweet_count", "reply_count",
             "impression_count", "bookmark_count", "quote_count", "is_reply",
             "parent_tweet_id", "conversation_id", "is_ad", "referenced_tweet_id",
             "referenced_full_text", "referenced_author_id", "posted_at", "scraped_at",
             "first_seen_at", "last_seen_at", "is_deleted", "deletion_detected_at",
             "availability_status", "last_checked_at", "missing_since_at", "missing_observations"]
PROFILE_COLS = ["username", "display_name", "verified", "followers_count",
                "following_count", "bio", "location", "join_date", "user_id",
                "profile_image_url", "status", "posts_last_run", "last_scraped_at",
                "ingested_at", "last_updated"]


def fetch(cur, table, cols, time_col, hours, order_by=None):
    cur.execute(
        f"SELECT {','.join(cols)} FROM {table} "
        f"WHERE {time_col} >= now() - make_interval(hours => %s) "
        f"ORDER BY {order_by or time_col} DESC", (hours,))
    return pd.DataFrame(cur.fetchall(), columns=cols)


def clean(df: pd.DataFrame) -> pd.DataFrame:
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s):            # tz-aware -> local, no tz
            df[c] = s.dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)
        elif s.map(lambda v: isinstance(v, (list, dict))).any():  # jsonb -> text
            df[c] = s.map(lambda v: json.dumps(v, ensure_ascii=False)
                          if isinstance(v, (list, dict)) else v)
        if df[c].dtype == object:                               # strip illegal chars, cap length
            df[c] = df[c].map(lambda v: ILLEGAL_XL.sub("", v)[:32000]
                              if isinstance(v, str) else v)
    return df


def style(ws):
    ws.freeze_panes = "A2"
    for col in ws.columns:
        width = max(len(str(c.value)) if c.value is not None else 0 for c in col[:200])
        ws.column_dimensions[col[0].column_letter].width = min(max(width + 2, 10), 60)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    load_dotenv()
    conn = psycopg2.connect(
        host=os.environ["PG_HOST"], port=os.getenv("PG_PORT", "5432"),
        dbname=os.environ["PG_DBNAME"], user=os.environ["PG_USER"],
        password=os.environ["PG_PASSWORD"], connect_timeout=10)

    with conn.cursor() as cur:
        posts = fetch(cur, "x_crawler_posts", POST_COLS, "first_seen_at", args.hours)
        profiles = fetch(cur, "x_crawler_profiles", PROFILE_COLS, "ingested_at", args.hours)
    conn.close()

    out = args.out or f"recent_{args.hours}h_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        for name, df in (("Posts", posts), ("Profiles", profiles)):
            clean(df).to_excel(xw, sheet_name=name, index=False)
            style(xw.sheets[name])

    print(f"Last {args.hours}h -> {len(posts)} posts, {len(profiles)} profiles")
    print(f"Saved: {os.path.abspath(out)}")


if __name__ == "__main__":
    main()