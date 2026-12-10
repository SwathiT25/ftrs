from dotenv import load_dotenv
import os
import psycopg2

load_dotenv()

conn = psycopg2.connect(
    host=os.getenv("DB_HOST"),
    port=os.getenv("DB_PORT"),
    dbname=os.getenv("DB_NAME"),
    user=os.getenv("DB_USER"),
    password=os.getenv("DB_PASSWORD"),
)

cur = conn.cursor()

cur.execute("""
CREATE TABLE IF NOT EXISTS linkedin_posts (
    id SERIAL PRIMARY KEY,
    platform TEXT,
    keyword TEXT,
    url TEXT,
    content_type TEXT,
    activity_urn TEXT,
    title TEXT,
    author_or_page TEXT,
    main_text TEXT,
    hashtags TEXT,
    external_links TEXT,
    media_url TEXT,
    published_date DATE,
    date_confidence TEXT,
    comment_count_hint INTEGER,
    reaction_count_hint INTEGER,
    is_verified BOOLEAN,
    collected_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(activity_urn),
    UNIQUE(url)
);
""")

conn.commit()
cur.close()
conn.close()

print("LinkedIn table created successfully.")