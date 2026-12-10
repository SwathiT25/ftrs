import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from pipeline_runs_table import ensure_pipeline_runs_table  # noqa: E402

# Ad-hoc dev/backfill script -- credential comes from the environment only.
conn = psycopg2.connect(os.environ["TWITTER_PIPELINE_DB_URL"])
ensure_pipeline_runs_table(conn)
cur = conn.cursor()

cur.execute("""
    INSERT INTO twitter_pipeline_runs
        (run_id, pipeline_name, item_type, started_at, finished_at,
         duration_seconds, status, items_loaded, items_processed,
         rows_collected, rows_inserted, duplicates_skipped, warnings, errors)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
""", (
    str(uuid.uuid4()), "twitter", "posts",
    datetime.now(timezone.utc), datetime.now(timezone.utc),
    60, "SUCCESS", 716, 716, 716, 716, 0, 0, 0
))

conn.commit()
print("Inserted 1 pipeline run row.")
