"""
backend/services/execution_config.py

Single authoritative source of truth for Stage 1 execution configuration:
  - 8-hour dynamic scheduling window (overall window; never 8h per individual site)
  - Configurable connection & read timeouts
  - Up to 3 configurable retries with exponential backoff for transient errors
  - Periodic 10-minute (600s) checkpointing + article-batch & DB persistence
  - Single-process execution lock status and isolated VPN retry queues
"""
import os
from typing import Any, Dict


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def get_connect_timeout_seconds() -> float:
    return max(2.0, env_float("KS_CONNECT_TIMEOUT", 10.0))


def get_read_timeout_seconds() -> float:
    return max(5.0, env_float("KS_READ_TIMEOUT", 25.0))


def get_discovery_connect_timeout_seconds() -> float:
    return max(1.0, env_float("KS_DISCOVERY_CONNECT_TIMEOUT", 4.0))


def get_discovery_read_timeout_seconds() -> float:
    return max(3.0, env_float("KS_DISCOVERY_READ_TIMEOUT", 10.0))


def get_http_max_retries() -> int:
    return max(0, min(3, env_int("KS_HTTP_MAX_RETRIES", 3)))


def get_max_site_retries() -> int:
    return max(0, min(3, env_int("KS_MAX_SITE_RETRIES", 3)))


def get_retry_backoff_seconds() -> float:
    return max(0.0, env_float("KS_RETRY_BACKOFF_SECONDS", 5.0))


def compute_exponential_backoff(retry_round: int, base_seconds: float = None, max_seconds: float = 60.0) -> float:
    """Computes capped exponential backoff for 1-based retry round: base * 2^(round-1)."""
    base = get_retry_backoff_seconds() if base_seconds is None else max(0.0, float(base_seconds))
    exponent = max(0, int(retry_round) - 1)
    return min(max_seconds, base * (2 ** exponent))


def get_checkpoint_interval_seconds() -> int:
    """Periodic wall-clock checkpoint interval (600s = 10 min, bounded to <= 900s = 15 min)."""
    return max(60, min(900, env_int("KS_CHECKPOINT_INTERVAL_SECONDS", 600)))


def get_execution_config() -> Dict[str, Any]:
    """Returns a live diagnostic snapshot of all Stage 1 execution controls."""
    from backend.job_watchdog import _max_job_duration_seconds
    from backend.queue_manager import (
        _adapter_site_timeout_seconds,
        _concurrent_site_workers,
        _scraper_lock_file_path,
        _sync_every_n_matches,
        _sync_every_seconds,
        is_scraper_process_locked,
    )

    max_job_sec = _max_job_duration_seconds()
    base_backoff = get_retry_backoff_seconds()
    max_retries = get_max_site_retries()
    backoff_schedule = [
        round(compute_exponential_backoff(r, base_backoff), 2)
        for r in range(1, max_retries + 1)
    ]

    return {
        "schedule_interval_hours": 8,
        "timezone": "Asia/Kolkata",
        "overall_window_seconds": max_job_sec,
        "overall_window_hours": round(max_job_sec / 3600.0, 2),
        "per_site_timeout_seconds": _adapter_site_timeout_seconds(),
        "connect_timeout_seconds": get_connect_timeout_seconds(),
        "read_timeout_seconds": get_read_timeout_seconds(),
        "discovery_connect_timeout_seconds": get_discovery_connect_timeout_seconds(),
        "discovery_read_timeout_seconds": get_discovery_read_timeout_seconds(),
        "http_max_retries": get_http_max_retries(),
        "max_site_retries": max_retries,
        "retry_backoff_base_seconds": base_backoff,
        "backoff_strategy": "exponential",
        "retry_backoff_schedule_seconds": backoff_schedule,
        "checkpoint_interval_seconds": get_checkpoint_interval_seconds(),
        "checkpoint_every_n_articles": 20,
        "incremental_sync_every_n_matches": _sync_every_n_matches(),
        "incremental_sync_every_seconds": _sync_every_seconds(),
        "concurrent_site_workers": _concurrent_site_workers(),
        "fast_workers": env_int("KS_FAST_WORKERS", 8),
        "lightpanda_workers": env_int("KS_LIGHTPANDA_WORKERS", 3),
        "selenium_workers": env_int("KS_SELENIUM_WORKERS", 1),
        "single_process_lock_path": _scraper_lock_file_path(),
        "single_process_lock_held": is_scraper_process_locked(),
        "vpn_disabled": env_bool("KS_DISABLE_VPN", False),
        "separate_vpn_queue": True,
        "graceful_shutdown_timeout_seconds": 45,
        "db_concurrent_session_cap": get_db_session_pool_cap(),
        "batch_tiers_enabled": env_bool("KS_ENABLE_BATCH_TIERS", True),
    }


def get_db_session_pool_cap() -> int:
    """Caps simultaneous DB worker sessions strictly <= 20 across the 80-connection pool."""
    return max(1, min(20, env_int("KS_DB_SESSION_CAP", 16)))


def get_batch_execution_tiers():
    """Returns dynamic 6-Batch execution policy table (Batches 1-6)."""
    from backend.failure_classifier import BATCH_EXECUTION_TIERS
    return BATCH_EXECUTION_TIERS
