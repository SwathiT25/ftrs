import os
import uuid
import logging

from pathlib import Path
from datetime import datetime


class PipelineAuditLogger:
    """
    File-based audit trail for a scraper run.

    Records run start (with run id/config), every key action taken
    during the run, and a stop summary with final counts/duration.
    Writes to logs/YYYY/MM/<pipeline_name>_audit.log (one file per
    month, matching the existing logs/ directory convention).
    """

    def __init__(self, pipeline_name, base_dir=None):
        self.pipeline_name = pipeline_name
        self.base_dir = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent

        self.run_id = str(uuid.uuid4())
        self.started_at = None
        self.finished_at = None

        self.warning_count = 0
        self.error_count = 0

        self.logger = self._create_logger()

    def _create_logger(self):
        logger = logging.getLogger(f"audit.{self.pipeline_name}")
        logger.setLevel(logging.INFO)
        logger.propagate = False

        if logger.handlers:
            return logger

        today = datetime.now()

        log_dir = (
            self.base_dir
            / "logs"
            / today.strftime("%Y")
            / today.strftime("%m")
        )

        log_dir.mkdir(parents=True, exist_ok=True)

        log_file = log_dir / f"{self.pipeline_name}_audit.log"

        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s"
        )

        handler = logging.FileHandler(log_file, encoding="utf-8")
        handler.setFormatter(formatter)

        logger.addHandler(handler)

        return logger

    @staticmethod
    def _now():
        return datetime.now()

    # ----------------------------
    # Basic log levels
    # ----------------------------

    def info(self, message):
        self.logger.info(message)

    def warning(self, message):
        self.warning_count += 1
        self.logger.warning(message)

    def error(self, message):
        self.error_count += 1
        self.logger.error(message)

    # ----------------------------
    # Run lifecycle
    # ----------------------------

    def start(self, details=None):
        self.started_at = self._now()

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("SCRAPE STARTED")
        self.logger.info("=" * 70)
        self.logger.info("Run ID     : %s", self.run_id)
        self.logger.info("Process ID : %s", os.getpid())
        self.logger.info("Started    : %s", self.started_at.isoformat())

        if details:
            for key, value in details.items():
                self.logger.info("%s : %s", key, value)

        self.logger.info("=" * 70)

    def stop(self, status="SUCCESS", stats=None, message=""):
        self.finished_at = self._now()

        duration = (
            int((self.finished_at - self.started_at).total_seconds())
            if self.started_at
            else 0
        )

        self.logger.info("")
        self.logger.info("=" * 70)
        self.logger.info("SCRAPE STOPPED")
        self.logger.info("Status             : %s", status)
        self.logger.info("Duration (seconds) : %s", duration)

        if stats:
            for key, value in stats.items():
                self.logger.info(
                    "%s : %s",
                    key.replace("_", " ").title(),
                    value,
                )

        self.logger.info("Warnings           : %s", self.warning_count)
        self.logger.info("Errors             : %s", self.error_count)

        if message:
            self.logger.info("Message            : %s", message)

        self.logger.info("=" * 70)

        self._cleanup()

    def _cleanup(self):
        for handler in self.logger.handlers[:]:
            try:
                handler.flush()
                handler.close()
            except Exception:
                pass

        self.logger.handlers.clear()
