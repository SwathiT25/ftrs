"""How the web service asks the collector (`ingestion_service`) to run now / back-fill, and reads its health. The collector may live in another network:
only its address and the control token are needed, and a short timeout keeps a down collector from hanging a page."""
from __future__ import annotations

import os
from typing import Any, Optional

import httpx


class CollectorUnavailable(RuntimeError):
    pass


def _cfg() -> tuple[str, str]:
    url = (os.environ.get("GEOINT_INGEST_CONTROL_URL") or "").rstrip("/")
    token = os.environ.get("GEOINT_INGEST_CONTROL_TOKEN") or ""
    return url, token


def configured() -> bool:
    url, token = _cfg()
    return bool(url and token)


def _call(method: str, path: str, params: Optional[dict[str, Any]] = None, timeout: float = 5.0, transport: "httpx.BaseTransport | None" = None) -> Any:
    url, token = _cfg()
    if not (url and token):
        raise CollectorUnavailable("The OSM collector is not connected (GEOINT_INGEST_CONTROL_URL / GEOINT_INGEST_CONTROL_TOKEN are not set).")
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            r = client.request(method, url + path, params=params, headers={"authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise CollectorUnavailable(f"The OSM collector cannot be reached: {type(exc).__name__}") from exc
    if r.status_code == 401:
        raise CollectorUnavailable("The OSM collector refused the control token.")
    if r.status_code >= 400:
        raise CollectorUnavailable(f"The OSM collector answered HTTP {r.status_code}.")
    return r.json()


def health(**kw: Any) -> dict[str, Any]:
    return _call("GET", "/health/ready", **kw)["feeds"].get("osm_sync", {})


def run_now(**kw: Any) -> dict[str, Any]:
    return _call("POST", "/feeds/osm_sync/run-now", **kw)


def backfill(days: float, quiet: bool = True, **kw: Any) -> dict[str, Any]:
    return _call("POST", "/feeds/osm_sync/backfill", params={"days": days, "quiet": str(quiet).lower()}, **kw)
