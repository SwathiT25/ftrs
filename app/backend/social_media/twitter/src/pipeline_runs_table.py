"""
pipeline_runs_table.py
-----------------------
Ensures `twitter_pipeline_runs` exists in the shared Postgres monitoring
database before main.py (or backfill_run.py) inserts a row into it.

This table was previously created nowhere in the codebase: the dashboard
backend (backend/socialmon_backend/services/twitter_service.py,
twitter_statistics_service.py) and this pipeline's own INSERT statements both
assumed it already existed. Column set and types mirror the same
per-platform *_pipeline_runs pattern already used for Telegram (see
social_media/telegram/utils/PipelineRunLogger.py's _CREATE_RUNS_TABLE_SQL) --
this is the table twitter/backfill_run.py and this pipeline's own run-summary
INSERT both write to, and what the dashboard queries read from.
"""

import psycopg2

CREATE_PIPELINE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS twitter_pipeline_runs (
    run_id             UUID PRIMARY KEY,
    pipeline_name      TEXT NOT NULL,
    item_type          TEXT,
    started_at         TIMESTAMPTZ,
    finished_at        TIMESTAMPTZ,
    duration_seconds   INTEGER,
    status             TEXT,
    items_loaded       INTEGER DEFAULT 0,
    items_processed    INTEGER DEFAULT 0,
    rows_collected     INTEGER DEFAULT 0,
    rows_inserted      INTEGER DEFAULT 0,
    duplicates_skipped INTEGER DEFAULT 0,
    warnings           INTEGER DEFAULT 0,
    errors             INTEGER DEFAULT 0,
    created_at         TIMESTAMPTZ DEFAULT now()
);
"""


def ensure_pipeline_runs_table(conn: "psycopg2.extensions.connection") -> None:
    """Idempotent; safe to call before every insert."""
    with conn.cursor() as cur:
        cur.execute(CREATE_PIPELINE_RUNS_SQL)
    conn.commit()
