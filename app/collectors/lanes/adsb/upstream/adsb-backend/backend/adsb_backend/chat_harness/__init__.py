"""ADS-B chat harness: Class A certified deterministic tools (no LLM, no import-time config).

``try_answer`` returns a ``HarnessAnswer`` or ``None`` (None => caller uses the legacy path).
Integrator notes: ``pool`` is the asyncpg pool (search_path flight_tracking_adsb,public). One
connection is acquired per matched turn (acquire timeout 2 s), one repeatable-read read-only
transaction with ``SET LOCAL statement_timeout = '3s'``, <= 2 data SELECTs, released before return.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Optional

from .classifier import CLASSIFIER_VERSION, classify
from .tools import TOOLS

__all__ = ["try_answer", "HarnessAnswer", "CLASSIFIER_VERSION"]
log = logging.getLogger("adsb.chat_harness")
TURN_TIMEOUT_S = 6.0


@dataclass
class HarnessAnswer:
    text: str
    intent: str
    tool: str
    as_of_utc: datetime
    rows: int
    truncated: bool
    # Long-running answers (Stage 3 long tier): an async-generator factory yielding text chunks, or None as a
    # keep-alive tick while the query runs. ``text`` then holds the opening notice only.
    stream: Optional[Callable[[], AsyncIterator[Optional[str]]]] = None


async def _run(plan, pool, as_of):
    async with pool.acquire(timeout=2) as conn:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            await conn.execute("SET LOCAL statement_timeout = '3s'")
            return await TOOLS[plan.intent](conn, plan, as_of)


async def try_answer(message: str, selected_hex: Optional[str], pool: Any, *, now: Optional[datetime] = None) -> Optional[HarnessAnswer]:
    as_of = now or datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    as_of = as_of.astimezone(timezone.utc)
    try:
        plan = classify(message, selected_hex, as_of)
    except Exception as exc:  # classifier must never break chat
        log.warning("adsb harness classify failed: %s", type(exc).__name__)
        return None
    if plan is None or pool is None:
        return None
    try:
        res = await asyncio.wait_for(_run(plan, pool, as_of), TURN_TIMEOUT_S)
    except Exception as exc:  # includes asyncio.TimeoutError, asyncpg errors; no message text logged
        log.warning("adsb harness intent=%s failed: %s", plan.intent, type(exc).__name__)
        return None
    if res is None:
        return None
    return HarnessAnswer(text=res.text, intent=plan.intent, tool=res.tool, as_of_utc=as_of, rows=res.rows, truncated=res.truncated)
