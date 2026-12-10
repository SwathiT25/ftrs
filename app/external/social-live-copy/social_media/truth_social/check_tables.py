import psycopg2
conn = psycopg2.connect(host="10.10.116.215", port=13366, dbname="shaktidb_social", user="social-media", password="social-media")
cur = conn.cursor()
cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_name LIKE 'truthsocial%'")
print(cur.fetchall())
