"""FastAPI child app for the Report Generator + Daily Digest surface.

Adapted from Summarizer-Dashboard-main/backend/main.py, which ran this as a
standalone service on port 8400. Inside Fotress_SNSF it is one of the child
apps ``unified_api.py`` dispatches to, so the standalone concerns are gone:

  * No CORS middleware -- the frontend reaches these paths same-origin through
    Vite's proxy in dev and nginx in production, exactly like /api/query.
  * No ``uvicorn.run`` entry point -- the process is started by
    ``uvicorn unified_api:app``.
  * No ``/health`` route -- /health is owned by the social app and reports for
    the whole process.

What is kept is the error-response shape (``{"error": slug, "detail": ...}``)
so this backend's failures look like every other backend's to the frontend, and
the scheduler lifespans: ``unified_api._merged_lifespan`` nests this app's
lifespan context, so both the daily-digest cron and the (separate, additive)
Alert Sessions ticker (``services/alert_session_scheduler.py``) start and stop
with the process.

Routes are all under ``/api/summarizer`` -- see routers/summarizer.py for why
they moved off ``/api/news`` and ``/api/digest``. Alert Sessions
(``routers/alert_sessions.py``) live under ``/api/summarizer/alert-sessions``,
a persistent, multi-session alternative to the single-config Daily Digest --
additive, not a replacement; the digest is untouched.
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

# DAILY DIGEST DISABLED (2026-10-18): its router and its ticker are switched off, so no digest is sent for any digest
# saved earlier and its endpoints answer 404. The settings and history rows stay in the database untouched. To bring it
# back, uncomment the five lines marked "DAILY DIGEST" in this file and remove the `_digest_disabled` dependency in routers/digest.py.
from .routers import alert_sessions, summarizer
# from .routers import digest                                     # DAILY DIGEST (1/5)
from .services import alert_session_scheduler
# from .services import scheduler as digest_scheduler             # DAILY DIGEST (2/5)

logger = logging.getLogger("backend.summarizer_main")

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
    """SUMMARIZER_SCHEDULERS_ENABLED=false turns off the Alert Sessions ticker in this process (and the
    daily-digest cron too, if the digest is re-enabled -- it is disabled at the moment). Every deployment
    pointed at the shared database otherwise runs its own copy, and each copy emails the same recipients --
    exactly one deployment per database should leave this on (the default, so existing deployments are
    unchanged)."""
    return os.environ.get("SUMMARIZER_SCHEDULERS_ENABLED", "true").strip().lower() not in {"false", "0", "no"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # A scheduler that fails to start (database unreachable, one bad settings row) must degrade
    # only itself: unified_api nests every child lifespan, so an exception here would stop the
    # whole platform from booting.
    enabled = _schedulers_enabled()
    logger.info("summarizer schedulers: %s (SUMMARIZER_SCHEDULERS_ENABLED=%r, day tz=%s). Exactly one deployment per "
                "database should have them on; set false on every other copy.",
                "ON: alert sessions run in this process (daily digest is disabled)" if enabled else "OFF",
                os.environ.get("SUMMARIZER_SCHEDULERS_ENABLED"), os.environ.get("SUMMARIZER_DAY_TZ", "Asia/Kolkata"))
    if enabled:
        for name, start in (
            # ("daily digest", digest_scheduler.start),                # DAILY DIGEST (3/5)
            ("alert session", alert_session_scheduler.start),
        ):
            try:
                start()
            except Exception:
                logger.exception("%s scheduler failed to start; continuing without it", name)
    else:
        logger.info("summarizer schedulers disabled (SUMMARIZER_SCHEDULERS_ENABLED=false)")
    yield
    if enabled:
        alert_session_scheduler.stop()
        # digest_scheduler.stop()                                      # DAILY DIGEST (4/5)


app = FastAPI(title="Summarizer Backend", lifespan=lifespan)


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
# app.include_router(digest.router)                                   # DAILY DIGEST (5/5)
app.include_router(alert_sessions.router)
