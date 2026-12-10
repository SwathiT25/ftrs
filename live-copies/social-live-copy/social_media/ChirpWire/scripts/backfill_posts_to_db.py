"""One-time backfill: load existing output/output.jsonl records into the
chirpwire_posts table (already exists in the DB - this script does not
create it, only inserts into it).

chirpwire_posts has UNIQUE(post_id), but output.jsonl intentionally stores
one line per (post_id, hashtag_queried) - the same post matching two tracked
hashtags gets two lines (see storage.append_posts). INSERT ... ON CONFLICT
(post_id) DO NOTHING collapses that at insert time: processed in file order,
the hashtag that discovered a post first (its earliest line in the file)
wins the stored hashtag_queried value; later duplicate lines for the same
post are silent no-ops.

author_profile_url has no equivalent field on ParsedPost/output.jsonl (only
the already-truncated author_handle was ever kept) - it's recovered here by
re-parsing each record's own stored raw_html, no new network request needed.

Idempotent and safely re-runnable: already-inserted post_ids are skipped via
ON CONFLICT, and commits happen every COMMIT_EVERY rows (not once at the end)
so a failure partway through only loses the current uncommitted batch.

Usage:
    python scripts/backfill_posts_to_db.py
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

# Windows consoles default to a legacy codepage (cp1252) that can't encode
# Arabic/Bengali/etc. post text; reconfigure so printing progress never
# crashes the backfill partway through regardless of terminal encoding.
sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup

from chirpwire_collector import storage
from chirpwire_collector.hashtag_db import get_connection

COMMIT_EVERY = 200

INSERT_SQL = """
INSERT INTO chirpwire_posts (
    post_id, thread_url, author_handle, author_name, author_profile_url,
    post_text, hashtags, media, relative_time_text, posted_at, fetched_at,
    hashtag_queried, raw_html
) VALUES (
    %(post_id)s, %(thread_url)s, %(author_handle)s, %(author_name)s, %(author_profile_url)s,
    %(post_text)s, %(hashtags)s, %(media)s, %(relative_time_text)s, %(posted_at)s, %(fetched_at)s,
    %(hashtag_queried)s, %(raw_html)s
)
ON CONFLICT (post_id) DO NOTHING
"""


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def _author_profile_url(raw_html: str | None) -> str | None:
    if not raw_html:
        return None
    soup = BeautifulSoup(raw_html, "html.parser")
    link = soup.select_one(".post-username a[href]")
    return link.get("href") if link else None


def _to_row(record: dict) -> dict | None:
    post_id = record.get("post_id")
    if not post_id:
        return None
    raw_html = record.get("raw_html")
    return {
        "post_id": post_id,
        "thread_url": record.get("thread_url"),
        "author_handle": record.get("author_handle"),
        "author_name": record.get("author_name"),
        "author_profile_url": _author_profile_url(raw_html),
        "post_text": record.get("text"),
        "hashtags": json.dumps(record.get("hashtags") or []),
        "media": json.dumps(record.get("media") or []),
        "relative_time_text": record.get("relative_time_text"),
        "posted_at": _parse_dt(record.get("estimated_time_utc")),
        "fetched_at": _parse_dt(record.get("fetched_at")),
        "hashtag_queried": record.get("hashtag_queried"),
        "raw_html": raw_html,
    }


def main() -> int:
    path = storage.output_file()
    if not path.exists():
        print(f"No {path} found - nothing to backfill.")
        return 0

    print(f"Backfilling from {path} into chirpwire_posts ...")

    lines_read = 0
    skipped_malformed = 0
    inserted = 0
    skipped_duplicate = 0
    pending = 0

    with get_connection() as conn:
        with conn.cursor() as cur:
            for record in storage._iter_records(path):
                lines_read += 1
                row = _to_row(record)

                if row is None:
                    skipped_malformed += 1
                    print(f"  SKIP (missing post_id) at line {lines_read}: {record!r}")
                    continue

                cur.execute(INSERT_SQL, row)
                if cur.rowcount:
                    inserted += 1
                else:
                    skipped_duplicate += 1

                pending += 1
                if pending >= COMMIT_EVERY:
                    conn.commit()
                    print(f"  ... committed through line {lines_read} "
                          f"(inserted={inserted} duplicates={skipped_duplicate})")
                    pending = 0

            if pending:
                conn.commit()

    print()
    print(
        f"Done. lines_read={lines_read} inserted={inserted} "
        f"skipped_duplicate={skipped_duplicate} skipped_malformed={skipped_malformed}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
