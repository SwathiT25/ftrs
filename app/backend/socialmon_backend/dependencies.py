import logging
import os
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.orm import Session

from socialmon_backend.database import SessionLocal
from socialmon_backend.services.auth_service import decode_access_token


# Default "true" — production must not set this to "false". Local dev can
# set AUTH_ENFORCED=false in the root .env to bypass auth entirely until the
# frontend's login flow is wired up and confirmed working.
AUTH_ENFORCED = os.getenv("AUTH_ENFORCED", "true").lower() != "false"

_bearer_scheme = HTTPBearer(auto_error=False)

logger = logging.getLogger(__name__)

# This whole backend serves exactly one platform module.
_SOCIAL_MONITOR_MODULE_KEY = "social-monitor"


def get_db():

    db = SessionLocal()

    try:

        yield db

    finally:

        db.close()


def get_user_by_id(db: Session, user_id: int) -> dict | None:
    row = db.execute(
        text("SELECT id, email, name, role, is_active, created_at FROM users WHERE id = :id"),
        {"id": user_id},
    ).mappings().first()
    return dict(row) if row else None


def _fake_dev_admin() -> dict:
    """
    Stand-in identity returned by get_current_user() when AUTH_ENFORCED is
    "false", so the whole backend (including the router-level auth retrofit)
    can ship without forcing a big-bang frontend cutover.
    """

    return {
        "id": 0,
        "email": "dev@local",
        "name": "Dev Admin",
        "role": "admin",
        "is_active": True,
        "created_at": datetime.now(timezone.utc),
    }


def _platform_user(token: str) -> dict | None:
    """Resolve a token issued by the platform's own login, or None.

    Two independent auth systems ended up in one process: this backend signs its
    tokens with JWT_SECRET_KEY against a ``users`` table, while the platform
    signs with AUTH_JWT_SECRET against ``app_users`` in the news database (see
    backend/auth/). Analysts sign in once, at the platform's /api/auth/login, so
    without this bridge every /api/socialmon call from the UI would 401.

    Their tokens are tried first and this backend's own scheme still works as a
    fallback, so anything calling /api/socialmon/api/auth/login directly is
    unaffected.

    The platform's row is reshaped into the ``{id, email, name, role,
    is_active}`` dict this backend's routers read. Its two roles are 'admin' and
    'user', the same strings require_admin below checks, so the mapping is
    direct. There is no email column on app_users -- username is what identifies
    the account -- so the username is carried in both fields rather than
    inventing an address.
    """
    # Imported lazily: backend/auth reaches into app.config, and importing it at
    # module scope would drag the platform's configuration into this backend's
    # import even when the bridge is never used.
    from auth.security import decode_access_token as platform_decode
    from auth.user_store import user_store

    try:
        claims = platform_decode(token)
    except Exception:
        # Any failure means "not one of ours" -- a token signed by this
        # backend's own scheme lands here too, and must fall through to it
        # rather than becoming a 401.
        return None

    try:
        user_id = int(claims["sub"])
    except (KeyError, TypeError, ValueError):
        # Decoded, but not carrying a usable subject. Still "not one of ours".
        return None

    # Past this point the token IS the platform's -- it verified against
    # AUTH_JWT_SECRET. So a failure to look the account up is an infrastructure
    # problem, NOT "not one of ours", and must not be reported as one.
    #
    # It used to be: the whole lookup sat under `except Exception: return None`,
    # so any lookup error fell through to this backend's own scheme, failed
    # there too, and surfaced as 401 Not authenticated. That is exactly what
    # happened when the auth pool ran dry -- measured at forty concurrent
    # requests, eight succeeded and thirty-two came back "Not authenticated"
    # holding a perfectly valid token. The pool itself now queues instead of
    # raising (auth/user_store.py::_acquire), so this should be rare; when it
    # does happen it must say "unavailable", not "unauthenticated".
    try:
        row = user_store.get_by_id(user_id)
    except Exception as err:  # noqa: BLE001 - reported as 503, never as 401
        logger.exception("platform user lookup failed for id=%s", user_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Could not verify the platform session: the user directory is "
                "unavailable. This is not an authentication failure -- retry."
            ),
        ) from err

    if not row or not row.get("is_active"):
        return None

    # Strict (fail-closed) check: get_user_allowed_modules() swallows lookup
    # errors and returns every module, which would grant access on a DB hiccup.
    # Admins are never restricted (None); for everyone else an unavailable
    # lookup is a 503, never an implicit grant.
    allowed_modules = None
    if row.get("role", "user") != "admin":
        try:
            permitted = user_store.is_user_module_allowed(
                row["id"], row.get("role", "user"), _SOCIAL_MONITOR_MODULE_KEY
            )
        except Exception as err:  # noqa: BLE001
            logger.exception("module permission lookup failed for id=%s", user_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Module permissions are unavailable. Retry later.",
            ) from err
        allowed_modules = [_SOCIAL_MONITOR_MODULE_KEY] if permitted else []

    return {
        "id": row["id"],
        "email": row.get("username", ""),
        "name": row.get("full_name") or row.get("username", ""),
        "role": row.get("role", "user"),
        "is_active": True,
        "created_at": row.get("created_at"),
        "allowed_modules": allowed_modules,
    }


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> dict:
    """
    Decodes the bearer token and re-fetches the user row by id from the DB
    (rather than trusting JWT claims for role/is_active), so a demotion or
    deactivation takes effect on the user's very next request.
    """
    if credentials is not None:
        bridged = _platform_user(credentials.credentials)
        if bridged is not None:
            return bridged
        try:
            payload = decode_access_token(credentials.credentials)
            user_id = int(payload.get("sub"))
            user = get_user_by_id(db, user_id)
            if user is not None and user.get("is_active"):
                return user
        except Exception:
            pass

    if not AUTH_ENFORCED:
        return _fake_dev_admin()

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = decode_access_token(credentials.credentials)
    except RuntimeError:
        # JWT_SECRET_KEY unset: this backend's own scheme is not configured, so
        # the token cannot be verified -- unauthenticated, not a 500.
        payload = None

    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user_id = int(payload.get("sub"))
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
            headers={"WWW-Authenticate": "Bearer"},
        )

    row = db.execute(
        text("""
            SELECT id, email, name, role, is_active, created_at
            FROM users
            WHERE id = :id
        """),
        {"id": user_id},
    ).mappings().first()

    if not row or not row["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return dict(row)


def require_admin(current_user: dict = Depends(get_current_user)) -> dict:

    if current_user["role"] != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )

    return current_user


def require_module_access(current_user: dict = Depends(get_current_user)) -> dict:
    """Server-side enforcement of the platform's module-level RBAC for
    Social Monitoring, mirroring the frontend's RequireModuleAccess check in
    src/router.jsx. That check alone is not a security boundary -- it only
    hides the page -- so this backend must independently refuse a
    platform-bridged user whose account has been explicitly denied the
    'social-monitor' module.

    ``allowed_modules`` is None for: an admin (never restricted), a request
    with AUTH_ENFORCED=false (dev bypass), or this backend's own login scheme
    (which predates the platform's module-permissions feature and has no
    concept of it) -- all of those pass through unrestricted, same as before
    this dependency existed. Only a platform-bridged non-admin user with an
    explicit user_module_permissions row that excludes 'social-monitor' is
    turned away here.
    """
    if current_user.get("role") == "admin":
        return current_user
    allowed_modules = current_user.get("allowed_modules")
    if allowed_modules is not None and _SOCIAL_MONITOR_MODULE_KEY not in allowed_modules:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to Social Monitoring has not been approved for this account.",
        )
    return current_user
