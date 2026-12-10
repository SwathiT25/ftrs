from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
import json
from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.services.youtube_config_service import load_channels, load_keywords
from datetime import datetime, timedelta

from socialmon_backend.utils.paths import YOUTUBE_ROOT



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

            "metadata_updated": 0,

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
    # Load configured keywords
    #

    configured_keywords = {
        keyword["keyword"]
        for keyword in load_keywords()["keywords"]
        if keyword.get("enabled", True)
    }

    configured_channels = [
        channel
        for channel in load_channels()["channels"]
        if channel.get("enabled", True)
    ]

    #
    # Count unique videos (youtube_videos has one row per video already)
    #

    yt_vid_sql = """
            SELECT
                keyword,
                video_id
            FROM youtube_videos
            WHERE video_id IS NOT NULL
            """
    yt_vid_params = {}
    if date_filter:
        yt_vid_sql += " AND COALESCE(ingested_at, scraped_at) >= :date_filter"
        yt_vid_params["date_filter"] = date_filter

    rows = db.execute(
        text(yt_vid_sql), yt_vid_params
    ).mappings().all()

    total_video_count = len(rows)

    configured_channel_names = {
        channel["name"]
        for channel in configured_channels
        if channel.get("enabled", True)
    }

    keyword_video_count = 0
    channel_video_count = 0

    for row in rows:

        keyword = row["keyword"]

        if keyword in configured_keywords:
            keyword_video_count += 1

        if keyword in configured_channel_names:
            channel_video_count += 1


    try:

        statistics = {

            "executive": {},

            "pipeline": {},

            "collection": {},

            "content": {},

            "errors": {},

            "time": {}

        }

        #
        # TEMPORARY: pipeline_runs does not exist yet on the shakti DB.
        # Swallow the missing-table error (rolling back so the session
        # stays usable for the queries below) until it is created there
        # (same schema as before, per data team).
        #

        try:

            today_summary = db.execute(
                text(
                    """
                    SELECT

                        COALESCE(SUM(errors), 0) AS errors_today,
                        COALESCE(SUM(warnings), 0) AS warnings_today

                    FROM pipeline_runs

                    WHERE DATE(started_at) = CURRENT_DATE
                    """
                )
            ).mappings().first()

        except ProgrammingError:

            db.rollback()

            today_summary = {
                "errors_today": 0,
                "warnings_today": 0,
            }


        #
        # Pipeline Runs
        #

        query = f"""
        SELECT

            {group_expression} AS run_date,

            COUNT(*) AS runs,

            SUM(items_processed) AS items_processed,

            SUM(rows_collected) AS rows_collected,

            SUM(video_metadata_upserted) AS metadata_updated

        FROM pipeline_runs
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

        #
        # TEMPORARY: pipeline_runs does not exist yet on the shakti DB.
        # Swallow the missing-table error (rolling back so the session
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

                    FROM pipeline_runs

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

        yt_comm_sql = "SELECT COUNT(*) FROM youtube_comments"
        yt_comm_params = {}
        if date_filter:
            yt_comm_sql += " WHERE published_at >= :date_filter"
            yt_comm_params["date_filter"] = date_filter

        statistics["executive"] = {

            "total_videos": total_video_count,

            "total_comments": db.execute(
                text(yt_comm_sql), yt_comm_params
            ).scalar() or 0,

            "channel_videos": channel_video_count,

            "keyword_videos": keyword_video_count,

            "configured_keywords": len(configured_keywords),

            "configured_channels": len(configured_channels),
            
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

            v.keyword AS keyword_group,

            COUNT(DISTINCT v.video_id) AS videos,

            COUNT(c.comment_id) AS comments

        FROM youtube_videos v

        LEFT JOIN youtube_comments c ON c.video_id = v.video_id

        WHERE v.keyword = ANY(:configured_keywords)
        """

        params = {}

        conditions = []

        params["configured_keywords"] = list(
            configured_keywords
        )

        if date_filter:

            conditions.append(
                "COALESCE(v.ingested_at, v.scraped_at) >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nAND " + " AND ".join(conditions)

        query += """

        GROUP BY v.keyword

        ORDER BY videos DESC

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
        # Channel Distribution
        #

        query = """
        SELECT

            v.keyword AS keyword_group,

            COUNT(DISTINCT v.video_id) AS videos,

            COUNT(c.comment_id) AS comments

        FROM youtube_videos v

        LEFT JOIN youtube_comments c ON c.video_id = v.video_id

        WHERE v.keyword <> ALL(:configured_keywords)
        """

        params = {}

        conditions = []

        params["configured_keywords"] = list(
            configured_keywords
        )

        if date_filter:

            conditions.append(
                "COALESCE(v.ingested_at, v.scraped_at) >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nAND " + " AND ".join(conditions)

        query += """

        GROUP BY v.keyword

        ORDER BY videos DESC

        LIMIT 15

        """

        statistics["collection"]["channel_distribution"] = [

            dict(row)

            for row in db.execute(

                text(query),

                params,

            ).mappings().all()

        ]

        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("youtube_videos", "video_id", "COALESCE(ingested_at, scraped_at)")], date_filter, group_by
        )


        # Items collected per period, drawn by the Statistics page's collection trend chart (collection_trend.py);
        # the same "collected at" column the distributions above filter on, ids counted once like the totals.
        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("youtube_videos", "video_id", "ingested_at")], date_filter, group_by)
        return statistics

    finally:

        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("youtube", get_statistics)
