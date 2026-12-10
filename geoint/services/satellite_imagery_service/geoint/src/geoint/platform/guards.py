"""Neutral request-guard seam.

This is the *only* identity-related hook in GeoInt core, and it carries no user
concepts: a customer module may register a pure-ASGI guard together with the
URL scope it protects. With no module loaded, or a module whose access mode is
``off``, no guard is registered and core behaves exactly as an open service.

Paths are normalised before matching so that a guard sees the historic
``/api/v1/satellite/<x>`` mirror mounts as ``/<x>``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Sequence

from ..sdk import GuardScope

API_PREFIX = "/api/v1/satellite"

ASGIApp = Callable[..., Any]


def normalise_path(path: str) -> str:
    if path == API_PREFIX:
        return "/"
    if path.startswith(API_PREFIX + "/"):
        return path[len(API_PREFIX):]
    return path


def _matches(path: str, prefixes: Sequence[str]) -> bool:
    for prefix in prefixes:
        if prefix.endswith("/"):
            if path.startswith(prefix) or path == prefix.rstrip("/"):
                return True
        elif path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def path_in_scope(path: str, scope: GuardScope, *, include_shared_gis: bool) -> bool:
    norm = normalise_path(path)
    if _matches(norm, scope.public_paths):
        return True  # the guard must see public paths too so it can pass them explicitly
    if _matches(norm, scope.prefixes):
        return True
    return include_shared_gis and _matches(norm, scope.shared_gis_prefixes)


@dataclass
class Guard:
    domain_id: str
    scope: GuardScope
    middleware: Callable[[ASGIApp], ASGIApp]     # factory: next_app -> guarded_app
    include_shared_gis: bool = True
    # Optional path predicate overriding the default scope matching (used by the access engine).
    in_scope: Callable[[str], bool] | None = None


class GuardDispatcher:
    """Pure ASGI middleware (streaming/SSE safe) that routes requests through registered guards."""

    def __init__(self, app: ASGIApp, guards: Sequence[Guard]):
        self.app = app
        self._chains: list[tuple[Guard, ASGIApp]] = [(g, g.middleware(app)) for g in guards]

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"} or not self._chains:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        for guard, guarded in self._chains:
            hit = guard.in_scope(path) if guard.in_scope else path_in_scope(path, guard.scope, include_shared_gis=guard.include_shared_gis)
            if hit:
                await guarded(scope, receive, send)
                return
        await self.app(scope, receive, send)


def install_guards(app: Any, guards: Sequence[Guard]) -> None:
    """Install the dispatcher only when at least one guard exists (zero overhead otherwise)."""
    if guards:
        app.add_middleware(GuardDispatcher, guards=list(guards))
