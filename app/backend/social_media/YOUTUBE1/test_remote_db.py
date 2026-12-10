import os

import psycopg2
from psycopg2.extras import RealDictCursor

# Ad-hoc dev script -- credentials come from the environment only, never
# hardcoded in source.
DB_HOST = os.environ.get("YOUTUBE_DB_HOST", "10.10.116.170")
DB_PORT = int(os.environ.get("YOUTUBE_DB_PORT", "35432"))
DB_NAME = os.environ.get("YOUTUBE_DB_NAME", "fortress_ntxx_db")
DB_USER = os.environ.get("YOUTUBE_DB_USER", "rakshitha")
DB_PASSWORD = os.environ["YOUTUBE_DB_PASSWORD"]
DB_SCHEMA = "social_media"


def main():
    print("=" * 80)
    print("Connecting to Remote PostgreSQL...")
    print("=" * 80)

    conn = psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
    )

    print("✅ Connected successfully.\n")

    cur = conn.cursor(cursor_factory=RealDictCursor)

    # ------------------------------------------------------------------
    # PostgreSQL Version
    # ------------------------------------------------------------------
    cur.execute("SELECT version();")
    print("PostgreSQL Version:")
    print(cur.fetchone()["version"])
    print()

    # ------------------------------------------------------------------
    # Current Database
    # ------------------------------------------------------------------
    cur.execute("SELECT current_database();")
    print("Database:", cur.fetchone()["current_database"])
    print()

    # ------------------------------------------------------------------
    # List Schemas
    # ------------------------------------------------------------------
    print("=" * 80)
    print("Schemas")
    print("=" * 80)

    cur.execute("""
        SELECT schema_name
        FROM information_schema.schemata
        ORDER BY schema_name;
    """)

    for row in cur.fetchall():
        print(row["schema_name"])



    # ------------------------------------------------------------------
    # TEST CREATE / INSERT / SELECT / DROP
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("Testing CREATE TABLE Permissions")
    print("=" * 80)

    TEST_TABLE = "chatgpt_connection_test"

    try:
        # Drop if it somehow already exists
        cur.execute(f"""
            DROP TABLE IF EXISTS "{DB_SCHEMA}"."{TEST_TABLE}";
        """)
        conn.commit()

        # Create table
        cur.execute(f"""
            CREATE TABLE "{DB_SCHEMA}"."{TEST_TABLE}" (
                id SERIAL PRIMARY KEY,
                message TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            );
        """)
        conn.commit()
        print("✅ CREATE TABLE succeeded")

        # Insert a row
        cur.execute(f"""
            INSERT INTO "{DB_SCHEMA}"."{TEST_TABLE}" (message)
            VALUES ('Connection test successful');
        """)
        conn.commit()
        print("✅ INSERT succeeded")

        # Read it back
        cur.execute(f"""
            SELECT *
            FROM "{DB_SCHEMA}"."{TEST_TABLE}";
        """)

        rows = cur.fetchall()

        print("\nInserted rows:")
        for row in rows:
            print(row)

        # Drop table
        cur.execute(f"""
            DROP TABLE "{DB_SCHEMA}"."{TEST_TABLE}";
        """)
        conn.commit()

        print("\n✅ DROP TABLE succeeded")
        print("✅ Cleanup complete")

    except Exception as e:
        conn.rollback()
        print(f"\n❌ Permission test failed:\n{e}")

    # ------------------------------------------------------------------
    # ALL TABLES IN DATABASE
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("All Tables In Database")
    print("=" * 80)

    cur.execute("""
    SELECT
        table_schema,
        table_name
    FROM information_schema.tables
    WHERE table_type='BASE TABLE'
    AND table_schema NOT IN ('pg_catalog', 'information_schema')
    ORDER BY table_schema, table_name;
    """)

    all_tables = cur.fetchall()

    for row in all_tables:
        print(f"{row['table_schema']:<25} {row['table_name']}")

    # ------------------------------------------------------------------
    # Tables
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print(f"Tables in schema '{DB_SCHEMA}'")
    print("=" * 80)

    cur.execute("""
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = %s
        ORDER BY table_name;
    """, (DB_SCHEMA,))

    tables = [r["table_name"] for r in cur.fetchall()]

    if not tables:
        print("❌ No tables found.")
        return

    for table in tables:
        print("-", table)

    # ------------------------------------------------------------------
    # Row counts
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("Row Counts")
    print("=" * 80)

    for table in tables:
        cur.execute(
            f'SELECT COUNT(*) AS count FROM "{DB_SCHEMA}"."{table}";'
        )
        count = cur.fetchone()["count"]
        print(f"{table:<35} {count:,}")


    # ------------------------------------------------------------------
    # Check youtube_video_metadata table
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("Checking youtube_video_metadata")
    print("=" * 80)

    if "youtube_video_metadata" in tables:
        print("✅ Table 'youtube_video_metadata' exists.")

        # Row count
        cur.execute(f'''
            SELECT COUNT(*) AS count
            FROM "{DB_SCHEMA}"."youtube_video_metadata";
        ''')

        count = cur.fetchone()["count"]
        print(f"Rows: {count:,}")

        # Fetch a few sample rows
        cur.execute(f'''
            SELECT *
            FROM "{DB_SCHEMA}"."youtube_video_metadata"
            LIMIT 5;
        ''')

        rows = cur.fetchall()

        print("\nSample rows:\n")

        for i, row in enumerate(rows, start=1):
            print(f"------ ROW {i} ------")
            for k, v in row.items():
                print(f"{k}: {v}")
            print()

    else:
        print("❌ Table 'youtube_video_metadata' does not exist.")

    # ------------------------------------------------------------------
    # Guess main social media table
    # ------------------------------------------------------------------
    possible_tables = [
        "social_media_posts",
        "posts",
        "unified_posts",
        "social_media_data",
        "social_media",
    ]

    target_table = None

    for t in possible_tables:
        if t in tables:
            target_table = t
            break

    if target_table is None:
        target_table = tables[0]

    print("\n" + "=" * 80)
    print(f"Inspecting table: {target_table}")
    print("=" * 80)

    # ------------------------------------------------------------------
    # Columns
    # ------------------------------------------------------------------
    cur.execute("""
        SELECT
            column_name,
            data_type
        FROM information_schema.columns
        WHERE table_schema=%s
        AND table_name=%s
        ORDER BY ordinal_position;
    """, (DB_SCHEMA, target_table))

    columns = cur.fetchall()

    print("\nColumns:\n")

    for c in columns:
        print(f"{c['column_name']:<35} {c['data_type']}")

    # ------------------------------------------------------------------
    # Sample rows
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("Sample Data")
    print("=" * 80)

    cur.execute(
        f'''
        SELECT *
        FROM "{DB_SCHEMA}"."{target_table}"
        LIMIT 3;
        '''
    )

    rows = cur.fetchall()

    for i, row in enumerate(rows, start=1):
        print(f"\n------ ROW {i} ------")
        for k, v in row.items():
            print(f"{k}: {v}")

    cur.close()
    conn.close()

    print("\n")
    print("=" * 80)
    print("Finished Successfully.")
    print("=" * 80)


if __name__ == "__main__":
    main()