"""Lazy singleton asyncpg pool for the restricted ``adsb_chat_reader`` role (ADSB_HARNESS_DATABASE_URL)."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Optional

log = logging.getLogger("adsb.chat_harness.reader_pool")

_pool = None
_lock: Optional[asyncio.Lock] = None
_failed_at = 0.0
_logged = False
RETRY_AFTER_S = 30.0


async def get_reader_pool():
    """Return the pool, or None when the DSN is unset/unreachable (logged once; retried after 30 s)."""
    global _pool, _lock, _failed_at, _logged
    if _pool is not None:
        return _pool
    dsn = os.getenv("ADSB_HARNESS_DATABASE_URL")
    if not dsn:
        if not _logged:
            log.warning("adsb reader pool: ADSB_HARNESS_DATABASE_URL not set; NL2SQL disabled")
            _logged = True
        return None
    if _failed_at and time.monotonic() - _failed_at < RETRY_AFTER_S:
        return None
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if _pool is not None:
            return _pool
        try:
            import asyncpg

            _pool = await asyncio.wait_for(
                asyncpg.create_pool(dsn, min_size=1, max_size=4, command_timeout=6,
                                    server_settings={"search_path": "adsb_chat", "application_name": "adsb_chat_reader"}),
                timeout=5,
            )
            _failed_at = 0.0
            log.info("adsb reader pool ready")
        except Exception as exc:  # never include the DSN or driver message (may carry host/user)
            _failed_at = time.monotonic()
            if not _logged:
                log.warning("adsb reader pool unavailable: %s", type(exc).__name__)
                _logged = True
            _pool = None
    return _pool


async def close_reader_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
