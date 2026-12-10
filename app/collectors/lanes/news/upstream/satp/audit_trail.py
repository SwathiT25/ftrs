"""
audit_trail.py
===============
Shared helper for recording pipeline run history + logs into Postgres,
so the monitoring UI (Overview / Pipelines / Logs / Statistics pages)
has real data to display.

Usage in any scraper (SATP, GDELT, Website Scraper):

    from audit_trail import start_run, finish_run, log_event

    run_id = start_run("SATP", "incidents")
    try:
        log_event(run_id, "SATP", "incidents", "INFO", "Starting incidents scrape")
        rows = scrape_incidents(...)
        ...
        finish_run(run_id, "SUCCESS", rows_collected=len(rows))
    except Exception as e:
        log_event(run_id, "SATP", "incidents", "ERROR", str(e))
        finish_run(run_id, "FAILED", error_message=str(e))
        raise

This module opens its own short-lived DB connections (does not depend on
any particular scraper's connection-pooling setup) so it can be dropped
into GDELT / SATP / Website Scraper scripts unchanged.
"""

import os
import logging
import psycopg2

DB_DSN = os.environ.get("AUDIT_DB_DSN") or os.environ.get("SATP_DB_DSN") or \
    "postgresql://localhost:5432/satp_db"

log = logging.getLogger("audit_trail")


def _get_conn():
    return psycopg2.connect(DB_DSN)


def start_run(pipeline_source: str, pipeline_name: str) -> int:
    """
    Call this the moment a pipeline job begins.
    Returns run_id — keep it, you'll pass it to log_event() and finish_run().
    """
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO pipeline_runs (pipeline_source, pipeline_name, status)
                    VALUES (%s, %s, 'RUNNING')
                    RETURNING run_id
                    """,
                    (pipeline_source, pipeline_name),
                )
                run_id = cur.fetchone()[0]
                conn.commit()
                return run_id
    except Exception:
        log.exception("audit_trail.start_run failed (continuing without tracking)")
        return -1


def finish_run(run_id: int, status: str, rows_collected: int = 0, error_message: str = None):
    """
    Call this when a pipeline job ends, success or failure.
    status: 'SUCCESS' | 'FAILED' | 'PARTIAL'
    """
    if run_id == -1:
        return
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE pipeline_runs
                    SET status = %s,
                        finished_at = NOW(),
                        rows_collected = %s,
                        error_message = %s
                    WHERE run_id = %s
                    """,
                    (status, rows_collected, error_message, run_id),
                )
                conn.commit()
    except Exception:
        log.exception("audit_trail.finish_run failed")


def log_event(run_id: int, pipeline_source: str, pipeline_name: str,
              level: str, message: str):
    """
    Call this as often as you like during a run to record a log line.
    level: 'INFO' | 'WARNING' | 'ERROR'
    """
    try:
        with _get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO pipeline_logs
                        (run_id, pipeline_source, pipeline_name, level, message)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        None if run_id == -1 else run_id,
                        pipeline_source, pipeline_name, level, message,
                    ),
                )
                conn.commit()
    except Exception:
        log.exception("audit_trail.log_event failed")