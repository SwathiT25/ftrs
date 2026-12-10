"""FastAPI child app for the Social Media Summarizer surface (Report Generator + Daily Digest +
Alert Sessions over scraped social media posts).

Ported from the standalone "Social Media Insights" app
(C:\\Fotress_merge\\social-media-integration\\sm_summarizer, previously its own service on port
8000) into this platform's unified backend, mirroring summarizer_backend/main.py's shape
exactly -- see that module's own docstring for the reasoning this one shares:

  * No CORS middleware -- reached same-origin through Vite's proxy in dev / nginx in prod.
  * No ``uvicorn.run`` entry point -- started by ``uvicorn unified_api:app``.
  * No ``/health`` route -- /health is owned by the social app for the whole process.
  * Same ``{"error": slug, "detail": ...}`` error-response shape as every other child.

Routes live under ``/api/social-summarizer`` -- a brand new top-level prefix (not nested under
``/api/summarizer``, which unified_api already routes wholesale to the News summarizer) so it
never collides with News's own Report Generator / Daily Digest / Alert Sessions.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .routers import alert_sessions, digest, summarizer
from .services import alert_session_scheduler
from .services import scheduler as digest_scheduler

logger = logging.getLogger("backend.social_summarizer_main")

_STATUS_SLUGS = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    429: "too_many_requests",
    500: "internal_server_error",
    502: "upstream_error",
    503: "service_unavailable",
    504: "gateway_timeout",
}


def _status_slug(status_code: int) -> str:
    return _STATUS_SLUGS.get(status_code, "http_error")


def _schedulers_enabled() -> bool:
    """SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED=true turns on this process's daily-digest cron and
    Alert Sessions ticker (default off). Exactly one deployment pointed at shaktidb_social may
    turn it on -- every copy runs its own scheduler and emails the same recipients."""
    # Off unless this deployment is the one that sends (2026-10-21): every copy against the same database
    # would email the same recipients, and Daily Digest is switched off platform-wide since 2026-10-18.
    return os.environ.get("SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED", "false").strip().lower() in {"true", "1", "yes"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # A scheduler that fails to start (database unreachable, one bad settings row) must degrade
    # only itself: unified_api nests every child lifespan, so an exception here would stop the
    # whole platform from booting.
    enabled = _schedulers_enabled()
    logger.info(
        "social summarizer schedulers: %s (SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED=%r). Exactly one deployment per "
        "database should have them on; set false on every other copy.",
        "ON: daily digest + alert sessions run in this process" if enabled else "OFF",
        os.environ.get("SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED"),
    )
    if enabled:
        for name, start in (
            ("social daily digest", digest_scheduler.start),
            ("social alert session", alert_session_scheduler.start),
        ):
            try:
                start()
            except Exception:
                logger.exception("%s scheduler failed to start; continuing without it", name)
    else:
        logger.info("social summarizer schedulers disabled (SOCIAL_SUMMARIZER_SCHEDULERS_ENABLED=false)")
    yield
    if enabled:
        alert_session_scheduler.stop()
        digest_scheduler.stop()


app = FastAPI(title="Social Summarizer Backend", lifespan=lifespan)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.perf_counter()
    logger.info("%s %s <- request received", request.method, request.url.path)
    response = await call_next(request)
    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    logger.info("%s %s -> %s (%.1fms)", request.method, request.url.path, response.status_code, latency_ms)
    return response


@app.exception_handler(HTTPException)
async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict) and "error" in exc.detail and "detail" in exc.detail:
        body = exc.detail
    else:
        body = {"error": _status_slug(exc.status_code), "detail": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=jsonable_encoder(body))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder({"error": "validation_error", "detail": exc.errors()}),
    )


@app.exception_handler(Exception)
async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": "internal_server_error", "detail": "An unexpected error occurred."},
    )


app.include_router(summarizer.router)
app.include_router(digest.router)
app.include_router(alert_sessions.router)
