"""Structured logging that redacts runtime credentials."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path


class SecretRedactor(logging.Filter):
    def __init__(self, secret: str | None = None) -> None:
        super().__init__()
        self.secret = secret or ""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if self.secret:
            message = message.replace(self.secret, "<redacted>")
        record.msg = message
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(log_path: str | Path, secret: str | None = None) -> logging.Logger:
    logger = logging.getLogger("jpss_live")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    handler.addFilter(SecretRedactor(secret))
    logger.addHandler(handler)
    return logger
