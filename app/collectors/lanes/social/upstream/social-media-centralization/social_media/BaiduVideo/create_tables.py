"""Create (or migrate) the Baidu Video tables.

    python create_tables.py              # fresh install: sql/baidu_video_tables.sql
    python create_tables.py --migrate    # existing DB:   sql/migrations/*.sql, in order

sql/ is the single source of truth for the schema (review §6).
"""
import sys
from pathlib import Path

import psycopg2
from sqlalchemy.engine import make_url

from utils.db import build_database_url

BASE_DIR = Path(__file__).resolve().parent


def _connect():
    url = make_url(build_database_url())
    kwargs = dict(host=url.host, port=url.port, dbname=url.database,
                  user=url.username, password=url.password, connect_timeout=10)
    kwargs.update({k: v for k, v in url.query.items() if k == "host"})
    return psycopg2.connect(**{k: v for k, v in kwargs.items() if v is not None})


def main(argv):
    if "--migrate" in argv:
        files = sorted((BASE_DIR / "sql" / "migrations").glob("*.sql"))
    else:
        files = [BASE_DIR / "sql" / "baidu_video_tables.sql"]

    conn = _connect()
    try:
        with conn, conn.cursor() as cur:
            for f in files:
                print(f"Applying {f.relative_to(BASE_DIR)} ...")
                cur.execute(f.read_text(encoding="utf-8"))
    finally:
        conn.close()
    print("Done.")


if __name__ == "__main__":
    main(sys.argv[1:])
