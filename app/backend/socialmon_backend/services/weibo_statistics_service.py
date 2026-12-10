from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.weibo_keyword_service import list_keywords
from socialmon_backend.services.pipeline_filters import effective_status_sql
from socialmon_backend.services.collection_trend import collected_since_sql, get_collection_trend, ist_start

# Weibo is keyword-based, so the statistics mirror tiktok_statistics_service
# (keyword_distribution). Keywords live in Weibo/config/keywords.json; the
# "Configured Keywords" card counts the enabled ones from that file.
#
# Pipeline health is a 3-state set (success / partial / failure).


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
            "duplicates_skipped": 0,

        }

    for row in rows:

        value = row["run_date"]

        if isinstance(value, datetime):

            key = value.replace(minute=0, second=0, microsecond=0) if group_by == "hour" else value.date()

        else:

            key = value

        buckets[key] = dict(row)

    return list(buckets.values())


def _keyword_distribution(conn, date_filter):

    query = """
        SELECT
            keyword,
            COUNT(DISTINCT weibo_id) AS posts
        FROM weibo_posts
        WHERE keyword IS NOT NULL
    """

    params = {}

    if date_filter:

        query += f"\nAND {collected_since_sql('scraped_at')}"
        params["date_filter"] = ist_start(date_filter)

    query += "\nGROUP BY keyword\nORDER BY posts DESC\nLIMIT 15\n"

    return [
        dict(row)
        for row in conn.execute(text(query), params).mappings().all()
    ]


def get_statistics(

    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",

):

    date_filter = get_date_filter(date_range)
    group_expression = get_group_expression(group_by)

    file_keywords = list_keywords()
    enabled_count = sum(1 for k in file_keywords if k["enabled"])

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
            COALESCE(SUM(duplicates_skipped),0) AS duplicates_skipped
        FROM weibo_pipeline_runs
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

        statistics["pipeline"]["runs"] = fill_missing_periods(
            rows,
            group_by,
            date_filter,
        )

        #
        # Pipeline Health (latest run per pipeline_name) -- 3-state
        #

        latest = conn.execute(
            text(f"""
                SELECT DISTINCT ON (pipeline_name)
                    pipeline_name,
                    {effective_status_sql()} AS status
                FROM weibo_pipeline_runs
                ORDER BY
                    pipeline_name,
                    started_at DESC
            """)
        ).mappings().all()

        healthy = 0
        partial = 0
        failed = 0

        for row in latest:

            status = (row["status"] or "").lower()

            if status == "success":

                healthy += 1

            elif status == "partial":

                partial += 1

            else:

                failed += 1

        total_pipelines = healthy + partial + failed

        statistics["pipeline"]["health"] = [

            {"status": "Healthy", "total": healthy},
            {"status": "Partial", "total": partial},
            {"status": "Failed", "total": failed},

        ]

        #
        # Executive KPIs
        #

        # Follows the selected date range (collection time = scraped_at),
        # same as every other platform's headline total.
        posts_query = "SELECT COUNT(DISTINCT weibo_id) FROM weibo_posts"
        posts_params = {}

        if date_filter:

            posts_query += f"\nWHERE {collected_since_sql('scraped_at')}"
            posts_params["date_filter"] = ist_start(date_filter)

        total_posts_collected = conn.execute(
            text(posts_query), posts_params
        ).scalar()

        query = """
        SELECT
            COALESCE(SUM(rows_collected), 0) AS total_rows_collected,
            COALESCE(SUM(rows_inserted), 0) AS total_rows_inserted,
            COALESCE(SUM(duplicates_skipped), 0) AS total_duplicates_skipped
        FROM weibo_pipeline_runs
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

            "total_posts_collected": total_posts_collected,
            "total_rows_collected": totals["total_rows_collected"],
            "total_rows_inserted": totals["total_rows_inserted"],
            "total_duplicates_skipped": totals["total_duplicates_skipped"],
            "configured_keywords": enabled_count,
            "healthy_pipelines": healthy,
            "partial_pipelines": partial,
            "failed_pipelines": failed,
            "configured_pipelines": total_pipelines,

        }

        #
        # Keyword Distribution -- every keyword in weibo_posts (no
        # keywords.json filter), restricted to the selected date range. An
        # empty range is shown empty (no all-time fallback), like the other
        # platforms.
        #

        statistics["collection"]["keyword_distribution"] = (
            _keyword_distribution(conn, date_filter)
        )

        statistics["collection"]["posts_trend"] = get_collection_trend(
            conn, [("weibo_posts", "weibo_id", "scraped_at")], date_filter, group_by
        )

        return statistics


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("weibo", get_statistics)
