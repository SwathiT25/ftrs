from sqlalchemy import create_engine, text
from pathlib import Path

engine = create_engine(
    "postgresql+psycopg2://social-media:<redacted>@10.10.180.241:13366/shaktidb_social"
)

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