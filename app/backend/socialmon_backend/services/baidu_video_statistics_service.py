from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from socialmon_backend.services.collection_trend import get_collection_trend

from socialmon_backend.database import SessionLocal
from socialmon_backend.services.baidu_video_config_service import load_keywords


def _utcnow() -> datetime:
    """Return naive UTC to match the scraper's stored timestamps."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_date_filter(date_range: str):
    """Return the lower bound for the selected pipeline-run period."""
    now = _utcnow()
    deltas = {
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
    }
    return now - deltas[date_range] if date_range in deltas else None


def get_group_expression(group_by: str):
    """SQL expression used to group pipeline runs."""
    mapping = {
        "hour": "DATE_TRUNC('hour', started_at)",
        "day": "DATE(started_at)",
        "week": "DATE_TRUNC('week', started_at)",
        "month": "DATE_TRUNC('month', started_at)",
    }
    return mapping.get(group_by, "DATE(started_at)")


def _bucket_key(value, group_by):
    if isinstance(value, datetime):
        if group_by == "hour":
            return value.replace(minute=0, second=0, microsecond=0)
        if group_by == "month":
            return value.replace(day=1).date()
        if group_by == "week":
            value = value - timedelta(days=value.weekday())
        return value.date()
    return value


def _iso(key):
    return key.isoformat() if hasattr(key, "isoformat") else str(key)


def fill_missing_periods(rows, group_by: str, date_filter):
    """Fill missing time buckets with zeroes for the pipeline chart."""
    if not date_filter:
        result = []
        for row in rows:
            item = dict(row)
            key = _bucket_key(item["run_date"], group_by)
            item["run_date"] = _iso(key)
            item["date"] = item["run_date"]
            result.append(item)
        return result

    now = _utcnow()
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
                current = current.replace(
                    year=current.year + 1, month=1, day=1
                )
            else:
                current = current.replace(
                    month=current.month + 1, day=1
                )
        else:
            break

        buckets[key] = {
            "run_date": key.isoformat(),
            "date": key.isoformat(),
            "runs": 0,
            "items_processed": 0,
            "rows_collected": 0,
            "rows_inserted": 0,
        }

    for row in rows:
        item = dict(row)
        key = _bucket_key(item["run_date"], group_by)
        item["run_date"] = _iso(key)
        item["date"] = item["run_date"]
        buckets[key] = item

    return list(buckets.values())


def _safe_load_keywords():
    """Load enabled configured keywords without breaking analytics."""
    try:
        values = load_keywords() or []
        result = []

        for item in values:
            if not isinstance(item, dict):
                continue

            keyword = str(item.get("keyword") or "").strip()
            enabled = item.get("enabled", True)

            if keyword and enabled:
                result.append(keyword)

        return result
    except Exception:
        # Collection statistics can still be calculated from stored rows.
        return []


def _distribution(rows, label_key):
    """Return both {label_key, videos} and {name, value} so any chart works."""
    return [
        {
            label_key: row[label_key],
            "name": row[label_key],
            "videos": int(row["videos"] or 0),
            "value": int(row["videos"] or 0),
        }
        for row in rows
    ]


def get_statistics(
    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",
):
    db = SessionLocal()

    try:
        date_filter = get_date_filter(date_range)
        group_expression = get_group_expression(group_by)
        configured_keywords = _safe_load_keywords()

        statistics = {
            "executive": {},
            "pipeline": {},
            "collection": {},
        }

        # ---------------------------------------------------------
        # 1. PIPELINE RUN HISTORY (date filter applies here only)
        # ---------------------------------------------------------
        conditions = []
        params = {}

        if pipeline and pipeline.lower() != "all":
            conditions.append("pipeline_name = :pipeline")
            params["pipeline"] = pipeline

        if date_filter:
            conditions.append("started_at >= :date_filter")
            params["date_filter"] = date_filter

        query = f"""
            SELECT
                {group_expression} AS run_date,
                COUNT(*) AS runs,
                COALESCE(SUM(items_processed), 0) AS items_processed,
                COALESCE(SUM(rows_collected), 0) AS rows_collected,
                COALESCE(SUM(rows_inserted), 0) AS rows_inserted
            FROM baidu_video_pipeline_run
        """

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += f" GROUP BY {group_expression} ORDER BY {group_expression}"

        run_rows = db.execute(text(query), params).mappings().all()

        statistics["pipeline"]["runs"] = fill_missing_periods(
            run_rows, group_by, date_filter
        )

        # ---------------------------------------------------------
        # 2. LATEST PIPELINE STATUS
        # ---------------------------------------------------------
        latest_rows = db.execute(
            text("""
                SELECT DISTINCT ON (pipeline_name)
                    pipeline_name,
                    status
                FROM baidu_video_pipeline_run
                ORDER BY pipeline_name, started_at DESC
            """)
        ).mappings().all()

        healthy = 0
        running = 0
        failed = 0

        for row in latest_rows:
            status = str(row.get("status") or "").strip().upper()
            status = status.replace("-", "_").replace(" ", "_")

            if status == "RUNNING":
                running += 1
            elif status in {
                "SUCCESS",
                "SUCCEEDED",
                "PARTIAL",
                "PARTIAL_SUCCESS",
                "PARTIAL_SUCCESSFUL",
            }:
                healthy += 1
            else:
                failed += 1

        statistics["pipeline"]["health"] = [
            {"status": "Healthy", "total": healthy},
            {"status": "Running", "total": running},
            {"status": "Failed", "total": failed},
        ]

        # ---------------------------------------------------------
        # 3. EXECUTIVE KPIs
        # ---------------------------------------------------------
        videos_query = """
                SELECT COUNT(DISTINCT video_url)
                FROM baidu_video_posts
                WHERE video_url IS NOT NULL
                  AND TRIM(video_url) <> ''
        """
        videos_params = {}

        if date_filter:
            videos_query += "  AND collected_time >= :date_filter"
            videos_params["date_filter"] = date_filter

        total_videos = db.execute(
            text(videos_query), videos_params
        ).scalar() or 0

        statistics["executive"] = {
            "total_videos": int(total_videos),
            "total_posts": int(total_videos),  # alias
            "configured_keywords": len(configured_keywords),
            "healthy_pipelines": healthy,
            "running_pipelines": running,
            "failed_pipelines": failed,
            "configured_pipelines": len(latest_rows),
        }

        # ---------------------------------------------------------
        # 4. COLLECTION BREAKDOWNS (no date filter, so old videos show;
        #    the headline totals above DO follow the date range)
        # ---------------------------------------------------------
        def breakdown(column, alias):
            rows = db.execute(
                text(f"""
                    SELECT
                        TRIM({column}) AS {alias},
                        COUNT(DISTINCT video_url) AS videos
                    FROM baidu_video_posts
                    WHERE {column} IS NOT NULL
                      AND TRIM({column}) <> ''
                      AND video_url IS NOT NULL
                      AND TRIM(video_url) <> ''
                    GROUP BY TRIM({column})
                    ORDER BY videos DESC, {alias} ASC
                    LIMIT 15
                """)
            ).mappings().all()
            return _distribution(rows, alias)

        keywords = breakdown("keyword_used", "keyword")
        sources = breakdown("source", "source")
        categories = breakdown("category", "category")

        statistics["collection"] = {
            "keyword_distribution": keywords,
            "source_distribution": sources,
            "category_distribution": categories,
            # aliases in case the frontend uses these names
            "top_keywords": keywords,
            "top_sources": sources,
            "top_categories": categories,
        }

        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("baidu_video_posts", "video_url", "collected_time")], date_filter, group_by
        )

        return statistics

    finally:
        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("baidu-video", get_statistics)
