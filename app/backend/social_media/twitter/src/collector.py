"""
collector.py
------------
Thin, reusable client around the EnsembleData API.

Design goal: nothing in here is specific to "User Tweets". `call_endpoint()`
takes an endpoint key (looked up in config.ENDPOINTS) and a target value
(username, numeric id, tweet id, ...) and handles:

    - building the request
    - retrying with exponential backoff on transient failures
    - classifying errors (invalid user, private/suspended, quota, timeout, http)
    - pagination (if the endpoint defines a cursor_param)
    - a fixed inter-request delay to respect rate limits

so that adding a brand-new EnsembleData Twitter endpoint later (Post Info,
Followers, etc.) is just a config entry + a call to call_endpoint().
"""

import time
import json
from typing import Any, Optional

import requests

from config import (
    API_ROOT,
    ENDPOINTS,
    ENSEMBLEDATA_TOKEN,
    MAX_RETRIES,
    BACKOFF_BASE_SECONDS,
    BACKOFF_MAX_SECONDS,
    REQUEST_DELAY_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    MAX_PAGES_PER_USER,
)
from logger import get_logger

log = get_logger(__name__)


# --------------------------------------------------------------------------
# Custom exceptions — let callers (main.py) branch on *why* a call failed
# --------------------------------------------------------------------------
class EnsembleDataError(Exception):
    """Base class for all EnsembleData API errors."""


class InvalidUsernameError(EnsembleDataError):
    """The username does not exist."""


class PrivateOrSuspendedError(EnsembleDataError):
    """The account is private, suspended, or otherwise inaccessible."""


class QuotaExceededError(EnsembleDataError):
    """API credits/quota have been exhausted."""


class NetworkTimeoutError(EnsembleDataError):
    """Request timed out."""


class HTTPError(EnsembleDataError):
    """Any other non-2xx HTTP response."""


# --------------------------------------------------------------------------
# Core single-request helper (with retry + backoff)
# --------------------------------------------------------------------------
def _single_request(url: str, params: dict) -> dict:
    """
    Perform one GET request with exponential-backoff retries.
    Raises one of the EnsembleDataError subclasses on failure.
    Returns the parsed JSON body on success.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            response = requests.get(
                url, params=params, timeout=REQUEST_TIMEOUT_SECONDS
            )
        except requests.exceptions.Timeout:
            log.warning("Timeout on attempt %s/%s for %s", attempt, MAX_RETRIES, url)
            if attempt >= MAX_RETRIES:
                raise NetworkTimeoutError(f"Request to {url} timed out repeatedly")
            _sleep_backoff(attempt)
            continue
        except requests.exceptions.RequestException as exc:
            log.warning(
                "Network error on attempt %s/%s for %s: %s",
                attempt, MAX_RETRIES, url, exc,
            )
            if attempt >= MAX_RETRIES:
                raise HTTPError(f"Network error calling {url}: {exc}")
            _sleep_backoff(attempt)
            continue

        # --- Status-code based classification ---------------------------
        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                raise HTTPError(f"Non-JSON 200 response from {url}: {response.text[:200]}")

        if response.status_code == 429:
            # Rate limit / quota exceeded. Respect Retry-After if present,
            # otherwise fall back to exponential backoff.
            retry_after = response.headers.get("Retry-After")
            log.warning(
                "429 rate-limited on attempt %s/%s for %s (Retry-After=%s)",
                attempt, MAX_RETRIES, url, retry_after,
            )
            if attempt >= MAX_RETRIES:
                raise QuotaExceededError(
                    "API quota/rate limit exceeded and retries exhausted"
                )
            wait = float(retry_after) if retry_after else _backoff_seconds(attempt)
            time.sleep(min(wait, BACKOFF_MAX_SECONDS))
            continue

        if response.status_code in (401, 403):
            # Could be an invalid token OR a suspended/private account
            # depending on the payload; let the caller inspect the body.
            body = _safe_json(response)
            message = str(body).lower() if body else response.text.lower()
            if "suspend" in message or "private" in message or "protected" in message:
                raise PrivateOrSuspendedError(
                    f"Account appears private/suspended (HTTP {response.status_code})"
                )
            raise HTTPError(
                f"HTTP {response.status_code} from {url}: check API token / permissions"
            )

        if response.status_code == 404:
            raise InvalidUsernameError(f"Not found (HTTP 404) for request to {url}")

        if response.status_code >= 500:
            log.warning(
                "Server error %s on attempt %s/%s for %s",
                response.status_code, attempt, MAX_RETRIES, url,
            )
            if attempt >= MAX_RETRIES:
                raise HTTPError(
                    f"Server error {response.status_code} from {url} after retries"
                )
            _sleep_backoff(attempt)
            continue

        # Any other non-2xx status
        raise HTTPError(f"Unexpected HTTP {response.status_code} from {url}: {response.text[:200]}")


def _safe_json(response: requests.Response) -> Optional[dict]:
    try:
        return response.json()
    except ValueError:
        return None


def _backoff_seconds(attempt: int) -> float:
    return min(BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)), BACKOFF_MAX_SECONDS)


def _sleep_backoff(attempt: int) -> None:
    wait = _backoff_seconds(attempt)
    log.info("Backing off for %.1fs before retry #%s", wait, attempt + 1)
    time.sleep(wait)


# --------------------------------------------------------------------------
# Public, reusable, generic endpoint caller
# --------------------------------------------------------------------------
def call_endpoint(
    endpoint_key: str,
    target: Any,
    extra_params: Optional[dict] = None,
) -> dict:
    """
    Call a *single page* of a configured EnsembleData endpoint.

    endpoint_key: key into config.ENDPOINTS, e.g. "user_info", "user_tweets"
    target: the value for that endpoint's target_param (username, id, ...)
    extra_params: any additional query params (e.g. {"cursor": "..."})

    Returns the raw parsed JSON response.
    """
    if endpoint_key not in ENDPOINTS:
        raise ValueError(f"Unknown endpoint key '{endpoint_key}'. "
                          f"Add it to config.ENDPOINTS first.")

    if not ENSEMBLEDATA_TOKEN:
        raise EnsembleDataError(
            "ENSEMBLEDATA_TOKEN is not set. Add it to your .env file."
        )

    spec = ENDPOINTS[endpoint_key]
    url = f"{API_ROOT}{spec['path']}"

    params = {spec["target_param"]: target, "token": ENSEMBLEDATA_TOKEN}
    if extra_params:
        params.update(extra_params)

    log.debug("Calling %s with params=%s", url, {k: v for k, v in params.items() if k != "token"})
    return _single_request(url, params)


def call_endpoint_paginated(
    endpoint_key: str,
    target: Any,
    max_pages: int = MAX_PAGES_PER_USER,
):
    """
    Generator that yields one raw JSON page at a time for endpoints that
    support pagination (i.e. have a cursor_param configured). For
    non-paginated endpoints it just yields a single page.

    Handles the inter-request delay between pages to respect rate limits.
    """
    spec = ENDPOINTS[endpoint_key]
    cursor_param = spec.get("cursor_param")

    cursor = None
    page_number = 0

    while True:
        page_number += 1
        extra = {}
        if cursor_param and cursor:
            extra[cursor_param] = cursor

        page = call_endpoint(endpoint_key, target, extra_params=extra)
        yield page

        if not cursor_param:
            # This endpoint doesn't paginate at all.
            break

        cursor = _extract_cursor(page)
        if not cursor:
            log.debug("No further cursor returned; stopping pagination for %s", target)
            break

        if page_number >= max_pages:
            log.warning(
                "Reached MAX_PAGES_PER_USER (%s) for target=%s; stopping pagination "
                "to avoid runaway loops.", max_pages, target,
            )
            break

        time.sleep(REQUEST_DELAY_SECONDS)


def _extract_cursor(page: dict) -> Optional[str]:
    """
    EnsembleData responses typically nest a next-page cursor either at the
    top level or inside a "next" / "pagination_token" style field. We check
    a handful of common locations defensively so this keeps working even
    if the exact shape differs slightly by endpoint/version.
    """
    if not isinstance(page, dict):
        return None

    for key in ("next_cursor", "cursor", "next", "pagination_token"):
        value = page.get(key)
        if value:
            return value

    # Some EnsembleData endpoints wrap the cursor inside a "data" envelope.
    data = page.get("data")
    if isinstance(data, dict):
        for key in ("next_cursor", "cursor", "next", "pagination_token"):
            value = data.get(key)
            if value:
                return value

    return None
