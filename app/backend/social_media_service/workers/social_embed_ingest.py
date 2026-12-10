#!/usr/bin/env python3
"""
Embed content for all non-YouTube-transcript tables in shaktidb_social and
store the vectors back on each row (embedding vector(1024) column).

Idempotent: only processes rows where embedding IS NULL and the source text
is non-empty, so it's safe to re-run as new content lands.
"""
import time
import requests
import psycopg2
import psycopg2.extras as extras

from social_media_service.modules.social.application.config import EMBED
from social_media_service.platform.config import PG

DST = PG.as_dsn_kwargs()
EMBEDDING_URL = EMBED.base_url
EMBEDDING_MODEL = EMBED.model
BATCH = 64

# (table, primary_key_col, select_sql_for_text, update_pk_cast)
TABLES = [
    # pk is "id" (surrogate), not "url" - url alone no longer uniquely identifies a row
    # (see uq_facebook_url_keywords UNIQUE(url, keywords) in the DB).
    ("facebook_posts", "id",
     "SELECT id AS pk, post_text AS txt FROM facebook_posts "
     "WHERE embedding IS NULL AND post_text IS NOT NULL AND btrim(post_text) != ''"),

    ("instagram_posts", "id",
     "SELECT id AS pk, caption AS txt FROM instagram_posts "
     "WHERE embedding IS NULL AND caption IS NOT NULL AND btrim(caption) != ''"),

    ("pinterest_posts", "id",
     "SELECT id AS pk, btrim(coalesce(title,'') || ' ' || coalesce(description,'')) AS txt "
     "FROM pinterest_posts WHERE embedding IS NULL "
     "AND btrim(coalesce(title,'') || ' ' || coalesce(description,'')) != ''"),

    ("reddit_posts", "id",
     "SELECT id AS pk, btrim(coalesce(title,'') || E'\\n' || coalesce(body,'')) AS txt "
     "FROM reddit_posts WHERE embedding IS NULL "
     "AND btrim(coalesce(title,'') || coalesce(body,'')) != ''"),

    ("snapchat_posts", "id",
     "SELECT id AS pk, btrim(coalesce(title,'') || ' ' || coalesce(caption,'')) AS txt "
     "FROM snapchat_posts WHERE embedding IS NULL "
     "AND btrim(coalesce(title,'') || coalesce(caption,'')) != ''"),

    ("telegram_posts", "id",
     "SELECT id AS pk, text AS txt FROM telegram_posts "
     "WHERE embedding IS NULL AND text IS NOT NULL AND btrim(text) != ''"),

    # pk is "id" (surrogate), not "post_url" - same reasoning as facebook_posts above.
    ("linkedin_posts", "id",
     "SELECT id AS pk, btrim(coalesce(title,'') || E'\\n' || coalesce(main_text,'')) AS txt "
     "FROM linkedin_posts WHERE embedding IS NULL "
     "AND btrim(coalesce(title,'') || coalesce(main_text,'')) != ''"),

    ("youtube_comments", "comment_id",
     "SELECT comment_id AS pk, comment_text AS txt FROM youtube_comments "
     "WHERE embedding IS NULL AND comment_text IS NOT NULL AND btrim(comment_text) != ''"),

    # Title + description only, deliberately not transcript_text - transcripts stay
    # keyword-search-only for now (text_search already covers them); embedding full
    # transcripts needs the chunk+summarize pipeline, not a flat per-row embedding.
    ("youtube_videos", "video_id",
     "SELECT video_id AS pk, btrim(coalesce(video_title,'') || E'\\n' || coalesce(video_description,'')) AS txt "
     "FROM youtube_videos WHERE embedding IS NULL "
     "AND btrim(coalesce(video_title,'') || coalesce(video_description,'')) != ''"),

    ("twitter_posts", "id",
     "SELECT id AS pk, text AS txt FROM twitter_posts "
     "WHERE embedding IS NULL AND text IS NOT NULL AND btrim(text) != ''"),
]


def connect():
    return psycopg2.connect(**DST)


def embed_batch(texts, retries=3):
    payload = {"model": EMBEDDING_MODEL, "input": texts}
    for attempt in range(retries):
        try:
            resp = requests.post(EMBEDDING_URL, json=payload, timeout=120)
            resp.raise_for_status()
            data = resp.json()["data"]
            data.sort(key=lambda d: d["index"])
            return [d["embedding"] for d in data]
        except Exception as e:
            if attempt == retries - 1:
                raise
            print(f"    embed request failed ({e}), retrying...")
            time.sleep(2 * (attempt + 1))


def vec_literal(v):
    return '[' + ','.join(f'{x:.7f}' for x in v) + ']'


def process_table(read_conn, write_conn, table, pk_col, select_sql):
    print(f"== {table} ==")
    total = 0
    with read_conn.cursor(name=f'cur_{table}', cursor_factory=extras.RealDictCursor) as cur:
        cur.itersize = BATCH
        cur.execute(select_sql)
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                break
            pks = [r['pk'] for r in rows]
            texts = [r['txt'][:8000] for r in rows]  # safety cap, well under 8192-token limit
            embeddings = embed_batch(texts)

            update_sql = f"""
                UPDATE {table} AS t
                SET embedding = v.embedding
                FROM (VALUES %s) AS v(pk, embedding)
                WHERE t.{pk_col} = v.pk
            """
            values = [(pk, vec_literal(emb)) for pk, emb in zip(pks, embeddings)]
            with write_conn.cursor() as ucur:
                extras.execute_values(
                    ucur, update_sql, values,
                    template="(%s, %s::vector)",
                    page_size=BATCH,
                    fetch=False,
                )
            write_conn.commit()
            total += len(rows)
            print(f"  ...embedded {total} rows so far")
    print(f"  {table}: done, total embedded this run: {total}")
    return total


def main():
    read_conn = connect()
    write_conn = connect()
    try:
        grand_total = 0
        for table, pk_col, select_sql in TABLES:
            grand_total += process_table(read_conn, write_conn, table, pk_col, select_sql)
            read_conn.commit()  # close the read-only transaction between tables
        print(f"DONE. Total newly embedded rows: {grand_total}")
    finally:
        read_conn.close()
        write_conn.close()


if __name__ == '__main__':
    main()
