"""
FacebookPipelineRunLogger
==========================
Persists one row per Facebook scraper run into the Postgres table
`facebook_pipeline_run`:

    CREATE TABLE facebook_pipeline_run (
        id                  BIGSERIAL PRIMARY KEY,
        run_id              UUID NOT NULL,
        pipeline_name       VARCHAR(100) NOT NULL DEFAULT 'facebook_keyword_scraper',
        started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
        finished_at         TIMESTAMP WITHOUT TIME ZONE,
        duration_seconds    INTEGER,
        status              VARCHAR(20) NOT NULL DEFAULT 'running'
                                CHECK (status IN ('running', 'success', 'partial_success', 'failed')),
        item_type           VARCHAR(30) NOT NULL DEFAULT 'KEYWORD',
        items_loaded        INTEGER DEFAULT 0,
        items_processed     INTEGER DEFAULT 0,
        rows_collected      INTEGER DEFAULT 0,
        rows_inserted       INTEGER DEFAULT 0,
        duplicates_skipped  INTEGER DEFAULT 0,
        rows_filtered       INTEGER DEFAULT 0,
        api_limit_hit       BOOLEAN DEFAULT FALSE,
        warnings            INTEGER DEFAULT 0,
        warning_summary     JSONB,
        errors              INTEGER DEFAULT 0,
        error_summary       JSONB,
        status_message      TEXT,
        created_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
        CONSTRAINT uq_facebook_pipeline_run_run_id UNIQUE (run_id)
    );

Row lifecycle: start() INSERTs a 'running' row keyed by run_id; exactly one
of finish_success() / finish_partial_success() / finish_failed() later
UPDATEs that same row by run_id with the final counts and status. This
table is assumed to already exist — this module never issues CREATE TABLE.

Unlike InstagramPipelineRunLogger (which reads a dedicated, self-contained
social_media/instagram/.env), this reads the shared **root** .env
(DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD) — per explicit instruction,
since the facebook_pipeline_run table lives on the same database the rest
of the backend already connects to, not a separate Facebook-only instance.

Two pipelines share this one logger class, same as InstagramPipelineRunLogger
does for HASHTAG/PROFILE:
  - src/facebook_data.py (keyword search via Apify)
        -> pipeline_name='facebook_keyword_scraper', item_type='KEYWORD'
  - src/facebook_profile_data.py (per-profile post scrape via Apify)
        -> pipeline_name='facebook_profile_scraper', item_type='PROFILE'
`pipeline_name`/`item_type` are constructor parameters (defaulting to the
keyword scraper's values so facebook_data.py's existing no-arg
`FacebookPipelineRunLogger()` call keeps working unchanged) rather than
fixed module constants. `item_type` has no CHECK constraint on this table
(unlike Instagram's HASHTAG/PROFILE constraint), so 'PROFILE' needed no
migration — but is still validated against VALID_ITEM_TYPES here for the
same safety Instagram's constructor has.

Column mapping back to src/facebook_data.py (src/facebook_profile_data.py's
own mapping is analogous — see that script's pipeline_logger.* call sites):

  items_loaded / items_processed
      -> size of `selected_keywords` for this run, and how many of those
         finished their per-keyword loop iteration (one increment per
         keyword, right where the existing [SAVED]/[FILTER] logging for
         that keyword's results happens).

  rows_collected
      -> summed across keywords: len(items) received from Apify's dataset
         per keyword (the [COLLECTION] PostsReceivedFromApify count),
         before any filtering/deduping.

  rows_inserted / duplicates_skipped / rows_filtered
      -> the script's own saved_posts / duplicate_posts /
         (keyword_filtered + missing_timestamp) counters from the per-post
         loop in the "APPEND ONLY NEW POSTS" section. rows_filtered folds
         together both reasons a post never reaches the dedupe check
         (missing timestamp, or text doesn't contain all keyword words) —
         the table has one "filtered" column, not two.

  api_limit_hit
      -> set True the moment any of the three [LIMIT] cases the script
         already detects happens during this run (ApifyApiError, a
         non-SUCCEEDED actor run, or a SUCCEEDED-but-rate-limited status
         message) — see README.md's "Checking for Apify usage/daily
         limits" section for what each of those means.

  errors / error_summary
      -> incremented for the non-crashing [LIMIT] case (actor run didn't
         succeed) via log_run_error(), and for the top-level ApifyApiError/
         any other uncaught exception via log_error() (which also ends the
         run as 'failed').

  warnings / warning_summary
      -> incremented for the SUCCEEDED-but-rate-limited [LIMIT] case via
         warning() — the script itself only logs this one as a WARNING
         (not an error), so that distinction is preserved here too.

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
# Shared root .env (D:\Social_Monitoring\.env) — NOT a dedicated
# social_media/facebook/.env like Instagram's logger uses. This is a
# deliberate difference, per explicit instruction: facebook_pipeline_run
# lives on the same database as the rest of the backend.
FACEBOOK_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = FACEBOOK_DIR.parent.parent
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

VALID_STATUSES = {"running", "success", "partial_success", "failed"}

DEFAULT_PIPELINE_NAME = "facebook_keyword_scraper"
DEFAULT_ITEM_TYPE = "KEYWORD"

VALID_ITEM_TYPES = {"KEYWORD", "PROFILE"}


class FacebookPipelineRunLogger:
    """One instance per script run. Call start() once the keyword/profile
    batch for this run is finalized, use the increment_*/set_*/log_*
    helpers as the scrape progresses, and call exactly one of
    finish_success() / finish_partial_success() / finish_failed() at the
    very end.

    pipeline_name/item_type default to the keyword scraper's values (so
    src/facebook_data.py's existing no-arg FacebookPipelineRunLogger()
    call needs no changes) — pass both explicitly for the profile scraper:
    FacebookPipelineRunLogger(pipeline_name="facebook_profile_scraper", item_type="PROFILE")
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

        self.items_loaded = 0
        self.items_processed = 0

        self.rows_collected = 0
        self.rows_inserted = 0
        self.duplicates_skipped = 0
        self.rows_filtered = 0

        self.api_limit_hit = False

        self.warning_count = 0
        self.warning_summary = {}

        self.error_count = 0
        self.error_summary = {}

    # ==========================================================
    # LIFECYCLE — start
    # ==========================================================

    def start(self):
        """Call once, right after `selected_keywords` for this run is
        finalized. Inserts the 'running' row."""

        self.started_at = datetime.now()
        self._insert_run()

    # ==========================================================
    # KEYWORD COUNTERS
    # ==========================================================

    def set_items_loaded(self, count):
        """len(selected_keywords) for this run."""

        self.items_loaded = count

    def increment_items_processed(self, count=1):
        """Call once per keyword whose loop iteration has finished
        (after its [FILTER] summary is logged)."""

        self.items_processed += count

    # ==========================================================
    # POST COUNTERS (per-keyword, accumulated across the run)
    # ==========================================================

    def increment_rows_collected(self, count):
        """len(items) received from Apify's dataset for one keyword —
        call once per keyword, right after the [COLLECTION] log line."""

        self.rows_collected += count

    def increment_rows_inserted(self, count=1):
        """Call alongside the existing per-post [SAVED] log line —
        matches the script's own `saved_posts` counter."""

        self.rows_inserted += count

    def increment_duplicates(self, count=1):
        """Posts skipped because their url was already present in the
        output JSON — matches the script's own `duplicate_posts` counter."""

        self.duplicates_skipped += count

    def increment_rows_filtered(self, count=1):
        """Posts discarded before the dedupe check — either missing a
        timestamp, or their text didn't contain all words of the keyword
        used. Matches the script's own `missing_timestamp` +
        `keyword_filtered` counters combined (one DB column, two reasons)."""

        self.rows_filtered += count

    # ==========================================================
    # APIFY LIMIT DETECTION
    # ==========================================================

    def set_api_limit_hit(self):
        """Call from any of the three [LIMIT] cases the script already
        detects (ApifyApiError, non-SUCCEEDED actor run, or
        SUCCEEDED-but-rate-limited). Idempotent — safe to call more than
        once per run."""

        self.api_limit_hit = True

    # ==========================================================
    # WARNINGS
    # ==========================================================

    def warning(self, message):
        """Call for the SUCCEEDED-but-rate-limited [LIMIT] case — the
        script itself logs that one as logger.warning(...), not an error,
        so it's tracked here as a warning too."""

        self.warning_count += 1
        self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    # ==========================================================
    # ERRORS
    # ==========================================================

    def log_run_error(self, message):
        """For the non-crashing [LIMIT] case (actor run didn't succeed) —
        the script logs this as logger.error(...) but keeps going to the
        next keyword rather than raising. No Python exception object
        exists for this case, unlike log_error() below."""

        self.error_count += 1
        self.error_summary[message] = self.error_summary.get(message, 0) + 1

    def log_error(self, exception, friendly_message=None):
        """Call for a real caught exception (e.g. the top-level
        ApifyApiError that re-raises and ends the run). Increments the
        run's error tally — does not stop the scrape itself."""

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

        if exception_name == "ApifyApiError":
            return "Apify API error"

        if exception_name == "OperationalError":
            return "Database connection failed"

        if exception_name in ("TimeoutError",) or "timeout" in exception_name.lower():
            return "Request timeout"

        if "402" in text_message:
            return "Apify usage/spend limit exceeded"

        if "429" in text_message:
            return "Apify rate limit exceeded"

        return exception_name

    # ==========================================================
    # FINISH
    # ==========================================================

    def finish_success(self, message="Run completed successfully."):
        self._finish("success", message)

    def finish_partial_success(self, message="Run completed with recorded errors."):
        self._finish("partial_success", message)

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
                f"[FacebookPipelineRunLogger] {operation_name} failed "
                f"({type(e).__name__}: {e}) — continuing without it."
            )

    # ==========================================================
    # DATABASE — INSERT RUN
    # ==========================================================

    def _insert_run(self):

        sql = text("""
        INSERT INTO facebook_pipeline_run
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
        UPDATE facebook_pipeline_run
        SET

            finished_at = :finished_at,

            duration_seconds = :duration_seconds,

            status = :status,

            items_loaded = :items_loaded,

            items_processed = :items_processed,

            rows_collected = :rows_collected,

            rows_inserted = :rows_inserted,

            duplicates_skipped = :duplicates_skipped,

            rows_filtered = :rows_filtered,

            api_limit_hit = :api_limit_hit,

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

                        "items_loaded": self.items_loaded,

                        "items_processed": self.items_processed,

                        "rows_collected": self.rows_collected,

                        "rows_inserted": self.rows_inserted,

                        "duplicates_skipped": self.duplicates_skipped,

                        "rows_filtered": self.rows_filtered,

                        "api_limit_hit": self.api_limit_hit,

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
