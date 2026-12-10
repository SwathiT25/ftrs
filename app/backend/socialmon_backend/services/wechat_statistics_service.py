from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text

from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import (
    collected_since_sql,
    get_collection_trend,
    ist_start,
)
from socialmon_backend.services.pipeline_filters import effective_status_sql
from socialmon_backend.services.wechat_config_service import enabled_keywords

COLLECTED_AT = "COALESCE(collected_at, scraped_at, published_at)"


def get_date_filter(date_range: str):
    now = datetime.now()
    deltas = {
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
    }
    return now - deltas[date_range] if date_range in deltas else None


def _get_group_expression(group_by: str):
    mapping = {
        "hour": "DATE_TRUNC('hour', started_at)",
        "day": "DATE(started_at)",
        "week": "DATE_TRUNC('week', started_at)",
        "month": "DATE_TRUNC('month', started_at)",
    }
    return mapping.get(group_by, "DATE(started_at)")


def _fill_missing_periods(rows, group_by: str, date_filter):
    now = datetime.now()
    if date_filter:
        start = date_filter
    elif rows:
        first_date = rows[0]["run_date"]
        start = datetime.combine(first_date, datetime.min.time()) if hasattr(first_date, "year") and not isinstance(first_date, datetime) else first_date.replace(tzinfo=None)
    else:
        return []

    start = start.replace(tzinfo=None)
    lookup = {}
    for row in rows:
        d = row["run_date"]
        key = d.strftime("%Y-%m-%d %H:00") if group_by == "hour" and isinstance(d, datetime) else str(d)[:10]
        lookup[key] = row

    timeline = OrderedDict()
    current = start
    while current <= now:
        if group_by == "hour":
            key = current.strftime("%Y-%m-%d %H:00")
            current += timedelta(hours=1)
        elif group_by == "week":
            week_start = current - timedelta(days=current.weekday())
            key = week_start.strftime("%Y-%m-%d")
            current += timedelta(weeks=1)
        elif group_by == "month":
            key = current.strftime("%Y-%m-01")
            current = current.replace(year=current.year + 1, month=1) if current.month == 12 else current.replace(month=current.month + 1)
        else:
            key = current.strftime("%Y-%m-%d")
            current += timedelta(days=1)

        row = lookup.get(key)
        timeline[key] = {
            "run_date": key,
            "runs": int(row["runs"]) if row else 0,
            "items_processed": int(row["items_processed"]) if row else 0,
            "rows_collected": int(row["rows_collected"]) if row else 0,
            "rows_inserted": int(row["rows_inserted"]) if row else 0,
            "duplicates_skipped": int(row["duplicates_skipped"]) if row else 0,
        }

    return list(timeline.values())


def get_statistics(
    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",
):
    db = SessionLocal()
    try:
        date_filter = get_date_filter(date_range)
        since_sql = f" AND {collected_since_sql(COLLECTED_AT, 'utc')}" if date_filter else ""
        since_params = {"date_filter": ist_start(date_filter)} if date_filter else {}
        group_expr = _get_group_expression(group_by)

        statistics = {"executive": {}, "pipeline": {}, "collection": {}}

        latest_rows = db.execute(
            text(
                f"""
                SELECT DISTINCT ON (scraper_name)
                    scraper_name AS pipeline_name,
                    {effective_status_sql()} AS status
                FROM scraper_runs
                WHERE LOWER(platform) IN ('wechat', 'we_chat')
                ORDER BY scraper_name, started_at DESC
                """
            )
        ).mappings().all()

        healthy = running = failed = 0
        for r in latest_rows:
            s = str(r["status"] or "").upper()
            if s == "RUNNING":
                running += 1
            elif s in ("SUCCESS", "PARTIAL", "PARTIAL_SUCCESS"):
                healthy += 1
            else:
                failed += 1
        total_pipelines = healthy + running + failed

        statistics["pipeline"]["health"] = [
            {"status": "Healthy", "total": healthy},
            {"status": "Running", "total": running},
            {"status": "Failed", "total": failed},
        ]

        # Pipeline runs trend
        run_conds = ["LOWER(platform) IN ('wechat', 'we_chat')"]
        run_params = {}
        if pipeline != "all":
            run_conds.append("scraper_name = :pipeline")
            run_params["pipeline"] = pipeline
        if date_filter:
            run_conds.append("started_at >= :date_filter")
            run_params["date_filter"] = date_filter

        run_rows = db.execute(
            text(
                f"""
                SELECT
                    {group_expr} AS run_date,
                    COUNT(*) AS runs,
                    COALESCE(SUM(targets_processed), 0) AS items_processed,
                    COALESCE(SUM(items_processed), 0) AS rows_collected,
                    COALESCE(SUM(items_saved), 0) AS rows_inserted,
                    COALESCE(SUM(duplicates), 0) AS duplicates_skipped
                FROM scraper_runs
                WHERE {" AND ".join(run_conds)}
                GROUP BY {group_expr}
                ORDER BY {group_expr}
                """
            ),
            run_params,
        ).mappings().all()

        statistics["pipeline"]["runs"] = _fill_missing_periods(run_rows, group_by, date_filter)

        total_posts_collected = int(
            db.execute(
                text(f"SELECT COUNT(DISTINCT article_key) FROM wechat_posts WHERE 1=1 {since_sql}"),
                since_params,
            ).scalar()
            or 0
        )

        statistics["executive"] = {
            "total_posts_collected": total_posts_collected,
            "configured_keywords": len(enabled_keywords()),
            "healthy_pipelines": healthy,
            "running_pipelines": running,
            "failed_pipelines": failed,
            "configured_pipelines": max(1, total_pipelines),
        }

        statistics["collection"]["keyword_distribution"] = [
            dict(r)
            for r in db.execute(
                text(
                    f"""
                    SELECT keyword, COUNT(DISTINCT article_key) AS posts
                    FROM wechat_posts
                    WHERE keyword IS NOT NULL AND TRIM(keyword) <> '' {since_sql}
                    GROUP BY keyword
                    ORDER BY posts DESC
                    LIMIT 15
                    """
                ),
                since_params,
            ).mappings().all()
        ]

        statistics["collection"]["account_distribution"] = [
            dict(r)
            for r in db.execute(
                text(
                    f"""
                    SELECT account_name AS account, COUNT(DISTINCT article_key) AS posts
                    FROM wechat_posts
                    WHERE account_name IS NOT NULL AND TRIM(account_name) <> '' {since_sql}
                    GROUP BY account_name
                    ORDER BY posts DESC
                    LIMIT 15
                    """
                ),
                since_params,
            ).mappings().all()
        ]

        statistics["collection"]["posts_trend"] = get_collection_trend(
            db,
            [("wechat_posts", "article_key", COLLECTED_AT)],
            date_filter,
            group_by,
        )

        return statistics
    finally:
        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("wechat", get_statistics)
