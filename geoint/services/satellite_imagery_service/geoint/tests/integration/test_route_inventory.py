"""The module-loaded app must expose exactly today's route table (plus the public /customer route)."""
from __future__ import annotations

from geoint.main import app
from geoint.platform.route_inventory import collect_routes

from ..helpers import baseline_route_pairs, probe

_ROUTES = """
import json
from geoint.main import app
from geoint.platform.route_inventory import collect_routes
print(json.dumps(sorted({(r.method, r.path) for r in collect_routes(app)})))
"""


def test_route_table_matches_baseline(tmp_path):
    # The access routes only exist while sign-in is enforced, whatever the surrounding environment says: ask a fresh process.
    db = str(tmp_path / "m.duckdb")
    out = probe(_ROUTES, {"GEOINT_ACCESS_MODE": "enforce", "ACCESS_PEPPER": "route-inventory-test-pepper-0123456789abcdef", "GEOINT_MASTER_DB_PATH": db,
                          "GEOINT_MOSAIC_DB_PATH": db, "FORTRESS_PUBLIC_BASE_URL": "http://x", "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "cust")})
    current = {(m, p) for m, p in out}
    baseline = baseline_route_pairs()
    assert baseline - current == set(), f"routes lost: {sorted(baseline - current)[:10]}"
    # additions since the baseline, all deliberate: module discovery, the Access Engine user/role/region APIs, and Fortress administration.
    allowed = {("GET", "/customer"), ("GET", "/customers")}
    # mosaic map tiles: how a mosaic can be shown as tiles, and one tile (original tiles, or tiles cut once from the stitched mosaic)
    for prefix in ("", "/api/v1/satellite"):
        allowed |= {("GET", f"{prefix}/mosaics/tiles/{{mosaic_id}}/info"), ("GET", f"{prefix}/mosaics/tiles/{{mosaic_id}}/{{z}}/{{x}}/{{y}}"),
                    # the same for a comparison's before / after picture
                    ("GET", f"{prefix}/fortress/change-runs/{{change_run_id}}/tiles/{{which}}/info"), ("GET", f"{prefix}/fortress/change-runs/{{change_run_id}}/tiles/{{which}}/{{z}}/{{x}}/{{y}}"),
                    ("GET", f"{prefix}/fortress/analysis/{{analysis_id}}/tiles/{{side}}/info"), ("GET", f"{prefix}/fortress/analysis/{{analysis_id}}/tiles/{{side}}/{{z}}/{{x}}/{{y}}")}
    # saved, per-user assistant chats (a saved conversation is only ever visible to its owner)
    for prefix in ("", "/rag", "/api/v1/satellite"):
        allowed |= {("GET", f"{prefix}/api/v1/chat/conversations"), ("POST", f"{prefix}/api/v1/chat/conversations"),
                    ("PATCH", f"{prefix}/api/v1/chat/conversations/{{conversation_id}}"), ("DELETE", f"{prefix}/api/v1/chat/conversations/{{conversation_id}}"),
                    ("GET", f"{prefix}/api/v1/chat/conversations/{{conversation_id}}/messages"), ("POST", f"{prefix}/api/v1/chat/messages"),
                    ("POST", f"{prefix}/api/v1/chat/messages/{{message_id}}/cancel")}
    for prefix in ("", "/api/v1/satellite"):
        allowed |= {("POST", f"{prefix}/fortress/locations"), ("DELETE", f"{prefix}/fortress/locations/{{location_id}}"), ("POST", f"{prefix}/fortress/scan/auto"),
                    ("DELETE", f"{prefix}/fortress/locations/{{location_id}}/mine"),
                    ("GET", f"{prefix}/fortress/locations/{{location_id}}/scans"),
                    ("GET", f"{prefix}/fortress/scans"), ("POST", f"{prefix}/fortress/analysis/area/check"), ("POST", f"{prefix}/fortress/analysis/area"), ("GET", f"{prefix}/fortress/analysis/{{analysis_id}}/review"),
                    # polygon places (drawn or uploaded)
                    ("POST", f"{prefix}/fortress/locations/polygon/check"), ("POST", f"{prefix}/fortress/locations/overlap/check"), ("POST", f"{prefix}/fortress/locations/areas/preview"),
                    ("POST", f"{prefix}/fortress/locations/polygon"), ("POST", f"{prefix}/fortress/locations/areas/commit"),
                    # uploaded pictures and comparisons without a position
                    ("POST", f"{prefix}/fortress/imagery/georeference/check"), ("POST", f"{prefix}/fortress/imagery/inspect"), ("POST", f"{prefix}/fortress/imagery/upload"), ("POST", f"{prefix}/fortress/imagery/upload-new-place"),
                    ("GET", f"{prefix}/fortress/imagery/uploads"), ("DELETE", f"{prefix}/fortress/imagery/uploads/{{upload_id}}"),
                    ("POST", f"{prefix}/fortress/analysis/unlocated"), ("GET", f"{prefix}/fortress/analysis"), ("GET", f"{prefix}/fortress/analysis/{{analysis_id}}"),
                    ("GET", f"{prefix}/fortress/analysis/{{analysis_id}}/files/{{kind}}"), ("DELETE", f"{prefix}/fortress/analysis/{{analysis_id}}"),
                    ("GET", f"{prefix}/fortress/locations/import/template"),
                    ("POST", f"{prefix}/fortress/locations/import/create-preview"),
                    ("POST", f"{prefix}/fortress/locations/import/create-commit"),
                    ("GET", f"{prefix}/fortress/ingest/status"), ("GET", f"{prefix}/fortress/data/summary"), ("GET", f"{prefix}/fortress/data/places"), ("GET", f"{prefix}/fortress/ingest/checks/{{check_id}}"), ("POST", f"{prefix}/fortress/ingest/auto"), ("POST", f"{prefix}/fortress/ingest/run-now")}
    op = "/fortress/operations/{operation_id}"
    module_routes = {
        ("GET", "/fortress/borders"), ("GET", "/fortress/borders/states"), ("POST", "/fortress/borders/plan"), ("POST", "/fortress/borders/coverage"), ("POST", "/fortress/borders/places"), ("GET", "/fortress/borders/lines"), ("POST", "/fortress/regions/plan"), ("GET", "/fortress/data/borders"), ("POST", "/fortress/regions/analyse"), ("POST", "/fortress/regions/ingest"), ("POST", f"{op}/ingest"), ("POST", f"{op}/auto"),
        ("PUT", op), ("GET", f"{op}/geometry"), ("GET", f"{op}/results"),
        ("GET", "/fortress/operations"), ("POST", "/fortress/operations"), ("GET", op), ("GET", f"{op}/targets"), ("POST", f"{op}/run"), ("DELETE", op), ("DELETE", f"{op}/results"), ("DELETE", "/fortress/scan/runs/{run_id}/results"),
        ("GET", "/fortress/reference/layers"), ("GET", "/fortress/reference/india-boundary"), ("GET", "/fortress/reference/border-atlas"),
        ("POST", "/fortress/reference/{layer_id}"), ("POST", "/fortress/reference/{layer_id}/restore"),
    }
    # stopping and continuing a scan, and stopping a picture check (administrators)
    control_routes = {("POST", "/fortress/scan/runs/{run_id}/pause"), ("POST", "/fortress/scan/runs/{run_id}/cancel"), ("POST", "/fortress/scan/runs/{run_id}/resume"), ("POST", "/fortress/ingest/cancel"),
                      ("GET", "/fortress/scan/runs/{run_id}/timings"),
                      ("GET", "/fortress/audit/events"),
                      ("GET", "/fortress/locations/export")}    # the places as an Excel file (administrators)
    # the review viewer (core Fortress module): manifests and corrected samples
    review_routes = {
        ("GET", "/fortress/review/runs/{change_run_id}"), ("GET", "/fortress/review/outputs/{file_id}"),
        ("POST", "/fortress/review/samples"), ("GET", "/fortress/review/samples"),
        ("POST", "/fortress/review/edit-locks/acquire"), ("POST", "/fortress/review/edit-locks/heartbeat"), ("POST", "/fortress/review/edit-locks/release"),
        ("GET", "/fortress/review/admin/samples"), ("GET", "/fortress/review/admin/samples/export"), ("GET", "/fortress/review/admin/samples/{sample_id}"),
        ("POST", "/fortress/review/admin/samples/{sample_id}/status"), ("PUT", "/fortress/review/admin/samples/{sample_id}/annotations"),
        ("POST", "/fortress/review/admin/samples/{sample_id}/annotations/delete"), ("POST", "/fortress/review/admin/samples/{sample_id}/annotations/restore"),
        ("POST", "/fortress/review/admin/edit-locks/acquire"), ("POST", "/fortress/review/admin/edit-locks/heartbeat"), ("POST", "/fortress/review/admin/edit-locks/release"),
        ("GET", "/fortress/review/admin/flags"), ("POST", "/fortress/review/admin/flags"), ("POST", "/fortress/review/admin/flags/{flag_id}/status"),
    }
    # Access Engine routes are explicitly enumerated so additions still require a reviewed inventory update.
    access_routes = {
        ("GET", "/fortress/access/admin/audit"), ("GET", "/fortress/access/admin/audit/export"), ("GET", "/fortress/access/admin/audit/verify"),
        ("GET", "/fortress/access/admin/export"), ("GET", "/fortress/access/admin/permissions"),
        ("GET", "/fortress/access/admin/region-groups"), ("GET", "/fortress/access/admin/region-groups/{group_id}"),
        ("GET", "/fortress/access/admin/regions"), ("GET", "/fortress/access/admin/role-requests"), ("GET", "/fortress/access/admin/roles"),
        ("GET", "/fortress/access/admin/security"), ("GET", "/fortress/access/admin/service-accounts"), ("GET", "/fortress/access/admin/sessions"),
        ("GET", "/fortress/access/admin/snsf-links"), ("GET", "/fortress/access/admin/system"), ("GET", "/fortress/access/admin/users"),
        ("GET", "/fortress/access/admin/users/{user_id}"), ("GET", "/fortress/access/admin/users/{user_id}/regions"), ("GET", "/fortress/access/admin/users/{user_id}/scope"),
        ("GET", "/fortress/access/admin/users/{user_id}/roles"), ("GET", "/fortress/access/assets/{name}"),
        ("GET", "/fortress/access/my-regions"), ("GET", "/fortress/access/session"), ("GET", "/fortress/access/sessions"),
        ("GET", "/fortress/access/sso/callback"), ("GET", "/fortress/access/sso/start"),
        ("POST", "/fortress/access/admin/region-groups"), ("POST", "/fortress/access/admin/regions/reconcile"),
        ("POST", "/fortress/access/admin/role-requests/{request_id}"), ("POST", "/fortress/access/admin/roles"),
        ("POST", "/fortress/access/admin/service-accounts"), ("POST", "/fortress/access/admin/snsf-links"),
        ("POST", "/fortress/access/admin/snsf-links/sync"), ("POST", "/fortress/access/admin/snsf-accounts"), ("POST", "/fortress/access/admin/snsf-links/{user_id}"),
        ("POST", "/fortress/access/admin/users"), ("POST", "/fortress/access/admin/users/{user_id}/reset"),
        ("POST", "/fortress/access/admin/users/{user_id}/status"), ("POST", "/fortress/access/admin/users/{user_id}/unlock"),
        ("POST", "/fortress/access/change-password"), ("POST", "/fortress/access/invite/accept"),
        ("POST", "/fortress/access/login"), ("POST", "/fortress/access/logout"), ("POST", "/fortress/access/reset/confirm"),
        ("POST", "/fortress/access/reset/request"), ("POST", "/fortress/access/sso/complete"), ("POST", "/fortress/access/sso/login"),
        ("POST", "/fortress/access/step-up"),
        ("PUT", "/fortress/access/admin/roles/{role_id}"), ("PUT", "/fortress/access/admin/users/{user_id}/regions"), ("PUT", "/fortress/access/admin/users/{user_id}/scope"),
        ("PUT", "/fortress/access/admin/users/{user_id}/roles"),
        ("PATCH", "/fortress/access/admin/region-groups/{group_id}"), ("PATCH", "/fortress/access/admin/users/{user_id}"),
        ("DELETE", "/fortress/access/admin/region-groups/{group_id}"), ("DELETE", "/fortress/access/admin/roles/{role_id}"), ("POST", "/fortress/access/admin/roles/{role_id}/reset"),
        ("DELETE", "/fortress/access/admin/service-accounts/{sa_id}"), ("DELETE", "/fortress/access/admin/sessions"),
        ("DELETE", "/fortress/access/admin/users/{user_id}"), ("DELETE", "/fortress/access/admin/users/{user_id}/sessions"),
        ("DELETE", "/fortress/access/sessions/{session_id}"),
    }
    for prefix in ("", "/api/v1/satellite"):
        allowed |= {(m, f"{prefix}{path}") for m, path in module_routes | review_routes | control_routes | access_routes}
        allowed |= {
            ("GET", f"{prefix}/trend/timeline"),
            ("GET", f"{prefix}/trend/timeline/geometry"),
        }
    # OpenStreetMap watch areas (person-facing, behind the access guard) and the collector's machine routes (own bearer token, outside the guard)
    osm_routes = {("GET", "/fortress/osm/areas"), ("POST", "/fortress/osm/areas"), ("POST", "/fortress/osm/areas/check"), ("POST", "/fortress/osm/areas/preview"),
                  ("PATCH", "/fortress/osm/areas/{area_id}"), ("DELETE", "/fortress/osm/areas/{area_id}")}
    monitor_routes = {("GET", f"/fortress/osm-monitor/api/{p}") for p in ("health", "summary", "changes", "changes/count", "changes.geojson", "export/csv", "alerts", "compare", "object/{kind}/{osm_id}/history", "object/{kind}/{osm_id}/snapshot", "object/{kind}/{osm_id}/version/{version}", "changesets", "editors", "changeset/{changeset_id}", "settings")} | {("POST", f"/fortress/osm-monitor/api/{p}") for p in ("run", "backfill", "stop", "purge", "test-alert", "clear-alerts", "seed-sample")} | {("PUT", "/fortress/osm-monitor/api/settings")}
    feeds_routes = {("GET", "/fortress/feeds"), ("POST", "/fortress/feeds/{feed}/run"), ("POST", "/fortress/feeds/{feed}/backfill"),
                    ("POST", "/fortress/feeds/{feed}/pause"), ("POST", "/fortress/feeds/{feed}/resume"), ("GET", "/fortress/feeds/requests/{request_id}"),
                    ("POST", "/fortress/feeds/requests/{request_id}/cancel"), ("GET", "/fortress/feeds/runs"), ("GET", "/fortress/feeds/runs/{run_id}"),
                    ("POST", "/fortress/feeds/runs/{run_id}/cancel"), ("GET", "/fortress/feeds/dead-letters"), ("POST", "/fortress/feeds/dead-letters/{dl_id}/retry")}
    flight_routes = {("GET", "/fortress/flight/status"), ("GET", "/fortress/flight/settings"), ("PUT", "/fortress/flight/settings"), ("GET", "/fortress/flight/places"),
                     ("PUT", "/fortress/flight/places/{location_id}"), ("POST", "/fortress/flight/places/bulk"), ("GET", "/fortress/flight/places/{location_id}/runs"),
                     ("POST", "/fortress/flight/places/{location_id}/detect"), ("GET", "/fortress/flight/runs/{run_id}"), ("GET", "/fortress/flight/runs/{run_id}/detections.geojson"),
                     ("POST", "/fortress/flight/detections/{detection_id}/review"), ("POST", "/fortress/flight/analyse")}
    nightlight_routes = ({("GET", f"/fortress/nightlight/{p}") for p in (
        "status", "storage", "dates", "image/{day}", "bbox/{day}", "stats/{day}", "tier/{day}/{tier}", "raster/{day}",
        "maritime/eez", "maritime/fishing-bans", "maritime/lit-vs-ais/{day}",
        "regions/{region_id}/rgb/plan", "regions/{region_id}/rgb", "regions/{region_id}/rgb/export", "regions/{region_id}/rgb/sheet",
        "border/overview", "border/states", "border/lines", "clip/{token}",
        "regions/{region_id}/light/{day}", "regions/{region_id}/spikes", "reference/{name}",
        "regions", "regions/export", "regions/daily-export", "regions/{region_id}/series", "regions/{region_id}/series/export", "region-groups", "users/{user_id}/regions", "my-regions",
        "events", "settings", "health", "collector", "download", "retention",
        "change-hub", "change-hub/export", "spike-radar", "calibration")}
                         | {("POST", f"/fortress/nightlight/{p}") for p in (
                             "aoi/stats", "aoi/timeline", "aoi/timeline/export", "border/measure", "border/coverage",
                             "regions", "regions/box", "regions/bulk", "regions/import/preview", "regions/import/commit", "region-groups",
                             "reprocess", "collector/run", "collector/runs/{run_id}/cancel", "download/test-login",
                             "retention/decision", "retention/decision-all",
                             "rgb/plan", "rgb", "rgb/export",
                             "events/{event_id}/feedback", "calibration/apply")}
                         | {("PUT", "/fortress/nightlight/settings"), ("PUT", "/fortress/nightlight/region-groups/{group_id}"), ("PUT", "/fortress/nightlight/users/{user_id}/regions"),
                            ("PATCH", "/fortress/nightlight/regions/{region_id}"),
                            ("DELETE", "/fortress/nightlight/regions/{region_id}"), ("DELETE", "/fortress/nightlight/region-groups/{group_id}")})
    osm_internal = {("GET", "/internal/v1/nightlight/known-nights"), ("POST", "/internal/v1/ingest/nightlight"),
                    ("GET", "/internal/v1/osm/watch-areas"), ("POST", "/internal/v1/ingest/osm-events"), ("POST", "/internal/v1/ingest/osm-status"),
                    ("GET", "/internal/v1/imagery/known-mosaics"), ("POST", "/internal/v1/ingest/mosaics"),
                    ("GET", "/internal/v1/imagery/known-annotations"), ("POST", "/internal/v1/ingest/annotations")}
    subscription_routes = {("GET", "/alerts/subscription"), ("PUT", "/alerts/subscription"), ("DELETE", "/alerts/subscription"), ("POST", "/alerts/subscription/confirm")}
    # The keyword-tagged change store (results, fixes, quotas and downloads).
    change_item_routes = {
        ("GET", "/fortress/change-items"), ("POST", "/fortress/change-items"),
        ("GET", "/fortress/change-items/quotas"), ("PUT", "/fortress/change-items/quotas"),
        ("GET", "/fortress/change-items/{item_id}"), ("POST", "/fortress/change-items/{item_id}/fix"),
        ("GET", "/fortress/change-items/{item_id}/download"),
    }
    for prefix in ("", "/api/v1/satellite"):
        allowed |= {(m, f"{prefix}{path}") for m, path in subscription_routes}
        allowed |= {(m, f"{prefix}{path}") for m, path in osm_routes | osm_internal | feeds_routes | monitor_routes | flight_routes | nightlight_routes | change_item_routes}
    # The baseline is regenerated from the running app whenever routes change
    # (night-light and service-account routes were deliberately removed), so the
    # route table must now match it exactly.
    allowed = set()
    assert current - baseline == allowed, f"unexpected new routes: {sorted(current - baseline - allowed)[:10]}"


def test_every_route_is_visible_to_the_walker():
    # Guards against FastAPI changing how include_router stores routes (the walker silently seeing none).
    assert len(collect_routes(app)) >= 250
