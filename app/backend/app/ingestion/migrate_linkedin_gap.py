#!/usr/bin/env python3
"""
One-off gap-fill: fortress_ntxx_db.social_media.social_posts (platform='linkedin')
was never migrated into shaktidb_social.linkedin_posts - only the dedicated
social_media.linkedin_posts table was (see original migrate.py). This pulls in
the ~3,111 LinkedIn posts that exist only in social_posts.

Idempotent via ON CONFLICT (post_url) DO NOTHING - post_url is linkedin_posts's
primary key, so the ~257 URLs already present (overlap with the dedicated
table) are skipped automatically, no separate anti-join needed.
"""
import psycopg2
import psycopg2.extras as extras

from app.config import PG

import os

def _src_kwargs():
    """Source DB for the one-off gap-fill, from the environment (the old literal credential was removed 10/12/2026)."""
    need = ("LINKEDIN_GAP_SRC_HOST", "LINKEDIN_GAP_SRC_PORT", "LINKEDIN_GAP_SRC_USER", "LINKEDIN_GAP_SRC_PASSWORD")
    missing = [k for k in need if not os.environ.get(k)]
    if missing:
        raise SystemExit("set " + ", ".join(missing) + " (and optionally LINKEDIN_GAP_SRC_DBNAME, default fortress_ntxx_db)")
    return dict(host=os.environ["LINKEDIN_GAP_SRC_HOST"], port=int(os.environ["LINKEDIN_GAP_SRC_PORT"]),
                user=os.environ["LINKEDIN_GAP_SRC_USER"], password=os.environ["LINKEDIN_GAP_SRC_PASSWORD"],
                dbname=os.environ.get("LINKEDIN_GAP_SRC_DBNAME", "fortress_ntxx_db"))
DST = PG.as_dsn_kwargs()

BATCH = 2000


def main():
    src = psycopg2.connect(**_src_kwargs())
    dst = psycopg2.connect(**DST)
    try:
        with src.cursor(name='linkedin_gap_cur', cursor_factory=extras.RealDictCursor) as cur:
            cur.itersize = BATCH
            cur.execute("""
                SELECT post_url, keyword, content_type, title,
                       author_name AS author_page, text AS main_text,
                       hashtags, external_links, media_url,
                       created_at_utc AS posted_at, date_confidence,
                       comments_count AS comment_count, likes AS reaction_count,
                       scraped_at
                FROM social_media.social_posts
                WHERE platform = 'linkedin' AND post_url IS NOT NULL
            """)
            sql = """
                INSERT INTO linkedin_posts (
                    post_url, keyword, content_type, title, author_page, main_text,
                    hashtags, external_links, media_url, posted_at, date_confidence,
                    comment_count, reaction_count, scraped_at
                ) VALUES %s
                ON CONFLICT (post_url) DO NOTHING
            """
            total = 0
            while True:
                rows = cur.fetchmany(BATCH)
                if not rows:
                    break
                batch = [(
                    r['post_url'], r['keyword'], r['content_type'], r['title'],
                    r['author_page'], r['main_text'],
                    extras.Json(r['hashtags']) if r['hashtags'] is not None else extras.Json([]),
                    extras.Json(r['external_links']) if r['external_links'] is not None else extras.Json([]),
                    r['media_url'], r['posted_at'], r['date_confidence'],
                    r['comment_count'], r['reaction_count'], r['scraped_at'],
                ) for r in rows]
                with dst.cursor() as dcur:
                    extras.execute_values(dcur, sql, batch, page_size=BATCH)
                dst.commit()
                total += len(batch)
                print(f"  ...processed {total} rows so far")
        print(f"DONE. Processed {total} social_posts(linkedin) rows (conflicts skipped automatically).")
    finally:
        src.close()
        dst.close()


if __name__ == '__main__':
    main()
