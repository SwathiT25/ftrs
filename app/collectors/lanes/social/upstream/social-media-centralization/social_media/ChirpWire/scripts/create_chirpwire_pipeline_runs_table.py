"""One-time DDL: create chirpwire_pipeline_runs, a per-run summary table
mirroring twitter_pipeline_runs' schema (minus the Twitter-API-specific
credits_used/credits_balance columns, which don't apply to ChirpWire's free,
unauthenticated collection).

Idempotent - uses CREATE TABLE IF NOT EXISTS, safe to re-run.

Usage:
    python scripts/create_chirpwire_pipeline_runs_table.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chirpwire_collector.hashtag_db import get_connection

DDL = """
CREATE TABLE IF NOT EXISTS chirpwire_pipeline_runs (
    id                 BIGSERIAL PRIMARY KEY,
    run_id             TEXT NOT NULL,
    pipeline_name      TEXT NOT NULL,
    item_type          TEXT,
    started_at         TIMESTAMPTZ NOT NULL,
    finished_at        TIMESTAMPTZ,
    duration_seconds   NUMERIC,
    status             TEXT,
    items_loaded       INTEGER,
    items_processed    INTEGER,
    rows_collected     INTEGER,
    rows_inserted      INTEGER,
    duplicates_skipped INTEGER,
    warnings           INTEGER,
    errors             INTEGER,
    inserted_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    error_messages     JSONB,
    warning_messages   JSONB
);
"""


def main() -> int:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)
        conn.commit()
    print("chirpwire_pipeline_runs table ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
