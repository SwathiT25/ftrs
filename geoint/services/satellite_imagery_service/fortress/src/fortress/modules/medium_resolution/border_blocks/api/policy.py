"""Who may call the border/operation/reference routes (deny by default; the table is merged into the Access Engine's)."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_G, _P, _U, _D = "GET", "POST", "PUT", "DELETE"


def _spec(permission=None, *, roles_any=None) -> PolicySpec:
    return PolicySpec(permission=permission, roles_any=tuple(roles_any) if roles_any else None)


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    view, run, manage, configure = "geoint.scan.view", "geoint.scan.run", "geoint.locations.manage", "geoint.scan.configure"
    border_admins = ("customer_admin", "platform_admin")
    return {
        (_G, "/fortress/borders"): _spec(view),
        (_G, "/fortress/borders/states"): _spec(view),
        (_P, "/fortress/borders/plan"): _spec(view),
        (_P, "/fortress/borders/coverage"): _spec(view),
        (_P, "/fortress/borders/places"): _spec(view),
        (_P, "/fortress/regions/plan"): _spec(view),
        (_G, "/fortress/data/borders"): _spec(view),
        (_P, "/fortress/regions/analyse"): _spec(view),
        (_P, "/fortress/regions/ingest"): _spec(run, roles_any=border_admins),
        (_P, "/fortress/operations/{operation_id}/ingest"): _spec(run, roles_any=border_admins),
        (_P, "/fortress/operations/{operation_id}/auto"): _spec(configure, roles_any=border_admins),
        (_G, "/fortress/borders/lines"): _spec(view),
        (_G, "/fortress/operations"): _spec(view),
        (_P, "/fortress/operations"): _spec(manage),
        (_G, "/fortress/operations/{operation_id}"): _spec(view),
        (_G, "/fortress/operations/{operation_id}/targets"): _spec(view),
        (_G, "/fortress/operations/{operation_id}/results"): _spec(view),
        (_G, "/fortress/operations/{operation_id}/geometry"): _spec(view),
        (_U, "/fortress/operations/{operation_id}"): _spec(manage),
        (_P, "/fortress/operations/{operation_id}/run"): _spec(run, roles_any=border_admins),
        (_D, "/fortress/operations/{operation_id}"): _spec(manage),
        (_D, "/fortress/operations/{operation_id}/results"): _spec(manage),
        (_D, "/fortress/scan/runs/{run_id}/results"): _spec(manage),
        (_G, "/fortress/reference/layers"): _spec(view),
        (_G, "/fortress/reference/india-boundary"): _spec(None),            # any signed-in user: every map draws it
        (_G, "/fortress/reference/border-atlas"): _spec(view),
        (_P, "/fortress/reference/{layer_id}"): _spec(configure),
        (_P, "/fortress/reference/{layer_id}/restore"): _spec(configure),
    }
