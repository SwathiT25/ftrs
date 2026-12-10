"""Monthly log file for the Truecaller scraper.

One file per month: logs/truecaller_YYYY-MM.log
Line format (parsed by backend/services/truecaller_log_service.py):

    2026-11-29 23:10:05 | INFO | [a1b2c3d4] [TAG] message
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parents[1] / "logs"
LOG_PREFIX = "truecaller_"


class MonthlyFileHandler(logging.Handler):
    """Writes to logs/truecaller_<YYYY-MM>.log, switching file at month change."""

    def __init__(self, log_dir: Path = LOG_DIR):
        super().__init__()
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def current_path(self) -> Path:
        return self.log_dir / f"{LOG_PREFIX}{datetime.now():%Y-%m}.log"

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
            with open(self.current_path(), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            self.handleError(record)


class RunLogger:
    """Tiny wrapper that stamps every line with the run id and a [TAG]."""

    def __init__(self, run_id: str, log_dir: Path = LOG_DIR, echo: bool = True):
        self.run_tag = str(run_id)[:8]
        self._logger = logging.getLogger(f"truecaller.{self.run_tag}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self._logger.handlers.clear()

        fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s",
                                datefmt="%Y-%m-%d %H:%M:%S")
        file_handler = MonthlyFileHandler(log_dir)
        file_handler.setFormatter(fmt)
        self._logger.addHandler(file_handler)
        if echo:
            stream = logging.StreamHandler()
            stream.setFormatter(fmt)
            self._logger.addHandler(stream)

    def _emit(self, level: int, tag: str, message: str) -> None:
        # Keep each event on one physical line so the log viewer parses it.
        text = " ".join(str(message).splitlines())
        full_msg = f"[{self.run_tag}] [{tag}] {text}"
        self._logger.log(level, full_msg)
        try:
            from central_logging.scraper_run_logger import ScraperRunLogger
            c = ScraperRunLogger.current()
            if c:
                level_name = logging.getLevelName(level)
                c.log(level_name, full_msg)
        except Exception:
            pass

    def info(self, tag: str, message: str) -> None:
        self._emit(logging.INFO, tag, message)

    def warning(self, tag: str, message: str) -> None:
        self._emit(logging.WARNING, tag, message)

    def error(self, tag: str, message: str) -> None:
        self._emit(logging.ERROR, tag, message)
