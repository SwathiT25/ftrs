"""
InstagramPipelineRunLogger
===========================
Persists one row per Instagram scraper run into the Postgres table
`instagram_pipeline_run`:

    CREATE TABLE instagram_pipeline_run (
        id                  BIGSERIAL PRIMARY KEY,
        run_id              UUID NOT NULL,
        pipeline_name       VARCHAR(100) NOT NULL,
        started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
        finished_at         TIMESTAMP WITHOUT TIME ZONE,
        duration_seconds    INTEGER,
        status              VARCHAR(20) NOT NULL DEFAULT 'running'
                                CHECK (status IN ('running', 'success', 'partial_success', 'failed')),
        item_type           VARCHAR(30) NOT NULL
                                CHECK (item_type IN ('HASHTAG', 'PROFILE')),
        items_loaded        INTEGER DEFAULT 0,
        items_processed     INTEGER DEFAULT 0,
        rows_collected      INTEGER DEFAULT 0,
        rows_inserted       INTEGER DEFAULT 0,
        duplicates_skipped  INTEGER DEFAULT 0,
        comments_scraped    INTEGER DEFAULT 0,
        replies_scraped     INTEGER DEFAULT 0,
        warnings            INTEGER DEFAULT 0,
        warning_summary     JSONB,
        errors              INTEGER DEFAULT 0,
        error_summary       JSONB,
        status_message      TEXT,
        created_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
        CONSTRAINT uq_instagram_pipeline_run_run_id UNIQUE (run_id)
    );

Row lifecycle: start() first ensures the instagram_pipeline_run table
exists (CREATE TABLE IF NOT EXISTS — a no-op after the first run), then
INSERTs a 'running' row keyed by run_id. Exactly one of finish_success() /
finish_partial_success() / finish_failed() later UPDATEs that same row by
run_id with the final counts and status.

Column mapping back to the two scraper scripts (instagram.py / monitor_profiles.py):

  items_loaded / items_processed
      -> size of SELECTED_HASHTAGS / selected_profiles for this run, and
         how many of those finished their processing loop iteration.

  rows_collected / rows_inserted / duplicates_skipped
      -> POST-level counts from the "SAVE JSON" section of each script,
         where collected_posts is deduped against the existing output
         JSON by post_url: rows_collected = len(collected_posts),
         rows_inserted = len(new_posts), duplicates_skipped = the rest.
         These are NOT comment counts.

  comments_scraped / replies_scraped
      -> Instagram-specific (no YouTube/LinkedIn equivalent): the nested
         comment/reply totals the scripts already compute per post
         (len(final_comments) and reply_count) right where they call
         audit.log_comment_summary(...).

  errors / error_summary
      -> aggregated from the scripts' existing try/except blocks
         (navigation, comment extraction, top-level execution) each time
         they already call audit.log_error(...). No new exception-mapping
         scheme beyond a small best-effort label via map_exception().

  warnings / warning_summary
      -> present for schema completeness (the table has the columns) but
         neither script's AuditLogger has a warning-level call today, so
         nothing currently increments these. warning() is here for when
         that changes, not wired into either script by this change.

All database writes are best-effort: if Postgres is unreachable (or the
instagram/.env credentials below aren't set up yet), the failure is
printed and swallowed so the scrape itself never fails because of a
logging problem.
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
# Self-contained project .env, same convention as YOUTUBE1/.env —
# social_media/instagram/.env with its own INSTAGRAM_DB_* credentials.
INSTAGRAM_DIR = Path(__file__).resolve().parent.parent
load_dotenv(INSTAGRAM_DIR / ".env")

DB_HOST = os.getenv("INSTAGRAM_DB_HOST")
DB_PORT = os.getenv("INSTAGRAM_DB_PORT")
DB_NAME = os.getenv("INSTAGRAM_DB_NAME")
DB_USER = os.getenv("INSTAGRAM_DB_USER")
DB_PASSWORD = os.getenv("INSTAGRAM_DB_PASSWORD")

# quote_plus escapes URL-reserved characters (e.g. '@', ':', '/') that are
# valid in a Postgres password but would otherwise break the connection
# URL's own delimiters — e.g. a password containing '@' would get parsed
# as a second, bogus "@host" separator.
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

# ==========================================================
# TABLE CREATION (auto-create on first use)
# ==========================================================
# IF NOT EXISTS makes this safe to run on every start() call — a no-op
# once the table is already there. Lets this logger point at a brand
# new database (e.g. a second server) without needing a manual
# CREATE TABLE step run separately beforehand.
CREATE_TABLE_SQL = text("""
CREATE TABLE IF NOT EXISTS instagram_pipeline_run (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID NOT NULL,
    pipeline_name       VARCHAR(100) NOT NULL,
    started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at         TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds    INTEGER,
    status              VARCHAR(20) NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'success', 'partial_success', 'failed')),
    item_type           VARCHAR(30) NOT NULL
                            CHECK (item_type IN ('HASHTAG', 'PROFILE')),
    items_loaded        INTEGER DEFAULT 0,
    items_processed     INTEGER DEFAULT 0,
    rows_collected      INTEGER DEFAULT 0,
    rows_inserted       INTEGER DEFAULT 0,
    duplicates_skipped  INTEGER DEFAULT 0,
    comments_scraped    INTEGER DEFAULT 0,
    replies_scraped     INTEGER DEFAULT 0,
    warnings            INTEGER DEFAULT 0,
    warning_summary     JSONB,
    errors              INTEGER DEFAULT 0,
    error_summary       JSONB,
    status_message      TEXT,
    created_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_instagram_pipeline_run_run_id UNIQUE (run_id)
);
""")


def ensure_table():
    """Creates instagram_pipeline_run if it doesn't already exist.
    Called once per run, at the top of start(). Failures are printed
    and swallowed, same convention as _safe_db_operation below, so a
    missing CREATE privilege never crashes the scrape itself."""

    try:
        with ENGINE.begin() as conn:
            conn.execute(CREATE_TABLE_SQL)
    except Exception as e:
        print(
            f"[InstagramPipelineRunLogger] ensure_table failed "
            f"({type(e).__name__}: {e}) — continuing without it."
        )


VALID_ITEM_TYPES = {"HASHTAG", "PROFILE"}
VALID_STATUSES = {"running", "success", "partial_success", "failed"}


# --- central pipeline logging bridge (fail-open) ---
import sys as _sys, pathlib as _pl
_sys.path.append(str(_pl.Path(__file__).resolve().parents[2]))
try:
    from central_logging.legacy_bridge import central_bridge
except Exception:  # never let central logging stop a scraper
    def central_bridge(*_a, **_k):
        return lambda _cls: _cls
# ----------------------------------------------------


@central_bridge("instagram")
class InstagramPipelineRunLogger:
    """One instance per script run. Call start() once the hashtag/profile
    batch for this run is finalized, use the increment_*/set_* helpers as
    the scrape progresses, and call exactly one of finish_success() /
    finish_partial_success() / finish_failed() at the very end."""

    # ==========================================================
    # INITIALIZATION
    # ==========================================================

    def __init__(self, pipeline_name: str, item_type: str):

        item_type = item_type.strip().upper()

        if item_type not in VALID_ITEM_TYPES:
            raise ValueError(
                f"item_type must be one of {sorted(VALID_ITEM_TYPES)}, "
                f"got {item_type!r}"
            )

        self.pipeline_name = pipeline_name.strip()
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

        self.comments_scraped = 0
        self.replies_scraped = 0

        self.warning_count = 0
        self.warning_summary = {}

        self.error_count = 0
        self.error_summary = {}

    # ==========================================================
    # LIFECYCLE — start
    # ==========================================================

    def start(self):
        """Call once, right after SELECTED_HASHTAGS / selected_profiles
        for this run is finalized. Ensures the table exists (creating
        it on first use if needed), then inserts the 'running' row."""

        self.started_at = datetime.now()
        ensure_table()
        self._insert_run()

    # ==========================================================
    # ITEM COUNTERS (hashtags / profiles)
    # ==========================================================

    def set_items_loaded(self, count):
        """len(SELECTED_HASHTAGS) or len(selected_profiles) for this run."""

        self.items_loaded = count

    def increment_items_processed(self, count=1):
        """Call once per finished hashtag/profile loop iteration —
        alongside the existing audit.log_performance(...) call for that
        item."""

        self.items_processed += count

    # ==========================================================
    # POST COUNTERS (SAVE JSON dedupe — not comments)
    # ==========================================================

    def set_rows_collected(self, count):
        """len(collected_posts) — call right before the comment-scraping
        phase begins (right after the post interceptor is removed)."""

        self.rows_collected = count

    def increment_rows_inserted(self, count=1):
        """len(new_posts) — posts whose post_url wasn't already in the
        output JSON, from the SAVE JSON section."""

        self.rows_inserted += count

    def increment_duplicates(self, count=1):
        """Posts skipped because their post_url was already present in
        the output JSON."""

        self.duplicates_skipped += count

    # ==========================================================
    # COMMENT / REPLY COUNTERS (Instagram-specific)
    # ==========================================================

    def increment_comments_scraped(self, count=1):
        """len(final_comments) for one post — call alongside the
        existing audit.log_comment_summary(...) call for that post."""

        self.comments_scraped += count

    def increment_replies_scraped(self, count=1):
        """reply_count for one post — call alongside the existing
        audit.log_comment_summary(...) call for that post."""

        self.replies_scraped += count

    # ==========================================================
    # WARNINGS
    # ==========================================================

    def warning(self, message):
        """Not currently called by either scraper — neither script's
        AuditLogger has a warning level today. Kept because `warnings` /
        `warning_summary` are real columns on this table; wire this in
        if/when the scripts grow a warning-level audit call."""

        self.warning_count += 1
        self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    # ==========================================================
    # ERRORS
    # ==========================================================

    def log_error(self, exception, friendly_message=None):
        """Call this right after every existing audit.log_error(...)
        call, passing the same exception object. Increments the run's
        error tally — does not stop the scrape."""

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

        if exception_name == "OperationalError":
            return "Database connection failed"

        if exception_name in ("TimeoutError", "PlaywrightTimeoutError") \
                or "timeout" in exception_name.lower():
            return "Request timeout"

        if "net::err" in text_message:
            return "Network error"

        if "target page, context or browser has been closed" in text_message:
            return "Browser/page closed unexpectedly"

        if "429" in text_message:
            return "Rate limited"

        if "403" in text_message:
            return "Access denied"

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
                f"[InstagramPipelineRunLogger] {operation_name} failed "
                f"({type(e).__name__}: {e}) — continuing without it."
            )

    # ==========================================================
    # DATABASE — INSERT RUN
    # ==========================================================

    def _insert_run(self):

        sql = text("""
        INSERT INTO instagram_pipeline_run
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
        UPDATE instagram_pipeline_run
        SET

            finished_at = :finished_at,

            duration_seconds = :duration_seconds,

            status = :status,

            items_loaded = :items_loaded,

            items_processed = :items_processed,

            rows_collected = :rows_collected,

            rows_inserted = :rows_inserted,

            duplicates_skipped = :duplicates_skipped,

            comments_scraped = :comments_scraped,

            replies_scraped = :replies_scraped,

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

                        "comments_scraped": self.comments_scraped,

                        "replies_scraped": self.replies_scraped,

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