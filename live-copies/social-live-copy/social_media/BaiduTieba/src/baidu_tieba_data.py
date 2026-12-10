"""Baidu Tieba scraper (aiotieba): forum scan + keyword search, 24h window only.

Phase 1: every forum in monitor_targets (baidu_tieba/forum) -> newest threads -> keep the ones from
         the last 24h that contain a keyword.
Phase 2: every keyword -> global search -> keep results from the last 24h.
No popularity filter. Run logs and posts are queued in pending/ if the DB is
unreachable (e.g. VPN on) and stored later by push_pending.py or the next run.
"""

import asyncio
import importlib.util
import json
import logging
import os
import random
import socket
import subprocess
import sys
import threading
import time
import uuid

from datetime import datetime, timedelta, timezone
from pathlib import Path

# Make Chinese keywords print correctly in the Windows console.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# ============================================================
# PATHS AND IMPORTS
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = Path(__file__).resolve().parent

for directory in (str(BASE_DIR), str(SRC_DIR)):
    if directory not in sys.path:
        sys.path.insert(0, directory)

from sqlalchemy import text

_SOCIAL_MEDIA_ROOT = str(BASE_DIR.parent)      # social_media/ -> target_store, central_logging
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
from target_store import TargetStoreError, load_target_rows, load_targets

from tieba_scraper.gateway import Gateway
import utils.baidu_tieba_db_insert as db_module
from utils.baidu_tieba_db_insert import upsert_posts

DB_ENGINE = db_module.ENGINE

try:
    from aiotieba.enums import ThreadSortType
    SORT_CREATE = ThreadSortType.CREATE
except Exception:
    SORT_CREATE = 1


# ============================================================
# CONFIGURATION
# ============================================================

CONFIG_PATH = BASE_DIR / "config" / "config.json"

WINDOW_HOURS = 24

MONTH = datetime.now().strftime("%Y-%m")
LOG_DIR = BASE_DIR / "logs" / MONTH
DATA_ROOT = BASE_DIR / "data"
DATA_DIR = DATA_ROOT / MONTH
PENDING_DIR = BASE_DIR / "pending"          # outside data/ on purpose
PENDING_FILE = PENDING_DIR / "baidu_tieba_pending_db.json"
PENDING_RUNS_FILE = PENDING_DIR / "baidu_tieba_pending_runs.json"

LOG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
PENDING_DIR.mkdir(parents=True, exist_ok=True)

RUN_UUID = uuid.uuid4()
RUN_ID = RUN_UUID.hex[:8]

logger = logging.getLogger("BaiduTiebaScraper")
logger.setLevel(logging.INFO)

if not logger.handlers:
    formatter = logging.Formatter(
        f"%(asctime)s | %(levelname)s | [{RUN_ID}] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(
        LOG_DIR / f"baidu_tieba_audit_{MONTH}.log",
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

URL = "https://tieba.baidu.com/p/{tid}"

# Optional keys in config.json -> BAIDU_TIEBA (all have defaults):
#   RPS                      0.3
#   CONCURRENCY              1
#   FORUM_PAGES              3     (pages of newest threads per forum)
#   FORUM_PAGE_SIZE          30
#   PAGES_PER_KEYWORD        2     (stops early when a page has no fresh post)
#   MAX_POSTS_PER_TERM       50
#   JITTER_MIN / JITTER_MAX  2.0 / 5.0
#   EMPTY_RETRIES            2
#   EMPTY_RETRY_WAIT         8.0
#   MAX_CONSECUTIVE_EMPTY    10    (circuit breaker, keyword phase)
#   KEYWORD_TIMEOUT          120   (max seconds per keyword)
#   FORUM_TIMEOUT            180   (max seconds per forum)
#   MAX_RUN_SECONDS          3600  (hard cap for the whole run)
#   DB_RETRIES               3
#   DB_RETRY_WAIT            5.0
#   OUTPUT_FILE              baidu_tieba_posts.json
# Ignored now: MIN_ENGAGEMENT, WINDOW_HOURS, DAILY_POST_LIMIT.


# ============================================================
# SMALL HELPERS
# ============================================================

def _short_error(exc):
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0] if lines else ''}"


def _fmt(timestamp):
    return datetime.fromtimestamp(timestamp).astimezone().strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def _load_json_list(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError, UnicodeError):
        return []


def _write_json(path, data):
    Path(path).write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _g(obj, *names, default=None):
    if obj is None:
        return default
    for name in names:
        value = getattr(obj, name, None)
        if value not in (None, ""):
            return value
    return default


def _db_reachable(engine, timeout=5.0):
    """Quick TCP check so we never wait minutes on an unreachable DB."""
    try:
        host = engine.url.host
        port = engine.url.port or 5432
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _count_by_run(records):
    counts = {}
    for record in records:
        key = record.get("run_id")
        if key:
            counts[key] = counts.get(key, 0) + 1
    return counts


def _load_batch_offset(state_path: Path, total: int) -> int:
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return int(data.get("offset", 0)) % total
    except Exception:
        pass
    return 0


def _save_batch_offset(state_path: Path, offset: int, total: int) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(state_path, {
            "offset": offset % total,
            "total": total,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
    except OSError as exc:
        logger.warning("[BATCH] Could not save cursor state: %s", _short_error(exc))


# ============================================================
# FORUMS AND KEYWORDS (PostgreSQL public.monitor_targets)
# ============================================================

def _flatten_keywords(data):
    out = []

    if isinstance(data, str):
        out.append(data)

    elif isinstance(data, list):
        for item in data:
            out.extend(_flatten_keywords(item))

    elif isinstance(data, dict):
        for key in ("keyword", "value", "term"):
            if isinstance(data.get(key), str):
                if data.get("enabled", True):
                    out.append(data[key])
                return out

        for value in data.values():
            out.extend(_flatten_keywords(value))

    return out


def _load_forums():
    """Enabled forums from PostgreSQL public.monitor_targets (baidu_tieba/forum)."""
    seen, forums = set(), []
    for forum in load_targets("baidu_tieba", "forum"):
        forum = str(forum).strip()
        if forum.endswith("吧"):
            forum = forum[:-1]
        if forum and forum not in seen:
            seen.add(forum)
            forums.append(forum)
    return forums


def _load_keywords():
    """Enabled keywords from PostgreSQL public.monitor_targets (baidu_tieba/keyword)."""
    seen, keywords = set(), []
    for row in load_target_rows("baidu_tieba", "keyword"):
        keyword = str(row["value"] or "").strip()
        if keyword and keyword.lower() not in seen:
            seen.add(keyword.lower())
            keywords.append(keyword)
    return keywords


def _load_keyword_groups():
    """{keyword (lower case): group name} so posts get a category."""
    try:
        rows = load_target_rows("baidu_tieba", "keyword")
    except TargetStoreError:
        return {}

    mapping = {}
    for row in rows:
        term = str(row["value"] or "").strip().lower()
        if term:
            mapping.setdefault(term, row["group_name"] or "general")
    return mapping


def make_matcher(keywords):
    """Return f(obj) -> longest keyword found in title/text, else None."""
    pairs = sorted(
        ((k, k.lower()) for k in keywords), key=lambda p: -len(p[1])
    )

    def match(obj):
        haystack = (
            f"{_g(obj, 'title', default='')}\n"
            f"{_g(obj, 'text', 'content', default='')}"
        ).lower()
        for original, lowered in pairs:
            if lowered in haystack:
                return original
        return None

    return match


# ============================================================
# RECORD NORMALIZATION
# ============================================================

def _record(obj, keyword, source, forum_name=""):
    replies = int(_g(obj, "post_num", "reply_num", default=0) or 0)
    likes = int(_g(obj, "agree", "agree_num", default=0) or 0)

    user = getattr(obj, "user", None)

    author_name = (
        _g(obj, "show_name", "author_show_name", "nick_name",
           "user_name", default="")
        or _g(user, "show_name", "nick_name", "user_name", default="")
    )

    author_id = (
        _g(obj, "user_id", "author_id", default=0)
        or _g(user, "user_id", default=0)
    )

    return {
        "url": URL.format(tid=obj.tid),
        "title": _g(obj, "title", default=""),
        "content": _g(obj, "text", "content", default=""),
        "forum": _g(obj, "fname", "forum_name", default="") or forum_name,
        "authorName": author_name,
        "likes": likes,
        "replies": replies,
        "publishTime": int(_g(obj, "create_time", default=0) or 0),
        "searchTerm": keyword,
        "source": source,
        "tid": obj.tid,
        "pid": _g(obj, "pid", default=0),
        "forum_id": _g(obj, "fid", "forum_id", default=0),
        "author_id": author_id,
        "engagement_score": likes + replies,
    }


# ============================================================
# FETCH: KEYWORD SEARCH
# ============================================================

async def _search_page(gateway, keyword, page, cfg):
    retries = int(cfg.get("EMPTY_RETRIES", 2)) if page == 1 else 0
    wait = float(cfg.get("EMPTY_RETRY_WAIT", 8.0))

    result = await gateway.call("search_global", keyword, page, rn=20)

    for attempt in range(1, retries + 1):
        if getattr(result, "err", None) or len(result):
            break

        delay = wait * attempt + random.uniform(0, 3)
        logger.warning(
            "[EMPTY] %s: empty first page, retry %d/%d in %.1fs",
            keyword, attempt, retries, delay,
        )
        await asyncio.sleep(delay)
        result = await gateway.call("search_global", keyword, page, rn=20)

    return result


async def fetch_keyword(gateway, keyword, cfg, cutoff, stats):
    posts = []
    local = {"raw": 0, "comments": 0, "old": 0, "error": None}

    pages = int(cfg.get("PAGES_PER_KEYWORD", 2))
    max_posts = int(cfg.get("MAX_POSTS_PER_TERM", 50))

    for page in range(1, pages + 1):
        result = await _search_page(gateway, keyword, page, cfg)

        if getattr(result, "err", None):
            local["error"] = str(result.err)
            logger.warning("[SEARCH] %s returned an error: %s",
                           keyword, result.err)
            break

        if not len(result):
            break

        fresh_before = len(posts)

        for obj in result:
            stats["candidates"] += 1
            local["raw"] += 1

            if getattr(obj, "is_comment", False):
                stats["comments"] += 1
                local["comments"] += 1

            elif (
                not getattr(obj, "create_time", None)
                or obj.create_time < cutoff
            ):
                stats["outside_window"] += 1
                local["old"] += 1

            else:
                posts.append(_record(obj, keyword, "keyword"))

        if (
            len(posts) >= max_posts
            or not getattr(result, "has_more", False)
            or len(posts) == fresh_before      # nothing fresh on this page
        ):
            break

        await asyncio.sleep(random.uniform(1.0, 2.5))

    return posts[:max_posts], local


# ============================================================
# FETCH: FORUM SCAN (newest threads first)
# ============================================================

async def fetch_forum(gateway, forum, cfg, cutoff, matcher, stats):
    posts = []
    local = {"raw": 0, "top": 0, "old": 0, "nomatch": 0, "error": None}

    pages = int(cfg.get("FORUM_PAGES", 3))
    rn = int(cfg.get("FORUM_PAGE_SIZE", 30))

    for page in range(1, pages + 1):
        result = await gateway.call(
            "get_threads", forum, page, rn=rn, sort=SORT_CREATE
        )

        if getattr(result, "err", None):
            local["error"] = str(result.err)
            break

        if not len(result):
            break

        reached_old = False

        for obj in result:
            if getattr(obj, "is_top", False):      # pinned threads are old
                local["top"] += 1
                continue

            stats["forum_candidates"] += 1
            local["raw"] += 1

            created = int(_g(obj, "create_time", default=0) or 0)

            if created < cutoff:
                local["old"] += 1
                reached_old = True
                continue

            matched = matcher(obj)
            if not matched:
                local["nomatch"] += 1
                continue

            posts.append(_record(obj, matched, "forum", forum))

        if reached_old or not getattr(result, "has_more", False):
            break

        await asyncio.sleep(random.uniform(1.0, 2.5))

    return posts, local


# ============================================================
# COLLECT (forums first, then keywords)
# ============================================================

async def _pool(items, handler, cfg, deadline, stats, stop_flag=None):
    """Run handler over items with workers. Returns count not processed."""
    jitter_min = float(cfg.get("JITTER_MIN", 2.0))
    jitter_max = float(cfg.get("JITTER_MAX", 5.0))
    workers = max(1, int(cfg.get("CONCURRENCY", 1)))

    queue = asyncio.Queue()
    for item in items:
        queue.put_nowait(item)

    async def worker():
        while not (stop_flag and stop_flag()):
            if time.monotonic() > deadline:
                if not stats["time_limit"]:
                    stats["time_limit"] = True
                    logger.warning(
                        "[TIMELIMIT] MAX_RUN_SECONDS reached. Stopping and "
                        "saving what was collected."
                    )
                return

            try:
                item = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            await asyncio.sleep(random.uniform(jitter_min, jitter_max))
            await handler(item)

    await asyncio.gather(*(worker() for _ in range(workers)))
    return queue.qsize()


async def collect(forums, keywords, cfg, cutoff, stats):
    rows = {}   # url -> record (dedupe across forum scan and keyword search)

    max_empty = int(cfg.get("MAX_CONSECUTIVE_EMPTY", 10))
    keyword_timeout = float(cfg.get("KEYWORD_TIMEOUT", 120))
    forum_timeout = float(cfg.get("FORUM_TIMEOUT", 180))
    max_run = float(cfg.get("MAX_RUN_SECONDS", 3600))
    deadline = time.monotonic() + max_run

    guard = {"consecutive_empty": 0, "tripped": False}
    matcher = make_matcher(keywords)

    def add(posts):
        added = 0
        for post in posts:
            if post["url"] not in rows:
                rows[post["url"]] = post
                added += 1
        return added

    async with Gateway(
        rps=cfg.get("RPS", 0.3),
        concurrency=max(1, int(cfg.get("CONCURRENCY", 1))),
        proxy=cfg.get("USE_PROXY", False),
    ) as gateway:

        # ---------- phase 1: forums ----------
        async def forum_handler(forum):
            try:
                posts, local = await asyncio.wait_for(
                    fetch_forum(gateway, forum, cfg, cutoff, matcher, stats),
                    timeout=forum_timeout,
                )
            except Exception as exc:
                posts = []
                local = {
                    "raw": 0, "top": 0, "old": 0, "nomatch": 0,
                    "error": (
                        f"timeout after {forum_timeout:.0f}s"
                        if isinstance(exc, asyncio.TimeoutError)
                        else _short_error(exc)
                    ),
                }

            stats["forums_processed"] += 1
            if local["error"]:
                stats["forum_errors"] += 1

            added = add(posts)
            stats["forum_matched"] += added

            logger.info(
                "[FORUM %d/%d] %s -> threads=%d pinned_skipped=%d old=%d "
                "no_keyword=%d | %d matched%s",
                stats["forums_processed"], len(forums), forum,
                local["raw"], local["top"], local["old"], local["nomatch"],
                added,
                f" | ERR={local['error']}" if local["error"] else "",
            )

        if forums:
            stats["forums_skipped"] = await _pool(
                forums, forum_handler, cfg, deadline, stats
            )

            if (
                stats["forums_processed"] > 0
                and stats["forum_errors"] == stats["forums_processed"]
            ):
                logger.error(
                    "[FORUM] Every forum failed. The gateway may not expose "
                    "get_threads, or the forum names are wrong. Continuing "
                    "with keyword search."
                )

        # ---------- phase 2: keywords ----------
        async def keyword_handler(keyword):
            try:
                posts, local = await asyncio.wait_for(
                    fetch_keyword(gateway, keyword, cfg, cutoff, stats),
                    timeout=keyword_timeout,
                )
            except Exception as exc:
                posts = []
                local = {
                    "raw": 0, "comments": 0, "old": 0,
                    "error": (
                        f"timeout after {keyword_timeout:.0f}s"
                        if isinstance(exc, asyncio.TimeoutError)
                        else _short_error(exc)
                    ),
                }
                logger.warning("[SEARCH] %s failed: %s",
                               keyword, local["error"])

            stats["processed"] += 1
            added = add(posts)

            logger.info(
                "[%d/%d] %s -> raw=%d comments=%d old=%d | %d fresh%s",
                stats["processed"], len(keywords), keyword,
                local["raw"], local["comments"], local["old"], added,
                f" | ERR={local['error']}" if local["error"] else "",
            )

            if local["raw"] == 0:
                guard["consecutive_empty"] += 1
            else:
                guard["consecutive_empty"] = 0

            if guard["consecutive_empty"] >= max_empty:
                guard["tripped"] = True
                stats["tripped"] = True
                logger.error(
                    "[BREAKER] %d consecutive empty keywords. Baidu is "
                    "likely throttling this IP/client. Stopping run.",
                    guard["consecutive_empty"],
                )

        if keywords:
            stats["skipped"] = await _pool(
                keywords, keyword_handler, cfg, deadline, stats,
                stop_flag=lambda: guard["tripped"],
            )

        stats["gateway"] = dict(gateway.stats)

    return list(rows.values())


# ============================================================
# DATABASE: posts (retry + pending file)
# ============================================================

def _upsert_with_retry(records, cfg):
    """Returns (result_dict, None) or (None, error_text)."""
    attempts = max(1, int(cfg.get("DB_RETRIES", 3)))
    wait = float(cfg.get("DB_RETRY_WAIT", 5.0))
    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            result = upsert_posts(records)

            if not isinstance(result, dict):
                raise TypeError("upsert_posts must return a dictionary")

            return result, None

        except Exception as exc:
            last_error = _short_error(exc)
            logger.warning("[DB] Upsert attempt %d/%d failed: %s",
                           attempt, attempts, last_error)

            if attempt < attempts:
                time.sleep(wait * attempt)

    return None, last_error


def _save_pending(records):
    _write_json(PENDING_FILE, records)


# ============================================================
# DATABASE: pipeline runs (scraper_runs) via BaiduTiebaPipelineRunLogger
# ============================================================

def load_run_logger_class():
    """Find BaiduTiebaPipelineRunLogger by class name in the utils folders."""
    dirs = []
    for directory in (
        Path(db_module.__file__).resolve().parent,
        BASE_DIR / "utils",
        BASE_DIR.parent / "utils",
    ):
        if directory.is_dir() and directory not in dirs:
            dirs.append(directory)

    for directory in dirs:
        for path in sorted(directory.glob("*.py")):
            if path.name == "baidu_tieba_db_insert.py":
                continue
            try:
                source = path.read_text(encoding="utf-8", errors="ignore")
                if "class BaiduTiebaPipelineRunLogger" not in source:
                    continue

                spec = importlib.util.spec_from_file_location(
                    f"_tieba_run_log_{path.stem}", path
                )
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                cls = getattr(module, "BaiduTiebaPipelineRunLogger", None)
                if cls:
                    return cls
            except Exception as exc:
                logger.warning("[RUN LOG] could not load %s: %s",
                               path, _short_error(exc))

    logger.warning(
        "[RUN LOG] BaiduTiebaPipelineRunLogger file not found. Save your run "
        "logger file in %s (any .py name). Run summaries will be queued in %s.",
        Path(db_module.__file__).resolve().parent, PENDING_RUNS_FILE,
    )
    return None


def _start_run_logger(started_utc):
    cls = load_run_logger_class()
    if cls is None:
        return None

    try:
        run_logger = cls()
    except Exception as exc:
        logger.error("[RUN LOG] cannot create run logger: %s",
                     _short_error(exc))
        return None

    run_logger.run_id = RUN_UUID            # same id as posts.run_id prefix
    run_logger.started_at = started_utc

    if _db_reachable(run_logger.engine):
        try:
            run_logger.start()
        except Exception as exc:
            logger.error("[RUN LOG] start failed: %s", _short_error(exc))
    else:
        logger.warning("[RUN LOG] DB unreachable now. The run will be stored "
                       "once the DB is reachable.")

    return run_logger


def _make_summary(status, message, stats, items_saved, duplicates, errors,
                  started_utc, items_saved_deferred=False, error_summary=None):
    return {
        "run_uuid": str(RUN_UUID),
        "run_id_short": RUN_ID,
        "started_at": started_utc.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "status": status,                      # SUCCESS / PARTIAL / FAILED
        "message": message,
        "targets_loaded": stats.get("targets_loaded", 0),
        "targets_processed": (
            stats.get("forums_processed", 0) + stats.get("processed", 0)
        ),
        "items_processed": (
            stats.get("candidates", 0) + stats.get("forum_candidates", 0)
        ),
        "items_saved": items_saved,
        "duplicates": duplicates,
        "errors": errors,
        "items_saved_deferred": items_saved_deferred,
        "error_summary": error_summary or {},
    }


def apply_run_summary(run_logger, summary):
    """Write a run summary into scraper_runs. Returns True when stored."""
    run_logger.run_id = uuid.UUID(summary["run_uuid"])
    run_logger.started_at = datetime.fromisoformat(summary["started_at"])

    run_logger.targets_loaded = int(summary["targets_loaded"])
    run_logger.targets_processed = int(summary["targets_processed"])
    run_logger.items_processed = int(summary["items_processed"])
    run_logger.items_saved = int(summary["items_saved"])
    run_logger.duplicates = int(summary["duplicates"])
    run_logger.errors = int(summary["errors"])

    if not run_logger._started:
        run_logger.start()
    if not run_logger._started:
        return False

    common = dict(
        items_processed=summary["items_processed"],
        items_saved=summary["items_saved"],
        duplicates=summary["duplicates"],
        errors=summary["errors"],
        status_message=summary["message"],
    )

    status = summary["status"]
    if status == "SUCCESS":
        run_logger.finish_success(**common)
    elif status == "PARTIAL":
        run_logger.finish_partial_success(**common)
    else:
        payload = dict(summary.get("error_summary") or {})
        payload.setdefault("message", summary["message"])
        run_logger.finish_failed(payload, status_message=summary["message"])

    return True


def _queue_run(summary):
    runs = [
        r for r in _load_json_list(PENDING_RUNS_FILE)
        if r.get("run_uuid") != summary["run_uuid"]
    ]
    runs.append(summary)
    _write_json(PENDING_RUNS_FILE, runs)
    logger.warning(
        "[RUN LOG] DB not reachable. Run summary queued in %s. It is stored "
        "when push_pending.py runs (VPN off) or on the next run.",
        PENDING_RUNS_FILE,
    )


def _finalize_run(run_logger, summary, deferred=False):
    """Never raises. Stores the run now, or queues it for later."""
    try:
        stored = False

        if (
            not deferred
            and run_logger is not None
            and _db_reachable(run_logger.engine)
        ):
            try:
                stored = apply_run_summary(run_logger, summary)
            except Exception as exc:
                logger.error("[RUN LOG] store failed: %s", _short_error(exc))

        if not stored:
            _queue_run(summary)
        else:
            logger.info("[RUN LOG] Stored in scraper_runs (%s).",
                        summary["status"])
    except Exception as exc:
        logger.error("[RUN LOG] finalize failed: %s", _short_error(exc))


def flush_pending_runs(saved_by_run=None):
    """Store queued run summaries. Returns how many were stored."""
    runs = _load_json_list(PENDING_RUNS_FILE)
    if not runs:
        return 0

    cls = load_run_logger_class()
    if cls is None:
        return 0

    stored, remaining = 0, []

    for summary in runs:
        try:
            run_logger = cls()

            if not _db_reachable(run_logger.engine):
                remaining.append(summary)
                continue

            if summary.get("items_saved_deferred") and saved_by_run:
                summary["items_saved"] = saved_by_run.get(
                    summary["run_id_short"], summary["items_saved"]
                )

            if apply_run_summary(run_logger, summary):
                with run_logger.engine.begin() as conn:
                    conn.execute(
                        text("UPDATE scraper_runs SET finished_at = :f "
                             "WHERE run_id = :r"),
                        {
                            "f": datetime.fromisoformat(summary["finished_at"]),
                            "r": run_logger.run_id,
                        },
                    )
                stored += 1
            else:
                remaining.append(summary)

        except Exception as exc:
            logger.error("[RUN LOG] flush failed for %s: %s",
                         summary.get("run_id_short"), _short_error(exc))
            remaining.append(summary)

    _write_json(PENDING_RUNS_FILE, remaining)
    return stored


STALE_RUN_HOURS = 2   # a Tieba run never legitimately lasts this long


def _wait_for_db(cfg):
    """Scraping needs ExpressVPN (Hong Kong); the DB needs Juniper.

    Both cannot be on at once, so after scraping we WAIT here for the DB to
    become reachable. Disconnect ExpressVPN and connect Juniper while this
    message is showing; the moment the DB answers, the upsert and the run
    record are written automatically. Set DB_WAIT_SECONDS=0 in config.json
    to turn waiting off (default: off, the background pusher does the job).
    """
    if _db_reachable(DB_ENGINE):
        return True

    limit = float(cfg.get("DB_WAIT_SECONDS", 0))
    poll = max(2.0, float(cfg.get("DB_WAIT_POLL", 5.0)))
    if limit <= 0:
        return False

    logger.warning(
        "[DB] Scraping finished but the database is unreachable. "
        "DISCONNECT ExpressVPN and CONNECT Juniper now. "
        "Waiting up to %.0fs; data will be upserted automatically.", limit
    )
    print("\n>>> Scraping done. Switch ExpressVPN OFF and Juniper ON now. "
          "Waiting for the database... <<<\n", flush=True)

    deadline = time.time() + limit
    while time.time() < deadline:
        time.sleep(poll)
        if _db_reachable(DB_ENGINE):
            DB_ENGINE.dispose()          # drop connections made on the old route
            logger.info("[DB] Database reachable again. Writing results now.")
            return True

    logger.error("[DB] Database still unreachable after %.0fs. Results are "
                 "queued; run push_pending.py once Juniper is connected.",
                 limit)
    return False


def reap_stale_runs(current_run_uuid=None):
    """Close baidu-tieba runs stuck in RUNNING (process killed / VPN switch).

    Queued summaries are applied first (flush_pending_runs), so only runs that
    truly have no result left are marked FAILED here.
    """
    try:
        with DB_ENGINE.begin() as conn:
            result = conn.execute(
                text(
                    "UPDATE scraper_runs SET "
                    "status = 'FAILED', finished_at = NOW(), "
                    "errors = GREATEST(COALESCE(errors, 0), 1), "
                    "error_summary = CAST(:summary AS jsonb), "
                    "status_message = :message "
                    "WHERE LOWER(platform) IN ('baidu-tieba', 'baidu_tieba') "
                    "AND status = 'RUNNING' "
                    "AND CAST(run_id AS TEXT) <> :current "
                    "AND started_at < NOW() - (:hours * INTERVAL '1 hour')"
                ),
                {
                    "summary": json.dumps({
                        "message": "Run interrupted before it reported a result.",
                    }),
                    "message": "Run interrupted before it reported a result.",
                    "current": str(current_run_uuid or ""),
                    "hours": STALE_RUN_HOURS,
                },
            )
        if result.rowcount:
            logger.warning("[RUN LOG] Marked %d stale RUNNING run(s) as FAILED.",
                           result.rowcount)
        return result.rowcount
    except Exception as exc:
        logger.warning("[RUN LOG] stale-run cleanup skipped: %s",
                       _short_error(exc))
        return 0


# ============================================================
# BACKGROUND PUSHER
#
# ExpressVPN (Hong Kong) is needed to scrape Baidu, Juniper is needed to reach
# the DB, and the two cannot be on together. So ~2 minutes after scraping
# starts, a detached background process (push_pending.py --watch) is launched.
# It outlives this scraper, waits until the scraper is done and the DB is
# reachable (Juniper on), then upserts the posts, stores the run record and
# exits by itself.
# ============================================================

SCRAPER_LOCK = PENDING_DIR / "scraper_running.lock"
PUSHER_LOCK = PENDING_DIR / "pusher_running.lock"
SCRAPER_LOCK_MAX_AGE = 120      # seconds without heartbeat = scraper is gone
PUSHER_LOCK_MAX_AGE = 60


def _touch_lock(path):
    try:
        Path(path).write_text(
            f"{os.getpid()} {datetime.now().isoformat()}", encoding="utf-8"
        )
    except OSError:
        pass


def _lock_fresh(path, max_age):
    try:
        return time.time() - Path(path).stat().st_mtime < max_age
    except OSError:
        return False


def _remove_lock(path):
    try:
        Path(path).unlink()
    except OSError:
        pass


def _anything_pending():
    return bool(
        _load_json_list(PENDING_FILE) or _load_json_list(PENDING_RUNS_FILE)
    )


def _watcher_settings():
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        cfg = cfg.get("BAIDU_TIEBA", {})
    except Exception:
        cfg = {}
    return {
        "enabled": bool(cfg.get("DB_WATCHER", True)),
        "delay": float(cfg.get("DB_WATCHER_DELAY", 120)),
    }


def start_background_pusher():
    """Launch push_pending.py --watch detached from this process."""
    if _lock_fresh(PUSHER_LOCK, PUSHER_LOCK_MAX_AGE):
        return False                       # one is already watching

    script = SRC_DIR / "push_pending.py"
    kwargs = dict(
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen([sys.executable, str(script), "--watch"], **kwargs)
        logger.info("[PUSHER] Background pusher started. It pushes to the DB "
                    "as soon as Juniper is connected.")
        return True
    except Exception as exc:
        logger.warning("[PUSHER] could not start background pusher: %s",
                       _short_error(exc))
        return False


def _start_scraper_heartbeat():
    stop = threading.Event()
    _touch_lock(SCRAPER_LOCK)

    def beat():
        while not stop.wait(30):
            _touch_lock(SCRAPER_LOCK)

    threading.Thread(target=beat, daemon=True).start()
    return stop


def run():
    """main() plus the heartbeat and the background pusher."""
    settings = _watcher_settings()
    stop = _start_scraper_heartbeat()

    timer = None
    if settings["enabled"]:
        timer = threading.Timer(settings["delay"], start_background_pusher)
        timer.daemon = True
        timer.start()

    try:
        return main()
    finally:
        if timer:
            timer.cancel()
        stop.set()
        _remove_lock(SCRAPER_LOCK)
        # DB was unreachable (ExpressVPN on): hand the leftovers to the pusher
        if settings["enabled"] and _anything_pending():
            start_background_pusher()


# ============================================================
# MAIN
# ============================================================

def main():
    started = time.time()
    started_utc = datetime.now(timezone.utc)
    run_logger = None

    stats = {
        "candidates": 0, "comments": 0, "outside_window": 0, "processed": 0,
        "forum_candidates": 0, "forums_processed": 0, "forum_errors": 0,
        "forum_matched": 0, "forums_skipped": 0,
        "targets_loaded": 0, "skipped": 0,
        "tripped": False, "time_limit": False,
    }

    logger.info("[EXECUTION] Baidu Tieba scraper started")

    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        cfg = config["BAIDU_TIEBA"]

        forums = _load_forums()
        all_keywords = _load_keywords()

        if not forums and not all_keywords:
            raise RuntimeError("No forums or keywords in monitor_targets (baidu_tieba/forum, baidu_tieba/keyword)")

        kw_per_run = int(os.getenv("BAIDU_TIEBA_KEYWORDS_PER_RUN") or cfg.get("KEYWORDS_PER_RUN", 0) or 0)
        batch_state_path = DATA_ROOT / "keyword_batch_state.json"
        kw_offset = 0
        if kw_per_run > 0 and len(all_keywords) > kw_per_run:
            kw_offset = _load_batch_offset(batch_state_path, len(all_keywords))
            keywords = [all_keywords[(kw_offset + i) % len(all_keywords)] for i in range(kw_per_run)]
            logger.info(
                "[BATCH] Keyword rotation: %d/%d keywords (offset=%d)",
                len(keywords), len(all_keywords), kw_offset,
            )
        else:
            keywords = all_keywords

        stats["targets_loaded"] = len(forums) + len(keywords)

        run_logger = _start_run_logger(started_utc)

        cutoff = (
            datetime.now() - timedelta(hours=WINDOW_HOURS)
        ).timestamp()

        output_file = DATA_DIR / cfg.get(
            "OUTPUT_FILE", "baidu_tieba_posts.json"
        )
        old_records = _load_json_list(output_file)

        seen_urls = set()
        for path in (
            list(DATA_ROOT.glob("*/*.json")) + list(DATA_ROOT.glob("*.json"))
        ):
            for record in _load_json_list(path):
                url = str(record.get("url", "")).strip()
                if url:
                    seen_urls.add(url)

        pending = _load_json_list(PENDING_FILE)

        logger.info(
            "[CONFIG] forums=%d keywords=%d window=%dh rps=%s concurrency=%s "
            "pending_posts=%d",
            len(forums), len(keywords), WINDOW_HOURS,
            cfg.get("RPS", 0.3), cfg.get("CONCURRENCY", 1), len(pending),
        )

        items = asyncio.run(collect(forums, keywords, cfg, cutoff, stats))

        if kw_per_run > 0 and len(all_keywords) > kw_per_run and stats["processed"] > 0:
            next_offset = (kw_offset + stats["processed"]) % len(all_keywords)
            _save_batch_offset(batch_state_path, next_offset, len(all_keywords))
            logger.info(
                "[BATCH] Cursor advanced: %d -> %d (total=%d)",
                kw_offset, next_offset, len(all_keywords),
            )

        gateway_stats = stats.get("gateway", {})
        total_candidates = stats["candidates"] + stats["forum_candidates"]

        if stats["tripped"] and total_candidates == 0:
            raise RuntimeError(
                "Throttled by Baidu: every keyword returned empty. "
                f"processed={stats['processed']} skipped={stats['skipped']}."
            )

        if total_candidates == 0 and gateway_stats.get("errors", 0) > 0:
            raise RuntimeError(f"All Tieba requests failed: {gateway_stats}")

        # ---- build new records: 24h only, no popularity filter ----
        new_records, duplicates = [], 0
        keyword_groups = _load_keyword_groups()

        for record in sorted(
            items, key=lambda item: item["publishTime"], reverse=True
        ):
            if record["url"] in seen_urls:
                duplicates += 1
                continue

            record.update({
                "posted_time": _fmt(record["publishTime"]),
                "collected_time": datetime.now().astimezone().strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                "keyword_used": record["searchTerm"],
                "category": keyword_groups.get(
                    str(record["searchTerm"]).strip().lower()
                ),
                "Platform": "Baidu Tieba",
                "collection_filter": f"last_{WINDOW_HOURS}_hours",
                "log_month": MONTH,
                "run_id": RUN_ID,
            })

            seen_urls.add(record["url"])
            new_records.append(record)

        _write_json(output_file, old_records + new_records)
        logger.info("[JSON] Saved %d new records to %s",
                    len(new_records), output_file)

        # ---- DB: pending from earlier runs + new records ----
        to_upsert, queued = [], set()
        for record in pending + new_records:
            url = str(record.get("url", "")).strip()
            if url and url not in queued:
                queued.add(url)
                to_upsert.append(record)

        # Wait here (instead of exiting) so you can swap ExpressVPN -> Juniper.
        _wait_for_db(cfg)

        db = {"upserted": 0, "errors": 0}
        db_error = None
        db_deferred = False

        if to_upsert:
            if not _db_reachable(DB_ENGINE):
                db_deferred = True
                db_error = "database unreachable (VPN on?)"
            else:
                result, db_error = _upsert_with_retry(to_upsert, cfg)
                if result is None:
                    db_deferred = True
                else:
                    db["upserted"] = result.get("upserted", 0)
                    db["errors"] = result.get("errors", 0)

            if db_deferred:
                _save_pending(to_upsert)
                logger.error(
                    "[DB] %d records kept in %s (%s). The background pusher "
                    "will push them as soon as Juniper is connected (or run "
                    "push_pending.py).",
                    len(to_upsert), PENDING_FILE, db_error,
                )
            elif PENDING_FILE.exists() and pending:
                _save_pending([])

        # store queued run summaries from earlier runs if the DB is reachable
        if not db_deferred and _db_reachable(DB_ENGINE):
            try:
                flush_pending_runs(_count_by_run(to_upsert))
            except Exception as exc:
                logger.error("[RUN LOG] flush failed: %s", _short_error(exc))
            reap_stale_runs(RUN_UUID)

        duration = time.time() - started

        logger.info(
            "[SUMMARY] forums=%d/%d forum_threads=%d forum_matched=%d | "
            "keywords=%d/%d search_candidates=%d outside_window=%d | "
            "duplicates=%d saved=%d db_upserted=%d db_deferred=%s "
            "gateway=%s time=%.1fs",
            stats["forums_processed"], len(forums),
            stats["forum_candidates"], stats["forum_matched"],
            stats["processed"], len(keywords), stats["candidates"],
            stats["outside_window"], duplicates, len(new_records),
            db["upserted"], db_deferred, gateway_stats, duration,
        )

        # ---- pipeline run record ----
        gateway_errors = gateway_stats.get("errors", 0)
        total_errors = gateway_errors + db["errors"]
        incomplete = stats["tripped"] or stats["time_limit"]

        status = (
            "SUCCESS" if total_errors == 0 and not incomplete else "PARTIAL"
        )

        message = (
            f"forums={stats['forums_processed']}/{len(forums)} "
            f"keywords={stats['processed']}/{len(keywords)} "
            f"new_posts={len(new_records)} db_upserted={db['upserted']}"
        )
        if db_deferred:
            message += " (DB insert deferred, posts queued)"
        if stats["time_limit"]:
            message += " (time limit hit)"
        if stats["tripped"]:
            message += " (throttle breaker tripped)"

        summary = _make_summary(
            status, message, stats,
            items_saved=0 if db_deferred else db["upserted"],
            duplicates=duplicates,
            errors=total_errors,
            started_utc=started_utc,
            items_saved_deferred=db_deferred,
            error_summary={
                "gateway_errors": gateway_errors,
                "db_errors": db["errors"],
                "db_error": db_error,
                "forum_errors": stats["forum_errors"],
                "breaker_tripped": stats["tripped"],
                "time_limit_hit": stats["time_limit"],
            } if (total_errors or incomplete) else {},
        )
        _finalize_run(run_logger, summary, deferred=db_deferred)

        logger.info("[EXECUTION] Scraper finished.")
        return 0

    except Exception as exc:
        logger.exception("[EXECUTION] Failed: %s", _short_error(exc))

        summary = _make_summary(
            "FAILED", _short_error(exc), stats, 0, 0, 1, started_utc,
            error_summary={
                "message": _short_error(exc),
                "exception_type": type(exc).__name__,
            },
        )
        _finalize_run(run_logger, summary, deferred=False)
        raise


if __name__ == "__main__":
    sys.exit(run())