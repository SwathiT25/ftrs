import json
from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.services.twitter_profile_service import load_usernames


def get_date_filter(date_range: str):

    now = datetime.now()

    if date_range == "24h":
        return now - timedelta(hours=24)

    if date_range == "7d":
        return now - timedelta(days=7)

    if date_range == "30d":
        return now - timedelta(days=30)

    if date_range == "90d":
        return now - timedelta(days=90)

    return None


def get_group_expression(group_by: str):

    mapping = {

        "hour": "DATE_TRUNC('hour', started_at)",
        "day": "DATE(started_at)",
        "week": "DATE_TRUNC('week', started_at)",
        "month": "DATE_TRUNC('month', started_at)",

    }

    return mapping.get(group_by, "DATE(started_at)")


def fill_missing_periods(rows, group_by: str, date_filter):

    if not date_filter:

        return rows

    now = datetime.now()

    buckets = OrderedDict()

    current = date_filter

    while current <= now:

        if group_by == "hour":

            key = current.replace(minute=0, second=0, microsecond=0)
            current += timedelta(hours=1)

        elif group_by == "day":

            key = current.date()
            current += timedelta(days=1)

        elif group_by == "week":

            key = (current - timedelta(days=current.weekday())).date()
            current += timedelta(weeks=1)

        elif group_by == "month":

            key = current.replace(day=1).date()

            if current.month == 12:
                current = current.replace(year=current.year + 1, month=1, day=1)
            else:
                current = current.replace(month=current.month + 1, day=1)

        else:

            break

        buckets[key] = {

            "run_date": key,
            "runs": 0,
            "items_processed": 0,
            "rows_collected": 0,
            "rows_inserted": 0,
            "tweets_scraped": 0,

        }

    for row in rows:

        value = row["run_date"]

        if isinstance(value, datetime):

            key = value.replace(minute=0, second=0, microsecond=0) if group_by == "hour" else value.date()

        else:

            key = value

        buckets[key] = dict(row)

    return list(buckets.values())


def get_statistics(

    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",

):

    date_filter = get_date_filter(date_range)
    group_expression = get_group_expression(group_by)

    configured_usernames = [
        u for u in load_usernames()
        if u.get("enabled", True)
    ]

    with engine.begin() as conn:

        statistics = {
            "executive": {},
            "pipeline": {},
            "collection": {},
        }

        # Pipeline runs over time
        #
        # twitter_pipeline_runs has no dedicated "tweets_scraped" column --
        # rows_collected already holds the scraped (tweets-seen) count from
        # the collector run (see social_media/twitter/src/main.py), so it
        # doubles as the source for the tweets_scraped figure here.
        query = f"""
        SELECT
            {group_expression} AS run_date,
            COUNT(*) AS runs,
            COALESCE(SUM(items_processed),0) AS items_processed,
            COALESCE(SUM(rows_collected),0) AS rows_collected,
            COALESCE(SUM(rows_inserted),0) AS rows_inserted,
            COALESCE(SUM(rows_collected),0) AS tweets_scraped
        FROM twitter_pipeline_runs
        """

        params = {}
        conditions = []

        if pipeline != "all":
            conditions.append("pipeline_name = :pipeline")
            params["pipeline"] = pipeline

        if date_filter:
            conditions.append("started_at >= :date_filter")
            params["date_filter"] = date_filter

        if conditions:
            query += "\nWHERE " + " AND ".join(conditions)

        query += f"\nGROUP BY {group_expression}\nORDER BY {group_expression}\n"

        rows = conn.execute(text(query), params).mappings().all()

        statistics["pipeline"]["runs"] = fill_missing_periods(rows, group_by, date_filter)

        # Pipeline health
        latest = conn.execute(
            text(
                """
                SELECT DISTINCT ON (pipeline_name)
                    pipeline_name,
                    status
                FROM twitter_pipeline_runs
                ORDER BY pipeline_name, started_at DESC
                """
            )
        ).mappings().all()

        healthy = running = partial = failed = 0

        for row in latest:

            status = (row["status"] or "").lower()

            if status == "running":
                running += 1
            elif status == "success":
                healthy += 1
            elif status == "partial_success":
                partial += 1
            else:
                failed += 1

        total_pipelines = healthy + running + partial + failed

        statistics["pipeline"]["health"] = [
            {"status": "Healthy", "total": healthy},
            {"status": "Running", "total": running},
            {"status": "Partial", "total": partial},
            {"status": "Failed", "total": failed},
        ]

        # Executive KPIs (filtered by selected date_range)
        tweets_sql = "SELECT COUNT(DISTINCT post_url) FROM twitter_posts"
        tweets_params = {}
        if date_filter:
            tweets_sql += " WHERE scraped_at >= :date_filter"
            tweets_params["date_filter"] = date_filter
        total_tweets_collected = conn.execute(
            text(tweets_sql), tweets_params
        ).scalar() or 0

        query = """
        SELECT COALESCE(SUM(rows_collected), 0) AS total_tweets_scraped
        FROM twitter_pipeline_runs
        """

        params = {}
        conditions = []

        if date_filter:
            conditions.append("started_at >= :date_filter")
            params["date_filter"] = date_filter

        if conditions:
            query += "\nWHERE " + " AND ".join(conditions)

        totals = conn.execute(text(query), params).mappings().first()

        statistics["executive"] = {
            "total_tweets_collected": total_tweets_collected,
            "total_tweets_scraped": totals["total_tweets_scraped"],
            "configured_profiles": len(configured_usernames),
            "healthy_pipelines": healthy,
            "running_pipelines": running,
            "failed_pipelines": failed,
            "configured_pipelines": total_pipelines,
        }

        # Top Twitter Profiles trend (replaces Instagram's hashtag/profile item_type breakdown)
        #
        # twitter_pipeline_runs logs one combined row per whole collector run
        # (all configured usernames together), not one row per username, so
        # there's no per-profile "runs" data to pull from it. Per-profile
        # counts come entirely from twitter_posts (author_username / post_url).
        query = """
        SELECT
            author_username AS username,
            COUNT(DISTINCT post_url) AS tweets_collected
        FROM twitter_posts
        WHERE author_username IS NOT NULL
        """

        params = {}

        if date_filter:
            query += "\nAND scraped_at >= :date_filter"
            params["date_filter"] = date_filter

        query += "\nGROUP BY author_username\nORDER BY tweets_collected DESC\n"

        statistics["collection"]["top_profiles"] = [
            {
                "username": row["username"],
                "runs": 0,
                "items_processed": 0,
                "tweets_collected": row["tweets_collected"],
                "tweets_scraped": row["tweets_collected"],
            }
            for row in conn.execute(text(query), params).mappings()
        ]

        # Items collected per period, drawn by the Statistics page's collection trend chart (collection_trend.py);
        # the same "collected at" column the distributions above filter on, ids counted once like the totals.
        statistics["collection"]["posts_trend"] = get_collection_trend(
            conn, [("twitter_posts", "tweet_id", "scraped_at")], date_filter, group_by
        )
        return statistics


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("twitter", get_statistics)
