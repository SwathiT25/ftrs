r"""Push parked posts and queued pipeline runs to the DB.

    python src\push_pending.py            push once (Juniper must be on)
    python src\push_pending.py --watch    background mode: wait for the scraper
                                          to finish and for the DB to become
                                          reachable (Juniper on), push, exit

--watch is started automatically by baidu_tieba_data.py about 2 minutes after
scraping begins, so you only need to switch ExpressVPN off and Juniper on.
"""

import sys
import time

from baidu_tieba_data import (
    DB_ENGINE, PENDING_FILE, PUSHER_LOCK, SCRAPER_LOCK, SCRAPER_LOCK_MAX_AGE,
    PUSHER_LOCK_MAX_AGE, CONFIG_PATH,
    _anything_pending, _count_by_run, _db_reachable, _load_json_list,
    _lock_fresh, _remove_lock, _save_pending, _short_error, _touch_lock,
    _upsert_with_retry, flush_pending_runs, logger, reap_stale_runs,
)

import json


def push_once():
    """One push attempt. Returns 0 when everything pending was stored."""
    if not _db_reachable(DB_ENGINE):
        print("DB unreachable. Turn the VPN off / connect Juniper, retry.")
        return 1

    pending = _load_json_list(PENDING_FILE)
    counts = _count_by_run(pending)

    if pending:
        result, error = _upsert_with_retry(pending, {})
        if result is None:
            print(f"Post upsert failed: {error}")
            logger.error("[PUSHER] post upsert failed: %s", error)
            return 1
        _save_pending([])
        print(f"Posts upserted: {result}")
        logger.info("[PUSHER] Posts upserted: %s", result)
    else:
        print("No pending posts.")

    stored = flush_pending_runs(counts)
    print(f"Run logs stored: {stored}")
    logger.info("[PUSHER] Run logs stored: %s", stored)

    closed = reap_stale_runs()
    if closed:
        print(f"Stale RUNNING runs closed as FAILED: {closed}")

    return 0


def _settings():
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        cfg = cfg.get("BAIDU_TIEBA", {})
    except Exception:
        cfg = {}
    return (
        max(5.0, float(cfg.get("DB_WATCHER_POLL", 10))),
        float(cfg.get("DB_WATCHER_MAX_HOURS", 6)) * 3600,
    )


def watch():
    """Wait for scraper to finish + DB to be reachable, push, then exit."""
    if _lock_fresh(PUSHER_LOCK, PUSHER_LOCK_MAX_AGE):
        print("Another background pusher is already running.")
        return 0

    poll, max_seconds = _settings()
    deadline = time.time() + max_seconds
    _touch_lock(PUSHER_LOCK)
    logger.info("[PUSHER] Watching: will push as soon as the scraper is done "
                "and the DB is reachable (Juniper on).")

    try:
        while time.time() < deadline:
            _touch_lock(PUSHER_LOCK)

            if _lock_fresh(SCRAPER_LOCK, SCRAPER_LOCK_MAX_AGE):
                time.sleep(poll)             # scraper still running
                continue

            if not _anything_pending():
                logger.info("[PUSHER] Nothing pending. Done.")
                return 0

            if _db_reachable(DB_ENGINE):
                DB_ENGINE.dispose()          # drop connections from the old route
                try:
                    code = push_once()
                except Exception as exc:
                    logger.error("[PUSHER] push failed: %s", _short_error(exc))
                    code = 1
                if code == 0 and not _anything_pending():
                    logger.info("[PUSHER] Everything pushed. Done.")
                    return 0

            time.sleep(poll)

        logger.error("[PUSHER] Gave up after %.1fh. Run push_pending.py "
                     "manually once Juniper is connected.", max_seconds / 3600)
        return 1
    finally:
        _remove_lock(PUSHER_LOCK)


if __name__ == "__main__":
    sys.exit(watch() if "--watch" in sys.argv[1:] else push_once())