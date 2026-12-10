from sqlalchemy import text
from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.services.pinterest_config_service import enabled_keywords
from datetime import datetime, timedelta
from collections import OrderedDict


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
            key = current.date()
            current += timedelta(days=1)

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
                key = value.replace(minute=0, second=0, microsecond=0)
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
    # Load configured keywords from PostgreSQL monitor_targets.
    #
    configured_keywords = enabled_keywords()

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
        FROM pinterest_pipeline_runs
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

        query += f"""
        GROUP BY {group_expression}
        ORDER BY {group_expression}
        """

        rows = db.execute(text(query), params).mappings().all()

        statistics["pipeline"]["runs"] = fill_missing_periods(
            rows, group_by, date_filter,
        )

        #
        # Current Pipeline Status
        #
        latest = db.execute(
            text("""
                SELECT DISTINCT ON (pipeline_name)
                    pipeline_name,
                    status
                FROM pinterest_pipeline_runs
                ORDER BY
                    pipeline_name,
                    started_at DESC
            """)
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
            {"status": "Healthy", "total": healthy},
            {"status": "Running", "total": running},
            {"status": "Failed", "total": failed},
        ]

        #
        # Executive KPIs (filtered by selected date_range)
        #
        pin_sql = "SELECT COUNT(DISTINCT pin_id) FROM pinterest_posts"
        pin_params = {}
        if date_filter:
            pin_sql += " WHERE scraped_at >= :date_filter"
            pin_params["date_filter"] = date_filter
        statistics["executive"] = {
            "total_pins": db.execute(
                text(pin_sql), pin_params
            ).scalar() or 0,
            "configured_keywords": len(configured_keywords),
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
            COUNT(DISTINCT pin_id) AS posts
        FROM pinterest_posts
        WHERE keyword IS NOT NULL AND TRIM(keyword) <> ''
        """

        params = {}

        if date_filter:
            query += "\nAND scraped_at >= :date_filter"
            params["date_filter"] = date_filter

        query += """
        GROUP BY keyword
        ORDER BY posts DESC
        LIMIT 15
        """

        statistics["collection"]["keyword_distribution"] = [
            dict(row) for row in db.execute(text(query), params).mappings().all()
        ]

        #
        # Hashtag Distribution
        #
        query = """
        SELECT
            tag AS keyword,
            COUNT(DISTINCT pin_id) AS posts
        FROM pinterest_posts,
            jsonb_array_elements_text(hashtags) AS tag
        WHERE jsonb_typeof(hashtags) = 'array'
        """

        params = {}

        if date_filter:
            query += "\nAND scraped_at >= :date_filter"
            params["date_filter"] = date_filter

        query += """
        GROUP BY tag
        ORDER BY posts DESC
        LIMIT 15
        """

        try:
            statistics["collection"]["hashtag_distribution"] = [
                dict(row) for row in db.execute(text(query), params).mappings().all()
            ]
        except Exception:
            db.rollback()
            statistics["collection"]["hashtag_distribution"] = []

        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("pinterest_posts", "pin_id", "scraped_at", "ist")], date_filter, group_by
        )

        # (A second posts_trend assignment treating `scraped_at` as UTC used to follow; the column holds IST wall-clock, so it
        #  overrode the "ist" call above and shifted every bucket by 5.5 h. Removed.)
        return statistics

    finally:
        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("pinterest", get_statistics)
