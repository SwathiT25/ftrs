"""CLI entrypoint: runs the Weibo Scraper actor for every enabled keyword in
the monitor_targets DB table (platform='weibo', target_type='keyword'), or a
single keyword via --keyword, appending deduped results to
output/output.jsonl. Also writes flat, per-line structured events to
logs/scraper.log for later debugging (see src/run_log.py)."""

import argparse
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from apify_client import ApifyClient
from dotenv import load_dotenv

from .apify_runner import (
    ActorRunError,
    RETRY_ATTEMPTS,
    default_date_range,
    get_account_limits,
    get_todays_actor_spend,
    run_search_weibo,
)
from .batching import load_last_processed_id, save_last_processed_id, select_batch
from .config_loader import ConfigError, find_keyword, get_enabled_keywords
from .db_loader import load_keywords_from_db
from .lockfile import LockAcquisitionError, ProcessLock
from .run_log import create_run_logger, fmt, new_run_id
from .run_summary import write_run_summary, write_run_summary_to_db
from .storage import OutputStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_SOCIAL_MEDIA_ROOT = str(PROJECT_ROOT.parent)      # social_media/ -> central_logging
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
try:  # central pipeline logging is fail-open: the scraper must run without it
    from central_logging.run_scope import central_run, current_run, report_run
except Exception:  # pragma: no cover
    def central_run(*_a, **_k):
        return lambda fn: fn

    def current_run():
        return None

    def report_run(*_a, **_k):
        return None

OUTPUT_PATH = PROJECT_ROOT / "output" / "output.jsonl"
RUN_SUMMARY_PATH = PROJECT_ROOT / "output" / "run_summary.jsonl"
BATCH_STATE_PATH = PROJECT_ROOT / "output" / "batch_state.json"
LOCK_PATH = PROJECT_ROOT / "output" / "scraper.lock"
LOG_PATH = PROJECT_ROOT / "logs" / "scraper.log"

logger = logging.getLogger(__name__)


def setup_logging():
    # Keywords are frequently Chinese text; some Windows terminals default
    # stdout/stderr to a non-UTF-8 codepage (e.g. cp1252), which would raise
    # UnicodeEncodeError when logging them. Force UTF-8 so logging never
    # crashes or silently drops lines regardless of the console's codepage.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def process_keyword(client, entry, max_pages, store, run_logger):
    keyword = entry["keyword"]
    logger.info("[%s] Starting search run (maxPages=%d)", keyword, max_pages)
    run_logger.info(f"[API] {fmt(Action='Calling Weibo Scraper', Keyword=repr(keyword))}")

    items, attempts, apify_run_id, dataset_id, cost_usd = run_search_weibo(
        client, entry, max_pages, run_logger
    )
    run_logger.info(f"[API] {fmt(RunId=apify_run_id, DatasetId=dataset_id)}")

    fetched = 0
    appended = 0
    skipped = 0
    rejected = 0
    write_failed = 0
    for row in items:
        fetched += 1
        try:
            result = store.record(row)
        except Exception as e:
            # store.record() already validates and shouldn't raise, but
            # this is the last line of defense: one unanticipated bad row
            # must never cost the rest of this keyword's results for the
            # run, the way it used to before validation existed.
            logger.warning("[%s] Unexpected error processing a row, skipping it: %s", keyword, e)
            rejected += 1
            continue

        if result == "appended":
            appended += 1
        elif result == "duplicate":
            skipped += 1
        elif result == "write_failed":
            write_failed += 1
        else:  # "rejected"
            rejected += 1

    logger.info(
        "[%s] Done. fetched=%d appended=%d skipped_duplicates=%d rejected=%d write_failed=%d",
        keyword, fetched, appended, skipped, rejected, write_failed,
    )
    run_logger.info(f"[COLLECTION] {fmt(Keyword=repr(keyword), Fetched=fetched)}")
    run_logger.info(f"[FILTER] {fmt(Keyword=repr(keyword), SkippedDuplicates=skipped, Rejected=rejected, WriteFailed=write_failed)}")
    run_logger.info(f"[OUTPUT] {fmt(Keyword=repr(keyword), NewPosts=appended, Attempts=attempts)}")

    return {
        "fetched": fetched,
        "appended": appended,
        "skipped": skipped,
        "rejected": rejected,
        "write_failed": write_failed,
        "cost_usd": cost_usd,
    }


def main():
    setup_logging()
    # override=True: when run repeatedly from a long-lived process (e.g. the
    # scheduler), python-dotenv otherwise leaves already-set env vars alone,
    # so edits to .env (BATCH_SIZE, MAX_PAGES, etc.) would silently never
    # take effect until the whole process restarted.
    load_dotenv(PROJECT_ROOT / ".env", override=True)

    parser = argparse.ArgumentParser(
        description="Bulk-scrape Weibo posts by keyword via the Apify Weibo Scraper actor."
    )
    parser.add_argument(
        "--keyword",
        help="Run only the entry matching this id or keyword text from keywords.json "
        "(runs even if 'enabled' is false; for testing a single keyword).",
    )
    args = parser.parse_args()
    _run(args)


# Opened after setup_logging()/load_dotenv() so the console handlers and the DB_* settings from
# .env are in place before central logging attaches itself.
@central_run("weibo", "weibo", target_type="KEYWORD")
def _run(args):
    run_started_at = time.monotonic()
    started_at = datetime.now(timezone.utc)
    run_id = new_run_id()
    run_logger, run_log_handler = create_run_logger(LOG_PATH, run_id)
    try:    # the per-run structured logger does not propagate to root: mirror it centrally too
        _central = current_run()
        if _central is not None:
            run_logger.logger.addHandler(_central.logging_handler())
    except Exception:
        pass
    run_logger.info("[EXECUTION] Weibo scraper started")

    total_fetched = total_appended = total_skipped = total_rejected = total_write_failed = 0
    failed_keywords = []
    error_messages = []
    warning_messages = []
    run_entries = []
    budget_stopped = False
    outcome = "aborted"  # overwritten below once we know how the run actually ended

    try:
        # Held for the rest of this run: prevents a second invocation (a
        # manual run overlapping a scheduled one, or two scheduler processes
        # started by mistake) from racing on output.jsonl/batch_state.json.
        # Fails fast (does not wait) if another instance already holds it.
        with ProcessLock(LOCK_PATH):
            token = os.environ.get("APIFY_API_TOKEN")
            if not token:
                logger.error("APIFY_API_TOKEN is not set. Copy .env.example to .env and fill it in.")
                run_logger.error("[STARTUP] Missing APIFY_API_TOKEN")
                sys.exit(1)

            try:
                max_pages = int(os.environ.get("MAX_PAGES", "5"))
            except ValueError:
                logger.error("MAX_PAGES in .env must be an integer.")
                run_logger.error("[STARTUP] Invalid MAX_PAGES (must be an integer)")
                sys.exit(1)
            if not (1 <= max_pages <= 50):
                logger.error("MAX_PAGES in .env must be between 1 and 50 (the actor's documented range).")
                run_logger.error("[STARTUP] Invalid MAX_PAGES (must be between 1 and 50)")
                sys.exit(1)

            try:
                batch_size = int(os.environ.get("BATCH_SIZE", "0"))
            except ValueError:
                logger.error("BATCH_SIZE in .env must be an integer.")
                run_logger.error("[STARTUP] Invalid BATCH_SIZE (must be an integer)")
                sys.exit(1)
            if batch_size < 0:
                logger.error("BATCH_SIZE in .env must be 0 (run all) or a positive integer.")
                run_logger.error("[STARTUP] Invalid BATCH_SIZE (must be 0 or positive)")
                sys.exit(1)

            daily_budget_usd = None
            raw_daily_budget = os.environ.get("DAILY_BUDGET_USD", "").strip()
            if raw_daily_budget:
                try:
                    daily_budget_usd = float(raw_daily_budget)
                except ValueError:
                    logger.error("DAILY_BUDGET_USD in .env must be a number.")
                    run_logger.error("[STARTUP] Invalid DAILY_BUDGET_USD (must be a number)")
                    sys.exit(1)
                if daily_budget_usd <= 0:
                    logger.error("DAILY_BUDGET_USD in .env must be a positive number (or unset to disable the cap).")
                    run_logger.error("[STARTUP] Invalid DAILY_BUDGET_USD (must be positive)")
                    sys.exit(1)

            start_day, end_day = default_date_range()
            run_logger.info(f"[CONFIG] {fmt(MaxPages=max_pages, BatchSize=batch_size, DateRange=f'{start_day}..{end_day}', DailyBudgetUsd=daily_budget_usd if daily_budget_usd is not None else 'disabled')}")

            try:
                entries = load_keywords_from_db()
            except ConfigError as e:
                logger.error("Failed to load keywords from database: %s", e)
                run_logger.error(f"[STARTUP] {fmt(Error=str(e))}")
                sys.exit(1)

            client = ApifyClient(token)
            account_limits = get_account_limits(client)
            run_logger.info(f"[ACCOUNT] {fmt(**account_limits)}")
            if account_limits.get("Status") == "auth_error":
                # Confirmed non-retryable at the account level: every keyword's
                # actor call would hit this same auth failure independently,
                # each wasting a full 3-attempt retry/backoff cycle for no
                # benefit (observed directly: ~65s wasted per keyword, repeated
                # across the whole batch). Catch it once, here, before any
                # keyword is even attempted.
                logger.error(
                    "Apify authentication failed (invalid/expired APIFY_API_TOKEN) — "
                    "aborting before attempting any keyword."
                )
                run_logger.error(
                    "[STARTUP] Apify authentication failed (invalid/expired "
                    "APIFY_API_TOKEN); aborting before any keyword runs"
                )
                sys.exit(1)

            spent_today = 0.0
            if daily_budget_usd is not None:
                day_start = datetime.now().astimezone().replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                spent_today = get_todays_actor_spend(client, day_start)
                run_logger.info(
                    f"[BUDGET] {fmt(SpentToday=f'${spent_today:.4f}', DailyBudget=f'${daily_budget_usd:.2f}')}"
                )

            is_batch_run = False

            if args.keyword:
                entry = find_keyword(entries, args.keyword)
                if entry is None:
                    logger.error("No keyword entry found matching id or text: %r", args.keyword)
                    run_logger.error(f"[STARTUP] {fmt(Error=f'No keyword entry matching {args.keyword!r}')}")
                    sys.exit(1)
                run_entries = [entry]
                mode_type = "single_keyword_test"
                resume_after_id = None
                logger.info("Running single keyword (test mode): %r", entry["keyword"])
            elif batch_size == 0:
                run_entries = get_enabled_keywords(entries)
                mode_type = "full_run"
                resume_after_id = None
                logger.info(
                    "Running all %d enabled keyword(s) out of %d configured (BATCH_SIZE=0)",
                    len(run_entries), len(entries),
                )
            else:
                is_batch_run = True
                enabled = get_enabled_keywords(entries)
                resume_after_id = load_last_processed_id(BATCH_STATE_PATH)
                run_entries = select_batch(enabled, batch_size, resume_after_id)
                mode_type = "batch"
                logger.info(
                    "Running batch of %d keyword(s) (BATCH_SIZE=%d, resuming after id=%r): ids=%s",
                    len(run_entries), batch_size, resume_after_id, [e["id"] for e in run_entries],
                )

            run_logger.info(f"[MODE] {fmt(Type=mode_type, ResumeAfterId=resume_after_id, Keywords=len(run_entries), Ids=[e['id'] for e in run_entries])}")

            if not run_entries:
                logger.warning("No keywords to run. Nothing to do.")
                outcome = "completed successfully"
                return

            store = OutputStore(OUTPUT_PATH, run_logger)

            last_attempted_entry_id = None
            for entry in run_entries:
                keyword = entry["keyword"]

                if daily_budget_usd is not None and spent_today >= daily_budget_usd:
                    logger.warning(
                        "Daily budget reached ($%.4f >= $%.2f) — stopping before keyword %r; "
                        "remaining keywords will run another day.",
                        spent_today, daily_budget_usd, keyword,
                    )
                    run_logger.warning(
                        f"[BUDGET] {fmt(SpentToday=f'${spent_today:.4f}', DailyBudget=f'${daily_budget_usd:.2f}', StoppedBeforeKeyword=repr(keyword))}"
                    )
                    budget_stopped = True
                    break

                try:
                    result = process_keyword(client, entry, max_pages, store, run_logger)
                    total_fetched += result["fetched"]
                    total_appended += result["appended"]
                    total_skipped += result["skipped"]
                    total_rejected += result["rejected"]
                    total_write_failed += result["write_failed"]
                    spent_today += result["cost_usd"]
                    if result["rejected"] or result["write_failed"]:
                        warning_messages.append(
                            f"{keyword}: {result['rejected']} rejected, "
                            f"{result['write_failed']} write failures"
                        )
                except ActorRunError as e:
                    logger.error("[%s] Failed: %s", keyword, e)
                    failed_keywords.append(keyword)
                    error_messages.append(f"{keyword}: {e}")
                    run_logger.error(f"[FAILURE] {fmt(Keyword=repr(keyword), Attempts=RETRY_ATTEMPTS, Error=str(e))}")
                    # Every attempt (even a failed one) is charged at least the
                    # one-time "Actor Start" event, so this must still count
                    # toward today's spend, or a keyword that fails every time
                    # would look free and the budget cap would undercount it.
                    spent_today += getattr(e, "cost_usd", 0.0)
                except Exception as e:
                    logger.exception("[%s] Unexpected error: %s", keyword, e)
                    failed_keywords.append(keyword)
                    error_messages.append(f"{keyword}: {e}")
                    run_logger.error(f"[FAILURE] {fmt(Keyword=repr(keyword), Error=str(e))}", exc_info=True)

                last_attempted_entry_id = entry["id"]

            if is_batch_run and last_attempted_entry_id is not None:
                # Only advance the cursor to the last keyword actually
                # attempted, not the last one originally selected for this
                # batch slice — if the budget cap cut the loop short, entries
                # after that point were never attempted and must not be
                # skipped on the next run.
                save_last_processed_id(BATCH_STATE_PATH, last_attempted_entry_id)
                logger.info("Saved batch cursor: last_processed_id=%r", last_attempted_entry_id)

            logger.info(
                "Batch complete. keywords_run=%d keywords_failed=%d total_fetched=%d "
                "total_appended=%d total_skipped_duplicates=%d total_rejected=%d "
                "total_write_failed=%d",
                len(run_entries), len(failed_keywords), total_fetched, total_appended,
                total_skipped, total_rejected, total_write_failed,
            )
            if failed_keywords:
                logger.warning("Failed keywords: %s", ", ".join(failed_keywords))

            if budget_stopped:
                outcome = "stopped (daily budget reached)"
            elif failed_keywords:
                outcome = "completed with errors"
            else:
                outcome = "completed successfully"
    except LockAcquisitionError as e:
        logger.error("%s", e)
        run_logger.error(f"[STARTUP] {fmt(Error=str(e))}")
        sys.exit(1)
    except Exception as e:
        outcome = "crashed"
        error_messages.append(str(e))
        logger.exception("Unexpected crash during run")
        run_logger.error(f"[FAILURE] {fmt(Error=str(e))}", exc_info=True)
        raise
    finally:
        duration_seconds = time.monotonic() - run_started_at
        run_logger.info(f"[SUMMARY] {fmt(KeywordsRun=len(run_entries), KeywordsFailed=len(failed_keywords), Fetched=total_fetched, Appended=total_appended, SkippedDuplicates=total_skipped, Rejected=total_rejected, WriteFailed=total_write_failed, BudgetStopped=budget_stopped, DurationSeconds=f'{duration_seconds:.2f}')}")
        run_logger.info(f"[EXECUTION] Weibo scraper {outcome}")
        run_log_handler.close()

        if outcome == "completed successfully":
            status = "success"
        elif outcome in ("completed with errors", "stopped (daily budget reached)"):
            status = "partial"
        else:  # "aborted" or "crashed"
            status = "failure"

        summary_fields = dict(
            run_id=run_id,
            pipeline_name="weibo",
            item_type="posts",
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            duration_seconds=round(duration_seconds, 2),
            status=status,
            items_loaded=len(run_entries),
            items_processed=len(run_entries),
            rows_collected=total_fetched,
            rows_inserted=total_appended,
            duplicates_skipped=total_skipped,
            warnings=total_rejected + total_write_failed,
            errors=len(failed_keywords),
            error_messages=error_messages,
            warning_messages=warning_messages,
        )
        write_run_summary(RUN_SUMMARY_PATH, **summary_fields)
        write_run_summary_to_db(**summary_fields)
        report_run(status=status, targets_loaded=len(run_entries), targets_processed=len(run_entries),
                   items_processed=total_fetched, items_saved=total_appended, duplicates=total_skipped,
                   errors=len(failed_keywords), message=f"Weibo scraper {outcome}")


if __name__ == "__main__":
    main()
