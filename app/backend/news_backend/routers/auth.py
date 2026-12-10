"""Login, self-registration, and self-service password change.

Tokens are stateless HS256 JWTs with no server-side denylist -- /api/auth/logout
below records that a session ended (both the login-audit row, user_login_logs,
and the live-user-dashboard's session row, login_sessions) but does NOT revoke
the token itself: a *stolen* token stays valid until its ``exp`` (8h by
default) regardless of whether logout was ever called. The mitigations that do
exist are (a) get_current_user re-reads the account on every request, so
disabling a user takes effect immediately, and (b) rotating AUTH_JWT_SECRET
invalidates every outstanding token at once.

/api/auth/change-password lives here rather than under /api/users so a plain
user can rotate their own password without touching an admin-gated prefix.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from auth import session_store
from auth.deps import get_current_user, require_auth_ready
from auth.otp_mailer import EmailError, send_otp_email
from auth.security import (
    DUMMY_HASH,
    TokenError,
    create_access_token,
    decode_access_token,
    verify_password,
)
from auth.login_throttle import Throttled, client_ip, login_throttle
from auth.user_store import DuplicateUsernameError, OTP_TTL_MINUTES, user_store

from ..schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    LoginResponse,
    RecordActivityRequest,
    RecordChatActivityRequest,
    RegisterRequest,
    ResetPasswordRequest,
)
from ..schemas.sessions import ChatActivityRecordedResponse
from ..schemas.users import SimpleOkResponse, UserOut

logger = logging.getLogger("backend.auth")
router = APIRouter(tags=["auth"])

_bearer = HTTPBearer(auto_error=False)

_INVALID_CREDENTIALS = HTTPException(
    status_code=401,
    detail={
        "error": "invalid_credentials",
        "detail": "Invalid username or password.",
    },
)

_INVALID_OTP = HTTPException(
    status_code=401,
    detail={
        "error": "invalid_otp",
        "detail": "That code is invalid or has expired.",
    },
)

_RESET_SENT_ACK = ForgotPasswordResponse(
    ok=True,
    detail="If an active account matches that email, a reset code will be sent.",
)


@router.post("/api/auth/login", response_model=LoginResponse)
async def login(request: LoginRequest, http_request: Request) -> LoginResponse:
    """Exchange a username (or email) and password for an access token."""
    require_auth_ready()

    # Refuse before any password work when this caller (or this account from this address) has failed too often.
    ip_address = client_ip(
        http_request.client.host if http_request.client else None,
        http_request.headers.get("x-real-ip", ""),
    )
    try:
        login_throttle.check(request.username, ip_address)
    except Throttled as exc:
        logger.warning("login throttled for username=%r ip=%s", request.username, ip_address)
        raise HTTPException(
            status_code=429,
            detail={
                "error": "too_many_requests",
                "detail": "Too many failed sign-in attempts. Try again later.",
            },
            headers={"Retry-After": str(exc.retry_after)},
        ) from None

    try:
        user = await asyncio.to_thread(user_store.get_by_username, request.username)
    except ValueError:
        # A malformed username can't match anything; answer like any other
        # bad credential rather than confirming the format was wrong.
        user = None

    # Always run a verification, even when the account is unknown, so a
    # missing account and a wrong password cost the same wall-clock time and
    # login cannot be used to enumerate usernames.
    stored_hash = user["password_hash"] if user else DUMMY_HASH
    password_ok = await asyncio.to_thread(
        verify_password, request.password, stored_hash
    )

    if user is None or not password_ok:
        # A wrong password only ever fails: it never changes the account, issues a token or records a login.
        login_throttle.failure(request.username, ip_address)
        logger.warning("login failed for username=%r", request.username)
        raise _INVALID_CREDENTIALS

    login_throttle.success(request.username, ip_address)

    # Checked only after the password verifies, so it isn't an oracle either.
    if not user["is_active"]:
        logger.warning("login refused for disabled account %r", user["username"])
        raise HTTPException(
            status_code=403,
            detail={
                "error": "account_disabled",
                "detail": "This account has been disabled. Contact an administrator.",
            },
        )

    # Strictly enforce authorized roles: only 'admin' and 'user' accounts are permitted
    user_role = (user.get("role") or "").strip().lower()
    if user_role not in ("admin", "user"):
        logger.warning("login refused for unauthorized role %r for %r", user_role, user["username"])
        raise HTTPException(
            status_code=403,
            detail={
                "error": "unauthorized_role",
                "detail": "Only verified 'user' and 'admin' roles are authorized to access the system.",
            },
        )

    log_id = await asyncio.to_thread(user_store.record_login, user["id"], user["username"])
    allowed_modules = await asyncio.to_thread(
        user_store.get_user_allowed_modules, user["id"], user["role"]
    )

    token, expires_in = create_access_token(
        user_id=user["id"], username=user["username"], role=user["role"]
    )
    logger.info("login ok for %r (role=%s, log_id=%s)", user["username"], user["role"], log_id)
    pub_user = _public(user)
    pub_user["allowed_modules"] = allowed_modules

    # Best-effort session-tracking write: this feeds the live-user dashboard,
    # it is not a security boundary, so a failure here must never turn a
    # successful login into a failed request (same reasoning as the feedback
    # notifier's best-effort email). Separate from log_id/user_login_logs
    # above, which feeds User Management's own Audit Logs tab -- the two
    # track the same login event for two different dashboards.
    try:
        claims = decode_access_token(token)
        await asyncio.to_thread(
            session_store.record_login,
            user_id=user["id"],
            jti=claims["jti"],
            ip_address=ip_address,
            user_agent=http_request.headers.get("user-agent", ""),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        )
    except Exception:  # noqa: BLE001 - telemetry only, never fails the login
        logger.exception("failed to record login session for %r", user["username"])

    return LoginResponse(
        access_token=token,
        token_type="bearer",
        expires_in=expires_in,
        user=UserOut(**pub_user),
        log_id=log_id,
    )


@router.post("/api/auth/register", response_model=LoginResponse)
async def register(request: RegisterRequest, http_request: Request) -> LoginResponse:
    """Self-service account creation. Always role='user' -- registering
    can never grant admin, that still requires an existing admin to promote
    the account afterward in User Management."""
    require_auth_ready()
    try:
        user = await asyncio.to_thread(
            user_store.create,
            username=request.username,
            password=request.password,
            role="user",
            full_name=request.full_name,
            email=request.email,
            phone=request.phone,
        )
    except DuplicateUsernameError as exc:
        raise HTTPException(status_code=409, detail={"error": "username_taken", "detail": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "validation_error", "detail": str(exc)}) from exc

    log_id = await asyncio.to_thread(user_store.record_login, user["id"], user["username"])
    allowed_modules = await asyncio.to_thread(
        user_store.get_user_allowed_modules, user["id"], user["role"]
    )
    token, expires_in = create_access_token(
        user_id=user["id"], username=user["username"], role=user["role"]
    )
    logger.info("self-registered account %r", user["username"])
    pub_user = _public(user)
    pub_user["allowed_modules"] = allowed_modules

    # Same best-effort live-user-dashboard tracking as login() -- a freshly
    # registered account is immediately signed in, so it should show up there
    # too rather than being invisible until its next login.
    try:
        claims = decode_access_token(token)
        ip_address = (
            http_request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or (http_request.client.host if http_request.client else "")
        )
        await asyncio.to_thread(
            session_store.record_login,
            user_id=user["id"],
            jti=claims["jti"],
            ip_address=ip_address,
            user_agent=http_request.headers.get("user-agent", ""),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        )
    except Exception:  # noqa: BLE001 - telemetry only, never fails registration
        logger.exception("failed to record login session for %r", user["username"])

    return LoginResponse(
        access_token=token,
        token_type="bearer",
        expires_in=expires_in,
        user=UserOut(**pub_user),
        log_id=log_id,
    )


@router.get("/api/auth/me", response_model=UserOut)
async def me(user: dict = Depends(get_current_user)) -> UserOut:
    """Return the calling user. Also how the frontend revalidates a stored token."""
    allowed_modules = await asyncio.to_thread(
        user_store.get_user_allowed_modules, user["id"], user["role"]
    )
    pub_user = _public(user)
    pub_user["allowed_modules"] = allowed_modules
    return UserOut(**pub_user)


@router.get("/api/auth/module-access/{module_key}", status_code=204)
async def module_access(module_key: str, user: dict = Depends(get_current_user)) -> Response:
    """204 when the caller may use this module, 403 when not, 401 when not signed in.

    For proxies that forward to a service outside this backend (nginx ``auth_request`` in front of the Fake News &
    Propaganda service at ``/api/factcheck/``), so module RBAC is enforced on the server and not only by hiding the page.
    Same rule as the frontend's ``isModuleAllowed``: an admin is always allowed, anyone else needs the key in
    ``allowed_modules`` (which also drops modules switched off globally).
    """
    if module_key not in user_store.ALL_MODULE_KEYS:
        raise HTTPException(status_code=404, detail="Unknown module")
    if user.get("role") != "admin":
        allowed = await asyncio.to_thread(user_store.get_user_allowed_modules, user["id"], user["role"])
        if module_key not in allowed:
            raise HTTPException(status_code=403, detail="Access to this module has not been approved for this account.")
    return Response(status_code=204)


@router.post("/api/auth/logout", response_model=SimpleOkResponse)
async def logout(
    payload: dict | None = None,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> SimpleOkResponse:
    """Close out both session-tracking rows for this session: the login-audit
    row (user_login_logs, via ``log_id`` in the body) that feeds User
    Management's Audit Logs tab, and the live-user-dashboard's session row
    (login_sessions, via the bearer token's ``jti``) that feeds the Live User
    Tracking page. Two independent tracking systems for the same login event,
    kept in step here rather than merged into one, so each dashboard's own
    fix/feature history stays legible.

    Does not revoke the access token itself -- see the module docstring.
    Decodes the token directly rather than depending on ``get_current_user``
    for the session lookup -- that dependency's return contract is used all
    over the app and is deliberately left unchanged, and this is the one
    place that needs the token's ``jti``, not the account. Always answers ok,
    even for a missing/invalid/expired token or a client with no log_id (a
    token issued before session tracking existed, or a caller that never
    logged the id) -- the client is discarding the token either way, and
    there is nothing actionable to report back.
    """
    log_id = payload.get("log_id") if isinstance(payload, dict) else None
    if log_id:
        await asyncio.to_thread(user_store.record_logout, log_id)

    if creds is not None and creds.scheme.lower() == "bearer" and creds.credentials.strip():
        try:
            claims = decode_access_token(creds.credentials)
            await asyncio.to_thread(session_store.record_logout, claims.get("jti"))
        except TokenError:
            pass
        except Exception:  # noqa: BLE001 - telemetry only, never fails logout
            logger.exception("failed to record logout session")

    logger.info("user logged out (log_id=%s)", log_id)
    return SimpleOkResponse(ok=True, detail="Signed out.")


@router.post("/api/auth/sessions/activity", response_model=SimpleOkResponse)
async def record_activity(
    request: RecordActivityRequest,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> SimpleOkResponse:
    """Self-reported "the frontend router just navigated here" ping.

    Any authenticated account may call this -- unlike the rest of
    /api/auth/sessions/*, which is admin-only -- since every analyst's own
    browser reports its own navigation. Decodes the token directly for the
    same reason logout does (needs jti, not the account), and is equally
    best-effort: telemetry for the live-user-tracking dashboard, never a
    reason to fail the page navigation that triggered it.
    """
    if creds is not None and creds.scheme.lower() == "bearer" and creds.credentials.strip():
        try:
            claims = decode_access_token(creds.credentials)
            await asyncio.to_thread(
                session_store.record_module_visit,
                jti=claims.get("jti"),
                module=request.module,
                path=request.path,
            )
        except TokenError:
            pass
        except Exception:  # noqa: BLE001 - telemetry only, never fails the caller
            logger.exception("failed to record module activity")
    return SimpleOkResponse(ok=True, detail="Recorded.")


@router.post("/api/auth/sessions/chat-activity", response_model=ChatActivityRecordedResponse)
async def record_chat_activity(
    request: RecordChatActivityRequest,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> ChatActivityRecordedResponse:
    """Self-reported "I just asked this chatbot a question" ping, fired by
    ChatbotPanel.jsx right BEFORE the actual chat request goes out (so this
    question counts as "live" for as long as the RAG pipeline is working on
    it -- see the .../complete endpoint below, which closes it back out).

    Same not-admin-gated, best-effort, telemetry-only reasoning as
    record_activity above -- never a reason to fail the chat request that's
    about to follow this ping.
    """
    if creds is not None and creds.scheme.lower() == "bearer" and creds.credentials.strip():
        try:
            claims = decode_access_token(creds.credentials)
            activity_id = await asyncio.to_thread(
                session_store.record_chat_question,
                jti=claims.get("jti"),
                chatbot=request.chatbot,
                question=request.question,
            )
            return ChatActivityRecordedResponse(ok=True, id=activity_id)
        except TokenError:
            pass
        except Exception:  # noqa: BLE001 - telemetry only, never fails the caller
            logger.exception("failed to record chat activity")
    return ChatActivityRecordedResponse(ok=True, id=None)


@router.post("/api/auth/sessions/chat-activity/{activity_id}/complete", response_model=SimpleOkResponse)
async def complete_chat_activity(activity_id: int) -> SimpleOkResponse:
    """Close out a chat_activity row once ChatbotPanel.jsx's request settles.

    Fired in a `finally` block on the frontend -- success or failure, "still
    processing" is what "live" means, so either outcome ends it. No auth
    guard beyond being a valid int id: this only ever flips one row's
    answered_at from NULL to now(), it can't be used to read or affect
    anyone else's data, so gating it on token ownership would add complexity
    without closing any real gap.
    """
    try:
        await asyncio.to_thread(session_store.mark_chat_answered, activity_id)
    except Exception:  # noqa: BLE001 - telemetry only, never fails the caller
        logger.exception("failed to mark chat activity answered")
    return SimpleOkResponse(ok=True, detail="Recorded.")


@router.post("/api/auth/change-password", response_model=SimpleOkResponse)
async def change_password(
    request: ChangePasswordRequest,
    user: dict = Depends(get_current_user),
) -> SimpleOkResponse:
    """Change the calling user's own password."""
    # By id, not get_by_username(): that matches username OR email, so a
    # look-alike row could otherwise supply the hash being verified.
    stored_hash = await asyncio.to_thread(user_store.get_password_hash, user["id"])
    if stored_hash is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "user_not_found", "detail": "Account no longer exists."},
        )

    ok = await asyncio.to_thread(
        verify_password, request.current_password, stored_hash
    )
    if not ok:
        logger.warning("change-password rejected for %r", user["username"])
        raise HTTPException(
            status_code=401,
            detail={
                "error": "invalid_credentials",
                "detail": "Current password is incorrect.",
            },
        )

    try:
        await asyncio.to_thread(user_store.set_password, user["id"], request.new_password)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "validation_error", "detail": str(exc)},
        ) from exc

    return SimpleOkResponse(ok=True, detail="Password updated.")


@router.post("/api/auth/forgot-password", response_model=ForgotPasswordResponse)
async def forgot_password(request: ForgotPasswordRequest) -> ForgotPasswordResponse:
    """Request a password-reset code by email."""
    require_auth_ready()

    try:
        user = await asyncio.to_thread(user_store.get_by_email, request.email)
    except ValueError:
        user = None

    if user is not None and user["is_active"]:
        otp = await asyncio.to_thread(user_store.create_password_reset_otp, user["id"])
        if otp is not None:  # None means one was already sent recently -- don't resend.
            try:
                await asyncio.to_thread(
                    send_otp_email, to_email=user["email"], otp=otp, ttl_minutes=OTP_TTL_MINUTES
                )
                logger.info("password reset OTP emailed to %r", request.email)
            except EmailError:
                logger.exception("failed to email password reset OTP to %r", request.email)
        return _RESET_SENT_ACK

    logger.info(
        "forgot-password requested for %r (no matching active account with that email)",
        request.email,
    )
    return _RESET_SENT_ACK


@router.post("/api/auth/reset-password", response_model=SimpleOkResponse)
async def reset_password(request: ResetPasswordRequest) -> SimpleOkResponse:
    """Consume a code from /api/auth/forgot-password and set a new password."""
    require_auth_ready()

    try:
        user = await asyncio.to_thread(user_store.get_by_email, request.email)
    except ValueError:
        user = None

    if user is None:
        raise _INVALID_OTP

    ok = await asyncio.to_thread(
        user_store.verify_and_consume_password_reset_otp, user["id"], request.otp
    )
    if not ok:
        logger.warning("password reset rejected for %r (bad or expired code)", user["username"])
        raise _INVALID_OTP

    try:
        await asyncio.to_thread(user_store.set_password, user["id"], request.new_password)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": "validation_error", "detail": str(exc)},
        ) from exc

    logger.info("password reset via emailed code for %r", user["username"])
    return SimpleOkResponse(ok=True, detail="Password updated. Sign in with your new password.")


@router.get("/api/user/permissions")
async def get_user_permissions(user: dict = Depends(get_current_user)):
    """The calling user's own per-module permission/approval status."""
    perms = await asyncio.to_thread(user_store.get_user_module_permissions_status, user["id"])
    return {"modules": perms}


@router.post("/api/user/request-change")
async def request_change(payload: dict, user: dict = Depends(get_current_user)):
    """File a change request (profile edit, module access, or ADS-B alerts)
    for an admin to approve in User Management."""
    req_type = payload.get("request_type")
    req_payload = payload.get("payload", {})
    if not req_type or req_type not in ("profile_update", "module_access", "adsb_alerts"):
        raise HTTPException(status_code=400, detail="Invalid request_type")
    _validate_change_payload(req_payload)
    try:
        created = await asyncio.to_thread(user_store.create_change_request, user["id"], req_type, req_payload)
        return {"ok": True, "request": created}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/admin/global-modules")
async def get_global_modules(user: dict = Depends(get_current_user)):
    settings = await asyncio.to_thread(user_store.get_global_module_settings)
    return {"modules": settings}


@router.post("/api/admin/global-modules")
async def update_global_module(payload: dict, user: dict = Depends(get_current_user)):
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin authorization required.")
    module_key = payload.get("module_key")
    is_enabled = bool(payload.get("is_enabled", True))
    if not module_key:
        raise HTTPException(status_code=400, detail="module_key is required")
    res = await asyncio.to_thread(user_store.update_global_module_setting, module_key, is_enabled)
    return {"ok": True, "setting": res}


_MAX_CHANGE_PAYLOAD_BYTES = 8192
_SECRET_KEY_FRAGMENTS = ("password", "passwd", "secret", "token")


def _validate_change_payload(payload) -> None:
    """Change requests are stored verbatim and shown to admins: they must be a
    small JSON object and must never carry credentials (stored in plaintext)."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    try:
        size = len(json.dumps(payload))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="payload must be JSON")
    if size > _MAX_CHANGE_PAYLOAD_BYTES:
        raise HTTPException(status_code=413, detail="payload too large")

    def walk(node) -> bool:
        if isinstance(node, dict):
            return any(
                any(f in str(k).lower() for f in _SECRET_KEY_FRAGMENTS) or walk(v)
                for k, v in node.items()
            )
        if isinstance(node, list):
            return any(walk(v) for v in node)
        return False

    if walk(payload):
        raise HTTPException(status_code=400, detail="payload must not contain credentials")


def _public(user: dict) -> dict:
    """Drop password_hash before a user dict reaches a response model."""
    return {k: v for k, v in user.items() if k != "password_hash"}
