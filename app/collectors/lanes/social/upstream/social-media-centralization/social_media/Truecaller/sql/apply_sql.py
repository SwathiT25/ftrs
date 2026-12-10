from sqlalchemy import create_engine, text
from pathlib import Path

import os
from sqlalchemy.engine import URL

# No committed credentials or production defaults: TARGETS_DB_* (see ../.env.example) must be set.
engine = create_engine(URL.create(
    "postgresql+psycopg2",
    username=os.environ["TARGETS_DB_USER"],
    password=os.environ["TARGETS_DB_PASSWORD"],
    host=os.environ["TARGETS_DB_HOST"],
    port=int(os.environ.get("TARGETS_DB_PORT", "5432")),
    database=os.environ["TARGETS_DB_NAME"],
))

RUNS = """
CREATE TABLE IF NOT EXISTS scraper_runs (
    run_id            UUID PRIMARY KEY,
    platform          TEXT,
    scraper_name      TEXT,
    target_type       TEXT,
    started_at        TIMESTAMPTZ,
    finished_at       TIMESTAMPTZ,
    status            TEXT,
    targets_loaded    INTEGER DEFAULT 0,
    targets_processed INTEGER DEFAULT 0,
    items_processed   INTEGER DEFAULT 0,
    items_saved       INTEGER DEFAULT 0,
    duplicates        INTEGER DEFAULT 0,
    errors            INTEGER DEFAULT 0,
    error_summary     JSONB,
    status_message    TEXT
)
"""

sql_file = Path(__file__).with_name("create_truecaller_tables.sql").read_text(encoding="utf-8")

with engine.begin() as conn:
    conn.execute(text(RUNS))
    for stmt in sql_file.split(";"):
        # drop "--" comment lines, then run whatever is left
        stmt = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip()
        if stmt:
            conn.execute(text(stmt))
    print([r[0] for r in conn.execute(text(
        "select table_name from information_schema.tables "
        "where table_name in ('scraper_runs','truecaller_numbers')"))])