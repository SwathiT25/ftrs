"""Who may call the OSM routes (deny by default; merged into the Access Engine's table)."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_ADMINS = ("customer_admin", "platform_admin")


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    view, create, run = "fortress_sicd.osm.view", "fortress_sicd.osm.areas", "geoint.scan.run"          # the OSM analyst role (and administrators) hold the first two
    s = lambda perm, roles=None: PolicySpec(permission=perm, roles_any=tuple(roles) if roles else None)
    return {
        ("GET", "/fortress/osm/areas"): s(view),
        ("POST", "/fortress/osm/areas"): s(create),
        ("POST", "/fortress/osm/areas/check"): s(create),
        ("POST", "/fortress/osm/areas/preview"): s(create),
        ("PATCH", "/fortress/osm/areas/{area_id}"): s(create),          # owner or administrator, checked in the handler
        ("DELETE", "/fortress/osm/areas/{area_id}"): s(create),
        # Basemap & vector-tile replication dashboard integration (proxied from osm_liveserver_nas :8094)
        ("GET", "/fortress/osm/tiles-sync/status"): s(view),
        ("GET", "/fortress/osm/tiles-sync/regions"): s(view),
        ("GET", "/fortress/osm/tiles-sync/changes"): s(view),
        ("GET", "/fortress/osm/tiles-sync/sequences"): s(view),
        ("GET", "/fortress/osm/tiles-sync/logs"): s(run, _ADMINS),
        ("GET", "/fortress/osm/tiles-sync/report.csv"): s(run, _ADMINS),
        ("POST", "/fortress/osm/tiles-sync/run"): s(run, _ADMINS),
        ("POST", "/fortress/osm/tiles-sync/stop"): s(run, _ADMINS),
        ("GET", "/fortress/osm/tiles-sync/autosync"): s(view),
        ("PUT", "/fortress/osm/tiles-sync/autosync"): s(run, _ADMINS),
        # the "OSM Border Monitering" screen (frontend/geoint/public/osm-monitor): reads for anyone who may see changes, actions for administrators
        **{("GET", f"/fortress/osm-monitor/api/{p}"): s(view) for p in ("health", "summary", "changes", "changes/count", "changes.geojson", "export/csv", "alerts", "compare", "object/{kind}/{osm_id}/history", "object/{kind}/{osm_id}/snapshot", "object/{kind}/{osm_id}/version/{version}", "changesets", "editors", "changeset/{changeset_id}", "settings")},
        **{("POST", f"/fortress/osm-monitor/api/{p}"): s(run, _ADMINS) for p in ("run", "backfill", "stop", "purge", "test-alert", "clear-alerts", "seed-sample")},
        ("PUT", "/fortress/osm-monitor/api/settings"): s(run, _ADMINS),
        # The collector's machine routes: no person signs in here. They are public to the access guard ONLY because each one checks the collector's own
        # bearer token (api/internal.py `collector_only`, fail closed) and they sit outside every guarded URL prefix and behind the proxy's /internal block.
        ("GET", "/internal/v1/osm/watch-areas"): PolicySpec(public=True, note="collector token, see api/internal.py"),
        ("POST", "/internal/v1/ingest/osm-events"): PolicySpec(public=True, note="collector token, see api/internal.py"),
        ("POST", "/internal/v1/ingest/osm-status"): PolicySpec(public=True, note="collector token, see api/internal.py"),
    }
