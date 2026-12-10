"""FastAPI entry point for the standalone Summarizer backend.

Trimmed from Fotress_SNSF's backend/news_backend/main.py -- CORS, request
logging, and the same error-handling shape, but only the summarizer and
digest routers (no chat/country/news routers, no Postgres session store,
no yukta_bootstrap: none of those are used by GET /api/news/date-bounds,
POST /api/news/summarize, or /api/digest/*).

The lifespan starts/stops the daily digest scheduler (news_backend/services
/scheduler.py) -- see DailyDigest.jsx on the frontend for the keyword/time/
email settings it reads.

Run with:
    uvicorn main:app --host 0.0.0.0 --port 8400 --reload
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=os.environ.get("RAG_LOG_LEVEL", "INFO"))

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from news_backend.routers import digest, summarizer
from news_backend.services import scheduler as digest_scheduler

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
    digest_scheduler.start()
    yield
    digest_scheduler.stop()


app = FastAPI(title="Summarizer Backend", lifespan=lifespan)

# Dev-friendly CORS: any origin may call this API. Stateless-per-request (no
# cookies/session), so allow_credentials stays False -- same reasoning as
# the source repo's news_backend/main.py.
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


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8400")),
        reload=False,
    )
