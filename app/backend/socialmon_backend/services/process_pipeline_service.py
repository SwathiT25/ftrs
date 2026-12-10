"""
process_pipeline_service.py
---------------------------
Reads aggregated pipeline process execution statistics from the
`pipeline_process_logs` table. This table tracks three sequential
process stages:
  1. Data Scraping
  2. Translation
  3. Embedding (Final Process)

The table is written by the remote pipeline server via log_pipeline_step.py.
The dashboard reads from here to display total execution time and
per-process timing breakdowns on the main Platform Overview dashboard.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional
from socialmon_backend.database import SessionLocal
from socialmon_backend.services.pipeline_filters import STALE_RUNNING_HOURS
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _table_exists(db) -> bool:
    """Returns True if pipeline_process_logs exists in the current DB."""
    try:
        result = db.execute(text("""
            SELECT 1
            FROM information_schema.tables
            WHERE table_name = 'pipeline_process_logs'
        """))
        return result.fetchone() is not None
    except Exception:
        return False


def _effective_status(status, started_at, finished_at) -> str:
    """A RUNNING row with no finish time that started more than
    STALE_RUNNING_HOURS ago is an orphan (the pipeline process died or could
    not write its final status), so report it as TIMEOUT instead of RUNNING.

    The columns here are timestamptz (true instants), so compare with UTC now.
    """
    if (
        str(status or "").upper() == "RUNNING"
        and finished_at is None
        and started_at is not None
    ):
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        if started_at < datetime.now(timezone.utc) - timedelta(hours=STALE_RUNNING_HOURS):
            return "TIMEOUT"
    return status


def _format_duration(seconds: Optional[int]) -> str:
    """Format seconds as HH:MM:SS or MM:SS string."""
    if seconds is None:
        return "-"
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s"


def _pct(part: Optional[int], total: Optional[int]) -> float:
    """Return percentage of part relative to total, or 0.0."""
    if not part or not total or total == 0:
        return 0.0
    return round((part / total) * 100, 1)


# ---------------------------------------------------------------------------
# Public service functions
# ---------------------------------------------------------------------------

_SUMMARY_COLUMNS = """
                run_id,
                platform,
                started_at,
                finished_at,
                total_duration_seconds,
                overall_status,

                scraping_started_at,
                scraping_finished_at,
                scraping_duration_seconds,
                scraping_status,
                scraping_items_collected,

                translation_started_at,
                translation_finished_at,
                translation_duration_seconds,
                translation_status,
                translation_items_processed,

                embedding_started_at,
                embedding_finished_at,
                embedding_duration_seconds,
                embedding_status,
                embedding_vectors_generated
"""


def _row_to_summary(d: dict) -> dict:
    total = d.get("total_duration_seconds")

    return {
        "run_id": d.get("run_id"),
        "platform": d.get("platform", "all"),
        "overall_status": _effective_status(
            d.get("overall_status", "UNKNOWN"), d.get("started_at"), d.get("finished_at")
        ),
        "started_at": d["started_at"].isoformat() if d.get("started_at") else None,
        "finished_at": d["finished_at"].isoformat() if d.get("finished_at") else None,
        "total_duration_seconds": total,
        "total_duration_label": _format_duration(total),

        "scraping": {
            "status": _effective_status(
                d.get("scraping_status", "PENDING"), d.get("scraping_started_at"), d.get("scraping_finished_at")
            ),
            "duration_seconds": d.get("scraping_duration_seconds"),
            "duration_label": _format_duration(d.get("scraping_duration_seconds")),
            "items_collected": d.get("scraping_items_collected", 0),
            "pct_of_total": _pct(d.get("scraping_duration_seconds"), total),
            "started_at": d["scraping_started_at"].isoformat() if d.get("scraping_started_at") else None,
            "finished_at": d["scraping_finished_at"].isoformat() if d.get("scraping_finished_at") else None,
        },

        "translation": {
            "status": _effective_status(
                d.get("translation_status", "PENDING"), d.get("translation_started_at"), d.get("translation_finished_at")
            ),
            "duration_seconds": d.get("translation_duration_seconds"),
            "duration_label": _format_duration(d.get("translation_duration_seconds")),
            "items_processed": d.get("translation_items_processed", 0),
            "pct_of_total": _pct(d.get("translation_duration_seconds"), total),
            "started_at": d["translation_started_at"].isoformat() if d.get("translation_started_at") else None,
            "finished_at": d["translation_finished_at"].isoformat() if d.get("translation_finished_at") else None,
        },

        "embedding": {
            "status": _effective_status(
                d.get("embedding_status", "PENDING"), d.get("embedding_started_at"), d.get("embedding_finished_at")
            ),
            "duration_seconds": d.get("embedding_duration_seconds"),
            "duration_label": _format_duration(d.get("embedding_duration_seconds")),
            "vectors_generated": d.get("embedding_vectors_generated", 0),
            "pct_of_total": _pct(d.get("embedding_duration_seconds"), total),
            "started_at": d["embedding_started_at"].isoformat() if d.get("embedding_started_at") else None,
            "finished_at": d["embedding_finished_at"].isoformat() if d.get("embedding_finished_at") else None,
        },
    }


def get_latest_process_pipeline_summary():
    """
    Returns the most recent pipeline_process_logs row as a structured summary:
      - overall status, total duration, started_at / finished_at
      - per-stage: scraping, translation, embedding — each with
        duration_seconds, duration_label, status, items, and % of total time

    If the newest run is an orphan (RUNNING for more than STALE_RUNNING_HOURS,
    reported as TIMEOUT) the last run that actually finished is returned
    instead, with ``latest_attempt`` describing the timed-out run so the UI can
    say so. With no finished run at all, the timed-out run itself is returned.
    """
    db = SessionLocal()
    try:
        if not _table_exists(db):
            return _empty_summary()

        row = db.execute(text(
            "SELECT " + _SUMMARY_COLUMNS +
            "FROM pipeline_process_logs ORDER BY started_at DESC LIMIT 1"
        )).fetchone()
        if row is None:
            return _empty_summary()

        summary = _row_to_summary(dict(row._mapping))
        if summary["overall_status"] != "TIMEOUT":
            return summary

        finished = db.execute(text(
            "SELECT " + _SUMMARY_COLUMNS +
            "FROM pipeline_process_logs WHERE finished_at IS NOT NULL "
            "ORDER BY started_at DESC LIMIT 1"
        )).fetchone()
        if finished is None:
            return summary

        previous = _row_to_summary(dict(finished._mapping))
        previous["latest_attempt"] = {
            "run_id": summary["run_id"],
            "started_at": summary["started_at"],
            "status": summary["overall_status"],
        }
        return previous

    except ProgrammingError:
        return _empty_summary()
    finally:
        db.close()


def get_process_pipeline_history(limit: int = 10):
    """
    Returns the last `limit` pipeline runs as a list,
    ordered most recent first. Used for historical trend display.
    """
    limit = min(max(limit, 1), 50)
    db = SessionLocal()
    try:
        if not _table_exists(db):
            return []

        result = db.execute(text("""
            SELECT
                run_id,
                platform,
                started_at,
                finished_at,
                total_duration_seconds,
                overall_status,
                scraping_started_at,
                scraping_finished_at,
                scraping_duration_seconds,
                scraping_status,
                scraping_items_collected,
                translation_started_at,
                translation_finished_at,
                translation_duration_seconds,
                translation_status,
                translation_items_processed,
                embedding_started_at,
                embedding_finished_at,
                embedding_duration_seconds,
                embedding_status,
                embedding_vectors_generated
            FROM pipeline_process_logs
            ORDER BY started_at DESC
            LIMIT :limit
        """), {"limit": limit})

        rows = []
        for row in result:
            d = dict(row._mapping)
            rows.append({
                "run_id": d.get("run_id"),
                "platform": d.get("platform", "all"),
                "overall_status": _effective_status(
                    d.get("overall_status", "UNKNOWN"), d.get("started_at"), d.get("finished_at")
                ),
                "started_at": d["started_at"].isoformat() if d.get("started_at") else None,
                "finished_at": d["finished_at"].isoformat() if d.get("finished_at") else None,
                "total_duration_seconds": d.get("total_duration_seconds"),
                "total_duration_label": _format_duration(d.get("total_duration_seconds")),
                "scraping_duration_seconds": d.get("scraping_duration_seconds"),
                "scraping_duration_label": _format_duration(d.get("scraping_duration_seconds")),
                "scraping_status": _effective_status(
                    d.get("scraping_status", "PENDING"), d.get("scraping_started_at"), d.get("scraping_finished_at")
                ),
                "scraping_items_collected": d.get("scraping_items_collected", 0),
                "translation_duration_seconds": d.get("translation_duration_seconds"),
                "translation_duration_label": _format_duration(d.get("translation_duration_seconds")),
                "translation_status": _effective_status(
                    d.get("translation_status", "PENDING"), d.get("translation_started_at"), d.get("translation_finished_at")
                ),
                "translation_items_processed": d.get("translation_items_processed", 0),
                "embedding_duration_seconds": d.get("embedding_duration_seconds"),
                "embedding_duration_label": _format_duration(d.get("embedding_duration_seconds")),
                "embedding_status": _effective_status(
                    d.get("embedding_status", "PENDING"), d.get("embedding_started_at"), d.get("embedding_finished_at")
                ),
                "embedding_vectors_generated": d.get("embedding_vectors_generated", 0),
            })
        return rows

    except ProgrammingError:
        return []
    finally:
        db.close()


def _empty_summary():
    return {
        "run_id": None,
        "platform": "all",
        "overall_status": "NO_DATA",
        "started_at": None,
        "finished_at": None,
        "total_duration_seconds": None,
        "total_duration_label": "-",
        "scraping": {
            "status": "PENDING",
            "duration_seconds": None,
            "duration_label": "-",
            "items_collected": 0,
            "pct_of_total": 0.0,
            "started_at": None,
            "finished_at": None,
        },
        "translation": {
            "status": "PENDING",
            "duration_seconds": None,
            "duration_label": "-",
            "items_processed": 0,
            "pct_of_total": 0.0,
            "started_at": None,
            "finished_at": None,
        },
        "embedding": {
            "status": "PENDING",
            "duration_seconds": None,
            "duration_label": "-",
            "vectors_generated": 0,
            "pct_of_total": 0.0,
            "started_at": None,
            "finished_at": None,
        },
    }
