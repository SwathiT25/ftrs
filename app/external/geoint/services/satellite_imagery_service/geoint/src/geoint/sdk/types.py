"""Typed data contracts shared between GeoInt engines and customer modules.

Everything here is plain data: no behaviour, no imports of engine internals.
The row shapes intentionally mirror the existing catalog rows so the Stage-A
adapter can wrap today's code without translating anything.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional, TypedDict

Source = Literal["historical", "live"]


class LocationRow(TypedDict, total=False):
    location_id: int
    location_name: str
    center_lat: Optional[float]
    center_lon: Optional[float]
    radius_m: Optional[float]
    source: str


class MosaicRow(TypedDict, total=False):
    mosaic_id: int
    location_id: int
    mosaic_no: Optional[int]
    acquisition_date: str          # ISO date
    zoom_level: int
    mosaic_path: str
    preview_path: Optional[str]
    cog_path: Optional[str]
    worldfile_path: Optional[str]
    provider: Optional[str]
    imagery_run_id: Optional[str]
    source: str


class ChangeRow(TypedDict, total=False):
    change_id: str
    location_id: int
    before_date: Optional[str]
    after_date: Optional[str]
    status: Optional[str]
    changed_area_sq_m: Optional[float]
    changed_area_percent: Optional[float]
    geojson_path: Optional[str]
    shapefile_manifest_path: Optional[str]
    output_root: Optional[str]


@dataclass(frozen=True)
class HealthCheckResult:
    name: str
    ok: bool
    detail: str = ""
    severity: Literal["info", "warning", "error"] = "info"


@dataclass(frozen=True)
class PermissionSpec:
    """A permission a module contributes to its access domain."""
    permission_id: str                 # "<module_id>.<area>.<action>"
    category: str
    description: str = ""


@dataclass(frozen=True)
class RoleTemplate:
    role_id: str
    name: str
    permissions: tuple[str, ...]
    label: Optional[str] = None
    description: str = ""
    region_scope: Literal["granted", "all"] = "granted"
    is_system: bool = True
    # "*" in ``permissions`` means every permission known to the access domain; ``exclude`` removes some.
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True)
class RouterSpec:
    """One FastAPI router a module contributes, in canonical mount order."""
    name: str                          # canonical slot, e.g. "mosaics", "alerts", "fortress"
    router: Any
    mirror_under_api_prefix: bool = True   # also mounted under /api/v1/satellite (historic behaviour)


@dataclass(frozen=True)
class MountSpec:
    path: str                          # e.g. "/rag"
    app: Any


@dataclass(frozen=True)
class JobSpec:
    """A background job a module wants run for the life of the process."""
    name: str
    start: Any                         # callable(app) -> handle (may be async)
    stop: Any = None                   # callable(handle) -> None (may be async)


@dataclass
class PolicySpec:
    """Authorization requirement for one route (resolved by the module's access domain).

    ``permission`` may be one id, a tuple (ALL required) or ``None`` (any authenticated caller).
    ``region`` is ``"<resolver>:<path-or-query-param>"``; the module's ``region_resolvers`` map the id to a
    location, and a location outside the caller's scope yields 404 with ``not_found`` as the body so that
    the response is byte-identical to what the handler returns for a genuinely missing id.
    """
    permission: Any = None
    region: Optional[str] = None
    public: bool = False
    step_up: bool = False              # require a recent re-authentication (admin writes)
    restricted_ok: bool = False        # usable from a restricted session (the forced password change)
    roles_any: Optional[tuple[str, ...]] = None  # optional explicit role gate in addition to permissions
    not_found: str = "Not Found"
    note: str = ""


@dataclass
class GuardScope:
    """Which request paths a module's access guard may act on."""
    prefixes: tuple[str, ...] = ()
    shared_gis_prefixes: tuple[str, ...] = ()
    public_paths: tuple[str, ...] = ()


@dataclass
class PublicInfo:
    """Identity-free information the browser may read before any login."""
    id: str
    display_name: str
    version: str
    access_mode: str = "off"
    branding: dict[str, Any] = field(default_factory=dict)
    terminology: dict[str, str] = field(default_factory=dict)
    features: dict[str, Any] = field(default_factory=dict)
    sdk: str = ""
    api_prefix: str = ""               # the module's public URL prefix; its access routes live under <api_prefix>/access
