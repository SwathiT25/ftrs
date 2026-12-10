"""Top-level API routing aggregator.

Routers come from two places:

* **GeoInt core slots** (always present): health, change_detection, photogrammetry, geoprocessing.
* **Customer-module slots** (present only when a module is loaded): mosaics, assistant,
  ingestion, alerts, trend_analysis, fortress.

Mount order is part of the historic behaviour and is preserved exactly: the root mounts and the
``/api/v1/satellite`` mirror used slightly different orders.
"""
from __future__ import annotations

from typing import Any, Mapping

from fastapi import APIRouter

from geoint.modules.medium_resolution.change_detection import router as change_detection_router
from geoint.modules.imagery.api.routes import router as geoprocessing_router
from geoint.modules.imagery.api.alignment import router as photogrammetry_router
from .health import router as health_router

API_PREFIX = "/api/v1/satellite"

CORE_SLOTS: dict[str, Any] = {
    "health": health_router,
    "change_detection": change_detection_router,
    "photogrammetry": photogrammetry_router,
    "geoprocessing": geoprocessing_router,
}

# Historic mount orders (kept bit-for-bit).
ROOT_ORDER = (
    "health", "mosaics", "assistant", "change_detection", "ingestion", "alerts",
    "trend_analysis", "photogrammetry", "geoprocessing", "fortress",
)
API_ORDER = (
    "health", "mosaics", "assistant", "change_detection", "ingestion", "alerts",
    "trend_analysis", "fortress", "photogrammetry", "geoprocessing",
)


def resolve_slots(module_routers: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Merge core slots with the active customer module's slots (a module may not shadow a core slot)."""
    slots = dict(CORE_SLOTS)
    for name, router in (module_routers or {}).items():
        if name in CORE_SLOTS:
            raise ValueError(f"Customer module tried to replace the GeoInt core router slot {name!r}")
        slots[name] = router
    return slots


def build_api_v1_router(slots: Mapping[str, Any]) -> APIRouter:
    router = APIRouter(prefix=API_PREFIX)
    for name in API_ORDER:
        if name in slots:
            router.include_router(slots[name])
    for name, extra in slots.items():  # slots a module added that have no historic position
        if name not in API_ORDER and name not in ROOT_ORDER:
            router.include_router(extra)
    return router


def include_root_routers(app: Any, slots: Mapping[str, Any]) -> None:
    for name in ROOT_ORDER:
        if name in slots:
            app.include_router(slots[name])
    for name, extra in slots.items():
        if name not in API_ORDER and name not in ROOT_ORDER:
            app.include_router(extra)


__all__ = [
    "API_PREFIX", "CORE_SLOTS", "ROOT_ORDER", "API_ORDER",
    "resolve_slots", "build_api_v1_router", "include_root_routers",
]
