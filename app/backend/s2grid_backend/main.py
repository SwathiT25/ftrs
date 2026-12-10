"""FastAPI child app for the S2 grid map.

The query layer lives in ``service.py`` -- a near-verbatim copy of
S2_Grid-main/app.py. That file exposed its handlers through two plain dicts,
``ROUTES`` (GET, one dict of parsed query-string lists in) and ``POST_ROUTES``
(POST, one parsed JSON body in). Rather than restating 1600 lines of SQL as
typed FastAPI signatures, this module keeps those dicts as the contract and puts
a thin ASGI shell in front of them:

  * ``/api/s2/<name>`` for each GET route, ``?a=1&a=2`` re-parsed into the
    ``{key: [values]}`` shape the handlers expect.
  * ``/api/s2/<name>`` for each POST route, JSON body passed through.

**Every path is prefixed ``/api/s2``.** The standalone app owned bare ``/api/news``
and ``/api/events``; inside the unified backend those belong to news_backend, so
the prefix is what keeps ownership disjoint (see unified_api._pick_child).

Handlers are synchronous and hit Postgres, so each one is dispatched with
``run_in_threadpool`` -- otherwise a multi-second series query would block the
event loop for every other backend sharing this process.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import config, service, service_v41
from auth.deps import get_current_user

logger = logging.getLogger("backend.s2grid_main")

router = APIRouter(prefix="/api/s2", tags=["s2grid"])


def _query_multi(request: Request) -> dict[str, list[str]]:
    """Starlette's QueryParams -> the ``parse_qs`` shape service.py expects.

    The handlers read every parameter as ``(p.get("date") or [""])[0]`` and rely
    on repeated keys arriving as a list (``roots=13&roots=14``), which
    ``dict(request.query_params)`` would silently collapse to the last value.
    """
    out: dict[str, list[str]] = {}
    for key, value in request.query_params.multi_items():
        out.setdefault(key, []).append(value)
    return out


def _error(exc: Exception) -> JSONResponse:
    """Same contract the stdlib handler had: a broken query returns 500 with the
    message rather than taking the process down."""
    logger.exception("s2 route failed")
    return JSONResponse(status_code=500, content={"error": str(exc)})


def _select_routes(source: str | None = None):
    """(GET routes, POST routes) for the configured source (S2_SOURCE).

    ``thematic`` (default) is exactly service.ROUTES / POST_ROUTES. ``v41`` overlays the read endpoints that have a
    taxonomy implementation (service_v41.ROUTES); every legacy alert route stays on the legacy service, /api/alerts41/*
    is added only when S2_ALERTS_V41=true, and /api/grid is pure geometry shared by both."""
    source = source or config.s2_source()
    get_routes, post_routes = dict(service.ROUTES), dict(service.POST_ROUTES)
    if source == "v41":
        get_routes.update(service_v41.ROUTES)
        # Per-account preferences (priority sources): always on with the taxonomy source, whatever S2_ALERTS_V41 says.
        get_routes.update(service_v41.PREF_ROUTES)
        post_routes.update(service_v41.PREF_POST_ROUTES)
        if config.alerts_v41_enabled():
            # Taxonomy alerts live under their own prefix (/api/alerts41/*) with their own state; the legacy
            # /api/alerts/* routes above are untouched.
            get_routes.update(service_v41.ALERT_ROUTES)
            post_routes.update(service_v41.ALERT_POST_ROUTES)
    return get_routes, post_routes


def _register() -> None:
    """Bind one endpoint per entry in the selected GET / POST route tables."""

    def make_get(handler, with_user=False):
        async def endpoint(request: Request):
            try:
                payload = await run_in_threadpool(handler, _query_multi(request))
            except Exception as exc:  # a broken query must not take the app down
                return _error(exc)
            # default=str matches the original json.dumps(..., default=str):
            # these rows carry datetimes and Decimals straight from psycopg.
            return JSONResponse(content=_jsonable(payload))

        async def endpoint_user(request: Request, user: dict = Depends(get_current_user)):
            # Taxonomy alerts are per user: the handler gets the signed-in account (ownership, admin view).
            try:
                payload = await run_in_threadpool(handler, _query_multi(request), user)
            except Exception as exc:
                return _error(exc)
            return JSONResponse(content=_jsonable(payload))

        return endpoint_user if with_user else endpoint

    def make_post(handler, with_user=False):
        async def endpoint(request: Request):
            try:
                body = await request.json()
            except Exception:
                body = {}
            try:
                payload = await run_in_threadpool(handler, body)
            except Exception as exc:
                return _error(exc)
            return JSONResponse(content=_jsonable(payload))

        async def endpoint_user(request: Request, user: dict = Depends(get_current_user)):
            try:
                body = await request.json()
            except Exception:
                body = {}
            try:
                payload = await run_in_threadpool(handler, body, user)
            except Exception as exc:
                return _error(exc)
            return JSONResponse(content=_jsonable(payload))

        return endpoint_user if with_user else endpoint

    get_routes, post_routes = _select_routes()

    for path, handler in get_routes.items():
        suffix = path[len("/api"):]  # "/api/grid" -> "/grid"
        with_user = path.startswith(("/api/alerts41/", "/api/prefs/"))      # these take the user as a parameter (see make_get)
        # Every S2 route needs a signed-in account (reads included); the frontend's s2Get sends the bearer token.
        dependencies = [Depends(get_current_user)]
        router.add_api_route(suffix, make_get(handler, with_user), methods=["GET"], name=f"s2_get{suffix.replace('/', '_')}", dependencies=dependencies)

    for path, handler in post_routes.items():
        suffix = path[len("/api"):]
        # /api/alerts/rules is both a GET and a POST in the original route
        # tables; add_api_route keeps them as two operations on one path.
        with_user = path.startswith(("/api/alerts41/", "/api/prefs/"))
        # The existing alert model is global and has no creator/owner field;
        # any signed-in analyst can currently create/delete shared rules and
        # choose recipients. Preserve that authenticated-user contract here.
        dependencies = [Depends(get_current_user)]
        router.add_api_route(suffix, make_post(handler, with_user), methods=["POST"], name=f"s2_post{suffix.replace('/', '_')}", dependencies=dependencies)


def _jsonable(payload):
    """json.dumps(..., default=str) equivalent for JSONResponse.

    The rows come back from psycopg with datetime/date/Decimal values that
    Starlette's encoder rejects; the original serialised them with ``str``.
    """
    import datetime
    import decimal

    if isinstance(payload, dict):
        return {k: _jsonable(v) for k, v in payload.items()}
    if isinstance(payload, (list, tuple)):
        return [_jsonable(v) for v in payload]
    if isinstance(payload, (datetime.datetime, datetime.date, datetime.time, decimal.Decimal)):
        return str(payload)
    return payload


_register()


@router.get("/alerts/unread-count", dependencies=[Depends(get_current_user)])
async def alert_unread_count(after_id: int = Query(default=0, ge=0)):
    """Cursor-based count over the full shared alert log; no unread state is stored."""
    try:
        result = await run_in_threadpool(service.api_alert_unread_count, after_id)
    except Exception as exc:
        return _error(exc)
    return JSONResponse(content=_jsonable(result))


def _log_effective_config() -> None:
    """One line with the values that decide what this process serves and which alert pollers it runs, plus a warning for
    each combination that has silently done the wrong thing before: the legacy thematic alert poller switched on again.
    The source is always v41 (config.s2_source() warns once about a stale S2_SOURCE=thematic and serves v41)."""
    source = config.s2_source()
    logger.info("s2 config: source=%s day_tz=%s legacy_alerts=%s v41_alerts=%s v41_email=%s v41_schema=%s",
                source, config.s2_day_tz(), config.legacy_alerts_enabled(), config.alerts_v41_enabled(),
                config.alerts_v41_email_enabled(), os.environ.get("S2_ALERTS_V41_SCHEMA", "alerts_v41"))
    if config.legacy_alerts_enabled():
        logger.warning("The legacy thematic alert poller is ON (LEGACY_THEMATIC_ALERTS_ENABLED was changed in "
                       "s2grid_backend/config.py). Old rules will e-mail again.")


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """Taxonomy labels, the alerts schema, and the two background threads.

    ``main()`` did this before serving. Everything here is best-effort: a missing
    taxonomy file or an unreachable database must not stop the rest of the
    unified process from starting, so failures are logged and the page degrades
    to whichever panels can still be answered.
    """
    try:
        _log_effective_config()
    except Exception:
        # Diagnostics only: whatever goes wrong while describing the config must not stop the platform from booting.
        logger.exception("s2 config summary failed; continuing")
    try:
        service.load_taxonomy()
    except Exception:
        logger.exception("s2 taxonomy load failed; labels fall back to ref.*")

    # No mention_cache schema or warmer any more: the taxonomy (v41) path resolves URLs from
    # tmc.m_event_base.primary_doc and never reads or writes the mention_cache schema, which is dropped from the
    # gdelt database. Nothing here creates it again.
    #
    # Same best-effort treatment as the taxonomy load and alerts schema above: a transient failure is logged, not
    # fatal, but (like alerts) presumes S2_PG_DSN itself is valid, since the whole S2 grid page requires that
    # regardless (see CLAUDE.md's "S2 grid config is required" note).
    try:
        service_v41.ensure_prefs_schema()
        logger.info("s2 v41 prefs: schema %s ready (priority sources)", config.alerts_v41_schema())
    except Exception:
        logger.exception("s2 v41 prefs setup failed; priority sources will not load or save")

    if config.alerts_v41_enabled():
        try:
            service_v41.ensure_alerts_v41_schema()
            threading.Thread(target=service_v41.poller_v41_loop, daemon=True).start()
            from . import evg_alerts   # alerts on EVG events (All sources): its own poller, started when the pipeline finishes a new run
            threading.Thread(target=evg_alerts.poller_evg_loop, daemon=True).start()
            logger.info("s2 v41 alerts: schema %s ready, checking for newly published data every %ss (e-mail %s)",
                        config.alerts_v41_schema(), service_v41.ALERT_TICK_SECONDS,
                        "on" if config.alerts_v41_email_enabled() else "off")
        except Exception:
            logger.exception("s2 v41 alerts setup failed; the v4.1 alert poller is not running")

    if config.alerts_enabled():
        try:
            service.ensure_alerts_schema()
            # The legacy thematic poller is hard-off (config.legacy_alerts_enabled): old rules never fire. The old
            # series-cache warmer is gone too: it warmed the thematic /api/series cache from the frozen
            # filtered_ecv2_prod_metrics tables, and under v41 that route is served by service_v41 instead.
            if config.legacy_alerts_enabled():
                threading.Thread(target=service.poller_loop, daemon=True).start()
            logger.info("s2 legacy: alerts schema ready, thematic alert poller %s",
                        "ON" if config.legacy_alerts_enabled() else "OFF (hard-off in code)")
        except Exception:
            logger.exception("s2 legacy alerts schema setup failed")
    else:
        logger.info("s2 legacy alerts schema disabled (S2_PG_DSN unset or S2_ALERTS_ENABLED=false); "
                    "thematic alert poller is OFF in code either way")
    yield
    service_v41.close_alert_pool()


app = FastAPI(title="S2 Grid Backend", lifespan=lifespan)
app.include_router(router)
