"""Run-summary output: one record per invocation, in the shared
cross-pipeline schema other platforms on this system (e.g. chirpwire,
twitter) also use, for a dashboard/monitoring tool to read across all of
them. Written to two places — a local JSONL file and a shared DB table —
from the same field values. Separate from logs/scraper.log, which is this
project's own detailed, human-debugging-oriented log.
"""

import json
import logging
import os
from pathlib import Path

import psycopg2
import psycopg2.extras

logger = logging.getLogger(__name__)


def write_run_summary(path, **fields):
    """Appends one JSON object to the local JSONL file. datetime values in
    fields are rendered as ISO 8601 strings (matching the shared schema's
    convention), so callers can pass the same raw datetime objects they
    also pass to write_run_summary_to_db().
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(fields, ensure_ascii=False, default=lambda o: o.isoformat()))
        f.write("\n")


def write_run_summary_to_db(**fields):
    """Inserts one row into the shared weibo_pipeline_runs table.

    Best-effort: any failure (missing DB config, connection down, bad
    query) is logged and swallowed, never raised — this is a diagnostic/
    monitoring write into a table shared with other platforms, and must
    never be able to break the actual scraping run, the same reasoning
    get_account_limits() and get_todays_actor_spend() already follow.
    """
    try:
        conn = psycopg2.connect(
            dbname=os.environ["DB_NAME"],
            user=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"],
            host=os.environ["DB_HOST"],
            port=os.environ["DB_PORT"],
        )
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO weibo_pipeline_runs
                        (run_id, pipeline_name, item_type, started_at, finished_at,
                         duration_seconds, status, items_loaded, items_processed,
                         rows_collected, rows_inserted, duplicates_skipped,
                         warnings, errors, error_messages, warning_messages)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        fields["run_id"],
                        fields["pipeline_name"],
                        fields["item_type"],
                        fields["started_at"],
                        fields["finished_at"],
                        fields["duration_seconds"],
                        fields["status"],
                        fields["items_loaded"],
                        fields["items_processed"],
                        fields["rows_collected"],
                        fields["rows_inserted"],
                        fields["duplicates_skipped"],
                        fields["warnings"],
                        fields["errors"],
                        psycopg2.extras.Json(fields["error_messages"]),
                        psycopg2.extras.Json(fields["warning_messages"]),
                    ),
                )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning("Could not write run summary to the database: %s", e)
