"""Public (login/session/reset) HTTP routes of a module's access domain.

Mounted at ``<module prefix>/access`` (Fortress_SICD: ``/fortress/access``), which nginx already proxies, so no
proxy change is needed. Handlers are plain ``def`` (run in the threadpool: scrypt and DB work are blocking).
"""
from __future__ import annotations

import functools
import logging
import os
import re
import traceback
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from ..sdk import current as current_runtime
from .errors import AccessError, AuthenticationRequired
from .models import Principal
from .util import client_ip, ip_in

logger = logging.getLogger("geoint.access")

_ASSET_EXT = {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".ico": "image/x-icon",
              ".webp": "image/webp", ".woff2": "font/woff2"}
_ASSET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")


def api(fn: Callable) -> Callable:
    """Translate AccessError into the engine's JSON error shape (with Retry-After for throttling)."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except AccessError as exc:
            body: dict[str, Any] = {"detail": exc.code, "message": str(exc)}
            body.update({k: v for k, v in exc.extra.items()})
            headers = {"Cache-Control": "no-store"}
            if "retry_after" in exc.extra:
                headers["Retry-After"] = str(int(exc.extra["retry_after"]))
            return JSONResponse(body, status_code=exc.status, headers=headers)

    return wrapper


def principal_of(request: Request) -> Optional[Principal]:
    return request.scope.get("state", {}).get("geoint_principal")


def require_principal(request: Request) -> Principal:
    p = principal_of(request)
    if p is None:
        raise AuthenticationRequired("Authentication required")
    return p


def ip_of(engine, request: Request) -> Optional[str]:
    return client_ip(request.scope, engine.trusted_proxies)


def _is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https" or request.url.scheme == "https"


def cross_site(request: Request) -> bool:
    """GeoInt runs inside a page of ANOTHER site (SNSF on a different host) and is served over HTTPS: its cookies must then be
    SameSite=None; Secure; Partitioned or the browser will not send them from inside the frame. Off unless GEOINT_COOKIE_CROSS_SITE=true."""
    return os.environ.get("GEOINT_COOKIE_CROSS_SITE", "").strip().lower() in ("1", "true", "yes") and _is_https(request)


def _raw_cookie(response: Response, name: str, value: str, *, path: str, max_age: Optional[int] = None) -> None:
    attrs = [f"{name}={value}", f"Path={path}", "HttpOnly", "Secure", "SameSite=None", "Partitioned"]
    if max_age is not None:
        attrs.insert(2, f"Max-Age={max_age}")
    response.headers.append("set-cookie", "; ".join(attrs))


def set_cookie_for_frame(request: Request, response: Response, name: str, value: str, *, path: str, max_age: Optional[int] = None) -> None:
    if cross_site(request):
        _raw_cookie(response, name, value, path=path, max_age=max_age)
    else:
        response.set_cookie(name, value, max_age=max_age, httponly=True, secure=_is_https(request), samesite="lax", path=path)


def set_session_cookie(engine, request: Request, response: Response, token: str) -> None:
    secure = _is_https(request)
    name = engine.cookie_names[0] if secure else engine.cookie_names[1]
    # A browser session cookie (no Max-Age): closing the browser ends the session; the server enforces idle/absolute limits.
    set_cookie_for_frame(request, response, name, token, path="/")
    other = engine.cookie_names[1] if secure else engine.cookie_names[0]
    response.delete_cookie(other, path="/", secure=not secure)


def clear_session_cookies(engine, response: Response) -> None:
    response.delete_cookie(engine.cookie_names[0], path="/", secure=True, httponly=True, samesite="lax")
    response.delete_cookie(engine.cookie_names[1], path="/", httponly=True, samesite="lax")


# ----------------------------------------------------------------------------------------------- bodies
class LoginBody(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


class SsoLoginBody(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=1024)


class SsoCompleteBody(BaseModel):
    code: str = Field(max_length=200)
    state: str = Field(max_length=200)
    bind: str = Field(max_length=100)


class ChangePasswordBody(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)


class TokenPasswordBody(BaseModel):
    token: str = Field(max_length=300)
    password: str = Field(max_length=1024)


class ResetRequestBody(BaseModel):
    email: str = Field(max_length=320)


class StepUpBody(BaseModel):
    password: Optional[str] = Field(default=None, max_length=1024)


def build_router(engine) -> APIRouter:
    svc = engine.service
    prefix = f"{engine.manifest.api_prefix.rstrip('/')}/access"
    router = APIRouter(prefix=prefix, tags=["access"])

    def anonymous_info() -> dict[str, Any]:
        info = current_runtime().public_info()
        return {"authenticated": False, "mode": engine.settings.mode, "selfServiceReset": engine.settings.reset.self_service,
                "customer": None if info is None else {"id": info.id, "displayName": info.display_name, "branding": info.branding,
                                                        "terminology": info.terminology, "features": info.features},
                "passwordMinLength": engine.settings.password.min_length, "sso": svc.sso_info()}

    @router.get("/session")
    @api
    def session(request: Request):
        p = principal_of(request)
        body = engine.session_manifest(p) if p else anonymous_info()
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @router.post("/login")
    @api
    def login(body: LoginBody, request: Request):
        out = svc.login(body.email, body.password, ip=ip_of(engine, request), user_agent=request.headers.get("user-agent"))
        payload: dict[str, Any] = {"status": out.status}
        principal = None
        if out.session_token:
            principal = svc.authenticate_session(out.session_token, ip=ip_of(engine, request))
            payload.update(engine.session_manifest(principal))
        # NOTE: build the response only after the payload is complete (JSONResponse encodes its body immediately)
        resp = JSONResponse(payload, headers={"Cache-Control": "no-store"})
        if out.session_token:
            set_session_cookie(engine, request, resp, out.session_token)
        return resp

    @router.post("/sso/login")
    @api
    def sso_login(body: SsoLoginBody, request: Request):
        """Sign in with an SNSF username and password (development mode): the password is checked by SNSF, never stored here."""
        out = svc.sso_login(body.username, body.password, ip=ip_of(engine, request), user_agent=request.headers.get("user-agent"))
        payload: dict[str, Any] = {"status": out.status}
        if out.session_token:
            principal = svc.authenticate_session(out.session_token, ip=ip_of(engine, request))
            payload.update(engine.session_manifest(principal))
        resp = JSONResponse(payload, headers={"Cache-Control": "no-store"})
        if out.session_token:
            set_session_cookie(engine, request, resp, out.session_token)
        return resp

    SSO_TX_COOKIE = "geoint_sso_tx"
    sso_cookie_path = f"{prefix}/sso"

    def public_origin(request: Request) -> str:
        """GeoInt's own address as the browser sees it: GEOINT_SSO_PUBLIC_URL if an operator pinned it, otherwise taken from the request
        (X-Forwarded-Host/Proto are believed only from a trusted proxy such as GeoInt's own frontend). Nothing is hard-coded, so the same
        build runs on any server; SNSF only accepts the callback of the GeoInt address it was given."""
        if svc.sso_settings.public_url:
            return svc.sso_settings.public_url
        peer = (request.scope.get("client") or (None, None))[0]
        trusted = bool(peer) and ip_in(peer, engine.trusted_proxies)
        host = (request.headers.get("x-forwarded-host") if trusted else None) or request.headers.get("host", "")
        proto = (request.headers.get("x-forwarded-proto", "").split(",")[0].strip() if trusted else "") or request.url.scheme
        host = host.split(",")[0].strip()
        if not host or not re.fullmatch(r"[A-Za-z0-9.\-\[\]:_]+", host):
            raise AuthenticationRequired("the address of this site could not be determined")
        return f"{proto if proto in ('http', 'https') else 'http'}://{host}"

    def sso_redirect_uri(request: Request) -> str:
        return f"{public_origin(request)}{prefix}/sso/callback"

    @router.get("/sso/start")
    @api
    def sso_start(request: Request):
        """Production: send the browser to SNSF to sign in; remember this attempt (state + PKCE verifier) in a signed, HttpOnly cookie."""
        bind = request.query_params.get("bind", "")
        if bind:             # a GeoInt framed by another site over http: no cookie, the page keeps the secret (see sso_begin_bound)
            url = svc.sso_begin_bound(sso_redirect_uri(request), request.query_params.get("snsf", ""), bind)
            return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})
        url, cookie = svc.sso_begin(sso_redirect_uri(request), request.query_params.get("snsf", ""))
        resp = RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})
        set_cookie_for_frame(request, resp, SSO_TX_COOKIE, cookie, path=sso_cookie_path, max_age=600)
        return resp

    @router.get("/sso/callback")
    def sso_callback(request: Request, code: str = "", state: str = ""):
        """Production: SNSF sends the person back here with a one-time code. Success -> session cookie and into the app; anything else -> the sign-in page with a reason."""
        def leave(target: str) -> RedirectResponse:
            r = RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})
            r.delete_cookie(SSO_TX_COOKIE, path=sso_cookie_path)
            return r

        if state.startswith("b.") and code and len(code) <= 200 and len(state) <= 200 and re.fullmatch(r"[A-Za-z0-9_.-]+", state + code):
            # a bound attempt: the page finishes it (POST /sso/complete) with the secret only it holds
            return RedirectResponse(f"/#sso_cb={code}~{state}", status_code=303, headers={"Cache-Control": "no-store"})
        try:
            out = svc.sso_finish(code, state, request.cookies.get(SSO_TX_COOKIE, ""), sso_redirect_uri(request), ip=ip_of(engine, request),
                                 user_agent=request.headers.get("user-agent"))
        except AccessError as exc:
            print(f"SNSF sign-in callback refused: {exc.code}: {exc}", flush=True)
            reason = {"pending_approval": "pending_approval", "access_denied": "access_denied", "account_disabled": "account_disabled",
                      "sso_unavailable": "unavailable", "too_many_attempts": "too_many"}.get(exc.code, "failed")
            return leave(f"/?sso_error={reason}")
        except Exception:      # noqa: BLE001 - never show a raw error page in the middle of a sign-in; the cause goes to the log
            logger.exception("SNSF sign-in callback failed")
            traceback.print_exc()          # the app's logging may not show this logger; stderr always reaches `docker logs`
            return leave("/?sso_error=failed")
        resp = leave("/#sso=1")
        set_session_cookie(engine, request, resp, out.session_token)
        return resp

    @router.post("/sso/complete")
    @api
    def sso_complete(body: SsoCompleteBody, request: Request):
        """A framed page returns the SNSF code + state with its secret. The answer carries the session token (the page keeps it; no cookie)."""
        out = svc.sso_finish_bound(body.code, body.state, body.bind, sso_redirect_uri(request), ip=ip_of(engine, request),
                                   user_agent=request.headers.get("user-agent"))
        principal = svc.authenticate_session(out.session_token, ip=ip_of(engine, request))
        resp = JSONResponse({"status": out.status, "session_token": out.session_token, **engine.session_manifest(principal)},
                            headers={"Cache-Control": "no-store"})
        set_session_cookie(engine, request, resp, out.session_token)
        return resp

    @router.post("/logout")
    @api
    def logout(request: Request):
        p = require_principal(request)
        svc.logout(p, ip=ip_of(engine, request))
        resp = JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})
        clear_session_cookies(engine, resp)
        return resp

    @router.post("/change-password")
    @api
    def change_password(body: ChangePasswordBody, request: Request):
        p = require_principal(request)
        svc.change_password(p, body.current_password, body.new_password, ip=ip_of(engine, request))
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    @router.post("/invite/accept")
    @api
    def invite_accept(body: TokenPasswordBody, request: Request):
        email = svc.accept_invite(body.token, body.password, ip=ip_of(engine, request))
        return JSONResponse({"status": "ok", "email": email}, headers={"Cache-Control": "no-store"})

    @router.post("/reset/request")
    @api
    def reset_request(body: ResetRequestBody, request: Request):
        svc.request_reset(body.email, ip=ip_of(engine, request))
        # identical answer whether or not the account exists (and whether or not self-service is enabled)
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    @router.post("/reset/confirm")
    @api
    def reset_confirm(body: TokenPasswordBody, request: Request):
        email = svc.confirm_reset(body.token, body.password, ip=ip_of(engine, request))
        return JSONResponse({"status": "ok", "email": email}, headers={"Cache-Control": "no-store"})

    @router.post("/step-up")
    @api
    def step_up(body: StepUpBody, request: Request):
        until = svc.step_up(require_principal(request), password=body.password, ip=ip_of(engine, request))
        return JSONResponse({"status": "ok", "stepUpUntil": until}, headers={"Cache-Control": "no-store"})

    @router.get("/my-regions")
    @api
    def my_regions(request: Request):
        """The places the signed-in person can see (their own assignment), by name."""
        p = require_principal(request)
        known = {int(r["location_id"]): r["location_name"] for r in svc.list_regions()}
        if p.locations is None:
            body = {"scope": "all", "total": len(known), "places": []}
        else:
            places = sorted(({"location_id": i, "location_name": known.get(i, f"Place {i}")} for i in p.locations), key=lambda r: str(r["location_name"]).lower())
            body = {"scope": "granted", "total": len(places), "places": places}
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @router.get("/sessions")
    @api
    def sessions(request: Request):
        p = require_principal(request)
        return JSONResponse({"items": svc.list_sessions(p.subject, p.session_hash)}, headers={"Cache-Control": "no-store"})

    @router.delete("/sessions/{session_id}")
    @api
    def revoke_session(session_id: str, request: Request):
        p = require_principal(request)
        ok = svc.revoke_session_by_prefix(p.subject, session_id, actor=p.actor, ip=ip_of(engine, request))
        if not ok:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return JSONResponse({"status": "ok"})

    @router.get("/assets/{name}")
    def assets(name: str):
        base = engine.manifest.assets_dir
        ext = Path(name).suffix.lower()
        if not base or not _ASSET_NAME.match(name) or ext not in _ASSET_EXT:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        root = Path(base).resolve()
        target = (root / name).resolve()
        if root not in target.parents or not target.is_file():
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return FileResponse(target, media_type=_ASSET_EXT[ext], headers={
            "Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})

    from .admin_routes import build_admin_router

    router.include_router(build_admin_router(engine))
    return router
