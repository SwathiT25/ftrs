"""FastAPI app entry point: CORS, router mounting, error handling, /health.

Run with (from the ``gdelt-agentic-rag`` repo root, so ``rag_pipeline_updated``
and ``backend`` both resolve as top-level packages):

    python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload

or, using the HOST/PORT from ``.env``:

    python -m backend.main
"""

from __future__ import annotations

import logging
import os
import time
import asyncio
from contextlib import asynccontextmanager

from dotenv import load_dotenv

# Must run before importing any backend/rag_pipeline_updated module that
# reads environment variables at *import* time -- notably
# services/news_service.py, which builds its OpenSearch client as a
# module-level singleton.
load_dotenv()

# Configures level (RAG_LOG_LEVEL) and de-duplicates yukta's self-attached
# log handlers -- see services/logging_setup.py for why this must run before
# yukta.core.Agent.agent / yukta.core.memory are ever imported (they are,
# lazily, later, inside each pipeline stage's first live call).
from .services.logging_setup import configure_logging

configure_logging()

# See services/yukta_bootstrap.py for why this is more than a sys.path
# insert: rag_pipeline_updated's five Yukta factories each hardcode their own
# YUKTA_ROOT default and refuse to build unless *that* exact path is on
# sys.path, so this also patches each factory class to match YUKTA_ROOT
# from the environment.
from .services.yukta_bootstrap import configure_yukta_root

configure_yukta_root()

# Opt-in only (RAG_DEBUG_RAW_MODEL_OUTPUT=true): logs the raw planner JSON to
# the server log -- never the HTTP response -- when strict validation rejects
# it, so a deployment that keeps violating the schema can actually be
# diagnosed. See services/debug_logging.py.
from .services.debug_logging import install_if_enabled as _install_debug_logging

_install_debug_logging()

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .routers import auth, chat, country, sessions, sso, trending, users
from .services.session_store import ensure_schema

# Shared with the social app (see auth/__init__.py) - accounts live in the
# same database as the news history, so the schema is applied here too.
from auth.deps import set_auth_ready
from auth.session_store import ensure_schema as ensure_login_sessions_schema
from auth.user_store import ensure_user_schema, seed_bootstrap_admin

logger = logging.getLogger("backend.main")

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "gdelt-rag-backend starting up "
        "(RAG pipeline is NOT built yet; it lazy-initializes on the first /api/chat call)"
    )
    try:
        # The app already owns a custom lifespan, so schema setup belongs here
        # rather than in a separate startup event that Starlette may skip.
        await asyncio.to_thread(ensure_schema)
    except Exception:
        # History is observability/state, not a reason to prevent the API from
        # starting. A request will surface the database error normally.
        logger.exception("news conversation schema unavailable; continuing")

    # Separate try/except from the history schema above: identity is not
    # optional the way history is, so its failure needs its own signal. The
    # readiness flag turns "login raises an opaque psycopg2 500" into a clean
    # 503 that says what to fix.
    try:
        await asyncio.to_thread(ensure_user_schema)
        outcome = await asyncio.to_thread(seed_bootstrap_admin)
        logger.info("app_users schema ready (bootstrap admin: %s)", outcome)
        # Shares this readiness gate with app_users: login_sessions has a
        # foreign key onto it, so if one is broken the other can't be trusted
        # either.
        await asyncio.to_thread(ensure_login_sessions_schema)
        set_auth_ready(True)
    except Exception:
        set_auth_ready(False)
        logger.error(
            "app_users/login_sessions schema/seed FAILED - login, user "
            "management and session tracking will return 503. Check "
            "NEWS_PG_* connectivity, then re-run: python -m auth.seed_admin",
            exc_info=True,
        )
    yield
    logger.info("gdelt-rag-backend shutting down")


app = FastAPI(title="GDELT Agentic RAG Backend", lifespan=lifespan)

# Dev-friendly CORS: any origin may call this API. allow_credentials is kept
# False on purpose -- browsers reject the wildcard-origin + credentials
# combination outright, and this API is stateless-per-request (session_id
# travels in the JSON body, not a cookie), so nothing is lost by leaving it
# off. If you later pin exact origins and need cookies, flip both together.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.perf_counter()
    # Printed immediately, before the handler runs -- so a slow endpoint
    # (e.g. /api/chat's full live pipeline) shows proof the request actually
    # reached the server right away, instead of only after it finishes.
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
    # Keep the headers the route attached (Retry-After on a 429, WWW-Authenticate on a 401).
    return JSONResponse(status_code=exc.status_code, content=jsonable_encoder(body), headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder({"error": "validation_error", "detail": exc.errors()}),
    )


@app.exception_handler(Exception)
async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    # Full traceback goes to the server log only; the client never sees it.
    logger.exception("unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": "internal_server_error", "detail": "An unexpected error occurred."},
    )


app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(country.router)
app.include_router(users.router)
app.include_router(sessions.router)
app.include_router(sso.router)
app.include_router(trending.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8000")),
        reload=False,
    )
