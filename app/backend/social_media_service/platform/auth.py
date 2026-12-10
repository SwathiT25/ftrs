"""Authenticated caller context — ported from Revamp's
``media_service.platform.auth`` (services/news_and_social_media_service).

Unlike Revamp's own deployment, this service does not talk to a separate
``user_service``: Destination has no such service, only the shared
``backend/auth`` module (JWT + ``app_users`` in the news database) that the
News and ADS-B/Socialmon backends already use. The port/adapter boundary
below is preserved exactly as Revamp designed it — ``get_authenticated_caller``
resolves an injected ``TokenVerifier`` off ``app.state.token_verifier`` — so
the only new code needed is the verifier implementation itself, in
``auth_adapter.py``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from fastapi import Depends, HTTPException, Request

_DEV_BEARER_TOKEN_ENV = "MEDIA_DEV_BEARER_TOKEN"


@dataclass(frozen=True)
class AuthenticatedCaller:
    """The authenticated principal behind a request."""

    user_id: str
    roles: frozenset[str] = field(default_factory=frozenset)
    scopes: frozenset[str] = field(default_factory=frozenset)
    tenant_id: str | None = None

    def has_role(self, role: str) -> bool:
        return role in self.roles

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


@runtime_checkable
class TokenVerifier(Protocol):
    """Port for turning a bearer token into an :class:`AuthenticatedCaller`."""

    async def verify(self, token: str) -> AuthenticatedCaller:  # pragma: no cover - port
        ...


class AuthenticationError(Exception):
    """The caller could not be authenticated."""


class AuthUnavailableError(Exception):
    """Authentication could not be evaluated (dependency outage, not configured)."""


async def get_authenticated_caller(request: Request) -> AuthenticatedCaller:
    """Resolve the caller identity for this request.

    A verifier is expected on ``app.state.token_verifier`` (wired in
    ``social_media_service/api.py`` from ``auth_adapter.PlatformTokenVerifier``).
    """
    caller = getattr(request.state, "authenticated_caller", None)
    if isinstance(caller, AuthenticatedCaller):
        return caller

    authorization = request.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.casefold() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail={"error": "authentication_required"})
    token = token.strip()

    # Local-dev only: a fixed shared-secret token that bypasses the platform
    # auth store entirely. Inert unless MEDIA_DEV_BEARER_TOKEN is explicitly
    # set, so it cannot silently open auth in an environment that forgot to
    # configure the real verifier.
    dev_token = os.environ.get(_DEV_BEARER_TOKEN_ENV, "").strip()
    if dev_token and token == dev_token:
        return AuthenticatedCaller(
            user_id="dev-user",
            roles=frozenset({"admin"}),
            scopes=frozenset({"media:read", "media:write"}),
        )

    verifier: Any = getattr(request.app.state, "token_verifier", None)
    if verifier is None:
        raise HTTPException(status_code=503, detail={"error": "authentication_not_configured"})
    try:
        caller = await verifier.verify(token)
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail={"error": "authentication_required"}) from exc
    except AuthUnavailableError as exc:
        raise HTTPException(status_code=503, detail={"error": "authentication_unavailable"}) from exc
    except Exception as exc:  # noqa: BLE001 - no downstream details cross the boundary
        raise HTTPException(status_code=503, detail={"error": "authentication_unavailable"}) from exc
    if not isinstance(caller, AuthenticatedCaller):
        raise HTTPException(status_code=503, detail={"error": "authentication_unavailable"})
    return caller


async def require_admin(
    caller: AuthenticatedCaller = Depends(get_authenticated_caller),
) -> AuthenticatedCaller:
    """Require an authenticated caller with the platform admin role."""
    if not caller.has_role("admin"):
        raise HTTPException(status_code=403, detail={"error": "forbidden"})
    return caller


__all__ = [
    "AuthenticatedCaller",
    "TokenVerifier",
    "AuthenticationError",
    "AuthUnavailableError",
    "get_authenticated_caller",
    "require_admin",
]
