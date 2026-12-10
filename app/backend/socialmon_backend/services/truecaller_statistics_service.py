from collections import OrderedDict
from datetime import datetime, timedelta

from sqlalchemy import bindparam, text

from socialmon_backend.database import SessionLocal
from socialmon_backend.services.truecaller_config_service import load_numbers
from socialmon_backend.services.truecaller_service import NUMBERS_TABLE, PLATFORM_ALIASES, _table_exists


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
            return value.replace(minute=0, second=0, microsecond=0)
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
            "run_date": key, "runs": 0, "items_processed": 0,
            "rows_collected": 0, "rows_inserted": 0,
        }

    for row in rows:
        buckets[_bucket_key(row["run_date"], group_by)] = dict(row)

    return list(buckets.values())


def get_statistics(date_range: str = "7d", pipeline: str = "all", group_by: str = "day"):
    db = SessionLocal()
    date_filter = get_date_filter(date_range)
    group_expression = get_group_expression(group_by)
    configured_numbers = [n for n in load_numbers() if n.get("enabled", True)]

    statistics = {
        "executive": {},
        "pipeline": {"runs": [], "health": []},
        "collection": {
            "country_distribution": [],
            "carrier_distribution": [],
            "line_type_distribution": [],
            "category_distribution": [],
        },
    }

    try:
        has_runs = _table_exists(db.connection(), "scraper_runs")
        has_numbers = _table_exists(db.connection(), NUMBERS_TABLE)

        healthy = running = failed = 0

        # ── pipeline runs over time ───────────────────────────────
        if has_runs:
            conditions = ["LOWER(platform) IN :platforms"]
            params = {"platforms": list(PLATFORM_ALIASES)}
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
                GROUP BY {group_expression} ORDER BY {group_expression}
            """
            rows = db.execute(
                text(query).bindparams(bindparam("platforms", expanding=True)), params
            ).mappings().all()
            statistics["pipeline"]["runs"] = fill_missing_periods(rows, group_by, date_filter)

            # ── current pipeline health (latest run per scraper) ──
            latest = db.execute(
                text("""
                    SELECT DISTINCT ON (scraper_name) scraper_name, status
                    FROM scraper_runs
                    WHERE LOWER(platform) IN :platforms
                    ORDER BY scraper_name, started_at DESC
                """).bindparams(bindparam("platforms", expanding=True)),
                {"platforms": list(PLATFORM_ALIASES)},
            ).mappings().all()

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

        # ── executive KPIs (filtered by selected date_range) ───────
        if has_numbers:
            tc_sql = f"SELECT COUNT(DISTINCT e164) FROM {NUMBERS_TABLE}"
            tc_params = {}
            if date_filter:
                tc_sql += " WHERE collected_time >= :date_filter"
                tc_params["date_filter"] = date_filter
            total_numbers = db.execute(text(tc_sql), tc_params).scalar() or 0
        else:
            total_numbers = 0
        statistics["executive"] = {
            "total_numbers": total_numbers or 0,
            "configured_numbers": len(configured_numbers),
            "healthy_pipelines": healthy,
            "running_pipelines": running,
            "failed_pipelines": failed,
            "configured_pipelines": healthy + running + failed,
        }

        # ── collection breakdowns ─────────────────────────────────
        if has_numbers:
            def distribution(expr, limit=15):
                where = [f"{expr} IS NOT NULL", f"{expr} <> ''"]
                p = {}
                if date_filter:
                    where.append("collected_time >= :date_filter")
                    p["date_filter"] = date_filter
                sql = f"""
                    SELECT {expr} AS label, COUNT(DISTINCT e164) AS numbers
                    FROM {NUMBERS_TABLE}
                    WHERE {' AND '.join(where)}
                    GROUP BY {expr} ORDER BY numbers DESC LIMIT {int(limit)}
                """
                return [dict(r) for r in db.execute(text(sql), p).mappings().all()]

            c = statistics["collection"]
            c["country_distribution"] = [
                {"country": r["label"], "numbers": r["numbers"]}
                for r in distribution("COALESCE(NULLIF(country_name, ''), country_iso)")
            ]
            c["carrier_distribution"] = [
                {"carrier": r["label"], "numbers": r["numbers"]}
                for r in distribution("NULLIF(carrier, 'Unknown')")
            ]
            c["line_type_distribution"] = [
                {"line_type": r["label"], "numbers": r["numbers"]}
                for r in distribution("line_type")
            ]
            c["category_distribution"] = [
                {"category": r["label"], "numbers": r["numbers"]}
                for r in distribution("category")
            ]

        return statistics

    finally:
        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("truecaller", get_statistics)
