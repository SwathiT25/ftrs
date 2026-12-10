import os
import uuid
import json
from datetime import datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import create_engine, text


# ============================================================
# ENVIRONMENT
# ============================================================

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))

PROJECT_ENV = os.path.abspath(
    os.path.join(CURRENT_DIR, "..", "..", ".env")
)

TRUECALLER_ENV = os.path.abspath(
    os.path.join(CURRENT_DIR, "..", ".env")
)

load_dotenv(PROJECT_ENV)
load_dotenv(TRUECALLER_ENV)


# --- central pipeline logging bridge (fail-open) ---
import sys as _sys, pathlib as _pl
_sys.path.append(str(_pl.Path(__file__).resolve().parents[1]))
_sys.path.append(str(_pl.Path(__file__).resolve().parents[2]))
try:
    from central_logging.legacy_bridge import central_bridge
except Exception:  # never let central logging stop a scraper
    def central_bridge(*_a, **_k):
        return lambda _cls: _cls
# ----------------------------------------------------

@central_bridge("truecaller", owns_run_row=True)
class TruecallerPipelineRunLogger:

    PLATFORM = "truecaller"
    PIPELINE_NAME = "truecaller_phone_scraper"
    TARGET_TYPE = "PHONE_NUMBER"

    # ========================================================
    # INIT
    # ========================================================

    def __init__(self):

        self.run_id = uuid.uuid4()
        self.started_at = datetime.now(timezone.utc)

        # ----------------------------------------------------
        # DATABASE ENVIRONMENT
        # ----------------------------------------------------

        host = (
            os.getenv("TARGETS_DB_HOST")
            or os.getenv("DB_HOST")
        )

        port = (
            os.getenv("TARGETS_DB_PORT")
            or os.getenv("DB_PORT")
        )

        name = (
            os.getenv("TARGETS_DB_NAME")
            or os.getenv("DB_NAME")
        )

        user = (
            os.getenv("TARGETS_DB_USER")
            or os.getenv("DB_USER")
        )

        password = (
            os.getenv("TARGETS_DB_PASSWORD")
            or os.getenv("DB_PASSWORD")
        )

        missing = []

        if not host:
            missing.append("TARGETS_DB_HOST")

        if not port:
            missing.append("TARGETS_DB_PORT")

        if not name:
            missing.append("TARGETS_DB_NAME")

        if not user:
            missing.append("TARGETS_DB_USER")

        if not password:
            missing.append("TARGETS_DB_PASSWORD")

        if missing:

            raise RuntimeError(
                "Database environment variables are missing: "
                + ", ".join(missing)
                + f"\nChecked:\n"
                f"{PROJECT_ENV}\n"
                f"{TRUECALLER_ENV}"
            )

        # ----------------------------------------------------
        # SQLALCHEMY ENGINE
        # ----------------------------------------------------

        self.engine = create_engine(
            f"postgresql+psycopg2://"
            f"{user}:{password}@{host}:{port}/{name}",
            pool_pre_ping=True,
        )

        # ----------------------------------------------------
        # RUN COUNTERS
        # ----------------------------------------------------

        self.targets_loaded = 0
        self.targets_processed = 0
        self.items_processed = 0
        self.items_saved = 0
        self.duplicates = 0
        self.errors = 0

        self._started = False
        self._error_payload = {}

    # ========================================================
    # START RUN
    # ========================================================

    def start(self):

        sql = text(
            """
            INSERT INTO scraper_runs
            (
                run_id,
                platform,
                scraper_name,
                target_type,
                started_at,
                status,
                targets_loaded,
                targets_processed,
                items_processed,
                items_saved,
                duplicates,
                errors,
                error_summary,
                status_message
            )
            VALUES
            (
                :run_id,
                :platform,
                :scraper_name,
                :target_type,
                :started_at,
                'RUNNING',
                :targets_loaded,
                :targets_processed,
                :items_processed,
                :items_saved,
                :duplicates,
                :errors,
                CAST(:error_summary AS jsonb),
                :status_message
            )
            ON CONFLICT (run_id) DO NOTHING
            """
        )

        try:

            with self.engine.begin() as conn:

                # A queued run summary is applied by a NEW logger instance
                # (truecaller_data.apply_run_summary). If the run row was
                # already created when the scraper started, adopt it instead
                # of inserting a duplicate / failing on the same run_id --
                # otherwise the row stays "RUNNING / Scraper started." forever.
                exists = conn.execute(
                    text("SELECT 1 FROM scraper_runs WHERE run_id = :run_id"),
                    {"run_id": self.run_id},
                ).first()

                if exists:
                    self._started = True
                    return

                conn.execute(
                    sql,
                    {
                        "run_id": self.run_id,
                        "platform": self.PLATFORM,
                        "scraper_name": self.PIPELINE_NAME,
                        "target_type": self.TARGET_TYPE,
                        "started_at": self.started_at,
                        "targets_loaded": self.targets_loaded,
                        "targets_processed": self.targets_processed,
                        "items_processed": self.items_processed,
                        "items_saved": self.items_saved,
                        "duplicates": self.duplicates,
                        "errors": self.errors,
                        "error_summary": "{}",
                        "status_message": "Scraper started.",
                    },
                )

            self._started = True

            print(
                "[TruecallerPipelineRunLogger] "
                f"Started run: {self.run_id}"
            )

        except Exception as exc:

            # Row already exists (another logger / the central bridge created
            # it): adopt it so later updates and finish() still work.
            if "UniqueViolation" in repr(exc) or "scraper_runs_pkey" in str(exc):
                self._started = True
                return

            print(
                "[TruecallerPipelineRunLogger] "
                f"INSERT scraper_runs failed "
                f"({type(exc).__name__}: {exc}) "
                "-- continuing without it."
            )

    # ========================================================
    # TARGETS LOADED
    # ========================================================

    def set_targets_loaded(self, count):

        try:
            self.targets_loaded = int(count)
        except (TypeError, ValueError):
            self.targets_loaded = 0

        self._update_running()

    # ========================================================
    # ITEMS LOADED
    # ========================================================

    def set_items_loaded(self, count):

        try:
            self.items_processed = int(count)
        except (TypeError, ValueError):
            self.items_processed = 0

        self._update_running()

    # ========================================================
    # TARGETS PROCESSED
    # ========================================================

    def set_targets_processed(self, count):

        try:
            self.targets_processed = int(count)
        except (TypeError, ValueError):
            self.targets_processed = 0

        self._update_running()

    # ========================================================
    # ITEMS PROCESSED
    # ========================================================

    def set_items_processed(self, count):

        try:
            self.items_processed = int(count)
        except (TypeError, ValueError):
            self.items_processed = 0

        self._update_running()

    # ========================================================
    # ITEMS SAVED
    # ========================================================

    def set_items_saved(self, count):

        try:
            self.items_saved = int(count)
        except (TypeError, ValueError):
            self.items_saved = 0

        self._update_running()

    # ========================================================
    # DUPLICATES
    # ========================================================

    def set_duplicates(self, count):

        try:
            self.duplicates = int(count)
        except (TypeError, ValueError):
            self.duplicates = 0

        self._update_running()

    # ========================================================
    # ERRORS
    # ========================================================

    def set_errors(self, count):

        try:
            self.errors = int(count)
        except (TypeError, ValueError):
            self.errors = 0

        self._update_running()

    # ========================================================
    # MAP EXCEPTION
    # ========================================================

    def map_exception(self, exception):

        if exception is None:
            return {}

        result = {
            "exception_type": type(exception).__name__,
            "message": str(exception),
        }

        # ----------------------------------------------------
        # Capture extra exception properties when present
        # ----------------------------------------------------

        for attr in (
            "status_code",
            "type",
            "message",
        ):

            try:

                value = getattr(
                    exception,
                    attr,
                    None,
                )

                if value is not None:

                    result[attr] = str(value)

            except Exception:
                pass

        return result

    # ========================================================
    # LOG ERROR
    #
    # Supports:
    #
    # log_error(e)
    # log_error(e, map_exception(e))
    # ========================================================

    def log_error(
        self,
        message,
        error_details=None,
        *args,
        **kwargs,
    ):

        self.errors += 1

        if error_details is None:
            error_details = self.map_exception(message)

        if isinstance(error_details, dict):

            payload = dict(error_details)

        else:

            payload = {
                "details": str(error_details)
            }

        payload["message"] = str(message)

        self._save_error(
            payload,
            status_message=str(message),
        )

        print(
            "[TruecallerPipelineRunLogger] "
            f"ERROR: {message}"
        )

    # ========================================================
    # LOG RUN ERROR
    # ========================================================

    def log_run_error(
        self,
        message,
        error_details=None,
        *args,
        **kwargs,
    ):

        self.errors += 1

        if error_details is None:
            error_details = self.map_exception(message)

        if isinstance(error_details, dict):

            payload = dict(error_details)

        else:

            payload = {
                "details": str(error_details)
            }

        payload["message"] = str(message)
        payload["run_error"] = True

        self._save_error(
            payload,
            status_message=str(message),
        )

        print(
            "[TruecallerPipelineRunLogger] "
            f"RUN ERROR: {message}"
        )

    # ========================================================
    # SAVE ERROR
    # ========================================================

    def _save_error(
        self,
        payload,
        status_message=None,
    ):

        self._error_payload = dict(payload)

        sql = text(
            """
            UPDATE scraper_runs
            SET
                errors = :errors,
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
                        "error_summary": json.dumps(
                            payload,
                            default=str,
                        ),
                        "status_message": status_message,
                    },
                )

        except Exception as exc:

            print(
                "[TruecallerPipelineRunLogger] "
                f"error update failed: {exc}"
            )

    # ========================================================
    # UPDATE RUNNING
    # ========================================================

    def _update_running(self):

        if not self._started:
            return

        sql = text(
            """
            UPDATE scraper_runs
            SET
                targets_loaded = :targets_loaded,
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

            print(
                "[TruecallerPipelineRunLogger] "
                f"running update failed: {exc}"
            )

    # ========================================================
    # RATE LIMIT ERROR
    # ========================================================

    def record_rate_limit_error(self, message):

        self.errors += 1

        payload = {
            "rate_limit": True,
            "message": str(message),
        }

        self._save_error(
            payload,
            status_message=str(message),
        )

    # ========================================================
    # FINISH SUCCESS
    # ========================================================

    def finish_success(
        self,
        items_processed=None,
        items_saved=None,
        duplicates=None,
        errors=None,
        status_message="Scraper completed successfully.",
        *args,
        **kwargs,
    ):

        self._finish(
            status="SUCCESS",
            items_processed=items_processed,
            items_saved=items_saved,
            duplicates=duplicates,
            errors=errors,
            status_message=status_message,
        )

    # ========================================================
    # FINISH PARTIAL
    # ========================================================

    def finish_partial_success(
        self,
        items_processed=None,
        items_saved=None,
        duplicates=None,
        errors=None,
        status_message="Scraper completed with partial failures.",
        *args,
        **kwargs,
    ):

        if getattr(self, "api_limit_hit", False) and "limit" not in status_message.lower() and "rate" not in status_message.lower():
            status_message = f"Rate/Daily limit hit: {status_message}"

        self._finish(
            status="PARTIAL",
            items_processed=items_processed,
            items_saved=items_saved,
            duplicates=duplicates,
            errors=errors,
            status_message=status_message,
        )

    # ========================================================
    # FINISH FAILED
    #
    # IMPORTANT:
    # The Truecaller scraper calls:
    #
    # finish_failed(map_exception(e))
    #
    # Therefore the first parameter can be a DICT.
    # ========================================================

    def finish_failed(
        self,
        error_details=None,
        status_message="Scraper failed.",
        *args,
        **kwargs,
    ):

        # ----------------------------------------------------
        # Dictionary from map_exception(e)
        # ----------------------------------------------------

        if isinstance(error_details, dict):

            self.errors = max(
                self.errors,
                1,
            )

            payload = dict(error_details)

            error_message = payload.get(
                "message"
            )

            if error_message:

                status_message = str(
                    error_message
                )

            self._save_error(
                payload,
                status_message=status_message,
            )

            error_count = self.errors

        # ----------------------------------------------------
        # Exception object
        # ----------------------------------------------------

        elif isinstance(
            error_details,
            Exception,
        ):

            self.errors = max(
                self.errors,
                1,
            )

            payload = self.map_exception(
                error_details
            )

            status_message = str(
                error_details
            )

            self._save_error(
                payload,
                status_message=status_message,
            )

            error_count = self.errors

        # ----------------------------------------------------
        # Numeric error count
        # ----------------------------------------------------

        elif isinstance(
            error_details,
            (int, float),
        ):

            error_count = int(
                error_details
            )

            if error_count < 1:
                error_count = 1

            self.errors = error_count

        # ----------------------------------------------------
        # String error
        # ----------------------------------------------------

        elif error_details is not None:

            self.errors = max(
                self.errors,
                1,
            )

            payload = {
                "message": str(
                    error_details
                )
            }

            status_message = str(
                error_details
            )

            self._save_error(
                payload,
                status_message=status_message,
            )

            error_count = self.errors

        # ----------------------------------------------------
        # No error information
        # ----------------------------------------------------

        else:

            error_count = max(
                self.errors,
                1,
            )

            self.errors = error_count

        # ----------------------------------------------------
        # FINAL DATABASE UPDATE
        # ----------------------------------------------------

        self._finish(
            status="FAILED",
            items_processed=self.items_processed,
            items_saved=self.items_saved,
            duplicates=self.duplicates,
            errors=error_count,
            status_message=status_message,
        )

    # ========================================================
    # FINAL DATABASE UPDATE
    # ========================================================

    def _finish(
        self,
        status,
        items_processed=None,
        items_saved=None,
        duplicates=None,
        errors=None,
        status_message=None,
    ):

        # ----------------------------------------------------
        # Safe counter updates
        # ----------------------------------------------------

        if items_processed is not None:

            try:
                self.items_processed = int(
                    items_processed
                )
            except (
                TypeError,
                ValueError,
            ):
                pass

        if items_saved is not None:

            try:
                self.items_saved = int(
                    items_saved
                )
            except (
                TypeError,
                ValueError,
            ):
                pass

        if duplicates is not None:

            try:
                self.duplicates = int(
                    duplicates
                )
            except (
                TypeError,
                ValueError,
            ):
                pass

        if errors is not None:

            # NEVER allow dict/object here
            # to reach int()

            if isinstance(
                errors,
                dict,
            ):

                self.errors = max(
                    self.errors,
                    1,
                )

            elif isinstance(
                errors,
                Exception,
            ):

                self.errors = max(
                    self.errors,
                    1,
                )

            else:

                try:

                    self.errors = int(
                        errors
                    )

                except (
                    TypeError,
                    ValueError,
                ):

                    self.errors = max(
                        self.errors,
                        1,
                    )

        # ----------------------------------------------------
        # SQL
        # ----------------------------------------------------

        sql = text(
            """
            UPDATE scraper_runs
            SET
                finished_at = :finished_at,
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
                        "finished_at": datetime.now(
                            timezone.utc
                        ),
                        "status": status,
                        "targets_loaded": self.targets_loaded,
                        "targets_processed": self.targets_processed,
                        "items_processed": self.items_processed,
                        "items_saved": self.items_saved,
                        "duplicates": self.duplicates,
                        "errors": self.errors,
                        # keep the error details saved earlier; do not wipe them
                        "error_summary": json.dumps(
                            self._error_payload or {},
                            default=str,
                        ),
                        "status_message": status_message,
                    },
                )

                if result.rowcount == 0:

                    print(
                        "[TruecallerPipelineRunLogger] "
                        "WARNING: no scraper_runs row matched."
                    )

                else:

                    print(
                        "[TruecallerPipelineRunLogger] "
                        f"Run {self.run_id} finished: "
                        f"{status}"
                    )

        except Exception as exc:

            print(
                "[TruecallerPipelineRunLogger] "
                f"UPDATE scraper_runs failed "
                f"({type(exc).__name__}: {exc})"
            )