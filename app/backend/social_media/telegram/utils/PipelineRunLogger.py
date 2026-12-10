"""
telegram/utils/PipelineRunLogger.py
====================================
Same structured pipeline-run logger used by YOUTUBE1/utils/PipelineRunLogger.py,
adapted for Telegram:

- Writes to social_media/telegram/logs/<year>/<month>/<pipeline_name>.log
  with the exact "%(asctime)s | %(levelname)-7s | %(message)s" format
  (default asctime includes ",mmm" milliseconds -- required for the
  dashboard's utils/log_parser.py regex to match a line at all).
- Wraps exceptions in the ERROR_START / Friendly Message / Exception Type /
  Traceback / ERROR_END block the dashboard's parser looks for.
- Inserts/updates a row per run in the shared `pipeline_runs` table (the
  same table YouTube's channel_monitor / video_metadata_enricher / keyword
  scripts write to), so Telegram shows up in the dashboard's Pipeline
  Health / Activity views exactly like YouTube does, instead of never
  appearing at all.

Uses the same PG* env vars telegram_pipeline.py / telegram_db_setup.py
already read (PGHOST / PGPORT / PGDATABASE / PGUSER / PGPASSWORD), so no
new environment variables are required.
"""

import os
import uuid
import json
import logging
import traceback

from pathlib import Path
from datetime import datetime

from dotenv import load_dotenv
from sqlalchemy import create_engine, text


# ==========================================================
# DATABASE CONFIGURATION
# ==========================================================

BASE_DIR = Path(__file__).resolve().parent.parent  # …/social_media/telegram/
load_dotenv(BASE_DIR.parent / ".env")               # …/social_media/.env

DB_HOST = os.environ.get("PGHOST", "10.10.116.170")
DB_PORT = os.environ.get("PGPORT", "35432")
DB_NAME = os.environ.get("PGDATABASE", "fortress_ntxx_db")
DB_USER = os.environ.get("PGUSER", "rakshitha")
DB_PASSWORD = os.environ["PGPASSWORD"]  # required -- no hardcoded default

DATABASE_URL = (
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

ENGINE = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    connect_args={"connect_timeout": 10},
)

# The dashboard backend (backend/services/telegram_service.py /
# telegram_statistics_service.py) queries a dedicated `telegram_pipeline_runs`
# table -- the same per-platform naming convention already used for LinkedIn
# (`linkedin_pipeline_runs`, see backend/services/linkedin_service.py), not
# the single shared `pipeline_runs` table YouTube's older scripts write to.
# Create it if it doesn't exist yet so the dashboard actually has real data
# to show instead of always falling back to its placeholder.
RUNS_TABLE = "telegram_pipeline_runs"

_CREATE_RUNS_TABLE_SQL = text(f"""
CREATE TABLE IF NOT EXISTS {RUNS_TABLE} (
    run_id                   UUID PRIMARY KEY,
    pipeline_name            TEXT NOT NULL,
    item_type                TEXT,
    started_at                TIMESTAMPTZ,
    finished_at               TIMESTAMPTZ,
    duration_seconds          INTEGER,
    status                    TEXT,
    items_loaded              INTEGER DEFAULT 0,
    items_processed           INTEGER DEFAULT 0,
    rows_collected             INTEGER DEFAULT 0,
    rows_inserted              INTEGER DEFAULT 0,
    duplicates_skipped         INTEGER DEFAULT 0,
    video_metadata_upserted    INTEGER DEFAULT 0,
    warnings                  INTEGER DEFAULT 0,
    warning_summary            JSONB,
    errors                    INTEGER DEFAULT 0,
    error_summary              JSONB,
    status_message             TEXT,
    created_at                 TIMESTAMPTZ DEFAULT now()
);
""")

_runs_table_ready = False


def _ensure_runs_table():
    global _runs_table_ready
    if _runs_table_ready:
        return
    with ENGINE.begin() as conn:
        conn.execute(_CREATE_RUNS_TABLE_SQL)
    _runs_table_ready = True


class PipelineRunLogger:

    # ==========================================================
    # INITIALIZATION
    # ==========================================================

    def __init__(self, pipeline_name: str, item_type: str):

        self.pipeline_name = pipeline_name.strip().lower()
        self.item_type = item_type.strip().upper()

        self.run_id = str(uuid.uuid4())

        self.started_at = None
        self.finished_at = None

        self.status = "RUNNING"
        self.status_message = ""

        # Counters
        self.items_loaded = 0
        self.items_processed = 0
        self.rows_collected = 0
        self.rows_inserted = 0
        self.duplicates_skipped = 0
        self.video_metadata_upserted = 0  # unused for Telegram, kept for schema parity
        self.warning_count = 0
        self.error_count = 0

        self.warning_summary = {}
        self.error_summary = {}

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

        base_dir = Path(__file__).resolve().parent.parent  # …/social_media/telegram/
        today = datetime.now()

        log_dir = base_dir / "logs" / today.strftime("%Y") / today.strftime("%m")
        log_dir.mkdir(parents=True, exist_ok=True)

        log_file = log_dir / f"{self.pipeline_name}.log"

        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s"
        )

        file_handler = logging.FileHandler(log_file, encoding="utf-8")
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
    def calculate_duration_seconds(started, finished):
        return int((finished - started).total_seconds())

    def _increment_warning_summary(self, message):
        self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    def _increment_error_summary(self, message):
        self.error_summary[message] = self.error_summary.get(message, 0) + 1

    # ==========================================================
    # FRIENDLY ERROR MESSAGES
    # ==========================================================

    @staticmethod
    def map_exception(exception):

        exception_name = type(exception).__name__
        text_message = str(exception).lower()

        if exception_name == "OperationalError":
            return "Database connection failed"
        if exception_name == "ConnectionError":
            return "Network connection failure"
        if "Timeout" in exception_name:
            return "Request timeout"
        if exception_name == "JSONDecodeError":
            return "Invalid JSON response"
        if exception_name == "SSLError":
            return "SSL handshake failure"
        if exception_name == "ProxyError":
            return "Proxy connection failure"
        if "FloodWaitError" in exception_name:
            return "Telegram rate limit (FloodWait)"
        if "ChannelPrivateError" in exception_name:
            return "Channel is private or inaccessible"
        if "UsernameNotOccupiedError" in exception_name:
            return "Channel handle does not exist"
        if "AuthKeyError" in exception_name or "SessionPasswordNeeded" in exception_name:
            return "Telegram session is invalid or expired"
        if "429" in text_message:
            return "Rate limited"
        if "403" in text_message:
            return "Access denied"
        if "404" in text_message:
            return "Resource not found"

        return exception_name

    # ==========================================================
    # JSON HELPERS
    # ==========================================================

    def warning_summary_json(self):
        return json.dumps(self.warning_summary, ensure_ascii=False)

    def error_summary_json(self):
        return json.dumps(self.error_summary, ensure_ascii=False)

    # ==========================================================
    # START RUN
    # ==========================================================

    def start(self):

        self.started_at = self.utc_now()

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("PIPELINE STARTED")
        self.logger.info("=" * 70)
        self.logger.info("Pipeline : %s", self.pipeline_name)
        self.logger.info("Run ID   : %s", self.run_id)
        self.logger.info("Item Type: %s", self.item_type)
        self.logger.info("Process ID: %s", os.getpid())
        self.logger.info("Started  : %s", self.started_at.isoformat())
        self.logger.info("=" * 70)

        self._insert_run()

    # ==========================================================
    # INFO / WARNING / ERROR / EXCEPTION
    # ==========================================================

    def info(self, message):
        self.logger.info(message)

    def warning(self, message):
        self.warning_count += 1
        self._increment_warning_summary(message)
        self.logger.warning(message)

    def error(self, message):
        self.error_count += 1
        self._increment_error_summary(message)
        self.logger.error(message)

    def exception(self, exception, friendly_message=None):

        self.error_count += 1

        if friendly_message is None:
            friendly_message = self.map_exception(exception)

        self._increment_error_summary(friendly_message)

        self.logger.error("ERROR_START")
        self.logger.error("Friendly Message : %s", friendly_message)
        self.logger.error("Exception Type : %s", type(exception).__name__)
        self.logger.error("Traceback:")

        traceback_text = "".join(
            traceback.format_exception(type(exception), exception, exception.__traceback__)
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
        self.info(f"Items loaded : {count}")

    def increment_items_loaded(self, count=1):
        self.items_loaded += count

    def set_items_processed(self, count):
        self.items_processed = count
        self.info(f"Items processed : {count}")

    def increment_items_processed(self, count=1):
        self.items_processed += count

    def increment_rows_inserted(self, count=1):
        self.rows_inserted += count

    def increment_duplicates(self, count=1):
        self.duplicates_skipped += count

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

    def log_channel(self, channel):
        self.info(f'Processing channel : "{channel}"')

    # ==========================================================
    # SAFE DATABASE OPERATION
    # ==========================================================

    def _safe_db_operation(self, operation_name, operation):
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

        sql = text(f"""
        INSERT INTO {RUNS_TABLE}
        (
            run_id, pipeline_name, item_type, started_at, status
        )
        VALUES
        (
            :run_id, :pipeline_name, :item_type, :started_at, :status
        )
        """)

        def operation():
            _ensure_runs_table()
            with ENGINE.begin() as conn:
                conn.execute(sql, {
                    "run_id": self.run_id,
                    "pipeline_name": self.pipeline_name,
                    "item_type": self.item_type,
                    "started_at": self.started_at,
                    "status": self.status,
                })

        self._safe_db_operation("INSERT RUN", operation)

    # ==========================================================
    # DATABASE - UPDATE RUN
    # ==========================================================

    def _update_run(self):

        sql = text(f"""
        UPDATE {RUNS_TABLE}
        SET
            finished_at = :finished_at,
            duration_seconds = :duration_seconds,
            status = :status,
            items_loaded = :items_loaded,
            items_processed = :items_processed,
            rows_collected = :rows_collected,
            rows_inserted = :rows_inserted,
            video_metadata_upserted = :video_metadata_upserted,
            duplicates_skipped = :duplicates_skipped,
            warnings = :warnings,
            warning_summary = CAST(:warning_summary AS JSONB),
            errors = :errors,
            error_summary = CAST(:error_summary AS JSONB),
            status_message = :status_message
        WHERE run_id = :run_id
        """)

        duration = self.calculate_duration_seconds(self.started_at, self.finished_at)

        def operation():
            _ensure_runs_table()
            with ENGINE.begin() as conn:
                conn.execute(sql, {
                    "run_id": self.run_id,
                    "finished_at": self.finished_at,
                    "duration_seconds": duration,
                    "status": self.status,
                    "items_loaded": self.items_loaded,
                    "items_processed": self.items_processed,
                    "rows_inserted": self.rows_inserted,
                    "rows_collected": self.rows_collected,
                    "video_metadata_upserted": self.video_metadata_upserted,
                    "duplicates_skipped": self.duplicates_skipped,
                    "warnings": self.warning_count,
                    "warning_summary": self.warning_summary_json(),
                    "errors": self.error_count,
                    "error_summary": self.error_summary_json(),
                    "status_message": self.status_message,
                })

        self._safe_db_operation("UPDATE RUN", operation)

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
    # FINISH SUCCESS / PARTIAL / FAILED
    # ==========================================================

    def _finish(self, status, message):

        self.finished_at = self.utc_now()
        self.status = status
        self.status_message = message

        duration = self.calculate_duration_seconds(self.started_at, self.finished_at)

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("PIPELINE FINISHED")
        self.logger.info("Status              : %s", status)
        self.logger.info("Duration (seconds)  : %s", duration)
        self.logger.info("Items Loaded        : %s", self.items_loaded)
        self.logger.info("Items Processed     : %s", self.items_processed)
        self.logger.info("Rows Collected      : %s", self.rows_collected)
        self.logger.info("Rows Inserted       : %s", self.rows_inserted)
        self.logger.info("Duplicates Skipped  : %s", self.duplicates_skipped)
        self.logger.info("Warnings            : %s", self.warning_count)
        self.logger.info("Errors              : %s", self.error_count)
        if status != "SUCCESS":
            self.logger.info("Reason              : %s", message)
        self.logger.info("=" * 70)

        self._update_run()
        self._cleanup_logger()

    def finish_success(self, message="Run completed successfully."):
        self._finish("SUCCESS", message)

    def finish_partial_success(self, message="Run completed with some warnings."):
        self._finish("PARTIAL_SUCCESS", message)

    def finish_failed(self, message="Unexpected system error."):
        self._finish("FAILED", message)
