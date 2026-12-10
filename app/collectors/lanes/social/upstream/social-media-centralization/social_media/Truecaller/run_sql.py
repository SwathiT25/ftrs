import os
import sys
import psycopg2
from dotenv import load_dotenv

load_dotenv("../.env")
load_dotenv(".env")

def g(k):
    return os.getenv("TARGETS_" + k) or os.getenv(k)

sql_file = sys.argv[1]

conn = psycopg2.connect(
    host=g("DB_HOST"), port=g("DB_PORT"), dbname=g("DB_NAME"),
    user=g("DB_USER"), password=g("DB_PASSWORD"),
)
print("Connected to database:", g("DB_NAME"))

cur = conn.cursor()
cur.execute(open(sql_file, encoding="utf-8").read())
conn.commit()

cur.execute("SELECT e164, caller_name, location, carrier FROM truecaller_numbers")
print("Numbers:", cur.fetchall())
cur.execute("SELECT status, items_saved, started_at FROM scraper_runs WHERE platform='truecaller'")
print("Runs:", cur.fetchall())
conn.close()