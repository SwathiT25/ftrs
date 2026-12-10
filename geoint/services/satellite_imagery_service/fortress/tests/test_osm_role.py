"""The OSM analyst role: a User who also works with the OpenStreetMap monitor, and nothing more than that."""
from __future__ import annotations

from fortress.platform.policy import FortressAccessPolicy, OSM_AREAS, OSM_VIEW
from fortress.modules.osm.api import policy as osm_policy


def roles():
    return {r.role_id: r for r in FortressAccessPolicy().roles()}


def test_the_osm_analyst_is_a_user_plus_the_osm_monitor_and_cannot_scan_or_administer():
    r = roles()
    analyst, user = set(r["osm_analyst"].permissions), set(r["watchstander"].permissions)
    assert user < analyst and analyst - user == {OSM_VIEW, OSM_AREAS}
    assert not {"geoint.scan.run", "geoint.scan.configure", "geoint.admin.users", "geoint.admin.system"} & analyst
    assert r["osm_analyst"].label == "OSM analyst" and r["osm_analyst"].region_scope == "granted"       # sees only their own and granted areas, like a User
    assert OSM_VIEW not in user and OSM_AREAS not in user                                                  # an ordinary User does not get the monitor


def test_one_standard_role_per_person_still_holds_with_the_new_role():
    implied = FortressAccessPolicy().implied_roles()
    assert implied["osm_analyst"] == ("watchstander",)
    assert set(implied["customer_admin"]) >= {"osm_analyst", "watchstander"} and set(implied["platform_admin"]) >= {"customer_admin", "osm_analyst", "watchstander"}
    r = roles()
    assert r["customer_admin"].permissions == ("*",) and r["platform_admin"].permissions == ("*",)         # administrators hold the OSM permissions through "*"


def test_the_osm_routes_ask_for_the_osm_permissions_and_running_stays_administrator_only():
    pol = osm_policy.route_policies()
    for (method, path), spec in pol.items():
        if path.startswith("/fortress/osm-monitor/api/") and method == "GET":
            assert spec.permission == OSM_VIEW, path
        elif path.startswith("/fortress/osm-monitor/api/"):
            assert spec.permission == "geoint.scan.run" and set(spec.roles_any) == {"customer_admin", "platform_admin"}, (method, path)
    assert pol[("GET", "/fortress/osm/areas")].permission == OSM_VIEW
    for key in (("POST", "/fortress/osm/areas"), ("POST", "/fortress/osm/areas/preview"), ("PATCH", "/fortress/osm/areas/{area_id}"), ("DELETE", "/fortress/osm/areas/{area_id}")):
        assert pol[key].permission == OSM_AREAS, key
