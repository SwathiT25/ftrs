"""Single sign-on provider endpoints (ADDITIVE; off unless configured; no existing endpoint, table or token changes).

GeoInt sends a signed-in SNSF person here and gets back a one-time code, which its backend then redeems server-to-server:

  POST /api/auth/sso/code    (bearer = the person's normal SNSF token)  -> {redirect_to}   the code travels in the browser URL
  POST /api/auth/sso/redeem  (X-SSO-Client-Secret = GeoInt's secret)    -> {user, session}  never touches the browser
  POST /api/auth/sso/sessions/check  (same secret)  -> {closed: [...]}   which SNSF sign-ins have ended (logged out / expired / account disabled)
  GET  /api/auth/sso/users           (same secret)  -> {users: [...]}    every SNSF account (no passwords), so GeoInt can list them all

The code is opaque, single-use, lives 60 seconds, is bound to the PKCE challenge and to the exact redirect URI, and the
redeem step re-reads the account (so a disabled person is refused). Nothing here writes to any database: codes live in
this process's memory. Configure with SNSF_SSO_GEOINT_SECRET and the GeoInt address SNSF_SSO_GEOINT_URL (its callback is then accepted on that address only);
SNSF_SSO_GEOINT_REDIRECT_URIS (comma separated, exact URLs) remains available.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from auth import session_store
from auth.deps import get_current_user
from auth.security import TokenError, decode_access_token
from auth.user_store import user_store

_bearer = HTTPBearer(auto_error=False)

logger = logging.getLogger("backend.sso")
router = APIRouter(prefix="/api/auth/sso", tags=["sso"])

CODE_TTL_SECONDS = 60
MAX_PENDING_CODES = 5000
CLIENT_ID = "geoint"

_codes: dict[str, dict] = {}
_lock = threading.Lock()
_redeem_failures: list[float] = []
_check_calls: list[float] = []


# The callback of a GeoInt deployment: <its address>[/<its api prefix>]/access/sso/callback. Only the address is configured.
_CALLBACK_PATH = re.compile(r"^(/[A-Za-z0-9_-]{1,40})?/access/sso/callback$")


def _origin(url: str) -> str:
    u = urlsplit(url.strip())
    return f"{u.scheme}://{u.netloc}".lower() if u.scheme in ("http", "https") and u.netloc and not u.username else ""


def _config() -> tuple[str, list[str], str] | None:
    """(optional client secret, exact redirect URIs, allowed GeoInt origin). The ONLY thing SNSF must be told is the GeoInt address
    (SNSF_SSO_GEOINT_URL, which docker-compose.yml fills in from the Satellite Imagery address). Without a secret the code exchange is protected by
    PKCE alone (the verifier never leaves GeoInt's HttpOnly cookie), which is how browser-based sign-in is normally secured; a shared secret
    (SNSF_SSO_GEOINT_SECRET, 32+ characters, same value in GeoInt) is optional extra hardening, and also enables the account-listing endpoint."""
    secret = os.environ.get("SNSF_SSO_GEOINT_SECRET", "").strip()
    uris = [u.strip() for u in os.environ.get("SNSF_SSO_GEOINT_REDIRECT_URIS", "").split(",") if u.strip()]
    origin = _origin(os.environ.get("SNSF_SSO_GEOINT_URL", ""))
    if (secret and len(secret) < 32) or not (uris or origin):         # a too-short secret is a mistake: stay off rather than weaken
        return None
    return secret, uris, origin


def _redirect_allowed(uri: str, uris: list[str], origin: str) -> bool:
    if uri in uris:
        return True
    u = urlsplit(uri)
    return bool(origin) and _origin(uri) == origin and not u.query and not u.fragment and bool(_CALLBACK_PATH.match(u.path))


def _require_config() -> tuple[str, list[str], str]:
    cfg = _config()
    if cfg is None:
        # Indistinguishable from a route that does not exist.
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "Not found."})
    return cfg


def _bad_grant() -> HTTPException:
    return HTTPException(status_code=400, detail={"error": "invalid_grant", "detail": "The code is invalid or has expired."})


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


class CodeRequest(BaseModel):
    client_id: str = Field(max_length=32)
    redirect_uri: str = Field(max_length=500)
    state: str = Field(min_length=16, max_length=200)
    code_challenge: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]{43}$")


class RedeemRequest(BaseModel):
    client_id: str = Field(max_length=32)
    code: str = Field(max_length=200)
    code_verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]{43,128}$")
    redirect_uri: str = Field(max_length=500)


@router.post("/code")
async def issue_code(body: CodeRequest, user: dict = Depends(get_current_user),
                     creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict:
    _secret, uris, origin = _require_config()
    try:
        jti = str(decode_access_token(creds.credentials).get("jti") or "") if creds else ""
    except TokenError:
        jti = ""
    # A stateless token outlives a logout; only a sign-in that is still open (not logged out, not expired) may start a GeoInt session.
    if not jti or not await asyncio.to_thread(session_store.is_session_active, jti):
        raise HTTPException(status_code=401, detail={"error": "session_ended", "detail": "Your SNSF session has ended. Sign in again."})
    if body.client_id != CLIENT_ID or not _redirect_allowed(body.redirect_uri, uris, origin):
        raise HTTPException(status_code=400, detail={"error": "invalid_request", "detail": "This application is not allowed to sign people in."})
    code = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _lock:
        for k in [k for k, v in _codes.items() if v["exp"] <= now]:
            del _codes[k]
        if len(_codes) >= MAX_PENDING_CODES:
            raise HTTPException(status_code=429, detail={"error": "busy", "detail": "Try again in a moment."})
        _codes[code] = {"user_id": int(user["id"]), "challenge": body.code_challenge, "redirect_uri": body.redirect_uri, "jti": jti, "exp": now + CODE_TTL_SECONDS}
    sep = "&" if "?" in body.redirect_uri else "?"
    logger.info("sso code issued for user_id=%s", user["id"])
    return {"redirect_to": f"{body.redirect_uri}{sep}{urlencode({'code': code, 'state': body.state})}"}


@router.post("/redeem")
async def redeem_code(body: RedeemRequest, x_sso_client_secret: str = Header(default="")) -> dict:
    secret, _uris, _origin_ = _require_config()
    now = time.monotonic()
    with _lock:                                    # crude brake on guessing the client secret / codes
        _redeem_failures[:] = [t for t in _redeem_failures if now - t < 60]
        if len(_redeem_failures) >= 30:
            raise HTTPException(status_code=429, detail={"error": "busy", "detail": "Try again in a moment."})
    if body.client_id != CLIENT_ID:
        raise HTTPException(status_code=401, detail={"error": "invalid_client", "detail": "Client authentication failed."})
    _authenticate_client(secret, x_sso_client_secret)
    with _lock:
        entry = _codes.pop(body.code, None)         # popped before any check: a code can never be tried twice
    if (entry is None or entry["exp"] <= now or entry["redirect_uri"] != body.redirect_uri
            or not hmac.compare_digest(_challenge(body.code_verifier), entry["challenge"])):
        raise _bad_grant()
    user = await asyncio.to_thread(user_store.get_by_id, entry["user_id"])
    if not user or not user.get("is_active"):
        raise _bad_grant()
    if entry.get("jti") and not await asyncio.to_thread(session_store.is_session_active, entry["jti"]):
        raise _bad_grant()                                  # signed out of SNSF within the code's 60 seconds
    logger.info("sso code redeemed for user_id=%s", user["id"])
    return {"session": {"id": entry.get("jti") or ""}, "user": {"id": int(user["id"]), "username": user["username"], "full_name": user.get("full_name") or "",
                     "email": user.get("email") or "", "role": user.get("role") or "user", "is_active": True}}


def _authenticate_client(secret: str, presented: str) -> None:
    """With a configured secret it must match; without one the caller is identified by what only GeoInt holds (the PKCE verifier, the sign-in id)."""
    if secret and not hmac.compare_digest(presented.encode(), secret.encode()):
        with _lock:
            _redeem_failures.append(time.monotonic())
        raise HTTPException(status_code=401, detail={"error": "invalid_client", "detail": "Client authentication failed."})


def _public(user: dict) -> dict:
    return {"id": int(user["id"]), "username": user["username"], "full_name": user.get("full_name") or "",
            "email": user.get("email") or "", "role": user.get("role") or "user", "is_active": bool(user.get("is_active"))}


class SessionRef(BaseModel):
    jti: str = Field(max_length=100)
    user_id: int | None = None


class SessionCheck(BaseModel):
    sessions: list[SessionRef] = Field(max_length=500)


@router.post("/sessions/check")
async def check_sessions(body: SessionCheck, x_sso_client_secret: str = Header(default="")) -> dict:
    """Which of these SNSF sign-ins are over? A session is over when its login was closed (logout) or expired, or the account is gone/disabled."""
    secret, _uris, _origin_ = _require_config()
    _authenticate_client(secret, x_sso_client_secret)
    now = time.monotonic()
    with _lock:                                    # without a secret the sign-in id is the credential: it is a random 128-bit value, and guessing is throttled
        _check_calls[:] = [t for t in _check_calls if now - t < 60]
        if len(_check_calls) >= 2000:
            raise HTTPException(status_code=429, detail={"error": "busy", "detail": "Try again in a moment."})
        _check_calls.extend([now] * max(1, len(body.sessions)))
    closed: list[str] = []
    for ref in body.sessions:
        active = await asyncio.to_thread(session_store.is_session_active, ref.jti)
        user = await asyncio.to_thread(user_store.get_by_id, ref.user_id) if ref.user_id is not None else True
        if not user or (user is not True and not user.get("is_active")) or not active:
            closed.append(ref.jti)
    return {"closed": closed}


@router.get("/users")
async def list_accounts(x_sso_client_secret: str = Header(default="")) -> dict:
    """Every SNSF account, without any credential, so GeoInt can show and provision all of them."""
    secret, _uris, _origin_ = _require_config()
    if not secret:                                  # listing every account is only offered to a caller that proves it holds the shared secret
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "Not found."})
    _authenticate_client(secret, x_sso_client_secret)
    users = await asyncio.to_thread(user_store.list_users)
    return {"users": [_public(u) for u in users]}
