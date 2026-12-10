"""Who may call the night-light routes (deny by default; merged into the Access Engine's table)."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_ADMINS = ("customer_admin", "platform_admin")
VIEW = "fortress_sicd.nightlight.view"
MANAGE = "fortress_sicd.nightlight.manage"           # run the collector / download, edit and remove regions, switch regions on, change the alert rules


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    s = lambda perm, roles=None: PolicySpec(permission=perm, roles_any=tuple(roles) if roles else None)
    P = "/fortress/nightlight"
    return {
        ("GET", f"{P}/storage"): s(MANAGE),
        ("GET", f"{P}/download"): s(MANAGE),                          # the Data hub (paths, what was downloaded): those who may run the collector
        ("POST", f"{P}/download/test-login"): s(MANAGE),
        ("GET", f"{P}/retention"): s(MANAGE),
        ("POST", f"{P}/retention/decision"): s(MANAGE),
        ("POST", f"{P}/retention/decision-all"): s(MANAGE),
        ("GET", f"{P}/collector"): s(MANAGE),
        ("GET", f"{P}/region-groups"): s(MANAGE), ("POST", f"{P}/region-groups"): s(MANAGE), ("PUT", f"{P}/region-groups/{{group_id}}"): s(MANAGE), ("DELETE", f"{P}/region-groups/{{group_id}}"): s(MANAGE),
        ("GET", f"{P}/users/{{user_id}}/regions"): s(MANAGE), ("PUT", f"{P}/users/{{user_id}}/regions"): s(MANAGE),
        ("GET", f"{P}/my-regions"): s(VIEW),
        ("POST", f"{P}/collector/run"): s(MANAGE),
        ("POST", f"{P}/collector/runs/{{run_id}}/cancel"): s(MANAGE),
        **{("GET", f"{P}/{p}"): s(VIEW) for p in ("status", "dates", "image/{day}", "bbox/{day}", "stats/{day}", "tier/{day}/{tier}", "raster/{day}", "maritime/eez", "maritime/fishing-bans", "maritime/lit-vs-ais/{day}", "maritime/mask/{day}", "maritime/mask-bbox/{day}", "manual-trend", "regions/{region_id}/rgb/plan", "regions/{region_id}/rgb", "regions/{region_id}/rgb/export", "regions/{region_id}/rgb/sheet", "border/overview", "border/states", "border/lines", "clip/{token}", "regions/{region_id}/light/{day}", "regions/{region_id}/spikes", "reference/{name}", "regions", "regions/daily-export", "regions/{region_id}/series", "regions/{region_id}/series/export", "events", "settings", "health", "change-hub", "change-hub/export", "spike-radar", "calibration")},
        **{("POST", f"{P}/{p}"): s(VIEW) for p in ("aoi/stats", "aoi/timeline", "aoi/timeline/export", "border/measure", "border/coverage", "rgb/plan", "rgb", "rgb/export")},
        ("PUT", f"{P}/manual-trend"): s(VIEW),
        ("DELETE", f"{P}/manual-trend"): s(VIEW),
        ("POST", f"{P}/events/{{event_id}}/feedback"): s(MANAGE),
        ("POST", f"{P}/calibration/apply"): s(MANAGE),
        ("PUT", f"{P}/settings"): s(MANAGE),
        ("POST", f"{P}/regions"): s(VIEW),                                   # anyone who may see night light can draw an area to look at; watching it is an administrator's switch
        ("GET", f"{P}/regions/export"): s(VIEW),
        ("POST", f"{P}/regions/box"): s(VIEW),
        ("POST", f"{P}/regions/import/preview"): s(MANAGE),
        ("POST", f"{P}/regions/import/commit"): s(MANAGE),
        ("PATCH", f"{P}/regions/{{region_id}}"): s(MANAGE),
        ("DELETE", f"{P}/regions/{{region_id}}"): s(MANAGE),
        ("POST", f"{P}/regions/bulk"): s(MANAGE),
        ("POST", f"{P}/reprocess"): s(MANAGE),
        # The collector's machine routes: public to the access guard ONLY because each one checks the collector bearer token (fortress.modules.imagery.feeds.api.machine.collector_only).
        ("GET", "/internal/v1/nightlight/known-nights"): PolicySpec(public=True, note="collector token, see api/internal.py"),
        ("POST", "/internal/v1/ingest/nightlight"): PolicySpec(public=True, note="collector token, see api/internal.py"),
    }
