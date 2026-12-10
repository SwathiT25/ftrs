"""FastAPI child app: Report Generator alerts as notifications (the News and Social alert-session runs of the caller).

  * ``GET  /api/report-alerts/feed?status=&date=&limit=``  the caller's alerts, newest first, each with ``seen``
  * ``GET  /api/report-alerts/days?days=``                 per day: total and unseen
  * ``GET  /api/report-alerts/unread``                     {count, today}
  * ``POST /api/report-alerts/seen``                       {keys:[...]} or {all:true, date?}: mark the caller's own as seen
  * ``GET  /api/report-alerts/run?source=&id=``            one alert in full: summary, references, what it watches

Identity comes from the bearer token; an account only ever sees and marks its own alerts.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from auth.deps import require_user

from . import store

logger = logging.getLogger("backend.report_alerts")
router = APIRouter(prefix="/api/report-alerts", tags=["report-alerts"])
DAY_RE = r"^\d{4}-\d{2}-\d{2}$"


def _uid(user: dict) -> int:
    try:
        return int(user["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=403, detail={"error": "no_account", "detail": "This request needs a signed-in account."}) from exc


def _unavailable(exc: Exception) -> HTTPException:
    logger.error("report alerts unavailable: %s", exc.__class__.__name__)
    return HTTPException(status_code=503, detail={"error": "service_unavailable", "detail": "Report alerts are not available right now."})


class SeenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keys: list[str] = Field(default_factory=list, max_length=500)
    all: bool = False
    date: str | None = Field(default=None, pattern=DAY_RE)


@router.get("/feed")
async def get_feed(status: Literal["all", "unseen", "seen"] = "all", date: str | None = Query(None, pattern=DAY_RE),
                   limit: int = Query(100, ge=1, le=store.MAX_FEED), user: dict = Depends(require_user)):
    try:
        items = await asyncio.to_thread(store.feed, _uid(user), status=status, day=date, limit=limit)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"items": jsonable_encoder(items), "tz": store.day_tz()}


@router.get("/days")
async def get_days(days: int = Query(30, ge=1, le=store.MAX_DAYS), user: dict = Depends(require_user)):
    try:
        out = await asyncio.to_thread(store.days, _uid(user), days)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"days": out, "tz": store.day_tz()}


@router.get("/unread")
async def get_unread(user: dict = Depends(require_user)):
    try:
        return await asyncio.to_thread(store.unread, _uid(user))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc


@router.post("/seen")
async def post_seen(body: SeenIn, user: dict = Depends(require_user)):
    if not body.all and not body.keys:
        raise HTTPException(status_code=422, detail={"error": "validation_error", "detail": "send keys or all: true"})
    try:
        n = await asyncio.to_thread(store.mark_seen, _uid(user), body.keys, all_=body.all, day=body.date)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"marked": n}


@router.get("/run")
async def get_run(source: Literal["news", "social"], id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,64}$"), user: dict = Depends(require_user)):
    try:
        item = await asyncio.to_thread(store.detail, _uid(user), source, id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    if item is None:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "That alert was not found."})
    return {"run": jsonable_encoder(item)}


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """Create the read-mark table and seed it (everything that exists now counts as seen), best effort: log and retry on first use."""
    try:
        await asyncio.to_thread(store.ensure_schema)
    except Exception:
        logger.exception("report alert schema setup failed; retrying on first use")
    yield


app = FastAPI(title="Report Alerts Backend", lifespan=lifespan)


@app.exception_handler(HTTPException)
async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    body = exc.detail if isinstance(exc.detail, dict) and "error" in exc.detail else {"error": "http_error", "detail": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=jsonable_encoder(body))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content=jsonable_encoder({"error": "validation_error", "detail": exc.errors()}))


app.include_router(router)
