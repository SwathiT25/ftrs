import psycopg2
conn = psycopg2.connect(host="10.10.116.215", port=13366, dbname="shaktidb_social", user="social-media", password="social-media")
cur = conn.cursor()
cur.execute("SELECT COUNT(*) FROM truthsocial_posts")
print("Total rows:", cur.fetchone()[0])
cur.execute("SELECT topic, COUNT(*) FROM truthsocial_posts GROUP BY topic ORDER BY COUNT(*) DESC LIMIT 5")
print("Top 5 topics:", cur.fetchall())
