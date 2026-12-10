from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
import json
from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.utils.paths import SNAPCHAT_ROOT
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
    # Load configured keywords from PostgreSQL (monitor_targets)
    #
    from socialmon_backend.services.snapchat_config_service import load_keywords

    configured_keywords = {
        keyword["keyword"]
        for keyword in load_keywords().get("keywords", [])
        if keyword.get("enabled", True)
    }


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
        FROM snapchat_pipeline_runs
        """

        params = {}

        conditions = []
        conditions.append(
            "pipeline_name = 'snapchat_keyword_monitor'"
        )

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

        #
        # TEMPORARY: snapchat_pipeline_runs does not exist yet on the shakti
        # DB. Swallow the missing-table error (rolling back so the session
        # stays usable for the queries below) until it is created there
        # (same schema as before, per data team).
        #

        try:

            rows = db.execute(

                text(query),

                params

            ).mappings().all()

        except ProgrammingError:

            db.rollback()

            rows = []

        statistics["pipeline"]["runs"] = fill_missing_periods(
            rows,
            group_by,
            date_filter,
        )

        #
        # Pipeline Health
        #

        #
        # Current Pipeline Status
        #

        try:

            latest = db.execute(
                text(
                    """
                    SELECT DISTINCT ON (pipeline_name)

                        pipeline_name,
                        status

                    FROM snapchat_pipeline_runs

                    WHERE pipeline_name = 'snapchat_keyword_monitor'

                    ORDER BY
                        pipeline_name,
                        started_at DESC
                    """
                )
            ).mappings().all()

        except ProgrammingError:

            db.rollback()

            latest = []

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

        snap_posts_sql = "SELECT COUNT(DISTINCT id) FROM snapchat_posts"
        snap_posts_params = {}
        if date_filter:
            snap_posts_sql += " WHERE COALESCE(scraped_at_utc, collected_at_utc, scraped_at) >= :date_filter"
            snap_posts_params["date_filter"] = date_filter

        statistics["executive"] = {

            "total_posts": db.execute(
                text(snap_posts_sql), snap_posts_params
            ).scalar() or 0,

            "configured_keywords": len(configured_keywords),

            "configured_sources": 0,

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
            COALESCE(NULLIF(TRIM(keyword), ''), NULLIF(TRIM(search_term), '')) AS keyword,
            COUNT(DISTINCT id) AS posts
        FROM snapchat_posts

        WHERE COALESCE(NULLIF(TRIM(keyword), ''), NULLIF(TRIM(search_term), '')) IS NOT NULL
        """

        params = {}

        conditions = []

        if date_filter:

            conditions.append(
                "COALESCE(scraped_at_utc, collected_at_utc, scraped_at) >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:
            
            query += "\nAND " + " AND ".join(conditions)

        query += """

        GROUP BY COALESCE(NULLIF(TRIM(keyword), ''), NULLIF(TRIM(search_term), ''))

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

        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("snapchat_posts", "id", "COALESCE(scraped_at_utc, collected_at_utc, scraped_at)")], date_filter, group_by
        )


        # (A second posts_trend assignment on `scraped_at` used to follow here; that column is NULL in every landing row, so it
        #  overwrote the line above with an all-zero trend. Removed.)
        return statistics

    finally:

        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("snapchat", get_statistics)
