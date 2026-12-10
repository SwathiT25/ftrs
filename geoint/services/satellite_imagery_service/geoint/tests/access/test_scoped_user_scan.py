"""Real-router coverage for assigned-place creation and scoped User scans.

The scan adapter is replaced with a capture stub; these checks never queue a
worker run, download imagery, call Planet or modify a live database.
"""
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
user("plain@example.org", "watchstander", (1,))
user("admin@example.org", "customer_admin")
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
with TestClient(app, client=("203.0.113.5", 50000)) as http:
    with_ops_write(seed_locations)
    def login(email):
        response = http.post("/fortress/access/login", json={"email": email, "password": PW})
        assert response.status_code == 200 and response.json().get("authenticated"), response.text
        http.headers["X-GeoInt-CSRF"] = response.json()["csrf"]
        return response.json()
    def reset():
        http.cookies.clear()
        http.headers.pop("X-GeoInt-CSRF", None)

    login("scan-user@example.org")
    out["initial_scope"] = sorted(p["location_id"] for p in http.get("/fortress/locations").json())
    created = http.post("/fortress/locations", json={"location_name": "Scan User Place", "center_lat": 36.1, "center_lon": 80.2, "radius_m": 2500, "password": PW})
    out["create"] = [created.status_code, created.json().get("created_by"), created.json().get("location_id")]
    assert created.status_code == 201, created.text
    new_id = created.json()["location_id"]
    out["after_create_scope"] = sorted(p["location_id"] for p in http.get("/fortress/locations").json())

    denied = http.post("/fortress/scan/preflight", json={"after_date": "2026-10-19", "location_ids": [2]})
    empty = http.post("/fortress/scan/preflight", json={"after_date": "2026-10-19"})
    ready = http.post("/fortress/scan/preflight", json={"after_date": "2026-10-19", "location_ids": [1, new_id]})
    started = http.post("/fortress/scan/run-now", json={"force": True, "logical_date": "2026-10-19", "location_ids": [1, new_id], "password": PW})
    out["preflight"] = [denied.status_code, empty.status_code, ready.status_code]
    out["scan"] = [started.status_code, started.json().get("run_id"), captured[-1]["kwargs"] if captured else {}]
    out["scan_actor"] = with_ops_read(lambda conn: conn.execute("SELECT action, actor, details_json FROM monitoring_audit_log WHERE action = 'scan.run.requested' ORDER BY created_at DESC LIMIT 1").fetchone())
    out["admin_only_controls"] = [http.post("/fortress/scan/pause").status_code, http.post("/fortress/scan/runs/nope/cancel").status_code,
                                  http.post("/fortress/operations", json={}).status_code, http.get("/fortress/runs").status_code]

    # Status for the scoped user must hide another place in a mixed Admin scan.
    reset()
    login("scan-user@example.org")
    def seed_run(conn):
        conn.execute("INSERT INTO monitoring_scan_runs (run_id, config_id, logical_local_date, status, stage, total_locations, current_item_id, current_location_name, current_message, started_at_utc) VALUES ('mixed-run','default','2026-10-20','running','scan',3,'secret-item','Unassigned','Scanning Unassigned',now())")
        conn.execute("INSERT INTO monitoring_scan_items (item_id, run_id, location_id, status, stage, progress_percent, message) VALUES ('visible-item','mixed-run',1,'running','scan',25,'Working'),('secret-item','mixed-run',2,'running','scan',70,'Working'),('created-item','mixed-run',?,'queued','scan',0,'Waiting')", [new_id])
    with_ops_write(seed_run)
    status = http.get("/fortress/scan/status").json()
    items = status["current_run"]["items"]
    out["scoped_status"] = [status["current_run"]["run"]["total_locations"], [i["location_id"] for i in items], status["current_run"]["run"]["current_location_name"], status["current_run"]["run"]["current_message"]]

    reset()
    login("plain@example.org")
    plain_create = http.post("/fortress/locations", json={"location_name": "User Place", "center_lat": 10.0, "center_lon": 120.0, "radius_m": 2500, "password": PW})
    plain_place_id = plain_create.json().get("location_id")
    out["plain_user"] = [plain_create.status_code, plain_create.json().get("created_by"), plain_place_id,
                         sorted(place["location_id"] for place in http.get("/fortress/locations").json()),
                         http.post("/fortress/scan/run-now", json={"location_ids": [1, plain_place_id], "password": PW}).status_code,
                         len(captured)]

    reset()
    login("admin@example.org")
    listed = http.get("/fortress/locations?active_only=false").json()
    added = next(row for row in listed if row["location_id"] == new_id)
    update = http.put("/fortress/locations/1", json={"active": False})
    out["admin_visibility"] = [added["created_by"], update.status_code, update.json().get("updated_by")]
    # Full-scope roles see every place in a mixed scan, including the place
    # outside the scoped user's grant and the unredacted current status.
    fortress_api._SCAN_STATUS_CACHE = None
    admin_status = http.get("/fortress/scan/status").json()
    out["admin_scan_visibility"] = [
        admin_status["current_run"]["run"]["total_locations"],
        sorted(item["location_id"] for item in admin_status["current_run"]["items"]),
        admin_status["current_run"]["run"]["current_location_name"],
        admin_status["current_run"]["run"]["current_message"],
    ]
    out["activity"] = http.get("/fortress/audit/events").json()
    out["audit_actor"] = with_ops_read(lambda conn: conn.execute("SELECT action, actor FROM monitoring_audit_log WHERE entity_id = '1' AND action = 'location.update' ORDER BY created_at DESC LIMIT 1").fetchone())

    reset()
    login("superadmin@example.org")
    super_listed = http.get("/fortress/locations?active_only=false").json()
    super_added = next(row for row in super_listed if row["location_id"] == new_id)
    fortress_api._SCAN_STATUS_CACHE = None
    super_status = http.get("/fortress/scan/status").json()
    out["superadmin_visibility"] = [
        super_added["created_by"],
        super_status["current_run"]["run"]["total_locations"],
        sorted(item["location_id"] for item in super_status["current_run"]["items"]),
        super_status["current_run"]["run"]["current_location_name"],
        super_status["current_run"]["run"]["current_message"],
    ]

    reset()
    login("scan-user@example.org")
    out["scoped_user_activity_denied"] = http.get("/fortress/audit/events").status_code

    reset()
    login("admin@example.org")
    # An Admin can grant a newly created place to an ordinary User through the existing region editor.
    with svc.store.read() as read:
        plain_id = read.one("SELECT user_id FROM users WHERE email='plain@example.org'")["user_id"]
    grant = http.put(f"/fortress/access/admin/users/{plain_id}/regions", json={"direct": [{"location_id": new_id}], "groups": []})
    out["admin_region_grant"] = grant.status_code
    reset()
    login("plain@example.org")
    out["granted_place"] = http.get(f"/fortress/locations/{new_id}").status_code

print(json.dumps(out, default=str))
'''


def test_user_with_custom_scan_permission_can_scan_only_visible_places(tmp_path):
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

    assert out["initial_scope"] == [1]
    assert out["create"][0] == 201 and out["create"][1] == "user:scan-user@example.org"
    assert out["after_create_scope"] == sorted([1, out["create"][2]])
    assert out["preflight"] == [404, 400, 200]
    assert out["scan"][0:2] == [200, "dry-run-only"]
    assert out["scan"][2]["location_ids"] == sorted([1, out["create"][2]])
    assert out["scan"][2]["force"] is False and out["scan"][2]["allow_border"] is False
    assert out["scan"][2]["config_id"].startswith("manual:")
    assert out["scan_actor"][0:2] == ["scan.run.requested", "user:scan-user@example.org"]
    assert str(out["create"][2]) in out["scan_actor"][2] and "2026-10-19" in out["scan_actor"][2]
    assert out["admin_only_controls"] == [403, 403, 403, 403]
    assert out["scoped_status"][0:3] == [2, sorted([1, out["create"][2]]), None]
    assert "Unassigned" not in out["scoped_status"][3]
    assert out["plain_user"][0:4] == [201, "user:plain@example.org", out["plain_user"][2], sorted([1, out["plain_user"][2]])]
    assert out["plain_user"][4:] == [403, 1]
    assert out["admin_visibility"] == ["user:scan-user@example.org", 200, "user:admin@example.org"]
    assert out["admin_scan_visibility"] == [3, sorted([1, 2, out["create"][2]]), "Unassigned", "Scanning Unassigned"]
    assert out["superadmin_visibility"] == ["user:scan-user@example.org", 3, sorted([1, 2, out["create"][2]]), "Unassigned", "Scanning Unassigned"]
    assert out["scoped_user_activity_denied"] == 403
    assert any(e["action"] == "scan.run.requested" and e["actor"] == "user:scan-user@example.org" for e in out["activity"])
    assert out["audit_actor"] == ["location.update", "user:admin@example.org"]
    assert out["admin_region_grant"] == 200 and out["granted_place"] == 200
