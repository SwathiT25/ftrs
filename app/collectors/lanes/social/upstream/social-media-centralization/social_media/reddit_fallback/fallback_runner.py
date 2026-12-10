"""
Reddit RSS fallback runner for Social Media Centralization.
===========================================================
When EnsembleData API quota runs out (HTTP 495) or fails,
this fallback runs RSS scraping for all active keywords.

- Loads keywords from target_store (or reddit/config/keywords.json fallback)
- Scrapes posts via Reddit RSS & Google News Reddit feeds (429-safe with backoff)
- Normalizes posts to standard reddit_posts schema
- Upserts directly into PostgreSQL reddit_posts table (ON CONFLICT (url, keyword) DO NOTHING)
- Writes / appends to output/reddit/reddit_posts.json for downstream pipeline compatibility
- Logs clean progress with [PASS] markers for seamless failover
"""

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import uuid

import feedparser
import psycopg2
from psycopg2.extras import execute_values
import requests
from dotenv import load_dotenv

_HERE = Path(__file__).resolve().parent
_SM_DIR = _HERE.parent
if str(_SM_DIR) not in sys.path:
    sys.path.insert(0, str(_SM_DIR))
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

load_dotenv(_SM_DIR / ".env")
load_dotenv(_SM_DIR / "reddit" / ".env")
load_dotenv(_HERE / ".env")
load_dotenv()

from collectors.collector import YARSCollector

try:
    from central_logging.run_scope import central_run, report_run
except Exception:
    def central_run(*_a, **_k):
        return lambda fn: fn
    def report_run(**_k):
        pass

logger = logging.getLogger("reddit_fallback")

RSS_FIELDS = [
    "id", "platform", "title", "body", "url", "author",
    "source", "keyword", "published", "collected_at",
]


def _db_connect():
    # No defaults: V.2 never points at the production databases; DB_* must be set (the lane env does).
    return psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=15,
    )


def _table() -> str:
    return os.environ.get("REDDIT_TABLE", "reddit_posts")


def _load_keywords() -> list[str]:
    """Load active keywords from target_store; fall back to reddit/config/keywords.json."""
    try:
        from target_store import load_target_rows
        rows = load_target_rows("reddit", "keyword")
        if rows:
            kws = [r["value"].strip() for r in rows if r.get("enabled", True) and r.get("value")]
            if kws:
                return kws
    except Exception as exc:
        logger.warning("Could not load from target_store: %s — checking local config", exc)

    kw_file = _SM_DIR / "reddit" / "config" / "keywords.json"
    if kw_file.exists():
        try:
            with open(kw_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return [
                k["keyword"].strip()
                for k in data.get("keywords", [])
                if k.get("enabled", True) and k.get("keyword")
            ]
        except Exception as exc:
            logger.warning("Could not load keywords from %s: %s", kw_file, exc)

    return ["drdo", "indian army", "defence news", "finance india", "artificial intelligence", "cybersecurity"]


def _load_hashtags() -> list[str]:
    """Load active hashtags from target_store; fall back to reddit/config/hashtags.json."""
    try:
        from target_store import load_target_rows
        rows = load_target_rows("reddit", "hashtag")
        if rows:
            tags = [r["value"].strip() for r in rows if r.get("enabled", True) and r.get("value")]
            if tags:
                return tags
    except Exception as exc:
        logger.warning("Could not load hashtags from target_store: %s — checking local config", exc)

    ht_file = _SM_DIR / "reddit" / "config" / "hashtags.json"
    if ht_file.exists():
        try:
            with open(ht_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return [
                h["hashtag"].strip()
                for h in data.get("hashtags", [])
                if h.get("enabled", True) and h.get("hashtag")
            ]
        except Exception as exc:
            logger.warning("Could not load hashtags from %s: %s", ht_file, exc)

    return ["india", "worldnews", "IndianDefense", "cybersecurity"]


def _insert_db(conn, rows: list) -> list:
    """Insert into reddit_posts table with ON CONFLICT DO NOTHING."""
    if not rows:
        return []
    values = [tuple(r.get(f) for f in RSS_FIELDS) for r in rows]
    table_name = _table()
    with conn.cursor() as cur:
        # Check if table has standard RSS schema columns or maps to full reddit_posts schema
        cur.execute("""
            SELECT column_name FROM information_schema.columns 
            WHERE table_name = %s
        """, (table_name,))
        existing_cols = {r[0] for r in cur.fetchall()}

        if "published" in existing_cols and "collected_at" in existing_cols:
            # Table is the dedicated dedupe/RSS schema
            inserted = execute_values(
                cur,
                f"INSERT INTO {table_name} ({', '.join(RSS_FIELDS)}) VALUES %s "
                f"ON CONFLICT DO NOTHING RETURNING id",
                values,
                fetch=True,
            )
            conn.commit()
            return [r[0] for r in inserted]
        else:
            # Table is the full reddit_posts schema (title, body, url, author, source, keyword, posted_at, scraped_at, post_id, content_type)
            full_values = []
            for r in rows:
                full_values.append((
                    r.get("title"),
                    r.get("body"),
                    r.get("url"),
                    r.get("author"),
                    r.get("source", "reddit_search_rss"),
                    r.get("keyword"),
                    r.get("published"),     # posted_at
                    r.get("collected_at"),   # scraped_at
                    r.get("id"),            # post_id
                    "post",                 # content_type
                ))
            inserted = execute_values(
                cur,
                f"""
                INSERT INTO {table_name} 
                (title, body, url, author, source, keyword, posted_at, scraped_at, post_id, content_type)
                VALUES %s
                ON CONFLICT DO NOTHING
                RETURNING id
                """,
                full_values,
                fetch=True,
            )
            conn.commit()
            return [r[0] for r in inserted]


def _log_reddit_pipeline_run_start(conn, items_loaded: int, pipeline_name: str = "reddit_keyword_scraper", item_type: str = "KEYWORD") -> tuple[str, datetime]:
    run_id = str(uuid.uuid4())
    started_at = datetime.now(timezone.utc)
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO reddit_pipeline_runs (run_id, pipeline_name, item_type, started_at, status, items_loaded)
            VALUES (%s, %s, %s, %s, %s, %s);
        """, (run_id, pipeline_name, item_type, started_at, "RUNNING", items_loaded))
        conn.commit()
        cur.close()
    except Exception as exc:
        logger.warning("Could not insert reddit_pipeline_runs start: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass
    return run_id, started_at


def _log_reddit_pipeline_run_finish(conn, run_id: str, started_at: datetime, status: str, items_processed: int, rows_collected: int, rows_inserted: int, status_message: str):
    finished_at = datetime.now(timezone.utc)
    duration = int((finished_at - started_at).total_seconds()) if started_at else 0
    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE reddit_pipeline_runs
            SET finished_at = %s,
                duration_seconds = %s,
                status = %s,
                items_processed = %s,
                rows_collected = %s,
                rows_inserted = %s,
                status_message = %s
            WHERE run_id = %s;
        """, (finished_at, duration, status, items_processed, rows_collected, rows_inserted, status_message, run_id))
        conn.commit()
        cur.close()
    except Exception as exc:
        logger.warning("Could not update reddit_pipeline_runs finish: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass


def run_fallback(output_folder: str = None, limit_per_keyword: int = 5, max_total: int = 150) -> dict:
    """
    Main entry point for Reddit RSS fallback.
    Scrapes RSS feeds for enabled keywords, deduplicates, writes to DB,
    and updates output/reddit/reddit_posts.json.
    """
    start_time = time.time()
    logger.info("[Reddit Fallback] [PASS] Initializing Reddit RSS fallback scraper...")

    keywords = _load_keywords()
    logger.info("[Reddit Fallback] Loaded %d active keywords.", len(keywords))

    out_dir = Path(output_folder) if output_folder else (_SM_DIR / "output" / "reddit")
    out_dir.mkdir(parents=True, exist_ok=True)

    collector = YARSCollector()
    collector.output_dir = str(out_dir / "rss_raw")
    os.makedirs(collector.output_dir, exist_ok=True)

    all_collected = []
    db_conn = None
    run_id, t_start = None, datetime.now(timezone.utc)
    try:
        db_conn = _db_connect()
        run_id, t_start = _log_reddit_pipeline_run_start(db_conn, len(keywords))
    except Exception as exc:
        logger.warning("Could not connect to DB for run logging: %s", exc)

    try:
        # Process keywords up to max_total posts
        for kw in keywords:
            if len(all_collected) >= max_total:
                logger.info("[Reddit Fallback] Reached max limit of %d posts across keywords.", max_total)
                break
            try:
                posts, _stats = collector.collect_keyword(kw, limit=limit_per_keyword)
                if posts:
                    all_collected.extend(posts)
            except Exception as exc:
                logger.warning("[Reddit Fallback] Error collecting keyword '%s': %s", kw, exc)
            time.sleep(2)  # courteous delay between keywords

        logger.info("[Reddit Fallback] Total posts scraped across keywords: %d", len(all_collected))

        # Deduplicate against DB & Insert
        inserted_count = 0
        if all_collected:
            try:
                conn = _db_connect()
                try:
                    inserted_ids = _insert_db(conn, all_collected)
                    inserted_count = len(inserted_ids)
                    logger.info("[Reddit Fallback] [PASS] Inserted %d new posts into %s.", inserted_count, _table())
                finally:
                    conn.close()
            except Exception as exc:
                logger.error("[Reddit Fallback] DB insertion error: %s", exc)

            # Append to output/reddit/reddit_posts.json for downstream ingest compatibility
            out_file = out_dir / "reddit_posts.json"
            existing = []
            if out_file.exists():
                try:
                    with open(out_file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        if isinstance(data, list):
                            existing = data
                except Exception:
                    existing = []

            seen_urls = {p.get("url") for p in existing if p.get("url")}
            new_records = [p for p in all_collected if p.get("url") not in seen_urls]
            existing.extend(new_records)

            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2, ensure_ascii=False)
            logger.info("[Reddit Fallback] Appended %d records to %s (Total now: %d).", len(new_records), out_file, len(existing))

        duration = time.time() - start_time
        logger.info("[Reddit Fallback] [PASS] Completed in %.1fs. Total scraped: %d, DB inserted: %d.",
                    duration, len(all_collected), inserted_count)

        if db_conn and run_id:
            _log_reddit_pipeline_run_finish(
                db_conn, run_id, t_start, "SUCCESS",
                len(keywords), len(all_collected), inserted_count,
                "[PASS] Reddit RSS fallback scraper completed successfully."
            )

        return {
            "status": "SUCCESS",
            "collected": len(all_collected),
            "inserted": inserted_count,
            "duration_sec": round(duration, 2),
        }

    except Exception as exc:
        logger.error("[Reddit Fallback] Fallback execution failed: %s", exc, exc_info=True)
        if db_conn and run_id:
            _log_reddit_pipeline_run_finish(
                db_conn, run_id, t_start, "FAILED",
                len(keywords), len(all_collected), 0,
                f"Fallback execution error: {exc}"
            )
        raise
    finally:
        if db_conn:
            try:
                db_conn.close()
            except Exception:
                pass


def run_hashtag_fallback(output_folder: str = None, limit_per_hashtag: int = 5, max_total: int = 50, hashtags_to_run: list[str] | None = None) -> dict:
    """
    Main entry point for Reddit Hashtag fallback.
    Scrapes RSS feeds for enabled hashtags, deduplicates, writes to DB,
    and updates output/reddit/reddit_posts.json.
    """
    start_time = time.time()
    logger.info("[Reddit Failover] [PASS] Initializing Reddit Hashtag fallback scraper...")

    hashtags = hashtags_to_run or _load_hashtags()
    logger.info("[Reddit Failover] Loaded %d active hashtags: %s", len(hashtags), hashtags)

    out_dir = Path(output_folder) if output_folder else (_SM_DIR / "output" / "reddit")
    out_dir.mkdir(parents=True, exist_ok=True)

    collector = YARSCollector()
    collector.output_dir = str(out_dir / "rss_raw")
    os.makedirs(collector.output_dir, exist_ok=True)

    all_collected = []
    db_conn = None
    run_id, t_start = None, datetime.now(timezone.utc)
    try:
        db_conn = _db_connect()
        run_id, t_start = _log_reddit_pipeline_run_start(db_conn, len(hashtags), pipeline_name="reddit_hashtag_scraper", item_type="HASHTAG")
    except Exception as exc:
        logger.warning("Could not connect to DB for hashtag run logging: %s", exc)

    try:
        for ht in hashtags:
            if len(all_collected) >= max_total:
                logger.info("[Reddit Failover] Reached max limit of %d posts across hashtags.", max_total)
                break
            try:
                tag_query = ht.strip()
                posts, _stats = collector.collect_keyword(tag_query, limit=limit_per_hashtag)
                if posts:
                    for p in posts:
                        p["keyword"] = f"#{tag_query.lstrip('#')}"
                    all_collected.extend(posts)
            except Exception as exc:
                logger.warning("[Reddit Failover] Error collecting hashtag '%s': %s", ht, exc)
            time.sleep(2)

        logger.info("[Reddit Failover] Total posts scraped across hashtags: %d", len(all_collected))

        inserted_count = 0
        if all_collected:
            try:
                conn = _db_connect()
                try:
                    inserted_ids = _insert_db(conn, all_collected)
                    inserted_count = len(inserted_ids)
                    logger.info("[Reddit Failover] [PASS] Inserted %d new hashtag posts into %s.", inserted_count, _table())
                finally:
                    conn.close()
            except Exception as exc:
                logger.error("[Reddit Failover] DB insertion error for hashtags: %s", exc)

            out_file = out_dir / "reddit_posts.json"
            existing = []
            if out_file.exists():
                try:
                    with open(out_file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        if isinstance(data, list):
                            existing = data
                except Exception:
                    existing = []

            seen_urls = {p.get("url") for p in existing if p.get("url")}
            new_records = [p for p in all_collected if p.get("url") not in seen_urls]
            existing.extend(new_records)

            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2, ensure_ascii=False)
            logger.info("[Reddit Failover] Appended %d hashtag records to %s (Total now: %d).", len(new_records), out_file, len(existing))

        duration = time.time() - start_time
        logger.info("[Reddit Failover] [PASS] Hashtag scraper completed in %.1fs. Total scraped: %d, DB inserted: %d.",
                    duration, len(all_collected), inserted_count)

        if db_conn and run_id:
            _log_reddit_pipeline_run_finish(
                db_conn, run_id, t_start, "SUCCESS",
                len(hashtags), len(all_collected), inserted_count,
                "[PASS] Reddit RSS fallback hashtag scraper completed successfully."
            )

        return {
            "status": "SUCCESS",
            "collected": len(all_collected),
            "inserted": inserted_count,
            "duration_sec": round(duration, 2),
        }

    except Exception as exc:
        logger.error("[Reddit Failover] Hashtag fallback execution failed: %s", exc, exc_info=True)
        if db_conn and run_id:
            _log_reddit_pipeline_run_finish(
                db_conn, run_id, t_start, "FAILED",
                len(hashtags), len(all_collected), 0,
                f"Hashtag fallback execution error: {exc}"
            )
        raise
    finally:
        if db_conn:
            try:
                db_conn.close()
            except Exception:
                pass


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Reddit Fallback Scraper")
    parser.add_argument("--mode", choices=["all", "keyword", "hashtag"], default="all", help="Pipelines to execute (default: all)")
    parser.add_argument("--limit-keyword", type=int, default=5, help="Posts per keyword (default: 5)")
    parser.add_argument("--limit-hashtag", type=int, default=5, help="Posts per hashtag (default: 5)")
    parser.add_argument("--max-total-keyword", type=int, default=150, help="Max total keyword posts")
    parser.add_argument("--max-total-hashtag", type=int, default=50, help="Max total hashtag posts")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    @central_run("reddit", "reddit_rss_fallback", target_type="KEYWORD")
    def _exec():
        results = {}
        if args.mode in ("all", "keyword"):
            logger.info("[Reddit Failover] Running Pipeline 1 (Keywords)...")
            res_kw = run_fallback(limit_per_keyword=args.limit_keyword, max_total=args.max_total_keyword)
            results["keywords"] = res_kw

        if args.mode in ("all", "hashtag"):
            logger.info("[Reddit Failover] Running Pipeline 2 (Hashtags)...")
            res_ht = run_hashtag_fallback(limit_per_hashtag=args.limit_hashtag, max_total=args.max_total_hashtag)
            results["hashtags"] = res_ht

        return results

    return _exec()


if __name__ == "__main__":
    main()
