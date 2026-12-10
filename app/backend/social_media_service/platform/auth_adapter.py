"""Adapter binding Revamp's ``TokenVerifier`` port (``platform/auth.py``) to
Destination's existing shared auth module (``backend/auth``).

Destination has no separate user_service — accounts live in ``app_users`` in
the news Postgres database, verified by JWT via ``backend/auth/security.py``
and re-read on every request via ``backend/auth/user_store.py`` (the same two
calls the News/ADS-B/Socialmon backends already make through
``backend/auth/deps.py:get_current_user``). This module makes the identical
two calls and adapts the result into an ``AuthenticatedCaller``, so Social
signs in through exactly the same account store as every other module in the
unified backend — one login, shared everywhere.
"""

from __future__ import annotations

import asyncio
import logging

from auth.deps import is_auth_ready
from auth.security import TokenError, TokenExpired, decode_access_token
from auth.user_store import user_store

from social_media_service.platform.auth import (
    AuthenticatedCaller,
    AuthenticationError,
    AuthUnavailableError,
)

logger = logging.getLogger("social_media_service.auth_adapter")


class PlatformTokenVerifier:
    """Verifies a bearer token against Destination's shared ``app_users`` store."""

    async def verify(self, token: str) -> AuthenticatedCaller:
        # Same readiness gate `auth/deps.py:get_current_user` applies: if the
        # app_users schema/seed failed at startup, fail closed with 503
        # rather than letting every login attempt crash on a missing table.
        if not await asyncio.to_thread(is_auth_ready):
            raise AuthUnavailableError("auth schema not ready")
        try:
            claims = decode_access_token(token)
        except TokenExpired as exc:
            raise AuthenticationError("token expired") from exc
        except TokenError as exc:
            raise AuthenticationError("invalid token") from exc

        try:
            user = await asyncio.to_thread(user_store.get_by_id, int(claims["sub"]))
        except Exception as exc:  # noqa: BLE001 - a lookup failure is "unavailable", not "invalid"
            logger.exception("platform user lookup failed while verifying a Social request")
            raise AuthUnavailableError("user lookup failed") from exc

        if user is None:
            raise AuthenticationError("account no longer exists")
        if not user.get("is_active", False):
            raise AuthenticationError("account disabled")

        role = user.get("role", "user")
        return AuthenticatedCaller(
            user_id=str(user["id"]),
            roles=frozenset({role}),
            scopes=frozenset({"media:read", "media:write"}),
        )


__all__ = ["PlatformTokenVerifier"]
