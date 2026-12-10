import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()

conn = psycopg2.connect(
    host=os.environ["PG_HOST"],
    port=os.getenv("PG_PORT", "13366"),
    dbname=os.environ["PG_DBNAME"],
    user=os.environ["PG_USER"],
    password=os.environ["PG_PASSWORD"],
    connect_timeout=10,
)

with conn.cursor() as cur:
    cur.execute("""
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_name IN ('x_crawler_posts', 'x_crawler_profiles')
        ORDER BY table_name, ordinal_position
    """)
    current = None
    for table, col, dtype in cur.fetchall():
        if table != current:
            print(f"\n=== {table} ===")
            current = table
        print(f"  {col:<28} {dtype}")

    # also show any CHECK constraints (e.g. allowed values for status)
    cur.execute("""
        SELECT conrelid::regclass, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE contype = 'c'
          AND conrelid::regclass::text IN ('x_crawler_posts', 'x_crawler_profiles')
    """)
    print("\n=== CHECK constraints ===")
    rows = cur.fetchall()
    for t, d in rows:
        print(f"  {t}: {d}")
    if not rows:
        print("  (none)")

conn.close()