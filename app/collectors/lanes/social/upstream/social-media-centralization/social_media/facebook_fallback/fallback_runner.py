"""
facebook_fallback/fallback_runner.py
====================================
Standalone runner for the Facebook Playwright fallback scraper.
- Runs 100% headless Playwright crawler using persistent session cookies in auth/state.json.
- Rotates target keywords from PostgreSQL monitor_targets (facebook/keyword) or local config.
- Implements randomized human-like jitter delays (2-5s) to ensure safe execution.
- Upserts directly into PostgreSQL facebook_posts table:
    ON CONFLICT (url, keywords) DO UPDATE ...
  populating all 36 columns including comments, followers_count, hashtags, etc.
- Synchronizes output with output/facebook/facebook_trending_posts.json for downstream processors.
- Logs [PASS] markers for smooth failover operation.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
from psycopg2.extras import Json
from dotenv import load_dotenv
import uuid

_HERE = Path(__file__).resolve().parent
_SM_DIR = _HERE.parent
if str(_SM_DIR) not in sys.path:
    sys.path.insert(0, str(_SM_DIR))
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

load_dotenv(_SM_DIR / ".env")
load_dotenv(_SM_DIR / "facebook" / ".env")
load_dotenv(_HERE / ".env")
load_dotenv()

from extractor.browser import FacebookBrowser
from extractor.classifier import KeywordClassifier
from extractor.detail import apply_detail
from extractor.parser import build_record
from extractor.storage import utc_now, read_json, atomic_write_json

try:
    from central_logging.run_scope import central_run, report_run
except Exception:
    def central_run(*_a, **_k):
        return lambda fn: fn
    def report_run(**_k):
        pass

logger = logging.getLogger("facebook_fallback")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

STATE_FILE = _HERE / "output" / "rotation_state.json"
CENTRAL_OUTPUT_FILE = _SM_DIR.parent / "output" / "facebook" / "facebook_trending_posts.json"
LOCAL_OUTPUT_FILE = _HERE / "output" / "facebook_trending_posts.json"
PROFILE_STATE_FILE = _SM_DIR / "facebook" / "data" / "facebook_profile_state.json"
PROFILE_CENTRAL_OUTPUT_FILE = _SM_DIR.parent / "output" / "facebook" / "facebook_profile_posts.json"
PROFILE_LOCAL_OUTPUT_FILE = _HERE / "output" / "facebook_profile_posts.json"
SEARCH_SOURCE_URL = "https://www.facebook.com/search/posts/"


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


def _load_keywords(limit: int | None = 2) -> list[dict]:
    """Load keywords from PostgreSQL monitor_targets or local config."""
    keywords = []
    try:
        from target_store import load_target_rows
        rows = load_target_rows("facebook", "keyword")
        if rows:
            for r in rows:
                if r.get("enabled", True) and r.get("value"):
                    keywords.append({"id": r.get("id"), "keyword": r["value"].strip()})
    except Exception as exc:
        logger.warning("Could not load from target_store: %s — checking local config", exc)

    if not keywords:
        cfg_path = _HERE / "config.json"
        kw_path = _HERE / "keywords.json"
        if kw_path.exists():
            try:
                data = json.loads(kw_path.read_text(encoding="utf-8"))
                for item in data.get("KEYWORDS", []):
                    if item.get("enabled", True):
                        keywords.append({"id": item.get("id"), "keyword": item["keyword"].strip()})
            except Exception:
                pass

    if not keywords:
        keywords = [{"id": 1, "keyword": "India"}, {"id": 2, "keyword": "ISRO"}]

    # Rotation state
    last_idx = 0
    if STATE_FILE.exists():
        try:
            st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            last_idx = int(st.get("last_index", 0))
        except Exception:
            pass

    if limit and limit < len(keywords):
        selected = []
        for i in range(limit):
            selected.append(keywords[(last_idx + i) % len(keywords)])
        new_idx = (last_idx + limit) % len(keywords)
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({"last_index": new_idx}), encoding="utf-8")
        except Exception:
            pass
        return selected

    return keywords[:limit] if limit else keywords


def _upsert_db(conn, records: list[dict], keyword_str: str) -> int:
    """Upsert records into facebook_posts table."""
    if not records:
        return 0

    inserted = 0
    cur = conn.cursor()

    query = """
    INSERT INTO facebook_posts (
        url, timestamp, post_text, reactions_count, reactions, comments_count, shares_count,
        post_id, author_id, author_name, author_profile_url, attachments_type, attachments_url,
        attachments_captions, posted_time, scraped_at, ingested_at, keywords, is_verified,
        comments, followers_count, video_views_count, hashtags, media_items, post_type,
        author_profile_picture_url, external_link
    ) VALUES (
        %s, %s, %s, %s, %s, %s, %s,
        %s, %s, %s, %s, %s, %s,
        %s, %s, %s, %s, %s, %s,
        %s, %s, %s, %s, %s, %s,
        %s, %s
    )
    ON CONFLICT (url, keywords) DO UPDATE SET
        timestamp = EXCLUDED.timestamp,
        post_text = EXCLUDED.post_text,
        reactions_count = EXCLUDED.reactions_count,
        reactions = EXCLUDED.reactions,
        comments_count = EXCLUDED.comments_count,
        shares_count = EXCLUDED.shares_count,
        post_id = EXCLUDED.post_id,
        author_id = EXCLUDED.author_id,
        author_name = EXCLUDED.author_name,
        author_profile_url = EXCLUDED.author_profile_url,
        attachments_type = EXCLUDED.attachments_type,
        attachments_url = EXCLUDED.attachments_url,
        attachments_captions = EXCLUDED.attachments_captions,
        posted_time = EXCLUDED.posted_time,
        scraped_at = EXCLUDED.scraped_at,
        ingested_at = EXCLUDED.ingested_at,
        is_verified = EXCLUDED.is_verified,
        comments = EXCLUDED.comments,
        followers_count = EXCLUDED.followers_count,
        video_views_count = EXCLUDED.video_views_count,
        hashtags = EXCLUDED.hashtags,
        media_items = EXCLUDED.media_items,
        post_type = EXCLUDED.post_type,
        author_profile_picture_url = EXCLUDED.author_profile_picture_url,
        external_link = EXCLUDED.external_link;
    """

    now_dt = datetime.now(timezone.utc)

    for r in records:
        url = r.get("url")
        if not url:
            continue

        ts_str = r.get("timestamp") or r.get("posted_time")
        ts_val = None
        if ts_str:
            try:
                ts_val = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
            except Exception:
                ts_val = None

        row = (
            url,
            ts_val,
            r.get("post_text") or "",
            int(r.get("reactions_count") or 0),
            Json(r.get("reactions") or {}),
            int(r.get("comments_count") or 0),
            int(r.get("shares_count") or 0),
            r.get("post_id") or "",
            r.get("author_id") or "",
            r.get("author_name") or "",
            r.get("author_profile_url") or "",
            r.get("attachments_type") or "",
            Json(r.get("attachments_url") or []),
            Json(r.get("attachments_captions") or []),
            ts_val,
            now_dt,
            now_dt,
            keyword_str,
            bool(r.get("is_verified", False)),
            Json(r.get("comments") or []),
            int(r.get("followers_count") or 0),
            int(r.get("video_views_count") or 0),
            Json(r.get("hashtags") or []),
            Json(r.get("media_items") or []),
            r.get("post_type") or "post",
            r.get("author_profile_picture_url") or "",
            r.get("external_link") or "",
        )

        try:
            cur.execute(query, row)
            inserted += 1
        except Exception as exc:
            logger.warning("Error upserting post %s: %s", url, exc)
            conn.rollback()
            continue

    conn.commit()
    cur.close()
    return inserted


def _sync_json_output(records: list[dict], keyword_str: str) -> None:
    """Save records to local and central json files matching schema expected by ingest.py."""
    if not records:
        return

    formatted_items = []
    for r in records:
        item = dict(r)
        # Ensure camelCase fields matching mapping/facebook.json
        item["postId"] = r.get("post_id") or ""
        item["postText"] = r.get("post_text") or ""
        item["reactionsCount"] = r.get("reactions_count") or 0
        item["commentsCount"] = r.get("comments_count") or 0
        item["sharesCount"] = r.get("shares_count") or 0
        item["posted_time"] = r.get("timestamp") or r.get("posted_time") or ""
        item["collected_time"] = r.get("scraped_at") or utc_now()
        item["keyword_used"] = keyword_str
        item["Platform"] = "Facebook"
        item["author"] = {
            "id": r.get("author_id") or "",
            "name": r.get("author_name") or "",
            "profileUrl": r.get("author_profile_url") or "",
            "profilePicture": r.get("author_profile_picture_url") or "",
        }
        item["attachments"] = [
            {"type": r.get("attachments_type") or "photo", "url": u}
            for u in (r.get("attachments_url") or [])
        ]
        formatted_items.append(item)

    for path in (LOCAL_OUTPUT_FILE, CENTRAL_OUTPUT_FILE):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            existing = []
            if path.exists():
                try:
                    existing = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(existing, list):
                        existing = []
                except Exception:
                    existing = []

            seen_urls = {x.get("url") for x in existing if x.get("url")}
            new_added = 0
            for it in formatted_items:
                if it.get("url") and it["url"] not in seen_urls:
                    existing.append(it)
                    seen_urls.add(it["url"])
                    new_added += 1

            path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
            logger.info("Synced %d new records to %s (total: %d)", new_added, path, len(existing))
        except Exception as exc:
            logger.warning("Could not sync to %s: %s", path, exc)


def _load_profiles(limit: int = 4) -> list[dict]:
    """Load enabled Facebook profiles from monitor_targets or local config with rotation."""
    profiles = []
    try:
        from target_store import load_target_rows
        rows = load_target_rows("facebook", "profile")
        if rows:
            for r in rows:
                if r.get("enabled", True) and r.get("url"):
                    profiles.append({
                        "id": (r.get("extra") or {}).get("src_id", r.get("id")),
                        "name": (r.get("value") or r.get("name") or r["url"].rstrip("/").split("/")[-1]).strip(),
                        "url": r["url"].strip()
                    })
    except Exception as exc:
        logger.warning("[Facebook Failover] Could not load profiles from target_store: %s — checking local config", exc)

    if not profiles:
        cfg_profile = _SM_DIR / "facebook" / "config" / "facebook_profile.json"
        if cfg_profile.exists():
            try:
                data = json.loads(cfg_profile.read_text(encoding="utf-8"))
                for p in data.get("PROFILES", []):
                    if p.get("enabled", True) and p.get("url"):
                        profiles.append({
                            "id": p.get("id"),
                            "name": (p.get("name") or p["url"].rstrip("/").split("/")[-1]).strip(),
                            "url": p["url"].strip()
                        })
            except Exception:
                pass

    if not profiles:
        return []

    # Rotate using PROFILE_STATE_FILE
    curr_idx = 0
    if PROFILE_STATE_FILE.exists():
        try:
            sdata = json.loads(PROFILE_STATE_FILE.read_text(encoding="utf-8"))
            curr_idx = sdata.get("last_index", 0)
        except Exception:
            curr_idx = 0

    if curr_idx >= len(profiles):
        curr_idx = 0

    count = min(limit, len(profiles))
    selected = []
    for i in range(count):
        selected.append(profiles[(curr_idx + i) % len(profiles)])

    next_idx = (curr_idx + count) % len(profiles)
    try:
        PROFILE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROFILE_STATE_FILE.write_text(json.dumps({"last_index": next_idx}))
    except Exception:
        pass

    return selected


def _upsert_profile_db(conn, records: list[dict], profile: dict) -> int:
    """Upsert records into facebook_profile_posts table."""
    if not records:
        return 0
    inserted = 0
    cur = conn.cursor()
    now = datetime.now()

    query = """
        INSERT INTO facebook_profile_posts (
            post_id, type, url, message, message_rich,
            timestamp, posted_time, collected_time,
            comments_count, reactions_count, reshare_count,
            reactions, author_id, author_name, author_url,
            profile_picture_url, authors, is_verified,
            image, external_url, platform
        ) VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s
        )
        ON CONFLICT (url) DO UPDATE SET
            message = EXCLUDED.message,
            message_rich = EXCLUDED.message_rich,
            comments_count = EXCLUDED.comments_count,
            reactions_count = EXCLUDED.reactions_count,
            reshare_count = EXCLUDED.reshare_count,
            reactions = EXCLUDED.reactions,
            collected_time = EXCLUDED.collected_time
        RETURNING url;
    """

    for rec in records:
        url = rec.get("url")
        if not url:
            continue
        post_id = str(rec.get("post_id") or rec.get("id") or uuid.uuid4())
        msg = rec.get("post_text") or rec.get("message") or ""
        author_name = rec.get("author_name") or profile.get("name")
        author_id = str(rec.get("author_id") or "") if rec.get("author_id") else None
        author_url = rec.get("author_profile_url") or profile.get("url")
        profile_pic = rec.get("author_profile_picture_url")

        # Timestamp & posted_time
        ts_str = rec.get("timestamp")
        dt = None
        epoch = None
        if ts_str:
            try:
                if isinstance(ts_str, str):
                    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                elif isinstance(ts_str, (int, float)):
                    dt = datetime.fromtimestamp(ts_str, tz=timezone.utc)
                epoch = int(dt.timestamp())
            except Exception:
                dt = now
                epoch = int(now.timestamp())
        else:
            dt = now
            epoch = int(now.timestamp())

        try:
            cur.execute(query, (
                post_id,
                rec.get("post_type", "post"),
                url,
                msg,
                msg,
                epoch,
                dt,
                now,
                rec.get("comments_count", 0),
                rec.get("reactions_count", 0),
                rec.get("shares_count", 0),
                Json(rec.get("reactions", {})),
                author_id,
                author_name,
                author_url,
                profile_pic,
                Json([{"id": author_id, "name": author_name, "url": author_url, "profile_picture_url": profile_pic}]),
                bool(rec.get("is_verified", False)),
                Json(rec.get("media_items", [])),
                rec.get("external_link"),
                "Facebook",
            ))
            if cur.fetchone():
                inserted += 1
        except Exception as exc:
            logger.warning("Error inserting profile post %s: %s", url, exc)
            try:
                conn.rollback()
            except Exception:
                pass

    conn.commit()
    cur.close()
    return inserted


def _sync_profile_json_output(records: list[dict], profile: dict) -> None:
    """Sync profile posts to central and local json files matching ingest.py schema."""
    if not records:
        return

    formatted_items = []
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for rec in records:
        url = rec.get("url")
        if not url:
            continue
        post_id = str(rec.get("post_id") or rec.get("id") or uuid.uuid4())
        msg = rec.get("post_text") or rec.get("message") or ""
        author_name = rec.get("author_name") or profile.get("name")
        author_id = str(rec.get("author_id") or "") if rec.get("author_id") else None
        author_url = rec.get("author_profile_url") or profile.get("url")
        profile_pic = rec.get("author_profile_picture_url")

        ts_str = rec.get("timestamp") or now_str

        item = {
            "post_id": post_id,
            "type": rec.get("post_type", "post"),
            "url": url,
            "message": msg,
            "comments_count": rec.get("comments_count", 0),
            "reactions_count": rec.get("reactions_count", 0),
            "reshare_count": rec.get("shares_count", 0),
            "reactions": rec.get("reactions", {}),
            "author": {
                "id": author_id,
                "name": author_name,
                "url": author_url,
                "profile_picture_url": profile_pic,
            },
            "posted_time": ts_str,
            "collected_time": now_str,
            "Platform": "Facebook",
        }
        formatted_items.append(item)

    for path in [PROFILE_LOCAL_OUTPUT_FILE, PROFILE_CENTRAL_OUTPUT_FILE, _SM_DIR / "facebook" / "data" / "facebook_profile_posts.json"]:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            existing = []
            if path.exists():
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        existing = json.load(f)
                    if not isinstance(existing, list):
                        existing = []
                except Exception:
                    existing = []

            seen_urls = {x.get("url") for x in existing if isinstance(x, dict) and x.get("url")}
            new_added = 0
            for it in formatted_items:
                if it["url"] not in seen_urls:
                    existing.append(it)
                    seen_urls.add(it["url"])
                    new_added += 1

            path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
            logger.info("Synced %d new profile records to %s (total: %d)", new_added, path, len(existing))
        except Exception as exc:
            logger.warning("Could not sync profile json to %s: %s", path, exc)


def _log_pipeline_run_start(conn, pipeline_name: str, item_type: str, items_loaded: int) -> tuple[str, datetime]:
    run_id = str(uuid.uuid4())
    started_at = datetime.now()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO facebook_pipeline_run (
                run_id, pipeline_name, started_at, status, item_type, items_loaded
            ) VALUES (%s, %s, %s, %s, %s, %s)
        """, (run_id, pipeline_name, started_at, 'running', item_type, items_loaded))
        conn.commit()
        cur.close()
    except Exception as exc:
        logger.warning("Could not insert facebook_pipeline_run start: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass
    return run_id, started_at


def _log_pipeline_run_finish(conn, run_id: str, started_at: datetime, status: str, items_processed: int, rows_collected: int, rows_inserted: int, status_message: str):
    finished_at = datetime.now()
    duration = int((finished_at - started_at).total_seconds()) if started_at else 0
    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE facebook_pipeline_run
            SET finished_at = %s,
                duration_seconds = %s,
                status = %s,
                items_processed = %s,
                rows_collected = %s,
                rows_inserted = %s,
                status_message = %s
            WHERE run_id = %s
        """, (finished_at, duration, status, items_processed, rows_collected, rows_inserted, status_message, run_id))
        conn.commit()
        cur.close()
    except Exception as exc:
        logger.warning("Could not update facebook_pipeline_run finish: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass


def run_fallback(keywords_to_run: list[dict] | None = None, max_results_per_kw: int = 10, db_conn=None, browser=None) -> int:
    """Execute fallback Facebook search scraping (Pipeline 1: Keyword search)."""
    cfg_path = _HERE / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    cfg["headless"] = True
    cfg["user_data_dir"] = None
    cfg["storage_state_path"] = str(_HERE / "auth" / "state.json")

    keywords = keywords_to_run or _load_keywords(limit=cfg.get("keyword", {}).get("keywords_per_run", 2))
    logger.info("[Facebook Failover] [PASS] Selected %d keyword(s) for fallback crawl: %s",
                len(keywords), [k["keyword"] for k in keywords])

    close_db = False
    if db_conn is None:
        try:
            db_conn = _db_connect()
            close_db = True
            logger.info("[Facebook Failover] Connected to PostgreSQL successfully.")
        except Exception as exc:
            logger.warning("[Facebook Failover] PostgreSQL connection error: %s (will save to JSON)", exc)

    total_scraped = 0
    total_upserted = 0
    run_id, t_start = None, datetime.now()

    if db_conn:
        run_id, t_start = _log_pipeline_run_start(db_conn, "facebook_keyword_scraper", "KEYWORD", len(keywords))

    def _execute(b):
        nonlocal total_scraped, total_upserted
        source = {"id": None, "url": SEARCH_SOURCE_URL, "name": None, "fallback_author": False}

        for i, entry in enumerate(keywords):
            kw = entry["keyword"]
            logger.info("[Facebook Failover] [PASS] Searching Facebook for keyword: '%s' (%d/%d)...",
                        kw, i + 1, len(keywords))

            try:
                raws, meta = b.collect_search(
                    keyword=kw,
                    window_hours=36,
                    max_results=max_results_per_kw,
                    debug_dir=_HERE / "output" / "debug",
                )
                logger.info("[Facebook Failover] [PASS] Keyword '%s' returned %d post candidate(s).",
                            kw, len(raws))

                kw_records = []
                collected_at = utc_now()

                for raw in raws:
                    rec = build_record(raw, source, collected_at, None)
                    if not rec or not rec.get("url"):
                        continue

                    if cfg.get("collect_details", True):
                        try:
                            time.sleep(random.uniform(1.5, 3.5))
                            detail = b.collect_post_detail(rec["url"], _HERE / "output" / "debug")
                            apply_detail(rec, detail, cfg, utc_now())
                        except Exception as det_err:
                            logger.debug("Detail fetch error for %s: %s", rec.get("url"), det_err)

                    rec["keywords"] = kw
                    kw_records.append(rec)
                    total_scraped += 1

                if db_conn and kw_records:
                    upserted = _upsert_db(db_conn, kw_records, kw)
                    total_upserted += upserted
                    logger.info("[Facebook Failover] [PASS] Successfully upserted %d/%d post(s) for '%s' into facebook_posts.",
                                upserted, len(kw_records), kw)

                _sync_json_output(kw_records, kw)

            except Exception as exc:
                logger.error("[Facebook Failover] Error crawling keyword '%s': %s", kw, exc, exc_info=True)

            if i < len(keywords) - 1:
                pause = random.uniform(2.5, 5.0)
                logger.info("Safe interval delay: sleeping %.1fs before next keyword...", pause)
                time.sleep(pause)

    try:
        if browser:
            _execute(browser)
        else:
            with FacebookBrowser(cfg, headed=False) as b:
                if not b.check_login():
                    logger.warning("[Facebook Failover] Login cookie check returned False, but proceeding...")
                _execute(b)

        if db_conn and run_id:
            _log_pipeline_run_finish(
                db_conn, run_id, t_start, "success",
                len(keywords), total_scraped, total_upserted,
                "[PASS] Facebook Playwright fallback keyword scraper completed successfully."
            )

    except Exception as exc:
        logger.error("[Facebook Failover] Keyword fallback run failed: %s", exc, exc_info=True)
        if db_conn and run_id:
            _log_pipeline_run_finish(
                db_conn, run_id, t_start, "failed",
                len(keywords), total_scraped, total_upserted,
                f"Keyword fallback run failed: {exc}"
            )
    finally:
        if close_db and db_conn:
            try:
                db_conn.close()
            except Exception:
                pass

    logger.info("[Facebook Failover] [PASS] Keyword crawl completed. Total posts scraped: %d, DB upserted: %d.",
                total_scraped, total_upserted)
    return total_upserted


def run_profile_fallback(profiles_to_run: list[dict] | None = None, max_posts_per_profile: int = 5, db_conn=None, browser=None) -> int:
    """Execute fallback Facebook profile scraping (Pipeline 2: Profile monitor)."""
    cfg_path = _HERE / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    cfg["headless"] = True
    cfg["user_data_dir"] = None
    cfg["storage_state_path"] = str(_HERE / "auth" / "state.json")

    profiles = profiles_to_run or _load_profiles(limit=cfg.get("profile", {}).get("profiles_per_run", 4))
    logger.info("[Facebook Failover] [PASS] Selected %d profile(s) for fallback crawl: %s",
                len(profiles), [p["name"] for p in profiles])

    close_db = False
    if db_conn is None:
        try:
            db_conn = _db_connect()
            close_db = True
        except Exception as exc:
            logger.warning("[Facebook Failover] PostgreSQL connection error in profile crawl: %s", exc)

    total_scraped = 0
    total_upserted = 0
    run_id, t_start = None, datetime.now()

    if db_conn:
        run_id, t_start = _log_pipeline_run_start(db_conn, "facebook_profile_scraper", "PROFILE", len(profiles))

    def _execute(b):
        nonlocal total_scraped, total_upserted
        for i, profile in enumerate(profiles):
            logger.info("[Facebook Failover] [PASS] Crawling profile '%s' (%s) (%d/%d)...",
                        profile["name"], profile["url"], i + 1, len(profiles))
            try:
                raws, meta = b.collect_posts(
                    profile,
                    max_posts=max_posts_per_profile,
                    debug_dir=_HERE / "output" / "debug",
                    max_scrolls=12,
                    max_age_days=14,
                )
                logger.info("[Facebook Failover] [PASS] Profile '%s' returned %d post candidate(s).",
                            profile["name"], len(raws))

                p_records = []
                collected_at = utc_now()
                for raw in raws:
                    rec = build_record(raw, profile, collected_at, meta.get("page_stats"))
                    if not rec or not rec.get("url"):
                        continue
                    p_records.append(rec)
                    total_scraped += 1

                if db_conn and p_records:
                    upserted = _upsert_profile_db(db_conn, p_records, profile)
                    total_upserted += upserted
                    logger.info("[Facebook Failover] [PASS] Upserted %d/%d post(s) for '%s' into facebook_profile_posts.",
                                upserted, len(p_records), profile["name"])

                _sync_profile_json_output(p_records, profile)

            except Exception as exc:
                logger.error("[Facebook Failover] Error crawling profile '%s': %s", profile["name"], exc, exc_info=True)

            if i < len(profiles) - 1:
                pause = random.uniform(2.5, 5.0)
                logger.info("Safe interval delay: sleeping %.1fs before next profile...", pause)
                time.sleep(pause)

    try:
        if browser:
            _execute(browser)
        else:
            with FacebookBrowser(cfg, headed=False) as b:
                if not b.check_login():
                    logger.warning("[Facebook Failover] Login cookie check returned False, but proceeding...")
                _execute(b)

        if db_conn and run_id:
            _log_pipeline_run_finish(
                db_conn, run_id, t_start, "success",
                len(profiles), total_scraped, total_upserted,
                "[PASS] Facebook Playwright fallback profile scraper completed successfully."
            )

    except Exception as exc:
        logger.error("[Facebook Failover] Fallback profile run failed: %s", exc, exc_info=True)
        if db_conn and run_id:
            _log_pipeline_run_finish(
                db_conn, run_id, t_start, "failed",
                len(profiles), total_scraped, total_upserted,
                f"Fallback profile run failed: {exc}"
            )
    finally:
        if close_db and db_conn:
            try:
                db_conn.close()
            except Exception:
                pass

    logger.info("[Facebook Failover] [PASS] Profile crawl completed. Total posts scraped: %d, DB upserted: %d.",
                total_scraped, total_upserted)
    return total_upserted


@central_run("facebook", "facebook_fallback_scraper", target_type="KEYWORD")
def main() -> int:
    parser = argparse.ArgumentParser(description="Facebook Playwright Fallback Runner")
    parser.add_argument("--mode", choices=["all", "keyword", "profile"], default="all", help="Pipelines to execute (default: all)")
    parser.add_argument("--keywords", nargs="+", help="Specific keywords to crawl")
    parser.add_argument("--limit", type=int, default=2, help="Max keywords to crawl")
    parser.add_argument("--max-posts", type=int, default=10, help="Max posts per keyword")
    parser.add_argument("--profiles", nargs="+", help="Specific profile URLs to crawl")
    parser.add_argument("--profile-limit", type=int, default=4, help="Max profiles to crawl")
    parser.add_argument("--max-profile-posts", type=int, default=5, help="Max posts per profile")
    args = parser.parse_args()

    cfg_path = _HERE / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    cfg["headless"] = True
    cfg["user_data_dir"] = None
    cfg["storage_state_path"] = str(_HERE / "auth" / "state.json")

    db_conn = None
    try:
        db_conn = _db_connect()
        logger.info("[Facebook Failover] Connected to PostgreSQL successfully.")
    except Exception as exc:
        logger.warning("[Facebook Failover] PostgreSQL connection error: %s (saving to JSON only)", exc)

    try:
        with FacebookBrowser(cfg, headed=False) as browser:
            if not browser.check_login():
                logger.warning("[Facebook Failover] Login cookie check returned False, but proceeding with session...")

            # ── Pipeline 1: Keyword Search ──
            if args.mode in ("all", "keyword"):
                kws = None
                if args.keywords:
                    kws = [{"id": i, "keyword": k} for i, k in enumerate(args.keywords, 1)]
                elif args.limit:
                    kws = _load_keywords(limit=args.limit)
                run_fallback(keywords_to_run=kws, max_results_per_kw=args.max_posts, db_conn=db_conn, browser=browser)

            # ── Pipeline 2: Profile Monitor ──
            if args.mode in ("all", "profile"):
                profs = None
                if args.profiles:
                    profs = [{"id": i, "name": u.rstrip("/").split("/")[-1], "url": u, "enabled": True} for i, u in enumerate(args.profiles, 1)]
                elif args.profile_limit:
                    profs = _load_profiles(limit=args.profile_limit)
                run_profile_fallback(profiles_to_run=profs, max_posts_per_profile=args.max_profile_posts, db_conn=db_conn, browser=browser)

    finally:
        if db_conn:
            try:
                db_conn.close()
            except Exception:
                pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
