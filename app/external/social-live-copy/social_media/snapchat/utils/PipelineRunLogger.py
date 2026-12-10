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

load_dotenv(BASE_DIR.parent / ".env")

DB_HOST = os.getenv("SNAPCHAT_DB_HOST")
DB_PORT = os.getenv("SNAPCHAT_DB_PORT")
DB_NAME = os.getenv("SNAPCHAT_DB_NAME")
DB_USER = os.getenv("SNAPCHAT_DB_USER")
DB_PASSWORD = os.getenv("SNAPCHAT_DB_PASSWORD")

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


try:  # central pipeline logging is fail-open
    import sys as _sys
    _sm_root = str(Path(__file__).resolve().parents[2])   # social_media/
    if _sm_root not in _sys.path:
        _sys.path.append(_sm_root)
    from central_logging.legacy_bridge import central_bridge
except ImportError:  # pragma: no cover
    def central_bridge(*_a, **_k):
        return lambda cls: cls


@central_bridge("snapchat")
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
            return "YouTube rate limit"

        if "403" in text_message:
            return "YouTube access denied"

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

        if count_as_error:
            log = self.logger.error
            start = "ERROR_START"
            end = "ERROR_END"
        else:
            log = self.logger.warning
            start = "WARNING_START"
            end = "WARNING_END"

        log(start)

        log(
            "Friendly Message : %s",
            friendly_message
        )

        log(
            "Exception Type : %s",
            type(exception).__name__
        )

        log("Traceback:")

        traceback_text = "".join(
            traceback.format_exception(
                type(exception),
                exception,
                exception.__traceback__
            )
        )

        for line in traceback_text.rstrip().splitlines():

            log(line)

        log(end)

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

            self.logger.exception(
                f"{operation_name} failed"
            )
    


    # ==========================================================
    # DATABASE - INSERT RUN
    # ==========================================================

    def _insert_run(self):
        # print("INSERT RUN CALLED")

        sql = text("""
        INSERT INTO snapchat_pipeline_runs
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

        sql = text("""
        UPDATE snapchat_pipeline_runs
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