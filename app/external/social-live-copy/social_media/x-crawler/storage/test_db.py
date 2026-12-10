"""Quick check: can we connect to PostgreSQL, create a table, write and read a row?"""
import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()

TEST_TABLE = "crawler_connection_test"

try:
    conn = psycopg2.connect(
        host=os.environ["PG_HOST"],
        port=os.getenv("PG_PORT", "13366"),
        dbname=os.environ["PG_DBNAME"],
        user=os.environ["PG_USER"],
        password=os.environ["PG_PASSWORD"],
        connect_timeout=10,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
    )
    print("1. Connected OK")

    with conn.cursor() as cur:
        cur.execute("SELECT version(), current_user, current_database()")
        version, user, db = cur.fetchone()
        print(f"   server : {version}")
        print(f"   user   : {user}  |  database: {db}")

        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS {TEST_TABLE} (
                id         SERIAL PRIMARY KEY,
                note       TEXT,
                created_at TIMESTAMPTZ DEFAULT now()
            )
        """)
        print(f"2. Table '{TEST_TABLE}' created (or already exists)")

        cur.execute(f"INSERT INTO {TEST_TABLE} (note) VALUES (%s) RETURNING id",
                    ("hello from x-crawler",))
        new_id = cur.fetchone()[0]
        print(f"3. Inserted row id={new_id}")

        cur.execute(f"SELECT id, note, created_at FROM {TEST_TABLE} ORDER BY id DESC LIMIT 5")
        for r in cur.fetchall():
            print("4. Read back:", r)

    conn.commit()
    print("5. Commit OK -> database connection and write access are working")

    # Uncomment to remove the test table afterwards:
    # with conn.cursor() as cur:
    #     cur.execute(f"DROP TABLE {TEST_TABLE}")
    # conn.commit()
    # print("Test table dropped")

    conn.close()

except KeyError as e:
    print(f"Missing environment variable in .env: {e}")
except psycopg2.OperationalError as e:
    print("CONNECTION FAILED:", str(e).strip())
except psycopg2.Error as e:
    print("DB ERROR (connected, but the query failed):", str(e).strip())