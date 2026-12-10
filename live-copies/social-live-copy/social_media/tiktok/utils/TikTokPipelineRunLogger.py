"""
TikTokPipelineRunLogger
==========================
Persists one row per TikTok scraper run into the Postgres table
`tiktok_pipeline_run`:

    CREATE TABLE tiktok_pipeline_run (
        id                              BIGSERIAL PRIMARY KEY,
        run_id                          UUID NOT NULL,
        pipeline_name                   VARCHAR(100) NOT NULL DEFAULT 'tiktok_keyword_scraper',
        started_at                      TIMESTAMP WITHOUT TIME ZONE NOT NULL,
        finished_at                     TIMESTAMP WITHOUT TIME ZONE,
        duration_seconds                INTEGER,
        status                          VARCHAR(20) NOT NULL DEFAULT 'running'
                                            CHECK (status IN ('running', 'success', 'partial_success', 'failed', 'skipped')),
        item_type                       VARCHAR(30) NOT NULL DEFAULT 'KEYWORD',
        items_enabled_total             INTEGER,
        items_in_batch                  INTEGER,
        items_processed                 INTEGER,
        api_requests_made               INTEGER DEFAULT 0,
        posts_new                       INTEGER DEFAULT 0,
        duplicates_skipped              INTEGER DEFAULT 0,
        posts_stored_total              BIGINT,
        lock_conflict                   BOOLEAN DEFAULT FALSE,
        config_valid                    BOOLEAN DEFAULT TRUE,
        token_missing                   BOOLEAN DEFAULT FALSE,
        aborted_due_to_systemic_error   BOOLEAN DEFAULT FALSE,
        warnings                        INTEGER DEFAULT 0,
        warning_summary                 JSONB,
        errors                          INTEGER DEFAULT 0,
        error_summary                   JSONB,
        run_settings                    JSONB,
        status_message                  TEXT,
        created_at                      TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
        CONSTRAINT uq_tiktok_pipeline_run_run_id UNIQUE (run_id)
    );

Row lifecycle: start() INSERTs a 'running' row keyed by run_id; exactly one
of finish_success() / finish_partial_success() / finish_skipped() /
finish_failed() later UPDATEs that same row by run_id with the final counts
and status. This table already exists (created and column-by-column
verified against the local DB) — this module never issues CREATE TABLE or
ALTER TABLE.

Same as FacebookPipelineRunLogger/MastodonPipelineRunLogger, this reads the
shared **root** .env (DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD) rather
than this folder's own social_media/Tik Tok/.env (which holds only
ENSEMBLEDATA_TOKEN, the scraper's own API credential — a completely
separate concern from where tiktok_pipeline_run/tiktok_posts live).

started_at/finished_at are stored as naive LOCAL time (plain
datetime.now(), no tzinfo) — matching src/flatten.py's/src/scraper.py's own
already-established convention (Update 10 in update1.md deliberately
switched create_time_local/collected_at from UTC to naive local time), NOT
MastodonPipelineRunLogger's UTC convention. Each platform in this project
follows whatever convention its own scraper code already uses; TikTok's is
local time, same as FacebookPipelineRunLogger.

Only one pipeline exists today:
  - src/main.py (keyword search via the EnsembleData API)
        -> pipeline_name='tiktok_keyword_scraper', item_type='KEYWORD'
`pipeline_name`/`item_type` are constructor parameters (defaulting to this
pipeline's values, same pattern as every other platform's logger) so a
future second pipeline can be added later without changing this class's
shape. VALID_ITEM_TYPES only lists 'KEYWORD' for now.

This file only defines the logger class — it does not import or modify
src/main.py, src/scraper.py, src/config_loader.py, or src/progress.py.
Wiring (adding the start()/increment_*/finish_*() calls at the real call
sites below) is a separate step. Column mapping back to those real files,
for whoever does that wiring next:

  items_enabled_total
      -> len(keywords) in src/main.py's _run(), i.e. the "174 enabled" count
         already logged by config_loader.load_keywords() via
         "Config loaded from %s: %d total keywords, %d enabled, %d skipped".

  items_in_batch
      -> len(keywords_to_process) in _run() — the batch actually selected
         this run (all enabled keywords when batch_mode is off).

  items_processed
      -> incremented once per (keyword_id, keyword) in _run()'s main
         for-loop, whether scrape_keyword() succeeds, raises EDError, or
         raises any other exception — matches the "Run summary" section's
         per-keyword line, one entry per keyword actually attempted.

  api_requests_made
      -> incremented once per actual HTTP call attempt inside
         scraper.py's _keyword_search_with_retry() (each "call #N" log
         line), including retried attempts — this is what actually counts
         against the EnsembleData unit cost, not just the number of
         scrape_keyword() invocations.

  posts_new
      -> incremented by each scrape_keyword() call's own return value
         (the "finished with %d new (non-duplicate) post(s) saved" count)
         — matches _run()'s own results[keyword_id] / sum(results.values())
         ("Total posts collected across all keywords: %d").

  duplicates_skipped
      -> incremented from scraper.py's _save_results(), at the existing
         "skipped %d duplicate post(s) already saved" log line.

  posts_stored_total
      -> set once, after the batch loop finishes, from len(seen_ids) — the
         full dedup set size (this run's new posts plus everything already
         in output/all_posts.jsonl), matching load_existing_post_ids()'s own
         "Loaded %d existing post_id(s)" count plus this run's additions.

  lock_conflict
      -> set when main()'s `except Timeout:` branch fires (another run
         already holds logs/.scraper.lock). Pair with finish_skipped() —
         nothing was collected. Unlike Mastodon's collector.lock, TikTok's
         FileLock has no staleness/auto-clear concept (timeout=0, fails
         immediately), so there is no lock_stale_cleared equivalent here.

  config_valid
      -> set to False when config_loader.load_keywords() raises
         ConfigError (missing file, bad JSON, malformed entry, duplicate
         id). Pair with log_run_error()/finish_failed() — _run() returns 1
         on this path.

  token_missing
      -> set to False by default; set True specifically when
         os.environ.get("ENSEMBLEDATA_TOKEN") is falsy in _run() — kept as
         its own flag rather than folded into config_valid, since a missing
         token and a malformed keywords.json are different setup failures
         worth telling apart at a glance. _run() also returns 1 here.

  aborted_due_to_systemic_error
      -> set True when _run()'s consecutive_ed_errors reaches
         CONSECUTIVE_ED_ERROR_LIMIT (3) — the circuit breaker for a
         systemic API problem (e.g. an expired/invalid EnsembleData
         subscription; the real log has already shown this exact scenario,
         status_code=495 "Maximum requests limit reached for today").
         Pair with finish_failed() — _run() returns 1 and, deliberately,
         does NOT advance the batch-rotation cursor in this case, so the
         next run retries the same keywords automatically.

  warnings / warning_summary
      -> the script's own logger.warning() call sites: scraper.py's
         get_author_stats cost warning, main.py's "--batch-size is larger
         than the number of enabled keywords" warning, and
         _keyword_search_with_retry()'s transient-network-error retry
         warning.

  errors / error_summary
      -> log_run_error(message) for a logger.error() call site with no
         Python exception object (token missing, ConfigError text).
         log_error(exception) for a real caught exception — scraper.py's
         EDError raised on a keyword's first call (re-raised up into
         _run()'s `except EDError:`), and _run()'s generic
         `except Exception:` catch-all for any other unhandled per-keyword
         error.

  run_settings
      -> the whole CLI settings dict for this run (period, sorting,
         country, match_exactly, author_stats, max_posts, config, outdir,
         batch_size) — matches the existing "Settings: period=%s
         sorting=%s ..." log line verbatim. Stored as JSONB rather than
         individual columns since these are real, per-run CLI flags that
         have already been observed changing between runs in the real log
         (batch_size varying 5/30/10, period varying 30/1) — a JSONB blob
         means a new CLI flag later never needs a schema change, same
         reasoning as warning_summary/error_summary.

All database writes are best-effort: if Postgres is unreachable, the
failure is printed and swallowed so the scrape itself never fails because
of a logging problem.
"""

import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

# ==========================================================
# DATABASE CONFIGURATION
# ==========================================================
# Shared root .env (D:\Social_Monitoring\.env) — same pattern as
# FacebookPipelineRunLogger/MastodonPipelineRunLogger, not a dedicated
# social_media/Tik Tok/.env (that file holds only ENSEMBLEDATA_TOKEN).
TIKTOK_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = TIKTOK_DIR.parent.parent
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

DEFAULT_PIPELINE_NAME = "tiktok_keyword_scraper"
DEFAULT_ITEM_TYPE = "KEYWORD"

VALID_ITEM_TYPES = {"KEYWORD"}


try:  # central pipeline logging is fail-open
    import sys as _sys
    _sm_root = str(Path(__file__).resolve().parents[2])   # social_media/
    if _sm_root not in _sys.path:
        _sys.path.append(_sm_root)
    from central_logging.legacy_bridge import central_bridge
except ImportError:  # pragma: no cover
    def central_bridge(*_a, **_k):
        return lambda cls: cls


@central_bridge("tiktok")
class TikTokPipelineRunLogger:
    """One instance per script run. Call start() once, right at the top of
    main() (before the FileLock is even attempted, so a lock-conflict run
    still gets a row), use the increment_*/set_*/log_*/warning() helpers as
    the run progresses, and call exactly one of finish_success() /
    finish_partial_success() / finish_skipped() / finish_failed() at the
    very end.

    pipeline_name/item_type default to the keyword scraper's values (the
    only pipeline that exists today) — a future second pipeline would pass
    both explicitly, same as every other platform's logger in this project.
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

        self.posts_new = 0
        self.duplicates_skipped = 0
        self.posts_stored_total = None

        self.lock_conflict = False
        self.config_valid = True
        self.token_missing = False
        self.aborted_due_to_systemic_error = False

        # Set by log_error() when an error looks like an API rate/daily limit
        # (e.g. EnsembleData status_code=495); finish_partial_success() then
        # prefixes the status_message so the alert email flags it as a limit hit.
        self.api_limit_hit = False

        self.run_settings = {}

        self.warning_count = 0
        self.warning_summary = {}

        self.error_count = 0
        self.error_summary = {}

    # ==========================================================
    # LIFECYCLE — start
    # ==========================================================

    def start(self):
        """Call once, right at the top of main() — before the FileLock is
        even attempted, so a lock-conflict/skipped run still gets a row.
        Inserts the 'running' row."""

        self.started_at = datetime.now()
        self._insert_run()

    # ==========================================================
    # RUN SETTINGS
    # ==========================================================

    def set_run_settings(self, settings):
        """The whole per-run CLI settings dict (period, sorting, country,
        match_exactly, author_stats, max_posts, config, outdir,
        batch_size) — call once, right where the existing "Settings: ..."
        log line already is."""

        self.run_settings = settings

    # ==========================================================
    # KEYWORD BATCH COUNTERS
    # ==========================================================

    def set_items_enabled_total(self, count):
        """len(keywords) — every enabled keyword in config/keywords.json
        for this run, not just this run's rotating batch."""

        self.items_enabled_total = count

    def set_items_in_batch(self, count):
        """len(keywords_to_process) — the batch actually selected this
        run (all enabled keywords when batch_mode is off)."""

        self.items_in_batch = count

    def increment_items_processed(self, count=1):
        """Call once per keyword whose iteration in _run()'s main
        for-loop has finished, whether it succeeded or raised."""

        self.items_processed += count

    # ==========================================================
    # API REQUESTS
    # ==========================================================

    def increment_api_requests(self, count=1):
        """Call once per actual HTTP call attempt inside
        _keyword_search_with_retry(), regardless of outcome."""

        self.api_requests_made += count

    # ==========================================================
    # POSTS
    # ==========================================================

    def increment_posts_new(self, count):
        """Call with each scrape_keyword() call's own return value (its
        saved_count) — matches _run()'s own results[keyword_id] /
        sum(results.values())."""

        self.posts_new += count

    def increment_duplicates(self, count=1):
        """Call from _save_results(), at the existing "skipped %d
        duplicate post(s) already saved" log line."""

        self.duplicates_skipped += count

    def set_posts_stored_total(self, count):
        """Call once, after the batch loop finishes, with len(seen_ids) —
        the full dedup set size, not just this run's new posts."""

        self.posts_stored_total = count

    # ==========================================================
    # LOCK
    # ==========================================================

    def set_lock_conflict(self):
        """Call when main()'s `except Timeout:` branch fires (another run
        already holds logs/.scraper.lock). Pair with finish_skipped() —
        nothing was collected this run."""

        self.lock_conflict = True

    # ==========================================================
    # CONFIG / TOKEN
    # ==========================================================

    def set_config_invalid(self):
        """Call when config_loader.load_keywords() raises ConfigError."""

        self.config_valid = False

    def set_token_missing(self):
        """Call when os.environ.get("ENSEMBLEDATA_TOKEN") is falsy in
        _run() — kept separate from set_config_invalid() since a missing
        token and a malformed keywords.json are different setup failures
        worth telling apart at a glance."""

        self.token_missing = True

    # ==========================================================
    # SYSTEMIC FAILURE (consecutive EDError circuit breaker)
    # ==========================================================

    def set_aborted_due_to_systemic_error(self):
        """Call when _run()'s consecutive_ed_errors reaches
        CONSECUTIVE_ED_ERROR_LIMIT (3) — a suspected account-level problem
        (e.g. an expired/invalid EnsembleData subscription) rather than a
        per-keyword issue. Pair with finish_failed() — the batch-rotation
        cursor is deliberately not advanced in this case, so the next run
        retries the same keywords automatically."""

        self.aborted_due_to_systemic_error = True

    # ==========================================================
    # WARNINGS
    # ==========================================================

    def warning(self, message):
        """Call alongside any of the script's existing logger.warning()
        calls (author_stats cost warning, batch-size-larger-than-enabled
        warning, transient network-error retry warning)."""

        self.warning_count += 1
        self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    # ==========================================================
    # ERRORS
    # ==========================================================

    def log_run_error(self, message):
        """For a logger.error() call site with no Python exception object
        (token missing, ConfigError text)."""

        self.error_count += 1
        self.error_summary[message] = self.error_summary.get(message, 0) + 1

    def log_error(self, exception, friendly_message=None):
        """Call for a real caught exception — scraper.py's EDError raised
        on a keyword's first call (re-raised up into _run()'s `except
        EDError:`), or _run()'s generic `except Exception:` catch-all for
        any other unhandled per-keyword error. Increments the run's error
        tally — does not stop the batch itself."""

        if friendly_message is None:
            friendly_message = self.map_exception(exception)

        limit_text = f"{friendly_message} {exception}".lower()
        if "495" in limit_text or "limit" in limit_text or "429" in limit_text:
            self.api_limit_hit = True

        self.error_count += 1
        self.error_summary[friendly_message] = (
            self.error_summary.get(friendly_message, 0) + 1
        )

        return friendly_message

    @staticmethod
    def map_exception(exception):
        """Best-effort human-readable label for an exception — used as
        the run's status_message when a run fails outright. Deliberately
        does not import ensembledata.api.EDError here, to keep this module
        decoupled from that SDK — a caller with a real EDError already has
        direct access to its status_code/detail and can pass a fully
        formatted friendly_message to log_error() instead."""

        exception_name = type(exception).__name__
        text_message = str(exception).lower()

        if exception_name == "EDError":
            return "EnsembleData API error"

        if exception_name == "OperationalError":
            return "Database connection failed"

        if exception_name in ("TimeoutException", "ConnectError", "TransportError"):
            return "Network error"

        if "495" in text_message or "limit reached" in text_message:
            return "EnsembleData usage limit exceeded"

        return exception_name

    # ==========================================================
    # FINISH
    # ==========================================================

    def finish_success(self, message="Run completed successfully."):
        self._finish("success", message)

    def finish_partial_success(self, message="Run completed with recorded errors."):
        if getattr(self, "api_limit_hit", False) and "limit" not in message.lower() and "rate" not in message.lower():
            message = f"Rate/Daily limit hit: {message}"
        self._finish("partial_success", message)

    def finish_skipped(self, message="Run skipped."):
        """For a run that ended before any collection happened — a lock
        conflict, or nothing enabled in config/keywords.json."""

        self._finish("skipped", message)

    def finish_failed(self, message="Unexpected error terminated the run."):
        self._finish("failed", message)

    def _finish(self, status, message):

        self.finished_at = datetime.now()
        self.status = status
        self.status_message = message

        self._update_run()

    # ==========================================================
    # SAFE DATABASE OPERATION
    # ==========================================================

    def _safe_db_operation(self, operation_name, operation):
        """
        Execute a database operation safely. If Postgres is unavailable,
        the scrape should keep running — the failure is only printed.
        """

        try:
            operation()
        except Exception as e:
            print(
                f"[TikTokPipelineRunLogger] {operation_name} failed "
                f"({type(e).__name__}: {e}) — continuing without it."
            )

    # ==========================================================
    # DATABASE — INSERT RUN
    # ==========================================================

    def _insert_run(self):

        sql = text("""
        INSERT INTO tiktok_pipeline_run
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
        UPDATE tiktok_pipeline_run
        SET

            finished_at = :finished_at,

            duration_seconds = :duration_seconds,

            status = :status,

            items_enabled_total = :items_enabled_total,

            items_in_batch = :items_in_batch,

            items_processed = :items_processed,

            api_requests_made = :api_requests_made,

            posts_new = :posts_new,

            duplicates_skipped = :duplicates_skipped,

            posts_stored_total = :posts_stored_total,

            lock_conflict = :lock_conflict,

            config_valid = :config_valid,

            token_missing = :token_missing,

            aborted_due_to_systemic_error = :aborted_due_to_systemic_error,

            warnings = :warnings,

            warning_summary = CAST(:warning_summary AS JSONB),

            errors = :errors,

            error_summary = CAST(:error_summary AS JSONB),

            run_settings = CAST(:run_settings AS JSONB),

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

                        "posts_new": self.posts_new,

                        "duplicates_skipped": self.duplicates_skipped,

                        "posts_stored_total": self.posts_stored_total,

                        "lock_conflict": self.lock_conflict,

                        "config_valid": self.config_valid,

                        "token_missing": self.token_missing,

                        "aborted_due_to_systemic_error": self.aborted_due_to_systemic_error,

                        "warnings": self.warning_count,

                        "warning_summary": json.dumps(
                            self.warning_summary, ensure_ascii=False
                        ),

                        "errors": self.error_count,

                        "error_summary": json.dumps(
                            self.error_summary, ensure_ascii=False
                        ),

                        "run_settings": json.dumps(
                            self.run_settings, ensure_ascii=False
                        ),

                        "status_message": self.status_message,
                    }
                )

        self._safe_db_operation("UPDATE RUN", operation)
