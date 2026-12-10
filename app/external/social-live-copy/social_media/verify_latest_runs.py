import os
from dotenv import load_dotenv
import psycopg2

load_dotenv()

conn = psycopg2.connect(
    host=os.getenv("TARGETS_DB_HOST"),
    port=os.getenv("TARGETS_DB_PORT", "13366"),
    dbname=os.getenv("TARGETS_DB_NAME", "shaktidb_social"),
    user=os.getenv("TARGETS_DB_USER", "social-media"),
    password=os.getenv("TARGETS_DB_PASSWORD"),
    connect_timeout=10,
)
try:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT run_id, platform, scraper_name, status,
                   started_at, finished_at, error_summary
            FROM scraper_runs
            WHERE platform = 'selftest'
            ORDER BY started_at DESC
            LIMIT 5
        """)
        for row in cur.fetchall():
            print(row)
finally:
    conn.close()
