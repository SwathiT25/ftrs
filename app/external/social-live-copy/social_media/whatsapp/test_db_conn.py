import os
import sys
from dotenv import load_dotenv
import traceback

try:
    import psycopg2
except Exception:
    print("psycopg2 not installed. Install with: pip install psycopg2-binary")
    sys.exit(1)

# Load the same .env the scraper uses (two levels up)
ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '.env')
load_dotenv(ENV_PATH)

DB_CONFIG = {
    'host': os.getenv('DB_HOST'),
    'port': os.getenv('DB_PORT'),
    'dbname': os.getenv('DB_NAME'),
    'user': os.getenv('DB_USER'),
    'password': os.getenv('DB_PASSWORD'),
}

print('Using .env:', ENV_PATH)
print('DB_CONFIG:', {k: (v if v else None) for k, v in DB_CONFIG.items()})

if not all(DB_CONFIG.values()):
    print('\nOne or more DB config values are missing. Check the .env file and ensure DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD are set.')
    sys.exit(2)

try:
    conn = psycopg2.connect(**DB_CONFIG, connect_timeout=5)
    print('\nConnected to Postgres successfully')

    cur = conn.cursor()
    # Check database existence (from server perspective)
    cur.execute("SELECT current_database();")
    print('Current database:', cur.fetchone()[0])

    # Check for whatsapp_pipeline_runs in any schema
    cur.execute(
        """
        SELECT table_schema, table_name
        FROM information_schema.tables
        WHERE table_name = 'whatsapp_pipeline_runs'
        ORDER BY table_schema
        """
    )
    rows = cur.fetchall()
    if rows:
        print('\nFound whatsapp_pipeline_runs in the following schema(s):')
        for schema, name in rows:
            print(f" - {schema}.{name}")
    else:
        print('\nwhatsapp_pipeline_runs not found in this database')

    # Quick regclass test for public schema
    cur.execute("SELECT to_regclass('public.whatsapp_pipeline_runs')")
    reg = cur.fetchone()[0]
    print('\npublic.whatsapp_pipeline_runs to_regclass ->', reg)

    cur.close()
    conn.close()

except Exception as e:
    print('\nConnection or query failed:')
    traceback.print_exc()
    sys.exit(3)
