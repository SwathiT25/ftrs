"""
reddit/reddit_data.py
=====================
Reddit scraper via the EnsembleData keyword-search API.

- last-24-hour filter
- dedupe against the DB (a post is never stored twice)
- max MAX_POSTS_PER_RUN posts per run, across ALL keywords
- most popular (trending / famous) posts win the slots
- output mapped to the RSS schema and stored in the Reddit posts table:
    id, platform, title, body, url, author, source, keyword,
    published, collected_at

Called by main.py:  run(output_folder, logger)
"""

import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import requests
from dotenv import load_dotenv
from psycopg2.extras import execute_values

_HERE = Path(__file__).resolve().parent
import sys
if str(_HERE.parent) not in sys.path:      # social_media/ -> target_store, central_logging
    sys.path.append(str(_HERE.parent))
load_dotenv(_HERE.parent / ".env")
load_dotenv()

from target_store import load_target_rows

try:  # central pipeline logging is fail-open: the scraper must run without it
    from central_logging.run_scope import central_run, report_run
except ImportError:  # pragma: no cover
    def central_run(*_a, **_k):
        return lambda fn: fn

    def report_run(*_a, **_k):
        return None

API_URL = "https://ensembledata.com/apis/reddit/keyword/search"

PLATFORM = "reddit_ensembledata"
SOURCE = "reddit_search_ensembledata"

RSS_FIELDS = [
    "id", "platform", "title", "body", "url", "author",
    "source", "keyword", "published", "collected_at",
]

DEFAULTS = {
    "max_posts_per_run": 500,    # across ALL keywords
    "keywords_per_run": 60,      # rotate batch of keywords so each run stays <15 min
    "recency_hours": 24,         # only posts from the last 24 hours
    "posts_per_keyword": 25,     # cap fetched per keyword
    "sort": "top",               # most upvoted = trending / famous
    "period": "day",             # API time window
    "oversample": 3,             # stop calling the API at 3x the post limit
    "keyword_delay": 1,
    "page_delay": 1,
}


class DailyLimitReached(Exception):
    """EnsembleData returned HTTP 495 (daily allowance exhausted)."""


# ── CONFIG ────────────────────────────────────────────────────
def _load_config() -> dict:
    # settings only (ensembledata block); targets are in monitor_targets
    with open(_HERE / "config.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _settings(config: dict) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(config.get("ensembledata", {}))
    return cfg


def _keywords(config: dict) -> list:
    """Return [(group, keyword), ...] with priority keywords first.

    Keywords are read from monitor_targets (reddit/keyword, group_name=group).
    config.json -> "ensembledata" -> "priority_keywords" run first.
    """
    ens = config.get("ensembledata", {})

    # Keywords come from public.monitor_targets (platform=reddit, type=keyword,
    # group_name = keyword group); TargetStoreError propagates (fail closed).
    pairs = [(r["group_name"] or "general", str(r["value"]).strip())
             for r in load_target_rows("reddit", "keyword")]

    seen, unique = set(), []
    for group, kw in pairs:
        if kw and kw.lower() not in seen:
            seen.add(kw.lower())
            unique.append((group, kw))

    priority = {str(k).lower() for k in ens.get("priority_keywords", [])}
    unique.sort(key=lambda p: 0 if p[1].lower() in priority else 1)  # stable
    return unique


# ── ENSEMBLEDATA ──────────────────────────────────────────────
def _fetch_keyword(session, token, keyword, cfg, logger) -> list:
    """Fetch up to cfg['posts_per_keyword'] raw posts for one keyword."""
    results, cursor, retries = [], "", 0

    while len(results) < cfg["posts_per_keyword"]:
        params = {
            "name": keyword,
            "sort": cfg["sort"],
            "period": cfg["period"],
            "cursor": cursor,
            "token": token,
        }
        try:
            resp = session.get(API_URL, params=params, timeout=30)
        except requests.RequestException as exc:
            logger.warning("Request failed for %r: %s", keyword, exc)
            break

        if resp.status_code == 495:
            logger.error("HTTP 495 - EnsembleData daily limit reached. Stopping API calls.")
            raise DailyLimitReached
        if resp.status_code == 401:
            raise RuntimeError("EnsembleData authentication failed (HTTP 401) - check the token.")
        if resp.status_code == 429:
            retries += 1
            if retries > 3:
                logger.warning("HTTP 429 for %r - giving up on this keyword.", keyword)
                break
            logger.warning("HTTP 429 for %r - waiting 10s (retry %d/3).", keyword, retries)
            time.sleep(10)
            continue
        if resp.status_code != 200:
            logger.warning("HTTP %s for %r: %s", resp.status_code, keyword, resp.text[:300])
            break

        try:
            payload = resp.json()
        except ValueError:
            logger.warning("Invalid JSON for %r.", keyword)
            break

        data = payload.get("data", payload)
        posts = data.get("posts", []) if isinstance(data, dict) else []
        if not posts:
            break

        results.extend(posts)

        next_cursor = data.get("nextCursor") or data.get("next_cursor") or ""
        if not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
        time.sleep(cfg["page_delay"])

    return results[: cfg["posts_per_keyword"]]


def _normalize(item: dict, keyword: str):
    """EnsembleData item -> RSS-schema dict (+ internal _score / _created)."""
    d = item.get("data") if isinstance(item.get("data"), dict) else item

    raw_name, raw_id = str(d.get("name") or ""), str(d.get("id") or "")
    if raw_name.startswith("t3_"):
        post_id = raw_name
    elif raw_id:
        post_id = "t3_" + raw_id
    else:
        return None

    created = d.get("created_utc", d.get("createdUtc", d.get("created")))
    try:
        created_dt = datetime.fromtimestamp(float(created), tz=timezone.utc)
    except (TypeError, ValueError):
        return None  # no usable date -> cannot apply the 24h filter

    permalink = str(d.get("permalink") or "")
    url = str(d.get("url") or d.get("url_overridden_by_dest") or "")
    if not url and permalink:
        url = permalink if permalink.startswith("http") else "https://www.reddit.com" + permalink

    author = str(d.get("author") or "")
    if author and not author.startswith("/u/"):
        author = f"/u/{author}"

    score = int(d.get("score") or d.get("ups") or 0)
    comments = int(d.get("num_comments") or 0)

    return {
        "id": post_id,
        "platform": PLATFORM,
        "title": str(d.get("title") or ""),
        "body": str(d.get("selftext") or "")[:5000],
        "url": url,
        "author": author,
        "source": SOURCE,
        "keyword": keyword,
        "published": created_dt.isoformat(),
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "_created": created_dt,
        "_score": score + 2 * comments,
    }


# ── DATABASE ──────────────────────────────────────────────────
def _db_connect():
    return psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", 5432)),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=15,
    )


def _table() -> str:
    return os.environ.get("REDDIT_TABLE", "reddit_posts")


def _ensure_table(conn):
    with conn.cursor() as cur:
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS {_table()} (
                id           TEXT PRIMARY KEY,
                platform     TEXT,
                title        TEXT,
                body         TEXT,
                url          TEXT,
                author       TEXT,
                source       TEXT,
                keyword      TEXT,
                published    TIMESTAMPTZ,
                collected_at TIMESTAMPTZ
            )
        """)
    conn.commit()


def _existing_ids(conn, ids: list) -> set:
    if not ids:
        return set()
    with conn.cursor() as cur:
        cur.execute(f"SELECT id FROM {_table()} WHERE id = ANY(%s)", (ids,))
        return {r[0] for r in cur.fetchall()}


def _insert(conn, rows: list) -> list:
    """Insert rows; returns the ids that were really inserted."""
    if not rows:
        return []
    values = [tuple(r[f] for f in RSS_FIELDS) for r in rows]
    with conn.cursor() as cur:
        inserted = execute_values(
            cur,
            f"INSERT INTO {_table()} ({', '.join(RSS_FIELDS)}) VALUES %s "
            f"ON CONFLICT DO NOTHING RETURNING id",
            values,
            fetch=True,
        )
    conn.commit()
    return [r[0] for r in inserted]


def _log_pipeline_run(conn, status, started_at, finished_at, items_loaded=0, items_processed=0, rows_collected=0, rows_inserted=0, warnings=0, errors=0, status_message=None, logger=None):
    """Record one run in reddit_pipeline_runs (read by the dashboard + alert emails)."""
    duration = max(int((finished_at - started_at).total_seconds()), 0)
    duplicates = max(rows_collected - rows_inserted, 0)
    report_run(status=status, targets_loaded=items_loaded,
               targets_processed=(0 if str(status).upper() == "FAILED" else items_loaded),
               items_processed=rows_collected, items_saved=rows_inserted,
               duplicates=duplicates, errors=errors, message=status_message)
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO reddit_pipeline_runs (
                    run_id, pipeline_name, item_type, started_at, finished_at,
                    duration_seconds, status, items_loaded, items_processed,
                    rows_collected, rows_inserted, duplicates_skipped, warnings, errors, status_message
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                str(uuid.uuid4()), "reddit_keyword_scraper", "KEYWORD", started_at, finished_at,
                duration, status, items_loaded, items_processed, rows_collected, rows_inserted,
                duplicates, warnings, errors, status_message
            ))
            conn.commit()
    except Exception:
        conn.rollback()
        try:  # older table without the status_message column
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO reddit_pipeline_runs (
                        run_id, pipeline_name, item_type, started_at, finished_at,
                        duration_seconds, status, items_loaded, items_processed,
                        rows_collected, rows_inserted, duplicates_skipped, warnings, errors
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    str(uuid.uuid4()), "reddit_keyword_scraper", "KEYWORD", started_at, finished_at,
                    duration, status, items_loaded, items_processed, rows_collected, rows_inserted,
                    duplicates, warnings, errors
                ))
                conn.commit()
        except Exception as exc:
            conn.rollback()
            if logger:
                logger.warning("Could not record the run in reddit_pipeline_runs: %s", exc)


# ── PUBLIC ENTRY POINT ────────────────────────────────────────
@central_run("reddit", "reddit_keyword_scraper", target_type="KEYWORD")
def run(output_folder: str, logger: logging.Logger = None) -> None:
    """
    Called by main.py.
    Stores new posts in the DB and appends them to output/reddit/reddit_posts.json
    """
    if logger is None:
        logger = logging.getLogger(__name__)

    run_started_at = datetime.now(timezone.utc)
    output_path = Path(output_folder)
    output_path.mkdir(parents=True, exist_ok=True)

    token = os.environ.get("ENSEMBLEDATA_TOKEN", "").strip()
    if not token:
        raise RuntimeError("ENSEMBLEDATA_TOKEN is not set in .env")

    config = _load_config()
    cfg = _settings(config)
    all_keywords = _keywords(config)
    if not all_keywords:
        raise RuntimeError("No keywords found (public.monitor_targets reddit/keyword)")

    kw_per_run = int(os.environ.get("REDDIT_KEYWORDS_PER_RUN") or cfg.get("keywords_per_run", 0) or 0)
    batch_state_file = _HERE / "keyword_batch_state.json"
    kw_offset = 0
    if kw_per_run > 0 and len(all_keywords) > kw_per_run:
        try:
            st = json.loads(batch_state_file.read_text(encoding="utf-8"))
            kw_offset = int(st.get("offset", 0)) % len(all_keywords)
        except Exception:
            kw_offset = 0
        keywords = [all_keywords[(kw_offset + idx) % len(all_keywords)] for idx in range(kw_per_run)]
        logger.info("[BATCH] Reddit keyword rotation: %d/%d keywords (offset=%d)",
                    len(keywords), len(all_keywords), kw_offset)
    else:
        keywords = all_keywords

    cutoff = datetime.now(timezone.utc) - timedelta(hours=cfg["recency_hours"])
    limit = int(cfg["max_posts_per_run"])
    logger.info("Keywords=%d | last %sh | max %d posts/run | sort=%s period=%s",
                len(keywords), cfg["recency_hours"], limit, cfg["sort"], cfg["period"])

    candidates, stale, limit_hit = {}, 0, False
    attempted = 0
    session = requests.Session()
    session.headers.update({"User-Agent": "reddit-keyword-scraper/2.0"})

    try:
        for i, (group, keyword) in enumerate(keywords, 1):
            try:
                items = _fetch_keyword(session, token, keyword, cfg, logger)
            except DailyLimitReached:
                limit_hit = True
                break
            attempted = i

            kept = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                rec = _normalize(item, keyword)
                if rec is None:
                    continue
                if rec["_created"] < cutoff:       # 24h filter
                    stale += 1
                    continue
                if rec["id"] in candidates:        # same post from another keyword
                    continue
                candidates[rec["id"]] = rec
                kept += 1

            logger.info("[%d/%d] %r -> %d fetched, %d within %sh (candidates=%d)",
                        i, len(keywords), keyword, len(items), kept,
                        cfg["recency_hours"], len(candidates))

            if len(candidates) >= limit * cfg["oversample"]:
                logger.info("Enough candidates (>= %dx limit) - skipping remaining keywords.",
                            cfg["oversample"])
                break
            time.sleep(cfg["keyword_delay"])
    finally:
        session.close()
        if kw_per_run > 0 and len(all_keywords) > kw_per_run and attempted > 0:
            next_offset = (kw_offset + attempted) % len(all_keywords)
            try:
                batch_state_file.write_text(json.dumps({
                    "offset": next_offset,
                    "total_keywords": len(all_keywords),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }, indent=2), encoding="utf-8")
                logger.info("[BATCH] Reddit cursor advanced: %d -> %d (total=%d)",
                            kw_offset, next_offset, len(all_keywords))
            except Exception as exc:
                logger.warning("Could not save Reddit batch state: %s", exc)

    logger.info("Candidates=%d | older than %sh=%d | limit_hit=%s",
                len(candidates), cfg["recency_hours"], stale, limit_hit)

    if not candidates:
        logger.info("Nothing new to store.")
        try:
            conn = _db_connect()
            try:
                status = "FAILED" if limit_hit else "SUCCESS"
                status_msg = "Daily limit reached: EnsembleData HTTP 495 daily allowance exhausted." if limit_hit else "Run completed: no new posts found."
                _log_pipeline_run(conn, status, run_started_at, datetime.now(timezone.utc), len(keywords), 0, 0, 0, 0, 1 if limit_hit else 0, status_msg, logger)
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Could not record the run in reddit_pipeline_runs: %s", exc)
        return

    # ── dedupe against the DB, rank by popularity, cap at the limit ──
    conn = _db_connect()
    try:
        _ensure_table(conn)
        known = _existing_ids(conn, list(candidates))
        fresh = [r for rid, r in candidates.items() if rid not in known]
        logger.info("Already in DB: %d | new: %d", len(known), len(fresh))

        fresh.sort(key=lambda r: r["_score"], reverse=True)   # trending / famous first
        selected = fresh[:limit]
        logger.info("Selected top %d of %d new posts (max %d).", len(selected), len(fresh), limit)

        rows = [{f: r[f] for f in RSS_FIELDS} for r in selected]
        inserted_ids = set(_insert(conn, rows))
        logger.info("Inserted %d new posts into %s.", len(inserted_ids), _table())

        status = "PARTIAL_SUCCESS" if limit_hit else "SUCCESS"
        status_msg = f"Daily limit reached: stored {len(inserted_ids)} posts before allowance exhausted." if limit_hit else f"Run completed successfully: {len(inserted_ids)} posts stored."
        _log_pipeline_run(conn, status, run_started_at, datetime.now(timezone.utc), len(keywords), len(candidates), len(candidates), len(inserted_ids), 0, 1 if limit_hit else 0, status_msg, logger)
    finally:
        conn.close()

    # ── JSON archive (only what the DB really inserted) ──
    out_file = output_path / "reddit_posts.json"
    existing = []
    if out_file.exists():
        try:
            existing = json.loads(out_file.read_text(encoding="utf-8"))
            if not isinstance(existing, list):
                existing = []
        except (json.JSONDecodeError, OSError):
            existing = []
    seen = {r.get("id") for r in existing if isinstance(r, dict)}
    existing.extend(r for r in rows if r["id"] in inserted_ids and r["id"] not in seen)
    out_file.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Archive: %s (%d total)", out_file, len(existing))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    run(str(Path(__file__).resolve().parents[1] / "output" / "reddit"))