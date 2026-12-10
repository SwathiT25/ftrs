"""
run_satp_tracked.py
====================
Runs the SATP pipeline exactly as live_extraction.py already does,
but wraps each job with audit-trail tracking (pipeline_runs / pipeline_logs)
from the OUTSIDE. satp_live.py and live_extraction.py are NOT modified.

How this works:
  - live_extraction.py does `from satp_live import live_terrorism_updates, ...`
    which binds those function names inside live_extraction's own namespace.
  - Here, we import the live_extraction MODULE (not its functions), then
    replace those names on the module object with tracked versions, then
    call live_extraction.run_scheduler() as normal.
  - Nothing in the original files changes. You keep running
    satp_live.py / live_extraction.py exactly as before; you just run this
    file instead of `python live_extraction.py`.

Usage:
  Put this file in the same folder as satp_live.py and live_extraction.py.
  Then run:
      python run_satp_tracked.py
  instead of:
      python live_extraction.py
"""

import functools
import logging
import os

import psycopg2

import live_extraction  # the original, untouched file
from audit_trail import start_run, finish_run, log_event

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("run_satp_tracked")

PIPELINE_SOURCE = "SATP"

DB_DSN = os.environ.get("AUDIT_DB_DSN") or os.environ.get("SATP_DB_DSN") or \
    "postgresql://localhost:5432/satp_db"


def _count_rows(table_name):
    """Count rows in a table right now. Used to measure 'rows added' by diff."""
    try:
        with psycopg2.connect(DB_DSN) as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM {table_name}")
                return cur.fetchone()[0]
    except Exception:
        logger.exception("Could not count rows in %s (continuing, rows_collected will be 0)", table_name)
        return None


def tracked(pipeline_name, func, table_name=None):
    """
    Wrap any function with start_run / log_event / finish_run bookkeeping.
    If table_name is given, counts rows in that table before and after the
    call and records the difference as rows_collected — this works without
    needing func() to return anything, since the original scraper functions
    don't return a count.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        run_id = start_run(PIPELINE_SOURCE, pipeline_name)
        log_event(run_id, PIPELINE_SOURCE, pipeline_name, "INFO", f"Starting {pipeline_name}")

        before_count = _count_rows(table_name) if table_name else None

        try:
            result = func(*args, **kwargs)

            rows_collected = 0
            if table_name and before_count is not None:
                after_count = _count_rows(table_name)
                if after_count is not None:
                    rows_collected = max(0, after_count - before_count)

            log_event(
                run_id, PIPELINE_SOURCE, pipeline_name, "INFO",
                f"Finished {pipeline_name} — {rows_collected} new row(s) in {table_name}"
            )
            finish_run(run_id, "SUCCESS", rows_collected=rows_collected)
            return result
        except Exception as e:
            log_event(run_id, PIPELINE_SOURCE, pipeline_name, "ERROR", str(e))
            finish_run(run_id, "FAILED", error_message=str(e))
            raise
    return wrapper


# Names as they exist inside live_extraction.py's own namespace, the
# pipeline_name we want each one to show up as in the UI, and the table
# each one writes into (used to measure rows_collected by counting
# before/after — no changes needed inside satp_live.py itself).
JOBS_TO_TRACK = {
    "live_terrorism_updates": ("terrorism_updates", "satp_terrorism_updates"),
    "live_incidents":         ("incidents",         "satp_incidents"),
    "live_second_sight":      ("second_sight",       "satp_second_sight_articles"),
    "live_assessments":       ("assessments",        "satp_assessment"),
    "live_documents":         ("documents",          "satp_documents"),
}

for attr_name, (pipeline_name, table_name) in JOBS_TO_TRACK.items():
    original_func = getattr(live_extraction, attr_name)
    setattr(live_extraction, attr_name, tracked(pipeline_name, original_func, table_name))

logger.info(
    "Audit-trail tracking attached to: %s",
    ", ".join(name for name, _table in JOBS_TO_TRACK.values()),
)


if __name__ == "__main__":
    # Same startup sequence as live_extraction.py's own __main__ block,
    # just calling it via the module so our wrapped versions are used.
    live_extraction.create_tables()
    live_extraction.bootstrap_pipeline()
    live_extraction.run_scheduler()