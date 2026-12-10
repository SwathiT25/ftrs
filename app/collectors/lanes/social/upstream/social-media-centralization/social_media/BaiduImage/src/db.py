"""Shared Postgres engine + image dedup/insert helpers (shaktidb_social)."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from psycopg2.extras import execute_values
from sqlalchemy import create_engine, text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("DB_PORT")
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

DATABASE_URL = (
    f"postgresql+psycopg2://{quote_plus(DB_USER or '')}:{quote_plus(DB_PASSWORD or '')}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

ENGINE = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    connect_args={"connect_timeout": 10, "client_encoding": "utf8"},
)

DEDUP_WINDOW_HOURS = int(os.getenv("DEDUP_WINDOW_HOURS", "24"))


def utcnow():
    """Naive UTC, same convention as MastodonPipelineRunLogger."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hashes_seen_recently(hashes, window_hours=DEDUP_WINDOW_HOURS):
    """Return the subset of `hashes` already stored within the dedup window."""
    if not hashes:
        return set()
    cutoff = utcnow() - timedelta(hours=window_hours)
    sql = text(
        "SELECT DISTINCT image_hash FROM baidu_images "
        "WHERE image_hash = ANY(:hashes) AND collected_time >= :cutoff"
    )
    with ENGINE.begin() as conn:
        rows = conn.execute(sql, {"hashes": list(hashes), "cutoff": cutoff}).fetchall()
    return {r[0].strip() for r in rows}


COLUMNS = (
    "run_id", "image_hash", "image_url", "thumb_url", "middle_url", "hover_url",
    "source_page_url", "source_page_title", "source_site", "image_type", "width", "height",
    "keyword_original", "keyword_chinese", "category", "posted_time", "local_path",
    "collected_time", "raw_data",
)

INSERT_VALUES_SQL = (
    f"INSERT INTO baidu_images ({', '.join(COLUMNS)}) VALUES %s "
    "ON CONFLICT DO NOTHING"
)
# last column (raw_data) is cast to JSONB, same as the old CAST(:raw_data AS JSONB)
ROW_TEMPLATE = "(" + ", ".join(["%s"] * (len(COLUMNS) - 1) + ["%s::jsonb"]) + ")"


def insert_images(rows, page_size=1000):
    """Fast bulk insert (paged multi-row INSERT). Each row is a dict (see baidu_client.build_record)."""
    if not rows:
        return 0
    params = []
    for r in rows:
        vals = [r.get(c) for c in COLUMNS[:-1]]
        vals.append(json.dumps(r.get("raw_data") or {}, ensure_ascii=False))
        params.append(tuple(vals))
    with ENGINE.begin() as conn:                 # one transaction, commits on success
        cur = conn.connection.cursor()           # raw psycopg2 cursor
        try:
            execute_values(cur, INSERT_VALUES_SQL, params,
                           template=ROW_TEMPLATE, page_size=page_size)
        finally:
            cur.close()
    return len(params)