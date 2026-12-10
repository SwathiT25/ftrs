from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
import json
from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.utils.paths import WHATSAPP_ROOT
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
    # Load configured channels from PostgreSQL (monitor_targets)
    #
    from socialmon_backend.services.whatsapp_config_service import load_channels

    configured_channels = [
        channel
        for channel in load_channels().get("channels", [])
        if channel.get("enabled", True)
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
        FROM whatsapp_pipeline_runs
        """

        params = {}

        conditions = []

        conditions.append(
            "pipeline_name = 'whatsapp_channel_monitor'"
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
        # NOTE: whatsapp_pipeline_runs does not exist yet on the shared
        # DB. Swallow the missing-table error (rolling back so the
        # session stays usable for the queries below) until it is
        # created there.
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
        # Current Pipeline Status
        #

        try:

            latest = db.execute(
                text(
                    """
                    SELECT DISTINCT ON (pipeline_name)

                        pipeline_name,

                        status

                    FROM whatsapp_pipeline_runs

                    WHERE pipeline_name = 'whatsapp_channel_monitor'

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

            elif status in ("SUCCESS", "PARTIAL_SUCCESS", "PARTIAL"):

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

        try:
            wa_sql = "SELECT COUNT(DISTINCT message_id) FROM whatsapp_posts"
            wa_params = {}
            if date_filter:
                wa_sql += " WHERE scraped_at >= :date_filter"
                wa_params["date_filter"] = date_filter
            total_messages = db.execute(
                text(wa_sql), wa_params
            ).scalar()

        except ProgrammingError:

            db.rollback()

            total_messages = 0

        statistics["executive"] = {

            "total_messages": total_messages or 0,

            "configured_channels": len(configured_channels),

            "healthy_pipelines": healthy,

            "running_pipelines": running,

            "failed_pipelines": failed,

            "configured_pipelines": total_pipelines,

        }

        #
        # Channel Distribution
        #

        query = """
        SELECT
            channel_id AS keyword,
            COUNT(DISTINCT message_id) AS posts
        FROM whatsapp_posts

        WHERE 1=1
        """

        params = {}

        conditions = []

        conditions.append(
            "channel_id = ANY(:configured_channels)"
        )

        params["configured_channels"] = [
            channel["name"]
            for channel in configured_channels
        ]

        if date_filter:

            conditions.append(
                "scraped_at >= :date_filter"
            )

            params["date_filter"] = date_filter

        if conditions:

            query += "\nAND " + " AND ".join(conditions)

        query += """

        GROUP BY channel_id

        ORDER BY posts DESC

        LIMIT 15

        """

        try:

            statistics["collection"]["channel_distribution"] = [

                dict(row)

                for row in db.execute(

                    text(query),

                    params,

                ).mappings().all()

            ]

        except ProgrammingError:

            db.rollback()

            statistics["collection"]["channel_distribution"] = []

        # Items collected per period, drawn by the Statistics page's collection trend chart (collection_trend.py);
        # the same "collected at" column the distributions above filter on, ids counted once like the totals.
        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("whatsapp_posts", "id", "scraped_at")], date_filter, group_by
        )

        return statistics

    finally:

        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("whatsapp", get_statistics)
