"""Read-only check, run from the GPU server, that the processing role has exactly the privileges the jobs need (and not more).
Needs PREPROC_USER / PREPROC_PASSWORD (secrets-landing/preproc.env) and PGHOST/PGPORT (default 192.168.200.15:15432). Prints names only.
  python infra/db/verify_processing_grants.py          exit 0 = all PASS
"""
from __future__ import annotations
import os, sys
import psycopg

HOST, PORT = os.environ.get("PGHOST", "192.168.200.15"), os.environ.get("PGPORT", "15432")
NEWS = [  # (sql expr, must be true?)
    ("select on raw.scraped_articles", "has_table_privilege('raw.scraped_articles','select')", True),
    ("insert on raw.article_publication_metadata", "has_table_privilege('raw.article_publication_metadata','insert')", True),
    ("update on raw.gdelt_translated", "has_table_privilege('raw.gdelt_translated','update')", True),
    ("insert on raw.trustedsource_translated", "has_table_privilege('raw.trustedsource_translated','insert')", True),
    ("all on tmc.run_log (GTM)", "has_table_privilege('tmc.run_log','insert') and has_table_privilege('tmc.run_log','update')", True),
    ("create on database (news_engine)", "has_database_privilege(current_database(),'create')", True),
    ("NO insert on raw.scraped_articles (crawler-owned)", "has_table_privilege('raw.scraped_articles','insert')", False),
    ("NO delete on raw.gdelt_events", "has_table_privilege('raw.gdelt_events','delete')", False),
]
SOCIAL = [
    ("select on twitter_posts", "has_table_privilege('public.twitter_posts','select')", True),
    ("update(embedding) on twitter_posts", "has_column_privilege('public.twitter_posts','embedding','update')", True),
    ("update(translated_text) on twitter_posts", "has_column_privilege('public.twitter_posts','translated_text','update')", True),
    ("NO update(text) on twitter_posts (raw crawl data)", "has_column_privilege('public.twitter_posts','text','update')", False),
    ("NO table-wide update on telegram_posts", "has_table_privilege('public.telegram_posts','update')", False),
]

def check(db: str, rows) -> int:
    bad = 0
    try:
        c = psycopg.connect(host=HOST, port=PORT, dbname=db, user=os.environ["PREPROC_USER"], password=os.environ["PREPROC_PASSWORD"], connect_timeout=8)
    except Exception as e:
        print(f"FAIL  {db}: cannot connect as the processing role ({type(e).__name__}: {str(e).splitlines()[0][:110]})"); return 1
    for label, expr, want in rows:
        try:
            got = c.execute(f"select {expr}").fetchone()[0]
        except Exception as e:
            c.rollback(); got = None; label += f" ({type(e).__name__})"
        ok = got is want
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {db}: {label}")
    c.close()
    return bad

if __name__ == "__main__":
    n = check("landing_news", NEWS) + check("landing_social", SOCIAL)
    print("ALL PASS" if not n else f"{n} check(s) failed")
    sys.exit(1 if n else 0)
