"""The monitoring port: what GeoInt's engines need from the customer that runs the monitoring (scans, places, reviews).

GeoInt owns the engines (alerts, scheduler slot, assistant, trend) and the shared operations store. The monitoring behaviour (daily scan,
places, review, uploads, retention) belongs to the customer package, which registers it here when its manifest is built. The core only
ever calls this port; it never imports the customer.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class MonitoringProvider:
    router: Any                                   # the customer's HTTP router for the monitoring routes
    scheduler_loop: Callable[[Any], Any]          # scheduler_loop(stop_event): the one authoritative scan scheduler
    start_regrid: Callable[[], Any]               # one-time picture regrid started in the background
    runtime_enabled: Callable[[], bool]           # is the automatic daily scan switched on?
    change_geojson: Callable[..., Optional[dict]]  # the review layer of one change run, for alert exports
    sync_alerts_projection: Callable[[], int]     # mirror the customer's alerts into the generic alert list; returns how many were new
    build_alert_export: Callable[[Any], Any]      # (file name, ZIP bytes) attached to the e-mail of one customer alert
    ensure_osm_schema: Optional[Callable[[], Any]] = None   # creates the OSM monitor tables when this process runs the OSM scope
    analyses_root: Optional[Callable[[], Any]] = None       # folder of the manually processed results (meta.json per folder), for the change-history backfill


_provider: Optional[MonitoringProvider] = None


class MonitoringNotRegistered(RuntimeError):
    pass


def register(provider: MonitoringProvider) -> None:
    global _provider
    _provider = provider


def get() -> MonitoringProvider:
    if _provider is None:
        raise MonitoringNotRegistered("a customer module must register its monitoring (geoint.sdk.monitoring.register) before the scans engine is used")
    return _provider


def registered() -> bool:
    return _provider is not None
