from __future__ import annotations

import logging
import random
import time
from typing import Optional

import httpx

logger = logging.getLogger("chirpwire.client")

BASE_URL = "https://chirpwire.net"
SEARCH_PATH = "/native_api/explore/search"
LOAD_MORE_PATH = "/native_api/explore/load_more"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
    "Referer": f"{BASE_URL}/explore",
    "Accept": "application/json, text/javascript, */*; q=0.01",
}

REQUEST_DELAY_SECONDS = 4.0
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 5.0


class ChirpWireError(Exception):
    """Base class for collector errors."""


class BlockedOrUnexpectedResponseError(ChirpWireError):
    """The response wasn't the expected {status, err_code[, html]} JSON shape.

    Could mean the request was blocked (WAF/Cloudflare), a stale session, or
    the platform changed its API. Always treated as a hard failure — never
    silently downgraded to "zero results", so a blocked hashtag is visible in
    the logs rather than looking like a quiet topic.
    """


class ChirpWireClient:
    """Thin, rate-limited HTTP client for ChirpWire's internal explore API.

    Verified in Step 1 of plan.md: plain GET, no CSRF token, works even
    unauthenticated. The cookie is still attached (if provided) as a hedge
    against hashtags that might surface restricted content.
    """

    def __init__(self, cookie: Optional[str] = None, request_delay: float = REQUEST_DELAY_SECONDS):
        headers = dict(DEFAULT_HEADERS)
        if cookie:
            headers["Cookie"] = cookie
        self._client = httpx.Client(base_url=BASE_URL, headers=headers, timeout=30.0)
        self._request_delay = request_delay
        self._first_request = True

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ChirpWireClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def search(self, query: str) -> Optional[str]:
        """Returns the HTML fragment for page 1, or None if there are zero results."""
        return self._call(SEARCH_PATH, {"type": "posts", "q": query})

    def load_more(self, query: str, offset: int) -> Optional[str]:
        """Returns the HTML fragment for the next page, or None once exhausted."""
        return self._call(LOAD_MORE_PATH, {"type": "posts", "q": query, "offset": offset})

    def _throttle(self) -> None:
        if self._first_request:
            self._first_request = False
            return
        time.sleep(self._request_delay)

    def _call(self, path: str, params: dict) -> Optional[str]:
        hashtag = params.get("q")
        last_error: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            self._throttle()
            try:
                response = self._client.get(path, params=params)
            except httpx.TransportError as exc:
                last_error = BlockedOrUnexpectedResponseError(f"Transport error on {path}: {exc}")
                logger.warning(
                    "Transport error on %s (attempt %d/%d): %s", path, attempt, MAX_RETRIES, exc,
                    extra={"hashtag": hashtag},
                )
                self._sleep_backoff(attempt)
                continue

            if response.status_code != 200:
                last_error = BlockedOrUnexpectedResponseError(f"HTTP {response.status_code} from {path}")
                logger.warning(
                    "Unexpected HTTP status %d on %s (attempt %d/%d)",
                    response.status_code, path, attempt, MAX_RETRIES,
                    extra={"hashtag": hashtag},
                )
                self._sleep_backoff(attempt)
                continue

            try:
                data = response.json()
            except ValueError as exc:
                last_error = BlockedOrUnexpectedResponseError(f"Non-JSON response from {path}: {exc}")
                logger.warning(
                    "Non-JSON response on %s (attempt %d/%d) - possible block/challenge page",
                    path, attempt, MAX_RETRIES,
                    extra={"hashtag": hashtag},
                )
                self._sleep_backoff(attempt)
                continue

            if "status" not in data or "err_code" not in data:
                last_error = BlockedOrUnexpectedResponseError(
                    f"Unexpected JSON shape from {path}: keys={list(data.keys())}"
                )
                logger.warning(
                    "Unexpected JSON shape on %s (attempt %d/%d): keys=%s",
                    path, attempt, MAX_RETRIES, list(data.keys()),
                    extra={"hashtag": hashtag},
                )
                self._sleep_backoff(attempt)
                continue

            if data["status"] == 200 and "html" in data:
                return data["html"]

            if data["status"] == 400 and "html" not in data:
                return None  # genuinely zero results for this query

            last_error = BlockedOrUnexpectedResponseError(
                f"Unrecognized response from {path}: status={data.get('status')} err_code={data.get('err_code')}"
            )
            logger.warning(
                "Unrecognized response shape on %s (attempt %d/%d): %s",
                path, attempt, MAX_RETRIES, data,
                extra={"hashtag": hashtag},
            )
            self._sleep_backoff(attempt)

        assert last_error is not None
        raise last_error

    def _sleep_backoff(self, attempt: int) -> None:
        delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)) + random.uniform(0, 1)
        time.sleep(delay)
