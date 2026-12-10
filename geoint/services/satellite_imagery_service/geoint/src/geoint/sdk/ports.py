"""GeoInt SDK ports.

GeoInt engines depend on these contracts; a customer module supplies the
implementations that are inherently customer-specific. GeoInt never imports a
customer; a customer imports only ``geoint.sdk``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence, runtime_checkable

from .types import (
    ChangeRow,
    GuardScope,
    HealthCheckResult,
    JobSpec,
    LocationRow,
    MountSpec,
    MosaicRow,
    PermissionSpec,
    PolicySpec,
    PublicInfo,
    RoleTemplate,
    RouterSpec,
    Source,
)

SDK_VERSION = "1.0.0"


@runtime_checkable
class MosaicBackend(Protocol):
    """The customer's mosaic backend: location registry, catalog and source layout.

    Row shapes are the ``LocationRow`` / ``MosaicRow`` / ``ChangeRow`` typed dicts.
    ``source`` is ``"historical"`` (pre-ingested archive) or ``"live"`` (scan output).
    """

    def ensure_schema(self) -> None:
        """Create/upgrade the customer-owned catalog structures (idempotent)."""

    def locations(self, source: Source) -> list[LocationRow]: ...

    def mosaics(self, source: Source, location_id: Optional[int] = None) -> list[MosaicRow]: ...

    def mosaic(self, mosaic_id: int) -> Optional[MosaicRow]: ...

    def mosaic_counts(self, source: Source) -> dict[int, int]: ...

    def changes(self, source: Source, location_id: Optional[int] = None) -> list[ChangeRow]: ...

    def resolve_path(self, mosaic_id: int) -> str:
        """Resolve a catalog item to a raster path the GeoInt engines can read.

        Engines never see filesystem layouts or NAS conventions; they ask the customer.
        Raise ``ValueError`` (unknown id) or ``FileNotFoundError``/``OSError`` (unreadable source).
        """

    def sync_live(self, *args: Any, **kwargs: Any) -> Any:
        """Refresh the live catalog from the source filesystem (idempotent). ``location_ids=`` narrows it."""

    def database_path(self) -> str:
        """The DuckDB file that holds the catalog (used for readiness checks)."""

    def register_live_mosaic(self, *, location: Mapping[str, Any], result: Mapping[str, Any], imagery_run_id: str, provider: str = "planet") -> int:
        """Record a freshly produced live mosaic and return its (negative, stable) id."""

    def register_live_change(self, change: Mapping[str, Any], *, location_id: int) -> None:
        """Record a completed change-detection result in the live catalog."""

    def sync_historical(self, locations: list[dict[str, Any]], mosaics: list[dict[str, Any]], changes: list[dict[str, Any]]) -> dict[str, int]:
        """Mirror the protected warehouse into the historical catalog (idempotent)."""

    def register_location(self, *, location_id: int, name: str, lat: float, lon: float, radius_m: float) -> None:
        """Make a new (or renamed/moved) monitored location visible in the customer's catalog (idempotent)."""

    def unregister_location(self, location_id: int) -> None:
        """Remove a location that was added through ``register_location`` and has no imagery (idempotent)."""

    def ingestion(self) -> Any:
        """The module implementing the customer's source-layout ingestion (``ingest_mosaics``, ``ingest_annotations``,
        ``backfill_mosaic_stats``, ``validate_db``); ``None`` when the customer has no ingestion."""

    def health(self) -> list[HealthCheckResult]:
        """Reachability of the customer's imagery sources (NAS mounts, etc.)."""


@runtime_checkable
class AccessPolicy(Protocol):
    """Customer-owned access policy consumed by the Access Engine."""

    def permissions(self) -> Sequence[PermissionSpec]: ...

    def roles(self) -> Sequence[RoleTemplate]: ...

    def settings(self) -> Mapping[str, Any]:
        """The customer's ``access.json`` content (validated by the engine)."""


@runtime_checkable
class AssistantVocabulary(Protocol):
    def region_aliases(self) -> Mapping[str, Mapping[str, float]]: ...

    def terminology(self) -> Mapping[str, str]: ...


@runtime_checkable
class CustomerHooks(Protocol):
    def on_alert_created(self, alert: Mapping[str, Any]) -> None: ...

    def on_scan_completed(self, run: Mapping[str, Any]) -> None: ...


@dataclass
class ModuleManifest:
    """Everything a customer module registers into GeoInt."""

    id: str                                # "fortress_sicd"
    display_name: str                      # "Fortress_SICD"
    version: str
    requires_sdk: str                      # e.g. ">=1.0,<2"
    api_prefix: str = "/fortress"          # the module's public URL prefix (access routes live under <prefix>/access)
    routers: Sequence[RouterSpec] = ()
    mounts: Sequence[MountSpec] = ()
    on_startup: Sequence[Callable[..., Any]] = ()
    on_shutdown: Sequence[Callable[..., Any]] = ()
    background_jobs: Sequence[JobSpec] = ()
    health_checks: Sequence[Callable[[], Sequence[HealthCheckResult]]] = ()
    mosaic_backend: Optional[MosaicBackend] = None
    access_policy: Optional[AccessPolicy] = None
    assistant_vocabulary: Optional[AssistantVocabulary] = None
    hooks: Optional[CustomerHooks] = None
    guard_scope: GuardScope = field(default_factory=GuardScope)
    route_policies: Mapping[tuple[str, str], PolicySpec] = field(default_factory=dict)
    # resolver key -> callable(id: str) -> location_id | None   (used by region rules in route policies)
    region_resolvers: Mapping[str, Callable[[str], Optional[int]]] = field(default_factory=dict)
    public_info: Optional[Callable[[], PublicInfo]] = None
    engines: Sequence[str] = ()          # GeoInt engines this customer enables (see platform/engines.py)
    owns_tables: Sequence[str] = ()
    database_path: Optional[Callable[[], str]] = None   # the customer's DuckDB database (the access store lives in its `access` schema)
    assets_dir: Optional[str] = None     # directory of public branding assets (logo, favicon) served by the access routes


__all__ = [
    "SDK_VERSION",
    "MosaicBackend",
    "AccessPolicy",
    "AssistantVocabulary",
    "CustomerHooks",
    "ModuleManifest",
]
