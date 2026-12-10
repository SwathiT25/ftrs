"""Database-backed overview, pipeline history and health check for Discord.

Uses the application's existing SQLAlchemy engine and the PostgreSQL tables
public.discord_posts and public.discord_pipeline_run (shaktidb_social).

discord_posts columns used here: message_id, is_matched, keyword_used
(comma separated), author, server_id, server_name, channel_id, channel_name,
url, content, "timestamp", collected_time, matched (JSONB).
"""

import logging

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services import discord_paths
from socialmon_backend.services.pipeline_filters import effective_status_sql

from socialmon_backend.services.discord_keyword_service import list_keywords

logger = logging.getLogger(__name__)


PIPELINE_NAME = "discord_keyword_scraper"
POSTS_TABLE = "discord_posts"
RUNS_TABLE = "discord_pipeline_run"

OK_STATUSES = {"SUCCESS", "PARTIAL", "PARTIAL_SUCCESS"}
FAILED_STATUSES = {"FAILED", "ERROR", "FAILURE", "TIMEOUT"}

RUN_COLUMNS = (
    "run_id",
    "pipeline_name",
    "item_type",
    "status",
    "started_at",
    "finished_at",
    "duration_seconds",
    "items_loaded",
    "items_processed",
    "rows_collected",
    "rows_inserted",
    "duplicates_skipped",
    "rows_filtered",
    "api_limit_hit",
    "warnings",
    "warning_summary",
    "errors",
    "error_summary",
    "status_message",
)


def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            text("""
                SELECT EXISTS (
                    SELECT 1
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name = :table_name
                )
            """),
            {"table_name": table_name},
        ).scalar()
    )


def _normalize_run(row) -> dict:
    run = dict(row)
    run["run_id"] = str(run["run_id"]) if run.get("run_id") else None
    run["pipeline_name"] = run.get("pipeline_name") or PIPELINE_NAME
    run["scraper_name"] = run["pipeline_name"]
    run["item_type"] = run.get("item_type") or "SERVER"
    run["status"] = str(run.get("status") or "UNKNOWN")

    for key in (
        "items_loaded",
        "items_processed",
        "rows_collected",
        "rows_inserted",
        "duplicates_skipped",
        "rows_filtered",
        "warnings",
        "errors",
    ):
        if run.get(key) is None:
            run[key] = 0

    if run.get("duration_seconds") is None:
        started, finished = run.get("started_at"), run.get("finished_at")
        if started and finished:
            run["duration_seconds"] = (finished - started).total_seconds()

    # DOUBLE PRECISION in the DB; the UI formats whole seconds
    if run.get("duration_seconds") is not None:
        run["duration_seconds"] = max(0, int(round(float(run["duration_seconds"]))))

    status = run["status"].upper()
    if status in FAILED_STATUSES and not run.get("error_message"):
        run["error_message"] = run.get("status_message")

    return run


def _fetch_runs(conn, limit: int = 50) -> list[dict]:
    if not _table_exists(conn, RUNS_TABLE):
        return []

    rows = conn.execute(
        text(f"""
            SELECT {', '.join(f'{effective_status_sql()} AS status' if c == 'status' else c for c in RUN_COLUMNS)}
            FROM {RUNS_TABLE}
            ORDER BY started_at DESC NULLS LAST
            LIMIT :limit
        """),
        {"limit": limit},
    ).mappings().all()

    return [_normalize_run(row) for row in rows]


def _configured_keywords() -> int:
    try:
        return sum(1 for k in list_keywords() if k.get("enabled", True) and k.get("keyword"))
    except Exception:
        logger.exception("Discord: could not count configured keywords")
        return 0


def get_overview() -> dict:
    """Pipeline status for the Overview page.

    Message aggregates (top keywords/servers/channels, ...) belong to the
    Statistics page (discord_statistics_service), like every other platform.
    """
    with engine.connect() as conn:
        runs = _fetch_runs(conn, 1)

    latest_run = runs[0] if runs else None
    status = str((latest_run or {}).get("status") or "").upper()

    executive = {
        "configured_keywords": _configured_keywords(),
        "configured_pipelines": 1,
        "healthy_pipelines": int(bool(latest_run and status in OK_STATUSES)),
        "failed_pipelines": int(bool(latest_run and status in FAILED_STATUSES)),
    }

    return {
        "executive": executive,
        "pipelines": [latest_run] if latest_run else [],
        "latest_pipeline": latest_run,
    }


def get_pipeline_runs() -> list[dict]:
    with engine.connect() as conn:
        return _fetch_runs(conn, 50)


def get_health() -> dict:
    """Diagnostics for operators. Deliberately free of paths, connection
    strings and raw exception text; details go to the server log only."""
    out: dict = {"database": {"connected": False}, "keywords": {}, "logs": {}}

    try:
        with engine.connect() as conn:
            out["database"]["connected"] = True
            for table in (POSTS_TABLE, RUNS_TABLE):
                if _table_exists(conn, table):
                    out["database"][table] = int(
                        conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar() or 0
                    )
                else:
                    out["database"][table] = "MISSING"
    except Exception:
        logger.exception("Discord health: database check failed")

    try:
        out["keywords"]["count"] = len(list_keywords())
    except Exception:
        logger.exception("Discord health: keywords unreadable")
        out["keywords"]["count"] = None

    out["logs"]["file_count"] = len(discord_paths.log_files())
    return out


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("discord", get_overview)
