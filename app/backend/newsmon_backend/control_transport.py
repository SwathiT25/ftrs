"""KeywordScout calls over the control channel (V.2: the app host has no route to the crawler zone).

When TS_CONTROL_DSN is set (a postgresql:// URL for the app_controller account on the news landing DB), every call that
trusted_source_client would send to WEBSITE_SCRAPER_API is written as one row in control.requests (kind ks_api) and the
answer is read back from the same row. The crawler side's relay (collectors/kit/fortress_collect/control_relay.py) does
the HTTP call with its own KeywordScout account and accepts only the routes in control.KS_API_ROUTES.
The app holds no KeywordScout credential and opens no connection into the crawler zone; it only talks to the landing DB.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

DSN = os.getenv("TS_CONTROL_DSN", "").strip()
POLL_S = 0.15
_local = threading.local()


class ControlError(RuntimeError):
    pass


def enabled() -> bool:
    return bool(DSN)


def _conn():
    import psycopg2
    c = getattr(_local, "conn", None)
    if c is None or c.closed:
        c = psycopg2.connect(DSN, connect_timeout=5, application_name="newsmon-control")
        c.autocommit = True
        _local.conn = c
    return c


def _drop():
    c = getattr(_local, "conn", None)
    _local.conn = None
    try:
        c and c.close()
    except Exception:  # noqa: BLE001
        pass


def call(method: str, path: str, params: dict | None, body: Any, timeout: float) -> tuple[int, Any]:
    """Queue the call, wait for the relay's answer. Returns (http_status, json_or_text). Raises ControlError when the
    relay refused it, failed, or did not answer in time (a still-queued request is cancelled)."""
    timeout = max(1.0, min(float(timeout or 30), 900.0))
    payload = {"method": method.upper(), "path": path, "params": {k: v for k, v in (params or {}).items() if v is not None},
               "body": body, "timeout": timeout}
    try:
        with _conn().cursor() as cur:
            cur.execute("""INSERT INTO control.requests (lane, kind, payload, requested_by, not_after)
                           VALUES ('news', 'ks_api', %s, 'newsmon', now() + make_interval(secs => %s)) RETURNING id""",
                        (json.dumps(payload), timeout + 60))
            rid = cur.fetchone()[0]
    except Exception as exc:  # noqa: BLE001
        _drop()
        raise ControlError(f"control channel unavailable: {type(exc).__name__}") from exc
    deadline = time.monotonic() + timeout + 15
    while time.monotonic() < deadline:
        time.sleep(POLL_S)
        try:
            with _conn().cursor() as cur:
                cur.execute("SELECT status, result, error FROM control.requests WHERE id = %s", (rid,))
                row = cur.fetchone()
        except Exception as exc:  # noqa: BLE001
            _drop()
            raise ControlError(f"control channel lost while waiting: {type(exc).__name__}") from exc
        if row is None:
            raise ControlError("request vanished")
        status, result, error = row
        if status == "done":
            result = json.loads(result) if isinstance(result, str) else (result or {})
            return int(result.get("http_status", 0)), result.get("json", result.get("text"))
        if status in ("failed", "refused", "cancelled"):
            raise ControlError(f"crawler-side relay {status} the call: {error or '-'}")
    try:
        with _conn().cursor() as cur:
            cur.execute("UPDATE control.requests SET status = 'cancelled' WHERE id = %s AND status = 'queued'", (rid,))
    except Exception:  # noqa: BLE001
        _drop()
    raise ControlError("no answer from the crawler-side relay in time (is fc-control-relay running?)")
