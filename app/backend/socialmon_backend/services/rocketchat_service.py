"""Overview + pipeline-run data for Rocket.Chat."""
from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.rocketchat_config_service import load_channels
from socialmon_backend.services.rocketchat_columns import get_message_columns, exprs

MESSAGES_TABLE = "rocketchat_messages"

PLATFORM_VALUES = ('rocket-chat', 'rocket_chat', 'rocketchat', 'rocket.chat')
DEFAULT_PIPELINE = "rocketchat_channel_scraper"

RUN_COLUMNS = [
    "run_id", "platform", "scraper_name", "target_type", "status",
    "started_at", "finished_at", "targets_loaded", "targets_processed",
    "items_processed", "items_saved", "duplicates", "errors",
    "error_summary", "status_message",
]


def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = :t
                )
                """
            ),
            {"t": table_name},
        ).scalar()
    )


def _get_columns(conn, table_name: str) -> set[str]:
    if not _table_exists(conn, table_name):
        return set()
    return set(
        conn.execute(
            text(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = :t
                """
            ),
            {"t": table_name},
        ).scalars().all()
    )


def _normalize_run(row) -> dict:
    """Map a scraper_runs row to the field names the frontend expects."""
    run = dict(row)
    run["pipeline_name"] = run.get("scraper_name") or DEFAULT_PIPELINE
    run["items_loaded"] = run.get("targets_loaded") or 0
    run["items_processed"] = run.get("items_processed") or 0
    run["rows_collected"] = run.get("items_processed") or 0
    run["rows_inserted"] = run.get("items_saved") or 0
    run["duplicates_skipped"] = run.get("duplicates") or 0
    run["warnings"] = 0
    run["errors"] = run.get("errors") or 0
    run["status"] = str(run.get("status") or "").upper()

    if run.get("started_at") and run.get("finished_at"):
        try:
            run["duration_seconds"] = (run["finished_at"] - run["started_at"]).total_seconds()
        except Exception:
            run["duration_seconds"] = None
    else:
        run["duration_seconds"] = None

    if run.get("run_id") is not None:
        run["run_id"] = str(run["run_id"])
    return run


def _fetch_runs(conn, limit: int) -> list[dict]:
    columns = _get_columns(conn, "scraper_runs")
    if "platform" not in columns:
        return []

    selected = [c for c in RUN_COLUMNS if c in columns]
    if not selected:
        return []

    values = ", ".join(f"'{v}'" for v in PLATFORM_VALUES)
    sql = f"""
        SELECT {', '.join(selected)}
        FROM scraper_runs
        WHERE LOWER(platform) IN ({values})
        ORDER BY started_at DESC NULLS LAST
        LIMIT {int(limit)}
    """
    return [_normalize_run(r) for r in conn.execute(text(sql)).mappings().all()]


# ============================================================
# OVERVIEW
# ============================================================

def get_overview():
    executive = {
        "total_messages": 0,
        "unique_messages": 0,
        "total_channels": 0,
        "total_senders": 0,
        "total_attachments": 0,
        "last_collection": None,
        "configured_channels": len([c for c in load_channels() if c.get("enabled", True)]),
        "configured_pipelines": 1,
        "healthy_pipelines": 0,
        "failed_pipelines": 0,
    }
    recent_messages: list[dict] = []
    top_channels: list[dict] = []
    top_senders: list[dict] = []
    latest_run = None

    with engine.connect() as conn:
        if _table_exists(conn, MESSAGES_TABLE):
            x = exprs(get_message_columns(conn))

            row = conn.execute(
                text(
                    f"""
                    SELECT
                        COUNT(*)                                      AS total_messages,
                        COUNT(DISTINCT (channel_id, message_id))      AS unique_messages,
                        COUNT(DISTINCT channel_id)                    AS total_channels,
                        COUNT(DISTINCT {x['sender']})                 AS total_senders,
                        COALESCE(SUM({x['att']}), 0)                  AS total_attachments,
                        MAX({x['collected']})                         AS last_collection
                    FROM {MESSAGES_TABLE}
                    """
                )
            ).mappings().first()
            executive.update(dict(row))

            recent_messages = [
                dict(r)
                for r in conn.execute(
                    text(
                        f"""
                        SELECT message_id, channel_name, {x['sender']} AS sender,
                               {x['text']} AS text, {x['posted']} AS posted_at,
                               {x['url']} AS url
                        FROM {MESSAGES_TABLE}
                        ORDER BY {x['collected']} DESC NULLS LAST, id DESC
                        LIMIT 10
                        """
                    )
                ).mappings().all()
            ]

            top_channels = [
                dict(r)
                for r in conn.execute(
                    text(
                        f"""
                        SELECT channel_name AS channel, COUNT(*) AS messages
                        FROM {MESSAGES_TABLE}
                        WHERE channel_name IS NOT NULL
                        GROUP BY channel_name
                        ORDER BY messages DESC
                        LIMIT 10
                        """
                    )
                ).mappings().all()
            ]

            top_senders = [
                dict(r)
                for r in conn.execute(
                    text(
                        f"""
                        SELECT {x['sender']} AS sender, COUNT(*) AS messages
                        FROM {MESSAGES_TABLE}
                        WHERE {x['sender']} IS NOT NULL AND TRIM({x['sender']}) <> ''
                        GROUP BY {x['sender']}
                        ORDER BY messages DESC
                        LIMIT 10
                        """
                    )
                ).mappings().all()
            ]

        runs = _fetch_runs(conn, 1)
        latest_run = runs[0] if runs else None

    status = str(latest_run.get("status", "")).upper() if latest_run else ""
    executive["healthy_pipelines"] = 1 if status in ("SUCCESS", "PARTIAL", "PARTIAL_SUCCESS") else 0
    executive["failed_pipelines"] = 1 if status in ("FAILED", "ERROR", "FAILURE") else 0

    return {
        "executive": executive,
        "pipelines": [latest_run] if latest_run else [],
        "latest_pipeline": latest_run,
        "top_channels": top_channels,
        "top_senders": top_senders,
        "recent_messages": recent_messages,
        # backward-compatible flat fields
        "total_messages": executive["total_messages"],
        "unique_messages": executive["unique_messages"],
        "total_channels": executive["total_channels"],
        "total_senders": executive["total_senders"],
        "last_collection": executive["last_collection"],
    }


# ============================================================
# PIPELINE RUNS
# ============================================================

def get_pipeline_runs():
    try:
        with engine.connect() as conn:
            return _fetch_runs(conn, 50)
    except Exception as exc:
        print(f"[Rocket.Chat] Could not load pipeline runs: {exc}")
        return []


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("rocket-chat", get_overview)
