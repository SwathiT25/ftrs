"""Retry helpers for transient PostgreSQL failover/recovery errors."""

import os
import time

import psycopg


TRANSIENT_DB_MARKERS = (
    "server closed the connection",
    "consuming input failed",
    "connection refused",
    "connection reset",
    "connection timed out",
    "could not connect",
    "not yet accepting connections",
    "consistent recovery state",
    "terminating connection",
    "broken pipe",
    "network is unreachable",
    "ssl connection has been closed",
)

PERMANENT_DB_MARKERS = (
    "password authentication failed",
    "no pg_hba.conf entry",
    "role \"",
    "database \"",
)


def is_transient_db_error(exc: BaseException) -> bool:
    """Return true only for errors plausibly fixed by waiting/reconnecting."""
    if not isinstance(exc, psycopg.Error):
        return False
    message = str(exc).lower()
    if any(marker in message for marker in PERMANENT_DB_MARKERS):
        return False
    return any(marker in message for marker in TRANSIENT_DB_MARKERS)


def retry_settings(prefix: str) -> tuple[int, int, int]:
    """Return attempts, initial delay, and maximum delay for a pipeline stage."""
    attempts = int(os.environ.get(f"{prefix}_DB_RETRY_ATTEMPTS", "120"))
    initial_delay = int(os.environ.get(f"{prefix}_DB_RETRY_DELAY_SECONDS", "30"))
    max_delay = int(os.environ.get(f"{prefix}_DB_RETRY_MAX_DELAY_SECONDS", "300"))
    return max(1, attempts), max(1, initial_delay), max(1, max_delay)


def wait_before_retry(attempt: int, initial_delay: int, max_delay: int) -> int:
    delay = min(max_delay, initial_delay * (2 ** min(attempt - 1, 4)))
    time.sleep(delay)
    return delay
