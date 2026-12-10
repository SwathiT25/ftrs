"""Overview + pipeline-run data for Element, read from the collector's SQLite DB."""
from datetime import datetime

from socialmon_backend.services.element_config_service import load_rooms
from socialmon_backend.services.element_paths import SCRAPER_PIPELINE, SCRAPER_SCRIPTS, describe
from socialmon_backend.services.element_sqlite import query, scalar

DEFAULT_PIPELINE = SCRAPER_PIPELINE

SCRIPT_LABELS = {
    "main_collect": "Element Room Scraper",
    "collect.py": "Element Room Scraper",
    "collect": "Element Room Scraper",
    "download_media": "Media Download",
    "collect_permalinks": "Permalink Collection",
    "clean_data": "Data Cleanup",
    "build_viewer": "Viewer Build",
}

# pipeline_runs.status -> the status names the frontend understands.
# 'stopped' = stopped by the user, saved data intact -> shown as PARTIAL.
STATUS_MAP = {
    "success": "SUCCESS",
    "failed": "FAILED",
    "running": "RUNNING",
    "stopped": "PARTIAL",
}


def _sync():
    """Throttled rooms.json -> SQLite and runs -> Postgres sync. Never raises."""
    try:
        from socialmon_backend.services.element_sync_service import sync_all
        sync_all()
    except Exception as exc:
        print(f"[Element] sync skipped: {exc}")


def _normalize_run(row: dict) -> dict:
    """Map a pipeline_runs row to the field names the frontend expects."""
    script = row.get("script") or ""
    added = row.get("rows_added") or 0
    enriched = row.get("rows_enriched") or 0
    status_raw = str(row.get("status") or "").lower()
    status = STATUS_MAP.get(status_raw, status_raw.upper())
    error_text = row.get("error_text")

    # A run that finished but listed failed rooms is a partial success.
    if status == "SUCCESS" and error_text:
        status = "PARTIAL"

    duration = None
    if row.get("started_at") and row.get("finished_at"):
        try:
            duration = (
                datetime.fromisoformat(row["finished_at"])
                - datetime.fromisoformat(row["started_at"])
            ).total_seconds()
        except ValueError:
            pass

    errors = row.get("error_count") or (1 if status == "FAILED" else 0)
    if status == "FAILED":
        message = error_text or "Run failed"
    elif status == "PARTIAL" and error_text:
        message = f"{added} new messages saved. Issues: {error_text}"
    else:
        message = f"{added} new messages saved, {enriched} older records completed"

    return {
        "run_id": str(row["run_id"]),
        "platform": "element",
        "scraper_name": script,
        "pipeline_name": SCRIPT_LABELS.get(script, script or DEFAULT_PIPELINE),
        "target_type": "room",
        "status": status,
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "duration_seconds": duration,
        "items_loaded": added + enriched,
        "items_processed": added + enriched,
        "rows_collected": added + enriched,
        "rows_inserted": added,
        "duplicates_skipped": 0,
        "warnings": row.get("warning_count") or 0,
        "errors": errors,
        "error_summary": error_text,
        "status_message": message,
    }


def _fetch_runs(limit: int, scripts=None) -> list[dict]:
    from socialmon_backend.services import element_db
    central = element_db.central_runs(limit)
    if central:                      # central run log (works without the collector's SQLite)
        return central
    where, params = "", []
    if scripts:
        where = f"WHERE p.script IN ({','.join('?' * len(scripts))})"
        params = list(scripts)
    rows = query(
        f"""
        SELECT p.*,
               (SELECT COUNT(*) FROM pipeline_events e
                 WHERE e.run_id = p.run_id AND e.level = 'WARNING') AS warning_count,
               (SELECT COUNT(*) FROM pipeline_events e
                 WHERE e.run_id = p.run_id AND e.level IN ('ERROR', 'CRITICAL')) AS error_count
        FROM pipeline_runs p
        {where}
        ORDER BY p.run_id DESC
        LIMIT ?
        """,
        tuple(params) + (int(limit),),
    )
    return [_normalize_run(r) for r in rows]


# ============================================================
# OVERVIEW
# ============================================================

def get_overview():
    _sync()

    from socialmon_backend.services import element_db
    pg = element_db.overview_parts()
    totals = pg["totals"] if pg else (query(
        """
        SELECT COUNT(*)                                  AS total_messages,
               COUNT(DISTINCT dedupe_key)                AS unique_messages,
               COUNT(DISTINCT room_pk)                   AS total_rooms,
               COUNT(DISTINCT user_pk)                   AS total_senders,
               SUM(CASE WHEN message_type IN ('image','video','audio','document')
                        THEN 1 ELSE 0 END)               AS total_media,
               MAX(created_at)                           AS last_collection
        FROM messages
        """
    ) or [{}])[0]

    # health badge = latest run of the scraper itself (not media download etc.)
    runs = _fetch_runs(1, SCRAPER_SCRIPTS) or _fetch_runs(1)
    latest_run = runs[0] if runs else None
    status = latest_run["status"] if latest_run else ""

    executive = {
        "total_messages": totals.get("total_messages") or 0,
        "unique_messages": totals.get("unique_messages") or 0,
        "total_rooms": totals.get("total_rooms") or 0,
        "total_senders": totals.get("total_senders") or 0,
        "total_media": totals.get("total_media") or 0,
        "last_collection": totals.get("last_collection"),
        "configured_rooms": len([r for r in load_rooms() if r.get("enabled", True)]),
        "configured_pipelines": 1,
        "healthy_pipelines": 1 if status in ("SUCCESS", "PARTIAL") else 0,
        "failed_pipelines": 1 if status == "FAILED" else 0,
    }

    recent_messages = pg["recent"] if pg else query(
        """
        SELECT m.id, r.room_name, u.username, m.message_content, m.message_type,
               m.timestamp, m.element_web_link
        FROM messages m
        LEFT JOIN rooms r ON r.room_pk = m.room_pk
        LEFT JOIN users u ON u.user_pk = m.user_pk
        ORDER BY m.created_at DESC, m.id DESC
        LIMIT 10
        """
    )
    top_rooms = pg["top_rooms"] if pg else query(
        """
        SELECT r.room_name AS room, COUNT(*) AS messages
        FROM messages m JOIN rooms r ON r.room_pk = m.room_pk
        GROUP BY r.room_pk
        ORDER BY messages DESC
        LIMIT 10
        """
    )
    top_senders = pg["top_senders"] if pg else query(
        """
        SELECT u.username AS sender, COUNT(*) AS messages
        FROM messages m JOIN users u ON u.user_pk = m.user_pk
        WHERE TRIM(u.username) <> ''
        GROUP BY u.user_pk
        ORDER BY messages DESC
        LIMIT 10
        """
    )

    return {
        "executive": executive,
        "pipelines": [latest_run] if latest_run else [],
        "latest_pipeline": latest_run,
        "top_rooms": top_rooms,
        "top_senders": top_senders,
        "recent_messages": recent_messages,
        # backward-compatible flat fields
        "total_messages": executive["total_messages"],
        "unique_messages": executive["unique_messages"],
        "total_rooms": executive["total_rooms"],
        "total_senders": executive["total_senders"],
        "last_collection": executive["last_collection"],
    }


# ============================================================
# PIPELINE RUNS
# ============================================================

def get_pipeline_runs():
    _sync()
    try:
        return _fetch_runs(50)
    except Exception as exc:
        print(f"[Element] Could not load pipeline runs: {exc}")
        return []


# ============================================================
# DEBUG (open /api/platforms/element/debug to see what the backend really sees)
# ============================================================

def get_debug():
    from socialmon_backend.services.element_log_service import _all_events

    info = describe()
    info["tables"] = {
        t: scalar(f"SELECT COUNT(*) FROM {t}", default=None)
        for t in ("messages", "rooms", "users", "media", "links",
                  "pipeline_runs", "pipeline_events")
    }
    info["rooms_json_rooms"] = len(load_rooms())
    info["log_events_visible"] = len(_all_events())
    return info


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("element", get_overview)
