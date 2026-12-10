"""
backfill_first_seen.py
=======================
ONE-TIME, OPTIONAL. Run this after you've deployed the fixed ingest.py and
run main.py at least once (so the first_seen_at column actually exists).

Every row inserted BEFORE this fix has first_seen_at = NULL — the column
didn't exist yet when they were written, and ingest.py's ON CONFLICT clause
deliberately never sets it on existing rows (that's the whole point of the
fix — see ingest.py's comments). So daily_ingestion.py will correctly show
those old rows as "not ingested on any day" rather than lying about it.

This script fills in a reasonable APPROXIMATION for those old rows only —
it does NOT touch any row that already has a first_seen_at (i.e. every row
written after the fix, which has a real, meaningful timestamp already).

For each still-NULL row it uses, in order of preference:
    scraped_at        (when the scraper pulled it — closest proxy we have)
    created_at_utc     (when the post/message was made on the platform)
    NOW()               (last resort, only if neither of the above exists)

This is an approximation, not a true historical record — there was no
column capturing "first ingested" before now, so this is the best
reconstruction available from existing data. Safe to run multiple times
(it only ever touches rows still at NULL).

USAGE
-----
    python backfill_first_seen.py            # do it
    python backfill_first_seen.py --dry-run  # just show counts, don't write
"""

import argparse
import os

import psycopg2

POSTGRES_HOST = os.environ.get("PGHOST",     "10.10.116.170")
POSTGRES_PORT = int(os.environ.get("PGPORT", "35432"))
POSTGRES_DB   = os.environ.get("PGDATABASE", "fortress_ntxx_db")
POSTGRES_USER = os.environ.get("PGUSER",     "rakshitha")
POSTGRES_PASS = os.environ.get("PGPASSWORD", "RakshithaModule2026!")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true",
                    help="Only report how many rows would be touched, per platform.")
    args = p.parse_args()

    conn = psycopg2.connect(
        host=POSTGRES_HOST, port=POSTGRES_PORT, dbname=POSTGRES_DB,
        user=POSTGRES_USER, password=POSTGRES_PASS,
    )
    conn.autocommit = False

    with conn.cursor() as cur:
        cur.execute("""
            SELECT platform, COUNT(*) FROM social_posts
            WHERE first_seen_at IS NULL
            GROUP BY platform
            ORDER BY platform;
        """)
        rows = cur.fetchall()

    if not rows:
        print("Nothing to backfill — every row already has first_seen_at.")
        conn.close()
        return

    print("Rows with NULL first_seen_at (candidates for backfill):")
    total = 0
    for platform, count in rows:
        print(f"  {platform:12s} {count:8d}")
        total += count
    print(f"  {'TOTAL':12s} {total:8d}")

    if args.dry_run:
        print("\n--dry-run: no changes made.")
        conn.close()
        return

    print("\nBackfilling (scraped_at -> created_at_utc -> NOW(), in that order)...")
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE social_posts
            SET first_seen_at = COALESCE(scraped_at, created_at_utc, NOW())
            WHERE first_seen_at IS NULL;
        """)
        updated = cur.rowcount
    conn.commit()
    conn.close()

    print(f"Done. Backfilled first_seen_at for {updated} row(s).")
    print(
        "Note: daily_ingestion.py reports for dates before this fix was "
        "deployed will now show these approximate counts — treat them as "
        "reconstructed, not authoritative."
    )


if __name__ == "__main__":
    main()