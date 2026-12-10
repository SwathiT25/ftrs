from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import get_collection_trend
from datetime import datetime, timedelta
from socialmon_backend.services.telegram_config_service import load_channels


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
    from collections import OrderedDict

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

    configured_channels = load_channels().get("channels", [])

    try:
        statistics = {
            "executive": {},
            "pipeline": {},
            "collection": {},
        }

        # Query pipeline runs
        query = f"""
        SELECT
            {group_expression} AS run_date,
            COUNT(*) AS runs,
            COALESCE(SUM(items_processed), 0) AS items_processed,
            COALESCE(SUM(rows_collected), 0) AS rows_collected,
            COALESCE(SUM(rows_inserted), 0) AS rows_inserted
        FROM telegram_pipeline_runs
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

        query += f"\nGROUP BY {group_expression}\nORDER BY {group_expression}"

        try:
            rows = db.execute(text(query), params).mappings().all()
        except ProgrammingError:
            db.rollback()
            rows = []

        statistics["pipeline"]["runs"] = fill_missing_periods(
            rows, group_by, date_filter
        )

        # Executive KPIs (filtered by selected date_range)
        try:
            exec_sql = "SELECT COUNT(DISTINCT post_url) AS total_posts FROM telegram_posts"
            exec_params = {}
            if date_filter:
                exec_sql += " WHERE scraped_at >= :date_filter"
                exec_params["date_filter"] = date_filter
            exec_stats = db.execute(text(exec_sql), exec_params).mappings().first()
            total_posts = exec_stats["total_posts"] if exec_stats else 0
        except ProgrammingError:
            db.rollback()
            total_posts = 0

        # "Active Channels" = channels currently enabled in config.json,
        # not a count derived from historical post data. This makes the
        # number respond immediately to toggling a channel on/off in the
        # Channels page, instead of lagging behind (or never reflecting)
        # what's actually configured to run.
        active_channels = sum(
            1 for c in configured_channels if c.get("enabled", True)
        )

        statistics["executive"] = {
            "total_posts": total_posts,
            "total_channels": active_channels,
            "configured_channels": len(configured_channels),
            "healthy_pipelines": 1 if total_posts > 0 else 0,
            "running_pipelines": 0,
            "failed_pipelines": 0,
            "configured_pipelines": 1,
        }

        # Channel Distribution — top channels by message volume
        chan_query = """
        SELECT
            channel_name AS keyword,
            COUNT(DISTINCT post_url) AS posts
        FROM telegram_posts
        WHERE 1=1
        """
        chan_params = {}
        if date_filter:
            chan_query += " AND scraped_at >= :date_filter"
            chan_params["date_filter"] = date_filter
        chan_query += " GROUP BY channel_name ORDER BY posts DESC LIMIT 15"

        try:
            statistics["collection"]["channel_distribution"] = [
                dict(r) for r in db.execute(text(chan_query), chan_params).mappings().all()
            ]
        except ProgrammingError:
            db.rollback()
            statistics["collection"]["channel_distribution"] = []

        # Language Distribution — top languages detected in posts
        lang_query = """
        SELECT
            COALESCE(NULLIF(language, ''), 'unknown') AS keyword,
            COUNT(DISTINCT post_url) AS posts
        FROM telegram_posts
        WHERE 1=1
        """
        lang_params = {}
        if date_filter:
            lang_query += " AND scraped_at >= :date_filter"
            lang_params["date_filter"] = date_filter
        lang_query += " GROUP BY language ORDER BY posts DESC LIMIT 15"

        try:
            statistics["collection"]["language_distribution"] = [
                dict(r) for r in db.execute(text(lang_query), lang_params).mappings().all()
            ]
        except ProgrammingError:
            db.rollback()
            statistics["collection"]["language_distribution"] = []

        # Health status breakdown
        statistics["pipeline"]["health"] = [
            {"status": "Healthy", "total": statistics["executive"]["healthy_pipelines"]},
            {"status": "Running", "total": statistics["executive"]["running_pipelines"]},
            {"status": "Failed", "total": statistics["executive"]["failed_pipelines"]},
        ]

        # Items collected per period, drawn by the Statistics page's collection trend chart (collection_trend.py);
        # the same "collected at" column the distributions above filter on, ids counted once like the totals.
        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("telegram_posts", "post_url", "scraped_at")], date_filter, group_by)
        return statistics
    finally:
        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("telegram", get_statistics)
