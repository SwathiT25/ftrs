"""Authentication and security middleware for the Satellite Service.

Verifies the per-launch sidecar token via X-GeoInt-Token or Authorization: Bearer.
Uses constant-time comparison to prevent timing side channels.
"""

from __future__ import annotations

import hmac
import logging
from typing import Callable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from .config import get_settings

logger = logging.getLogger(__name__)

TOKEN_EXEMPT_PATHS = frozenset({
    "/health",
    "/api/v1/health",
    "/docs",
    "/openapi.json",
    "/redoc",
})


class SidecarTokenMiddleware(BaseHTTPMiddleware):
    """FastAPI/Starlette middleware enforcing per-launch token authentication."""

    async def dispatch(self, request: Request, call_next: Callable):
        settings = get_settings()
        token = settings.sidecar_token

        if (
            token
            and request.method != "OPTIONS"
            and request.url.path not in TOKEN_EXEMPT_PATHS
        ):
            provided = request.headers.get("x-geoint-token", "")
            if not provided:
                auth = request.headers.get("authorization", "")
                if auth.lower().startswith("bearer "):
                    provided = auth[7:].strip()

            token_bytes = token.encode("utf-8")
            provided_bytes = provided.encode("utf-8")

            if not hmac.compare_digest(provided_bytes, token_bytes):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid sidecar token"},
                )

        return await call_next(request)

