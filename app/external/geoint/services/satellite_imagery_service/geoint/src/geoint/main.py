"""Satellite Intelligence Service (Unified FastAPI application).

Combines satellite processing, mosaics, photogrammetry, change detection,
and AI-assisted spatio-temporal RAG into a unified service.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import signal
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import sdk
from .sdk import monitoring as sdk_monitoring
from .api.health import router as health_router  # noqa: F401  (kept importable for compatibility)
from .api.router import build_api_v1_router, include_root_routers, resolve_slots
from geoint.modules.imagery.application.ml_ops import stop_child_server
from .platform.auth import SidecarTokenMiddleware
from .platform.config import get_settings
from .platform.customer_api import router as customer_router
from .platform.guards import install_guards
from .platform.master_db import ensure_master_runtime
from .platform.modules_loader import load_customer_runtime
from .platform.observability import configure_logging
from .platform.prod_guard import enforce as enforce_security_config
from .platform import roles

configure_logging()
logger = logging.getLogger("geoint")


async def _maybe_await(value: Any) -> Any:
    """Await ``value`` only if it is a coroutine (a started asyncio.Task is a handle, not something to await)."""
    return await value if inspect.iscoroutine(value) else value


async def _start_module(runtime: sdk.CustomerRuntime, app: FastAPI) -> list[tuple[Any, Any]]:
    """Run the customer module's startup hooks and background jobs (in registration order)."""
    started: list[tuple[Any, Any]] = []
    if not runtime.active:
        return started
    manifest = runtime.manifest
    for hook in manifest.on_startup:
        await _maybe_await(hook())
    if not roles.runs_jobs():                    # GEOINT_ROLE=web: the schema hooks above ran, the long jobs belong to the worker
        return started
    for job in manifest.background_jobs:
        handle = await _maybe_await(job.start(app))
        started.append((job, handle))
    return started


async def _stop_module(started: list[tuple[Any, Any]]) -> None:
    for job, handle in started:
        if job.stop is not None:
            await _maybe_await(job.stop(handle))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle management: initialize schemas and background loops."""
    settings = get_settings()
    runtime = sdk.current()
    scope_mode = roles.service_scope()
    logger.info("Starting %s v%s (scope=%s)", settings.service_name, "1.0.0", scope_mode)

    if scope_mode == "nightlight":
        from geoint.modules.nightlight.infrastructure.db import ensure_schema as ensure_nl_schema
        ensure_nl_schema()
        yield
        logger.info("Shutting down %s (nightlight)...", settings.service_name)
        return

    if scope_mode == "osm":
        osm_provider = sdk_monitoring.get() if sdk_monitoring.registered() else None
        if osm_provider is not None and osm_provider.ensure_osm_schema is not None:
            osm_provider.ensure_osm_schema()
        yield
        logger.info("Shutting down %s (osm)...", settings.service_name)
        return

    ensure_master_runtime(settings.mosaic_db_path)

    # Results that never reached the canonical change store (older imports) are copied once, so trend, chatbot and exports all see them.
    # It runs in the background (each step is its own short transaction) so it can never delay the start.
    from .platform.master_db import repair_canonical_store
    repair_stop = threading.Event()
    repair_thread = None
    if roles.runs_jobs():
        repair_thread = threading.Thread(target=repair_canonical_store, args=(repair_stop,), name="canonical-store-repair", daemon=True)
        repair_thread.start()

    # The module's Access Engine (only exists when its access mode is shadow/enforce): migrate + seed its own
    # store BEFORE any request or background job can reach the guard.
    if access_engine is not None:
        access_engine.start()
        if roles.runs_jobs():
            access_engine.start_background()

    # Customer-module startup: schemas, the NAS bootstrap, the alert scanner and the Fortress
    # scheduler. The Gunicorn configuration uses one backend worker, so each job is one
    # authoritative loop rather than one per request or per API worker.
    started = await _start_module(runtime, app)

    # Daily online backup of the master database (platform/backup.py): no downtime, small, verified, pruned. GEOINT_BACKUP=off disables it.
    from .platform.backup import backup_loop, backup_trigger_loop
    backup_task = asyncio.create_task(backup_loop()) if roles.runs_jobs() else None
    backup_trigger_task = asyncio.create_task(backup_trigger_loop()) if roles.runs_jobs() else None     # `tools/geoint.sh backup`
    # A NAS folder that goes "stale" inside the container is healed by restarting the container (platform/nas_watch.py).
    from .platform.nas_watch import nas_watch_loop
    nas_watch_task = asyncio.create_task(nas_watch_loop()) if roles.runs_jobs() else None
    yield

    logger.info("Shutting down %s...", settings.service_name)
    repair_stop.set()                       # let the repair finish the run it is on, then stop, before the database is closed
    if repair_thread is not None:
        await asyncio.to_thread(repair_thread.join, 30)
    for task in (backup_task, backup_trigger_task, nas_watch_task):
        if task is not None:
            task.cancel()
    await _stop_module(started)
    if access_engine is not None and roles.runs_jobs():
        await access_engine.stop_background()
    stop_child_server()


# Load the customer module (or none) before building the app: its routers are needed now.
scope_mode = roles.service_scope()
runtime = load_customer_runtime()
sdk.set_current(runtime)
# APP_ENV=production: refuse to start on any unsafe security switch (elsewhere: warn). See platform/prod_guard.py.
enforce_security_config(os.environ, effective_access_mode=runtime.access_mode if runtime.active else None)

# The module's Access Engine instance (own cookie, own store, own secrets). It is imported and built ONLY when the
# module's access mode is shadow/enforce, so GeoInt-only deployments and `off` never touch the access package.
access_engine = None
remote_introspect_url = os.environ.get("GEOINT_AUTH_INTROSPECT_URL", "").strip()
if scope_mode != "nightlight" and runtime.active and runtime.access_mode != "off":
    from .access.bootstrap import build_access_engine

    access_engine = build_access_engine(runtime)

settings = get_settings()

app = FastAPI(
    title="Satellite Intelligence Service",
    description="Unified satellite imagery, change detection, analytics, and RAG assistant.",
    version="1.0.0",
    lifespan=lifespan,
)

@app.exception_handler(Exception)
async def _unexpected_error(request: Request, exc: Exception):
    """A bug must never reach people as the bare text "Internal Server Error": answer in the API's JSON shape (the traceback is still logged)."""
    from fastapi.responses import JSONResponse

    logging.getLogger("geoint").exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "internal_error", "message": "Something went wrong on the server. Please try again."},
                        status_code=500, headers={"Cache-Control": "no-store"})


# Customer-module request guards (none unless a module's access mode is shadow/enforce).
# Added first so they sit innermost: CORS -> trusted host -> sidecar token -> guard -> router.
if scope_mode in ("nightlight", "osm") and remote_introspect_url and runtime.active and runtime.access_mode != "off":
    from .access.remote_auth import build_remote_guard

    guards = [build_remote_guard(runtime, remote_introspect_url)]
else:
    guards = [access_engine.guard()] if access_engine is not None else []
install_guards(app, guards)

# Authentication Middleware
app.add_middleware(SidecarTokenMiddleware)

# Host Security - allow open host access by default for standalone backend API
if "*" in settings.trusted_hosts or not settings.trusted_hosts:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["*"])
else:
    allowed_hosts = [
        "localhost",
        "127.0.0.1",
        "testserver",
        "satellite-service",
        "geoint-satellite-service",
        "backend",
        "backend-nl",
        "backend-osm",
        "nightlight-service",
        "osm-service",
        "geoint-backend",
        "geoint-frontend",
        "rag-assistant",
        *settings.trusted_hosts,
    ]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

# CORS Middleware - permit any external frontend when wildcard is configured or by default
is_wildcard_cors = (
    not settings.cors_origins
    or settings.cors_origins == ("*",)
    or "*" in settings.cors_origins
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if is_wildcard_cors else list(settings.cors_origins),
    allow_origin_regex=None if is_wildcard_cors else (
        r"^(http://localhost:5173|http://127\.0\.0\.1:5173"
        r"|http://localhost:5174|http://127\.0\.0\.1:5174"
        r"|tauri://localhost|http://tauri\.localhost)$"
    ),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Router slots: GeoInt core routers plus the active customer module's routers.
module_routers = {spec.name: spec.router for spec in runtime.manifest.routers} if runtime.active else {}
if scope_mode == "nightlight":
    module_routers = {k: v for k, v in module_routers.items() if "nightlight" in k}
    slots = {"health": health_router, **module_routers}
elif scope_mode == "osm":
    module_routers = {k: v for k, v in module_routers.items() if "osm" in k}
    slots = {"health": health_router, **module_routers}
else:
    if scope_mode == "mrs":
        module_routers = {k: v for k, v in module_routers.items() if "nightlight" not in k and "osm" not in k}
    if access_engine is not None:
        module_routers["access"] = access_engine.router     # <module prefix>/access/*  (login, session, admin API)
    slots = resolve_slots(module_routers)
api_v1_router = build_api_v1_router(slots)

# Identity-free module discovery (public by design; no secrets, no user data).
app.include_router(customer_router)

# Internal service-to-service endpoints on MRS backend for split Night-light/OSM backends (network-private + token-guarded)
if scope_mode not in ("nightlight", "osm"):
    import hmac as _hmac
    from fastapi import Header as _Header

    def _check_internal(x_geoint_internal_token: str = _Header(default="")) -> None:
        want = os.environ.get("GEOINT_INGEST_CONTROL_TOKEN") or os.environ.get("GEOINT_INGEST_TOKEN") or ""
        if not want or not _hmac.compare_digest(x_geoint_internal_token.encode(), want.encode()):
            raise HTTPException(status_code=401, detail="internal token required")

    @app.post("/internal/v1/auth/introspect", include_in_schema=False)
    def internal_auth_introspect(body: dict[str, Any], x_geoint_internal_token: str = _Header(default="")) -> dict[str, Any]:
        _check_internal(x_geoint_internal_token)
        if access_engine is None:
            return {"authenticated": False}
        hdrs = body.get("headers") or {}
        fake_scope = {
            "type": "http",
            "headers": [(str(k).lower().encode("latin-1"), str(v).encode("latin-1")) for k, v in hdrs.items()],
        }
        guard = access_engine.guard().middleware(app)
        p = guard._credentials(fake_scope, None)
        if p is None:
            return {"authenticated": False}
        return {
            "authenticated": True,
            "subject": p.subject,
            "actor": p.actor,
            "kind": p.kind,
            "roles": sorted(p.roles),
            "permissions": sorted(p.permissions),
            "locations": list(p.locations) if p.locations is not None else None,
            "csrf": p.csrf,
            "restricted": bool(p.restricted),
        }

    @app.post("/internal/v1/alerts/notice", include_in_schema=False)
    def internal_alerts_notice(body: dict[str, Any], x_geoint_internal_token: str = _Header(default="")) -> dict[str, Any]:
        _check_internal(x_geoint_internal_token)
        from .sdk.core import alerts_service as _alerts
        if body.get("send_email"):
            ok, err = _alerts.send_notice_email(str(body.get("title") or ""), str(body.get("body") or ""), str(body.get("page") or ""), kind=str(body.get("kind") or "nightlight"))
            return {"sent": ok, "error": err}
        alert_id, made = _alerts.create_notice_alert_record(
            source=str(body.get("source") or _alerts.NIGHTLIGHT_SOURCE),
            key=str(body.get("key") or ""),
            title=str(body.get("title") or ""),
            before_date=body.get("before_date"),
            after_date=body.get("after_date"),
            deep_link=str(body.get("deep_link") or "/#/nightlight"),
            count=int(body.get("count") or 0),
            location_id=body.get("location_id"),
        )
        return {"alert_id": alert_id, "created": made}

# Destructive browser QA is permitted only on a disposable deployment that
# explicitly opts in. The harness checks this marker before it creates users.
if os.getenv("GEOINT_QA_SANDBOX", "").strip().lower() in {"1", "true", "yes"}:
    @app.get("/__qa__", include_in_schema=False)
    def qa_sandbox_marker():
        return {"qa_sandbox": True}

# Mount new domain-driven REST API (/api/v1/satellite/*)
app.include_router(api_v1_router)

# Mount root routers for 100% backward compatibility with frontend reverse-proxy
include_root_routers(app, slots)

# Customer-module sub-apps (Fortress_SICD mounts the legacy /rag assistant here).
if scope_mode not in ("nightlight", "osm") and runtime.active:
    for _mount in runtime.manifest.mounts:
        app.mount(_mount.path, _mount.app)


# Legacy Sidecar Endpoints (for processing dialog compatibility)
class RunRequest(BaseModel):
    algorithm_id: str
    parameters: dict = {}


@app.get("/algorithms")
def algorithms():
    return {
        "algorithms": [
            {
                "id": "calculate-bounds",
                "name": "Calculate layer bounds",
                "description": "GDAL/GeoPandas-backed bounds",
            },
            {
                "id": "buffer",
                "name": "Buffer",
                "description": "GeoPandas buffer",
            },
            {
                "id": "reproject",
                "name": "Reproject",
                "description": "GDAL warp",
            },
        ]
    }


@app.post("/run")
def run_algorithm(req: RunRequest):
    raise HTTPException(
        status_code=501,
        detail={
            "message": "Sidecar /run not implemented yet",
            "algorithm_id": req.algorithm_id,
            "planned": [
                "GDAL",
                "Rasterio",
                "GeoPandas",
                "DuckDB Spatial",
                "WhiteboxTools",
                "Leafmap",
                "GeoAI",
                "SamGeo",
            ],
        },
    )


@app.post("/shutdown")
def shutdown():
    """Request graceful shutdown of the process."""
    stop_child_server()

    def _terminate():
        time.sleep(0.2)
        signal.raise_signal(signal.SIGINT)

    threading.Thread(target=_terminate, daemon=True).start()
    return {"status": "shutting_down"}


def run():
    import uvicorn

    uvicorn.run(
        "geoint.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    run()
