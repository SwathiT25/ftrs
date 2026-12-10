from __future__ import annotations

import time
from typing import Any

import httpx

from ...platform.errors import DeliveryError, NotConfigured


class HttpSink:
    """POSTs a batch to the owner's internal ingest endpoint, e.g. {base}/internal/v1/ingest/osm-status."""

    def __init__(self, base_url: str, path: str, token: str, timeout: float = 30.0, transport: "httpx.BaseTransport | None" = None):
        if not base_url:
            raise NotConfigured("INGEST_DELIVERY_BASE_URL is not set: nowhere to deliver to")
        self.url = base_url.rstrip("/") + path
        self.token = token
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def send(self, units: "list[dict[str, Any]]") -> None:
        try:
            r = self._client.post(self.url, json={"units": units}, headers={"authorization": f"Bearer {self.token}"} if self.token else {})
        except httpx.HTTPError as exc:
            raise DeliveryError(f"{self.url}: {exc}") from exc
        if r.status_code >= 500 or r.status_code == 429:
            raise DeliveryError(f"{self.url}: HTTP {r.status_code}")
        if r.status_code >= 400:
            raise DeliveryError(f"{self.url}: refused with HTTP {r.status_code}: {r.text[:200]}")


class HttpAreas:
    """Reads the watched areas from the owner's internal endpoint (GET). This service never opens a database."""

    RETRIES = 6
    RETRY_WAIT = 10.0

    def __init__(self, base_url: str, path: str, token: str, timeout: float = 30.0, transport: "httpx.BaseTransport | None" = None):
        if not base_url:
            raise NotConfigured("INGEST_DELIVERY_BASE_URL is not set: cannot read the watched areas")
        self.url = base_url.rstrip("/") + path
        self.token = token
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def areas(self) -> "list[dict[str, Any]]":
        # the owner may still be starting (a deploy restarts both together): retry a refused connection for ~1 minute before failing the run
        r = None
        for attempt in range(self.RETRIES + 1):
            try:
                r = self._client.get(self.url, headers={"authorization": f"Bearer {self.token}"} if self.token else {})
                break
            except httpx.ConnectError as exc:
                if attempt >= self.RETRIES:
                    raise DeliveryError(f"{self.url}: {exc}") from exc
                time.sleep(self.RETRY_WAIT)
            except httpx.HTTPError as exc:
                raise DeliveryError(f"{self.url}: {exc}") from exc
        if r.status_code != 200:
            raise DeliveryError(f"{self.url}: HTTP {r.status_code}")
        return list(r.json().get("areas", []))


class HttpJson:
    """GET a JSON document from the owner's internal endpoint (what the owner already has, so this service need not read its database)."""

    def __init__(self, base_url: str, path: str, token: str, timeout: float = 120.0, transport: "httpx.BaseTransport | None" = None):
        if not base_url:
            raise NotConfigured("INGEST_DELIVERY_BASE_URL is not set: cannot ask the owner what it already has")
        self.url = base_url.rstrip("/") + path
        self.token = token
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def get(self) -> "dict[str, Any]":
        try:
            r = self._client.get(self.url, headers={"authorization": f"Bearer {self.token}"} if self.token else {})
        except httpx.HTTPError as exc:
            raise DeliveryError(f"{self.url}: {exc}") from exc
        if r.status_code != 200:
            raise DeliveryError(f"{self.url}: HTTP {r.status_code}")
        return dict(r.json())
