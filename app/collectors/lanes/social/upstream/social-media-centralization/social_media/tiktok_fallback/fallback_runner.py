"""
tiktok_fallback/fallback_runner.py
==================================
Standalone runner for the TikTok Playwright fallback scraper.
- Runs headless Playwright scraper against target keywords.
- Loads keywords dynamically from target_store (with local config fallback).
- Deduplicates using local seen_ids and DB post_id.
- Upserts directly into PostgreSQL tiktok_posts table:
    ON CONFLICT (post_id) DO UPDATE ...
  including hashtags and keyword_group.
- Syncs with output/tiktok/tiktok_posts.json for pipeline consistency.
- Logs [PASS] markers for smooth failover operation.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import uuid

import psycopg2
from psycopg2.extras import Json, execute_values
from dotenv import load_dotenv

_HERE = Path(__file__).resolve().parent
_SM_DIR = _HERE.parent
if str(_SM_DIR) not in sys.path:
    sys.path.insert(0, str(_SM_DIR))
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

load_dotenv(_SM_DIR / ".env")
load_dotenv(_SM_DIR / "tiktok" / ".env")
load_dotenv(_HERE / ".env")
load_dotenv()

from scraper import to_record, load_seen, save_seen
from scraper_browser import collect_retry, canonical_url

try:
    from central_logging.run_scope import central_run, report_run
except Exception:
    def central_run(*_a, **_k):
        return lambda fn: fn
    def report_run(**_k):
        pass

logger = logging.getLogger("tiktok_fallback")

INSERT_COLUMNS = [
    "post_id", "keyword", "create_time", "create_time_local", "collected_at",
    "desc", "author_username", "author_nickname", "author_followers", "play_count",
    "digg_count", "comment_count", "share_count", "collect_count", "music_title",
    "music_author", "video_url", "region", "share_url", "desc_language",
    "author_uid", "author_following_count", "author_verification_type", "author_signature",
    "author_region", "download_count", "forward_count", "repost_count", "is_delete",
    "is_prohibited", "private_status", "allow_comment", "allow_share", "hashtags",
    "keyword_group"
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


def _load_keywords(limit: int = None) -> list[tuple[str, str]]:
    """Return list of (group, keyword) tuples."""
    pairs = []
    try:
        from target_store import load_target_rows
        rows = load_target_rows("tiktok", "keyword")
        if rows:
            for r in rows:
                if r.get("enabled", True) and r.get("value"):
                    pairs.append((r.get("group_name") or "general", r["value"].strip()))
    except Exception as exc:
        logger.warning("Could not load from target_store: %s — checking local config", exc)

    if not pairs:
        kw_file = _HERE / "keywords.json"
        if kw_file.exists():
            try:
                data = json.loads(kw_file.read_text(encoding="utf-8-sig"))
                for group, kws in data.items():
                    for kw in kws:
                        pairs.append((group, kw.strip()))
            except Exception as exc:
                logger.warning("Could not load from %s: %s", kw_file, exc)

    if not pairs:
        pairs = [("general", "isro"), ("defence", "indian army"), ("general", "drdo")]

    if limit:
        pairs = pairs[:limit]
    return pairs


def _insert_db(conn, records: list[dict]) -> int:
    """Upsert records into tiktok_posts table."""
    if not records:
        return 0

    values = []
    for r in records:
        # Handle verification type (int or None)
        v_type = r.get("author_verification_type")
        if isinstance(v_type, str):
            v_type_int = 1 if "verified" in v_type.lower() else 0
        elif isinstance(v_type, int):
            v_type_int = v_type
        else:
            v_type_int = None

        # Convert create_time to int
        ts = r.get("created_ts")
        if ts is None:
            try:
                ts = int(datetime.fromisoformat(r["create_time"]).timestamp())
            except Exception:
                ts = None

        # Handle private_status (int or boolean)
        priv = r.get("private_status")
        if isinstance(priv, bool):
            priv_int = 1 if priv else 0
        elif isinstance(priv, int):
            priv_int = priv
        else:
            priv_int = None

        row = (
            str(r.get("post_id")),
            r.get("keyword"),
            ts,
            r.get("create_time_local"),
            r.get("collected_at"),
            r.get("desc"),
            (r.get("author_username") or "")[:255] or None,
            (r.get("author_nickname") or "")[:255] or None,
            r.get("author_followers"),
            r.get("play_count"),
            r.get("digg_count"),
            r.get("comment_count"),
            r.get("share_count"),
            r.get("collect_count"),
            r.get("music_title"),
            r.get("music_author"),
            r.get("video_url"),
            (r.get("region") or "")[:10] or None,
            r.get("share_url"),
            (r.get("desc_language") or "")[:10] or None,
            (str(r.get("author_uid") or "") or None),
            r.get("author_following_count"),
            v_type_int,
            r.get("author_signature"),
            (r.get("author_region") or "")[:10] or None,
            r.get("download_count"),
            r.get("forward_count"),
            r.get("repost_count"),
            r.get("is_delete"),
            r.get("is_prohibited"),
            priv_int,
            r.get("allow_comment"),
            r.get("allow_share"),
            Json(r.get("hashtags") or []),
            r.get("group") or r.get("keyword_group"),
        )
        values.append(row)

    cols_str = ", ".join(f'"{col}"' for col in INSERT_COLUMNS)
    update_parts = [f'"{col}" = EXCLUDED."{col}"' for col in INSERT_COLUMNS if col != "post_id"]
    update_str = ", ".join(update_parts)

    query = f"""
    INSERT INTO tiktok_posts ({cols_str})
    VALUES %s
    ON CONFLICT (post_id) DO UPDATE SET
    {update_str}
    RETURNING post_id
    """

    with conn.cursor() as cur:
        inserted = execute_values(cur, query, values, fetch=True)
        conn.commit()
        return len(inserted)


def _log_tiktok_pipeline_run_start(conn, items_loaded: int) -> tuple[str, datetime]:
    run_id = str(uuid.uuid4())
    started_at = datetime.now()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO tiktok_pipeline_run (run_id, pipeline_name, item_type, started_at, status, items_enabled_total)
            VALUES (%s, %s, %s, %s, %s, %s);
        """, (run_id, "tiktok_keyword_scraper", "KEYWORD", started_at, "running", items_loaded))
        conn.commit()
        cur.close()
    except Exception as exc:
        logger.warning("Could not insert tiktok_pipeline_run start: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass
    return run_id, started_at


def _log_tiktok_pipeline_run_finish(conn, run_id: str, started_at: datetime, status: str, items_processed: int, rows_collected: int, rows_inserted: int, status_message: str):
    finished_at = datetime.now()
    duration = int((finished_at - started_at).total_seconds()) if started_at else 0
    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE tiktok_pipeline_run
            SET finished_at = %s,
                duration_seconds = %s,
                status = %s,
                items_processed = %s,
                posts_new = %s,
                status_message = %s
            WHERE run_id = %s;
        """, (finished_at, duration, status, items_processed, rows_inserted, status_message, run_id))
        conn.commit()
        cur.close()
    except Exception as exc:
        logger.warning("Could not update tiktok_pipeline_run finish: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass


async def run_fallback_async(limit_keywords: int = None, hours: int = 24, headless: bool = True) -> dict:
    from playwright.async_api import async_playwright
    import urllib.parse
    import re

    start_time = time.time()
    logger.info("[TikTok Fallback] [PASS] Initializing TikTok Playwright fallback scraper (headless=%s)...", headless)

    pairs = _load_keywords(limit=limit_keywords)
    logger.info("[TikTok Fallback] Loaded %d target keywords.", len(pairs))

    profile_dir = _HERE / "data" / "browser_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    seen = load_seen()
    all_new_records = []
    out_dir = _SM_DIR / "output" / "tiktok"
    out_dir.mkdir(parents=True, exist_ok=True)

    cutoff = int((datetime.now(timezone.utc).timestamp()) - (hours * 3600))

    db_conn = None
    run_id, t_start = None, datetime.now()
    try:
        db_conn = _db_connect()
        run_id, t_start = _log_tiktok_pipeline_run_start(db_conn, len(pairs))
    except Exception as exc:
        logger.warning("Could not connect to DB for run logging: %s", exc)

    try:
        async with async_playwright() as p:
            ctx = await p.chromium.launch_persistent_context(
                str(profile_dir),
                headless=headless,
                chromium_sandbox=True,
                ignore_default_args=["--enable-automation"],
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                viewport={"width": 1280, "height": 900},
            )

            try:
                for idx, (group, kw) in enumerate(pairs, 1):
                    logger.info("[%d/%d] Collecting TikTok posts for (%s) '%s'", idx, len(pairs), group, kw)
                    encoded = urllib.parse.quote(kw)
                    url = f"https://www.tiktok.com/search/video?q={encoded}"

                    try:
                        items = await collect_retry(ctx, url, allow_wait=not headless)
                    except Exception as exc:
                        logger.warning("[TikTok Fallback] Scrape error for '%s': %s", kw, exc)
                        items = []

                    if not items:
                        tag = re.sub(r"[^a-z0-9]", "", kw.lower())
                        if tag:
                            try:
                                items = await collect_retry(ctx, f"https://www.tiktok.com/tag/{tag}", allow_wait=not headless)
                            except Exception:
                                items = []

                    logger.info("[TikTok Fallback] Captured %d raw items for '%s'", len(items), kw)
                    kw_records = []
                    for d in items:
                        try:
                            rec = to_record(d, group, kw)
                            rec["keyword_group"] = group
                            pid = str(rec["post_id"])
                            if pid not in seen and rec.get("created_ts", 0) >= cutoff:
                                kw_records.append(rec)
                                seen.add(pid)
                        except Exception as e:
                            continue

                    all_new_records.extend(kw_records)
                    logger.info("[TikTok Fallback] Kept %d fresh, non-duplicate posts for '%s'", len(kw_records), kw)
                    await asyncio.sleep(2)
            finally:
                await ctx.close()

        save_seen(seen)

        # Upsert into PostgreSQL
        db_inserted = 0
        if all_new_records:
            try:
                conn = _db_connect()
                try:
                    db_inserted = _insert_db(conn, all_new_records)
                    logger.info("[TikTok Fallback] [PASS] Upserted %d records into tiktok_posts.", db_inserted)
                finally:
                    conn.close()
            except Exception as exc:
                logger.error("[TikTok Fallback] DB upsert failed: %s", exc)

            # Append to output/tiktok/tiktok_posts.json
            out_file = out_dir / "tiktok_posts.json"
            existing = []
            if out_file.exists():
                try:
                    with open(out_file, "r", encoding="utf-8") as f:
                        existing = json.load(f)
                    if not isinstance(existing, list):
                        existing = []
                except Exception:
                    existing = []

            seen_pids = {str(r.get("post_id")) for r in existing if r.get("post_id")}
            for r in all_new_records:
                if str(r.get("post_id")) not in seen_pids:
                    existing.append(r)
                    seen_pids.add(str(r.get("post_id")))

            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2, ensure_ascii=False)
            logger.info("[TikTok Fallback] Synced %d total records in %s", len(existing), out_file)

        duration = time.time() - start_time
        logger.info("[TikTok Fallback] [PASS] Completed in %.1fs. Total new: %d, DB inserted: %d.",
                    duration, len(all_new_records), db_inserted)

        if db_conn and run_id:
            _log_tiktok_pipeline_run_finish(
                db_conn, run_id, t_start, "success",
                len(pairs), len(all_new_records), db_inserted,
                "[PASS] TikTok Playwright fallback scraper completed successfully."
            )

        return {
            "status": "SUCCESS",
            "new_posts": len(all_new_records),
            "db_inserted": db_inserted,
            "duration_sec": round(duration, 2),
        }

    except Exception as exc:
        logger.error("[TikTok Fallback] Fallback execution failed: %s", exc, exc_info=True)
        if db_conn and run_id:
            _log_tiktok_pipeline_run_finish(
                db_conn, run_id, t_start, "failed",
                len(pairs), len(all_new_records), 0,
                f"Fallback execution error: {exc}"
            )
        raise
    finally:
        if db_conn:
            try:
                db_conn.close()
            except Exception:
                pass


@central_run("tiktok", "tiktok_fallback_scraper", target_type="KEYWORD")
def run_fallback(limit_keywords: int = None, hours: int = 24, headless: bool = True) -> dict:
    return asyncio.run(run_fallback_async(limit_keywords=limit_keywords, hours=hours, headless=headless))


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    res = run_fallback(limit_keywords=1, hours=48, headless=True)
    print("Fallback result:", res)
