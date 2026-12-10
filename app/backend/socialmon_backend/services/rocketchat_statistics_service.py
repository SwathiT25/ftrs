from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import text

from socialmon_backend.database import SessionLocal
from socialmon_backend.services.rocketchat_config_service import load_channels
from socialmon_backend.services.rocketchat_columns import get_message_columns, exprs

MESSAGES_TABLE = "rocketchat_messages"
PLATFORM_VALUES = ('rocket-chat', 'rocket_chat', 'rocketchat', 'rocket.chat')


def get_date_filter(date_range: str):
    now = datetime.now()
    deltas = {
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
    }
    return now - deltas[date_range] if date_range in deltas else None


def get_group_expression(group_by: str):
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
            return value.replace(tzinfo=None, minute=0, second=0, microsecond=0)
        return value.date()
    return value


def fill_missing_periods(rows, group_by: str, date_filter):
    """Zero-fill empty periods so charts have a continuous x axis."""
    if not date_filter:
        return [dict(r) for r in rows]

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
            current = (
                current.replace(year=current.year + 1, month=1, day=1)
                if current.month == 12
                else current.replace(month=current.month + 1, day=1)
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
        buckets[_bucket_key(row["run_date"], group_by)] = dict(row)

    return list(buckets.values())


def _platform_clause():
    values = ", ".join(f"'{v}'" for v in PLATFORM_VALUES)
    return f"LOWER(platform) IN ({values})"


def _has_table(db, name: str) -> bool:
    return bool(
        db.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = :t
                )
                """
            ),
            {"t": name},
        ).scalar()
    )


def get_statistics(date_range: str = "7d", pipeline: str = "all", group_by: str = "day"):
    db = SessionLocal()
    date_filter = get_date_filter(date_range)
    group_expression = get_group_expression(group_by)

    configured = [c["name"] for c in load_channels() if c.get("enabled", True)]

    try:
        statistics = {"executive": {}, "pipeline": {}, "collection": {}}

        # -- pipeline runs over time (shared scraper_runs table) ---------
        conditions, params = [_platform_clause()], {}
        if pipeline != "all":
            conditions.append("scraper_name = :pipeline")
            params["pipeline"] = pipeline
        if date_filter:
            conditions.append("started_at >= :date_filter")
            params["date_filter"] = date_filter

        query = f"""
            SELECT
                {group_expression} AS run_date,
                COUNT(*) AS runs,
                COALESCE(SUM(items_processed), 0) AS items_processed,
                COALESCE(SUM(items_processed), 0) AS rows_collected,
                COALESCE(SUM(items_saved), 0)     AS rows_inserted
            FROM scraper_runs
            WHERE {' AND '.join(conditions)}
            GROUP BY {group_expression}
            ORDER BY {group_expression}
        """
        rows = db.execute(text(query), params).mappings().all()
        statistics["pipeline"]["runs"] = fill_missing_periods(rows, group_by, date_filter)

        # -- current pipeline health (latest run per pipeline) -----------
        latest = db.execute(
            text(f"""
                SELECT DISTINCT ON (scraper_name) scraper_name, status
                FROM scraper_runs
                WHERE {_platform_clause()}
                ORDER BY scraper_name, started_at DESC
            """)
        ).mappings().all()

        healthy = running = failed = 0
        for row in latest:
            status = (row["status"] or "").upper()
            if status == "RUNNING":
                running += 1
            elif status in ("SUCCESS", "PARTIAL", "PARTIAL_SUCCESS"):
                healthy += 1
            else:
                failed += 1

        statistics["pipeline"]["health"] = [
            {"status": "Healthy", "total": healthy},
            {"status": "Running", "total": running},
            {"status": "Failed", "total": failed},
        ]

        # -- executive KPIs (filtered by selected date_range) -----------
        has_messages = _has_table(db, MESSAGES_TABLE)
        x = exprs(get_message_columns(db)) if has_messages else {}
        if has_messages:
            rc_sql = f"SELECT COUNT(*) FROM {MESSAGES_TABLE}"
            rc_params = {}
            if date_filter and x.get("collected") and not x["collected"].startswith("NULL"):
                rc_sql += f" WHERE {x['collected']} >= :date_filter"
                rc_params["date_filter"] = date_filter
            total_messages = db.execute(text(rc_sql), rc_params).scalar() or 0
        else:
            total_messages = 0

        statistics["executive"] = {
            "total_messages": total_messages,
            "configured_channels": len(configured),
            "healthy_pipelines": healthy,
            "running_pipelines": running,
            "failed_pipelines": failed,
            "configured_pipelines": healthy + running + failed,
        }

        # -- collection breakdowns --------------------------------------

        def distribution(expr, limit=15):
            if not has_messages:
                return []
            where = [f"{expr} IS NOT NULL", f"TRIM(({expr})::text) <> ''"]
            p = {}
            if date_filter and x.get("collected") and not x["collected"].startswith("NULL"):
                where.append(f"{x['collected']} >= :date_filter")
                p["date_filter"] = date_filter
            sql = f"""
                SELECT {expr} AS label, COUNT(*) AS messages
                FROM {MESSAGES_TABLE}
                WHERE {' AND '.join(where)}
                GROUP BY 1
                ORDER BY messages DESC
                LIMIT {int(limit)}
            """
            return [dict(r) for r in db.execute(text(sql), p).mappings().all()]

        statistics["collection"]["channel_distribution"] = [
            {"channel": r["label"], "messages": r["messages"]}
            for r in distribution("channel_name")
        ]
        statistics["collection"]["sender_distribution"] = [
            {"sender": r["label"], "messages": r["messages"]}
            for r in distribution(x["sender"] if x else "NULL::text")
        ]
        statistics["collection"]["type_distribution"] = [
            {"type": r["label"], "messages": r["messages"]}
            for r in distribution(x["kind"] if x else "NULL::text")
        ]

        if has_messages and x.get("collected") and not x["collected"].startswith("NULL"):
            try:
                from socialmon_backend.services.collection_trend import get_collection_trend
                statistics["collection"]["posts_trend"] = get_collection_trend(
                    db, [(MESSAGES_TABLE, "message_id", x["collected"])], date_filter, group_by
                )
                if date_filter:
                    statistics["executive"]["total_messages"] = db.execute(
                        text(f"SELECT COUNT(*) FROM {MESSAGES_TABLE} WHERE {x['collected']} >= :f"),
                        {"f": date_filter},
                    ).scalar()
            except Exception:
                db.rollback()
                statistics["collection"]["posts_trend"] = []
        else:
            statistics["collection"]["posts_trend"] = []

        return statistics

    finally:
        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("rocket-chat", get_statistics)
