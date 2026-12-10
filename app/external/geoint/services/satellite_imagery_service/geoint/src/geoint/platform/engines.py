"""GeoInt engine registry.

The engines (scan, alerts, trend, assistant, mosaic route shell, ingestion runner) live in GeoInt. A customer module
*enables* them by name in its manifest (``engines=(...)``); GeoInt contributes their routers, startup hooks and
background jobs. That keeps customer code free of engine imports: it implements ports and names engines.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import threading
from typing import Any, Callable

from ..sdk import JobSpec, ModuleManifest, MountSpec, RouterSpec

logger = logging.getLogger("geoint")

ENGINE_NAMES = ("mosaics", "assistant", "ingestion", "alerts", "trend_analysis", "scans")


class UnknownEngine(ValueError):
    pass


def _router_spec(name: str) -> RouterSpec:
    if name == "mosaics":
        from geoint.modules.imagery.mosaics import router
    elif name == "assistant":
        from geoint.modules.assistant.api.routes import router
    elif name == "ingestion":
        from geoint.modules.imagery.api.duckdb_ingest import router
    elif name == "alerts":
        from geoint.modules.medium_resolution.alerts import router
    elif name == "trend_analysis":
        from geoint.modules.medium_resolution.trend_analysis import router
    elif name == "scans":
        from ..sdk import monitoring

        return RouterSpec("fortress", monitoring.get().router)    # historic canonical slot name (route order is part of behaviour)
    else:  # pragma: no cover - guarded by expand_engines
        raise UnknownEngine(name)
    return RouterSpec(name, router)


# --- alert scan loop (compatibility rows) ------------------------------------------------------------------
def _start_alert_scan(app: Any):
    """The legacy alert scanner polls for new change rows and e-mails them. It is part of the AUTOMATIC scan, so the loop idles
    while that switch is off (and picks up the moment an administrator turns it on). Alerts from a scan an administrator starts
    by hand are created by the scan itself and never need this loop."""
    from geoint.modules.medium_resolution.alerts.evaluator import alert_scan_loop

    return asyncio.create_task(alert_scan_loop())


async def _stop_alert_scan(task: Any) -> None:
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# --- scan scheduler: one bounded thread (Gunicorn runs a single worker), one authoritative loop ---------------
def _start_scheduler(app: Any):
    from ..sdk import monitoring

    scheduler_loop = monitoring.get().scheduler_loop
    stop = threading.Event()
    thread = threading.Thread(target=scheduler_loop, args=(stop,), name="fortress-scheduler", daemon=True)
    thread.start()
    return stop, thread


def _stop_scheduler(handle: Any) -> None:
    stop, thread = handle
    stop.set()
    thread.join(timeout=5)


def _start_regrid(app: Any):
    """One-time picture regrid (the customer's maintenance module): does nothing unless FORTRESS_REGRID_DATE is set; a done-marker stops a repeat."""
    from ..sdk import monitoring

    return monitoring.get().start_regrid()


def _ensure_scan_schema() -> None:
    from geoint.modules.medium_resolution.store.schema import ensure_schema

    ensure_schema()


def _rag_mount() -> list[MountSpec]:
    try:
        # The mounted legacy /rag path uses the same canonical assistant pipeline as /api/v1/satellite and the
        # /assistant routes: one implementation, no divergent answers.
        from geoint.modules.assistant.api.routes import app as rag_app

        return [MountSpec("/rag", rag_app)]
    except Exception as exc:  # pragma: no cover - mirrors the previous behaviour
        logger.warning("Could not mount /rag sub-app: %s", exc)
        return []


def expand_engines(manifest: ModuleManifest) -> ModuleManifest:
    """Return the manifest with the enabled engines' routers, hooks, jobs and mounts merged in.

    Order is the historic registration order: the module's own routers/jobs first (a module may add slots such as
    ``access``), then the engines in canonical order.
    """
    wanted = tuple(manifest.engines)
    unknown = [e for e in wanted if e not in ENGINE_NAMES]
    if unknown:
        raise UnknownEngine(f"Unknown GeoInt engine(s) {unknown}; available: {list(ENGINE_NAMES)}")
    if not wanted:
        return manifest
    enabled = [e for e in ENGINE_NAMES if e in wanted]
    routers = list(manifest.routers) + [_router_spec(e) for e in enabled]
    on_startup = list(manifest.on_startup)
    jobs = list(manifest.background_jobs)
    mounts = list(manifest.mounts)
    if "scans" in enabled:
        on_startup.append(_ensure_scan_schema)
    if "alerts" in enabled:
        jobs.append(JobSpec("alert-scan", _start_alert_scan, _stop_alert_scan))
    if "scans" in enabled:
        jobs.append(JobSpec("fortress-scheduler", _start_scheduler, _stop_scheduler))
        jobs.append(JobSpec("fortress-regrid", _start_regrid, None))
    if "assistant" in enabled:
        mounts.extend(_rag_mount())
    return dataclasses.replace(manifest, routers=tuple(routers), on_startup=tuple(on_startup),
                               background_jobs=tuple(jobs), mounts=tuple(mounts))
