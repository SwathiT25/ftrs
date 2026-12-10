"""One-time (and re-runnable) backfill: reads output/output.jsonl and
inserts matching rows into the shared weibo_posts table.

Not part of the runtime app — run manually. Defaults to a dry run (prints
what would be inserted, writes nothing); pass --execute to actually
insert.

Idempotent: relies on weibo_posts' existing unique constraint on
weibo_id and skips (ON CONFLICT DO NOTHING) anything already present, so
running this more than once is safe — including re-running it later to
catch up on rows that output.jsonl has but a live run's DB write missed
(e.g. after a DB outage), not just the rows that exist today.

Usage:
    python scripts/backfill_posts_to_db.py            # dry run
    python scripts/backfill_posts_to_db.py --execute   # actually insert
"""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.apify_runner import CHINA_TZ  # noqa: E402
from src.storage import _get_post_id  # noqa: E402

INSERT_SQL = """
    INSERT INTO weibo_posts
        (weibo_id, bid, keyword, author_id, author_name, author_profile_url,
         post_url, text, posted_at, source, forwarded, video_url, pics,
         topics, at_users, retweet_id, reposts_count, comments_count,
         attitudes_count, location, scraped_at, raw_json)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s)
    ON CONFLICT (weibo_id) DO NOTHING
"""


def _safe_int(value):
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _parse_posted_at(value):
    """Weibo's postedAt/created_at strings ("YYYY-MM-DD HH:MM") carry no
    timezone marker; they're known to be China Standard Time."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=CHINA_TZ)
    except ValueError:
        return None


def _parse_scraped_at(value):
    """_fetchedAt/processedAt are ISO 8601 UTC strings with a 'Z' suffix."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def build_post_params(row):
    """Returns (params_tuple, skip_reason). skip_reason is None on success,
    else a short string explaining why this row can't be inserted at all
    (only a missing weibo_id is fatal — everything else maps to NULL on
    failure to parse, rather than skipping the whole row)."""
    weibo_id = _get_post_id(row)
    if weibo_id is None:
        return None, "missing weibo_id"

    author_name = row.get("screenName") or row.get("userName") or row.get("screen_name")
    posted_at = _parse_posted_at(row.get("postedAt") or row.get("created_at"))
    scraped_at = _parse_scraped_at(row.get("_fetchedAt") or row.get("processedAt"))

    params = (
        weibo_id,
        row.get("bid"),
        row.get("_sourceKeyword"),
        row.get("userId") or row.get("user_id"),
        author_name,
        row.get("userPageUrl"),
        row.get("weiboPageUrl"),
        row.get("text"),
        posted_at,
        row.get("source"),
        row.get("forwarded"),
        row.get("videoUrl") or row.get("video_url"),
        psycopg2.extras.Json(row.get("pics") or []),
        psycopg2.extras.Json(row.get("topics") or []),
        psycopg2.extras.Json(row.get("atUsers") or []),
        row.get("retweetId") or row.get("retweet_id"),
        _safe_int(row.get("reposts_count") or row.get("repostCount")),
        _safe_int(row.get("comments_count") or row.get("commentCount")),
        _safe_int(row.get("attitudes_count") or row.get("attitudeCount")),
        row.get("location"),
        scraped_at,
        psycopg2.extras.Json(row),
    )
    return params, None


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually insert into the database. Without this flag, only prints what would happen.",
    )
    args = parser.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")

    output_path = PROJECT_ROOT / "output" / "output.jsonl"
    if not output_path.exists():
        print(f"{output_path} does not exist. Nothing to backfill.", file=sys.stderr)
        sys.exit(1)

    rows_read = 0
    skipped_rows = []
    params_list = []
    with output_path.open("r", encoding="utf-8") as f:
        for line_num, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            rows_read += 1
            row = json.loads(line)
            params, skip_reason = build_post_params(row)
            if skip_reason is not None:
                skipped_rows.append((line_num, skip_reason))
                continue
            params_list.append(params)

    print(f"Read {rows_read} row(s) from {output_path}.")
    if skipped_rows:
        print(f"Skipped {len(skipped_rows)} row(s) that could not be mapped at all:")
        for line_num, reason in skipped_rows[:10]:
            print(f"  line {line_num}: {reason}")
    print(f"{len(params_list)} row(s) ready to insert.")
    print()

    if not args.execute:
        print("DRY RUN — nothing will be written. Pass --execute to actually insert.")
        for params in params_list[:3]:
            print(f"  weibo_id={params[0]!r} keyword={params[2]!r} posted_at={params[8]!r}")
        if len(params_list) > 3:
            print(f"  ... and {len(params_list) - 3} more")
        print()
        print(
            f"Would attempt to insert {len(params_list)} row(s) (rows whose weibo_id "
            "already exists in weibo_posts would be skipped, not duplicated or overwritten)."
        )
        return

    conn = psycopg2.connect(
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ["DB_HOST"],
        port=os.environ["DB_PORT"],
    )
    try:
        inserted = 0
        with conn.cursor() as cur:
            for params in params_list:
                cur.execute(INSERT_SQL, params)
                inserted += cur.rowcount
                conn.commit()
        skipped_as_duplicate = len(params_list) - inserted
        print(f"Inserted {inserted} row(s); {skipped_as_duplicate} already existed and were skipped.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
