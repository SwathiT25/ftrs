"""Unified observability, logging, and execution tracing."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from .config import get_settings


def configure_logging(level: Optional[str] = None) -> None:
    """Configure standard logging with timestamps and process info."""
    settings = get_settings()
    log_level = (level or settings.log_level).upper()

    # Gunicorn installs the rotating backend/chatbot handlers before importing
    # the FastAPI app. `force=True` would remove those handlers in every
    # worker, sending Yukta/RAG output back to stderr and defeating the
    # dedicated chatbot log (and often causing duplicate lines). Preserve an
    # existing host configuration while still supporting plain local Uvicorn.
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s %(levelname)s [%(name)s]: %(message)s",
        force=False,
    )
    logging.getLogger().setLevel(log_level)


def normalize_chatbot_loggers() -> None:
    """Remove handlers added by third-party chatbot libraries at runtime.

    Yukta's Agent module installs an INFO-level StreamHandler when it is first
    imported. That handler bypasses Gunicorn's logger tree, so every line is
    echoed to stderr (the general backend file) as well as the dedicated
    chatbot file. Keep the host-configured FileHandler on the named chatbot
    parents, but make all descendants inherit their parent's level/handler.
    """
    prefixes = (
        "yukta",
        "analytics_rag",
        "geoint.modules.assistant",
        "geoint.chatbot",
    )
    for name, candidate in logging.Logger.manager.loggerDict.items():
        if not any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes):
            continue
        if not isinstance(candidate, logging.Logger):
            continue
        for handler in list(candidate.handlers):
            # Preserve the rotating file handler installed by Gunicorn; remove
            # only third-party console handlers that create duplicate output.
            if isinstance(handler, logging.FileHandler):
                continue
            candidate.removeHandler(handler)
            handler.close()
        if name not in prefixes:
            candidate.setLevel(logging.NOTSET)
            candidate.propagate = True


def setup_tracing(log_dir: Optional[str | Path] = None) -> Path:
    """Keep legacy tracing calls on the normal service log stream.

    The argument remains for CLI compatibility, but no separate trace file is
    created. Returning /dev/stderr preserves the old path-shaped return value
    without creating another log sink.
    """
    settings = get_settings()
    logging.basicConfig(
        level=(settings.log_level or "WARNING").upper(),
        format="%(asctime)s %(levelname)s [%(name)s]: %(message)s",
        force=False,
    )
    logging.getLogger("satellite_rag").debug(
        "RAG tracing uses the normal service log"
    )
    return Path("/dev/stderr")
