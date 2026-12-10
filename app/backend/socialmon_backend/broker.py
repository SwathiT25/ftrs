"""Same-origin, short-lived server-side bridge to the standalone monitor UI."""

import asyncio
import json
import logging
import os
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from starlette.responses import JSONResponse

from auth.deps import enforce_module_access, get_current_user
from auth.security import TokenError, decode_access_token
from auth import session_store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/social-monitor", tags=["Social Monitor Broker"])
SESSION_TTL_SECONDS = 600
MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_LOGIN_RESPONSE_BYTES = 256 * 1024
MAX_ACTIVE_SESSIONS = 2048
_sessions: dict[str, "BrokerSession"] = {}
_lock = asyncio.Lock()


@dataclass
class BrokerSession:
    upstream_token: str
    user_id: int
    platform_jti: str
    frame_id: str
    expires_at: datetime


def _upstream_base() -> str:
    base = os.getenv("SOCIAL_APP_BROKER_UPSTREAM", "").strip().rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise HTTPException(status_code=503, detail="Social Monitoring broker requires an HTTPS upstream URL.")
    return base


def _upstream_settings() -> tuple[str, str, str]:
    base = _upstream_base()
    email = os.getenv("SOCIAL_APP_BROKER_EMAIL", "")
    password = os.getenv("SOCIAL_APP_BROKER_PASSWORD", "")
    if not email or not password:
        raise HTTPException(status_code=503, detail="Social Monitoring broker credentials are not configured.")
    return base, email, password


async def _validate_platform_session(token: str) -> dict:
    """Re-check platform identity, role, logout, and module policy per request."""
    try:
        claims = decode_access_token(token)
        jti = claims.get("jti")
        if not jti:
            raise HTTPException(status_code=401, detail="Platform session is not revocation-checkable.")
        user = await get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))
        active = await asyncio.to_thread(session_store.is_session_active, jti)
    except TokenError as exc:
        raise HTTPException(status_code=401, detail="Platform session is invalid or expired.") from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Could not validate Social Monitor broker session")
        raise HTTPException(status_code=503, detail="Platform session validation is unavailable.") from exc
    if not active:
        raise HTTPException(status_code=401, detail="Platform session has been revoked.")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Social Monitoring requires a platform administrator.")
    await enforce_module_access(user["id"], user["role"], "social-monitor")
    return user


def _require_platform_admin(user: dict) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Social Monitoring requires a platform administrator.")
    return user


def _frame_id(request: Request) -> str:
    value = request.headers.get("x-social-monitor-frame", "")
    if not 24 <= len(value) <= 128 or not value.isascii() or not value.isalnum():
        raise HTTPException(status_code=400, detail="Invalid Social Monitoring frame identifier.")
    return value


def _capability_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _authorized_session(request: Request) -> tuple[BrokerSession, dict]:
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    capability = request.headers.get("x-social-monitor-capability", "")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Platform sign-in required.")
    user = _require_platform_admin(await _validate_platform_session(token))
    if not capability:
        raise HTTPException(
            status_code=410,
            detail={"error": "broker_capability_expired", "detail": "Social Monitoring session expired; restarting the module is required."},
        )
    try:
        frame_id = _frame_id(request)
    except HTTPException as exc:
        raise HTTPException(
            status_code=410,
            detail={"error": "broker_capability_expired", "detail": "Social Monitoring session expired; restarting the module is required."},
        ) from exc
    claims = decode_access_token(token)
    jti = claims.get("jti") if claims else None
    session = _sessions.get(_capability_hash(capability))
    if (
        not jti
        or not session
        or session.expires_at <= datetime.now(timezone.utc)
        or session.frame_id != frame_id
        or session.platform_jti != jti
        or session.user_id != int(user["id"])
    ):
        if session and session.expires_at <= datetime.now(timezone.utc):
            _sessions.pop(_capability_hash(capability), None)
        raise HTTPException(
            status_code=410,
            detail={"error": "broker_capability_expired", "detail": "Social Monitoring session expired; restarting the module is required."},
        )
    return session, user


# The actual upstream UI contract is not available in this repository. Permit
# only known read endpoints; add exact mutation routes only after fixture proof.
_ALLOWED_GET_PATHS = {
    "platforms", "statistics", "pipeline-summary", "pipeline-runs",
    "translation/stats", "translation/language-breakdown",
    "translation/recent-logs", "translation/daily-trend",
}
_ALLOWED_GET_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"platforms/[a-z0-9_-]+/(overview|pipeline-runs|statistics)",
    r"platforms/[a-z0-9_-]+/logs(/metadata)?",
    r"platforms/[a-z0-9_-]+/(keywords|hashtags|profiles|channels)",
))
_PUBLIC_ASSET_SUFFIXES = {
    ".css", ".gif", ".ico", ".jpeg", ".jpg", ".js", ".mjs", ".png",
    ".ttf", ".webp", ".woff", ".woff2",
}
_PUBLIC_ASSET_MEDIA_TYPES = {
    "application/javascript", "application/x-javascript", "font/otf", "font/ttf",
    "font/woff", "font/woff2", "image/gif", "image/jpeg", "image/png",
    "image/webp", "text/css",
}


def _validate_api_path(path: str, method: str) -> str:
    try:
        decoded = unquote(path, errors="strict")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=404, detail="Not found.") from exc
    segments = decoded.strip("/").split("/") if decoded else []
    if (
        not segments
        or decoded != path
        or "\\" in decoded
        or any(segment in {"", ".", ".."} for segment in segments)
        or method != "GET"
        or not (
            decoded in _ALLOWED_GET_PATHS
            or any(pattern.fullmatch(decoded.lower()) for pattern in _ALLOWED_GET_PATTERNS)
        )
    ):
        raise HTTPException(status_code=404, detail="Not found.")
    return "/".join(segments)


async def _read_request_body(request: Request) -> bytes:
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Request body too large.")
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_response_body(upstream, maximum: int, detail: str) -> bytes:
    declared = upstream.headers.get("content-length")
    if declared:
        try:
            if int(declared) > maximum:
                raise HTTPException(status_code=502, detail=detail)
        except ValueError:
            pass
    chunks = []
    size = 0
    async for chunk in upstream.aiter_bytes():
        size += len(chunk)
        if size > maximum:
            raise HTTPException(status_code=502, detail=detail)
        chunks.append(chunk)
    return b"".join(chunks)


async def _upstream_login() -> str:
    base, email, password = _upstream_settings()
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            async with client.stream(
                "POST",
                f"{base}/api/auth/login",
                json={"email": email, "password": password},
                headers={"Accept": "application/json"},
            ) as response:
                if response.status_code >= 400:
                    raise HTTPException(status_code=502, detail="Social Monitoring sign-in is unavailable.")
                response_body = await _read_response_body(
                    response, MAX_LOGIN_RESPONSE_BYTES,
                    "Social Monitoring sign-in response exceeded the broker limit.",
                )
        login_data = json.loads(response_body)
        token = login_data.get("access_token") if isinstance(login_data, dict) else None
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Social Monitoring upstream login failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Social Monitoring sign-in is unavailable.") from exc
    if not isinstance(token, str) or not token:
        raise HTTPException(status_code=502, detail="Social Monitoring returned no session.")
    return token


@router.post("/session")
async def create_session_request_bound(request: Request, response: Response):
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Platform sign-in required.")
    frame_id = _frame_id(request)
    user = _require_platform_admin(await _validate_platform_session(token))
    claims = decode_access_token(token)
    jti = claims.get("jti") if claims else None
    if not jti:
        raise HTTPException(status_code=401, detail="Platform session is not revocation-checkable.")
    upstream_token = await _upstream_login()
    # Upstream sign-in can take seconds; logout, demotion, or module disable
    # during that wait must prevent issuing a fresh capability.
    user = _require_platform_admin(await _validate_platform_session(token))
    capability = secrets.token_urlsafe(32)
    capability_hash = _capability_hash(capability)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=SESSION_TTL_SECONDS)
    async with _lock:
        now = datetime.now(timezone.utc)
        for old_capability, old_session in list(_sessions.items()):
            if old_session.expires_at <= now or (old_session.user_id == int(user["id"]) and old_session.frame_id == frame_id):
                _sessions.pop(old_capability, None)
        if len(_sessions) >= MAX_ACTIVE_SESSIONS:
            raise HTTPException(status_code=503, detail="Social Monitoring broker is at capacity.")
        _sessions[capability_hash] = BrokerSession(
            upstream_token=upstream_token,
            user_id=int(user["id"]),
            platform_jti=jti,
            frame_id=frame_id,
            expires_at=expires_at,
        )
    response.headers["Cache-Control"] = "no-store"
    return {
        "status": "ready",
        "expires_at": expires_at.isoformat(),
        "capability": capability,
        "frame_id": frame_id,
    }


@router.delete("/session")
async def revoke_session(request: Request):
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Platform sign-in required.")
    user = _require_platform_admin(await _validate_platform_session(token))
    claims = decode_access_token(token)
    jti = claims.get("jti") if claims else None
    frame_id = request.headers.get("x-social-monitor-frame")
    capability = request.headers.get("x-social-monitor-capability")
    async with _lock:
        if capability and frame_id:
            key = _capability_hash(capability)
            session = _sessions.get(key)
            if session and session.user_id == int(user["id"]) and session.platform_jti == jti and session.frame_id == frame_id:
                _sessions.pop(key, None)
        else:
            # Platform logout revokes every frame capability for this current session.
            for key, session in list(_sessions.items()):
                if session.user_id == int(user["id"]) and session.platform_jti == jti:
                    _sessions.pop(key, None)
    return JSONResponse({"status": "revoked"}, headers={"Cache-Control": "no-store"})


@router.api_route("/proxy/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def proxy_upstream(path: str, request: Request):
    session, _user = await _authorized_session(request)
    allowed_path = _validate_api_path(path, request.method)
    body = await _read_request_body(request)
    base = _upstream_base()
    target = f"{base}/api/{allowed_path}"
    headers = {
        key: value for key, value in request.headers.items()
        if key.lower() in {"accept", "content-type", "user-agent"}
    }
    headers["Authorization"] = f"Bearer {session.upstream_token}"
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            async with client.stream(
                request.method,
                target,
                params=request.query_params,
                content=body,
                headers=headers,
            ) as upstream:
                body = await _read_response_body(
                    upstream, MAX_RESPONSE_BYTES,
                    "Social Monitoring response exceeded the broker limit.",
                )
                upstream_status = upstream.status_code
                content_type = upstream.headers.get("content-type")
    except Exception as exc:
        logger.warning("Social Monitoring API proxy failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Social Monitoring API is unavailable.") from exc
    if upstream_status in {401, 403}:
        code = "upstream_session_expired" if upstream_status == 401 else "upstream_access_denied"
        message = "Social Monitoring upstream session expired; restart the module." if upstream_status == 401 else "Social Monitoring upstream access is unavailable."
        return JSONResponse(
            {"error": code, "detail": message},
            status_code=502,
            headers={"Cache-Control": "no-store"},
        )
    response_headers = {}
    if content_type:
        response_headers["content-type"] = content_type
    response_headers["cache-control"] = "no-store"
    return Response(body, status_code=upstream_status, headers=response_headers)


@router.get("/assets/{path:path}")
async def proxy_public_static_asset(path: str):
    """Fetch only explicitly static file types; never proxy HTML or API data.

    The wildcard CORS response is limited to these extension- and media-type-
    checked public assets. No upstream auth token, cookie, or platform identity
    is sent on this route. Actual upstream asset compatibility remains unproven
    until checked against a faithful offline fixture.
    """
    try:
        decoded = unquote(path, errors="strict")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=404, detail="Not found.") from exc
    if (
        decoded != path
        or "\\" in decoded
        or any(part in {"", ".", ".."} for part in decoded.split("/"))
        or os.path.splitext(decoded)[1].lower() not in _PUBLIC_ASSET_SUFFIXES
    ):
        raise HTTPException(status_code=404, detail="Not found.")
    base = _upstream_base()
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            async with client.stream(
                "GET", f"{base}/assets/{decoded}", headers={"Accept": "*/*"},
            ) as upstream:
                media_type = upstream.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if upstream.status_code != 200 or media_type not in _PUBLIC_ASSET_MEDIA_TYPES:
                    raise HTTPException(status_code=404, detail="Not found.")
                body = await _read_response_body(
                    upstream, MAX_RESPONSE_BYTES,
                    "Social Monitoring asset exceeded the broker limit.",
                )
    except Exception as exc:
        logger.warning("Social Monitor static asset request failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Social Monitoring static asset is unavailable.") from exc
    return Response(
        body,
        media_type=media_type,
        headers={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
