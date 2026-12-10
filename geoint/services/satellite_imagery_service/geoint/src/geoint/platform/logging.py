"""Small helpers for ordinary application request/error milestones.

They intentionally do not emit a special backend access-log format. Nginx
persists browser-facing access logs under the host's data/logs/frontend folder;
callers that need an application milestone can use these helpers without
duplicating those web-server lines in the backend log.
"""
import logging

logger = logging.getLogger(__name__)


def log_request(endpoint: str, **fields) -> None:
    """Emit a normal application request-start log line."""
    parts = " | ".join(f"{k}: {v}" for k, v in fields.items())
    logger.info("Request started: endpoint=%s%s", endpoint, (" | " + parts) if parts else "")


def log_response(endpoint: str, status: str, duration: float, **fields) -> None:
    """Emit a normal application request-complete log line."""
    parts = " | ".join(f"{k}: {v}" for k, v in fields.items())
    logger.info(
        "Request completed: endpoint=%s status=%s duration=%.2fs%s",
        endpoint, status, duration, (" | " + parts) if parts else "",
    )


def log_error(endpoint: str, status: int, error: str, **fields) -> None:
    """Emit a normal application error log line."""
    parts = " | ".join(f"{k}: {v}" for k, v in fields.items())
    logger.error(
        "Request failed: endpoint=%s status=%d error=%s%s",
        endpoint, status, error, (" | " + parts) if parts else "",
    )
