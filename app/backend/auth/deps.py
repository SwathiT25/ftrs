"""FastAPI dependencies that resolve the calling user from a bearer token.

These are the first uses of ``Depends()`` in this codebase. Everything else
here is a module-level singleton imported directly (``from
..services.session_store import session_store``) because it is per-process.
The caller's identity is per-*request*, which is exactly what DI is for, so
this module is the one place the pattern is warranted.

One copy serves both FastAPI apps: a dependency is just a callable, and
``unified_api.py`` runs the social and news apps in the same process.
"""

from __future__ import annotations

import asyncio
import logging
import threading

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import ConfigError

from . import session_store
from .security import TokenError, TokenExpired, decode_access_token
from .user_store import user_store

logger = logging.getLogger("backend.auth_deps")

# auto_error=False on purpose. With auto_error=True, FastAPI raises its own
# HTTPException(403, "Not authenticated") carrying a *string* detail - the
# wrong status, the wrong error slug, and outside our control. With False the
# dependency simply receives None and we raise the right thing ourselves.
_bearer = HTTPBearer(auto_error=False)

_ready = False
_ready_lock = threading.Lock()


def set_auth_ready(ready: bool) -> None:
    """Record whether the app_users schema/seed succeeded at startup.

    The news lifespan logs-and-continues on migration failure by design, so
    without this flag a failed migration would boot an app whose every login
    is an opaque psycopg2 500. Flagging it turns that into a clean 503 with an
    actionable message.
    """
    global _ready
    with _ready_lock:
        _ready = bool(ready)


def try_init_auth() -> bool:
    """Attempt on-demand initialization of the auth schemas if startup failed.

    The news lifespan logs-and-continues on migration failure by design. If
    database connectivity was absent when the service booted (e.g. Docker started
    before the host network/Wi-Fi connected), startup flags auth as unready.
    Retrying lazily on subsequent requests allows the system to self-heal as soon
    as network connectivity is restored, rather than remaining permanently stuck
    in 503 until a manual container restart.
    """
    global _ready
    if _ready:
        return True
    with _ready_lock:
        if _ready:
            return True
        try:
            from .session_store import ensure_schema as ensure_login_sessions_schema
            from .user_store import ensure_user_schema, seed_bootstrap_admin

            ensure_user_schema()
            seed_bootstrap_admin()
            ensure_login_sessions_schema()
            _ready = True
            logger.info("Auth schemas initialized successfully on lazy retry")
            return True
        except Exception:
            logger.warning("Auth schemas on-demand initialization retry failed", exc_info=True)
            return False


def is_auth_ready() -> bool:
    if not _ready:
        try_init_auth()
    return _ready


def require_auth_ready() -> None:
    if not is_auth_ready():
        raise HTTPException(
            status_code=503,
            detail={
                "error": "service_unavailable",
                "detail": "Authentication is not available. Check the server logs.",
            },
        )


def _unauthorized(slug: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=401, detail={"error": slug, "detail": message}
    )


async def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict:
    """Resolve and return the calling user, or raise 401/503."""
    require_auth_ready()

    if creds is None or creds.scheme.lower() != "bearer" or not creds.credentials.strip():
        raise _unauthorized("unauthorized", "Missing bearer token.")

    try:
        claims = decode_access_token(creds.credentials)
    except TokenExpired:
        raise _unauthorized("token_expired", "Session expired. Sign in again.")
    except TokenError:
        raise _unauthorized("invalid_token", "Invalid authentication token.")
    except ConfigError:
        logger.error("AUTH_JWT_SECRET is missing or invalid; cannot verify tokens")
        raise HTTPException(
            status_code=503,
            detail={
                "error": "service_unavailable",
                "detail": "Authentication is not configured.",
            },
        )

    # Re-read the account rather than trusting the token's own role claim.
    # This is the only reason disabling or demoting a user takes effect on the
    # next request instead of whenever their token happens to expire (8h).
    # Removing this lookup silently breaks revocation.
    try:
        user = await asyncio.to_thread(user_store.get_by_id, int(claims["sub"]))
    except Exception as exc:
        logger.exception("Platform user verification is unavailable")
        raise HTTPException(
            status_code=503,
            detail={
                "error": "service_unavailable",
                "detail": "User verification is unavailable. Retry later.",
            },
        ) from exc
    if user is None:
        raise _unauthorized("invalid_token", "Account no longer exists.")
    if not user["is_active"]:
        raise _unauthorized("account_disabled", "This account has been disabled.")

    # Best-effort heartbeat for the live-user dashboard. This dependency is
    # the one choke-point every child FastAPI app shares, so this single call
    # gives "last seen" coverage across the whole platform, not just News.
    # Telemetry only - never allowed to turn a valid request into a 500, and
    # skipped entirely for a token minted before jti existed.
    jti = claims.get("jti")
    if jti:
        try:
            await asyncio.to_thread(session_store.touch_last_seen, jti)
        except Exception:  # noqa: BLE001
            logger.exception("failed to touch last_seen_at for the current session")

    return user


async def require_user(user: dict = Depends(get_current_user)) -> dict:
    """Any authenticated account, admin or user."""
    return user


async def enforce_module_access(user_id: int | str, role: str, module_key: str) -> None:
    """Check current permission rows; an unavailable lookup never grants access."""
    try:
        allowed = await asyncio.to_thread(
            user_store.is_user_module_allowed, user_id, role, module_key
        )
    except Exception as exc:
        logger.exception("Module permission lookup unavailable for module=%s", module_key)
        raise HTTPException(
            status_code=503,
            detail={"error": "module_permissions_unavailable", "detail": "Module permissions are unavailable. Retry later."},
        ) from exc
    if allowed is not True:
        raise HTTPException(
            status_code=403,
            detail={"error": "module_forbidden", "detail": "Access to this module has not been approved."},
        )


def require_module_access(module_key: str):
    """Dependency factory sharing get_current_user's per-request identity cache."""
    async def dependency(user: dict = Depends(get_current_user)) -> dict:
        await enforce_module_access(user["id"], user["role"], module_key)
        return user

    return dependency


async def require_admin(user: dict = Depends(get_current_user)) -> dict:
    """Admin only. The single real gate on user management.

    The hidden sidebar entry and the frontend's adminOnly route are UX; this
    is the check that actually stops a plain user.
    """
    if user["role"] != "admin":
        raise HTTPException(
            status_code=403,
            detail={
                "error": "admin_required",
                "detail": "This action requires the admin role.",
            },
        )
    return user
