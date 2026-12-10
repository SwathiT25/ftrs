"""
MastodonPipelineRunLogger
==========================
Persists one row per Mastodon collector run into the Postgres table
`mastodon_pipeline_run`:

    CREATE TABLE mastodon_pipeline_run (
        id                      BIGSERIAL PRIMARY KEY,
        run_id                  UUID NOT NULL,
        pipeline_name           VARCHAR NOT NULL,
        started_at              TIMESTAMP WITHOUT TIME ZONE NOT NULL,
        finished_at             TIMESTAMP WITHOUT TIME ZONE,
        duration_seconds        INTEGER,
        status                  VARCHAR NOT NULL DEFAULT 'running'
                                    CHECK (status IN ('running', 'success', 'partial_success', 'failed', 'skipped')),
        item_type               VARCHAR NOT NULL DEFAULT 'HASHTAG',
        items_enabled_total     INTEGER,
        items_in_batch          INTEGER,
        items_processed         INTEGER,
        api_requests_made       INTEGER DEFAULT 0,
        rate_limit_remaining    INTEGER,
        rate_limit_reset_at     TIMESTAMP WITHOUT TIME ZONE,
        pagination_cap_hits     INTEGER DEFAULT 0,
        posts_new               INTEGER DEFAULT 0,
        posts_stored_total      BIGINT,
        lock_conflict           BOOLEAN DEFAULT FALSE,
        lock_stale_cleared      BOOLEAN DEFAULT FALSE,
        config_valid            BOOLEAN DEFAULT TRUE,
        warnings                INTEGER DEFAULT 0,
        warning_summary         JSONB,
        errors                  INTEGER DEFAULT 0,
        error_summary           JSONB,
        status_message          TEXT,
        created_at              TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
    );

Row lifecycle: start() ensures the table exists (CREATE TABLE IF NOT EXISTS,
using the exact schema above) and then INSERTs a 'running' row keyed by
run_id; exactly one of finish_success() / finish_partial_success() /
finish_skipped() / finish_failed() later UPDATEs that same row by run_id
with the final counts and status.

NOTE: this module used to assume the table always pre-existed and never
issued CREATE TABLE/ALTER TABLE. It now issues a single idempotent
`CREATE TABLE IF NOT EXISTS` (see _ensure_table_exists()) so the logger is
self-provisioning on a fresh database, while still never issuing ALTER
TABLE — schema changes to an existing table are still out of scope for
this class.

Same as FacebookPipelineRunLogger, this reads the shared **root** .env
(DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD) rather than a dedicated
social_media/Mastodon.Social/.env — mastodon_pipeline_run lives on the same
database as the rest of the backend.

Only one pipeline exists today:
  - src/mastodon.py (hashtag timeline collector)
        -> pipeline_name='mastodon_hashtag_collector', item_type='HASHTAG'
`pipeline_name`/`item_type` are constructor parameters (defaulting to the
hashtag collector's values, same pattern as FacebookPipelineRunLogger) so a
future profile-scraping pipeline can be added later the same way Facebook's
second pipeline was, without changing this class's shape. VALID_ITEM_TYPES
only lists 'HASHTAG' for now — extend it (and the docstring above) once a
second pipeline actually exists, not before.

started_at/finished_at/rate_limit_reset_at are stored as naive UTC
(datetime.now(timezone.utc) with tzinfo stripped before the INSERT/UPDATE),
NOT naive local time like FacebookPipelineRunLogger uses. This is a
deliberate difference: src/mastodon.py's own code already standardizes on
datetime.now(timezone.utc) throughout (the lock file timestamp, the
COLLECT_WINDOW_HOURS cutoff, simplify_post's collected_at), so this logger
follows that same convention rather than switching to naive local time.

Column mapping back to src/mastodon.py (call sites are documented here for
whoever wires this class into that script — this file does not import or
modify mastodon.py itself):

  items_enabled_total
      -> len(select_enabled_hashtags(config)) — every enabled hashtag in
         config/hashtag.json, not just this run's rotating batch.

  items_in_batch
      -> len(batch) — the slice select_batch() returns for this run.

  items_processed
      -> incremented once per hashtag in `batch` whose collect_hashtag()
         call has returned inside main()'s for-loop, whether it completed
         normally or was caught by that loop's own
         `except Exception: logger.exception(...)`.

  api_requests_made
      -> incremented once per actual HTTP GET attempt inside
         fetch_hashtag_page's retry loop (i.e. once per `session.get(...)`
         call, regardless of whether that attempt succeeds, 429s, 500s, or
         raises) — this is what actually counts against mastodon.social's
         rate limit, unlike collect_hashtag's own `pages_fetched` counter
         which only counts fetch_hashtag_page *calls*, not retries within
         one call.

  rate_limit_remaining / rate_limit_reset_at
      -> a snapshot, not a running total: call set_rate_limit() right where
         fetch_hashtag_page already logs
         "GET %s -> %s (remaining=%s, reset=%s)", passing the same
         X-Ratelimit-Remaining / X-Ratelimit-Reset header values. Last call
         in the run wins.

  pagination_cap_hits
      -> incremented once per hashtag that hits collect_hashtag's existing
         `if pages_fetched >= max_pages:` branch.

  posts_new
      -> incremented by each collect_hashtag() call's own return value
         (its `new_count`) — matches main()'s own `total_new` accumulator.

  posts_stored_total
      -> set once, after the batch loop finishes, from len(known_ids) —
         the full archive size (this run's new posts plus everything
         already in output.jsonl), matching what collect_hashtag's own
         "known total across all hashtags" log line reports.

  lock_conflict
      -> set when acquire_lock() returns False (another run already holds
         log/collector.lock and it isn't stale yet). The run should then
         call finish_skipped() — nothing was collected.

  lock_stale_cleared
      -> set when acquire_lock() takes its "lock is older than
         LOCK_STALE_AFTER_HOURS, clearing it" branch. This does not stop
         the run — it goes on to acquire the lock and collect normally.

  config_valid
      -> set to False when load_config() raises FileNotFoundError /
         JSONDecodeError, or when validate_config() raises ValueError. Each
         of these already ends the run in main() without collecting
         anything, so pair this with log_error()/log_run_error() and
         finish_failed().

  warnings / warning_summary
      -> incremented for the script's own logger.warning() call sites:
         fetch_hashtag_page's network-error and rate-limited retries,
         acquire_lock's stale-lock warning, load_config's
         "no hashtags configured" warning, load_batch_cursor's unreadable
         cursor file warning, load_state's unreadable-line warning.

  errors / error_summary
      -> log_run_error(message) for the script's logger.error() call sites
         that have no Python exception object (fetch_hashtag_page giving up
         after MAX_RETRIES, config file not found, config JSON invalid,
         config validation failed). log_error(exception) for the
         script's logger.exception() call sites that do have one (a
         hashtag's collect_hashtag() raising inside main()'s per-hashtag
         try/except, or the top-level `except Exception` in
         `if __name__ == "__main__"`).

All database writes are best-effort: if Postgres is unreachable, the
failure is printed and swallowed so the collection run itself never fails
because of a logging problem. Table creation is best-effort in the same
way — if CREATE TABLE IF NOT EXISTS fails (e.g. insufficient privileges),
the failure is printed and the run proceeds; the subsequent INSERT will
then also fail safely if the table truly doesn't exist.
"""

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

# ==========================================================
# DATABASE CONFIGURATION
# ==========================================================
# Shared root .env (D:\Social_Monitoring\.env) — same pattern as
# FacebookPipelineRunLogger, not a dedicated social_media/Mastodon.Social/.env.
MASTODON_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = MASTODON_DIR.parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("DB_PORT")
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

# quote_plus escapes URL-reserved characters (e.g. '@', ':', '/') that are
# valid in a Postgres password but would otherwise break the connection
# URL's own delimiters.
_DB_USER_ENC = quote_plus(DB_USER) if DB_USER else DB_USER
_DB_PASSWORD_ENC = quote_plus(DB_PASSWORD) if DB_PASSWORD else DB_PASSWORD

DATABASE_URL = (
    f"postgresql+psycopg2://{_DB_USER_ENC}:{_DB_PASSWORD_ENC}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

ENGINE = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    connect_args={
        "connect_timeout": 10
    },
)

VALID_STATUSES = {"running", "success", "partial_success", "failed", "skipped"}

DEFAULT_PIPELINE_NAME = "mastodon_hashtag_collector"
DEFAULT_ITEM_TYPE = "HASHTAG"

VALID_ITEM_TYPES = {"HASHTAG"}

# ==========================================================
# TABLE DDL (idempotent — matches the schema documented above exactly)
# ==========================================================
_CREATE_TABLE_SQL = text("""
CREATE TABLE IF NOT EXISTS mastodon_pipeline_run (
    id                      BIGSERIAL PRIMARY KEY,
    run_id                  UUID NOT NULL,
    pipeline_name           VARCHAR NOT NULL,
    started_at              TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at             TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds        INTEGER,
    status                  VARCHAR NOT NULL DEFAULT 'running'
                                CHECK (status IN ('running', 'success', 'partial_success', 'failed', 'skipped')),
    item_type               VARCHAR NOT NULL DEFAULT 'HASHTAG',
    items_enabled_total     INTEGER,
    items_in_batch          INTEGER,
    items_processed         INTEGER,
    api_requests_made       INTEGER DEFAULT 0,
    rate_limit_remaining    INTEGER,
    rate_limit_reset_at     TIMESTAMP WITHOUT TIME ZONE,
    pagination_cap_hits     INTEGER DEFAULT 0,
    posts_new               INTEGER DEFAULT 0,
    posts_stored_total      BIGINT,
    lock_conflict           BOOLEAN DEFAULT FALSE,
    lock_stale_cleared      BOOLEAN DEFAULT FALSE,
    config_valid            BOOLEAN DEFAULT TRUE,
    warnings                INTEGER DEFAULT 0,
    warning_summary         JSONB,
    errors                  INTEGER DEFAULT 0,
    error_summary           JSONB,
    status_message          TEXT,
    created_at              TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
)
""")


# Central pipeline run/log mirroring (fail-open: scraper runs without the package).
import sys as _central_sys
try:
    _central_root = str(Path(__file__).resolve().parents[2])
    if _central_root not in _central_sys.path:
        _central_sys.path.append(_central_root)
    from central_logging.legacy_bridge import central_bridge
except Exception:  # ImportError or any package init failure
    def central_bridge(*_a, **_k):
        return lambda cls: cls


@central_bridge("mastodon")
class MastodonPipelineRunLogger:
    """One instance per script run. Call start() once the batch for this
    run is finalized (or before that, if the run may end up skipped — see
    finish_skipped()), use the increment_*/set_*/log_*/warning() helpers as
    collection progresses, and call exactly one of finish_success() /
    finish_partial_success() / finish_skipped() / finish_failed() at the
    very end.

    start() also makes sure the mastodon_pipeline_run table exists
    (CREATE TABLE IF NOT EXISTS) before inserting the 'running' row, so a
    fresh database doesn't need the table pre-created by hand.

    pipeline_name/item_type default to the hashtag collector's values (the
    only pipeline that exists today) — a future profile-scraping pipeline
    would pass both explicitly, same as FacebookPipelineRunLogger's second
    pipeline does.
    """

    # ==========================================================
    # INITIALIZATION
    # ==========================================================

    def __init__(
        self,
        pipeline_name=DEFAULT_PIPELINE_NAME,
        item_type=DEFAULT_ITEM_TYPE,
    ):

        item_type = item_type.strip().upper()

        if item_type not in VALID_ITEM_TYPES:
            raise ValueError(
                f"item_type must be one of {sorted(VALID_ITEM_TYPES)}, "
                f"got {item_type!r}"
            )

        self.pipeline_name = pipeline_name
        self.item_type = item_type

        self.run_id = str(uuid.uuid4())

        self.started_at = None
        self.finished_at = None

        self.status = "running"
        self.status_message = ""

        # ----------------------------
        # Counters
        # ----------------------------

        self.items_enabled_total = 0
        self.items_in_batch = 0
        self.items_processed = 0

        self.api_requests_made = 0

        self.rate_limit_remaining = None
        self.rate_limit_reset_at = None

        self.pagination_cap_hits = 0

        self.posts_new = 0
        self.posts_stored_total = None

        self.lock_conflict = False
        self.lock_stale_cleared = False

        self.config_valid = True

        self.warning_count = 0
        self.warning_summary = {}

        self.error_count = 0
        self.error_summary = {}

    # ==========================================================
    # LIFECYCLE — start
    # ==========================================================

    def start(self):
        """Call once, right at the top of the run (before acquire_lock(),
        so even a lock-conflict/skipped run gets a row). Ensures the table
        exists, then inserts the 'running' row."""

        self.started_at = datetime.now(timezone.utc).replace(tzinfo=None)
        self._ensure_table_exists()
        self._insert_run()

    # ==========================================================
    # HASHTAG BATCH COUNTERS
    # ==========================================================

    def set_items_enabled_total(self, count):
        """len(select_enabled_hashtags(config)) for this run."""

        self.items_enabled_total = count

    def set_items_in_batch(self, count):
        """len(batch) — the rotating slice select_batch() returned."""

        self.items_in_batch = count

    def increment_items_processed(self, count=1):
        """Call once per hashtag in `batch` whose collect_hashtag() call
        has returned inside main()'s for-loop."""

        self.items_processed += count

    # ==========================================================
    # API / RATE LIMIT
    # ==========================================================

    def increment_api_requests(self, count=1):
        """Call once per actual HTTP GET attempt inside
        fetch_hashtag_page's retry loop, regardless of outcome."""

        self.api_requests_made += count

    def set_rate_limit(self, remaining=None, reset_iso=None):
        """Snapshot, not a running total — call with the same
        X-Ratelimit-Remaining / X-Ratelimit-Reset header values
        fetch_hashtag_page already logs. Last call in the run wins."""

        if remaining is not None:
            try:
                self.rate_limit_remaining = int(remaining)
            except (TypeError, ValueError):
                pass

        if reset_iso:
            try:
                reset_dt = datetime.fromisoformat(reset_iso.replace("Z", "+00:00"))
                if reset_dt.tzinfo is not None:
                    reset_dt = reset_dt.astimezone(timezone.utc).replace(tzinfo=None)
                self.rate_limit_reset_at = reset_dt
            except ValueError:
                pass

    # ==========================================================
    # PAGINATION
    # ==========================================================

    def increment_pagination_cap_hits(self, count=1):
        """Call once per hashtag that hits collect_hashtag's existing
        `if pages_fetched >= max_pages:` branch."""

        self.pagination_cap_hits += count

    # ==========================================================
    # POSTS
    # ==========================================================

    def increment_posts_new(self, count):
        """Call with each collect_hashtag() call's own return value
        (its `new_count`) — matches main()'s own `total_new`."""

        self.posts_new += count

    def set_posts_stored_total(self, count):
        """Call once, after the batch loop finishes, with len(known_ids) —
        the full archive size, not just this run's new posts."""

        self.posts_stored_total = count

    # ==========================================================
    # LOCK
    # ==========================================================

    def set_lock_conflict(self):
        """Call when acquire_lock() returns False. Pair with
        finish_skipped() — nothing was collected this run."""

        self.lock_conflict = True

    def set_lock_stale_cleared(self):
        """Call when acquire_lock() clears a lock older than
        LOCK_STALE_AFTER_HOURS. Does not stop the run."""

        self.lock_stale_cleared = True

    # ==========================================================
    # CONFIG
    # ==========================================================

    def set_config_invalid(self):
        """Call when load_config() raises FileNotFoundError/
        JSONDecodeError, or validate_config() raises ValueError."""

        self.config_valid = False

    # ==========================================================
    # WARNINGS
    # ==========================================================

    def warning(self, message):
        """Call alongside any of the script's existing logger.warning()
        calls (network-error retries, rate-limited retries, stale lock
        cleared, no hashtags configured, unreadable cursor/output line)."""

        self.warning_count += 1
        self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    # ==========================================================
    # ERRORS
    # ==========================================================

    def log_run_error(self, message):
        """For a logger.error() call site with no Python exception object
        (fetch_hashtag_page giving up after MAX_RETRIES, config file not
        found, config JSON invalid, config validation failed)."""

        self.error_count += 1
        self.error_summary[message] = self.error_summary.get(message, 0) + 1

    def log_error(self, exception, friendly_message=None):
        """Call for a real caught exception (a hashtag's collect_hashtag()
        raising inside main()'s per-hashtag try/except, or the top-level
        `except Exception` in `if __name__ == "__main__"`). Increments the
        run's error tally — does not stop collection of the remaining
        hashtags in the batch."""

        if friendly_message is None:
            friendly_message = self.map_exception(exception)

        self.error_count += 1
        self.error_summary[friendly_message] = (
            self.error_summary.get(friendly_message, 0) + 1
        )

        return friendly_message

    @staticmethod
    def map_exception(exception):
        """Best-effort human-readable label for an exception — used as
        the run's status_message when a run fails outright."""

        exception_name = type(exception).__name__
        text_message = str(exception).lower()

        if exception_name in ("ConnectionError", "Timeout", "RequestException"):
            return "Network error"

        if exception_name == "OperationalError":
            return "Database connection failed"

        if exception_name == "JSONDecodeError":
            return "Config file is not valid JSON"

        if exception_name == "FileNotFoundError":
            return "Config file not found"

        if exception_name == "ValueError" and "failed validation" in text_message:
            return "Config validation failed"

        if "429" in text_message or "rate limit" in text_message:
            return "Mastodon API rate limit exceeded"

        return exception_name

    # ==========================================================
    # FINISH
    # ==========================================================

    def finish_success(self, message="Run completed successfully."):
        self._finish("success", message)

    def finish_partial_success(self, message="Run completed with recorded errors."):
        self._finish("partial_success", message)

    def finish_skipped(self, message="Run skipped."):
        """For a run that ended before any collection happened — a lock
        conflict, or nothing enabled in config/hashtag.json."""

        self._finish("skipped", message)

    def finish_failed(self, message="Unexpected error terminated the run."):
        self._finish("failed", message)

    def _finish(self, status, message):

        self.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
        self.status = status
        self.status_message = message

        self._update_run()

    # ==========================================================
    # SAFE DATABASE OPERATION
    # ==========================================================

    def _safe_db_operation(self, operation_name, operation):
        """
        Execute a database operation safely. If Postgres is unavailable,
        the collection run should keep running — the failure is only
        printed.
        """

        try:
            operation()
        except Exception as e:
            print(
                f"[MastodonPipelineRunLogger] {operation_name} failed "
                f"({type(e).__name__}: {e}) — continuing without it."
            )

    # ==========================================================
    # DATABASE — ENSURE TABLE EXISTS
    # ==========================================================

    def _ensure_table_exists(self):
        """Idempotent CREATE TABLE IF NOT EXISTS, run once at the top of
        start() before the first INSERT. Safe to call every run — on every
        call after the first this is a no-op on Postgres's side."""

        def operation():

            with ENGINE.begin() as conn:

                conn.execute(_CREATE_TABLE_SQL)

        self._safe_db_operation("CREATE TABLE IF NOT EXISTS", operation)

    # ==========================================================
    # DATABASE — INSERT RUN
    # ==========================================================

    def _insert_run(self):

        sql = text("""
        INSERT INTO mastodon_pipeline_run
        (
            run_id,
            pipeline_name,
            started_at,
            status,
            item_type
        )
        VALUES
        (
            :run_id,
            :pipeline_name,
            :started_at,
            :status,
            :item_type
        )
        """)

        def operation():

            with ENGINE.begin() as conn:

                conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,
                        "pipeline_name": self.pipeline_name,
                        "started_at": self.started_at,
                        "status": self.status,
                        "item_type": self.item_type,
                    }
                )

        self._safe_db_operation("INSERT RUN", operation)

    # ==========================================================
    # DATABASE — UPDATE RUN
    # ==========================================================

    def _update_run(self):

        duration_seconds = None
        if self.started_at and self.finished_at:
            duration_seconds = int(
                (self.finished_at - self.started_at).total_seconds()
            )

        sql = text("""
        UPDATE mastodon_pipeline_run
        SET

            finished_at = :finished_at,

            duration_seconds = :duration_seconds,

            status = :status,

            items_enabled_total = :items_enabled_total,

            items_in_batch = :items_in_batch,

            items_processed = :items_processed,

            api_requests_made = :api_requests_made,

            rate_limit_remaining = :rate_limit_remaining,

            rate_limit_reset_at = :rate_limit_reset_at,

            pagination_cap_hits = :pagination_cap_hits,

            posts_new = :posts_new,

            posts_stored_total = :posts_stored_total,

            lock_conflict = :lock_conflict,

            lock_stale_cleared = :lock_stale_cleared,

            config_valid = :config_valid,

            warnings = :warnings,

            warning_summary = CAST(:warning_summary AS JSONB),

            errors = :errors,

            error_summary = CAST(:error_summary AS JSONB),

            status_message = :status_message

        WHERE run_id = :run_id
        """)

        def operation():

            with ENGINE.begin() as conn:

                conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,

                        "finished_at": self.finished_at,

                        "duration_seconds": duration_seconds,

                        "status": self.status,

                        "items_enabled_total": self.items_enabled_total,

                        "items_in_batch": self.items_in_batch,

                        "items_processed": self.items_processed,

                        "api_requests_made": self.api_requests_made,

                        "rate_limit_remaining": self.rate_limit_remaining,

                        "rate_limit_reset_at": self.rate_limit_reset_at,

                        "pagination_cap_hits": self.pagination_cap_hits,

                        "posts_new": self.posts_new,

                        "posts_stored_total": self.posts_stored_total,

                        "lock_conflict": self.lock_conflict,

                        "lock_stale_cleared": self.lock_stale_cleared,

                        "config_valid": self.config_valid,

                        "warnings": self.warning_count,

                        "warning_summary": json.dumps(
                            self.warning_summary, ensure_ascii=False
                        ),

                        "errors": self.error_count,

                        "error_summary": json.dumps(
                            self.error_summary, ensure_ascii=False
                        ),

                        "status_message": self.status_message,
                    }
                )

        self._safe_db_operation("UPDATE RUN", operation)