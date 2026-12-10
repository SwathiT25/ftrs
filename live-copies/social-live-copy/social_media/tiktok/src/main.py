"""CLI entrypoint: python -m src.main [options]

Orchestrates a full scraping run: loads config, validates the API token,
iterates enabled keywords, and applies the same CLI-level settings to
each keyword's scrape.

main() also accepts an explicit argv list (e.g. main(["--batch-size",
"10"])) instead of reading the process's real sys.argv, so it can be
called directly from other Python code - e.g. run_scheduler.py - without
that code's own command-line arguments being misinterpreted as scraper
flags.
"""

import argparse
import logging
import os
import sys
from typing import List, Optional

from dotenv import load_dotenv
from ensembledata.api import EDClient, EDError
from filelock import FileLock, Timeout

from src.config_loader import ConfigError, load_keywords
from src.logger_setup import setup_logging
from src.progress import load_progress, reset_progress, save_progress
from src.scraper import get_posts_path, load_existing_post_ids, scrape_keyword

# TikTokPipelineRunLogger.py lives in this platform's own utils/ folder,
# not on the normal Python path -- the folder name "Tik Tok" has a literal
# space, which breaks a dotted `from ... import` the same way a package
# name needs to be a valid identifier. Adding utils/ itself to sys.path and
# importing it flatly sidesteps that entirely (same fix Mastodon.Social's
# dot needed).
_UTILS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "utils")
if _UTILS_DIR not in sys.path:
    sys.path.insert(0, _UTILS_DIR)

from TikTokPipelineRunLogger import TikTokPipelineRunLogger

VALID_PERIODS = {"0", "1", "7", "30", "90", "180"}

# If this many keywords in a row fail with an EDError before fetching any
# data at all, treat it as a systemic API problem (e.g. an expired/invalid
# subscription) rather than a per-keyword issue, and abort the rest of the
# run instead of burning through every remaining keyword the same way.
CONSECUTIVE_ED_ERROR_LIMIT = 3


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape TikTok posts via the EnsembleData Keyword Search endpoint."
    )
    parser.add_argument(
        "--config", default="config/keywords.json",
        help="Legacy; keywords now come from public.monitor_targets. Only used as the progress-file key (default: config/keywords.json)",
    )
    parser.add_argument(
        "--outdir", default="output",
        help="Directory to write CSV/JSON output to (default: output)",
    )
    parser.add_argument(
        "--logdir", default="logs",
        help="Directory to write log files to (default: logs)",
    )
    parser.add_argument(
        "--period", default="1", choices=sorted(VALID_PERIODS),
        help="Lookback window in days: one of 0,1,7,30,90,180 (default: 1)",
    )
    parser.add_argument(
        "--sorting", default="0",
        help="Sorting mode passed through to the API (default: 0)",
    )
    parser.add_argument(
        "--country", default="",
        help="Two-letter country code filter, empty string for no filter (default: '')",
    )
    parser.add_argument(
        "--match-exactly", action="store_true",
        help="Match the keyword exactly (returns up to 10 posts/call instead of 20)",
    )
    parser.add_argument(
        "--author-stats", action="store_true",
        help="Fetch author stats. Increases unit cost to (1 + posts_returned) per call. Off by default.",
    )
    parser.add_argument(
        "--max-posts", type=int, default=50,
        help="Maximum number of posts to collect per keyword (default: 50)",
    )
    parser.add_argument(
        "--batch-size", type=int, default=100,
        help=(
            "Process this many enabled keywords in this run, in ascending id order, "
            "continuing from wherever the last run left off (0 = no batching, process "
            "every enabled keyword every run). Once the highest id is passed, the next "
            "batch wraps back around to the lowest id - this rotation never stops on "
            "its own. Progress (the last processed id) is tracked in "
            "<logdir>/progress.json."
        ),
    )
    parser.add_argument(
        "--reset-progress", action="store_true",
        help="Clear the saved batch cursor before running, so this run starts from the lowest keyword id again.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    load_dotenv()

    args = parse_args(argv)
    logger = setup_logging(args.logdir)

    pipeline_logger = TikTokPipelineRunLogger()
    # 'tiktok_scraper' has propagate=False: hand it to the legacy logger so the central
    # bridge attaches its handler there and every scraper log line reaches central logs.
    pipeline_logger.logger = logger
    pipeline_logger.start()

    lock_path = os.path.join(args.logdir, ".scraper.lock")
    lock = FileLock(lock_path, timeout=0)
    try:
        with lock:
            return _run(args, logger, pipeline_logger)
    except Timeout:
        logger.warning(
            "Another run is already in progress (lock file %s is held by another "
            "process). Skipping this run rather than writing to the shared output "
            "files concurrently - it will be picked up on the next scheduled run.",
            lock_path,
        )
        pipeline_logger.set_lock_conflict()
        pipeline_logger.finish_skipped("Another run already in progress (lock held).")
        print(
            "Skipped: another run is already in progress "
            f"(lock: {lock_path}). Try again shortly."
        )
        return 0


def _run(args: argparse.Namespace, logger: logging.Logger, pipeline_logger: TikTokPipelineRunLogger) -> int:
    """The actual scrape run, executed while main() holds the whole-run
    lock. Split out from main() purely so the lock-acquire/skip logic
    doesn't have to wrap (and re-indent) this entire function body.

    The whole body runs inside a try/except that guarantees pipeline_logger
    always gets a finish_*() call, even for a genuinely unanticipated
    exception (e.g. EDClient construction itself failing) that none of the
    specific paths below already handle -- the `if pipeline_logger.status
    == "running":` guard means an already-finished row (any of the
    explicit finish_*() calls below) is never double-finished, and the
    original exception is always re-raised afterward so this function's
    crash/propagation behavior is otherwise unchanged.
    """
    try:
        logger.info("=== TikTok keyword scraper run starting ===")
        logger.info(
            "Settings: period=%s sorting=%s country=%r match_exactly=%s "
            "author_stats=%s max_posts=%d config=%s outdir=%s batch_size=%d",
            args.period, args.sorting, args.country, args.match_exactly,
            args.author_stats, args.max_posts, args.config, args.outdir,
            args.batch_size,
        )
        pipeline_logger.set_run_settings({
            "period": args.period,
            "sorting": args.sorting,
            "country": args.country,
            "match_exactly": args.match_exactly,
            "author_stats": args.author_stats,
            "max_posts": args.max_posts,
            "config": args.config,
            "outdir": args.outdir,
            "batch_size": args.batch_size,
        })

        token = os.environ.get("ENSEMBLEDATA_TOKEN")
        if not token:
            logger.error(
                "ENSEMBLEDATA_TOKEN environment variable is not set. "
                "Set it (see .env.example) before running the scraper."
            )
            pipeline_logger.set_token_missing()
            pipeline_logger.log_run_error("ENSEMBLEDATA_TOKEN environment variable is not set.")
            pipeline_logger.finish_failed("ENSEMBLEDATA_TOKEN not set.")
            return 1

        try:
            keywords = load_keywords(args.config)
        except ConfigError as exc:
            logger.error("Failed to load config: %s", exc)
            pipeline_logger.set_config_invalid()
            pipeline_logger.log_run_error(f"Failed to load config: {exc}")
            pipeline_logger.finish_failed("Failed to load config.")
            return 1

        pipeline_logger.set_items_enabled_total(len(keywords))

        if not keywords:
            logger.warning("No enabled keywords found in public.monitor_targets (tiktok/keyword). Nothing to do.")
            logger.info("=== TikTok keyword scraper run finished ===")
            pipeline_logger.finish_skipped("No enabled keywords found.")
            return 0

        progress_path = os.path.join(args.logdir, "progress.json")
        batch_mode = args.batch_size > 0

        if batch_mode and args.reset_progress:
            reset_progress(progress_path)

        if batch_mode:
            last_processed_id = None if args.reset_progress else load_progress(progress_path, args.config)

            sorted_keywords = sorted(keywords, key=lambda kw: kw[0])
            total = len(sorted_keywords)

            if last_processed_id is None:
                start_index = 0
            else:
                start_index = next(
                    (i for i, (kid, _) in enumerate(sorted_keywords) if kid > last_processed_id),
                    0,  # every id <= last_processed_id -> wrap back to the start
                )

            take = min(args.batch_size, total)
            if args.batch_size > total:
                logger.warning(
                    "Batch mode: --batch-size=%d is larger than the number of enabled "
                    "keywords (%d); processing all %d available keyword(s) this run instead",
                    args.batch_size, total, total,
                )
                pipeline_logger.warning(
                    f"--batch-size={args.batch_size} is larger than the number of "
                    f"enabled keywords ({total})"
                )

            keywords_to_process = [sorted_keywords[(start_index + i) % total] for i in range(take)]
            wrapped = (start_index + take) > total

            logger.info(
                "Batch mode: processing %d keyword(s) this run (batch_size=%d, %d total "
                "enabled, starting after id=%s), ids=%s%s",
                len(keywords_to_process), args.batch_size, total, last_processed_id,
                [kid for kid, _ in keywords_to_process],
                " [wrapped around to the start of the list]" if wrapped else "",
            )
        else:
            keywords_to_process = keywords

        pipeline_logger.set_items_in_batch(len(keywords_to_process))

        client = EDClient(token)

        seen_ids = load_existing_post_ids(get_posts_path(args.outdir))
        logger.info(
            "Loaded %d existing post_id(s) from %s for this run's dedup set",
            len(seen_ids), get_posts_path(args.outdir),
        )

        results = {}
        consecutive_ed_errors = 0
        aborted_due_to_ed_error = False
        for keyword_id, keyword in keywords_to_process:
            try:
                count = scrape_keyword(
                    client=client,
                    keyword_id=keyword_id,
                    keyword=keyword,
                    outdir=args.outdir,
                    period=args.period,
                    sorting=args.sorting,
                    country=args.country,
                    match_exactly=args.match_exactly,
                    get_author_stats=args.author_stats,
                    max_posts=args.max_posts,
                    seen_ids=seen_ids,
                    pipeline_logger=pipeline_logger,
                )
                results[keyword_id] = count
                pipeline_logger.increment_posts_new(count)
                consecutive_ed_errors = 0
            except EDError as exc:
                logger.error(
                    "Keyword id=%s (%r) failed before fetching any data: "
                    "status_code=%s detail=%r",
                    keyword_id, keyword, exc.status_code, exc.detail,
                )
                pipeline_logger.log_error(
                    exc,
                    f"EnsembleData API error (status_code={exc.status_code}, detail={exc.detail!r})",
                )
                results[keyword_id] = 0
                consecutive_ed_errors += 1
                if consecutive_ed_errors >= CONSECUTIVE_ED_ERROR_LIMIT:
                    logger.error(
                        "Aborting run after %d consecutive API error(s) (status_code=%s, "
                        "detail=%r). This may indicate an expired or invalid "
                        "subscription/token, or a temporary account-level API issue - "
                        "check your EnsembleData account. The rotation cursor will NOT "
                        "be advanced, so the next run retries starting from these same "
                        "keywords.",
                        consecutive_ed_errors, exc.status_code, exc.detail,
                    )
                    pipeline_logger.set_aborted_due_to_systemic_error()
                    aborted_due_to_ed_error = True
                    break
            except Exception as exc:
                logger.exception(
                    "Unhandled exception while processing keyword id=%s (%r); "
                    "continuing to next keyword", keyword_id, keyword,
                )
                pipeline_logger.log_error(exc)
                results[keyword_id] = 0
            finally:
                pipeline_logger.increment_items_processed()

        if aborted_due_to_ed_error:
            if batch_mode:
                logger.info(
                    "Batch mode: progress cursor not advanced due to the abort above; "
                    "the next run will retry starting from the same keywords."
                )
        elif batch_mode and keywords_to_process:
            new_last_processed_id = keywords_to_process[-1][0]
            save_progress(progress_path, args.config, new_last_processed_id)
            logger.info(
                "Batch mode: last_processed_id is now %s. The next run continues from "
                "there (wrapping back to the lowest id once the list is exhausted).",
                new_last_processed_id,
            )

        pipeline_logger.set_posts_stored_total(len(seen_ids))

        logger.info("=== Run summary ===")
        for keyword_id, count in results.items():
            logger.info("Keyword id=%s: %d posts collected", keyword_id, count)
        logger.info("Total posts collected across all keywords: %d", sum(results.values()))
        if aborted_due_to_ed_error:
            logger.warning(
                "Run aborted early due to repeated API errors - only %d of %d "
                "selected keyword(s) were attempted this run.",
                len(results), len(keywords_to_process),
            )
        logger.info("=== TikTok keyword scraper run finished ===")

        print(f"Done. Collected {sum(results.values())} posts across {len(results)} keyword(s).")
        print(f"Results in: {args.outdir}/  |  Logs in: {args.logdir}/")
        if aborted_due_to_ed_error:
            pipeline_logger.finish_failed(
                f"Aborted after {consecutive_ed_errors} consecutive API error(s) - "
                "check your EnsembleData subscription/quota."
            )
            print(
                "Run aborted early after repeated API errors (see the log for details - "
                "possibly an expired/invalid subscription). The rotation cursor was not "
                "advanced; run again once resolved to retry the same keywords."
            )
            return 1
        if batch_mode and keywords_to_process:
            print(f"Batch mode: last processed id = {keywords_to_process[-1][0]}. Run again to continue the rotation.")

        if pipeline_logger.error_count > 0:
            pipeline_logger.finish_partial_success()
        else:
            pipeline_logger.finish_success()

        return 0
    except Exception as exc:
        if pipeline_logger.status == "running":
            pipeline_logger.log_error(exc)
            pipeline_logger.finish_failed(pipeline_logger.map_exception(exc))
        raise


if __name__ == "__main__":
    sys.exit(main())
