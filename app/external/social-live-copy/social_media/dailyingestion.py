"""
daily_ingestion.py
===================
Per-platform ingestion counts for a single day, or a rolling multi-day matrix.

Answers exactly: "how many records were ingested into each platform
yesterday / on 2026-07-20 / over the last 7 days".

INGEST_COL — which column counts as "ingested"
------------------------------------------------
Uses `first_seen_at`, not `updated_at`.

`updated_at` is refreshed on EVERY write ingest.py makes to a row —
including re-processing an old record that a platform's scraper re-emits
because its output file is cumulative (telegram_posts.json,
facebook_trending_posts.json, instagram_posts.json, snapchat_posts.json all
hold full history, not just new records; youtube's/linkedin's *.jsonl dirs
keep every day's file and all of them get reloaded every run). So
`updated_at` answers "was this row touched today", which for those
platforms is close to "everything", not "what's new today".

`first_seen_at` is set once, by the DB's own DEFAULT NOW() on a row's first
INSERT, and ingest.py's ON CONFLICT clause deliberately never overwrites it
— so it stays put no matter how many times that same post/pin/message gets
re-ingested later. That's the column that actually answers "how many NEW
records landed today".

If your ingest.py predates this column, run this once to check:
    \\d social_posts                                   (in psql)
or:
    SELECT column_name FROM information_schema.columns
    WHERE table_name = 'social_posts';
and change INGEST_COL below to whatever column is actually appropriate.

USAGE
-----
    python daily_ingestion.py                     # yesterday, all platforms
    python daily_ingestion.py --date today
    python daily_ingestion.py --date 2026-07-20    # specific day
    python daily_ingestion.py --days 7             # matrix: last 7 days x platform
"""

import argparse
import datetime as dt
import os

import psycopg2
import psycopg2.extras
from tabulate import tabulate

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG — same defaults as view.py, override via env vars if needed
# ─────────────────────────────────────────────────────────────────────────────
POSTGRES_HOST = os.environ.get("PGHOST",     "10.10.116.170")
POSTGRES_PORT = int(os.environ.get("PGPORT", "35432"))
POSTGRES_DB   = os.environ.get("PGDATABASE", "fortress_ntxx_db")
POSTGRES_USER = os.environ.get("PGUSER",     "rakshitha")
POSTGRES_PASS = os.environ.get("PGPASSWORD", "RakshithaModule2026!")

# The column that marks "when this row was written/touched by ingestion".
# See the module docstring above for why this is first_seen_at, not
# updated_at.
INGEST_COL = "first_seen_at"

PLATFORMS = ["facebook", "instagram", "linkedin", "reddit",
             "youtube", "pinterest", "snapchat", "telegram"]


def _connect():
    return psycopg2.connect(
        host=POSTGRES_HOST, port=POSTGRES_PORT, dbname=POSTGRES_DB,
        user=POSTGRES_USER, password=POSTGRES_PASS
    )


def day_bounds(d: dt.date):
    start = dt.datetime.combine(d, dt.time.min)
    end   = start + dt.timedelta(days=1)
    return start, end


def single_day_report(conn, target_date: dt.date):
    start, end = day_bounds(target_date)
    sql = f"""
        SELECT platform, COUNT(*) AS ingested
        FROM   social_posts
        WHERE  {INGEST_COL} >= %s AND {INGEST_COL} < %s
        GROUP  BY platform
        ORDER  BY ingested DESC;
    """
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(sql, [start, end])
    rows = cur.fetchall()
    cur.close()

    counts = {p: 0 for p in PLATFORMS}
    for r in rows:
        counts[r["platform"]] = r["ingested"]

    table = [[p, counts[p]] for p in PLATFORMS]
    total = sum(counts.values())
    table.append(["TOTAL", total])

    print(f"\n── Ingestion count for {target_date.isoformat()} "
          f"({INGEST_COL} between {start} and {end}) ──\n")
    print(tabulate(table, headers=["platform", "ingested"], tablefmt="psql"))


def matrix_report(conn, days: int):
    end_date   = dt.date.today()
    start_date = end_date - dt.timedelta(days=days)
    start, _   = day_bounds(start_date)
    _, end     = day_bounds(end_date)

    sql = f"""
        SELECT platform, {INGEST_COL}::date AS day, COUNT(*) AS ingested
        FROM   social_posts
        WHERE  {INGEST_COL} >= %s AND {INGEST_COL} < %s
        GROUP  BY platform, day
        ORDER  BY day, platform;
    """
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(sql, [start, end])
    rows = cur.fetchall()
    cur.close()

    date_list = [start_date + dt.timedelta(days=i) for i in range(days)]
    data = {p: {d: 0 for d in date_list} for p in PLATFORMS}
    for r in rows:
        p, d, c = r["platform"], r["day"], r["ingested"]
        if p in data and d in data[p]:
            data[p][d] = c

    headers = ["platform"] + [d.isoformat() for d in date_list]
    table = []
    for p in PLATFORMS:
        table.append([p] + [data[p][d] for d in date_list])

    print(f"\n── Daily ingestion matrix: last {days} days ──\n")
    print(tabulate(table, headers=headers, tablefmt="psql"))


def parse_date(s):
    if s is None or s.lower() == "yesterday":
        return dt.date.today() - dt.timedelta(days=1)
    if s.lower() == "today":
        return dt.date.today()
    return dt.datetime.strptime(s, "%Y-%m-%d").date()


def main():
    p = argparse.ArgumentParser(
        description="Per-platform daily ingestion counts for social_posts"
    )
    p.add_argument("--date", help="YYYY-MM-DD, 'yesterday' (default), or 'today'")
    p.add_argument("--days", type=int,
                   help="Show a matrix of the last N days instead of a single day")
    args = p.parse_args()

    conn = _connect()
    try:
        if args.days:
            matrix_report(conn, args.days)
        else:
            target = parse_date(args.date)
            single_day_report(conn, target)
    finally:
        conn.close()


if __name__ == "__main__":
    main()