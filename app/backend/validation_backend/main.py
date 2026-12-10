"""FastAPI child app for analyst article validation (the S2 popup's "Validate" drawer).

Endpoints under ``/api/validation``:

  * ``POST /submit``        save the whole review at once, atomically (any signed-in account)
  * ``PUT  /article``       save one wizard step (any signed-in account)
  * ``GET  /article?url=``  the caller's own saved row for an article
  * ``GET  /article-text?url=``  the stored text of an article, for the drawer's reader panel (read-only)
  * ``POST /mine``          which of these article URLs the caller has validated
  * ``GET  /all``           every row, newest first (admin only)
  * ``POST /evg/submit``, ``GET /evg/event``, ``POST /evg/mine``, ``GET /evg/all``  the same for EVG events (one row per event and user)
  * ``GET  /places``        place search (typeahead) for the "correct place" field, any signed-in account
  * ``GET  /places/nearest``  the closest known place to a coordinate (checks hand-typed coordinates)

Identity comes from the bearer token (``auth.deps``), never from the body. Error
bodies follow the platform's ``{"error": slug, "detail": ...}`` shape.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from auth.deps import require_admin, require_user

from . import article_text, evg_validation, places, store
from .schemas import MineIn, ValidationStepIn, ValidationSubmitIn

logger = logging.getLogger("backend.validation")

router = APIRouter(prefix="/api/validation", tags=["validation"])


def _unavailable(exc: Exception) -> HTTPException:
    logger.error("article validation store unavailable: %s", exc.__class__.__name__)
    return HTTPException(
        status_code=503,
        detail={"error": "service_unavailable", "detail": "Could not reach the validation store. Try again."},
    )


def _uid(user: dict) -> int:
    try:
        return int(user["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=403,
            detail={"error": "no_account", "detail": "This request needs a signed-in account."},
        ) from exc


def _name(user: dict) -> str:
    return str(user.get("full_name") or user.get("username") or "")


@router.put("/article")
async def save_step(payload: ValidationStepIn, user: dict = Depends(require_user)):
    data = payload.model_dump(mode="json")
    try:
        row = await asyncio.to_thread(store.upsert_step, _uid(user), _name(user), data)
    except store.StepLocked as exc:
        raise HTTPException(status_code=409, detail={"error": exc.code, "detail": exc.detail}) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validation": jsonable_encoder(row)}


@router.post("/submit")
async def submit(payload: ValidationSubmitIn, user: dict = Depends(require_user)):
    """The drawer's final Save: the whole review at once, atomically."""
    data = payload.model_dump(mode="json")
    try:
        row = await asyncio.to_thread(store.submit_all, _uid(user), _name(user), data)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validation": jsonable_encoder(row)}


@router.get("/article")
async def get_article(url: str = Query(min_length=1, max_length=2048), user: dict = Depends(require_user)):
    try:
        row = await asyncio.to_thread(store.get_mine, url.strip(), _uid(user))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validation": jsonable_encoder(row) if row else None}


@router.get("/article-text")
async def get_article_text(url: str = Query(min_length=1, max_length=2048), _user: dict = Depends(require_user)):
    """The scraped text of the article behind a map row, so an analyst can read it beside the validation form.
    ``found: false`` is a normal answer (the article was never scraped), not an error."""
    try:
        return jsonable_encoder(await asyncio.to_thread(article_text.get_article_text, url.strip()))
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc


@router.post("/mine")
async def mine(payload: MineIn, user: dict = Depends(require_user)):
    try:
        found = await asyncio.to_thread(store.mine_summary, payload.urls, _uid(user))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validated": found}


@router.get("/all")
async def list_all(
    limit: int = Query(100, ge=1, le=store.MAX_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    url: str | None = Query(None, max_length=2048),
    _admin: dict = Depends(require_admin),
):
    try:
        rows = await asyncio.to_thread(store.list_all, limit, offset, url.strip() if url else None)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validations": jsonable_encoder(rows), "limit": limit, "offset": offset}


# ---- EVG events (the "Validate" button in the EVG map popup): one row per (event, user) in evg_validation ------------------

@router.post("/evg/submit")
async def evg_submit(payload: evg_validation.EvgValidationIn, user: dict = Depends(require_user)):
    try:
        row = await asyncio.to_thread(evg_validation.submit, payload, _uid(user), _name(user))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validation": jsonable_encoder(row)}


@router.get("/evg/event")
async def evg_get(event_id: str = Query(min_length=1, max_length=200), user: dict = Depends(require_user)):
    try:
        row = await asyncio.to_thread(evg_validation.get_mine, event_id.strip(), _uid(user))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validation": jsonable_encoder(row)}


@router.post("/evg/mine")
async def evg_mine(payload: evg_validation.EvgMineIn, user: dict = Depends(require_user)):
    try:
        found = await asyncio.to_thread(evg_validation.mine_summary, payload.event_ids, _uid(user))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validated": found}


@router.get("/evg/all")
async def evg_all(
    limit: int = Query(100, ge=1, le=store.MAX_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    event_id: str | None = Query(None, max_length=200),
    _admin: dict = Depends(require_admin),
):
    try:
        rows = await asyncio.to_thread(evg_validation.list_all, limit, offset, event_id.strip() if event_id else None)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"validations": jsonable_encoder(rows), "limit": limit, "offset": offset}


def _places_unavailable(exc: Exception) -> HTTPException:
    logger.error("place search unavailable: %s", exc.__class__.__name__)
    return HTTPException(
        status_code=503,
        detail={"error": "service_unavailable", "detail": "Place search is not available right now. You can still type the place."},
    )


@router.get("/places")
async def search_places(
    q: str = Query("", max_length=places.MAX_QUERY_CHARS),
    kind: str = Query("any", pattern="^(any|country)$"),
    limit: int = Query(8, ge=1, le=places.MAX_LIMIT),
    iso2: str = Query("", max_length=2, pattern="^[A-Za-z]*$"),
    near: str = Query("", max_length=40, pattern=r"^(-?\d+(\.\d+)?,-?\d+(\.\d+)?)?$"),
    _user: dict = Depends(require_user),
):
    """Typeahead: places whose name starts with ``q`` (``"Patna, Bihar"`` narrows by the rest). ``near`` = "lat,lon" and
    ``iso2`` only order ties (closer / same country first)."""
    near_pt = tuple(float(x) for x in near.split(",")) if near else None
    try:
        found = await asyncio.to_thread(places.search, q, kind=kind, limit=limit, iso2=iso2, near=near_pt)
    except Exception as exc:  # noqa: BLE001
        raise _places_unavailable(exc) from exc
    return {"places": found}


@router.get("/places/nearest")
async def nearest_place(lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180), _user: dict = Depends(require_user)):
    try:
        found = await asyncio.to_thread(places.nearest, lat, lon)
    except Exception as exc:  # noqa: BLE001
        raise _places_unavailable(exc) from exc
    return {"place": found}


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """Apply the migration at startup, best-effort: log and continue, retry on first write."""
    try:
        await asyncio.to_thread(store.ensure_schema)
    except Exception:
        logger.exception("article_validation migration failed; retrying on first use")
    yield


app = FastAPI(title="Article Validation Backend", lifespan=lifespan)


@app.exception_handler(HTTPException)
async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict) and "error" in exc.detail:
        body = exc.detail
    else:
        body = {"error": "http_error", "detail": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=jsonable_encoder(body))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder({"error": "validation_error", "detail": exc.errors()}),
    )


app.include_router(router)
