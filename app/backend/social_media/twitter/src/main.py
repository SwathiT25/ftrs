"""
main.py
-------
Entry point. Orchestrates the full pipeline:

    usernames.xlsx
        -> for each username: user_info -> user_tweets (paginated)
        -> save raw JSON
        -> parse into flat rows
        -> upsert into SQLite (dedup on tweet_id)
    -> export the full deduped dataset from SQLite to output/tweets.xlsx

Run with:
    python main.py
"""

import json
import sys
import time

try:
    from tqdm import tqdm  # type: ignore
except Exception:  # pragma: no cover - fallback when tqdm isn't available
    # Minimal fallback: iterator passthrough that mimics tqdm signature used here
    def tqdm(iterable, desc=None, unit=None):
        class _TqdmFallback:
            def __init__(self, it):
                self._it = iter(it)
            def __iter__(self):
                return self
            def __next__(self):
                return next(self._it)
        return _TqdmFallback(iterable)

from config import (
    ENSEMBLEDATA_TOKEN,
    DATABASE_URL,
    RAW_JSON_DIR,
    REQUEST_DELAY_SECONDS,
)
from logger import get_logger
from excel_writer import write_tweets_excel, write_profiles_excel
from batch_state import get_next_batch
from json_writer import write_tweets_json, write_profiles_json
import database
import collector
from collector import (
    InvalidUsernameError,
    PrivateOrSuspendedError,
    QuotaExceededError,
    NetworkTimeoutError,
    HTTPError,
    EnsembleDataError,
)
import parser as parser_module
import postgres_writer
from postgres_writer import PostgresNotConfiguredError
import uuid
from datetime import datetime, timezone

log = get_logger(__name__)


def save_raw_json(username: str, endpoint_key: str, page_number: int, payload: dict) -> None:
    """Persist the raw API response so nothing is ever lost, even if parsing logic changes later."""
    safe_username = "".join(c for c in username if c.isalnum() or c in ("_", "-")) or "unknown"
    filename = RAW_JSON_DIR / f"{safe_username}_{endpoint_key}_page{page_number}.json"
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def process_username(username: str) -> dict:
    """
    Fetch user info + all pages of tweets for one username.
    Returns a small summary dict for end-of-run reporting.
    Never raises — all errors are caught and logged so one bad username
    doesn't kill the whole batch.
    """
    summary = {"username": username, "status": "ok", "tweets_new": 0, "tweets_seen": 0, "error": None}

    try:
        # ---- 1. User info -------------------------------------------------
        user_info_raw = collector.call_endpoint("user_info", username)
        save_raw_json(username, "user_info", 1, user_info_raw)
        user_row = parser_module.parse_user_info(user_info_raw)
        user_row["username"] = user_row.get("username") or username  # fallback if parsing missed it
        database.upsert_user(user_row)

        # The user_tweets endpoint expects a numeric id, not a username.
        # parser.parse_user_info() already walks the full nested path
        # (data.user.result.rest_id) to find this -- prefer that, and only
        # fall back to the shallower top-level checks / raw username if it
        # somehow came back empty.
        # IMPORTANT: X's GraphQL-style payloads put a base64-encoded id under
        # "id" (e.g. "VXNlcjo0NDE5NjM5Nw==") and the actual numeric Twitter
        # user id under "rest_id" (e.g. "44196397"). user_tweets needs the
        # numeric one.
        data_node = user_info_raw.get("data") or {}
        numeric_id = (
            user_row.get("rest_id")
            or user_info_raw.get("rest_id")
            or data_node.get("rest_id")
            or user_info_raw.get("id")
            or data_node.get("id")
        )
        if numeric_id is None:
            # As a last resort, some deployments accept the username directly
            # on user_tweets too — try it rather than giving up entirely.
            log.warning(
                "Could not find a numeric user id for @%s in user_info response; "
                "falling back to using the username directly on user_tweets.",
                username,
            )
            numeric_id = username

        # Profile-level fields fetched once per username per cycle, denormalized
        # onto every tweet row below (same pattern as `username` already is).
        # This is what feeds the author_* columns in the Postgres schema.
        author_info = {
            "author_id": str(numeric_id) if numeric_id is not None else None,
            "author_name": user_row.get("display_name"),
            "author_url": f"https://twitter.com/{username}",
            "author_profile_picture": user_row.get("profile_picture"),
            "is_verified": user_row.get("verified"),
        }

        time.sleep(REQUEST_DELAY_SECONDS)

        # ---- 2. Tweets (paginated) ----------------------------------------
        # Only fetch as many pages as are actually needed. The API returns
        # tweets newest-first, so the moment a page comes back with ZERO new
        # (all-duplicate) tweets, everything on every later page would just
        # be tweets we already collected in a previous cycle -- stop right
        # there instead of walking all the way to MAX_PAGES_PER_USER.
        #
        # This means: the very first run per username does a full backfill
        # (the database starts empty, so pages keep returning new tweets
        # until real history runs out). Every run after that is fast --
        # typically 1-2 API calls -- and if a username has posted nothing
        # new since the last cycle, it's a single call and straight on to
        # the next username.
        page_number = 0
        stopped_early = False
        for raw_page in collector.call_endpoint_paginated("user_tweets", numeric_id):
            page_number += 1
            save_raw_json(username, "user_tweets", page_number, raw_page)

            rows = parser_module.parse_user_tweets_page(raw_page, username, author_info=author_info)
            summary["tweets_seen"] += len(rows)
            inserted = database.insert_tweets(rows)
            summary["tweets_new"] += inserted

            if DATABASE_URL:
                try:
                    postgres_writer.upsert_posts(rows)
                except PostgresNotConfiguredError:
                    pass  # DATABASE_URL check above already guards this; defensive no-op
                except Exception as exc:  # noqa: BLE001 - Postgres being down must never kill the run
                    log.error("@%s: Postgres sync failed for this page -- %s", username, exc)

            if rows and inserted == 0:
                log.debug(
                    "@%s: page %d had 0 new tweets (already collected) -- "
                    "up to date, stopping early.",
                    username, page_number,
                )
                stopped_early = True
                break

        log.info(
            "@%s: saw %d tweet(s) across %d page(s), %d new after dedup%s",
            username, summary["tweets_seen"], page_number, summary["tweets_new"],
            " (up to date, stopped early)" if stopped_early else "",
        )

    except InvalidUsernameError as exc:
        summary["status"] = "invalid_username"
        summary["error"] = str(exc)
        log.error("@%s: invalid/not found — %s", username, exc)
    except PrivateOrSuspendedError as exc:
        summary["status"] = "private_or_suspended"
        summary["error"] = str(exc)
        log.error("@%s: private or suspended — %s", username, exc)
    except QuotaExceededError as exc:
        summary["status"] = "quota_exceeded"
        summary["error"] = str(exc)
        log.error("@%s: API quota exceeded — %s", username, exc)
    except NetworkTimeoutError as exc:
        summary["status"] = "timeout"
        summary["error"] = str(exc)
        log.error("@%s: network timeout — %s", username, exc)
    except HTTPError as exc:
        summary["status"] = "http_error"
        summary["error"] = str(exc)
        log.error("@%s: HTTP error — %s", username, exc)
    except EnsembleDataError as exc:
        summary["status"] = "api_error"
        summary["error"] = str(exc)
        log.error("@%s: API error — %s", username, exc)
    except Exception as exc:  # noqa: BLE001 - last-resort guard so batch keeps going
        summary["status"] = "unexpected_error"
        summary["error"] = str(exc)
        log.exception("@%s: unexpected error", username)

    return summary


def main() -> int:
    log.info("=== Twitter (X) collector starting ===")

    if not ENSEMBLEDATA_TOKEN:
        log.error(
            "ENSEMBLEDATA_TOKEN is not set. Create a .env file (see .env.example) "
            "with ENSEMBLEDATA_TOKEN=your-token-here and re-run."
        )
        return 1

    database.init_db()


    if DATABASE_URL:
        log.info("Postgres sync: ENABLED -- new/updated tweets will also be pushed to twitter_posts.")
    else:
        log.info("Postgres sync: disabled (no DATABASE_URL in .env) -- writing to local SQLite/JSON/Excel only.")

    try:
        usernames = get_next_batch()
    except (FileNotFoundError, ValueError) as exc:
        log.error(str(exc))
        return 1

    if not usernames:
        log.error("No enabled usernames found in usernames.json.")
        return 1

    summaries = []
    for username in tqdm(usernames, desc="Collecting tweets", unit="user"):
        summaries.append(process_username(username))
        time.sleep(REQUEST_DELAY_SECONDS)

    # ---- Export the full, deduped dataset from SQLite to Excel + JSON ----
    all_tweets = database.fetch_all_tweets()
    write_tweets_excel(all_tweets)
    write_tweets_json(all_tweets)

    all_users = database.fetch_all_users()
    write_profiles_excel(all_users)
    write_profiles_json(all_users)

    # ---- Final report -------------------------------------------------
    ok = [s for s in summaries if s["status"] == "ok"]
    failed = [s for s in summaries if s["status"] != "ok"]

    total_new = sum(s["tweets_new"] for s in summaries)

    if DATABASE_URL:
        try:
            import psycopg2
            from pipeline_runs_table import ensure_pipeline_runs_table
            _conn = psycopg2.connect(DATABASE_URL)
            ensure_pipeline_runs_table(_conn)
            _cur = _conn.cursor()
            _cur.execute(
                """
                INSERT INTO twitter_pipeline_runs
                    (run_id, pipeline_name, item_type, started_at, finished_at,
                     duration_seconds, status, items_loaded, items_processed,
                     rows_collected, rows_inserted, duplicates_skipped, warnings, errors)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(uuid.uuid4()), "twitter", "posts",
                    datetime.now(timezone.utc), datetime.now(timezone.utc),
                    0, "SUCCESS" if not failed else "FAILED",
                    len(usernames), len(summaries),
                    sum(s["tweets_seen"] for s in summaries), total_new,
                    0, len(failed), len(failed),
                ),
            )
            _conn.commit()
            _conn.close()
        except Exception as exc:
            log.error("Failed to log pipeline run to Postgres -- %s", exc)

    log.info("=== Run complete ===")
    log.info("Users processed OK: %d/%d", len(ok), len(summaries))
    log.info("Total new tweets inserted this run: %d", total_new)

    if failed:
        log.warning("Users with issues:")
        for s in failed:
            log.warning("  @%s -> %s (%s)", s["username"], s["status"], s["error"])

    return 0


if __name__ == "__main__":
    sys.exit(main())




