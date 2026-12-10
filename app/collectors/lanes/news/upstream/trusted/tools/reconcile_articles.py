#!/usr/bin/env python3
"""
Read-Only Reconciliation Audit: SQLite crawled_urls vs PostgreSQL raw.scraped_articles_trusted
Runs strictly in read-only mode without modifying any database or files.
"""

import sys
import os
import time
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone

# Add project root to sys.path
sys.path.insert(0, "/home/pazil/website-scraper")

from backend.postgres_integration import SessionPostgres, ScrapedNews
from sqlalchemy import func, text

SQLITE_PATH = "file:/home/pazil/website-scraper/keywordscout.db?mode=ro"

def main():
    print("=== Starting Read-Only Article Reconciliation Audit ===")
    t_start = time.time()
    start_time_iso = datetime.now(timezone.utc).isoformat()

    # 1. Connect to PostgreSQL and load all URLs
    print("\n--- 1. Querying PostgreSQL (shaktidb_news.raw.scraped_articles_trusted) ---")
    pg_session = SessionPostgres()
    t0 = time.time()

    pg_total_rows = pg_session.query(func.count(ScrapedNews.id)).scalar()
    pg_distinct_urls = pg_session.query(func.count(func.distinct(ScrapedNews.url))).scalar()
    pg_null_urls = pg_session.query(func.count(ScrapedNews.id)).filter(ScrapedNews.url.is_(None)).scalar()

    print(f"  Total PostgreSQL records:          {pg_total_rows:,}")
    print(f"  Total distinct PostgreSQL URLs:    {pg_distinct_urls:,}")
    print(f"  NULL URLs in PostgreSQL:           {pg_null_urls:,}")

    # Load all distinct URLs into memory for O(1) membership testing
    pg_urls = set(r[0] for r in pg_session.query(ScrapedNews.url).filter(ScrapedNews.url.isnot(None)).all())
    t1 = time.time()
    print(f"  Loaded {len(pg_urls):,} PostgreSQL URLs into memory ({t1 - t0:.2f}s)")
    pg_session.close()

    # 2. Connect to SQLite in read-only mode
    print("\n--- 2. Querying SQLite (keywordscout.db.crawled_urls) ---")
    conn = sqlite3.connect(SQLITE_PATH, uri=True)
    cur = conn.cursor()

    cur.execute("SELECT count(*) FROM crawled_urls;")
    sqlite_total_crawled_urls = cur.fetchone()[0]
    print(f"  Total rows in crawled_urls:        {sqlite_total_crawled_urls:,}")

    # Iterate through all crawled_urls
    print("\n--- 3. Reconciling SQLite records against PostgreSQL ---")
    t2 = time.time()
    
    # We will track:
    # A. For MATCHED articles (status == 'matched')
    matched_total = 0
    matched_synced_rows = 0
    matched_unsynced_rows = 0
    matched_uncertain_rows = 0
    
    matched_urls_seen = {} # url -> count
    matched_synced_urls = set()
    matched_unsynced_urls = set()
    matched_uncertain_urls = set()
    
    matched_with_content = 0
    matched_with_raw_html = 0
    matched_content_bytes = 0

    # B. For ALL crawled_urls
    all_urls_seen = {} # url -> count
    all_null_empty_urls = 0
    status_counts = defaultdict(int)

    # Sample unsynced URLs for diagnosis
    unsynced_samples = []

    # Stream all rows with id, url, status, search_id, length of full_content, has raw_html
    cur.execute("""
        SELECT id, search_id, url, status, 
               CASE WHEN full_content IS NOT NULL AND full_content != '' THEN length(full_content) ELSE 0 END,
               CASE WHEN raw_html IS NOT NULL THEN 1 ELSE 0 END
        FROM crawled_urls;
    """)

    for r_id, search_id, url, status, content_len, has_raw_html in cur:
        status_counts[status] += 1
        
        # Check URL validity
        if url is None or url.strip() == "":
            all_null_empty_urls += 1
            if status == "matched":
                matched_total += 1
                matched_uncertain_rows += 1
            continue

        clean_url = url.strip()
        all_urls_seen[clean_url] = all_urls_seen.get(clean_url, 0) + 1

        if status == "matched":
            matched_total += 1
            matched_urls_seen[clean_url] = matched_urls_seen.get(clean_url, 0) + 1
            
            if content_len > 0:
                matched_with_content += 1
                matched_content_bytes += content_len
            if has_raw_html:
                matched_with_raw_html += 1

            # Check if synced in PostgreSQL
            # Normalization check: check direct, or stripped NUL bytes
            norm_url = clean_url.replace("\x00", "")
            if norm_url in pg_urls:
                matched_synced_rows += 1
                matched_synced_urls.add(clean_url)
            else:
                matched_unsynced_rows += 1
                matched_unsynced_urls.add(clean_url)
                if len(unsynced_samples) < 10:
                    unsynced_samples.append({
                        "id": r_id,
                        "search_id": search_id,
                        "url": clean_url,
                        "content_len": content_len
                    })

    t3 = time.time()
    print(f"  Processed {sqlite_total_crawled_urls:,} SQLite rows in {t3 - t2:.2f}s")
    conn.close()

    # 4. Compute Metrics
    total_distinct_sqlite_all_urls = len(all_urls_seen)
    total_distinct_matched_urls = len(matched_urls_seen)
    
    # Duplicate URLs in matched articles (rows beyond the first occurrence)
    matched_duplicate_rows = matched_total - total_distinct_matched_urls
    
    # URLs that appear multiple times
    matched_multi_row_urls = sum(1 for c in matched_urls_seen.values() if c > 1)

    # PostgreSQL-only articles (in PG but not in SQLite matched articles)
    pg_only_urls_count = len(pg_urls - set(matched_urls_seen.keys()))
    # PostgreSQL URLs not anywhere in SQLite crawled_urls
    pg_not_in_any_sqlite_count = len(pg_urls - set(all_urls_seen.keys()))

    end_time_iso = datetime.now(timezone.utc).isoformat()
    total_duration = time.time() - t_start

    results = {
        "audit_metadata": {
            "start_time_utc": start_time_iso,
            "end_time_utc": end_time_iso,
            "duration_seconds": round(total_duration, 2),
            "sqlite_source": "/home/pazil/website-scraper/keywordscout.db",
            "postgres_target": "shaktidb_news.raw.scraped_articles_trusted",
            "target_host": "10.10.180.241:13355"
        },
        "exact_counts": {
            "total_sqlite_all_crawled_urls_records": sqlite_total_crawled_urls,
            "total_distinct_sqlite_all_urls": total_distinct_sqlite_all_urls,
            "total_sqlite_matched_article_records": matched_total,
            "total_distinct_sqlite_matched_article_urls": total_distinct_matched_urls,
            "total_postgres_article_records": pg_total_rows,
            "total_distinct_postgres_article_urls": pg_distinct_urls,
            "confirmed_synced_sqlite_article_rows": matched_synced_rows,
            "confirmed_synced_distinct_sqlite_article_urls": len(matched_synced_urls),
            "unsynced_sqlite_article_rows": matched_unsynced_rows,
            "unsynced_distinct_sqlite_article_urls": len(matched_unsynced_urls),
            "uncertain_sqlite_article_rows": matched_uncertain_rows,
            "uncertain_distinct_sqlite_article_urls": len(matched_uncertain_urls),
            "duplicate_sqlite_matched_rows": matched_duplicate_rows,
            "distinct_urls_with_multiple_matched_rows": matched_multi_row_urls,
            "postgres_only_urls_vs_matched": pg_only_urls_count,
            "postgres_only_urls_vs_all_crawled": pg_not_in_any_sqlite_count,
            "matched_with_full_content": matched_with_content,
            "matched_with_raw_html": matched_with_raw_html,
            "matched_content_total_bytes": matched_content_bytes,
            "matched_content_total_mib": round(matched_content_bytes / (1024**2), 2),
            "status_breakdown": dict(status_counts),
            "null_or_empty_urls_count": all_null_empty_urls
        },
        "unsynced_samples": unsynced_samples
    }

    print("\n=== RECONCILIATION AUDIT RESULTS SUMMARY ===")
    print(json.dumps(results, indent=2))

    with open("/home/pazil/website-scraper/output/reconciliation_data.json", "w") as f:
        json.dump(results, f, indent=2)

if __name__ == "__main__":
    main()

