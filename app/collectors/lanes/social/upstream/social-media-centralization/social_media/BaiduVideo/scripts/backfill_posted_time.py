"""
One-off: fill posted_time for rows the OLD code left NULL (review 1: the old
parser could not read relative Chinese dates such as '1个月前').

Re-derives posted_time from published_date, resolved against the row's own
raw_data->>'searchTimestamp' (falling back to collected_time), using the same
parser the scraper now uses.

    python scripts/backfill_posted_time.py --dry-run     # show what would change
    python scripts/backfill_posted_time.py               # apply
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from utils.date_parser import parse_published, to_naive_utc  # noqa: E402
from utils.db import get_engine  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    engine = get_engine()
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT id, published_date, raw_data->>'searchTimestamp', collected_time
              FROM baidu_video_posts
             WHERE posted_time IS NULL AND published_date IS NOT NULL
        """)).fetchall()

    updates, unparseable = [], 0
    for rid, published, search_ts, collected in rows:
        ref = to_naive_utc(search_ts) or collected
        parsed = parse_published(published, reference=ref)
        if parsed is None:
            unparseable += 1
            continue
        updates.append({"id": rid, "t": parsed.dt, "p": parsed.precision})

    print(f"candidates={len(rows)} parseable={len(updates)} unparseable={unparseable}")
    if args.dry_run or not updates:
        return
    with engine.begin() as c:
        c.execute(text("UPDATE baidu_video_posts SET posted_time = :t, posted_time_precision = :p WHERE id = :id"),
                  updates)
    print(f"updated {len(updates)} row(s)")


if __name__ == "__main__":
    main()
