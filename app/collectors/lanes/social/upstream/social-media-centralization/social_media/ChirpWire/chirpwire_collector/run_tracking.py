from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .hashtag_db import get_connection

logger = logging.getLogger("chirpwire.run_tracking")

PIPELINE_NAME = "chirpwire"
ITEM_TYPE = "posts"
PIPELINE_RUNS_JSONL = "pipeline_runs.jsonl"


def pipeline_runs_file() -> Path:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    return config.OUTPUT_DIR / PIPELINE_RUNS_JSONL


def build_summary(
    run_id: str,
    started_at: datetime,
    finished_at: datetime,
    items_loaded: int,
    results: list[dict],
    warning_messages: list[dict],
    error_messages: list[dict],
) -> dict:
    """Build one chirpwire_pipeline_runs row from a completed run's
    per-hashtag results (as returned by collector.run_all) plus whatever the
    RunSummaryHandler collected.

    status: 'failed' if nothing could even be loaded, or every single loaded
    hashtag ended in error; 'partial_success' if some but not all errored;
    'success' otherwise. Matches the pattern observed in the real
    twitter_pipeline_runs data (errors=0 -> success, errors>0 -> partial).
    """
    hashtag_errors = sum(1 for r in results if r["error"])

    if items_loaded == 0 or (results and hashtag_errors == len(results)):
        status = "failed"
    elif hashtag_errors > 0:
        status = "partial_success"
    else:
        status = "success"

    return {
        "run_id": run_id,
        "pipeline_name": PIPELINE_NAME,
        "item_type": ITEM_TYPE,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": round((finished_at - started_at).total_seconds(), 2),
        "status": status,
        "items_loaded": items_loaded,
        "items_processed": len(results),
        "rows_collected": sum(r["fetched"] for r in results),
        "rows_inserted": sum(r["written"] for r in results),
        "duplicates_skipped": sum(r["duplicates"] for r in results),
        "warnings": len(warning_messages),
        "errors": len(error_messages),
        "error_messages": error_messages,
        "warning_messages": warning_messages,
    }


def write_summary_to_db(summary: dict) -> None:
    """Best-effort INSERT into chirpwire_pipeline_runs. Failure here (e.g.
    DB unreachable) is logged, not raised - a run's actual collection results
    already landed in output/output.jsonl regardless of whether we can also
    record the summary row.
    """
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO chirpwire_pipeline_runs
                        (run_id, pipeline_name, item_type, started_at, finished_at,
                         duration_seconds, status, items_loaded, items_processed,
                         rows_collected, rows_inserted, duplicates_skipped,
                         warnings, errors, error_messages, warning_messages)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        summary["run_id"],
                        summary["pipeline_name"],
                        summary["item_type"],
                        summary["started_at"],
                        summary["finished_at"],
                        summary["duration_seconds"],
                        summary["status"],
                        summary["items_loaded"],
                        summary["items_processed"],
                        summary["rows_collected"],
                        summary["rows_inserted"],
                        summary["duplicates_skipped"],
                        summary["warnings"],
                        summary["errors"],
                        json.dumps(summary["error_messages"]),
                        json.dumps(summary["warning_messages"]),
                    ),
                )
            conn.commit()
    except Exception as exc:
        logger.error("Failed to write run summary to chirpwire_pipeline_runs: %s", exc)


def write_summary_to_jsonl(summary: dict) -> None:
    """Best-effort append to output/pipeline_runs.jsonl (or
    output/_dry_run/pipeline_runs.jsonl during --dry-run, since
    pipeline_runs_file() follows config.OUTPUT_DIR same as storage.py).
    """
    try:
        record = dict(summary)
        record["started_at"] = summary["started_at"].astimezone(timezone.utc).isoformat()
        record["finished_at"] = summary["finished_at"].astimezone(timezone.utc).isoformat()
        with open(pipeline_runs_file(), "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        logger.error("Failed to append run summary to %s: %s", PIPELINE_RUNS_JSONL, exc)
