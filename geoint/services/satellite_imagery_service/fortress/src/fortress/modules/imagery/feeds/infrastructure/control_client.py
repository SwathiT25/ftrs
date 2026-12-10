"""How the web service talks to the ingestion container's control API (every feed: list, run, back-fill, pause, cancel, runs, dead letters).

The container may live on another network: only its address and the control token are needed. The token stays on the servers; a short timeout keeps a
down container from hanging a page; every failure becomes one plain sentence.
"""
from __future__ import annotations

import os
from typing import Any, Optional

import httpx


class IngestionUnavailable(RuntimeError):
    pass


class IngestionRefused(RuntimeError):
    """The container understood and said no (unknown feed, bad option, not configured, ...): `status` and the reason are passed to the caller."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def configured() -> bool:
    return bool((os.environ.get("GEOINT_INGEST_CONTROL_URL") or "").strip() and (os.environ.get("GEOINT_INGEST_CONTROL_TOKEN") or "").strip())


def call(method: str, path: str, *, json: Any = None, params: Optional[dict[str, Any]] = None, actor: str = "", timeout: float = 8.0,
         transport: "httpx.BaseTransport | None" = None) -> Any:
    url = (os.environ.get("GEOINT_INGEST_CONTROL_URL") or "").rstrip("/")
    token = os.environ.get("GEOINT_INGEST_CONTROL_TOKEN") or ""
    if not (url and token):
        raise IngestionUnavailable("The ingestion service is not connected (GEOINT_INGEST_CONTROL_URL / GEOINT_INGEST_CONTROL_TOKEN are not set).")
    headers = {"authorization": f"Bearer {token}"}
    if actor:
        headers["x-requested-by"] = actor[:120]
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            r = client.request(method, url + path, json=json, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise IngestionUnavailable(f"The ingestion service cannot be reached: {type(exc).__name__}") from exc
    if r.status_code == 401:
        raise IngestionUnavailable("The ingestion service refused the control token.")
    if r.status_code == 502:                        # the collector is fine; OpenStreetMap did not answer it. Say that, not "the service is unavailable".
        try:
            detail = str(r.json().get("detail", ""))[:300]
        except ValueError:
            detail = ""
        raise IngestionRefused(502, detail or "OpenStreetMap did not answer. Try again in a moment.")
    if r.status_code >= 500:
        raise IngestionUnavailable(f"The ingestion service answered HTTP {r.status_code}.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text[:200])
        except ValueError:
            detail = r.text[:200]
        raise IngestionRefused(r.status_code, str(detail))
    return r.json()
