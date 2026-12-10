"""Central logging configuration for the backend + rag_pipeline_updated + yukta.

``main.py`` calls :func:`configure_logging` once, early, instead of calling
``logging.basicConfig`` directly. This owns two things:

* **Level**, via ``RAG_LOG_LEVEL`` (default ``INFO``; try ``DEBUG`` for deep
  troubleshooting -- yukta's own loggers respect this too, not just ours).
* **De-duplicating yukta's self-attached handlers.** Confirmed via source
  inspection of the local yukta checkout: ``yukta/core/Agent/agent.py`` and
  ``yukta/core/memory.py`` each do, at import time::

      logger = logging.getLogger(__name__)
      if not logger.handlers:
          logger.addHandler(logging.StreamHandler())   # yukta's own format

  Since log records also propagate up to the root logger by default, every
  message from those two loggers would otherwise print TWICE: once via
  yukta's own handler/format, once via ours. Pre-registering a
  ``NullHandler`` on those exact logger names, before yukta is ever
  imported, makes their ``if not logger.handlers`` guard see a handler
  already present -- so yukta skips self-configuring, the record still
  propagates to our root handler exactly once, and it prints in our format
  instead of two different ones side by side.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
from pathlib import Path

_YUKTA_SELF_CONFIGURING_LOGGERS = (
    "yukta.core.Agent.agent",
    "yukta.core.memory",
)

_configured = False

# backend/data/logs/backend.log -- computed relative to this file so it
# resolves the same way whether run in Docker (WORKDIR /app, so this lands at
# /app/data/logs/backend.log) or bare-metal from backend/ directly. Deliberately
# under data/: that directory is already a host-mounted, persisted volume
# (docker-compose.yml's `./backend/data:/app/data`), so logs survive container
# restarts/removal with no docker-compose.yml change needed.
_DEFAULT_LOG_FILE = Path(__file__).resolve().parents[2] / "data" / "logs" / "backend.log"


def configure_logging() -> None:
    """Idempotent; safe to call more than once (e.g. under --reload).

    Logs to both a rotating file (LOG_FILE_PATH, default backend/data/logs/
    backend.log) and the console -- the console handler is what `docker
    compose logs -f backend` shows, unchanged from before; the file handler
    is new, so the same "internal" application log is also readable directly
    off disk without going through docker at all.
    """
    global _configured
    if _configured:
        return

    level_name = (os.environ.get("RAG_LOG_LEVEL") or "INFO").strip().upper()
    level = getattr(logging, level_name, None)
    if not isinstance(level, int):
        level = logging.INFO

    log_format = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler()]

    log_file_setting = os.environ.get("LOG_FILE_PATH", "").strip()
    log_file = Path(log_file_setting) if log_file_setting else _DEFAULT_LOG_FILE
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=10_000_000, backupCount=5, encoding="utf-8"
            )
        )
    except OSError:
        # A read-only filesystem or permissions issue here must not prevent
        # the app from starting -- console logging (docker's own log capture)
        # still works even if the file handler can't be set up.
        logging.getLogger(__name__).warning(
            "could not open log file %s -- file logging disabled, console logging still active",
            log_file,
            exc_info=True,
        )

    logging.basicConfig(level=level, format=log_format, handlers=handlers)

    for logger_name in _YUKTA_SELF_CONFIGURING_LOGGERS:
        logger = logging.getLogger(logger_name)
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())
        logger.setLevel(level)

    _configured = True
