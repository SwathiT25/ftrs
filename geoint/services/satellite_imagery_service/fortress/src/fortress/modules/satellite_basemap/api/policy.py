"""RBAC route policies for /fortress/satellite-basemap/*."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_VIEW = "geoint.imagery.view"


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    s = lambda perm: PolicySpec(permission=perm)  # noqa: E731
    return {
        ("GET", "/fortress/satellite-basemap/style.json"): s(_VIEW),
        ("GET", "/fortress/satellite-basemap/hybrid-style.json"): s(_VIEW),
        ("GET", "/fortress/satellite-basemap/data/{source_id}.json"): s(_VIEW),
        ("GET", "/fortress/satellite-basemap/data/{source_id}/{z}/{x}/{y}.{ext}"): s(_VIEW),
        ("GET", "/fortress/satellite-basemap/styles/{style_id}/{z}/{x}/{y}.{ext}"): s(_VIEW),
    }
