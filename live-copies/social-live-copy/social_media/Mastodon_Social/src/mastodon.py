"""
Mastodon hashtag collector.

Fetches public posts for the hashtags listed in config/hashtag.json from
mastodon.social's unauthenticated hashtag timeline API (no app registration,
no OAuth, no account -- just a plain HTTP GET), and appends newly found
posts to output/output.jsonl (one JSON object per line), deduped by status
id against whatever is already stored there.

Storage is append-only: each run reads output.jsonl once at startup (a
single pass builds both the set of already-known post ids and a per-hashtag
"highest id seen" lookup), then only ever appends the new posts found this
run. Nothing is ever rewritten, so run cost scales with how much is newly
collected, not with the size of the whole archive.

config/hashtag.json's "hashtags" list is {id, keyword, enabled} objects.
Each run only processes a rotating batch of "hashtags_per_run" of them
(tracked via log/batch_cursor.json), so a large hashtag list gets worked
through a slice at a time across successive runs instead of all at once.
"""

import json
import logging
import logging.handlers
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "hashtag.json"
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_FILE = OUTPUT_DIR / "output.jsonl"
LOG_DIR = BASE_DIR / "log"
BATCH_CURSOR_FILE = LOG_DIR / "batch_cursor.json"
LOCK_FILE = LOG_DIR / "collector.lock"

# MastodonPipelineRunLogger.py lives in this platform's own utils/ folder,
# not social_media/ -- the folder name "Mastodon.Social" has a literal dot,
# which would break a dotted `from Mastodon.Social.utils... import` the way
# Facebook's `from facebook.utils... import` works. Adding utils/ itself to
# sys.path and importing it flatly sidesteps that entirely.
_UTILS_DIR = str(BASE_DIR / "utils")
if _UTILS_DIR not in sys.path:
    sys.path.insert(0, _UTILS_DIR)

# monitor_targets (PostgreSQL). Root is appended so this folder keeps import priority.
_SM_ROOT = str(BASE_DIR.parent)
if _SM_ROOT not in sys.path:
    sys.path.append(_SM_ROOT)
from target_store import load_target_rows

from MastodonPipelineRunLogger import MastodonPipelineRunLogger

INSTANCE = "https://mastodon.social"
USER_AGENT = "mastodon-research-collector/1.0"

REQUEST_TIMEOUT = 15
MAX_RETRIES = 5
BACKOFF_BASE = 2  # seconds
COURTESY_PAUSE = 1.0  # seconds between hashtags
RATE_LIMIT_FLOOR = 5  # pause proactively once remaining drops to this
COLLECT_WINDOW_HOURS = 24  # only keep posts created within this many hours of collection time
HASHTAGS_PER_RUN = 10  # how many hashtags a single run works through
LOCK_STALE_AFTER_HOURS = 3  # a lock older than this is assumed to be from a crashed run, not a slow one

TAG_RE = re.compile(r"<[^>]+>")


def setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("mastodon_collector")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    file_handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "scraper.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(fmt)
    logger.addHandler(console_handler)

    return logger


def acquire_lock(logger: logging.Logger, pipeline_logger: MastodonPipelineRunLogger) -> bool:
    """Prevent two runs from executing at once. Returns False if another run holds the lock.

    A lock older than LOCK_STALE_AFTER_HOURS is assumed to be left over from a
    run that crashed without cleaning up (not a run that's genuinely still
    going), and is cleared automatically so a single crash can't permanently
    block every future run.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    if LOCK_FILE.exists():
        age_hours = (time.time() - LOCK_FILE.stat().st_mtime) / 3600
        if age_hours < LOCK_STALE_AFTER_HOURS:
            logger.error(
                "%s already exists (age %.1fh) -- another run appears to be in progress. "
                "Exiting without doing anything.",
                LOCK_FILE,
                age_hours,
            )
            pipeline_logger.set_lock_conflict()
            return False
        logger.warning(
            "%s is %.1fh old, past the %dh staleness threshold -- assuming a previous run "
            "crashed without cleaning up, and clearing it.",
            LOCK_FILE,
            age_hours,
            LOCK_STALE_AFTER_HOURS,
        )
        pipeline_logger.set_lock_stale_cleared()
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass

    try:
        fd = open(LOCK_FILE, "x", encoding="utf-8")
    except FileExistsError:
        logger.error(
            "%s already exists -- another run appears to be in progress. Exiting without doing anything.",
            LOCK_FILE,
        )
        pipeline_logger.set_lock_conflict()
        return False
    with fd:
        fd.write(f"pid={os.getpid()} started_at={datetime.now(timezone.utc).isoformat()}\n")
    return True


def release_lock() -> None:
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


def load_config(logger: logging.Logger, pipeline_logger: MastodonPipelineRunLogger) -> dict:
    # Non-target settings (hashtags_per_run, limit_per_request, max_pages_per_run,
    # window_hours) stay in config/hashtag.json; the hashtag list itself comes
    # from public.monitor_targets only (fails closed, no file fallback).
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)
    config["hashtags"] = [
        {
            # The stable id keeps batch_cursor.json valid: imported rows carry the
            # original file id in extra.src_id; rows added later get a DB-id based
            # id that cannot collide with it.
            "id": (
                int((row["extra"] or {}).get("src_id"))
                if (row["extra"] or {}).get("src_id") is not None
                else 1_000_000 + int(row["id"])
            ),
            "keyword": row["value"],
            "enabled": True,
        }
        for row in load_target_rows("mastodon", "hashtag")
    ]
    if not config.get("hashtags"):
        logger.warning("No enabled Mastodon hashtags in public.monitor_targets")
        pipeline_logger.warning("No enabled Mastodon hashtags in public.monitor_targets")
    return config


def validate_config(config: dict, logger: logging.Logger) -> None:
    """Check config["hashtags"] entries are well-formed before anything uses them.

    Catches failure modes downstream code can't handle gracefully: a missing
    "id" crashes select_enabled_hashtags() with an unhelpful KeyError, a
    missing "keyword" silently drops the entry from every future run, and a
    duplicate "id" can permanently strand one of the colliding entries out of
    the batch rotation. Every problem found is collected and reported
    together (not just the first one), then the run is aborted -- the same
    fail-loudly-instead-of-silently-proceeding-on-bad-data principle
    load_state() applies to individual unreadable lines in output.jsonl.
    """
    entries = config.get("hashtags", [])
    problems: list[str] = []
    seen_ids: dict[int, list[int]] = {}
    seen_keywords: dict[str, list[tuple[int, str]]] = {}

    for i, entry in enumerate(entries):
        label = f"hashtags[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{label} is not an object: {entry!r}")
            continue

        entry_id = entry.get("id")
        if entry_id is None:
            problems.append(f'{label} (keyword={entry.get("keyword")!r}) is missing "id"')
        elif not isinstance(entry_id, int) or isinstance(entry_id, bool):
            problems.append(f'{label} (keyword={entry.get("keyword")!r}) has a non-integer "id": {entry_id!r}')
        else:
            seen_ids.setdefault(entry_id, []).append(i)

        keyword = entry.get("keyword")
        if not isinstance(keyword, str) or not keyword.strip():
            problems.append(f'{label} (id={entry_id!r}) is missing a non-empty "keyword"')
        else:
            seen_keywords.setdefault(keyword.lower(), []).append((i, keyword))

    for entry_id, indices in seen_ids.items():
        if len(indices) > 1:
            positions = ", ".join(f"hashtags[{i}]" for i in indices)
            problems.append(f"id {entry_id} is used by {len(indices)} entries: {positions}")

    for key, occurrences in seen_keywords.items():
        if len(occurrences) > 1:
            named = ", ".join(f"hashtags[{i}]={kw!r}" for i, kw in occurrences)
            problems.append(f"keyword {key!r} is duplicated (case-insensitive) across: {named}")

    if problems:
        logger.error(
            "%s has %d problem(s) -- refusing to run until these are fixed:\n  - %s",
            CONFIG_PATH,
            len(problems),
            "\n  - ".join(problems),
        )
        raise ValueError(f"{CONFIG_PATH} failed validation ({len(problems)} problem(s)); see log for details.")


def select_enabled_hashtags(config: dict) -> list:
    """Enabled {id, keyword, enabled} entries from config, sorted by id."""
    entries = config.get("hashtags", [])
    enabled = [e for e in entries if e.get("enabled", True) and e.get("keyword")]
    return sorted(enabled, key=lambda e: e["id"])


def load_batch_cursor(logger: logging.Logger, pipeline_logger: MastodonPipelineRunLogger) -> int | None:
    """Id of the last hashtag entry processed, so runs can pick up after it."""
    if not BATCH_CURSOR_FILE.exists():
        return None
    try:
        with open(BATCH_CURSOR_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("last_processed_id")
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read %s (%s); starting from the first hashtag.", BATCH_CURSOR_FILE, exc)
        pipeline_logger.warning(f"Could not read {BATCH_CURSOR_FILE} ({exc}); starting from the first hashtag.")
        return None


def save_batch_cursor(last_processed_id: int) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(BATCH_CURSOR_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_processed_id": last_processed_id}, f)


def select_batch(entries: list, last_processed_id: int | None, batch_size: int) -> list:
    """Next rotating slice of `entries` to process, wrapping back to the start.

    Tracked by each entry's stable "id" (not list position), so edits to the
    config between runs don't desync the rotation.
    """
    if not entries:
        return []
    if batch_size >= len(entries):
        return entries

    if last_processed_id is None:
        start_pos = 0
    else:
        start_pos = next(
            (i for i, e in enumerate(entries) if e["id"] > last_processed_id),
            0,  # nothing left after the cursor -- wrap around to the start
        )

    batch = entries[start_pos : start_pos + batch_size]
    if len(batch) < batch_size:
        remaining = batch_size - len(batch)
        already_in_batch = {e["id"] for e in batch}
        batch += [e for e in entries[:remaining] if e["id"] not in already_in_batch]
    return batch


def load_state(logger: logging.Logger, pipeline_logger: MastodonPipelineRunLogger) -> tuple[set, dict]:
    """Read output.jsonl once, returning (known_ids, cursor_by_hashtag).

    known_ids is every post id already stored, across all hashtags -- used
    for dedup (a post matching two tracked hashtags must only be stored
    once). cursor_by_hashtag is {hashtag: highest_id_seen}, built in this
    same single pass instead of collect_hashtag() re-scanning the whole
    archive once per hashtag it processes.

    Unlike a single JSON array, one bad line here doesn't put the rest of
    the archive in doubt -- each line is independent, so a line that fails
    to parse (e.g. a partial line from an interrupted append) is skipped
    with a loud warning instead of aborting the whole run.
    """
    known_ids: set = set()
    cursor_by_hashtag: dict = {}

    if not OUTPUT_FILE.exists():
        return known_ids, cursor_by_hashtag

    with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
        for line_num, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                post = json.loads(line)
            except json.JSONDecodeError as exc:
                logger.warning("Skipping unreadable line %d in %s (%s)", line_num, OUTPUT_FILE, exc)
                pipeline_logger.warning(f"Skipping unreadable line {line_num} in {OUTPUT_FILE} ({exc})")
                continue

            pid = post.get("id")
            if pid is None:
                continue
            known_ids.add(pid)

            hashtag = post.get("matched_hashtag")
            if not hashtag:
                continue
            try:
                pid_int = int(pid)
            except (TypeError, ValueError):
                continue
            if pid_int > cursor_by_hashtag.get(hashtag, -1):
                cursor_by_hashtag[hashtag] = pid_int

    return known_ids, cursor_by_hashtag


def append_posts(new_posts: list, logger: logging.Logger) -> None:
    """Append newly collected posts to output.jsonl, one JSON object per line.

    Never rewrites or reads back existing lines -- cost is proportional to
    how many new posts this run found, not to the size of the archive.
    """
    if not new_posts:
        return
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
        for post in new_posts:
            f.write(json.dumps(post, ensure_ascii=False))
            f.write("\n")
    logger.info("Appended %d new post(s) to %s", len(new_posts), OUTPUT_FILE)


def html_to_text(html: str) -> str:
    if not html:
        return ""
    return unescape(TAG_RE.sub(" ", html)).strip()


def simplify_post(raw: dict, matched_hashtag: str) -> dict:
    account = raw.get("account") or {}
    return {
        "id": raw.get("id"),
        "url": raw.get("url"),
        "created_at": raw.get("created_at"),
        "edited_at": raw.get("edited_at"),
        "language": raw.get("language"),
        "visibility": raw.get("visibility"),
        "sensitive": raw.get("sensitive"),
        "spoiler_text": raw.get("spoiler_text"),
        "content_html": raw.get("content"),
        "content_text": html_to_text(raw.get("content")),
        "reblogs_count": raw.get("reblogs_count"),
        "favourites_count": raw.get("favourites_count"),
        "replies_count": raw.get("replies_count"),
        "tags": [t.get("name") for t in raw.get("tags", [])],
        "media_attachments": [
            {
                "type": m.get("type"),
                "url": m.get("url"),
                "description": m.get("description"),
            }
            for m in raw.get("media_attachments", [])
        ],
        "account": {
            "id": account.get("id"),
            "acct": account.get("acct"),
            "display_name": account.get("display_name"),
            "url": account.get("url"),
            "bot": account.get("bot"),
            "followers_count": account.get("followers_count"),
        },
        "matched_hashtag": matched_hashtag,
        "collected_at": datetime.now(timezone.utc).isoformat(),
    }


def seconds_until_reset(reset_iso: str | None) -> float:
    if not reset_iso:
        return 60.0
    try:
        reset_dt = datetime.fromisoformat(reset_iso.replace("Z", "+00:00"))
        delta = (reset_dt - datetime.now(timezone.utc)).total_seconds()
        return max(delta, 1.0) + 1.0
    except ValueError:
        return 60.0


def extract_query_param(url: str, key: str) -> str | None:
    values = parse_qs(urlparse(url).query).get(key)
    return values[0] if values else None


def parse_created_at(created_at: str | None) -> datetime | None:
    if not created_at:
        return None
    try:
        return datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_hashtag_page(
    session: requests.Session,
    hashtag: str,
    params: dict,
    logger: logging.Logger,
    pipeline_logger: MastodonPipelineRunLogger,
) -> requests.Response | None:
    url = f"{INSTANCE}/api/v1/timelines/tag/{hashtag}"

    for attempt in range(1, MAX_RETRIES + 1):
        pipeline_logger.increment_api_requests()
        try:
            resp = session.get(url, params=params, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            logger.warning(
                "Network error on %s (attempt %d/%d): %s", url, attempt, MAX_RETRIES, exc
            )
            pipeline_logger.warning(f"Network error on {url}: {exc}")
            time.sleep(BACKOFF_BASE**attempt)
            continue

        remaining = resp.headers.get("X-Ratelimit-Remaining")
        reset = resp.headers.get("X-Ratelimit-Reset")
        logger.info(
            "GET %s -> %s (remaining=%s, reset=%s)", resp.url, resp.status_code, remaining, reset
        )
        pipeline_logger.set_rate_limit(remaining=remaining, reset_iso=reset)

        if resp.status_code == 429:
            wait = seconds_until_reset(reset)
            logger.warning("Rate limited. Sleeping %.1fs until reset.", wait)
            pipeline_logger.warning("Rate limited (429)")
            time.sleep(wait)
            continue

        if resp.status_code >= 500:
            logger.warning("Server error %s (attempt %d/%d)", resp.status_code, attempt, MAX_RETRIES)
            pipeline_logger.warning(f"Server error {resp.status_code}")
            time.sleep(BACKOFF_BASE**attempt)
            continue

        try:
            resp.raise_for_status()
        except requests.HTTPError as exc:
            logger.error("Giving up on %s: %s", url, exc)
            pipeline_logger.log_run_error(f"Giving up on {url}: {exc}")
            return None

        if remaining is not None and int(remaining) <= RATE_LIMIT_FLOOR:
            wait = seconds_until_reset(reset)
            logger.info("Rate limit nearly exhausted. Sleeping %.1fs before next request.", wait)
            time.sleep(wait)

        return resp

    logger.error("Giving up on %s after %d attempts", url, MAX_RETRIES)
    pipeline_logger.log_run_error(f"Giving up on {url} after {MAX_RETRIES} attempts")
    return None


def collect_hashtag(
    session: requests.Session,
    hashtag: str,
    known_ids: set,
    cursor_lookup: dict,
    new_posts: list,
    limit: int,
    max_pages: int,
    window_hours: int,
    logger: logging.Logger,
    pipeline_logger: MastodonPipelineRunLogger,
) -> int:
    since_id = cursor_lookup.get(hashtag)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    logger.info(
        "Collecting #%s (known total=%d, since_id for this tag=%s, window=last %dh, cutoff=%s)",
        hashtag,
        len(known_ids),
        since_id,
        window_hours,
        cutoff.isoformat(),
    )

    page_params: dict = {"limit": limit}
    if since_id is not None:
        page_params["since_id"] = str(since_id)

    new_count = 0
    pages_fetched = 0

    while pages_fetched < max_pages:
        resp = fetch_hashtag_page(session, hashtag, page_params, logger, pipeline_logger)
        pages_fetched += 1
        if resp is None:
            break

        batch = resp.json()
        if not batch:
            break

        reached_known = False
        reached_old = False
        for raw_post in batch:
            pid = raw_post.get("id")
            if since_id is not None and int(pid) <= since_id:
                reached_known = True
                continue

            created_at = parse_created_at(raw_post.get("created_at"))
            if created_at is not None and created_at < cutoff:
                # Batches come back newest-first, so once one post is older
                # than the window, every post after it in this run is too.
                reached_old = True
                continue

            if pid not in known_ids:
                known_ids.add(pid)
                new_posts.append(simplify_post(raw_post, hashtag))
                new_count += 1
                pid_int = int(pid)
                if pid_int > cursor_lookup.get(hashtag, -1):
                    cursor_lookup[hashtag] = pid_int

        next_link = resp.links.get("next", {}).get("url")
        if reached_known or reached_old or not next_link or len(batch) < limit:
            break

        next_max_id = extract_query_param(next_link, "max_id")
        page_params = {"max_id": next_max_id, "limit": limit}

    if pages_fetched >= max_pages:
        logger.info(
            "#%s: hit max_pages_per_run (%d) -- more history may remain, "
            "will continue from since_id next run",
            hashtag,
            max_pages,
        )
        pipeline_logger.increment_pagination_cap_hits()

    logger.info("#%s: +%d new posts (known total across all hashtags=%d)", hashtag, new_count, len(known_ids))
    return new_count


def main() -> None:
    logger = setup_logging()
    logger.info("=== Collection run started ===")

    pipeline_logger = MastodonPipelineRunLogger()
    pipeline_logger.start()

    if not acquire_lock(logger, pipeline_logger):
        pipeline_logger.finish_skipped("Another run already in progress (lock held).")
        return

    try:
        try:
            try:
                config = load_config(logger, pipeline_logger)
            except FileNotFoundError:
                logger.error("Config file not found at %s", CONFIG_PATH)
                pipeline_logger.set_config_invalid()
                pipeline_logger.log_run_error(f"Config file not found at {CONFIG_PATH}")
                pipeline_logger.finish_failed("Config file not found.")
                return
            except json.JSONDecodeError as exc:
                logger.error("Config file is not valid JSON: %s", exc)
                pipeline_logger.set_config_invalid()
                pipeline_logger.log_run_error(f"Config file is not valid JSON: {exc}")
                pipeline_logger.finish_failed("Config file is not valid JSON.")
                return

            try:
                validate_config(config, logger)
            except ValueError as exc:
                pipeline_logger.set_config_invalid()
                pipeline_logger.log_error(exc, "Config validation failed")
                pipeline_logger.finish_failed("Config validation failed.")
                raise

            limit = config.get("limit_per_request", 40)
            max_pages = config.get("max_pages_per_run", 20)
            window_hours = config.get("window_hours", COLLECT_WINDOW_HOURS)
            batch_size = config.get("hashtags_per_run", HASHTAGS_PER_RUN)

            enabled_entries = select_enabled_hashtags(config)
            pipeline_logger.set_items_enabled_total(len(enabled_entries))
            if not enabled_entries:
                logger.info("Nothing to do -- exiting.")
                pipeline_logger.finish_skipped("No hashtags enabled in config.")
                return

            last_processed_id = load_batch_cursor(logger, pipeline_logger)
            batch = select_batch(enabled_entries, last_processed_id, batch_size)
            pipeline_logger.set_items_in_batch(len(batch))
            logger.info(
                "Batch for this run (%d of %d enabled): %s",
                len(batch),
                len(enabled_entries),
                ", ".join(f"#{e['keyword']}(id={e['id']})" for e in batch),
            )

            session = requests.Session()
            session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

            known_ids, cursor_lookup = load_state(logger, pipeline_logger)
            new_posts: list = []
            total_new = 0
            try:
                for entry in batch:
                    hashtag = entry["keyword"]
                    try:
                        new_count = collect_hashtag(
                            session, hashtag, known_ids, cursor_lookup, new_posts,
                            limit, max_pages, window_hours, logger, pipeline_logger,
                        )
                        total_new += new_count
                        pipeline_logger.increment_posts_new(new_count)
                    except Exception as exc:
                        logger.exception("Unhandled error collecting #%s", hashtag)
                        pipeline_logger.log_error(exc)
                    finally:
                        pipeline_logger.increment_items_processed()
                    time.sleep(COURTESY_PAUSE)
            finally:
                append_posts(new_posts, logger)

            pipeline_logger.set_posts_stored_total(len(known_ids))
            save_batch_cursor(batch[-1]["id"])
            logger.info("=== Collection run finished: %d new posts total ===", total_new)

            if pipeline_logger.error_count > 0:
                pipeline_logger.finish_partial_success()
            else:
                pipeline_logger.finish_success()
        except Exception as exc:
            if pipeline_logger.status == "running":
                pipeline_logger.log_error(exc)
                pipeline_logger.finish_failed(pipeline_logger.map_exception(exc))
            raise
    finally:
        release_lock()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.getLogger("mastodon_collector").exception("Unhandled error -- aborting run.")
        sys.exit(1)
