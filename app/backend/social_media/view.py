"""
view.py
=======
Tabular viewer for the social_posts table in PostgreSQL.
Supports all 6 platforms: facebook, instagram, linkedin, reddit, youtube, pinterest.
Prints a formatted table to the terminal and optionally exports to CSV.

USAGE
-----
    python view.py                                      # all platforms, last 50 rows
    python view.py --platform facebook
    python view.py --platform youtube
    python view.py --platform youtube --view youtube    # youtube-specific columns
    python view.py --platform pinterest
    python view.py --platform linkedin --view engagement
    python view.py --platform reddit --from 2026-06-01 --to 2026-06-20
    python view.py --search "defence"
    python view.py --view content
    python view.py --view author
    python view.py --view full
    python view.py --limit 100
    python view.py --platform facebook --csv facebook_export.csv
    python view.py --summary
"""

import argparse
import csv
import os
from typing import List, Optional, Tuple

import psycopg2
import psycopg2.extras
from tabulate import tabulate

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG  ←  Edit these (or set as environment variables)
# ─────────────────────────────────────────────────────────────────────────────
POSTGRES_HOST = os.environ.get("PGHOST",     "10.10.116.170")
POSTGRES_PORT = os.environ.get("PGPORT",     "35432")
POSTGRES_DB   = os.environ.get("PGDATABASE", "fortress_ntxx_db")
POSTGRES_USER = os.environ.get("PGUSER",     "rakshitha")
POSTGRES_PASS = os.environ["PGPASSWORD"]  # required -- no hardcoded default
# ─────────────────────────────────────────────────────────────────────────────

# ── Column presets ────────────────────────────────────────────────────────────
VIEWS = {
    "default": [
        "id", "platform", "content_type",
        "author_name", "title", "text",
        "likes", "comments_count", "shares_count",
        "created_at_utc", "scraped_at",
    ],
    "engagement": [
        "id", "platform", "post_id",
        "author_name",
        "likes", "comments_count", "shares_count", "views_count",
        "vote_ratio", "relevance_score",
        "created_at_utc",
    ],
    "author": [
        "id", "platform", "post_id",
        "author_id", "author_name", "author_url",
        "is_author_verified",
        "platform_channel", "flair",
        "created_at_utc",
    ],
    "content": [
        "id", "platform", "content_type",
        "title", "text", "language",
        "hashtags", "category", "keyword",
        "external_links", "media_url",
        "created_at_utc",
    ],
    # YouTube-specific: shows comment hierarchy fields
    "youtube": [
        "id", "post_id",
        "author_name", "is_author_verified",
        "content_type", "is_reply", "parent_post_id",
        "text",
        "likes", "views_count", "comments_count",
        "platform_channel", "title",
        "created_at_utc",
    ],
    # Pinterest-specific
    "pinterest": [
        "id", "post_id", "post_url",
        "title", "text",
        "hashtags", "media_url",
        "keyword", "comments_count",
        "scraped_at",
    ],
    # Snapchat-specific (Spotlight videos)
    # Maps to field_map: post_url, author_username->author_name,
    # author_profile_url->author_url, author_is_verified->is_author_verified,
    # keyword_used->keyword, likes/comments->comments_count/shares_count,
    # views->views_count, published_at->created_at_utc, collected_at->scraped_at
    "snapchat": [
        "id", "post_id", "post_url",
        "author_name", "author_url", "is_author_verified",
        "title", "text", "language",
        "hashtags", "keyword",
        "likes", "comments_count", "shares_count", "views_count",
        "relevance_score",
        "created_at_utc", "scraped_at",
    ],
    # Telegram-specific (channel messages)
    # Maps to ingest.py's normalize(): author_id=author_name=platform_channel=channel,
    # views_count=views, shares_count=forwards (likes/comments_count always NULL —
    # not exposed by Telegram for channel messages), media_url/media=attachment
    # permalink (image>video>audio>document), aggression_detected is the only
    # currently-populated AI-analysis field.
    "telegram": [
        "id", "post_id", "post_url",
        "platform_channel", "text", "language",
        "views_count", "shares_count",
        "media_url", "aggression_detected",
        "created_at_utc", "scraped_at",
    ],
    "full": None,   # all columns
}

TEXT_MAX    = 80
HASHTAG_MAX = 50


def _connect():
    return psycopg2.connect(
        host=POSTGRES_HOST, port=POSTGRES_PORT, dbname=POSTGRES_DB,
        user=POSTGRES_USER, password=POSTGRES_PASS
    )


def _truncate(v, maxlen: int) -> str:
    s = str(v) if v is not None else ""
    return (s[:maxlen] + "…") if len(s) > maxlen else s


def _fmt(col: str, value) -> str:
    if value is None:
        return ""
    if col in ("text", "title", "post_url", "author_url", "media_url", "search_url"):
        return _truncate(value, TEXT_MAX)
    if col == "hashtags":
        if isinstance(value, list):
            return _truncate(", ".join(str(h) for h in value), HASHTAG_MAX)
        return _truncate(str(value), HASHTAG_MAX)
    if col in ("created_at_utc", "created_at_ist", "scraped_at", "updated_at"):
        try:
            return str(value)[:19]
        except Exception:
            return str(value)
    if col == "platform_metadata" and isinstance(value, dict):
        # show a compact summary of platform_metadata keys
        keys = list(value.keys())
        return _truncate("{" + ", ".join(keys) + "}", TEXT_MAX)
    if isinstance(value, (dict, list)):
        return _truncate(str(value), TEXT_MAX)
    return str(value)


def build_query(
    view_cols: Optional[List[str]],
    platform: Optional[str],
    from_dt: Optional[str],
    to_dt: Optional[str],
    search: Optional[str],
    is_reply: Optional[bool],
    limit: int,
) -> Tuple[str, list]:
    select = ", ".join(view_cols) if view_cols else "*"

    conditions = []
    params     = []

    if platform:
        conditions.append("platform = %s")
        params.append(platform)
    if from_dt:
        conditions.append("created_at_utc >= %s")
        params.append(from_dt)
    if to_dt:
        conditions.append("created_at_utc <= %s")
        params.append(to_dt)
    if search:
        conditions.append("text ILIKE %s")
        params.append(f"%{search}%")
    if is_reply is not None:
        conditions.append("is_reply = %s")
        params.append(is_reply)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    sql = f"""
        SELECT {select}
        FROM   social_posts
        {where}
        ORDER  BY created_at_utc DESC NULLS LAST
        LIMIT  %s
    """
    params.append(limit)
    return sql, params


def summary_query() -> Tuple[str, list]:
    sql = """
        SELECT
            platform,
            content_type,
            COUNT(*)                            AS total_posts,
            SUM(likes)                          AS total_likes,
            SUM(comments_count)                 AS total_comments,
            SUM(shares_count)                    AS total_shares,
            SUM(views_count)                    AS total_views,
            ROUND(AVG(likes)::NUMERIC, 1)       AS avg_likes,
            ROUND(AVG(views_count)::NUMERIC, 1) AS avg_views,
            MIN(created_at_utc)::DATE           AS earliest,
            MAX(created_at_utc)::DATE           AS latest
        FROM   social_posts
        GROUP  BY platform, content_type
        ORDER  BY platform, total_posts DESC;
    """
    return sql, []


def platform_breakdown_query() -> Tuple[str, list]:
    """Detailed per-platform stats including YouTube comment vs reply split
    and Snapchat spotlight counts."""
    sql = """
        SELECT
            platform,
            COUNT(*)                                            AS total,
            COUNT(*) FILTER (WHERE content_type = 'comment')   AS comments,
            COUNT(*) FILTER (WHERE content_type = 'reply')     AS replies,
            COUNT(*) FILTER (WHERE content_type = 'post')      AS posts,
            COUNT(*) FILTER (WHERE content_type = 'pin')       AS pins,
            COUNT(*) FILTER (WHERE content_type = 'reel')      AS reels,
            COUNT(*) FILTER (WHERE content_type = 'spotlight') AS spotlights,
            COUNT(*) FILTER (WHERE content_type = 'message')   AS messages,
            COUNT(DISTINCT author_name)                         AS unique_authors,
            MIN(created_at_utc)::DATE                          AS earliest,
            MAX(created_at_utc)::DATE                          AS latest
        FROM   social_posts
        GROUP  BY platform
        ORDER  BY total DESC;
    """
    return sql, []


def run(args):
    conn = _connect()
    cur  = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    # ── summary mode ──────────────────────────────────────────────────────────
    if args.summary:
        # Engagement summary
        sql, params = summary_query()
        cur.execute(sql, params)
        rows = cur.fetchall()
        if rows:
            headers = list(rows[0].keys())
            table   = [[r[h] for h in headers] for r in rows]
            print("\n── Engagement Summary by Platform & Content Type ────────────────\n")
            print(tabulate(table, headers=headers, tablefmt="psql", numalign="right"))

        # Platform breakdown
        sql, params = platform_breakdown_query()
        cur.execute(sql, params)
        rows = cur.fetchall()
        if rows:
            headers = list(rows[0].keys())
            table   = [[r[h] for h in headers] for r in rows]
            print("\n── Platform Breakdown ───────────────────────────────────────────\n")
            print(tabulate(table, headers=headers, tablefmt="psql", numalign="right"))
            total = sum(r["total"] for r in rows)
            print(f"\nTotal records in DB: {total}")

        cur.close()
        conn.close()
        return

    # ── column preset ─────────────────────────────────────────────────────────
    preset    = args.view or "default"
    view_cols = VIEWS.get(preset)  # None = all columns

    # auto-switch to platform preset if user filtered by youtube/pinterest/snapchat/
    # telegram and didn't explicitly pick a view
    if not args.view:
        if args.platform == "youtube":
            preset    = "youtube"
            view_cols = VIEWS["youtube"]
        elif args.platform == "pinterest":
            preset    = "pinterest"
            view_cols = VIEWS["pinterest"]
        elif args.platform == "snapchat":
            preset    = "snapchat"
            view_cols = VIEWS["snapchat"]
        elif args.platform == "telegram":
            preset    = "telegram"
            view_cols = VIEWS["telegram"]

    # parse is_reply filter
    is_reply = None
    if args.replies_only:
        is_reply = True
    elif args.comments_only:
        is_reply = False

    sql, params = build_query(
        view_cols = view_cols,
        platform  = args.platform,
        from_dt   = args.from_date,
        to_dt     = args.to_date,
        search    = args.search,
        is_reply  = is_reply,
        limit     = args.limit,
    )

    cur.execute(sql, params)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    if not rows:
        print("No rows found.")
        return

    headers = list(rows[0].keys())

    # ── CSV export ────────────────────────────────────────────────────────────
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            for r in rows:
                writer.writerow({
                    k: (str(v) if v is not None else "")
                    for k, v in r.items()
                })
        print(f"Exported {len(rows)} rows → {args.csv}")
        return

    # ── terminal table ────────────────────────────────────────────────────────
    table = [[_fmt(h, r[h]) for h in headers] for r in rows]
    print(
        f"\n── social_posts"
        f"  platform=[{args.platform or 'all'}]"
        f"  view={preset}"
        f"  rows={len(rows)} ──\n"
    )
    print(tabulate(table, headers=headers, tablefmt="psql"))
    print(f"\n{len(rows)} row(s) shown  (limit={args.limit})")


def main():
    p = argparse.ArgumentParser(
        description="Tabular viewer for social_posts — facebook/instagram/linkedin/reddit/youtube/pinterest/snapchat/telegram"
    )
    p.add_argument("--platform",
                   choices=["facebook", "instagram", "linkedin", "reddit",
                            "youtube", "pinterest", "snapchat", "telegram"],
                   help="Filter by platform")
    p.add_argument("--from",   dest="from_date", help="From date YYYY-MM-DD")
    p.add_argument("--to",     dest="to_date",   help="To date YYYY-MM-DD")
    p.add_argument("--search", help="Keyword search in text (case-insensitive)")
    p.add_argument("--view",
                   choices=list(VIEWS.keys()),
                   help="Column preset: default | engagement | author | content | youtube | pinterest | snapchat | telegram | full")
    p.add_argument("--limit",  type=int, default=50, help="Max rows (default 50)")
    p.add_argument("--csv",    help="Export to CSV file path")
    p.add_argument("--summary",       action="store_true",
                   help="Show summary stats per platform and content type")
    p.add_argument("--replies-only",  action="store_true",
                   help="YouTube: show only reply records (is_reply=true)")
    p.add_argument("--comments-only", action="store_true",
                   help="YouTube: show only top-level comment records (is_reply=false)")
    args = p.parse_args()
    run(args)


if __name__ == "__main__":
    main()