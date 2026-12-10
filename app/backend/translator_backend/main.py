"""FastAPI child app for the Translator feature.

Under ``/api/translator``:

  * ``POST /translate``       -- the multi-model engine itself (Gemma /
    IndicTrans2 / Qwen fallback chain; Googletrans is wired in but inert --
    see ``engine/models/googletrans_model.py``, no Node.js runtime ships in
    this image).
  * ``GET /health``           -- per-model health snapshot.
  * ``GET /platforms``        -- the Posts Feed platform list: key/label/which
    filters each one supports.
  * ``GET /posts``            -- paginated, filtered social posts with
    original + translated text pairs, read straight from Postgres.
  * ``GET /handles`` / ``GET /keywords`` / ``GET /channels`` -- autocomplete
    suggestions for the Posts Feed filters.
  * ``POST /custom-targets``  -- persists an analyst's free-typed filter value
    to ``scraper_targets.json`` so it shows up as a suggestion next time.
  * ``GET /news/sources`` / ``GET /news/posts`` / ``GET /news/handles`` /
    ``GET /news/keywords`` / ``GET /news/channels`` -- the Posts Feed's
    second data mode (GDELT + Trusted Source articles from shaktidb_news,
    via ``news_service.py``), nested under ``/news`` so these never collide
    with News Media's own ``/api/news/*`` routes owned by a different child
    backend. Handles/keywords always return ``[]`` -- News has neither
    concept -- present only for API-shape parity with the Social Media side.

Everything here is a ported-in-tree copy of the standalone Social_Monitoring
project (now decommissioned): ``engine/`` is its ``translation_service/``
package near-verbatim, ``posts_service.py`` is the query layer out of its
``server.py``. See ``engine/core/config.py`` and ``posts_service.py`` for the
env vars each needs (``TRANSLATE_*``, ``TD_DB_*`` -- in ``backend/.env``).

Authentication reuses ``backend/auth/deps.py`` rather than introducing a
second scheme, same as every other child backend.

Error bodies follow the platform's ``{"error": slug, "detail": ...}`` shape.
"""

from __future__ import annotations

import contextlib
import logging

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from auth.deps import require_user

from . import news_service, posts_service
from .engine.core.cache import cache as trans_cache
from .engine.models.registry import registry as trans_registry
from .engine.pipeline import translator_pipeline
from .schemas import (
    CustomTargetRequest,
    CustomTargetResponse,
    HealthResponse,
    TranslateRequest,
    TranslateResponse,
)

logger = logging.getLogger("backend.translator")

router = APIRouter(prefix="/api/translator", tags=["translator"])


@router.post("/translate", response_model=TranslateResponse)
async def translate(
    payload: TranslateRequest,
    _user: dict = Depends(require_user),
) -> TranslateResponse:
    try:
        result = await translator_pipeline.translate(payload.text, payload.source_lang, payload.target_lang)
    except Exception as exc:
        logger.error("translation failed: %s", exc)
        raise HTTPException(status_code=502, detail={"error": "translation_failed", "detail": str(exc)}) from exc

    logger.info(
        "translation_success requested_source_lang=%s normalized_source_lang=%s model_used=%s "
        "script_type=%s route_reason=%s target_lang=%s latency_ms=%s",
        payload.source_lang, result.detected_language, result.model_used,
        result.script_type, result.route_reason, payload.target_lang, result.latency_ms,
    )
    return TranslateResponse(**result.model_dump())


@router.get("/health", response_model=HealthResponse)
async def health(_user: dict = Depends(require_user)) -> HealthResponse:
    snapshot = await trans_registry.health_snapshot()
    overall = "ok" if any(snapshot.values()) else "degraded"
    return HealthResponse(status=overall, models=snapshot)


@router.get("/platforms")
def platforms(_user: dict = Depends(require_user)):
    return posts_service.list_platforms()


@router.get("/posts")
def posts(
    platform: str,
    handles: str | None = None,
    keywords: str | None = None,
    channels: str | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    lang: str = "non_english",
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _user: dict = Depends(require_user),
):
    return posts_service.get_posts(
        platform=platform, handles=handles, keywords=keywords, channels=channels,
        search=search, date_from=date_from, date_to=date_to, lang=lang,
        limit=limit, offset=offset,
    )


@router.get("/handles")
def handles(platform: str, q: str = "", limit: int = 20, _user: dict = Depends(require_user)):
    return posts_service.get_handles(platform, q, limit)


@router.get("/keywords")
def keywords(platform: str, q: str = "", limit: int = 20, _user: dict = Depends(require_user)):
    return posts_service.get_keywords(platform, q, limit)


@router.get("/channels")
def channels(platform: str, q: str = "", limit: int = 20, _user: dict = Depends(require_user)):
    return posts_service.get_channels(platform, q, limit)


@router.get("/languages")
def languages(platform: str, _user: dict = Depends(require_user)):
    return posts_service.get_social_languages(platform)


@router.post("/custom-targets", response_model=CustomTargetResponse)
def custom_targets(payload: CustomTargetRequest, _user: dict = Depends(require_user)) -> CustomTargetResponse:
    added = posts_service.add_custom_target(payload.type, payload.value)
    return CustomTargetResponse(added=added, type=payload.type, value=payload.value)


@router.get("/news/sources")
def news_sources(_user: dict = Depends(require_user)):
    return news_service.list_news_sources()


@router.get("/news/posts")
def news_posts(
    platform: str,
    channels: str | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    lang: str = "non_english",
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _user: dict = Depends(require_user),
):
    return news_service.get_news_posts(
        platform=platform, channels=channels, search=search,
        date_from=date_from, date_to=date_to, lang=lang,
        limit=limit, offset=offset,
    )


@router.get("/news/handles")
def news_handles(platform: str, q: str = "", limit: int = 20, _user: dict = Depends(require_user)):
    return news_service.get_news_handles(platform, q, limit)


@router.get("/news/keywords")
def news_keywords(platform: str, q: str = "", limit: int = 20, _user: dict = Depends(require_user)):
    return news_service.get_news_keywords(platform, q, limit)


@router.get("/news/channels")
def news_channels(platform: str, q: str = "", limit: int = 20, _user: dict = Depends(require_user)):
    return news_service.get_news_channels(platform, q, limit)


@router.get("/news/languages")
def news_languages(platform: str, _user: dict = Depends(require_user)):
    return news_service.get_news_languages(platform)


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """Load the model registry and connect the (optional) Redis cache once.
    Both are best-effort: a missing Redis just disables caching, and a model
    with no configured endpoint simply fails at first call, caught by the
    circuit breaker -- neither should stop this child (or the platform) from
    starting."""
    try:
        trans_registry.load_all()
        await trans_cache.connect()
        logger.info("translator engine initialized")
    except Exception:
        logger.exception("translator engine initialization warning")
    yield
    try:
        await trans_cache.close()
    except Exception:
        pass


app = FastAPI(title="Translator Backend", lifespan=lifespan)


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
