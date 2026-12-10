"""The access guard: a pure-ASGI middleware (streaming/SSE safe) that authenticates and authorises requests.

Evaluation order for a request inside the guard's scope:

  IP allow-list -> credentials (session cookie / service token) -> policy lookup (deny by default) ->
  restricted-session check -> CSRF (cookie auth, unsafe methods) -> Origin check -> permissions ->
  step-up -> region rule (404 on out-of-scope ids, with the handler's own "not found" body).

``shadow`` mode evaluates everything and logs ``WOULD_DENY`` but never blocks and never narrows data
(``Scope.enforcing`` is False). ``enforce`` blocks. The principal is exposed to handlers/engines through
``request.state`` and the neutral ``sdk.scope`` context variable (also visible inside the mounted /rag app).
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any, Callable, Mapping, Optional

from starlette.concurrency import run_in_threadpool

from .. import sdk
from ..platform.guards import normalise_path
from .errors import AccessError
from .models import Principal
from .policy import SAFE_METHODS, PolicyTable
from .util import client_ip, in_future, ip_in, parse_cidrs

logger = logging.getLogger("geoint.access.guard")

CSRF_HEADER = b"x-geoint-csrf"


@dataclass
class Decision:
    allow: bool
    status: int = 200
    code: str = ""
    detail: Any = None
    extra: Optional[dict[str, Any]] = None
    principal: Optional[Principal] = None
    rule_note: str = ""


def _header(scope: Mapping[str, Any], name: bytes) -> Optional[str]:
    for k, v in scope.get("headers", []):
        if k == name:
            return v.decode("latin-1")
    return None


_HARDENING_HEADERS = ((b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"))


def _with_security_headers(send):
    """Add the baseline hardening headers to every response the guard lets through (never overriding a handler's own)."""

    async def wrapped(message):
        if message["type"] == "http.response.start":
            headers = list(message.get("headers", []))
            present = {k.lower() for k, _ in headers}
            for name, value in _HARDENING_HEADERS:
                if name not in present:
                    headers.append((name, value))
            message = {**message, "headers": headers}
        await send(message)

    return wrapped


class AccessGuard:
    def __init__(self, app, engine: "Any"):
        self.app = app
        self.engine = engine
        self._seen_denials: dict[tuple, float] = {}

    # ----------------------------------------------------------------------------------------- ASGI
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        path = scope["path"]
        decision = await run_in_threadpool(self._decide, scope, method, path)
        if not decision.allow:
            await self._respond(decision)(scope, receive, _with_security_headers(send))
            return
        p = decision.principal
        scope.setdefault("state", {})["geoint_principal"] = p
        token = None
        if p is not None:
            token = sdk.scope.set_scope(sdk.scope.Scope(
                actor=p.actor, locations=p.locations, enforcing=self.engine.settings.enforcing, user_id=p.subject if p.kind == "user" else None,
                permissions=frozenset(p.permissions)))
        try:
            await self.app(scope, receive, _with_security_headers(send))
        finally:
            if token is not None:
                sdk.scope.reset_scope(token)

    # ----------------------------------------------------------------------------------------- decision
    def _decide(self, scope: Mapping[str, Any], method: str, path: str) -> Decision:
        eng = self.engine
        settings = eng.settings
        ip = client_ip(scope, eng.trusted_proxies)
        norm = normalise_path(path)

        verdict = self._evaluate(scope, method, norm, ip)
        if verdict.allow:
            return verdict
        # shadow mode: record what enforcement WOULD have done, but let the request through unrestricted
        if not settings.enforcing:
            self._log_would_deny(verdict, method, norm, ip)
            p = verdict.principal
            return Decision(True, principal=p)
        self._maybe_audit_denial(verdict, method, norm, ip)
        return verdict

    def _evaluate(self, scope: Mapping[str, Any], method: str, norm: str, ip: Optional[str]) -> Decision:
        eng = self.engine
        s = eng.settings
        if s.ip_allowlist and not ip_in(ip, eng.allowlist_networks):
            return Decision(False, 403, "ip_not_allowed", "Access from this network is not permitted")

        principal = self._credentials(scope, ip)
        hit = eng.policies.match(method, norm)
        if hit is None:
            return Decision(False, 403, "no_policy", "No access policy is defined for this route", principal=principal)
        rule, params = hit
        spec = rule.spec
        if spec.public:
            return Decision(True, principal=principal)
        if principal is None:
            return Decision(False, 401, "authentication_required", "Authentication required")
        if principal.restricted and not spec.restricted_ok:
            return Decision(False, 403, "restricted_session", "Complete the required account step first",
                            {"restricted": principal.restricted}, principal)
        if principal.kind == "user" and method not in SAFE_METHODS and not spec.public:
            sent = _header(scope, CSRF_HEADER)
            if not sent or not principal.csrf or not eng.csrf_equal(sent, principal.csrf):
                return Decision(False, 403, "csrf_failed", "Missing or invalid CSRF token", principal=principal)
            origin_problem = self._origin_problem(scope)
            if origin_problem:
                if s.origin_check == "enforce":
                    return Decision(False, 403, "origin_not_allowed", "Cross-origin request refused", principal=principal)
                logger.warning("Origin check (warn): %s for %s %s", origin_problem, method, norm)
        needed = spec.permission
        needed_t = () if needed is None else ((needed,) if isinstance(needed, str) else tuple(needed))
        for perm in needed_t:
            if not principal.can(perm):
                return Decision(False, 403, "permission_denied", "You do not have permission to do this",
                                {"permission": perm}, principal)
        if spec.roles_any and not principal.roles.intersection(spec.roles_any):
            return Decision(False, 403, "role_denied", "This action is limited to administrators", principal=principal)
        if spec.step_up and principal.kind == "user" and eng.settings.step_up_minutes > 0:
            if not principal.step_up_until or not in_future(principal.step_up_until, now=eng.service._now()):
                return Decision(False, 401, "step_up_required", "Re-authentication required for this action", principal=principal)
        if spec.region:
            kind, _, param = spec.region.partition(":")
            resolver = eng.region_resolvers.get(kind)
            raw = params.get(param)
            if resolver is not None and raw is not None and principal.locations is not None:
                try:
                    loc = resolver(raw)
                except Exception:  # a resolver failure must never open access
                    logger.exception("region resolver %s failed", kind)
                    return Decision(False, 503, "region_check_unavailable", "Access check unavailable; try again", principal=principal)
                if loc is not None and not principal.sees_location(loc):
                    return Decision(False, 404, "not_found", spec.not_found, principal=principal)
        return Decision(True, principal=principal)

    # ----------------------------------------------------------------------------------------- helpers
    def _credentials(self, scope: Mapping[str, Any], ip: Optional[str]) -> Optional[Principal]:
        eng = self.engine
        cookie_header = _header(scope, b"cookie")
        if cookie_header:
            try:
                jar = SimpleCookie()
                jar.load(cookie_header)
            except Exception:
                jar = {}
            for name in eng.cookie_names:
                morsel = jar.get(name)
                if morsel is not None:
                    p = eng.service.authenticate_session(morsel.value, ip=ip)
                    if p is not None:
                        return p
        # A GeoInt framed by another site over plain http cannot keep a cookie: the page sends the session token it holds in a header instead.
        # It is the very same session (same checks, idle/absolute limits, revocation when SNSF signs out), only carried differently.
        held = _header(scope, b"x-geoint-session")
        if held and eng.service.sso_settings.enabled and eng.service.sso_settings.mode == "production":
            p = eng.service.authenticate_session(held.strip(), ip=ip)
            if p is not None:
                return p
        return None

    def _origin_problem(self, scope: Mapping[str, Any]) -> Optional[str]:
        origin = _header(scope, b"origin")
        if not origin or origin == "null":
            return None if origin is None else "opaque origin"
        allowed = self.engine.allowed_origins(scope)
        return None if origin.rstrip("/").lower() in allowed else f"origin {origin!r} not allowed"

    def _log_would_deny(self, d: Decision, method: str, path: str, ip: Optional[str]) -> None:
        who = d.principal.actor if d.principal else "anonymous"
        logger.warning("WOULD_DENY %s %s %s -> %s %s (%s)", who, method, path, d.status, d.code, (d.extra or {}).get("permission", ""))

    def _maybe_audit_denial(self, d: Decision, method: str, path: str, ip: Optional[str]) -> None:
        """Audit authenticated denials (rate-limited per actor/code/path); anonymous 401s are never written (DoS)."""
        if d.principal is None or d.code in {"authentication_required"}:
            return
        key = (d.principal.subject, d.code, method, path)
        now = time.monotonic()
        if now - self._seen_denials.get(key, 0.0) < 60:
            return
        if len(self._seen_denials) > 5000:
            self._seen_denials.clear()
        self._seen_denials[key] = now
        try:
            self.engine.service.audit.append(
                actor=d.principal.actor, action=f"access.denied.{d.code}", resource_type="route", resource_id=f"{method} {path}"[:200],
                outcome="denied", details=d.extra, ip=ip, user_id=d.principal.subject if d.principal.kind == "user" else None)
        except Exception:  # auditing must never turn a denial into a 500
            logger.exception("could not audit denial")

    @staticmethod
    def _respond(d: Decision):
        """Build the response with Starlette's JSONResponse -- the same class FastAPI's HTTPException handler uses -- so a
        guard 404 is byte-identical to a handler 404 (same compact JSON, same headers). No oracle for 'exists but hidden'."""
        from starlette.responses import JSONResponse

        if d.code == "not_found":
            return JSONResponse({"detail": d.detail}, status_code=404)
        body: dict[str, Any] = {"detail": d.code, "message": d.detail}
        if d.extra:
            body.update(d.extra)
        headers = {"Cache-Control": "no-store"}
        if d.code == "authentication_required":
            headers["WWW-Authenticate"] = 'Cookie realm="geoint"'
        return JSONResponse(body, status_code=d.status, headers=headers)
