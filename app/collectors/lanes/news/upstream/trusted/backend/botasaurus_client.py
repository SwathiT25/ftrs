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
import os
import threading
import requests

BOTASAURUS_SERVICE_URL = os.environ.get("BOTASAURUS_SERVICE_URL", "http://localhost:8802")

_FETCH_SEMAPHORE = threading.Semaphore(1)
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
