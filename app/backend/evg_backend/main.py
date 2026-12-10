"""FastAPI shell for the EVG read API, mounted at /api/evg/* (see unified_api.py) or run standalone for local tests:

    cd backend && EVG_DEV_NOAUTH=1 .venv/bin/uvicorn evg_backend.main:app --port 8310

Every route requires the platform bearer token (auth.deps.get_current_user) unless EVG_DEV_NOAUTH=1, which exists for local testing only,
is off by default, and is announced in the log at startup.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, PlainTextResponse

from . import config, service

logger = logging.getLogger("backend.evg_main")


async def _no_auth():
    return {"id": 0, "role": "admin", "username": "dev-noauth"}


def _auth_dependency():
    if config.dev_noauth():
        logger.warning("EVG_DEV_NOAUTH=1: EVG routes are NOT authenticated (local testing only)")
        return _no_auth
    from auth.deps import get_current_user   # imported lazily: keeps this module importable with no .env (offline tests)
    return get_current_user


_auth = _auth_dependency()
router = APIRouter(prefix="/api/evg", tags=["evg"], dependencies=[Depends(_auth)])


def _multi(request: Request) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in request.query_params.multi_items():
        out.setdefault(k, []).append(v)
    return out


def _dt_json(v: datetime) -> str:
    """A naive datetime from a `timestamp without time zone` column is UTC in this schema; send it with the offset so a browser never reads it in its own zone."""
    return (v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v).isoformat()


JSON_ENCODERS = {datetime: _dt_json}


def _error(exc: Exception) -> JSONResponse:
    logger.exception("evg route failed")
    return JSONResponse(status_code=500, content={"error": str(exc)})


async def _run(fn, p):
    try:
        return JSONResponse(content=jsonable_encoder(await run_in_threadpool(fn, p), custom_encoder=JSON_ENCODERS))
    except config.ConfigError as e:
        return JSONResponse(status_code=503, content={"error": str(e)})
    except Exception as e:  # noqa: BLE001
        return _error(e)


def _register():
    for name in ("meta", "filters", "map", "events", "actors", "stories", "series", "daily", "movers", "pipeline", "coverage", "article", "tracking", "taxa", "countries"):
        fn = service.ROUTES[name]

        async def endpoint(request: Request, _fn=fn):
            return await _run(_fn, _multi(request))
        router.add_api_route(f"/{name}", endpoint, methods=["GET"], name=f"evg_{name}")

    @router.get("/event/{event_id}")
    async def event(event_id: str, request: Request):
        p = _multi(request); p["id"] = [event_id]
        return await _run(service.ROUTES["event"], p)

    @router.get("/story/{story_id}")
    async def story(story_id: str, request: Request):
        p = _multi(request); p["id"] = [story_id]
        return await _run(service.ROUTES["story"], p)

    @router.get("/export/{table}.csv")
    async def export(table: str):
        try:
            body = await run_in_threadpool(service.export_csv, table)
        except Exception as e:  # noqa: BLE001
            return _error(e)
        if body is None:
            return JSONResponse(status_code=404, content={"error": "unknown table", "tables": sorted(service.EXPORTS)})
        return PlainTextResponse(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="evg_{table}.csv"'})


_register()

app = FastAPI(title="EVG event intelligence (read-only)", docs_url=None, redoc_url=None)
app.include_router(router)
