"""
BaiduVideoPipelineRunLogger
===========================
Persists one row per Baidu Video scraper run into Postgres table
`baidu_video_pipeline_run` (schema: sql/baidu_video_tables.sql).

Lifecycle: start() inserts a 'running' row keyed by run_id; exactly one of
finish_success() / finish_partial_success() / finish_failed() writes the
final counts and status.

Review 6 changes
----------------
* The final write is an UPSERT (INSERT .. ON CONFLICT (run_id) DO UPDATE),
  so a run that fails *before* start() -- bad config, bad keywords -- still
  leaves a row instead of UPDATE-ing a row that never existed.
* DB problems in this class go to the audit log (logger
  "BaiduVideoScraper.runlog"), not just print().  They are still swallowed
  so a logging hiccup never fails the scrape.
* run_id is the ONE id for the run: the audit log, the keyword manifest and
  this table all use it, so they can be joined directly.
* Timestamps are naive UTC.

Column mapping back to src/baidu_video_data.py
  items_loaded / items_processed -> keywords in this run / keywords finished
  rows_collected                 -> videos found by Haokan / Baidu search (before filtering)
  rows_inserted                  -> new videos stored
  duplicates_skipped             -> videos already in the DB
  rows_filtered                  -> dropped: no URL, older than the recency window, or no readable publish time
  api_limit_hit                  -> a worker was stopped by Baidu captchas / verification
"""

import json
import logging
import uuid

from sqlalchemy import text

from utils.common import utcnow
from utils.db import get_engine

log = logging.getLogger("BaiduVideoScraper.runlog")

# --- central pipeline logging bridge (fail-open) ---
import pathlib as _pl
import sys as _sys
_sys.path.append(str(_pl.Path(__file__).resolve().parents[2]))   # social_media/ -> central_logging
try:
    from central_logging.legacy_bridge import central_bridge
except Exception:  # never let central logging stop a scraper
    def central_bridge(*_a, **_k):
        return lambda _cls: _cls
# ---------------------------------------------------

PIPELINE_NAME = "baidu_video_keyword_scraper"
ITEM_TYPE = "KEYWORD"
VALID_STATUSES = {"running", "success", "partial_success", "failed"}


@central_bridge("baidu-video")
class BaiduVideoPipelineRunLogger:
    def __init__(self, run_id=None):
        self.pipeline_name = PIPELINE_NAME
        self.item_type = ITEM_TYPE

        self.run_id = run_id or str(uuid.uuid4())

        self.started_at = None
        self.finished_at = None

        self.status = "running"
        self.status_message = ""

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

        self.db_ok = True  # False once any run-log DB write has failed

    # ---- lifecycle -------------------------------------------------------

    def start(self):
        self.started_at = utcnow()
        self._insert_run()

    # ---- counters --------------------------------------------------------

    def set_items_loaded(self, count):
        self.items_loaded = count

    def increment_items_processed(self, count=1):
        self.items_processed += count

    def increment_rows_collected(self, count):
        self.rows_collected += count

    def increment_rows_inserted(self, count=1):
        self.rows_inserted += count

    def increment_duplicates(self, count=1):
        self.duplicates_skipped += count

    def increment_rows_filtered(self, count=1):
        self.rows_filtered += count

    def set_api_limit_hit(self):
        self.api_limit_hit = True

    # ---- warnings / errors ----------------------------------------------

    def warning(self, message, count=1):
        self.warning_count += count
        self.warning_summary[message] = self.warning_summary.get(message, 0) + count

    def log_run_error(self, message, count=1):
        self.error_count += count
        self.error_summary[message] = self.error_summary.get(message, 0) + count

    def log_error(self, exception, friendly_message=None, count=1):
        if friendly_message is None:
            friendly_message = self.map_exception(exception)
        self.error_count += count
        self.error_summary[friendly_message] = self.error_summary.get(friendly_message, 0) + count
        return friendly_message

    @staticmethod
    def map_exception(exception):
        exception_name = type(exception).__name__
        text_message = str(exception).lower()

        if exception_name == "OperationalError":
            return "Database connection failed"
        if exception_name in ("TimeoutError",) or "timeout" in exception_name.lower():
            return "Request timeout"
        if "402" in text_message:
            return "Request blocked (HTTP 402)"
        if "429" in text_message:
            return "Rate limited by Baidu (HTTP 429)"
        return exception_name

    # ---- finish ----------------------------------------------------------

    def finish_success(self, message="Run completed successfully."):
        self._finish("success", message)

    def finish_partial_success(self, message="Run completed with recorded errors."):
        if getattr(self, "api_limit_hit", False) and "limit" not in message.lower() and "rate" not in message.lower():
            message = f"Rate/Daily limit hit: {message}"
        self._finish("partial_success", message)

    def finish_failed(self, message="Unexpected error terminated the run."):
        self._finish("failed", message)

    def _finish(self, status, message):
        if status not in VALID_STATUSES:
            raise ValueError(f"bad status {status!r}")
        if self.started_at is None:      # failed before start()
            self.started_at = utcnow()
        self.finished_at = utcnow()
        self.status = status
        self.status_message = (message or "")[:2000]
        self._upsert_final_row()

    # ---- DB (best-effort, but never silent) ------------------------------

    def _safe_db_operation(self, operation_name, operation):
        try:
            operation()
        except Exception as e:
            self.db_ok = False
            log.error("[RUNLOG] %s failed (%s: %s) -- continuing without it.",
                      operation_name, type(e).__name__, str(e).splitlines()[0] if str(e) else "")

    def _insert_run(self):
        sql = text("""
        INSERT INTO baidu_video_pipeline_run
            (run_id, pipeline_name, started_at, status, item_type)
        VALUES (:run_id, :pipeline_name, :started_at, :status, :item_type)
        ON CONFLICT (run_id) DO NOTHING
        """)

        def operation():
            with get_engine().begin() as conn:
                conn.execute(sql, {
                    "run_id": self.run_id, "pipeline_name": self.pipeline_name,
                    "started_at": self.started_at, "status": self.status,
                    "item_type": self.item_type,
                })

        self._safe_db_operation("INSERT RUN", operation)

    def _upsert_final_row(self):
        duration_seconds = int((self.finished_at - self.started_at).total_seconds())

        sql = text("""
        INSERT INTO baidu_video_pipeline_run (
            run_id, pipeline_name, started_at, finished_at, duration_seconds, status,
            item_type, items_loaded, items_processed, rows_collected, rows_inserted,
            duplicates_skipped, rows_filtered, api_limit_hit, warnings, warning_summary,
            errors, error_summary, status_message
        ) VALUES (
            :run_id, :pipeline_name, :started_at, :finished_at, :duration_seconds, :status,
            :item_type, :items_loaded, :items_processed, :rows_collected, :rows_inserted,
            :duplicates_skipped, :rows_filtered, :api_limit_hit, :warnings,
            CAST(:warning_summary AS JSONB), :errors, CAST(:error_summary AS JSONB),
            :status_message
        )
        ON CONFLICT (run_id) DO UPDATE SET
            finished_at        = EXCLUDED.finished_at,
            duration_seconds   = EXCLUDED.duration_seconds,
            status             = EXCLUDED.status,
            items_loaded       = EXCLUDED.items_loaded,
            items_processed    = EXCLUDED.items_processed,
            rows_collected     = EXCLUDED.rows_collected,
            rows_inserted      = EXCLUDED.rows_inserted,
            duplicates_skipped = EXCLUDED.duplicates_skipped,
            rows_filtered      = EXCLUDED.rows_filtered,
            api_limit_hit      = EXCLUDED.api_limit_hit,
            warnings           = EXCLUDED.warnings,
            warning_summary    = EXCLUDED.warning_summary,
            errors             = EXCLUDED.errors,
            error_summary      = EXCLUDED.error_summary,
            status_message     = EXCLUDED.status_message
        """)

        def operation():
            with get_engine().begin() as conn:
                conn.execute(sql, {
                    "run_id": self.run_id, "pipeline_name": self.pipeline_name,
                    "started_at": self.started_at, "finished_at": self.finished_at,
                    "duration_seconds": duration_seconds, "status": self.status,
                    "item_type": self.item_type,
                    "items_loaded": self.items_loaded, "items_processed": self.items_processed,
                    "rows_collected": self.rows_collected, "rows_inserted": self.rows_inserted,
                    "duplicates_skipped": self.duplicates_skipped, "rows_filtered": self.rows_filtered,
                    "api_limit_hit": self.api_limit_hit,
                    "warnings": self.warning_count,
                    "warning_summary": json.dumps(self.warning_summary, ensure_ascii=False),
                    "errors": self.error_count,
                    "error_summary": json.dumps(self.error_summary, ensure_ascii=False),
                    "status_message": self.status_message,
                })

        self._safe_db_operation("FINISH RUN", operation)
