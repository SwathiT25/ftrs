"""Remote session-introspection guard for split-backend containers (e.g., Night-light backend).

Validates cookies / bearer tokens against the authoritative AccessEngine on the MRS backend
via `GEOINT_AUTH_INTROSPECT_URL` without ever opening `geoint_master.duckdb`.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import threading
import time
from typing import Any, Mapping, Optional

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from .. import sdk
from ..platform.guards import Guard, normalise_path
from .policy import SAFE_METHODS, build_policy_table

logger = logging.getLogger("geoint.access.remote")
_CACHE_TTL_S = 10.0
# If the main backend cannot answer (busy, restarting) a session that was valid a moment ago stays valid for this long, instead of everyone being signed out.
_STALE_GRACE_S = 120.0


class _AuthUnavailable(Exception):
    """The introspection call itself failed (timeout, connection, 5xx). Not the same as 'not signed in'."""


class RemoteAccessGuard:
    """Pure-ASGI guard mirroring AccessGuard using remote session introspection."""

    def __init__(self, app: Any, *, introspect_url: str, policies: Any, enforcing: bool, internal_token: str):
        self.app = app
        self.introspect_url = introspect_url
        self.policies = policies
        self.enforcing = enforcing
        self.internal_token = internal_token
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._client = httpx.Client(timeout=httpx.Timeout(10.0, connect=3.0))

    def _introspect(self, scope: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        hdrs = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        cookie = hdrs.get("cookie", "")
        held = hdrs.get("x-geoint-session", "")
        auth = hdrs.get("authorization", "")
        if not (cookie or held or auth):
            return None
        key = hashlib.sha256(f"{cookie}|{held}|{auth}".encode("utf-8")).hexdigest()
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
        fwd: dict[str, str] = {}
        if cookie:
            fwd["cookie"] = cookie
        if held:
            fwd["x-geoint-session"] = held
        if auth:
            fwd["authorization"] = auth
        if self.internal_token:
            fwd["x-geoint-internal-token"] = self.internal_token
        headers = {"x-geoint-internal-token": self.internal_token} if self.internal_token else {}
        last: Optional[Exception] = None
        for attempt in range(2):
            try:
                r = self._client.post(self.introspect_url, json={"headers": fwd}, headers=headers)
            except Exception as exc:  # noqa: BLE001  (timeout / connection refused while the other backend is busy or restarting)
                last = exc
                time.sleep(0.3)
                continue
            if r.status_code >= 500:
                last = RuntimeError(f"introspection HTTP {r.status_code}")
                time.sleep(0.3)
                continue
            if r.status_code != 200:
                return None                      # a real refusal
            data = r.json()
            if not data.get("authenticated"):
                return None                      # not signed in (ended, expired, unknown)
            with self._lock:
                if len(self._cache) > 2000:
                    self._cache = {k: v for k, v in self._cache.items() if v[0] + _STALE_GRACE_S > now}
                    if len(self._cache) > 2000:
                        self._cache.clear()
                self._cache[key] = (now + _CACHE_TTL_S, data)
            return data
        logger.warning("remote auth introspection unavailable: %s", last)
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] + _STALE_GRACE_S > now:
            return hit[1]                        # valid a moment ago: keep working through the blip
        raise _AuthUnavailable(str(last))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        norm = normalise_path(scope["path"])
        hit = self.policies.match(method, norm)
        if hit is None:
            if not self.enforcing:
                await self.app(scope, receive, send)
                return
            await JSONResponse({"detail": "no_policy", "message": "No access policy is defined for this route"}, status_code=403)(scope, receive, send)
            return
        rule, _ = hit
        spec = rule.spec
        if spec.public:
            await self.app(scope, receive, send)
            return
        try:
            info = await run_in_threadpool(self._introspect, scope)
        except _AuthUnavailable:
            # Not "signed out": the session check could not be done just now. 503 lets the page retry instead of dropping the person to the sign-in screen.
            await JSONResponse({"detail": "auth_unavailable", "message": "Sign-in check is busy, try again in a moment"}, status_code=503, headers={"Cache-Control": "no-store", "Retry-After": "3"})(scope, receive, send)
            return
        if info is None:
            if not self.enforcing:
                await self.app(scope, receive, send)
                return
            await JSONResponse({"detail": "authentication_required", "message": "Authentication required"}, status_code=401, headers={"Cache-Control": "no-store"})(scope, receive, send)
            return
        hdrs = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if info.get("kind") == "user" and method not in SAFE_METHODS:
            sent = hdrs.get("x-geoint-csrf", "")
            want = str(info.get("csrf") or "")
            if not sent or not want or not hmac.compare_digest(sent.encode("utf-8"), want.encode("utf-8")):
                if self.enforcing:
                    await JSONResponse({"detail": "csrf_failed", "message": "Missing or invalid CSRF token"}, status_code=403)(scope, receive, send)
                    return
        perms = frozenset(info.get("permissions") or ())
        needed = spec.permission
        needed_t = () if needed is None else ((needed,) if isinstance(needed, str) else tuple(needed))
        for perm in needed_t:
            if "*" not in perms and perm not in perms:
                if self.enforcing:
                    await JSONResponse({"detail": "permission_denied", "message": "You do not have permission to do this", "permission": perm}, status_code=403)(scope, receive, send)
                    return
        token = sdk.scope.set_scope(
            sdk.scope.Scope(
                actor=str(info.get("actor") or "remote"),
                locations=tuple(info["locations"]) if info.get("locations") is not None else None,
                enforcing=self.enforcing,
                user_id=info.get("subject") if info.get("kind") == "user" else None,
                permissions=perms,
            )
        )
        try:
            await self.app(scope, receive, send)
        finally:
            sdk.scope.reset_scope(token)


def build_remote_guard(runtime: Any, introspect_url: str) -> Guard:
    mode = (os.environ.get("GEOINT_ACCESS_MODE") or getattr(runtime, "access_mode", "enforce")).strip().lower()
    enforcing = mode == "enforce"
    policies = build_policy_table(runtime.manifest.api_prefix, runtime.manifest.route_policies)
    internal_token = os.environ.get("GEOINT_INGEST_CONTROL_TOKEN") or os.environ.get("GEOINT_INGEST_TOKEN") or ""
    return Guard(
        domain_id=runtime.manifest.id,
        scope=runtime.manifest.guard_scope,
        middleware=lambda app: RemoteAccessGuard(app, introspect_url=introspect_url, policies=policies, enforcing=enforcing, internal_token=internal_token),
        include_shared_gis=False,
    )
