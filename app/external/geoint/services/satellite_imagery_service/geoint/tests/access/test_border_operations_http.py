"""The border / operations / reference / auto-scan routes on the REAL assembled app: who may call them, the password check, boundary serving."""
from __future__ import annotations

from ..helpers import probe

SCENARIO = r'''
import json, os
from geoint.platform.master_db import ensure_master_runtime
ensure_master_runtime(os.environ["GEOINT_MASTER_DB_PATH"])

from fastapi.testclient import TestClient
from geoint.main import app
from geoint import sdk

out = {}
with TestClient(app, client=("203.0.113.5", 50000)) as http:
    svc = sdk.current().access_engine.service
    import dataclasses; svc.settings = dataclasses.replace(svc.settings, two_person_admin_grants=False)   # these scenarios seed admins directly; the two-person rule is tested separately
    PW = "Tr1cky-Horse-Staple-7!"
    from geoint.access.models import Principal
    svc.bootstrap_admin("root@example.org", PW)
    with svc.store.read() as c:
        row = c.one("SELECT user_id FROM users WHERE email='root@example.org'")
    root = Principal(kind="user", subject=row["user_id"], label="root@example.org", roles=frozenset({"platform_admin"}),
                     permissions=frozenset(p["permission_id"] for p in svc.list_permissions()), region_scope="all", locations=None)
    def make(email, role):
        r = svc.create_user(root, email=email, full_name=email.split("@")[0], role_ids=[role], send_invite=False)
        svc.accept_invite(r["invite_token"], PW)
    svc.create_role(root, role_id="custom_scanner", name="Custom scanner", permissions=["geoint.scan.run", "geoint.scan.configure"])
    make("admin@example.org", "customer_admin")
    make("superadmin@example.org", "platform_admin")
    make("user@example.org", "watchstander")
    make("scanner@example.org", "custom_scanner")
    def login(email):
        r = http.post("/fortress/access/login", json={"email": email, "password": PW})
        assert r.status_code == 200 and r.json().get("authenticated"), r.text
        http.headers["X-GeoInt-CSRF"] = r.json()["csrf"]
    def reset():
        http.cookies.clear(); http.headers.pop("X-GeoInt-CSRF", None)

    # ---- anonymous: nothing
    out["anon"] = [http.get(p).status_code for p in ("/fortress/borders", "/fortress/operations", "/fortress/reference/india-boundary", "/fortress/reference/layers")]
    out["anon_auto"] = http.post("/fortress/scan/auto", json={"enabled": True, "password": PW}).status_code

    # ---- a User: only the India outline (their map draws it); nothing administrative
    login("user@example.org")
    r = http.get("/fortress/reference/india-boundary")
    out["user_boundary"] = [r.status_code, r.headers.get("content-type"), len(r.content) > 50_000_000, r.headers.get("etag") is not None]
    etag = r.headers["etag"]
    out["user_boundary_304"] = http.get("/fortress/reference/india-boundary", headers={"If-None-Match": etag}).status_code
    out["user_denied"] = [http.get("/fortress/borders").status_code, http.post("/fortress/borders/plan", json={}).status_code, http.get("/fortress/operations").status_code,
                          http.post("/fortress/operations", json={"name": "x", "kind": "border"}).status_code, http.get("/fortress/reference/layers").status_code,
                          http.get("/fortress/reference/border-atlas").status_code, http.post("/fortress/scan/auto", json={"enabled": True, "password": PW}).status_code]
    reset()

    # ---- an Admin
    login("admin@example.org")
    b = http.get("/fortress/borders")
    out["borders"] = [b.status_code, sorted(x["code"] for x in b.json()["borders"])]
    plan = http.post("/fortress/borders/plan", json={"codes": ["BTN"], "india_n": 2, "foreign_n": 1, "block_tiles": 6})
    out["plan"] = [plan.status_code, plan.json()["total"]["total_tiles"] > plan.json()["total"]["border_tiles"] > 0, plan.json()["targets"] > 0]
    out["plan_bad"] = [http.post("/fortress/borders/plan", json={"codes": ["ZZZ"]}).status_code, http.post("/fortress/borders/plan", json={"india_n": 501}).status_code]
    made = http.post("/fortress/operations", json={"name": "Bhutan test", "kind": "border", "codes": ["BTN"], "india_n": 0, "foreign_n": 0})
    out["create"] = [made.status_code, made.json()["kind"], made.json()["targets_total"] > 50]
    op_id = made.json()["operation_id"]
    out["dup"] = http.post("/fortress/operations", json={"name": "bhutan TEST", "kind": "border", "codes": ["BTN"]}).status_code
    out["list"] = [o["name"] for o in http.get("/fortress/operations").json()["items"]]
    target_items = http.get(f"/fortress/operations/{op_id}/targets?limit=5").json()["items"]
    border_target_id = target_items[0]["location_id"]
    out["targets"] = len(target_items)
    dry = http.post(f"/fortress/operations/{op_id}/run", json={"max_targets": 4, "plan_only": True})
    out["admin_plan_status"] = dry.status_code
    out["dry"] = dry.json()["batch"]
    ran = http.post(f"/fortress/operations/{op_id}/run", json={"max_targets": 4})
    out["run"] = [ran.status_code, ran.json().get("status"), ran.json().get("batch")]
    out["run_busy"] = http.post(f"/fortress/operations/{op_id}/run", json={"max_targets": 4}).status_code
    out["run_future"] = http.post(f"/fortress/operations/{op_id}/run", json={"logical_date": "2999-01-01"}).status_code
    out["monitored_list_hides_blocks"] = [l for l in http.get("/fortress/locations").json() if l.get("source") == "border"] == []
    out["missing_op"] = http.get("/fortress/operations/nope").status_code

    # A custom role can hold generic scan permissions, but operation execution remains admin-only.
    reset(); login("scanner@example.org")
    shape = {"shape": "circle", "lat": 31.6, "lon": 74.57, "radius_km": 1}
    denied_region = http.post("/fortress/regions/ingest", json={"region": shape, "date": "2020-01-01"}).status_code
    denied_operation = http.post(f"/fortress/operations/{op_id}/run", json={"plan_only": True}).status_code
    denied_ingest = http.post(f"/fortress/operations/{op_id}/ingest", json={}).status_code
    denied_auto = http.post(f"/fortress/operations/{op_id}/auto", json={"enabled": False}).status_code
    denied_direct = http.post("/fortress/scan/run-now", json={"location_ids": [border_target_id]}).status_code
    denied_pause = http.post("/fortress/scan/pause").status_code
    denied_resume = http.post("/fortress/scan/resume").status_code
    denied_run_pause = http.post("/fortress/scan/runs/nope/pause").status_code
    denied_cancel = http.post("/fortress/scan/runs/nope/cancel").status_code
    out["custom_scanner_denied"] = [denied_region, denied_operation, denied_ingest, denied_auto, denied_direct,
                                    denied_pause, denied_resume, denied_run_pause, denied_cancel]
    reset(); login("superadmin@example.org")
    out["superadmin_plan_status"] = http.post(f"/fortress/operations/{op_id}/run", json={"plan_only": True}).status_code
    reset(); login("admin@example.org")
    paused = http.post("/fortress/scan/pause")
    paused_state = http.get("/fortress/scan/status").json()["scheduler"]["paused"]
    resumed = http.post("/fortress/scan/resume")
    resumed_state = http.get("/fortress/scan/status").json()["scheduler"]["paused"]
    out["scheduler_controls"] = [paused.status_code, paused_state, resumed.status_code, resumed_state]

    # ---- regions and per-operation automatic scanning
    rp = http.post("/fortress/regions/plan", json={"region": {"shape": "circle", "lat": 31.6, "lon": 74.57, "radius_km": 20}, "block_tiles": 6})
    out["region_plan"] = [rp.status_code, rp.json()["targets"] > 20]
    out["region_bad"] = http.post("/fortress/regions/plan", json={"region": {"shape": "rectangle", "west": 80, "south": 1, "east": 70, "north": 2}, "block_tiles": 6}).status_code
    rg = http.post("/fortress/operations", json={"name": "Lahore region", "kind": "region", "region": {"shape": "rectangle", "west": 74.3, "south": 31.5, "east": 74.5, "north": 31.7}, "block_tiles": 6})
    out["region_create"] = [rg.status_code, rg.json()["kind"], rg.json()["auto_enabled"]]
    rid = rg.json()["operation_id"]
    out["auto_wrong"] = http.post(f"/fortress/operations/{rid}/auto", json={"enabled": True, "password": "Wrong-Password-1234!"}).status_code
    out["auto_none"] = http.post(f"/fortress/operations/{rid}/auto", json={"enabled": True}).status_code
    ok = http.post(f"/fortress/operations/{rid}/auto", json={"enabled": True, "password": PW, "batch": 25})
    out["auto_right"] = [ok.status_code, ok.json()["auto_enabled"], ok.json()["auto_batch"]]
    off = http.post(f"/fortress/operations/{rid}/auto", json={"enabled": False})
    out["auto_off"] = [off.status_code, off.json()["auto_enabled"]]
    out["region_update"] = http.put(f"/fortress/operations/{rid}", json={"name": "Lahore region 2"}).json()["name"]
    out["region_delete"] = http.delete(f"/fortress/operations/{rid}").status_code

    # ---- reference layers
    layers = http.get("/fortress/reference/layers").json()["layers"]
    out["layers"] = sorted((l["layer_id"], l["source"]) for l in layers)
    bad = http.post("/fortress/reference/border_atlas", files={"file": ("bad.geojson", b"{}", "application/json")})
    out["upload_bad"] = [bad.status_code, "FeatureCollection" in bad.json()["detail"]]
    out["upload_unknown"] = http.post("/fortress/reference/nope", files={"file": ("a.geojson", b"{}", "application/json")}).status_code
    good = json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"DATA_ROLE": "country_border", "CODE": "TST", "COUNTRY": "Testland"}, "geometry": {"type": "LineString", "coordinates": [[77.0, 30.0], [77.2, 30.2]]}},
        {"type": "Feature", "properties": {"DATA_ROLE": "india_mask"}, "geometry": {"type": "Polygon", "coordinates": [[[76, 29], [78, 29], [78, 31], [76, 31], [76, 29]]]}}]}).encode()
    up = http.post("/fortress/reference/border_atlas", files={"file": ("mine.geojson", good, "application/geo+json")})
    out["upload_good"] = [up.status_code, up.json()["source"], up.json()["version"]]
    out["atlas_served"] = http.get("/fortress/reference/border-atlas").content == good
    out["borders_after"] = [x["code"] for x in http.get("/fortress/borders").json()["borders"]]
    back = http.post("/fortress/reference/border_atlas/restore", json={})
    out["restored"] = [back.status_code, back.json()["source"]]
    out["borders_restored"] = len(http.get("/fortress/borders").json()["borders"])
    out["delete_op"] = http.delete(f"/fortress/operations/{op_id}").status_code

    # ---- the automatic scan: strictly off; turning it on needs the signed-in admin's own password
    cfg = http.get("/fortress/settings").json()
    out["auto_default"] = cfg["enabled"]
    out["put_cannot_enable"] = http.put("/fortress/settings", json={"enabled": True}).json()["enabled"]
    out["auto_no_password"] = http.post("/fortress/scan/auto", json={"enabled": True}).status_code
    out["auto_wrong"] = http.post("/fortress/scan/auto", json={"enabled": True, "password": "Wrong-Password-1234!"}).status_code
    out["still_off"] = http.get("/fortress/settings").json()["enabled"]
    right = http.post("/fortress/scan/auto", json={"enabled": True, "password": PW})
    out["auto_on"] = [right.status_code, right.json()["enabled"]]
    off = http.post("/fortress/scan/auto", json={"enabled": False})
    out["auto_off_needs_no_password"] = [off.status_code, off.json()["enabled"]]
    # ---- the daily picture check: off, and switched on only with the admin's password
    st = http.get("/fortress/ingest/status").json()
    out["ingest_default"] = [st["enabled"], st["local_time"], st["running"]]
    out["ingest_wrong"] = [http.post("/fortress/ingest/auto", json={"enabled": True, "password": "Wrong-Password-1234!"}).status_code, http.post("/fortress/ingest/auto", json={"enabled": True}).status_code]
    out["ingest_bad_time"] = http.post("/fortress/ingest/auto", json={"enabled": False, "local_time": "25:99"}).status_code
    iv = http.post("/fortress/ingest/auto", json={"enabled": True, "password": PW, "local_time": "00:30"})
    out["ingest_on"] = [iv.status_code, iv.json()["enabled"], iv.json()["local_time"]]
    out["ingest_time_no_password"] = http.post("/fortress/ingest/auto", json={"enabled": True, "local_time": "01:00"}).json()["local_time"]
    run = http.post("/fortress/ingest/run-now", json={})
    out["ingest_run"] = [run.status_code, run.json().get("status")]
    out["ingest_future"] = http.post("/fortress/ingest/run-now", json={"date": "2999-01-01"}).status_code
    out["ingest_off"] = http.post("/fortress/ingest/auto", json={"enabled": False}).json()["enabled"]
    out["auto_lock"] = [http.post("/fortress/scan/auto", json={"enabled": True, "password": "nope-nope-nope-1"}).status_code for _ in range(8)][-1]
    reset()

    from geoint.modules.medium_resolution.store.schema import with_ops_read
    ops_actions = {r[0] for r in with_ops_read(lambda c: c.execute("SELECT action FROM monitoring_audit_log").fetchall())}
    login_actions = {e["action"] for e in svc.audit.query(limit=500)}
    out["audit"] = {a: (a in ops_actions) for a in ("scan.auto_enable", "scan.auto_disable", "operation.create", "operation.run", "reference.replace", "reference.restore")}
    out["audit"]["auth.confirm"] = "auth.confirm" in login_actions
print(json.dumps(out))
'''


def test_border_operations_on_the_real_app(tmp_path):
    env = {
        "GEOINT_ACCESS_MODE": "enforce", "GEOINT_CUSTOMER": "fortress_sicd", "ACCESS_PEPPER": "p" * 40,
        "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "data"), "GEOINT_MASTER_DB_PATH": str(tmp_path / "m.duckdb"),
        "GEOINT_MOSAIC_DB_PATH": str(tmp_path / "m.duckdb"), "GEOINT_ALERT_DB_PATH": str(tmp_path / "m.duckdb"),
        "FORTRESS_CATALOG_DB_PATH": str(tmp_path / "m.duckdb"), "FORTRESS_OPS_DB_PATH": str(tmp_path / "m.duckdb"),
        "SATELLITE_DUCKDB_PATH": str(tmp_path / "m.duckdb"), "FORTRESS_AUTO_INGEST_ON_STARTUP": "false",
        "GEOINT_CATALOG_LOCK_DIR": str(tmp_path / "locks"), "FORTRESS_LOCK_DIR": str(tmp_path / "flocks"), "GEOINT_ALERT_LOCK_DIR": str(tmp_path / "alocks"),
        "ACCESS_TEST_FAST": "1",
    }
    code = "from geoint.access import crypto\ncrypto.SCRYPT_N = 2**12\n" + SCENARIO
    out = probe(code, env, timeout=400)

    assert out["anon"] == [401, 401, 401, 401] and out["anon_auto"] == 401
    # a User: only the India outline, served unchanged with a cache validator
    assert out["user_boundary"] == [200, "application/geo+json", True, True] and out["user_boundary_304"] == 304
    assert out["user_denied"] == [403] * 7
    # an Admin
    assert out["borders"] == [200, ["AFG", "BGD", "BTN", "CHN", "MMR", "NPL", "PAK"]]
    assert out["plan"] == [200, True, True] and out["plan_bad"] == [400, 422]
    assert out["create"] == [201, "border", True] and out["dup"] == 409 and out["list"] == ["Bhutan test"]
    assert out["targets"] == 5 and out["admin_plan_status"] == 200 and out["dry"] == 4
    assert out["custom_scanner_denied"] == [403] * 9
    assert out["scheduler_controls"] == [200, True, 200, False]
    assert out["superadmin_plan_status"] == 200
    assert out["run"] == [200, "queued", 4] and out["run_busy"] == 409 and out["run_future"] == 422
    assert out["region_plan"] == [200, True] and out["region_bad"] == 400 and out["region_create"] == [201, "region", False]
    assert out["auto_wrong"] == 403 and out["auto_none"] == 403 and out["auto_right"] == [200, True, 25] and out["auto_off"] == [200, False]
    assert out["region_update"] == "Lahore region 2" and out["region_delete"] == 204
    assert out["monitored_list_hides_blocks"] is True and out["missing_op"] == 404
    assert out["layers"] == [["border_atlas", "packaged"], ["india_boundary", "packaged"]]
    assert out["upload_bad"] == [400, True] and out["upload_unknown"] == 404
    assert out["upload_good"] == [200, "uploaded", 1] and out["atlas_served"] is True and out["borders_after"] == ["TST"]
    assert out["restored"] == [200, "packaged"] and out["borders_restored"] == 7
    assert out["delete_op"] == 204
    # the automatic scan
    assert out["auto_default"] is False and out["put_cannot_enable"] is False
    assert out["auto_no_password"] == 403 and out["auto_wrong"] == 403 and out["still_off"] is False
    assert out["auto_on"] == [200, True] and out["auto_off_needs_no_password"] == [200, False]
    assert out["ingest_default"] == [False, "00:00", False] and out["ingest_wrong"] == [403, 403] and out["ingest_bad_time"] == 422
    assert out["ingest_on"] == [200, True, "00:30"] and out["ingest_time_no_password"] == "01:00"
    assert out["ingest_run"] == [202, "running"] and out["ingest_future"] == 422 and out["ingest_off"] is False
    assert out["auto_lock"] == 429                                            # repeated wrong passwords are throttled
    assert all(out["audit"].values()), out["audit"]
