"""Run logger for the Rocket.Chat scraper.

Writes one row per run into the shared `scraper_runs` table. The
`rocketchat_pipeline_run` view (see rocketchat_fix.sql) reads it back.

Fixes vs the old version:
  - set_items_loaded no longer overwrites items_processed with the wrong value
  - error_summary keeps the last 20 errors, not just the latest
  - runs left in RUNNING by a crashed process are closed as FAILED at start()
"""
import json
import sys as _sys
import pathlib as _pl
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from .db_env import PACKAGE_ROOT, build_engine

# --- central pipeline logging bridge (fail-open) ---
_sys.path.append(str(_pl.Path(__file__).resolve().parents[2]))
try:
    from central_logging.legacy_bridge import central_bridge
except Exception:
    def central_bridge(*_a, **_k):
        return lambda _cls: _cls
# ----------------------------------------------------

TAG = "[RocketChatPipelineRunLogger]"
MAX_ERRORS_KEPT = 20


@central_bridge("rocket-chat", owns_run_row=True)
class RocketChatPipelineRunLogger:

    PLATFORM = "rocket-chat"
    PIPELINE_NAME = "rocketchat_channel_scraper"
    TARGET_TYPE = "CHANNEL"

    def __init__(self):
        self.run_id = uuid.uuid4()
        self.started_at = datetime.now(timezone.utc)
        self.engine = build_engine(PACKAGE_ROOT)

        self.targets_loaded = 0
        self.targets_processed = 0
        self.items_processed = 0   # messages fetched from the API
        self.items_saved = 0       # rows inserted
        self.duplicates = 0        # skipped as already stored
        self.errors = 0

        self.api_limit_hit = False
        self._started = False
        self._error_list = []
        self._error_payload = {}

    # ---------------- start ----------------

    def start(self):
        insert_sql = text(
            """
            INSERT INTO scraper_runs
            (run_id, platform, scraper_name, target_type, started_at, status,
             targets_loaded, targets_processed, items_processed, items_saved,
             duplicates, errors, error_summary, status_message)
            VALUES
            (:run_id, :platform, :scraper_name, :target_type, :started_at, 'RUNNING',
             0, 0, 0, 0, 0, 0, CAST('{}' AS jsonb), 'Scraper started.')
            ON CONFLICT (run_id) DO NOTHING
            """
        )
        stale_sql = text(
            """
            UPDATE scraper_runs
            SET status = 'FAILED', finished_at = NOW(),
                status_message = 'Marked failed: run never finished (process died or hung).'
            WHERE platform = :platform AND status = 'RUNNING'
              AND started_at < NOW() - INTERVAL '6 hours'
              AND run_id <> :run_id
            """
        )

        try:
            with self.engine.begin() as conn:
                conn.execute(stale_sql, {"platform": self.PLATFORM, "run_id": self.run_id})

                exists = conn.execute(
                    text("SELECT 1 FROM scraper_runs WHERE run_id = :run_id"),
                    {"run_id": self.run_id},
                ).first()

                if not exists:
                    conn.execute(
                        insert_sql,
                        {
                            "run_id": self.run_id,
                            "platform": self.PLATFORM,
                            "scraper_name": self.PIPELINE_NAME,
                            "target_type": self.TARGET_TYPE,
                            "started_at": self.started_at,
                        },
                    )

            self._started = True
            print(f"{TAG} Started run: {self.run_id}")

        except Exception as exc:
            if "UniqueViolation" in repr(exc) or "scraper_runs_pkey" in str(exc):
                self._started = True
                return
            print(f"{TAG} INSERT scraper_runs failed ({type(exc).__name__}: {exc}) -- continuing without it.")

    # ---------------- counters ----------------

    @staticmethod
    def _as_int(value) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    def set_targets_loaded(self, count):
        self.targets_loaded = self._as_int(count)
        self._update_running()

    def set_targets_processed(self, count):
        self.targets_processed = self._as_int(count)
        self._update_running()

    def set_items_processed(self, count):
        self.items_processed = self._as_int(count)
        self._update_running()

    # old name kept: "loaded" = fetched = items_processed (the view maps it to items_loaded)
    set_items_loaded = set_items_processed

    def set_items_saved(self, count):
        self.items_saved = self._as_int(count)
        self._update_running()

    def set_duplicates(self, count):
        self.duplicates = self._as_int(count)
        self._update_running()

    def set_errors(self, count):
        self.errors = self._as_int(count)
        self._update_running()

    # ---------------- errors ----------------

    def map_exception(self, exception):
        if exception is None:
            return {}
        result = {"exception_type": type(exception).__name__, "message": str(exception)}
        for attr in ("status_code", "type", "message"):
            try:
                value = getattr(exception, attr, None)
                if value is not None:
                    result[attr] = str(value)
            except Exception:
                pass
        return result

    def _record_error(self, message, error_details, run_error=False):
        self.errors += 1

        if error_details is None:
            error_details = self.map_exception(message) if isinstance(message, Exception) else {}

        payload = dict(error_details) if isinstance(error_details, dict) else {"details": str(error_details)}
        payload["message"] = str(message)
        if run_error:
            payload["run_error"] = True

        self._save_error(payload, status_message=str(message))
        print(f"{TAG} {'RUN ' if run_error else ''}ERROR: {message}")

    def log_error(self, message, error_details=None, *args, **kwargs):
        self._record_error(message, error_details, run_error=False)

    def log_run_error(self, message, error_details=None, *args, **kwargs):
        self._record_error(message, error_details, run_error=True)

    def _save_error(self, payload, status_message=None):
        payload = dict(payload)
        payload.setdefault("at", datetime.now(timezone.utc).isoformat())
        self._error_list = (self._error_list + [payload])[-MAX_ERRORS_KEPT:]
        self._error_payload = {
            "count": self.errors,
            "last": payload,
            "errors": self._error_list,
        }

        sql = text(
            """
            UPDATE scraper_runs
            SET errors = :errors,
                error_summary = CAST(:error_summary AS jsonb),
                status_message = :status_message
            WHERE run_id = :run_id
            """
        )
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,
                        "errors": self.errors,
                        "error_summary": json.dumps(self._error_payload, default=str),
                        "status_message": status_message,
                    },
                )
        except Exception as exc:
            print(f"{TAG} error update failed: {exc}")

    def record_rate_limit_error(self, message):
        self.api_limit_hit = True
        self.errors += 1
        self._save_error({"rate_limit": True, "message": str(message)}, status_message=str(message))

    record_apify_limit_error = record_rate_limit_error

    # ---------------- progress ----------------

    def _update_running(self):
        if not self._started:
            return

        sql = text(
            """
            UPDATE scraper_runs
            SET targets_loaded = :targets_loaded,
                targets_processed = :targets_processed,
                items_processed = :items_processed,
                items_saved = :items_saved,
                duplicates = :duplicates,
                errors = :errors
            WHERE run_id = :run_id
            """
        )
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,
                        "targets_loaded": self.targets_loaded,
                        "targets_processed": self.targets_processed,
                        "items_processed": self.items_processed,
                        "items_saved": self.items_saved,
                        "duplicates": self.duplicates,
                        "errors": self.errors,
                    },
                )
        except Exception as exc:
            print(f"{TAG} running update failed: {exc}")

    # ---------------- finish ----------------

    def finish_success(self, items_processed=None, items_saved=None, duplicates=None, errors=None,
                       status_message="Scraper completed successfully.", *args, **kwargs):
        self._finish("SUCCESS", items_processed, items_saved, duplicates, errors, status_message)

    def finish_partial_success(self, items_processed=None, items_saved=None, duplicates=None, errors=None,
                               status_message="Scraper completed with partial failures.", *args, **kwargs):
        lowered = status_message.lower()
        if self.api_limit_hit and "limit" not in lowered and "rate" not in lowered:
            status_message = f"Rate limit hit: {status_message}"
        self._finish("PARTIAL", items_processed, items_saved, duplicates, errors, status_message)

    def finish_failed(self, error_details=None, status_message="Scraper failed.", *args, **kwargs):
        if isinstance(error_details, dict):
            self.errors = max(self.errors, 1)
            if error_details.get("message"):
                status_message = str(error_details["message"])
            self._save_error(error_details, status_message=status_message)

        elif isinstance(error_details, Exception):
            self.errors = max(self.errors, 1)
            status_message = str(error_details)
            self._save_error(self.map_exception(error_details), status_message=status_message)

        elif isinstance(error_details, (int, float)):
            self.errors = max(int(error_details), 1)

        elif error_details is not None:
            self.errors = max(self.errors, 1)
            status_message = str(error_details)
            self._save_error({"message": status_message}, status_message=status_message)

        else:
            self.errors = max(self.errors, 1)

        self._finish("FAILED", self.items_processed, self.items_saved, self.duplicates,
                     self.errors, status_message)

    def _finish(self, status, items_processed=None, items_saved=None, duplicates=None,
                errors=None, status_message=None):
        for attr, value in (("items_processed", items_processed),
                            ("items_saved", items_saved),
                            ("duplicates", duplicates)):
            if value is not None:
                try:
                    setattr(self, attr, int(value))
                except (TypeError, ValueError):
                    pass

        if errors is not None:
            if isinstance(errors, (dict, Exception)):
                self.errors = max(self.errors, 1)
            else:
                try:
                    self.errors = int(errors)
                except (TypeError, ValueError):
                    self.errors = max(self.errors, 1)

        sql = text(
            """
            UPDATE scraper_runs
            SET finished_at = :finished_at,
                status = :status,
                targets_loaded = :targets_loaded,
                targets_processed = :targets_processed,
                items_processed = :items_processed,
                items_saved = :items_saved,
                duplicates = :duplicates,
                errors = :errors,
                error_summary = CAST(:error_summary AS jsonb),
                status_message = :status_message
            WHERE run_id = :run_id
            """
        )

        try:
            with self.engine.begin() as conn:
                result = conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,
                        "finished_at": datetime.now(timezone.utc),
                        "status": status,
                        "targets_loaded": self.targets_loaded,
                        "targets_processed": self.targets_processed,
                        "items_processed": self.items_processed,
                        "items_saved": self.items_saved,
                        "duplicates": self.duplicates,
                        "errors": self.errors,
                        "error_summary": json.dumps(self._error_payload or {}, default=str),
                        "status_message": status_message,
                    },
                )
                if result.rowcount == 0:
                    print(f"{TAG} WARNING: no scraper_runs row matched.")
                else:
                    print(f"{TAG} Run {self.run_id} finished: {status}")
        except Exception as exc:
            print(f"{TAG} UPDATE scraper_runs failed ({type(exc).__name__}: {exc})")