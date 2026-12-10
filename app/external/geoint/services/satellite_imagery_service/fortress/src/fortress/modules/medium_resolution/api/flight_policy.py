"""Who may call the aircraft routes (deny by default; merged into the Access Engine's table)."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_ADMINS = ("customer_admin", "platform_admin")


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    view, review, compare, configure, run = "geoint.changes.view", "geoint.changes.review", "geoint.changes.compare", "geoint.scan.configure", "geoint.scan.run"
    s = lambda perm, roles=None: PolicySpec(permission=perm, roles_any=tuple(roles) if roles else None)
    return {
        ("GET", "/fortress/flight/status"): s(view),
        ("GET", "/fortress/flight/settings"): s(view),
        ("PUT", "/fortress/flight/settings"): s(configure, _ADMINS),
        ("GET", "/fortress/flight/places"): s(view),
        ("PUT", "/fortress/flight/places/{location_id}"): s(configure, _ADMINS),
        ("POST", "/fortress/flight/places/bulk"): s(configure, _ADMINS),
        ("GET", "/fortress/flight/places/{location_id}/runs"): s(view),
        ("POST", "/fortress/flight/places/{location_id}/detect"): s(run, _ADMINS),
        ("GET", "/fortress/flight/runs/{run_id}"): s(view),
        ("GET", "/fortress/flight/runs/{run_id}/detections.geojson"): s(view),
        ("POST", "/fortress/flight/detections/{detection_id}/review"): s(review),
        ("POST", "/fortress/flight/analyse"): s(compare),
    }
