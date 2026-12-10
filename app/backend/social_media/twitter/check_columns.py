import os
import psycopg2
# Ad-hoc dev script -- credential comes from the environment only.
conn = psycopg2.connect(os.environ["TWITTER_PIPELINE_DB_URL"])
cur = conn.cursor()
cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name='twitter_pipeline_runs'")
for row in cur.fetchall():
    print(row)
