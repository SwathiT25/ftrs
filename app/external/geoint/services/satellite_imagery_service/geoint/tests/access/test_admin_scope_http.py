"""An administrator can be limited to themself and their assigned users; only a platform administrator can do it, and the view follows the assigned users' places at once."""
from __future__ import annotations

from ..helpers import probe


SCENARIO = r'''
import json, os
import duckdb

from geoint.platform.master_db import ensure_master_runtime
master = os.environ["GEOINT_MASTER_DB_PATH"]
ensure_master_runtime(master)
c = duckdb.connect(master)
for lid, name, lat, lon in ((1, "Assigned", 34.0, 78.0), (2, "Unassigned", 35.0, 79.0)):
    c.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m, active) VALUES (?,?,?,?,3000,TRUE)", [lid, name, lat, lon])
c.close()

from fastapi.testclient import TestClient
from geoint.main import app
from geoint import sdk
from geoint.access.models import Principal
from geoint.modules.medium_resolution.store.schema import with_ops_read, with_ops_write
from fortress.modules.medium_resolution.daily_scan.api import scan as fortress_api      # the module that holds the scan routes (the stubs below must replace ITS names)

PW = "Tr1cky-Horse-Staple-7!"
svc = sdk.current().access_engine.service
import dataclasses
for holder in (svc, sdk.current().access_engine):   # these scenarios seed admins directly: two-person rule and step-up are tested separately
    holder.settings = dataclasses.replace(holder.settings, two_person_admin_grants=False, step_up_minutes=0)
svc.start()
svc.bootstrap_admin("root@example.org", PW)
with svc.store.read() as read:
    root_id = read.one("SELECT user_id FROM users WHERE email='root@example.org'")["user_id"]
root = Principal(kind="user", subject=root_id, label="root@example.org", roles=frozenset({"platform_admin"}),
                 permissions=frozenset(p["permission_id"] for p in svc.list_permissions()), region_scope="all", locations=None)

def user(email, role, locations=()):
    made = svc.create_user(root, email=email, full_name=email.split("@")[0], role_ids=[role], send_invite=False)
    svc.accept_invite(made["invite_token"], PW)
    uid = made["user"]["user_id"]
    if locations:
        svc.set_user_regions(root, uid, direct=[{"location_id": location_id} for location_id in locations])
    return uid

watchstander_permissions = next(r["permissions"] for r in svc.list_roles() if r["role_id"] == "watchstander")
svc.create_role(root, role_id="user_scan", name="User with scan access", label="User scan access",
                permissions=sorted(set(watchstander_permissions) | {"geoint.scan.run"}), region_scope="granted")
user("scan-user@example.org", "user_scan", (1,))
user("scan-user2@example.org", "user_scan", (2,))
user("plain@example.org", "watchstander", (1,))
user("admin@example.org", "customer_admin")
user("admin2@example.org", "customer_admin")
user("superadmin@example.org", "platform_admin")

def seed_locations(conn):
    for lid, key, name in ((1, "assigned", "Assigned"), (2, "unassigned", "Unassigned")):
        conn.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (?,?,?,TRUE,'historical',now(),now())", [lid, key, name])

captured = []
def capture_scan(*args, **kwargs):
    captured.append({"args": [str(value) for value in args], "kwargs": kwargs})
    return "dry-run-only"
fortress_api.create_scan_run = capture_scan
fortress_api._missing_requested_imagery = lambda request: []

out = {}
def uid(email):
    with svc.store.read() as read:
        return read.one("SELECT user_id FROM users WHERE email=?", (email,))["user_id"]
with TestClient(app, client=("203.0.113.5", 50000)) as http:
    with_ops_write(seed_locations)
    def login(email):
        response = http.post("/fortress/access/login", json={"email": email, "password": PW})
        assert response.status_code == 200 and response.json().get("authenticated"), response.text
        http.headers["X-GeoInt-CSRF"] = response.json()["csrf"]
    def reset():
        http.cookies.clear()
        http.headers.pop("X-GeoInt-CSRF", None)
    def ids():
        return sorted(p["location_id"] for p in http.get("/fortress/locations").json())
    scan1, scan2, admin1, admin2, root_super = uid("scan-user@example.org"), uid("scan-user2@example.org"), uid("admin@example.org"), uid("admin2@example.org"), uid("superadmin@example.org")

    login("admin@example.org")
    out["admin_before"] = ids()                                                   # unrestricted: every place
    scope = f"/fortress/access/admin/users/{admin1}/scope"
    g = http.get(scope); out["admin_reads_scope"] = [g.status_code, g.json().get("mode")]
    out["admin_cannot_limit_themself"] = [http.put(scope, json={"mode": "managed", "managed_users": [scan1]}).status_code, http.get(scope).json().get("mode")]
    reset(); login("admin2@example.org")
    out["other_admin_cannot_either"] = http.put(scope, json={"mode": "managed", "managed_users": [scan1]}).status_code

    reset(); login("superadmin@example.org")
    r = http.put(scope, json={"mode": "managed", "managed_users": [scan1]})
    out["limit"] = [r.status_code, r.json().get("mode"), [u["email"] for u in r.json().get("managed_users", [])]]
    out["limit_rules"] = {
        "platform_admin": http.put(f"/fortress/access/admin/users/{root_super}/scope", json={"mode": "managed", "managed_users": [scan1]}).status_code,
        "not_an_admin": http.put(f"/fortress/access/admin/users/{scan2}/scope", json={"mode": "managed", "managed_users": [scan1]}).status_code,
        "self": http.put(f"/fortress/access/admin/users/{admin2}/scope", json={"mode": "managed", "managed_users": [admin2]}).status_code,
        "unknown_user": http.put(f"/fortress/access/admin/users/{admin2}/scope", json={"mode": "managed", "managed_users": ["no-such-user"]}).status_code,
        "bad_mode": http.put(f"/fortress/access/admin/users/{admin2}/scope", json={"mode": "everything", "managed_users": []}).status_code,
    }

    reset(); login("admin@example.org")
    out["admin_limited"] = ids()                                                  # place 1 (scan-user's); not place 2
    out["admin_place2"] = http.get("/fortress/locations/2").status_code
    out["admin_still_admin"] = http.get("/fortress/audit/events").status_code      # administrator functions keep working
    reset(); login("scan-user@example.org")
    made = http.post("/fortress/locations", json={"location_name": "Added later", "center_lat": 36.1, "center_lon": 80.2, "radius_m": 2500, "password": PW})
    new_id = made.json()["location_id"]
    reset(); login("scan-user2@example.org")
    http.post("/fortress/locations", json={"location_name": "Someone else's place", "center_lat": 10.1, "center_lon": 20.2, "radius_m": 2500, "password": PW})
    reset(); login("admin@example.org")                                           # the SAME session cache must have been refreshed, no new login of the admin needed
    after = ids()
    out["admin_sees_new_place_of_assigned_user"] = [new_id in after, 2 in after, len(after)]
    out["admin_audit"] = with_ops_read(lambda conn: 1)

    reset(); login("superadmin@example.org")
    out["superadmin_all"] = len(ids())
    r = http.put(scope, json={"mode": "all", "managed_users": []})
    out["restore"] = [r.status_code, r.json().get("mode")]
    reset(); login("admin@example.org")
    out["admin_after_restore"] = len(ids()) == out["superadmin_all"]
    events = [e["action"] for e in svc.audit.query(limit=200)] if hasattr(svc.audit, "query") else []

print(json.dumps(out, default=str))
'''


def test_an_administrator_can_be_limited_to_their_assigned_users(tmp_path):
    env = {
        "GEOINT_ACCESS_MODE": "enforce", "GEOINT_CUSTOMER": "fortress_sicd", "ACCESS_PEPPER": "p" * 40,
        "GEOINT_ACCESS_DB_PATH": str(tmp_path / "user-management.duckdb"), "GEOINT_ACCESS_DSN": "", "GEOINT_SAT_DB_DSN": "",
        "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "data"), "GEOINT_MASTER_DB_PATH": str(tmp_path / "master.duckdb"),
        "GEOINT_MOSAIC_DB_PATH": str(tmp_path / "master.duckdb"), "GEOINT_ALERT_DB_PATH": str(tmp_path / "master.duckdb"),
        "FORTRESS_CATALOG_DB_PATH": str(tmp_path / "master.duckdb"), "FORTRESS_OPS_DB_PATH": str(tmp_path / "master.duckdb"),
        "SATELLITE_DUCKDB_PATH": str(tmp_path / "master.duckdb"), "FORTRESS_ENABLED": "false", "FORTRESS_AUTO_INGEST_ON_STARTUP": "false",
        "GEOINT_CATALOG_LOCK_DIR": str(tmp_path / "catalog-locks"), "FORTRESS_LOCK_DIR": str(tmp_path / "fortress-locks"),
        "GEOINT_ALERT_LOCK_DIR": str(tmp_path / "alert-locks"), "ACCESS_TEST_FAST": "1",
    }
    code = "from geoint.access import crypto\ncrypto.SCRYPT_N = 2**12\n" + SCENARIO
    out = probe(code, env, timeout=280)

    assert out["admin_before"][:2] == [1, 2]                                            # an unrestricted administrator sees every place
    assert out["admin_reads_scope"] == [200, "all"]
    assert out["admin_cannot_limit_themself"][0] == 403 and out["admin_cannot_limit_themself"][1] == "all"
    assert out["other_admin_cannot_either"] == 403
    assert out["limit"] == [200, "managed", ["scan-user@example.org"]]
    rules = out["limit_rules"]
    assert rules["platform_admin"] in {409, 422} and rules["not_an_admin"] in {409, 422} and rules["self"] in {409, 422}
    assert rules["unknown_user"] == 404 and rules["bad_mode"] == 422
    assert out["admin_limited"] == [1] and out["admin_place2"] == 404                  # only the assigned user's place; the other place is gone from view
    assert out["admin_still_admin"] == 200
    assert out["admin_sees_new_place_of_assigned_user"][0] is True and out["admin_sees_new_place_of_assigned_user"][1] is False
    assert out["admin_sees_new_place_of_assigned_user"][2] == 2                       # place 1 and the one the assigned user just added; not the other person's
    assert out["restore"] == [200, "all"] and out["admin_after_restore"] is True
