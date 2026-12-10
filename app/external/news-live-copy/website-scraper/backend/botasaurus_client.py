"""
botasaurus_client.py
Thin HTTP client for the botasaurus_service container (see
botasaurus_service/ and docker-compose.yml) -- see that service's
server.py docstring for what it's for and why it exists. Mirrors
cloakbrowser_client.py's shape exactly, including the same reason for a
client-side concurrency gate: the service runs a single persistent browser
behind one worker thread, so it can only ever run one /fetch at a time no
matter how many HTTP requests arrive.
"""
import collections
import os
import threading
import requests

BOTASAURUS_SERVICE_URL = os.environ.get("BOTASAURUS_SERVICE_URL", "http://localhost:8802")

class _FairSlot:
    """Single-slot gate that hands the slot to waiters in FIFO order.

    A plain threading.Semaphore lets the releasing thread grab the slot again
    before a waiter wakes ("barging"), so one busy site (e.g. vifindia.org,
    ~20 fetches in a row) starved the other botasaurus-routed sites, which then
    gave up after busy_timeout with "botasaurus_service is busy". Same
    acquire(timeout)/release() interface as the Semaphore it replaces.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._waiters = collections.deque()
        self._busy = False

    def acquire(self, timeout=None) -> bool:
        ev = threading.Event()
        with self._lock:
            if not self._busy and not self._waiters:
                self._busy = True
                return True
            self._waiters.append(ev)
        if ev.wait(timeout):
            return True  # slot was handed to us directly by release()
        with self._lock:
            try:
                self._waiters.remove(ev)
                return False  # timed out and still queued
            except ValueError:
                return True  # release() handed us the slot just as we timed out

    def release(self) -> None:
        with self._lock:
            if self._waiters:
                self._waiters.popleft().set()  # hand over; _busy stays True
            else:
                self._busy = False


_FETCH_SEMAPHORE = _FairSlot()
_BUSY_ACQUIRE_TIMEOUT = 2.0


def fetch(url: str, wait_seconds: float = 5.0, include_screenshot: bool = False,
          include_html: bool = True, busy_timeout: float = _BUSY_ACQUIRE_TIMEOUT) -> dict:
    """Raises RuntimeError if the service is already busy with another fetch
    within busy_timeout -- callers should treat that the same as any other
    transient fetch failure (fall through to whatever the next fallback is),
    not retry in a tight loop."""
    if not _FETCH_SEMAPHORE.acquire(timeout=busy_timeout):
        raise RuntimeError("botasaurus_service is busy with another fetch -- skipping rather than queueing")
    try:
        resp = requests.post(
            f"{BOTASAURUS_SERVICE_URL}/fetch",
            json={
                "url": url,
                "wait_seconds": wait_seconds,
                "include_screenshot": include_screenshot,
                "include_html": include_html,
            },
            timeout=100,
        )
        resp.raise_for_status()
        return resp.json()
    finally:
        _FETCH_SEMAPHORE.release()


def health() -> dict:
    resp = requests.get(f"{BOTASAURUS_SERVICE_URL}/health", timeout=10)
    resp.raise_for_status()
    return resp.json()
