"""
BaiduImagePipelineRunLogger
===========================
One row per scraper run in `baidu_image_pipeline_run` (see sql/baidu_image_tables.sql).
Lifecycle: start() INSERTs a 'running' row -> exactly one finish_*() UPDATEs it by run_id.
Timestamps are naive UTC. All DB writes are best-effort (failure is printed, never raised).
"""
import json
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from src.db import ENGINE

DEFAULT_PIPELINE_NAME = "baidu_image_acjson_scraper"
DEFAULT_ITEM_TYPE = "KEYWORD"
VALID_ITEM_TYPES = {"KEYWORD"}


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class BaiduImagePipelineRunLogger:
    def __init__(self, pipeline_name=DEFAULT_PIPELINE_NAME, item_type=DEFAULT_ITEM_TYPE,
                 run_id=None):
        item_type = item_type.strip().upper()
        if item_type not in VALID_ITEM_TYPES:
            raise ValueError(f"item_type must be one of {sorted(VALID_ITEM_TYPES)}")
        self.pipeline_name, self.item_type = pipeline_name, item_type
        self.run_id = str(run_id) if run_id else str(uuid.uuid4())
        self.started_at = self.finished_at = None
        self.status, self.status_message = "running", ""
        self.items_loaded = self.items_processed = 0
        self.api_requests_made = self.pages_fetched = 0
        self.images_collected = self.images_inserted = 0
        self.duplicates_skipped = self.images_downloaded = 0
        self.translation_failures = self.blocked_hits = 0
        self.api_limit_hit = self.lock_conflict = self.lock_stale_cleared = False
        self.config_valid = True
        self.output_file = None
        self.warning_count, self.warning_summary = 0, {}
        self.error_count, self.error_summary = 0, {}

    # ---- lifecycle ----
    def start(self):
        self.started_at = _now()
        self._db("INSERT RUN", self._insert)

    # ---- counters ----
    def set_items_loaded(self, n): self.items_loaded = n
    def increment_items_processed(self, n=1): self.items_processed += n
    def increment_api_requests(self, n=1): self.api_requests_made += n
    def increment_pages_fetched(self, n=1): self.pages_fetched += n
    def increment_images_collected(self, n): self.images_collected += n
    def increment_images_inserted(self, n): self.images_inserted += n
    def increment_duplicates_skipped(self, n): self.duplicates_skipped += n
    def increment_images_downloaded(self, n=1): self.images_downloaded += n
    def increment_translation_failures(self, n=1): self.translation_failures += n
    def increment_blocked_hits(self, n=1): self.blocked_hits += n
    def set_api_limit_hit(self): self.api_limit_hit = True
    def set_lock_conflict(self): self.lock_conflict = True
    def set_lock_stale_cleared(self): self.lock_stale_cleared = True
    def set_config_invalid(self): self.config_valid = False
    def set_output_file(self, path): self.output_file = str(path)
    def set_counter(self, name, value): setattr(self, name, value)
    def set_warnings(self, count, summary): self.warning_count, self.warning_summary = count, dict(summary or {})
    def set_errors(self, count, summary): self.error_count, self.error_summary = count, dict(summary or {})

    # ---- warnings / errors ----
    def warning(self, message):
        self.warning_count += 1
        self.warning_summary[message] = self.warning_summary.get(message, 0) + 1

    def log_run_error(self, message):
        self.error_count += 1
        self.error_summary[message] = self.error_summary.get(message, 0) + 1

    def log_error(self, exception, friendly_message=None):
        msg = friendly_message or self.map_exception(exception)
        self.log_run_error(msg)
        return msg

    @staticmethod
    def map_exception(exc):
        name, msg = type(exc).__name__, str(exc).lower()
        if name in ("ConnectionError", "Timeout", "RequestException"):
            return "Network error"
        if name == "OperationalError":
            return "Database connection failed"
        if name == "JSONDecodeError":
            return "Config file is not valid JSON"
        if name == "FileNotFoundError":
            return "Config file not found"
        if name == "BlockedError" or "captcha" in msg or "429" in msg:
            return "Baidu blocked / rate limited the request"
        return name

    # ---- finish ----
    def finish_success(self, message="Run completed successfully."): self._finish("success", message)
    def finish_partial_success(self, message="Run completed with recorded errors."): self._finish("partial_success", message)
    def finish_skipped(self, message="Run skipped."): self._finish("skipped", message)
    def finish_failed(self, message="Unexpected error terminated the run."): self._finish("failed", message)

    def save_final(self, status, message, started_at, finished_at):
        """Write the finished row in one step (upsert by run_id). Returns True if it was saved.

        Used by push_to_db.py: the scrape ran earlier on the VPN with no DB, so the row is
        created here, with the scrape's own start/finish times.
        """
        self.started_at, self.finished_at = started_at, finished_at
        self.status, self.status_message = status, message
        return self._db("UPSERT RUN", self._upsert)

    def _finish(self, status, message):
        self.finished_at = _now()
        self.status, self.status_message = status, message
        self._db("UPDATE RUN", self._update)

    # ---- db (3 attempts with backoff, never raises) ----
    @staticmethod
    def _db(name, op):
        for attempt in range(1, 4):
            try:
                op()
                return True
            except Exception as e:
                if attempt == 3:
                    print(f"[BaiduImagePipelineRunLogger] {name} failed "
                          f"({type(e).__name__}: {str(e).splitlines()[0][:150]}) - continuing.")
                else:
                    time.sleep(5 * attempt)
        return False

    def _insert(self):
        sql = text("""INSERT INTO baidu_image_pipeline_run
            (run_id, pipeline_name, started_at, status, item_type)
            VALUES (:run_id, :pipeline_name, :started_at, :status, :item_type)""")
        with ENGINE.begin() as c:
            c.execute(sql, {"run_id": self.run_id, "pipeline_name": self.pipeline_name,
                            "started_at": self.started_at, "status": self.status,
                            "item_type": self.item_type})

    def _params(self):
        dur = int((self.finished_at - self.started_at).total_seconds()) \
            if self.started_at and self.finished_at else None
        return {
            "run_id": self.run_id, "pipeline_name": self.pipeline_name,
            "item_type": self.item_type, "started_at": self.started_at,
            "finished_at": self.finished_at, "duration_seconds": dur,
            "status": self.status, "items_loaded": self.items_loaded,
            "items_processed": self.items_processed, "api_requests_made": self.api_requests_made,
            "pages_fetched": self.pages_fetched, "images_collected": self.images_collected,
            "images_inserted": self.images_inserted, "duplicates_skipped": self.duplicates_skipped,
            "images_downloaded": self.images_downloaded,
            "translation_failures": self.translation_failures, "api_limit_hit": self.api_limit_hit,
            "blocked_hits": self.blocked_hits, "lock_conflict": self.lock_conflict,
            "lock_stale_cleared": self.lock_stale_cleared, "config_valid": self.config_valid,
            "output_file": self.output_file, "warnings": self.warning_count,
            "warning_summary": json.dumps(self.warning_summary, ensure_ascii=False),
            "errors": self.error_count,
            "error_summary": json.dumps(self.error_summary, ensure_ascii=False),
            "status_message": self.status_message,
        }

    def _update(self):
        sql = text("""UPDATE baidu_image_pipeline_run SET
            finished_at=:finished_at, duration_seconds=:duration_seconds, status=:status,
            items_loaded=:items_loaded, items_processed=:items_processed,
            api_requests_made=:api_requests_made, pages_fetched=:pages_fetched,
            images_collected=:images_collected, images_inserted=:images_inserted,
            duplicates_skipped=:duplicates_skipped, images_downloaded=:images_downloaded,
            translation_failures=:translation_failures, api_limit_hit=:api_limit_hit,
            blocked_hits=:blocked_hits, lock_conflict=:lock_conflict,
            lock_stale_cleared=:lock_stale_cleared, config_valid=:config_valid,
            output_file=:output_file, warnings=:warnings,
            warning_summary=CAST(:warning_summary AS JSONB), errors=:errors,
            error_summary=CAST(:error_summary AS JSONB), status_message=:status_message
            WHERE run_id=:run_id""")
        with ENGINE.begin() as c:
            c.execute(sql, self._params())

    def _upsert(self):
        sql = text("""INSERT INTO baidu_image_pipeline_run
            (run_id, pipeline_name, item_type, started_at, finished_at, duration_seconds, status,
             items_loaded, items_processed, api_requests_made, pages_fetched, images_collected,
             images_inserted, duplicates_skipped, images_downloaded, translation_failures,
             api_limit_hit, blocked_hits, lock_conflict, lock_stale_cleared, config_valid,
             output_file, warnings, warning_summary, errors, error_summary, status_message)
            VALUES
            (:run_id, :pipeline_name, :item_type, :started_at, :finished_at, :duration_seconds, :status,
             :items_loaded, :items_processed, :api_requests_made, :pages_fetched, :images_collected,
             :images_inserted, :duplicates_skipped, :images_downloaded, :translation_failures,
             :api_limit_hit, :blocked_hits, :lock_conflict, :lock_stale_cleared, :config_valid,
             :output_file, :warnings, CAST(:warning_summary AS JSONB), :errors,
             CAST(:error_summary AS JSONB), :status_message)
            ON CONFLICT (run_id) DO UPDATE SET
             finished_at=EXCLUDED.finished_at, duration_seconds=EXCLUDED.duration_seconds,
             status=EXCLUDED.status, items_loaded=EXCLUDED.items_loaded,
             items_processed=EXCLUDED.items_processed, api_requests_made=EXCLUDED.api_requests_made,
             pages_fetched=EXCLUDED.pages_fetched, images_collected=EXCLUDED.images_collected,
             images_inserted=baidu_image_pipeline_run.images_inserted + EXCLUDED.images_inserted,
             duplicates_skipped=EXCLUDED.duplicates_skipped,
             images_downloaded=EXCLUDED.images_downloaded,
             translation_failures=EXCLUDED.translation_failures, api_limit_hit=EXCLUDED.api_limit_hit,
             blocked_hits=EXCLUDED.blocked_hits, output_file=EXCLUDED.output_file,
             warnings=EXCLUDED.warnings, warning_summary=EXCLUDED.warning_summary,
             errors=EXCLUDED.errors, error_summary=EXCLUDED.error_summary,
             status_message=EXCLUDED.status_message""")
        with ENGINE.begin() as c:
            c.execute(sql, self._params())
