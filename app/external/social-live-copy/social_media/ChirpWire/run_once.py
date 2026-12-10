from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock, Timeout

_SOCIAL_MEDIA_ROOT = str(Path(__file__).resolve().parent.parent)   # social_media/ -> central_logging
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
try:  # central pipeline logging is fail-open: the collector must run without it
    from central_logging.run_scope import central_run, report_run
except Exception:  # pragma: no cover
    def central_run(*_a, **_k):
        return lambda fn: fn

    def report_run(*_a, **_k):
        return None

from chirpwire_collector import config as cw_config
from chirpwire_collector.client import ChirpWireClient
from chirpwire_collector.collector import run_all
from chirpwire_collector.config import PROJECT_ROOT, load_env, load_hashtags
from chirpwire_collector.logging_setup import RunSummaryHandler, new_run_id, setup_logging
from chirpwire_collector.run_tracking import build_summary, write_summary_to_db, write_summary_to_jsonl

LOCK_PATH = PROJECT_ROOT / "logs" / "run_once.lock"
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"
DRY_RUN_OUTPUT_DIR = PROJECT_ROOT / "output" / "_dry_run"
DRY_RUN_LOG_DIR = PROJECT_ROOT / "logs" / "_dry_run"


class FixtureClient:
    """Stands in for ChirpWireClient during --dry-run: replays saved sample
    responses instead of hitting chirpwire.net, so parsing/storage/pagination
    logic can be exercised with zero network requests.
    """

    def __init__(self, fixtures_dir: Path):
        self._search_html = (fixtures_dir / "search_sample.html").read_text(encoding="utf-8")
        self._load_more_html = (fixtures_dir / "load_more_sample.html").read_text(encoding="utf-8")
        self._served_load_more_for: set[str] = set()

    def search(self, query: str):
        return self._search_html

    def load_more(self, query: str, offset: int):
        # Tracked per hashtag so a multi-hashtag dry run demonstrates
        # pagination for every configured tag, not just the first one.
        if query in self._served_load_more_for:
            return None
        self._served_load_more_for.add(query)
        return self._load_more_html

    def close(self) -> None:
        pass

    def __enter__(self) -> "FixtureClient":
        return self

    def __exit__(self, *exc) -> None:
        pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a single ChirpWire hashtag collection pass.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Replay saved fixtures instead of hitting the live site; writes to output/_dry_run/.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.dry_run:      # fixture replay: not a real run, not recorded centrally
        return _run(args)
    load_env()            # DB_* from .env, so central logging can reach the DB before the run opens
    return central_run("chirpwire", "chirpwire", target_type="HASHTAG")(_run)(args)


def _run(args: argparse.Namespace) -> int:
    run_id = new_run_id()
    # --dry-run gets its own log file under logs/_dry_run/, never the real
    # logs/collector.log - keeps dry-run test output structurally impossible
    # to mix in with real run history.
    logger = setup_logging(log_dir=DRY_RUN_LOG_DIR if args.dry_run else None)

    summary_handler = RunSummaryHandler()
    logging.getLogger("chirpwire").addHandler(summary_handler)

    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(LOCK_PATH), timeout=0)
    started_at = datetime.now(timezone.utc)

    try:
        with lock:
            try:
                hashtags = load_hashtags()
            except Exception as exc:
                # DB unreachable, bad/missing .env credentials, etc. Logged
                # (and thus captured by summary_handler) rather than left to
                # crash unhandled, so this still produces a 'failed' summary
                # row/line instead of vanishing with no record of the attempt.
                logger.error("Failed to load hashtags: %s", exc, exc_info=True)
                hashtags = []

            items_loaded = len(hashtags)
            results: list[dict] = []

            if not hashtags:
                logger.warning("No hashtags configured or available - nothing to do.")
            else:
                if args.dry_run:
                    logger.info(
                        "[DRY RUN] Starting dry run for %d hashtag(s) using saved fixtures.", len(hashtags)
                    )
                    cw_config.OUTPUT_DIR = DRY_RUN_OUTPUT_DIR
                    client = FixtureClient(FIXTURES_DIR)
                else:
                    cookie = load_env()
                    if not cookie:
                        logger.info("No CHIRPWIRE_COOKIE set in .env - proceeding unauthenticated.")
                    logger.info("Starting run for %d hashtag(s).", len(hashtags))
                    client = ChirpWireClient(cookie=cookie)

                with client:
                    results = run_all(client, hashtags)

            errors = [r for r in results if r["error"]]
            logger.info("Run complete: %d hashtag(s) processed, %d error(s).", len(results), len(errors))

            finished_at = datetime.now(timezone.utc)
            summary = build_summary(
                run_id=run_id,
                started_at=started_at,
                finished_at=finished_at,
                items_loaded=items_loaded,
                results=results,
                warning_messages=summary_handler.warning_messages,
                error_messages=summary_handler.error_messages,
            )
            logger.info(
                "Run summary: status=%s items=%d rows_collected=%d rows_inserted=%d "
                "duplicates_skipped=%d warnings=%d errors=%d duration=%.2fs",
                summary["status"], summary["items_processed"], summary["rows_collected"],
                summary["rows_inserted"], summary["duplicates_skipped"], summary["warnings"],
                summary["errors"], summary["duration_seconds"],
            )

            if not args.dry_run:
                write_summary_to_db(summary)
            write_summary_to_jsonl(summary)
            report_run(status={"success": "success", "partial_success": "partial"}.get(summary["status"], "failed"),
                       targets_loaded=items_loaded, targets_processed=summary["items_processed"],
                       items_processed=summary["rows_collected"], items_saved=summary["rows_inserted"],
                       duplicates=summary["duplicates_skipped"], errors=summary["errors"])

            # Reflects build_summary()'s own status, not just per-hashtag
            # errors - e.g. a "no hashtags loaded" run is status='failed'
            # and now correctly exits non-zero too (previously returned 0).
            return 0 if summary["status"] == "success" else 1
    except Timeout:
        logger.warning("Another run_once.py is already in progress - exiting without doing work.")
        report_run(status="skipped", message="Another run_once.py is already in progress")
        return 0


if __name__ == "__main__":
    sys.exit(main())
