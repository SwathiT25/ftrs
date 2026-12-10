"""
FacebookPipelineRunLogger
===========================
Persists one row per Facebook scraper run into the Postgres table
`facebook_pipeline_run` (shared `shaktidb_social` DB, same one every other
platform's pipeline_run/pipeline_runs table lives on):

    CREATE TABLE facebook_pipeline_run (
        id                  BIGSERIAL PRIMARY KEY,
        run_id              UUID NOT NULL,
        pipeline_name       VARCHAR(100) NOT NULL,
        started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
        finished_at         TIMESTAMP WITHOUT TIME ZONE,
        duration_seconds    INTEGER,
        status              VARCHAR(20) NOT NULL DEFAULT 'running'
                                CHECK (status IN ('running', 'success', 'partial_success', 'failed')),
        item_type           VARCHAR(30) NOT NULL,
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

Unlike instagram_pipeline_run (comments_scraped/replies_scraped) or
whatsapp_pipeline_runs (channels_attempted/succeeded/failed), this table has
no comment-level or channel-level counters - Facebook's two pipelines are
plain per-keyword / per-profile Apify actor calls. Its two Facebook-specific
columns instead are:

  rows_filtered
      -> posts an Apify run returned that got dropped before being counted
         as "collected" (e.g. facebook_data.py's keyword-word-presence
         filter, or a missing timestamp) - mirrors the old script's
         keyword_filtered/missing_timestamp counters.

  api_limit_hit
      -> True if any Apify call this run returned exactly MAX_POSTS items
         (config's FACEBOOK.MAX_POSTS / PROFILE.MAX_POSTS), a signal that
         more posts likely exist than this run's cap allowed it to see.

Row lifecycle: start() first ensures the table exists (CREATE TABLE IF NOT
EXISTS - a no-op after the first run), then INSERTs a 'running' row keyed by
run_id. Exactly one of finish_success() / finish_partial_success() /
finish_failed() later UPDATEs that same row by run_id with final counts.

All database writes are best-effort: if Postgres is unreachable (or
facebook/.env's DB_* credentials aren't set up), the failure is printed and
swallowed so the scrape itself never fails because of a logging problem.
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
# Self-contained project .env, same convention as Instagram's
# InstagramPipelineRunLogger.py - social_media/facebook/.env, which ships
# its own copy of DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD pointed at
# the same shared shaktidb_social DB every other platform uses.
FACEBOOK_DIR = Path(__file__).resolve().parent.parent
load_dotenv(FACEBOOK_DIR / ".env")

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

# ==========================================================
# TABLE CREATION (auto-create on first use)
# ==========================================================
CREATE_TABLE_SQL = text("""
CREATE TABLE IF NOT EXISTS facebook_pipeline_run (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID NOT NULL,
    pipeline_name       VARCHAR(100) NOT NULL,
    started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at         TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds    INTEGER,
    status              VARCHAR(20) NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'success', 'partial_success', 'failed')),
    item_type           VARCHAR(30) NOT NULL,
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
""")


def ensure_table():
    """Creates facebook_pipeline_run if it doesn't already exist. Failures
    are printed and swallowed so a missing CREATE privilege never crashes
    the scrape itself."""

    try:
        with ENGINE.begin() as conn:
            conn.execute(CREATE_TABLE_SQL)
    except Exception as e:
        print(
            f"[FacebookPipelineRunLogger] ensure_table failed "
            f"({type(e).__name__}: {e}) - continuing without it."
        )


VALID_STATUSES = {"running", "success", "partial_success", "failed"}

# Wording that means Apify's rate limit / usage cap / monthly quota was hit
# (as opposed to an ordinary failure such as an actor crash). Matched against
# lower-cased exception text and actor status messages.
LIMIT_MARKERS = (
    "rate limit", "429", "402", "usage limit", "spend limit", "hard limit",
    "monthly usage", "daily limit", "monthly limit", "quota", "credit",
    "upgrade your plan",
)


# --- central pipeline logging bridge (fail-open) ---
import sys as _sys, pathlib as _pl
_sys.path.append(str(_pl.Path(__file__).resolve().parents[2]))
try:
    from central_logging.legacy_bridge import central_bridge
except Exception:  # never let central logging stop a scraper
    def central_bridge(*_a, **_k):
        return lambda _cls: _cls
# ----------------------------------------------------


@central_bridge("facebook")
class FacebookPipelineRunLogger:
    """One instance per script run. Call start() once the keyword/profile
    batch for this run is finalized, use the increment_*/set_* helpers as
    the scrape progresses, and call exactly one of finish_success() /
    finish_partial_success() / finish_failed() at the very end."""

    # ==========================================================
    # INITIALIZATION
    # ==========================================================

    def __init__(self, pipeline_name: str, item_type: str):

        self.pipeline_name = pipeline_name.strip()
        self.item_type = item_type.strip().upper()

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

        # Apify usage/spend cap or rate limit (not the MAX_POSTS cap above).
        # Drives the "Rate/Daily limit hit" status_message the alert email
        # recognises; also sets api_limit_hit, see set_rate_limit_hit().
        self.rate_limit_hit = False

        # Keywords/profiles whose Apify call failed (exception, or an actor
        # run that did not succeed). When it reaches items_loaded the whole
        # run failed, see finish_run().
        self.items_failed = 0

        self.warning_count = 0
        self.warning_summary = {}

        self.error_count = 0
        self.error_summary = {}

    # ==========================================================
    # LIFECYCLE — start
    # ==========================================================

    def start(self):
        """Call once, right after this run's selected keywords/profiles
        are finalized. Ensures the table exists, then inserts the
        'running' row."""

        self.started_at = datetime.now()
        ensure_table()
        self._insert_run()

    # ==========================================================
    # ITEM COUNTERS (keywords / profiles)
    # ==========================================================

    def set_items_loaded(self, count):
        """Number of keywords/profiles selected for this run."""

        self.items_loaded = count

    def increment_items_processed(self, count=1):
        """Call once per finished keyword/profile Apify call."""

        self.items_processed += count

    # ==========================================================
    # POST COUNTERS
    # ==========================================================

    def set_rows_collected(self, count):
        """Total posts returned by Apify across this run's keywords/profiles,
        before dedup against the existing output JSON."""

        self.rows_collected = count

    def increment_rows_inserted(self, count=1):
        """Posts whose url wasn't already in the output JSON."""

        self.rows_inserted += count

    def increment_duplicates(self, count=1):
        """Posts skipped because their url was already present in the
        output JSON."""

        self.duplicates_skipped += count

    def increment_rows_filtered(self, count=1):
        """Posts dropped before ever being considered for dedup - missing
        timestamp, or (facebook_data.py only) failed the keyword-presence
        filter."""

        self.rows_filtered += count

    def set_api_limit_hit(self, hit=True):
        """Flag this run as having hit the configured MAX_POSTS cap on at
        least one Apify call - a signal more posts likely existed than
        this run's cap allowed it to see."""

        self.api_limit_hit = bool(hit)

    def set_rate_limit_hit(self):
        """Flag this run as having hit Apify's usage/spend cap or rate limit
        (HTTP 402/429, an actor run that did not succeed, or an actor status
        message saying so). Also sets api_limit_hit so the dashboard's
        limit-hit count includes it. Idempotent."""

        self.rate_limit_hit = True
        self.api_limit_hit = True

    @staticmethod
    def is_limit_text(text_message):
        """True if the text (lower-cased here) says a limit/quota was hit."""

        text_message = str(text_message or "").lower()
        return any(marker in text_message for marker in LIMIT_MARKERS)

    @classmethod
    def is_limit_exception(cls, exception):
        """True if the exception looks like an Apify usage/rate limit
        (ApifyApiError status 402/429, or the text says so)."""

        if getattr(exception, "status_code", None) in (402, 429):
            return True

        return cls.is_limit_text(exception)

    def increment_items_failed(self, count=1):
        """Call once per keyword/profile whose Apify call raised."""

        self.items_failed += count

    def record_actor_run(self, run, log=None):
        """Call right after client.actor(...).call(). The actor can fail or
        abort without the client raising, so .call() just returns a
        non-SUCCEEDED run; it can also report SUCCEEDED while its status
        message says the rate limit was reached. `run` may be a dict or a
        model object, same as the callers' dataset-id lookup.

        A non-SUCCEEDED run counts as a rate/daily-limit hit only when its
        status message says so; otherwise (actor crash, abort, timeout) it is
        an ordinary error carrying the actor's status and message."""

        if isinstance(run, dict):
            raw_status, raw_message = run.get("status"), run.get("statusMessage")
        else:
            raw_status = getattr(run, "status", None)
            raw_message = getattr(run, "status_message", None)

        status = str(getattr(raw_status, "value", raw_status) or "").upper()
        message = str(raw_message or "")

        if status and status != "SUCCEEDED":
            self.increment_items_failed()
            if self.is_limit_text(message):
                detail = f"Rate/Daily limit hit: actor run {status} | StatusMessage={message}"
                self.set_rate_limit_hit()
                print(f"\n*** ACTOR RUN {status}: {message} -- rate/daily limit hit ***")
            else:
                detail = f"Actor run {status} | StatusMessage={message}"
                print(f"\n*** ACTOR RUN {status}: {message} ***")
            self.log_run_error(detail)
            if log:
                log.error(f"[ACTOR] {detail}")
        elif self.is_limit_text(message):
            detail = f"Rate limit reached | Status={status} | StatusMessage={message}"
            self.set_rate_limit_hit()
            self.warning(detail)
            if log:
                log.warning(f"[LIMIT] {detail}")
            print(f"\n*** APIFY RATE LIMIT REACHED: {message} ***")

    # ==========================================================
    # WARNINGS
    # ==========================================================

    def warning(self, message):
        self.warning_count += 1
        self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    # ==========================================================
    # ERRORS
    # ==========================================================

    def log_run_error(self, message):
        """For a problem with no Python exception object, e.g. an Apify actor
        run that did not succeed (the client does not raise for that)."""

        self.error_count += 1
        self.error_summary[message] = self.error_summary.get(message, 0) + 1

    def log_error(self, exception, friendly_message=None):
        """Call this right after catching an exception during the scrape.
        Increments the run's error tally - does not stop the scrape."""

        if friendly_message is None:
            friendly_message = self.map_exception(exception)
        elif self.is_limit_exception(exception) and "limit" not in friendly_message.lower():
            # Keep the caller's context but say it was a limit, so the alert
            # email is flagged LIMIT HIT.
            friendly_message = f"{friendly_message} - {self.map_exception(exception)}"

        if self.is_limit_exception(exception):
            self.set_rate_limit_hit()

        # Add the underlying cause so error_summary / the alert email carry it
        # too, not only the log file ("...: ConnectionError: connection reset").
        cause = " ".join(str(exception).split())[:200]
        exc_name = type(exception).__name__
        if cause and cause.lower() not in friendly_message.lower():
            if friendly_message == exc_name:
                friendly_message = f"{exc_name}: {cause}"
            else:
                friendly_message = f"{friendly_message}: {exc_name}: {cause}"
        elif not cause and exc_name not in friendly_message:
            friendly_message = f"{friendly_message}: {exc_name}"

        self.error_count += 1
        self.error_summary[friendly_message] = (
            self.error_summary.get(friendly_message, 0) + 1
        )

        return friendly_message

    @staticmethod
    def map_exception(exception):
        """Best-effort human-readable label for an exception - used as the
        run's status_message when a run fails outright."""

        exception_name = type(exception).__name__
        text_message = str(exception).lower()

        if exception_name == "OperationalError":
            return "Database connection failed"

        if "timeout" in exception_name.lower() or "timeout" in text_message:
            return "Request timeout"

        status_code = getattr(exception, "status_code", None)

        if status_code == 429 or "429" in text_message or "rate limit" in text_message:
            return "Apify rate limit exceeded"

        if (
            status_code == 402
            or any(m in text_message for m in ("usage limit", "spend limit", "hard limit", "monthly usage", "quota"))
        ):
            return "Apify usage/spend limit exceeded"

        if "rate" in text_message:
            return "Rate limited"

        if "403" in text_message or "access denied" in text_message:
            return "Access denied"

        if "apify" in text_message:
            return "Apify actor call failed"

        return exception_name

    # ==========================================================
    # FINISH
    # ==========================================================

    def finish_success(self, message="Run completed successfully."):
        self._finish("success", message)

    def finish_partial_success(self, message="Run completed with recorded errors."):
        if self.rate_limit_hit and "limit" not in message.lower():
            message = f"Rate/Daily limit hit: {message}"
        self._finish("partial_success", message)

    def finish_failed(self, message="Unexpected error terminated the run."):
        self._finish("failed", message)

    def finish_run(self):
        """End the run from its tallies - call this instead of picking
        finish_success/partial_success/failed by hand:

          every keyword/profile failed -> failed          (red alert)
          some failed, or a limit hit  -> partial_success (red if a limit)
          nothing wrong                -> success

        A rate-limited run that only logged warnings is still partial_success,
        otherwise it would end as 'success' and never alert."""

        first_error = next(iter(self.error_summary), None)
        detail = f" First error: {first_error}" if first_error else ""

        if self.items_loaded > 0 and self.items_failed >= self.items_loaded:
            what = "Rate / Daily limit hit: " if self.rate_limit_hit else ""
            self.finish_failed(
                f"{what}All {self.items_loaded} {self.item_type.lower()}(s) failed.{detail}"[:500]
            )
        elif self.rate_limit_hit:
            self.finish_partial_success(
                f"Rate / Daily limit hit: {self.error_count} recorded error(s), "
                f"{self.warning_count} warning(s).{detail}"[:500]
            )
        elif self.error_count > 0:
            self.finish_partial_success(
                f"Run completed with {self.error_count} recorded error(s).{detail}"[:500]
            )
        else:
            self.finish_success()

    def _finish(self, status, message):

        self.finished_at = datetime.now()
        self.status = status
        self.status_message = message

        self._update_run()

    # ==========================================================
    # SAFE DATABASE OPERATION
    # ==========================================================

    def _safe_db_operation(self, operation_name, operation):
        try:
            operation()
        except Exception as e:
            print(
                f"[FacebookPipelineRunLogger] {operation_name} failed "
                f"({type(e).__name__}: {e}) - continuing without it."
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
