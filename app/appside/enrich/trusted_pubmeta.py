"""Publication dates for website-scraper articles (processing zone, gap found 2026-12-08).

Problem: the GDELT scraper writes raw.article_publication_metadata for raw.scraped_articles, but the website scraper
(KeywordScout, raw.scraped_articles_trusted) only fills its own `published_date`. The OpenSearch indexer takes
`published_at` from the metadata table, so every trusted article was indexed WITHOUT a date, and the chatbot's default-recent
filter (published_at_confidence in verified|high) and the Trending engine (which never substitutes scraped_at) dropped them.
Measured on the test DB: 17,487 trusted articles, 17,487 with published_date, 0 with a metadata row.

This worker copies the scraper's own date into the metadata table, one row per article, never overwriting an existing row:
  published_at            = published_date interpreted in PUBLISHED_TZ (default Asia/Kolkata, what every other row uses)
  published_at_source     = 'scraper.published_date'    (traceable: not an extractor result)
  published_at_confidence = 'high'                      (JUDGEMENT: 'high' is what the recency filter accepts; confirm with the crawler owner)
Rows are skipped when the date is missing, before MIN_YEAR, or more than FUTURE_SKEW_MIN minutes after scraped_at.

  APPSIDE_ALLOWED_HOSTS=links PGHOST=links PGPORT=5432 PGDATABASE=landing_news PGUSER=... PGPASSWORD=... \
  python -m enrich.trusted_pubmeta [--limit N] [--dry-run]
Needs INSERT on raw.article_publication_metadata (infra/db/processing_grants.sql).
"""
from __future__ import annotations

import argparse
import os
import sys

REQUIRED_ENV = ("APPSIDE_ALLOWED_HOSTS", "PGHOST", "PGPORT", "PGDATABASE", "PGUSER")
SOURCE_TABLE = "scraped_articles_trusted"


class Refused(SystemExit):
    pass


def check(env: dict) -> None:
    missing = [k for k in REQUIRED_ENV if not env.get(k, "").strip()]
    if missing:
        raise Refused(f"refused: set {', '.join(missing)}")
    allowed = {h.strip().lower() for h in env["APPSIDE_ALLOWED_HOSTS"].split(",") if h.strip()}
    if env["PGHOST"].strip().lower() not in allowed:
        raise Refused(f"refused: {env['PGHOST']} not in APPSIDE_ALLOWED_HOSTS")


def select_sql(limit: int) -> str:
    """Trusted rows that have a usable date and no metadata row yet (the anti-join keeps the job idempotent and incremental)."""
    return f"""
SELECT t.id, t.sourceurl, t.published_date, t.scraped_at
  FROM raw.{SOURCE_TABLE} t
  LEFT JOIN raw.article_publication_metadata m ON m.source_table = '{SOURCE_TABLE}' AND m.article_id = t.id
 WHERE m.article_id IS NULL
   AND t.published_date IS NOT NULL
   AND EXTRACT(YEAR FROM t.published_date) >= %(min_year)s
   AND (t.published_date AT TIME ZONE %(tz)s) <= (t.scraped_at AT TIME ZONE 'UTC') + make_interval(mins => %(skew)s)
 ORDER BY t.id
 {'LIMIT ' + str(int(limit)) if limit else ''}"""


INSERT_SQL = f"""
INSERT INTO raw.article_publication_metadata
       (source_table, article_id, url, canonical_url, published_at, published_at_raw, published_at_source,
        published_at_confidence, published_at_precision, published_at_timezone, extraction_status, extraction_reason,
        observed_at, last_attempt_at)
VALUES ('{SOURCE_TABLE}', %(id)s, %(url)s, %(url)s, %(pub)s, %(raw)s, 'scraper.published_date', 'high', 'second', %(tz)s,
        'ok', 'copied from raw.{SOURCE_TABLE}.published_date', now(), now())
ON CONFLICT (source_table, article_id) DO NOTHING"""


def run(conn, tz: str, min_year: int, skew_min: int, limit: int, dry_run: bool) -> dict:
    import datetime as dt
    from zoneinfo import ZoneInfo
    zone = ZoneInfo(tz)
    with conn.cursor() as cur:
        cur.execute(select_sql(limit), {"min_year": min_year, "tz": tz, "skew": skew_min})
        rows = cur.fetchall()
    batch = [{"id": i, "url": u, "pub": p.replace(tzinfo=zone), "raw": p.isoformat(), "tz": tz} for i, u, p, _ in rows]
    inserted = 0
    if batch and not dry_run:
        with conn.cursor() as cur:
            for b in batch:
                cur.execute(INSERT_SQL, b)
                inserted += cur.rowcount
        conn.commit()
    return {"candidates": len(batch), "inserted": inserted, "dry_run": dry_run}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=int(os.environ.get("PUBMETA_LIMIT", "50000")))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    check(dict(os.environ))
    import psycopg
    conn = psycopg.connect(host=os.environ["PGHOST"], port=os.environ["PGPORT"], dbname=os.environ["PGDATABASE"],
                           user=os.environ["PGUSER"], password=os.environ.get("PGPASSWORD"), connect_timeout=15,
                           application_name="processing.trusted-pubmeta")
    try:
        out = run(conn, os.environ.get("PUBLISHED_TZ", "Asia/Kolkata"), int(os.environ.get("MIN_YEAR", "1990")),
                  int(os.environ.get("FUTURE_SKEW_MIN", "10")), a.limit, a.dry_run)
    finally:
        conn.close()
    print(f"trusted_pubmeta: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
