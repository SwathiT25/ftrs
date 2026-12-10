from __future__ import annotations

import time
from typing import Callable, TypeVar

T = TypeVar("T")


def backoff_delays(attempts: int, base: float, cap: float) -> list[float]:
    """Delays between attempts: base, 2*base, 4*base ... capped (attempts-1 waits)."""
    return [min(cap, base * (2 ** i)) for i in range(max(0, attempts - 1))]


def retry_call(fn: Callable[[], T], attempts: int, base: float, cap: float, sleep: Callable[[float], None] = time.sleep,
               retry_on: tuple = (Exception,)) -> T:
    """Call fn up to `attempts` times with bounded exponential backoff; re-raises the last error. Day-long retry = a large cap and attempts."""
    delays = backoff_delays(attempts, base, cap)
    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            return fn()
        except retry_on as exc:  # noqa: PERF203
            last = exc
            if i < len(delays):
                sleep(delays[i])
    assert last is not None
    raise last
