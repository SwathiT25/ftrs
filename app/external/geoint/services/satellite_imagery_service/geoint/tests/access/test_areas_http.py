"""Real-router coverage for polygon places: drawn or uploaded, checked, limited per person, visible only to their owner (and administrators)."""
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
from fortress.api import routes as fortress_api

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
user("scan-user2@example.org", "user_scan", (1,))
user("plain@example.org", "watchstander", (1,))
user("admin@example.org", "customer_admin")
user("superadmin@example.org", "platform_admin")

def seed_locations(conn):
    for lid, key, name, lat, lon in ((1, "assigned", "Assigned", 34.0, 78.0), (2, "unassigned", "Unassigned", 35.0, 79.0)):
        conn.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (?,?,?,TRUE,'historical',now(),now())", [lid, key, name])
        conn.execute("INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, square_mode, source, effective_from_utc, active, created_at) "
                     "VALUES (?, ?, 1, ?, ?, 3000, 'circle', '{}', '{}', '{}', 'bounding', 'historical', now(), TRUE, now())", [f"aoi{lid}", lid, lat, lon])

from pathlib import Path
import numpy as np, io, time
from PIL import Image
import rasterio
from affine import Affine
from fortress.modules.medium_resolution.scans import place_trigger as analysis_mod
TMP = Path(os.environ["UPLOAD_TMP"])
def geotiff_bytes(lat, lon, half_deg=0.045, px=300):
    path = TMP / "scene.tif"
    step = 2 * half_deg / px
    data = np.random.default_rng(3).integers(20, 230, size=(3, px, px), dtype=np.uint8)
    with rasterio.open(path, "w", driver="GTiff", width=px, height=px, count=3, dtype="uint8", crs="EPSG:4326",
                       transform=Affine(step, 0, lon - half_deg, 0, -step, lat + half_deg)) as dst:
        dst.write(data)
    return path.read_bytes()
def png_bytes(seed):
    buf = io.BytesIO()
    Image.fromarray(np.random.default_rng(seed).integers(0, 255, (48, 64, 3), dtype=np.uint8), "RGB").save(buf, "PNG")
    return buf.getvalue()
def fake_engine(cfg, pre, post, request_id, control_action=None):
    out_dir = Path(cfg.output_dir) / request_id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "overlay.png").write_bytes(png_bytes(9))
    return {"change_percentage": 2.5, "geojson_stats": {"feature_count": 4}, "file_id": "f_before_after_m", "output_dir": str(out_dir),
            "output_files": {"overlay": str(out_dir / "overlay.png")}}
analysis_mod.run_change_detection = fake_engine

out = {}
with TestClient(app, client=("203.0.113.5", 50000)) as http:
    with_ops_write(seed_locations)
    def login(email):
        response = http.post("/fortress/access/login", json={"email": email, "password": PW})
        assert response.status_code == 200 and response.json().get("authenticated"), response.text
        http.headers["X-GeoInt-CSRF"] = response.json()["csrf"]
    def reset():
        http.cookies.clear()
        http.headers.pop("X-GeoInt-CSRF", None)
    def sq(lon, lat, h):
        return {"type": "Polygon", "coordinates": [[[lon - h, lat - h], [lon + h, lat - h], [lon + h, lat + h], [lon - h, lat + h], [lon - h, lat - h]]]}
    def fc(*items):
        return json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"name": n}, "geometry": g} for n, g in items]}).encode()

    login("scan-user@example.org")
    chk = http.post("/fortress/locations/polygon/check", json={"geometry": sq(99.79, 40.40, 0.01)})
    out["check_ok"] = [chk.status_code, chk.json()["ok"], 3 < chk.json()["facts"]["area_km2"] < 5, 0 < chk.json()["facts"]["tile_count"] <= chk.json()["limits"]["max_tiles"]]
    big = http.post("/fortress/locations/polygon/check", json={"geometry": sq(99.79, 40.40, 0.5)})
    out["check_big"] = [big.status_code, big.json()["detail"]["code"]]
    out["check_bad"] = [http.post("/fortress/locations/polygon/check", json={"geometry": {"type": "Nonsense"}}).status_code]
    out["check_line"] = http.post("/fortress/locations/polygon/check", json={"geometry": {"type": "LineString", "coordinates": [[1, 1], [2, 2]]}}).json()["detail"]["code"]

    body = {"location_name": "Drawn field", "geometry": sq(99.79, 40.40, 0.01), "password": PW}
    out["bad_password"] = http.post("/fortress/locations/polygon", json={**body, "password": "nope"}).status_code
    made = http.post("/fortress/locations/polygon", json=body)
    pid = made.json()["location_id"]
    out["created"] = [made.status_code, made.json()["geometry_type"], made.json()["created_by"], json.loads(made.json()["aoi_geojson"])["geometry"]["type"], made.json()["source"]]
    out["duplicate_name"] = http.post("/fortress/locations/polygon", json={**body, "location_name": "drawn FIELD"}).status_code
    listed = {p["location_id"]: p for p in http.get("/fortress/locations").json()}
    out["listed"] = [pid in listed, listed[pid]["geometry_type"], listed[1].get("geometry_type")]
    out["radius_is_equal_area"] = abs(made.json()["radius_m"] - made.json()["facts"]["radius_m"]) < 0.01 and 3.3e6 < 3.14159 * made.json()["radius_m"] ** 2 < 4.1e6
    out["tables"] = with_ops_read(lambda conn: [conn.execute("SELECT count(*) FROM locations WHERE location_id = ?", [pid]).fetchone()[0],
                                                conn.execute("SELECT count(*) FROM catalog_locations WHERE location_id = ?", [pid]).fetchone()[0],
                                                conn.execute("SELECT count(*) FROM monitoring_locations WHERE location_id = ?", [pid]).fetchone()[0]])

    files = [("files", ("areas.geojson", fc(("Good one", sq(100.1, 40.4, 0.008)), ("Tiny", sq(100.3, 40.4, 0.0002)),
                                              ("Two parts", {"type": "MultiPolygon", "coordinates": [sq(100.5, 40.4, 0.005)["coordinates"], sq(100.6, 40.4, 0.005)["coordinates"]]}),
                                              ("Drawn field", sq(100.9, 40.4, 0.005))), "application/geo+json"))]
    prev = http.post("/fortress/locations/areas/preview", files=files)
    shapes = prev.json()["shapes"]
    out["preview"] = [prev.status_code, [s["name"] for s in shapes], [s["error"]["code"] if s["error"] else None for s in shapes], prev.json()["usable"]]
    junk = http.post("/fortress/locations/areas/preview", files=[("files", ("x.exe", b"MZ", "application/octet-stream"))])
    out["preview_junk"] = [junk.status_code, junk.json()["detail"]["code"]]
    chosen = [{"location_name": s["name"], "geometry": s["geometry"]} for s in shapes if s["error"] is None]
    commit = http.post("/fortress/locations/areas/commit", json={"areas": chosen, "password": PW})
    out["commit"] = [commit.status_code, sorted(c["location_name"] for c in commit.json()["created"]), [(f["name"], f["code"] if "code" in f else f.get("message", "")[:40]) for f in commit.json()["failed"]]]
    forged = http.post("/fortress/locations/areas/commit", json={"areas": [{"location_name": "Forged huge", "geometry": sq(99, 40, 1.0)}], "password": PW})
    out["commit_rechecks"] = [forged.status_code, forged.json()["created"], forged.json()["failed"][0]["code"]]

    # the limit of places per person (4 here): Drawn field + Good one + Two parts 1 + Two parts 2 = 4
    out["limit_reached"] = http.post("/fortress/locations/polygon", json={"location_name": "One too many", "geometry": sq(101.5, 40.4, 0.01), "password": PW}).json()["detail"]["code"]
    out["limit_form"] = http.post("/fortress/locations", json={"location_name": "Circle too many", "center_lat": 12.0, "center_lon": 77.0, "radius_m": 2500, "password": PW}).status_code

    out["preflight_polygon_tiles"] = None
    reset(); login("admin@example.org")
    circle_edit = http.post(f"/fortress/locations/{pid}/aoi", json={"center_lat": 40.4, "center_lon": 99.79, "radius_m": 3000})
    out["circle_editor"] = [circle_edit.status_code, circle_edit.json()["detail"]["code"], http.get(f"/fortress/locations/{pid}").json()["geometry_type"]]
    pf = http.post("/fortress/scan/preflight", json={"after_date": "2026-11-12", "location_ids": [pid]}).json()
    from geoint.modules.imagery.domain import aoi_shapes
    from shapely.geometry import shape as _shape
    expected = aoi_shapes.facts(_shape(sq(99.79, 40.40, 0.01)))["tile_count"]
    out["preflight_polygon_tiles"] = [pf["missing"][0]["estimated_tiles"], expected]
    reset(); login("scan-user2@example.org")
    out["other_user"] = [http.get(f"/fortress/locations/{pid}").status_code, pid in {p["location_id"] for p in http.get("/fortress/locations").json()}]
    reset(); login("admin@example.org")
    rows = {p["location_id"]: p for p in http.get("/fortress/locations?active_only=false").json()}
    out["admin_sees"] = [rows[pid]["created_by"], rows[pid]["geometry_type"]]
    out["admin_no_limit"] = http.post("/fortress/locations/polygon", json={"location_name": "Admin extra", "geometry": sq(102.0, 40.4, 0.01)}).status_code

    reset(); login("plain@example.org")        # may create places (watchstander) but cannot use the scan-only routes
    out["plain"] = http.post("/fortress/locations/polygon/check", json={"geometry": sq(99.79, 40.40, 0.01)}).status_code

print(json.dumps(out, default=str))
'''


def test_polygon_places_follow_the_same_rules_as_every_other_place(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "GEOINT_ACCESS_MODE": "enforce", "GEOINT_CUSTOMER": "fortress_sicd", "ACCESS_PEPPER": "p" * 40,
        "GEOINT_ACCESS_DB_PATH": str(tmp_path / "user-management.duckdb"), "GEOINT_ACCESS_DSN": "", "GEOINT_SAT_DB_DSN": "",
        "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "data"), "GEOINT_MASTER_DB_PATH": str(tmp_path / "master.duckdb"),
        "GEOINT_MOSAIC_DB_PATH": str(tmp_path / "master.duckdb"), "GEOINT_ALERT_DB_PATH": str(tmp_path / "master.duckdb"),
        "FORTRESS_CATALOG_DB_PATH": str(tmp_path / "master.duckdb"), "FORTRESS_OPS_DB_PATH": str(tmp_path / "master.duckdb"),
        "SATELLITE_DUCKDB_PATH": str(tmp_path / "master.duckdb"), "FORTRESS_ENABLED": "false", "FORTRESS_AUTO_INGEST_ON_STARTUP": "false",
        "GEOINT_CATALOG_LOCK_DIR": str(tmp_path / "catalog-locks"), "FORTRESS_LOCK_DIR": str(tmp_path / "fortress-locks"),
        "GEOINT_ALERT_LOCK_DIR": str(tmp_path / "alert-locks"), "ACCESS_TEST_FAST": "1",
        "FORTRESS_CHANGE_OUTPUT_ROOT": str(tmp_path / "changes"), "FORTRESS_LIVE_IMAGE_ROOT": str(tmp_path / "live"), "UPLOAD_TMP": str(work),
        "FORTRESS_MAX_PLACES_PER_USER": "4",
    }
    code = "from geoint.access import crypto\ncrypto.SCRYPT_N = 2**12\n" + SCENARIO
    out = probe(code, env, timeout=280)

    assert out["check_ok"] == [200, True, True, True]
    assert out["check_big"] == [422, "too_large"] and out["check_bad"] == [400] and out["check_line"] == "not_polygon"
    assert out["bad_password"] == 403
    assert out["created"] == [201, "polygon", "user:scan-user@example.org", "Polygon", "ui"]
    assert out["duplicate_name"] == 409
    assert out["listed"] == [True, "polygon", "circle"]
    assert out["radius_is_equal_area"] is True
    assert out["tables"] == [1, 1, 1]                                                                  # in the chatbot's table, the catalog and the scan table at once
    assert out["preview"][0] == 200 and out["preview"][1] == ["Good one", "Tiny", "Two parts 1", "Two parts 2", "Drawn field"]
    assert out["preview"][2] == [None, "too_small", None, None, None] and out["preview"][3] == 4
    assert out["preview_junk"] == [422, "bad_type"]
    assert out["commit"][0] == 201 and out["commit"][1] == ["Good one", "Two parts 1", "Two parts 2"]
    assert [f[0] for f in out["commit"][2]] == ["Drawn field"]                                         # the name that already exists is reported, the others went in
    assert out["commit_rechecks"][0] == 201 and out["commit_rechecks"][1] == [] and out["commit_rechecks"][2] in {"too_large", "place_limit"}
    assert out["limit_reached"] == "place_limit" and out["limit_form"] == 409
    assert out["circle_editor"] == [409, "drawn_area", "polygon"]                                   # the point-and-radius editor cannot turn a drawn area into a circle
    assert out["preflight_polygon_tiles"][0] == out["preflight_polygon_tiles"][1]                    # the estimate is the polygon's own rectangle
    assert out["other_user"] == [404, False]
    assert out["admin_sees"] == ["user:scan-user@example.org", "polygon"] and out["admin_no_limit"] == 201
    assert out["plain"] == 200
