import os
import uuid
import json
import logging
import traceback

from pathlib import Path
from datetime import datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import create_engine, text


# ==========================================================
# DATABASE CONFIGURATION
# ==========================================================

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

DB_HOST = os.getenv("LINKEDIN_DB_HOST")
DB_PORT = os.getenv("LINKEDIN_DB_PORT")
DB_NAME = os.getenv("LINKEDIN_DB_NAME")
DB_USER = os.getenv("LINKEDIN_DB_USER")
DB_PASSWORD = os.getenv("LINKEDIN_DB_PASSWORD")

DATABASE_URL = (
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

ENGINE = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    connect_args={
        "connect_timeout": 10
    }
)

# ==========================================================
# TABLE NAME
# ==========================================================
# This logger was originally copy-pasted from YouTube's own run-logger
# (see the leftover "YouTube rate limit" / "YouTube access denied"
# strings that used to live in map_exception() below, now cleaned up)
# and wrote into a generic `pipeline_runs` table. Because
# LINKEDIN_DB_HOST/PORT/NAME/USER/PASSWORD actually point at the SAME
# Postgres host/db every other platform uses (fortress_ntxx_db on
# 10.10.116.170:35432 — see ingest.py's POSTGRES_* config), that generic
# table name meant LinkedIn's run-log rows were landing in the exact
# same `pipeline_runs` table YouTube's own pipelines write to, mixing
# the two platforms' run histories together.
#
# This logger now owns its own table, `linkedin_pipeline_runs`, so its
# bookkeeping is fully separate from every other platform's. This does
# NOT affect where scraped LinkedIn post content goes — that still
# flows into the shared `social_posts` table via main.py's
# _linkedin_merge_jsonl_output() -> ingest.py's normalize()/run_ingest().
# This table is purely pipeline run/bookkeeping metadata.
PIPELINE_RUNS_TABLE = "linkedin_pipeline_runs"

# ==========================================================
# SELF-PROVISIONING — CREATE TABLE IF NOT EXISTS
# ==========================================================
# Previously this table's creation lived only in linkedin_db_setup.py,
# a separate script someone has to remember to run. This logger no
# longer depends on that: it ensures its own table (and indexes) exist
# the moment this module is imported, so a fresh environment "just
# works" the first time linkedin_pipeline_v5.py or
# linkedin_source_monitor_v2.py runs, with no manual setup step.
# linkedin_db_setup.py still creates the same table (kept in sync, see
# that file) for anyone who prefers to provision explicitly ahead of
# time — CREATE TABLE IF NOT EXISTS makes running both harmless.
#
# Wrapped in try/except for the same fail-soft reason as every other DB
# operation in this file: a database that's unreachable at import time
# (e.g. during local development, or a transient network blip) must
# never prevent the scraper itself from running. If this fails, the
# first _insert_run()/_update_run() call will simply hit the same
# _safe_db_operation() fail-soft path and log the error there instead.
_CREATE_PIPELINE_RUNS_TABLE_SQL = text(f"""
CREATE TABLE IF NOT EXISTS {PIPELINE_RUNS_TABLE}
(
    id BIGSERIAL PRIMARY KEY,
    run_id UUID NOT NULL UNIQUE,
    pipeline_name VARCHAR(100) NOT NULL,
    item_type VARCHAR(30),
    started_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    duration_seconds INTEGER,
    status VARCHAR(20) NOT NULL,
    status_message TEXT,
    items_loaded INTEGER DEFAULT 0,
    items_processed INTEGER DEFAULT 0,
    rows_collected INTEGER DEFAULT 0,
    rows_inserted INTEGER DEFAULT 0,
    duplicates_skipped INTEGER DEFAULT 0,
    urls_discovered INTEGER DEFAULT 0,
    urls_fetched INTEGER DEFAULT 0,
    login_pages INTEGER DEFAULT 0,
    too_old INTEGER DEFAULT 0,
    insert_conflicts INTEGER DEFAULT 0,
    search_duration_seconds REAL DEFAULT 0,
    processing_duration_seconds REAL DEFAULT 0,
    average_fetch_seconds REAL DEFAULT 0,
    warnings INTEGER DEFAULT 0,
    warning_summary JSONB,
    errors INTEGER DEFAULT 0,
    error_summary JSONB,
    created_at TIMESTAMP DEFAULT NOW()
);
""")

_CREATE_PIPELINE_RUNS_INDEXES_SQL = [
    text(f"CREATE INDEX IF NOT EXISTS idx_{PIPELINE_RUNS_TABLE}_pipeline "
         f"ON {PIPELINE_RUNS_TABLE}(pipeline_name);"),
    text(f"CREATE INDEX IF NOT EXISTS idx_{PIPELINE_RUNS_TABLE}_started "
         f"ON {PIPELINE_RUNS_TABLE}(started_at DESC);"),
    text(f"CREATE INDEX IF NOT EXISTS idx_{PIPELINE_RUNS_TABLE}_status "
         f"ON {PIPELINE_RUNS_TABLE}(status);"),
]


def _ensure_pipeline_runs_table():
    try:
        with ENGINE.begin() as conn:
            conn.execute(_CREATE_PIPELINE_RUNS_TABLE_SQL)
            for stmt in _CREATE_PIPELINE_RUNS_INDEXES_SQL:
                conn.execute(stmt)
    except Exception as e:
        print("\n========== LOGGER DB SETUP ERROR ==========")
        print(f"Could not ensure '{PIPELINE_RUNS_TABLE}' exists: "
              f"{type(e).__name__}: {e}")
        print("Pipeline will continue running; run logging to Postgres "
              "may fail until the table/DB is reachable.")
        print("============================================\n")


_ensure_pipeline_runs_table()


# --- central pipeline logging bridge (fail-open) ---
import sys as _sys, pathlib as _pl
_sys.path.append(str(_pl.Path(__file__).resolve().parents[2]))
try:
    from central_logging.legacy_bridge import central_bridge
except Exception:  # never let central logging stop a scraper
    def central_bridge(*_a, **_k):
        return lambda _cls: _cls
# ----------------------------------------------------


@central_bridge("linkedin")
class PipelineRunLogger:

    # ==========================================================
    # INITIALIZATION
    # ==========================================================

    def __init__(
        self,
        pipeline_name: str,
        item_type: str
    ):

        self.pipeline_name = pipeline_name.strip().lower()
        self.item_type = item_type.strip().upper()

        self.run_id = str(uuid.uuid4())

        self.started_at = None
        self.finished_at = None

        self.status = "RUNNING"
        self.status_message = ""

        # ----------------------------
        # Counters
        # ----------------------------

        self.items_loaded = 0
        self.items_processed = 0

        self.rows_collected = 0

        self.rows_inserted = 0

        self.duplicates_skipped = 0
        self.urls_discovered = 0

        self.urls_fetched = 0

        self.login_pages = 0

        self.too_old = 0

        self.insert_conflicts = 0

        self.search_duration_seconds = 0

        self.processing_duration_seconds = 0

        self.average_fetch_seconds = 0

        self.warning_count = 0
        self.error_count = 0

        # ----------------------------
        # Warning / Error summaries
        # ----------------------------

        self.warning_summary = {}
        self.error_summary = {}


        # ----------------------------
        # Logger
        # ----------------------------

        self.logger = self._create_logger()


    # ==========================================================
    # LOGGER
    # ==========================================================

    def _create_logger(self):
        
        logger_name = self.pipeline_name

        logger = logging.getLogger(logger_name)

        logger.setLevel(logging.INFO)

        logger.propagate = False

        if logger.handlers:
            return logger

        base_dir = Path(__file__).resolve().parent.parent

        today = datetime.now()

        log_dir = (
            base_dir /
            "logs" /
            today.strftime("%Y") /
            today.strftime("%m")
        )

        # print(log_dir)

        log_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        log_file = (
            log_dir /
            f"{self.pipeline_name}.log"
        )

        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s"
        )

        file_handler = logging.FileHandler(
            log_file,
            encoding="utf-8"
        )

        file_handler.setFormatter(formatter)

        logger.addHandler(file_handler)

        return logger

    # ==========================================================
    # HELPERS
    # ==========================================================

    @staticmethod
    def utc_now():

        return datetime.now()

    @staticmethod
    def calculate_duration_seconds(
        started,
        finished
    ):

        return int(
            (finished - started).total_seconds()
        )

    # ==========================================================
    # SUMMARY HELPERS
    # ==========================================================

    def _increment_warning_summary(
        self,
        message
    ):

        self.warning_summary[message] = (
            self.warning_summary.get(message, 0) + 1
        )

    def _increment_error_summary(
        self,
        message
    ):

        self.error_summary[message] = (
            self.error_summary.get(message, 0) + 1
        )

    # ==========================================================
    # FRIENDLY ERROR MESSAGES
    # ==========================================================

    @staticmethod
    def map_exception(exception):

        exception_name = type(exception).__name__
        text_message = str(exception).lower()

        if "OperationalError" == exception_name:
            return "Database connection failed"

        if "ConnectionError" == exception_name:
            return "Network connection failure"

        if "Timeout" in exception_name:
            return "Request timeout"

        if "ContentDecodingError" == exception_name:
            return "Invalid compressed response"

        if "JSONDecodeError" == exception_name:
            return "Invalid JSON response"

        if "SSLError" == exception_name:
            return "SSL handshake failure"

        if "ProxyError" == exception_name:
            return "Proxy connection failure"

        if "429" in text_message:
            return "Rate limit exceeded (HTTP 429)"

        if "403" in text_message:
            return "Access denied (HTTP 403)"

        if "404" in text_message:
            return "Resource not found"
        if exception_name == "ConnectionRefusedError":
            return "POT server unavailable"

        if exception_name == "MaxRetryError":
            return "POT server unavailable"
        if "127.0.0.1:4416" in text_message:
            return "POT server unavailable"
        if "remote end closed connection" in text_message:
            return "POT server disconnected"

        return exception_name

    # ==========================================================
    # JSON HELPERS
    # ==========================================================

    def warning_summary_json(self):

        return json.dumps(
            self.warning_summary,
            ensure_ascii=False
        )

    def error_summary_json(self):

        return json.dumps(
            self.error_summary,
            ensure_ascii=False
        )

    
    # ==========================================================
    # START RUN
    # ==========================================================

    def start(self):

        # print("LOGGER START CALLED")

        self.started_at = self.utc_now()

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("PIPELINE STARTED")
        self.logger.info("=" * 70)
        self.logger.info("Pipeline : %s", self.pipeline_name)
        self.logger.info("Run ID   : %s", self.run_id)
        self.logger.info("Item Type: %s", self.item_type)
        self.logger.info(
            "Process ID: %s",
            os.getpid()
        )
        self.logger.info("Started  : %s", self.started_at.isoformat())
        self.logger.info("=" * 70)

        self._insert_run()

    # ==========================================================
    # INFO
    # ==========================================================

    def info(self, message):

        self.logger.info(message)

    # ==========================================================
    # WARNING
    # ==========================================================

    def warning(self, message):

        self.warning_count += 1

        self._increment_warning_summary(message)

        self.logger.warning(message)

    # ==========================================================
    # ERROR
    # ==========================================================

    def error(self, message):

        self.error_count += 1

        self._increment_error_summary(message)

        self.logger.error(message)

    # ==========================================================
    # EXCEPTION
    # ==========================================================

    def exception(
        self,
        exception,
        friendly_message=None,
        count_as_error=True
    ):
        if friendly_message is None:
            friendly_message = self.map_exception(exception)

        if not friendly_message:
            friendly_message = type(exception).__name__
        
        if count_as_error:
            
            self.error_count += 1

            self._increment_error_summary(
                friendly_message
            )

        else:
            self.warning_count += 1
            self._increment_warning_summary(
                friendly_message
            )

        self.logger.error("ERROR_START")

        self.logger.error(
            "Friendly Message : %s",
            friendly_message
        )

        self.logger.error(
            "Exception Type : %s",
            type(exception).__name__
        )

        self.logger.error("Traceback:")

        traceback_text = "".join(
            traceback.format_exception(
                type(exception),
                exception,
                exception.__traceback__
            )
        )

        for line in traceback_text.rstrip().splitlines():

            self.logger.error(line)

        self.logger.error("ERROR_END")

        return friendly_message

    # ==========================================================
    # COUNTER HELPERS
    # ==========================================================

    def set_items_loaded(self, count):

        self.items_loaded = count

        self.info(
            f"Items loaded : {count}"
        )
    
    def increment_items_loaded(self, count=1):
        self.items_loaded += count


    def set_items_processed(self, count):

        self.items_processed = count

        self.info(
            f"Items processed : {count}"
        )
    
    def increment_items_processed(self, count=1):
        self.items_processed += count


    def increment_rows_inserted(
        self,
        count=1
    ):

        self.rows_inserted += count

    def increment_duplicates(
        self,
        count=1
    ):

        self.duplicates_skipped += count

    def set_urls_discovered(self, count):
        self.urls_discovered = count


    def set_urls_fetched(self, count):
        self.urls_fetched = count


    def set_login_pages(self, count):
        self.login_pages = count


    def set_too_old(self, count):
        self.too_old = count


    def set_insert_conflicts(self, count):
        self.insert_conflicts = count


    def set_search_duration(self, seconds):
        self.search_duration_seconds = round(seconds, 2)


    def set_processing_duration(self, seconds):
        self.processing_duration_seconds = round(seconds, 2)


    def set_average_fetch_time(self, seconds):
        self.average_fetch_seconds = round(seconds, 3)

    
    def set_rows_collected(self, count):
    
        self.rows_collected = count

    def increment_rows_collected(self, count=1):
        self.rows_collected += count


    # ==========================================================
    # LOGGING HELPERS
    # ==========================================================

    def log_section(self, title):

        self.logger.info("")
        self.logger.info("-" * 70)
        self.logger.info(title.upper())
        self.logger.info("-" * 70)

    def log_keyword(self, keyword):

        self.info(
            f'Processing keyword : "{keyword}"'
        )

    def log_channel(self, channel):

        self.info(
            f'Processing channel : "{channel}"'
        )

    def log_video(self, video_title):

        self.info(
            f'Processing video : "{video_title}"'
        )

    # ==========================================================
    # SAFE DATABASE OPERATION
    # ==========================================================

    def _safe_db_operation(
        self,
        operation_name,
        operation
    ):
        """
        Execute a database operation safely.

        If the database is unavailable, the pipeline should
        continue running and the error should only be written
        to the log file.
        """

        try:

            operation()

        except Exception as e:

            print("\n========== LOGGER DB ERROR ==========")
            print(operation_name)
            print(type(e).__name__)
            print(str(e))
            print("=====================================\n")

            self.logger.error("=" * 70)
    


    # ==========================================================
    # DATABASE - INSERT RUN
    # ==========================================================

    def _insert_run(self):
        # print("INSERT RUN CALLED")

        sql = text(f"""
        INSERT INTO {PIPELINE_RUNS_TABLE}
        (
            run_id,
            pipeline_name,
            item_type,
            started_at,
            status
        )
        VALUES
        (
            :run_id,
            :pipeline_name,
            :item_type,
            :started_at,
            :status
        )
        """)

        def operation():

            with ENGINE.begin() as conn:

                conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,
                        "pipeline_name": self.pipeline_name,
                        "item_type": self.item_type,
                        "started_at": self.started_at,
                        "status": self.status
                    }
                )

        self._safe_db_operation(
            "INSERT RUN",
            operation
        )

    # ==========================================================
    # DATABASE - UPDATE RUN
    # ==========================================================

    def _update_run(self):

        sql = text(f"""
        UPDATE {PIPELINE_RUNS_TABLE}
        SET

            finished_at = :finished_at,

            duration_seconds = :duration_seconds,

            status = :status,

            items_loaded = :items_loaded,

            items_processed = :items_processed,

            rows_collected = :rows_collected,

            rows_inserted = :rows_inserted,

            duplicates_skipped = :duplicates_skipped,
            
            urls_discovered = :urls_discovered,

            urls_fetched = :urls_fetched,

            login_pages = :login_pages,

            too_old = :too_old,

            insert_conflicts = :insert_conflicts,

            search_duration_seconds = :search_duration_seconds,

            processing_duration_seconds = :processing_duration_seconds,

            average_fetch_seconds = :average_fetch_seconds,

            warnings = :warnings,

            warning_summary = CAST(:warning_summary AS JSONB),

            errors = :errors,

            error_summary = CAST(:error_summary AS JSONB),

            status_message = :status_message

        WHERE run_id = :run_id
        """)

        duration = self.calculate_duration_seconds(
            self.started_at,
            self.finished_at
        )

        def operation():
    
            with ENGINE.begin() as conn:

                conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,

                        "finished_at": self.finished_at,

                        "duration_seconds": duration,

                        "status": self.status,

                        "items_loaded": self.items_loaded,

                        "items_processed": self.items_processed,

                        "rows_inserted": self.rows_inserted,

                        "rows_collected": self.rows_collected,

                        "duplicates_skipped": self.duplicates_skipped,

                        "urls_discovered": self.urls_discovered,

                        "urls_fetched": self.urls_fetched,

                        "login_pages": self.login_pages,

                        "too_old": self.too_old,

                        "insert_conflicts": self.insert_conflicts,

                        "search_duration_seconds": self.search_duration_seconds,

                        "processing_duration_seconds": self.processing_duration_seconds,

                        "average_fetch_seconds": self.average_fetch_seconds,

                        "warnings": self.warning_count,

                        "warning_summary": self.warning_summary_json(),

                        "errors": self.error_count,

                        "error_summary": self.error_summary_json(),

                        "status_message": self.status_message
                    }
                )

        self._safe_db_operation(
            "UPDATE RUN",
            operation
        )


    # ==========================================================
    # CLEANUP LOGGER
    # ==========================================================

    def _cleanup_logger(self):

        for handler in self.logger.handlers[:]:

            try:

                handler.flush()

                handler.close()

            except Exception:

                pass

        self.logger.handlers.clear()


    # ==========================================================
    # FINISH SUCCESS
    # ==========================================================

    def finish_success(
        self,
        message="Run completed successfully."
    ):

        self.finished_at = self.utc_now()

        self.status = "SUCCESS"

        self.status_message = message

        duration = self.calculate_duration_seconds(
            self.started_at,
            self.finished_at
        )

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("PIPELINE FINISHED")
        self.logger.info("Status              : SUCCESS")
        self.logger.info("Duration (seconds)  : %s", duration)
        self.logger.info("Items Loaded        : %s", self.items_loaded)
        self.logger.info("Items Processed     : %s", self.items_processed)
        self.logger.info(
            "Rows Collected      : %s",
            self.rows_collected
        )

        self.logger.info(
            "Rows Inserted       : %s",
            self.rows_inserted
        )

        self.logger.info("Duplicates Skipped  : %s", self.duplicates_skipped)
        self.logger.info("URLs Discovered    : %s", self.urls_discovered)

        self.logger.info("URLs Fetched       : %s", self.urls_fetched)

        self.logger.info("Login Pages        : %s", self.login_pages)

        self.logger.info("Too Old            : %s", self.too_old)

        self.logger.info("Insert Conflicts   : %s", self.insert_conflicts)

        self.logger.info("Search Time (sec)  : %.2f", self.search_duration_seconds)

        self.logger.info("Processing Time    : %.2f", self.processing_duration_seconds)

        self.logger.info("Avg Fetch (sec)    : %.3f", self.average_fetch_seconds)

        self.logger.info("Warnings            : %s", self.warning_count)
        self.logger.info("Errors              : %s", self.error_count)
        self.logger.info("=" * 70)

        self._update_run()

        self._cleanup_logger()


    def finish_partial_success(
        self,
        message="Run completed with some warnings."
    ):

        self.finished_at = self.utc_now()

        self.status = "PARTIAL_SUCCESS"

        self.status_message = message

        duration = self.calculate_duration_seconds(
            self.started_at,
            self.finished_at
        )

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("PIPELINE FINISHED")
        self.logger.info("Status              : PARTIAL_SUCCESS")
        self.logger.info("Duration (seconds)  : %s", duration)
        self.logger.info("Items Loaded        : %s", self.items_loaded)
        self.logger.info("Items Processed     : %s", self.items_processed)
        self.logger.info(
            "Rows Collected      : %s",
            self.rows_collected
        )

        self.logger.info(
            "Rows Inserted       : %s",
            self.rows_inserted
        )

        self.logger.info("Duplicates Skipped  : %s", self.duplicates_skipped)
        self.logger.info("URLs Discovered    : %s", self.urls_discovered)

        self.logger.info("URLs Fetched       : %s", self.urls_fetched)

        self.logger.info("Login Pages        : %s", self.login_pages)

        self.logger.info("Too Old            : %s", self.too_old)

        self.logger.info("Insert Conflicts   : %s", self.insert_conflicts)

        self.logger.info("Search Time (sec)  : %.2f", self.search_duration_seconds)

        self.logger.info("Processing Time    : %.2f", self.processing_duration_seconds)

        self.logger.info("Avg Fetch (sec)    : %.3f", self.average_fetch_seconds)

        self.logger.info("Warnings            : %s", self.warning_count)
        self.logger.info("Errors              : %s", self.error_count)
        self.logger.info("Reason              : %s", message)
        self.logger.info("=" * 70)

        self._update_run()

        self._cleanup_logger()

    # ==========================================================
    # FINISH FAILED
    # ==========================================================

    def finish_failed(
        self,
        message="Unexpected system error."
    ):

        self.finished_at = self.utc_now()

        self.status = "FAILED"

        self.status_message = message

        duration = self.calculate_duration_seconds(
            self.started_at,
            self.finished_at
        )

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("PIPELINE FINISHED")
        self.logger.info("Status              : FAILED")
        self.logger.info("Duration (seconds)  : %s", duration)
        self.logger.info("Items Loaded        : %s", self.items_loaded)
        self.logger.info("Items Processed     : %s", self.items_processed)
        self.logger.info(
            "Rows Collected      : %s",
            self.rows_collected
        )

        self.logger.info(
            "Rows Inserted       : %s",
            self.rows_inserted
        )

        self.logger.info("Duplicates Skipped  : %s", self.duplicates_skipped)
        
        self.logger.info("URLs Discovered    : %s", self.urls_discovered)

        self.logger.info("URLs Fetched       : %s", self.urls_fetched)

        self.logger.info("Login Pages        : %s", self.login_pages)

        self.logger.info("Too Old            : %s", self.too_old)

        self.logger.info("Insert Conflicts   : %s", self.insert_conflicts)

        self.logger.info("Search Time (sec)  : %.2f", self.search_duration_seconds)

        self.logger.info("Processing Time    : %.2f", self.processing_duration_seconds)

        self.logger.info("Avg Fetch (sec)    : %.3f", self.average_fetch_seconds)

        self.logger.info("Warnings            : %s", self.warning_count)
        self.logger.info("Errors              : %s", self.error_count)
        self.logger.info("Reason              : %s", message)
        self.logger.info("=" * 70)

        self._update_run()

        self._cleanup_logger()