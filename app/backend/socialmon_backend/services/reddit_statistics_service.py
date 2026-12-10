from sqlalchemy import text
import json
from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.utils.paths import REDDIT_ROOT
from datetime import datetime, timedelta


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

        "hour":
            "DATE_TRUNC('hour', started_at)",

        "day":
            "DATE(started_at)",

        "week":
            "DATE_TRUNC('week', started_at)",

        "month":
            "DATE_TRUNC('month', started_at)",

    }

    return mapping.get(

        group_by,

        "DATE(started_at)"

    )


def fill_missing_periods(
    rows,
    group_by: str,
    date_filter,
):

    from collections import OrderedDict

    if not date_filter:

        return rows

    now = datetime.now()

    buckets = OrderedDict()

    current = date_filter

    while current <= now:

        if group_by == "hour":

            key = current.replace(
                minute=0,
                second=0,
                microsecond=0,
            )

            current += timedelta(hours=1)

        elif group_by == "day":

            key = current.date()

            current += timedelta(days=1)

        elif group_by == "week":

            key = (
                current
                - timedelta(days=current.weekday())
            ).date()

            current += timedelta(weeks=1)

        elif group_by == "month":

            key = current.replace(day=1).date()

            if current.month == 12:

                current = current.replace(
                    year=current.year + 1,
                    month=1,
                    day=1,
                )

            else:

                current = current.replace(
                    month=current.month + 1,
                    day=1,
                )

        else:

            break

        buckets[key] = {

            "run_date": key,

            "runs": 0,

            "items_processed": 0,

            "rows_collected": 0,

            "rows_inserted": 0,

        }

    for row in rows:

        value = row["run_date"]

        if isinstance(value, datetime):

            if group_by == "hour":

                key = value.replace(
                    minute=0,
                    second=0,
                    microsecond=0,
                )

            elif group_by == "month":

                key = value.date()

            else:

                key = value.date()

        else:

            key = value

        buckets[key] = dict(row)

    return list(buckets.values())


def get_statistics(

    date_range: str = "7d",

    pipeline: str = "all",

    group_by: str = "day",

):

    db = SessionLocal()

    date_filter = get_date_filter(date_range)

    group_expression = get_group_expression(group_by)

    #
    # Load configured keywords & hashtags from PostgreSQL (monitor_targets)
    #
    from socialmon_backend.services.reddit_config_service import (
        load_keywords,
        load_hashtags,
    )

    configured_keywords = {
        keyword["keyword"]
        for keyword in load_keywords().get("keywords", [])
        if keyword.get("enabled", True)
    }

    configured_hashtags = [
        hashtag["hashtag"]
        for hashtag in load_hashtags().get("hashtags", [])
        if hashtag.get("enabled", True)
    ]

    try:

        statistics = {

            "executive": {},

            "pipeline": {},

            "collection": {},

        }

        #
        # Pipeline Runs
        #

        query = f"""
        SELECT
            {group_expression} AS run_date,
            COUNT(*) AS runs,
            COALESCE(SUM(items_processed),0) AS items_processed,
            COALESCE(SUM(rows_collected),0) AS rows_collected,
            COALESCE(SUM(rows_inserted),0) AS rows_inserted
        FROM reddit_pipeline_runs
        """

        params = {}

        conditions = []

        if pipeline != "all":

            conditions.append(
                "pipeline_name = :pipeline"
            )

            params["pipeline"] = pipeline

        if date_filter:

            conditions.append(
                "started_at >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nWHERE " + " AND ".join(conditions)

        query += f"""

        GROUP BY {group_expression}

        ORDER BY {group_expression}

        """

        rows = db.execute(

            text(query),

            params

        ).mappings().all()

        statistics["pipeline"]["runs"] = fill_missing_periods(
            rows,
            group_by,
            date_filter,
        )

        #
        # Current Pipeline Status
        #

        latest = db.execute(
            text(
                """
                SELECT DISTINCT ON (pipeline_name)

                    pipeline_name,
                    status

                FROM reddit_pipeline_runs

                ORDER BY
                    pipeline_name,
                    started_at DESC
                """
            )
        ).mappings().all()

        healthy = 0
        running = 0
        failed = 0

        for row in latest:

            status = (row["status"] or "").upper()

            if status == "RUNNING":

                running += 1

            elif status == "SUCCESS":

                healthy += 1

            else:

                failed += 1

        total_pipelines = healthy + running + failed

        statistics["pipeline"]["health"] = [

            {

                "status": "Healthy",

                "total": healthy,

            },

            {

                "status": "Running",

                "total": running,

            },

            {

                "status": "Failed",

                "total": failed,

            },

        ]

        #
        # Executive KPIs
        #

        rd_posts_sql = "SELECT COUNT(DISTINCT url) FROM reddit_posts"
        rd_posts_params = {}
        if date_filter:
            rd_posts_sql += " WHERE COALESCE(scraped_at, first_seen_at, created_at) >= :date_filter"
            rd_posts_params["date_filter"] = date_filter

        statistics["executive"] = {

            "total_posts": db.execute(
                text(rd_posts_sql), rd_posts_params
            ).scalar() or 0,

            "configured_keywords": len(configured_keywords),

            "configured_hashtags": len(configured_hashtags),

            "healthy_pipelines": healthy,

            "running_pipelines": running,

            "failed_pipelines": failed,

            "configured_pipelines": total_pipelines,

        }

        #
        # Keyword Distribution
        #

        query = """
        SELECT
            keyword,
            COUNT(DISTINCT url) AS posts
        FROM reddit_posts

        WHERE 1=1
        """

        params = {}

        conditions = []

        conditions.append(
            "keyword = ANY(:configured_keywords)"
        )

        params["configured_keywords"] = list(
            configured_keywords
        )

        if date_filter:

            conditions.append(
                "scraped_at >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nAND " + " AND ".join(conditions)

        query += """

        GROUP BY keyword

        ORDER BY posts DESC

        LIMIT 15

        """

        statistics["collection"]["keyword_distribution"] = [

            dict(row)

            for row in db.execute(

                text(query),

                params,

            ).mappings().all()

        ]

        #
        # Subreddit Distribution
        #
        # reddit_posts has no subreddit/channel column (RSS/Apify sources
        # don't carry that field), so there's nothing to group by here —
        # left empty rather than fabricated until that data is captured.
        #

        statistics["collection"]["subreddit_distribution"] = []

        # Items collected per period, drawn by the Statistics page's collection trend chart (collection_trend.py);
        # the same "collected at" column the distributions above filter on, ids counted once like the totals.
        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("reddit_posts", "url", "COALESCE(scraped_at, first_seen_at, created_at)")], date_filter, group_by
        )
        return statistics

    finally:

        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("reddit", get_statistics)
