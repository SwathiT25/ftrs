"""
utils/TruthSocialPipelineLogger.py
====================================
Structured run-logger for the Truth Social collector, mirroring
reddit/utils/RedditPipelineLogger.py (which itself mirrors
YOUTUBE1/utils/PipelineRunLogger.py) so the backend's shared
utils/log_parser.py (TIMESTAMP | LEVEL | message format) and the
truthsocial_pipeline_run table work exactly like the Reddit/YouTube/
Mastodon dashboards.

Writes:
  - File log  -> logs/<YYYY>/<MM>/<pipeline_name>.log
  - DB rows   -> truthsocial_pipeline_run  (one row per run, inserted at
                 start, updated at finish) -- see
                 sql/truthsocial_tables_mastodon_style.sql for the real DDL.

>>> FIXED: this previously targeted a table named
"truth_social_pipeline_runs", which was never created anywhere (only
truthsocial_pipeline_run -- no underscore between "truth" and "social",
singular "run" -- exists, alongside truthsocial_posts). Every INSERT/UPDATE
was silently failing (caught by _safe_db_operation, printed as "TRUTH
SOCIAL LOGGER DB ERROR ... UndefinedTable") on every single run, so the
truthsocial_pipeline_run table sat empty despite this logger running every
time. Now points at the real table and its real (differently-named,
differently-shaped) columns -- see the column-mapping notes in
_insert_run()/_update_run() below -- instead of a table that was never
created.

Uses the SAME DB_* env var names as RedditPipelineLogger.py / backend
services (DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD) but points at
the shared "Social-Media" Postgres server (shaktidb_social) rather than
the Reddit project's db, since that's the instance this pipeline was
given to write into. See .env.example for the values.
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


BASE_DIR = Path(__file__).resolve().parent.parent          # project root (where collector.py lives)
load_dotenv(BASE_DIR / ".env")

DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("DB_PORT")
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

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


@central_bridge("truthsocial")
class TruthSocialPipelineLogger:

    def __init__(self, pipeline_name: str = "truth_social", item_type: str = "POST"):
        self.pipeline_name = pipeline_name.strip().lower()
        self.item_type = item_type.strip().upper()

        self.run_id = str(uuid.uuid4())

        self.started_at = None
        self.finished_at = None

        self.status = "RUNNING"
        self.status_message = ""

        self.items_loaded = 0
        self.items_processed = 0
        self.rows_collected = 0
        self.rows_inserted = 0
        self.duplicates_skipped = 0

        self.warning_count = 0
        self.error_count = 0

        self.warning_summary = {}
        self.error_summary = {}

        self.logger = self._create_logger()

    # ── logger ──────────────────────────────────────────────
    def _create_logger(self):
        logger_name = self.pipeline_name
        logger = logging.getLogger(logger_name)
        logger.setLevel(logging.INFO)
        logger.propagate = False

        if logger.handlers:
            return logger

        today = datetime.now()
        log_dir = BASE_DIR / "logs" / today.strftime("%Y") / today.strftime("%m")
        log_dir.mkdir(parents=True, exist_ok=True)

        log_file = log_dir / f"{self.pipeline_name}.log"

        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s"
        )

        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

        return logger

    # ── helpers ─────────────────────────────────────────────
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

    @staticmethod
    def map_exception(exception):
        """Same idea as RedditPipelineLogger.map_exception, plus the
        Cloudflare-challenge case that dominates this pipeline's failures
        (see the code review's §1.2/§4 -- 534 search_error events in one
        run, virtually all Cloudflare challenges)."""
        name = type(exception).__name__
        msg = str(exception).lower()

        if "cloudflare" in msg:
            return "Cloudflare challenge / likely IP or account block"
        if name == "OperationalError":
            return "Database connection failed"
        if name == "ConnectionError":
            return "Network connection failure"
        if "Timeout" in name:
            return "Request timeout"
        if name == "JSONDecodeError":
            return "Invalid JSON response"
        if name == "SSLError":
            return "SSL handshake failure"
        if "429" in msg:
            return "Truth Social rate limit"
        if "403" in msg:
            return "Truth Social access denied"
        if "404" in msg:
            return "Resource not found"
        return name

    def warning_summary_json(self):
        return json.dumps(self.warning_summary, ensure_ascii=False)

    def error_summary_json(self):
        return json.dumps(self.error_summary, ensure_ascii=False)

    # ── run lifecycle ───────────────────────────────────────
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

    # ── counters ────────────────────────────────────────────
    def set_items_loaded(self, count):
        self.items_loaded = count
        self.info(f"Items loaded : {count}")

    def set_items_processed(self, count):
        self.items_processed = count
        self.info(f"Items processed : {count}")

    def increment_rows_inserted(self, count=1):
        self.rows_inserted += count

    def increment_rows_collected(self, count=1):
        self.rows_collected += count

    def increment_duplicates(self, count=1):
        self.duplicates_skipped += count

    def log_topic(self, topic):
        self.info(f'Processing topic : "{topic}"')

    # ── db ──────────────────────────────────────────────────
    def _safe_db_operation(self, operation_name, operation):
        try:
            operation()
        except Exception as e:
            print("\n========== TRUTH SOCIAL LOGGER DB ERROR ==========")
            print(operation_name)
            print(type(e).__name__)
            print(str(e))
            print("====================================================\n")
            self.logger.error("=" * 70)

    @staticmethod
    def _db_status(status: str) -> str:
        """truthsocial_pipeline_run.status has a CHECK constraint requiring
        lowercase values ('running', 'success', 'partial_success', 'failed',
        'skipped') -- this class's own self.status is uppercase
        ('RUNNING'/'SUCCESS'/...), same convention RedditPipelineLogger
        uses. A plain .lower() is exactly the mapping needed."""
        return status.lower()

    def _insert_run(self):
        sql = text("""
        INSERT INTO truthsocial_pipeline_run
        (run_id, pipeline_name, item_type, started_at, status)
        VALUES
        (:run_id, :pipeline_name, :item_type, :started_at, :status)
        """)

        def operation():
            with ENGINE.begin() as conn:
                conn.execute(sql, {
                    "run_id": self.run_id,
                    "pipeline_name": self.pipeline_name,
                    "item_type": self.item_type,
                    "started_at": self.started_at,
                    "status": self._db_status(self.status),
                })

        self._safe_db_operation("INSERT RUN", operation)

    def _update_run(self):
        """
        Column mapping onto the real truthsocial_pipeline_run DDL (which
        was modeled on mastodon_pipeline_run's shape, not on this logger's
        own in-memory counters -- see the module docstring):
          items_loaded       -> items_enabled_total AND items_in_batch
                                 (collector.py has no batch rotation --
                                 every topic in config/keywords.json is
                                 attempted every run -- so "enabled" and
                                 "this run's batch" are the same number)
          items_processed    -> items_processed (unchanged, same name)
          rows_collected     -> posts_new ("this run's total", same meaning)
          rows_inserted / duplicates_skipped -> no dedicated column exists;
                                 folded into status_message below instead
                                 of silently dropped, so this detail is
                                 still visible on the row.
          posts_stored_total -> a fresh COUNT(*) against truthsocial_posts,
                                 same "cumulative snapshot at end of run"
                                 semantics as mastodon's equivalent column.
                                 Best-effort: if the count query itself
                                 fails, the rest of the UPDATE still runs
                                 with posts_stored_total left NULL.
        """
        sql = text("""
        UPDATE truthsocial_pipeline_run
        SET
            finished_at = :finished_at,
            duration_seconds = :duration_seconds,
            status = :status,
            items_enabled_total = :items_loaded,
            items_in_batch = :items_loaded,
            items_processed = :items_processed,
            posts_new = :rows_collected,
            posts_stored_total = :posts_stored_total,
            warnings = :warnings,
            warning_summary = CAST(:warning_summary AS JSONB),
            errors = :errors,
            error_summary = CAST(:error_summary AS JSONB),
            status_message = :status_message
        WHERE run_id = :run_id
        """)

        duration = self.calculate_duration_seconds(self.started_at, self.finished_at)

        detailed_status_message = (
            f"{self.status_message} [rows_collected={self.rows_collected}, "
            f"rows_inserted={self.rows_inserted}, "
            f"duplicates_skipped={self.duplicates_skipped}]"
        ).strip()

        def operation():
            with ENGINE.begin() as conn:
                posts_stored_total = None
                try:
                    posts_stored_total = conn.execute(
                        text("SELECT COUNT(*) FROM truthsocial_posts")
                    ).scalar()
                except Exception:
                    pass  # best-effort snapshot only -- never blocks the UPDATE below

                conn.execute(sql, {
                    "run_id": self.run_id,
                    "finished_at": self.finished_at,
                    "duration_seconds": duration,
                    "status": self._db_status(self.status),
                    "items_loaded": self.items_loaded,
                    "items_processed": self.items_processed,
                    "rows_collected": self.rows_collected,
                    "posts_stored_total": posts_stored_total,
                    "warnings": self.warning_count,
                    "warning_summary": self.warning_summary_json(),
                    "errors": self.error_count,
                    "error_summary": self.error_summary_json(),
                    "status_message": detailed_status_message,
                })

        self._safe_db_operation("UPDATE RUN", operation)

    def _cleanup_logger(self):
        for handler in self.logger.handlers[:]:
            try:
                handler.flush()
                handler.close()
            except Exception:
                pass
        self.logger.handlers.clear()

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
        if message:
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
