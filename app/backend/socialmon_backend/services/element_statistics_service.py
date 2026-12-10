"""Statistics for Element, read from the collector's SQLite DB."""
from collections import OrderedDict
from datetime import datetime, timedelta

from socialmon_backend.services.element_config_service import load_rooms
from socialmon_backend.services.element_paths import SCRAPER_PIPELINE, SCRAPER_SCRIPTS
from socialmon_backend.services.element_sqlite import query, scalar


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
    # started_at is stored as 'YYYY-MM-DDTHH:MM:SS'
    mapping = {
        "hour": "strftime('%Y-%m-%d %H:00:00', started_at)",
        "day": "date(started_at)",
        "week": "date(started_at, 'weekday 0', '-6 days')",   # Monday of that week
        "month": "strftime('%Y-%m-01', started_at)",
    }
    return mapping.get(group_by, "date(started_at)")


def _script_filter(pipeline: str):
    """SQL condition + params for the pipeline dropdown."""
    if pipeline in ("all", "", None):
        return None, []
    if pipeline == SCRAPER_PIPELINE or pipeline in SCRAPER_SCRIPTS:
        return f"script IN ({','.join('?' * len(SCRAPER_SCRIPTS))})", list(SCRAPER_SCRIPTS)
    return "script = ?", [pipeline]


def _to_key(value, group_by):
    if not value:
        return None
    try:
        if group_by == "hour":
            return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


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
        buckets[row["run_date"]] = dict(row)

    return list(buckets.values())


def _pg_overlay(statistics, date_filter, group_by):
    """Messages live in Postgres (kashmirfight_posts) so the stats work wherever the collector
    runs; when that table has rows it is the source for totals, breakdowns and the trend."""
    from sqlalchemy import text
    from socialmon_backend.database import engine
    from socialmon_backend.services.collection_trend import get_collection_trend

    with engine.connect() as c:
        if not c.execute(text("SELECT EXISTS (SELECT 1 FROM kashmirfight_posts)")).scalar():
            return
        where, p = ("WHERE posted_at >= :f", {"f": date_filter}) if date_filter else ("", {})
        statistics["executive"]["total_messages"] = c.execute(
            text(f"SELECT COUNT(*) FROM kashmirfight_posts {where}"), p).scalar()

        def dist(col, key):
            rows = c.execute(text(
                f"SELECT {col} AS label, COUNT(*) AS messages FROM kashmirfight_posts "
                f"{where + (' AND ' if where else 'WHERE ')}{col} IS NOT NULL AND btrim({col}::text) <> '' "
                f"GROUP BY 1 ORDER BY messages DESC LIMIT 15"), p).all()
            return [{key: r.label, "messages": r.messages} for r in rows]

        statistics["collection"]["room_distribution"] = [
            {"room": r["room"], "messages": r["messages"]} for r in dist("room_name", "room")]
        statistics["collection"]["sender_distribution"] = dist("username", "sender")
        statistics["collection"]["type_distribution"] = dist("message_type", "type")
        statistics["collection"]["posts_trend"] = get_collection_trend(
            c, [("kashmirfight_posts", "COALESCE(message_id, dedupe_key)", "posted_at")], date_filter, group_by)


def _central_pipeline_overlay(statistics, date_filter, group_by):
    """Pipeline runs / health from the central scraper_runs table when Element has runs there."""
    from socialmon_backend.services import element_db
    res = element_db.central_pipeline_stats(date_filter, group_by)
    if not res:
        return
    runs, health = res
    statistics["pipeline"]["runs"] = runs
    statistics["pipeline"]["health"] = health
    by = {h["status"]: h["total"] for h in health}
    ex = statistics["executive"]
    ex["healthy_pipelines"], ex["running_pipelines"], ex["failed_pipelines"] = (
        by.get("Healthy", 0), by.get("Running", 0), by.get("Failed", 0))
    ex["configured_pipelines"] = sum(by.values())


def get_statistics(date_range: str = "7d", pipeline: str = "all", group_by: str = "day"):
    try:
        from socialmon_backend.services.element_sync_service import sync_all
        sync_all()
    except Exception as exc:
        print(f"[Element] sync skipped: {exc}")

    date_filter = get_date_filter(date_range)
    group_expression = get_group_expression(group_by)
    stamp = date_filter.strftime("%Y-%m-%dT%H:%M:%S") if date_filter else None

    configured = [r for r in load_rooms() if r.get("enabled", True)]
    statistics = {"executive": {}, "pipeline": {}, "collection": {}}

    # -- pipeline runs over time ---------------------------------------
    conditions, params = ["started_at IS NOT NULL"], []
    cond, cond_params = _script_filter(pipeline)
    if cond:
        conditions.append(cond)
        params += cond_params
    if date_filter:
        conditions.append("started_at >= ?")
        params.append(stamp)

    rows = query(
        f"""
        SELECT {group_expression} AS run_date,
               COUNT(*) AS runs,
               COALESCE(SUM(rows_added + rows_enriched), 0) AS items_processed,
               COALESCE(SUM(rows_added + rows_enriched), 0) AS rows_collected,
               COALESCE(SUM(rows_added), 0)                 AS rows_inserted
        FROM pipeline_runs
        WHERE {' AND '.join(conditions)}
        GROUP BY run_date
        ORDER BY run_date
        """,
        tuple(params),
    )
    keyed = []
    for r in rows:
        key = _to_key(r["run_date"], group_by)
        if key is not None:
            keyed.append({**r, "run_date": key})
    statistics["pipeline"]["runs"] = fill_missing_periods(keyed, group_by, date_filter)

    # -- current pipeline health (latest run per logical pipeline) -----
    latest = query(
        """
        SELECT script, status, run_id FROM pipeline_runs
        WHERE run_id IN (SELECT MAX(run_id) FROM pipeline_runs GROUP BY script)
        """
    )
    logical = {}
    for row in latest:       # collect.py and main_collect count as one pipeline
        key = SCRAPER_PIPELINE if row["script"] in SCRAPER_SCRIPTS else row["script"]
        if key not in logical or row["run_id"] > logical[key]["run_id"]:
            logical[key] = row

    healthy = running = failed = 0
    for row in logical.values():
        status = (row["status"] or "").lower()
        if status == "running":
            running += 1
        elif status in ("success", "stopped"):
            healthy += 1
        else:
            failed += 1

    statistics["pipeline"]["health"] = [
        {"status": "Healthy", "total": healthy},
        {"status": "Running", "total": running},
        {"status": "Failed", "total": failed},
    ]

    # -- executive KPIs (filtered by selected date_range) ----------------
    total_messages = (
        scalar("SELECT COUNT(*) FROM messages WHERE created_at >= ?", (stamp,))
        if date_filter
        else scalar("SELECT COUNT(*) FROM messages")
    )
    statistics["executive"] = {
        "total_messages": total_messages,
        "configured_rooms": len(configured),
        "healthy_pipelines": healthy,
        "running_pipelines": running,
        "failed_pipelines": failed,
        "configured_pipelines": healthy + running + failed,
    }

    # -- collection breakdowns -------------------------------------------
    where, p = "", ()
    if date_filter:
        where, p = "WHERE m.created_at >= ?", (stamp,)

    statistics["collection"]["room_distribution"] = query(
        f"""
        SELECT r.room_name AS room, COUNT(*) AS messages
        FROM messages m JOIN rooms r ON r.room_pk = m.room_pk
        {where}
        GROUP BY r.room_pk ORDER BY messages DESC LIMIT 15
        """, p)
    statistics["collection"]["sender_distribution"] = query(
        f"""
        SELECT u.username AS sender, COUNT(*) AS messages
        FROM messages m JOIN users u ON u.user_pk = m.user_pk
        {where}
        GROUP BY u.user_pk ORDER BY messages DESC LIMIT 15
        """, p)
    statistics["collection"]["type_distribution"] = query(
        f"""
        SELECT m.message_type AS type, COUNT(*) AS messages
        FROM messages m
        {where}
        GROUP BY m.message_type ORDER BY messages DESC LIMIT 15
        """, p)

    try:
        _pg_overlay(statistics, date_filter, group_by)
        _central_pipeline_overlay(statistics, date_filter, group_by)
    except Exception as exc:
        print(f"[Element] Postgres stats skipped: {exc}")
    statistics["collection"].setdefault("posts_trend", [])

    return statistics


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("element", get_statistics)
