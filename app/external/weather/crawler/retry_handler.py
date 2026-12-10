import time
from typing import Callable, TypeVar
import requests

T = TypeVar("T")


def retry_call(
    fn: Callable[[], T],
    retries: int = 3,
    backoff_seconds: float = 1.5,
    on_retry: Callable[[int, Exception], None] | None = None,
) -> T:
    """Execute fn() with exponential backoff on transient request/network errors."""
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return fn()
        except (requests.RequestException, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt >= retries:
                break
            if on_retry is not None:
                on_retry(attempt, exc)
            time.sleep(backoff_seconds * (2 ** (attempt - 1)))
    assert last_exc is not None
    raise last_exc
