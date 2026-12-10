"""Monthly log files:  logs/YYYY-MM/baidu_images_YYYY-MM.log  (UTF-8).

Line format (read by backend/services/baidu_image_log_service.py - keep in sync):

    2026-10-24 22:07:19 | INFO | [<run-id>] message
"""
import logging
import sys
from datetime import datetime
from pathlib import Path

LOG_FORMAT = "%(asctime)s | %(levelname)s | [%(run_id)s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_current_run_id = "-"


def set_run_id(run_id):
    """Stamp every following log line with this run id."""
    global _current_run_id
    _current_run_id = str(run_id) if run_id else "-"


class RunIdFilter(logging.Filter):
    def filter(self, record):
        record.run_id = _current_run_id
        return True


class MonthlyFileHandler(logging.Handler):
    def __init__(self, base_dir, prefix="baidu_images"):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.prefix = prefix
        self._path = None
        self._stream = None

    def _target(self):
        now = datetime.now()
        folder = self.base_dir / now.strftime("%Y-%m")
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{self.prefix}_{now.strftime('%Y-%m')}.log"

    def emit(self, record):
        try:
            path = self._target()
            if path != self._path:          # month rolled over (or first write)
                if self._stream:
                    self._stream.close()
                self._stream = open(path, "a", encoding="utf-8")
                self._path = path
            self._stream.write(self.format(record) + "\n")
            self._stream.flush()
        except Exception:
            self.handleError(record)

    def close(self):
        if self._stream:
            self._stream.close()
        super().close()


def setup_logging(log_dir):
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Chinese keywords on Windows console
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    fmt = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)
    logger = logging.getLogger("baidu_images")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False
    for handler in (MonthlyFileHandler(log_dir), logging.StreamHandler()):
        handler.setFormatter(fmt)
        handler.addFilter(RunIdFilter())
        logger.addHandler(handler)
    return logger
