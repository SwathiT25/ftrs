#!/usr/bin/env python3
"""Scrape manually registered trusted URLs into raw.scraped_articles_trusted."""

import argparse
import json
import time
from collections import Counter
from pathlib import Path

import psycopg

from scrape_daily_urls import (
    DB,
    DEFAULT_MAX_RETRIES,
    FLUSH_EVERY,
    _publication_params,
    ensure_publication_table,
    scrape_urls,
)
from published_at_backfill import UPSERT_PUBLICATION_SQL
from db_retry import is_transient_db_error, retry_settings, wait_before_retry
from time_utils import iso_ist, now_ist

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
TRUSTED_DB_RETRY_ATTEMPTS, TRUSTED_DB_RETRY_DELAY_SECONDS, TRUSTED_DB_RETRY_MAX_DELAY_SECONDS = retry_settings("TRUSTED")


def log(message):
    print(f"[{iso_ist()}] {message}", flush=True)


def collect_pending_urls(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.sourceurl
            FROM raw.trusted_sources_url t
            LEFT JOIN raw.scraped_articles_trusted a
              ON a.sourceurl = t.sourceurl
            WHERE t.is_active = TRUE
              AND a.sourceurl IS NULL
            ORDER BY t.id
            """
        )
        return [row[0] for row in cur.fetchall()]


def mark_attempted(conn, urls):
    if not urls:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE raw.trusted_sources_url
            SET last_attempt_at = now()
            WHERE sourceurl = ANY(%s)
            """,
            (urls,),
        )
    conn.commit()


def insert_trusted_articles(conn, done_results):
    if not done_results:
        return 0
    rows = [
        (result["url"], result.get("title"), result.get("content"))
        for result in done_results
    ]
    with conn.cursor() as cur:
        cur.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _stage_scraped_articles_trusted ("
            "sourceurl TEXT, article_title TEXT, article_content TEXT)"
        )
        cur.execute("TRUNCATE _stage_scraped_articles_trusted")
        with cur.copy(
            "COPY _stage_scraped_articles_trusted "
            "(sourceurl, article_title, article_content) FROM STDIN"
        ) as copy:
            for row in rows:
                copy.write_row(tuple(row))
        cur.execute(
            "INSERT INTO raw.scraped_articles_trusted "
            "(sourceurl, article_title, article_content) "
            "SELECT sourceurl, article_title, article_content "
            "FROM _stage_scraped_articles_trusted "
            "ON CONFLICT (sourceurl) DO NOTHING"
        )
        inserted = cur.rowcount
        cur.execute(
            "SELECT id, sourceurl FROM raw.scraped_articles_trusted "
            "WHERE sourceurl = ANY(%s)",
            ([result["url"] for result in done_results],),
        )
        article_ids = {sourceurl: article_id for article_id, sourceurl in cur.fetchall()}
        params = [
            _publication_params(
                "scraped_articles_trusted", article_ids[result["url"]], result["url"],
                result.get("publication"),
            )
            for result in done_results
            if result["url"] in article_ids
        ]
        if params:
            cur.executemany(UPSERT_PUBLICATION_SQL, params)


def update_registry(conn, results):
    if not results:
        return 0
    done = [result for result in results if result["status"] == "DONE"]
    not_done = [result for result in results if result["status"] != "DONE"]
    inserted = insert_trusted_articles(conn, done)

    with conn.cursor() as cur:
        if done:
            cur.execute(
                """
                UPDATE raw.trusted_sources_url
                SET last_success_at = now(), last_error = NULL
                WHERE sourceurl = ANY(%s)
                """,
                ([result["url"] for result in done],),
            )
        for result in not_done:
            error = result.get("error") or result["status"]
            cur.execute(
                """
                UPDATE raw.trusted_sources_url
                SET last_error = %s
                WHERE sourceurl = %s
                """,
                (str(error)[:2000], result["url"]),
            )
    conn.commit()
    return inserted


def run(max_retries):
    LOG_DIR.mkdir(exist_ok=True)
    result_path = LOG_DIR / f"trusted_urls_scrape_{now_ist():%Y-%m-%d}.jsonl"
    start = time.time()

    with psycopg.connect(**DB, connect_timeout=15) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'Asia/Kolkata'")
        conn.commit()
        ensure_publication_table(conn)
        urls = collect_pending_urls(conn)
        log(f"Active trusted URLs not yet scraped: {len(urls):,}")
        if not urls:
            log("No trusted URLs require scraping")
            return Counter(), 0

        mark_attempted(conn, urls)
        inserted_total = {"n": 0}
        completed = {"n": 0}
        log_file = result_path.open("w", encoding="utf-8")

        def on_result(result):
            log_file.write(json.dumps(result, ensure_ascii=False) + "\n")
            completed["n"] += 1
            if completed["n"] % 500 == 0:
                log(f"  ...{completed['n']}/{len(urls)} processed; inserted={inserted_total['n']:,}")

        def on_batch_flush(batch):
            inserted_total["n"] += update_registry(conn, batch)

        try:
            counts = scrape_urls(urls, max_retries, on_result, on_batch_flush, FLUSH_EVERY)
        finally:
            log_file.close()

        log(f"Trusted scrape finished in {time.time() - start:.0f}s: {dict(counts)}")
        log(f"Inserted into raw.scraped_articles_trusted: {inserted_total['n']:,}")
        log(f"Per-URL results logged to {result_path}")
        return counts, inserted_total["n"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--max-retries", type=int, default=DEFAULT_MAX_RETRIES,
        help="Retries per URL on transient failures (default: 2)",
    )
    args = parser.parse_args()
    for attempt in range(1, TRUSTED_DB_RETRY_ATTEMPTS + 1):
        try:
            run(args.max_retries)
            return
        except psycopg.Error as exc:
            if not is_transient_db_error(exc) or attempt >= TRUSTED_DB_RETRY_ATTEMPTS:
                raise
            delay = wait_before_retry(
                attempt, TRUSTED_DB_RETRY_DELAY_SECONDS, TRUSTED_DB_RETRY_MAX_DELAY_SECONDS
            )
            log(
                f"Transient PostgreSQL failure during trusted scrape (attempt "
                f"{attempt}/{TRUSTED_DB_RETRY_ATTEMPTS}): {type(exc).__name__}; "
                f"reconnecting and resuming in {delay}s"
            )


if __name__ == "__main__":
    main()
