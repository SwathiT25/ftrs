import json
from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.utils.paths import INSTAGRAM_ROOT

# instagram_posts and instagram_pipeline_run both live on the shared Shakti
# database (database.engine), same as every other platform.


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

            "comments_scraped": 0,

            "replies_scraped": 0,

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

    date_filter = get_date_filter(date_range)

    group_expression = get_group_expression(group_by)

    #
    # Load configured hashtags / profiles from PostgreSQL (monitor_targets)
    #
    from socialmon_backend.services.instagram_config_service import (
        load_hashtags,
        load_profiles,
    )

    configured_hashtags = [
        hashtag
        for hashtag in load_hashtags().get("hashtags", [])
        if hashtag.get("enabled", True)
    ]

    configured_profiles = [
        profile
        for profile in load_profiles().get("profiles", [])
        if profile.get("enabled", True)
    ]

    with engine.begin() as conn:

        statistics = {

            "executive": {},

            "pipeline": {},

            "collection": {},

        }

        #
        # Pipeline Runs (trend over time)
        #

        query = f"""
        SELECT
            {group_expression} AS run_date,
            COUNT(*) AS runs,
            COALESCE(SUM(items_processed),0) AS items_processed,
            COALESCE(SUM(rows_collected),0) AS rows_collected,
            COALESCE(SUM(rows_inserted),0) AS rows_inserted,
            COALESCE(SUM(comments_scraped),0) AS comments_scraped,
            COALESCE(SUM(replies_scraped),0) AS replies_scraped
        FROM instagram_pipeline_run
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

        rows = conn.execute(

            text(query),

            params

        ).mappings().all()

        statistics["pipeline"]["runs"] = fill_missing_periods(
            rows,
            group_by,
            date_filter,
        )

        #
        # Pipeline Health (latest run per pipeline_name)
        #
        # instagram_pipeline_run's status can be 'running' / 'success' /
        # 'partial_success' / 'failed' (lowercase — see
        # InstagramPipelineRunLogger.VALID_STATUSES), one more state than
        # LinkedIn's runner, so this gets its own "Partial" bucket instead
        # of folding partial_success into Healthy or Failed.
        #

        latest = conn.execute(
            text(
                """
                SELECT DISTINCT ON (pipeline_name)

                    pipeline_name,
                    status

                FROM instagram_pipeline_run

                ORDER BY
                    pipeline_name,
                    started_at DESC
                """
            )
        ).mappings().all()

        healthy = 0
        running = 0
        partial = 0
        failed = 0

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

            {

                "status": "Healthy",

                "total": healthy,

            },

            {

                "status": "Running",

                "total": running,

            },

            {

                "status": "Partial",

                "total": partial,

            },

            {

                "status": "Failed",

                "total": failed,

            },

        ]

        #
        # Executive KPIs
        #
        # total_posts_collected is a real COUNT against instagram_posts —
        # both this table and instagram_pipeline_run now live on the same
        # DB (social_media/instagram/.env), so this no longer needs to be a
        # rows_inserted-sum proxy from the pipeline-run table. Matches
        # LinkedIn's own "total_posts" convention: unfiltered by date_range.
        # total_comments_scraped / total_replies_scraped stay sourced from
        # instagram_pipeline_run (date-filtered) — per-post comment counts
        # aren't aggregatable from instagram_posts in one cheap query.
        #

        ig_posts_sql = "SELECT COUNT(DISTINCT post_url) FROM instagram_posts"
        ig_posts_params = {}
        if date_filter:
            ig_posts_sql += " WHERE scraped_at >= :date_filter"
            ig_posts_params["date_filter"] = date_filter
        total_posts_collected = conn.execute(
            text(ig_posts_sql), ig_posts_params
        ).scalar() or 0

        query = """
        SELECT
            COALESCE(SUM(comments_scraped), 0) AS total_comments_scraped,
            COALESCE(SUM(replies_scraped), 0) AS total_replies_scraped
        FROM instagram_pipeline_run
        """

        params = {}

        conditions = []

        if date_filter:

            conditions.append(
                "started_at >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nWHERE " + " AND ".join(conditions)

        totals = conn.execute(

            text(query),

            params,

        ).mappings().first()

        statistics["executive"] = {

            "total_posts_collected": total_posts_collected,

            "total_comments_scraped": totals["total_comments_scraped"],

            "total_replies_scraped": totals["total_replies_scraped"],

            "configured_hashtags": len(configured_hashtags),

            "configured_profiles": len(configured_profiles),

            "healthy_pipelines": healthy,

            "running_pipelines": running,

            "failed_pipelines": failed,

            "configured_pipelines": total_pipelines,

        }

        #
        # Item-type breakdown (HASHTAG vs PROFILE) — Instagram's stand-in
        # for LinkedIn's keyword/source distribution.
        #
        # posts_collected is a real COUNT(DISTINCT post_url) from
        # instagram_posts, split on whether `keyword` is set: hashtag-
        # scraped posts always carry the searched hashtag as `keyword`,
        # profile-scraped posts never do (no hashtag was searched to find
        # them). runs / items_processed / comments_scraped / replies_scraped
        # stay sourced from instagram_pipeline_run — pipeline-run-level
        # metrics with no equivalent in instagram_posts.
        #

        query = """
        SELECT
            item_type,
            COUNT(*) AS runs,
            COALESCE(SUM(items_processed), 0) AS items_processed,
            COALESCE(SUM(comments_scraped), 0) AS comments_scraped,
            COALESCE(SUM(replies_scraped), 0) AS replies_scraped
        FROM instagram_pipeline_run
        """

        params = {}

        conditions = []

        if date_filter:

            conditions.append(
                "started_at >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nWHERE " + " AND ".join(conditions)

        query += """

        GROUP BY item_type

        ORDER BY item_type

        """

        run_stats_by_type = {
            row["item_type"]: dict(row)
            for row in conn.execute(text(query), params).mappings()
        }

        posts_by_type = {
            row["item_type"]: row["posts_collected"]
            for row in conn.execute(
                text("""
                    SELECT
                        CASE WHEN keyword IS NOT NULL THEN 'HASHTAG' ELSE 'PROFILE' END AS item_type,
                        COUNT(DISTINCT post_url) AS posts_collected
                    FROM instagram_posts
                    GROUP BY (keyword IS NOT NULL)
                """)
            ).mappings()
        }

        statistics["collection"]["item_type_breakdown"] = [

            {

                "item_type": item_type,

                "runs": run_stats_by_type.get(item_type, {}).get("runs", 0),

                "items_processed": run_stats_by_type.get(item_type, {}).get("items_processed", 0),

                "posts_collected": posts_by_type.get(item_type, 0),

                "comments_scraped": run_stats_by_type.get(item_type, {}).get("comments_scraped", 0),

                "replies_scraped": run_stats_by_type.get(item_type, {}).get("replies_scraped", 0),

            }

            for item_type in sorted(set(run_stats_by_type) | set(posts_by_type))

        ]

        # Items collected per period, drawn by the Statistics page's collection trend chart (collection_trend.py);
        # the same "collected at" column the distributions above filter on, ids counted once like the totals.
        statistics["collection"]["posts_trend"] = get_collection_trend(
            conn, [("instagram_posts", "post_url", "scraped_at")], date_filter, group_by
        )
        return statistics


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("instagram", get_statistics)
