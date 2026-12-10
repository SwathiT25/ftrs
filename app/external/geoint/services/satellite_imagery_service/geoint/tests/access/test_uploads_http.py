"""Real-router coverage for uploaded pictures and comparisons without a position (access enforced, two scan users, an unassigned place).

The model service is replaced with a stub and Planet is never called; the NAS folders are temporary folders.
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
svc.create_role(root, role_id="no_compare", name="User without comparisons", label="No comparisons",
                permissions=sorted(set(watchstander_permissions) - {"geoint.changes.compare"}), region_scope="granted")
user("nocompare@example.org", "no_compare", (1,))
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
    def up(files, data, url="/fortress/imagery/upload"):
        return http.post(url, files=[("files", f) for f in files], data=data)
    tif = ("scene_2026-11-12.tif", geotiff_bytes(34.0, 78.0), "image/tiff")
    plain = ("site.png", png_bytes(1), "image/png")

    login("scan-user@example.org")
    ins = http.post("/fortress/imagery/inspect", files=[("files", tif)])
    out["inspect_located"] = [ins.status_code, ins.json()["all_located"], ins.json()["next"], ins.json()["pictures"][0]["date_guess"], ins.json()["pictures"][0]["source"]]
    ins2 = http.post("/fortress/imagery/inspect", files=[("files", plain)])
    out["inspect_plain"] = [ins2.status_code, ins2.json()["any_located"], ins2.json()["next"]]
    junk = http.post("/fortress/imagery/inspect", files=[("files", ("x.gif", b"GIF89a", "image/gif"))])
    out["inspect_junk"] = [junk.status_code, junk.json()["detail"]["code"]]
    out["plain_refused"] = [up([plain], {"location_id": 1, "acquisition_date": "2026-11-12", "password": PW}).json()["detail"]["code"]]
    out["bad_password"] = up([tif], {"location_id": 1, "password": "wrong"}).status_code
    out["unassigned_place"] = up([tif], {"location_id": 2, "password": PW}).status_code
    out["future_date"] = up([tif], {"location_id": 1, "acquisition_date": "2999-01-01", "password": PW}).json()["detail"]["code"]
    good = up([tif], {"location_id": 1, "password": PW})                       # the date comes from the file name
    out["upload"] = [good.status_code, good.json().get("acquisition_date"), good.json().get("cover_percent", 0) >= 99, Path(good.json()["mosaic_path"]).is_file()]
    upload_id = good.json()["upload_id"]
    again = up([tif], {"location_id": 1, "password": PW})
    out["same_date_again"] = [again.status_code, again.json()["detail"]["code"]]
    out["registered"] = with_ops_read(lambda conn: conn.execute("SELECT provider, status, CAST(acquisition_date AS VARCHAR) FROM monitoring_imagery_runs WHERE location_id = 1").fetchall())
    out["catalog"] = with_ops_read(lambda conn: conn.execute("SELECT provider, source, CAST(acquisition_date AS VARCHAR) FROM catalog_mosaics WHERE location_id = 1").fetchall())
    from fortress.modules.medium_resolution.daily_scan.application import pipeline
    found = with_ops_read(lambda conn: pipeline._find_requested_imagery(conn, 1, "aoi1", "2026-11-12", exact=True))
    out["scan_finds_it"] = [bool(found), (found or {}).get("provider"), pipeline._imagery_image_path(found).is_file() if found else None]
    pf = http.post("/fortress/scan/preflight", json={"after_date": "2026-11-12", "location_ids": [1]})
    pf2 = http.post("/fortress/scan/preflight", json={"after_date": "2026-11-11", "location_ids": [1]})
    out["preflight_uploaded"] = [pf.status_code, pf.json().get("ready")]                                       # an uploaded date counts as already there
    out["preflight_missing"] = [pf2.status_code, pf2.json().get("ready"), 40 <= (pf2.json()["missing"][0].get("estimated_tiles") or 0) <= 81]
    out["preflight_old"] = http.post("/fortress/scan/preflight", json={"after_date": "2015-06-01", "location_ids": [1]}).status_code
    out["preflight_wide"] = http.post("/fortress/scan/preflight", json={"before_date": "2024-01-01", "after_date": "2026-11-12", "compare_two_dates": True, "location_ids": [1]}).status_code
    listed = http.get("/fortress/imagery/uploads").json()
    out["list_owner"] = [len(listed["uploads"]), listed["used_bytes"] > 0, listed["quota_bytes"] > 0]
    out["audit"] = with_ops_read(lambda conn: conn.execute("SELECT actor FROM monitoring_audit_log WHERE action = 'imagery.upload'").fetchall())

    reset(); login("scan-user2@example.org")                                   # same assigned place, not the owner
    out["other_user_list"] = len(http.get("/fortress/imagery/uploads").json()["uploads"])
    out["other_user_delete"] = http.delete(f"/fortress/imagery/uploads/{upload_id}").status_code
    reset(); login("plain@example.org")                                         # the User role: no scan permission, but the comparison permission
    out["no_permission"] = [http.post("/fortress/imagery/inspect", files=[("files", tif)]).status_code, http.get("/fortress/analysis").status_code]
    square = {"type": "Polygon", "coordinates": [[[77.0, 13.0], [77.02, 13.0], [77.02, 13.02], [77.0, 13.02], [77.0, 13.0]]]}
    out["user_area_check"] = http.post("/fortress/analysis/area/check", json={"geometry": square, "before_date": "2026-01-10", "after_date": "2026-06-10"})
    out["user_area_check"] = [out["user_area_check"].status_code, out["user_area_check"].json()["detail"]["code"]]      # allowed through; no picture service on this server
    reset(); login("nocompare@example.org")                                      # a role that does not hold the comparison permission
    out["no_compare"] = [http.get("/fortress/analysis").status_code, http.post("/fortress/analysis/area/check", json={"geometry": square, "before_date": "2026-01-10", "after_date": "2026-06-10"}).status_code,
                         http.post("/fortress/analysis/area", json={"geometry": square, "before_date": "2026-01-10", "after_date": "2026-06-10"}).status_code]
    reset(); login("admin@example.org")
    out["admin_list"] = len(http.get("/fortress/imagery/uploads").json()["uploads"])
    reset(); login("scan-user@example.org")
    out["owner_delete"] = [http.delete(f"/fortress/imagery/uploads/{upload_id}").status_code, len(http.get("/fortress/imagery/uploads").json()["uploads"])]
    out["after_delete"] = with_ops_read(lambda conn: conn.execute("SELECT (SELECT count(*) FROM monitoring_imagery_runs), (SELECT count(*) FROM catalog_mosaics WHERE source = 'live')").fetchone())

    newp = up([("sat_2026-11-10.tif", geotiff_bytes(36.0, 80.0, 0.03, 200), "image/tiff")],
              {"new_place_name": "From Picture", "password": PW}, "/fortress/imagery/upload-new-place")
    out["new_place"] = [newp.status_code, newp.json().get("location_name"), 100 <= newp.json().get("radius_m", 0) <= 3000, newp.json().get("acquisition_date")]
    mine = {p["location_id"]: p for p in http.get("/fortress/locations").json()}
    out["new_place_visible"] = [newp.json()["location_id"] in mine, mine.get(newp.json()["location_id"], {}).get("created_by")]
    dup = up([("sat_2026-11-11.tif", geotiff_bytes(36.0, 80.0, 0.03, 200), "image/tiff")], {"new_place_name": "from picture", "password": PW}, "/fortress/imagery/upload-new-place")
    out["new_place_duplicate_name"] = dup.status_code
    out["places_after_failed"] = sorted(p["location_name"] for p in http.get("/fortress/locations").json() if "icture" in p["location_name"])

    marker = Path(os.environ["FORTRESS_LIVE_IMAGE_ROOT"]) / ".geoint_nas_ok"
    marker.unlink()                                                             # the NAS share is "not mounted": nothing may be saved and no place may be left over
    down = up([("sat_2026-11-12.tif", geotiff_bytes(37.0, 81.0, 0.03, 200), "image/tiff")], {"new_place_name": "Share Down", "password": PW}, "/fortress/imagery/upload-new-place")
    marker.write_text("")
    out["nas_down"] = [down.status_code, down.json()["detail"]["code"], sorted(p["location_name"] for p in http.get("/fortress/locations").json() if p["location_name"] == "Share Down")]

    # the Georeferencer: a plain picture gets its position from matched points
    def gcps_for(lon, lat, half=0.045, px=300, bad=False):
        step = 2 * half / px
        pts = [{"px": x, "py": y, "lon": lon - half + x * step, "lat": lat + half - y * step} for x, y in ((10, 10), (290, 15), (285, 290), (15, 280))]
        if bad:
            pts[3]["lon"] += 0.05
        return json.dumps(pts)
    def plain_png(name, size=300):
        buf = io.BytesIO(); Image.fromarray(np.random.default_rng(4).integers(0, 255, (size, size, 3), dtype=np.uint8), "RGB").save(buf, "PNG"); return (name, buf.getvalue(), "image/png")
    chk = http.post("/fortress/imagery/georeference/check", files=[("files", plain_png("site_2026-11-09.png"))], data={"gcps": gcps_for(78.0, 34.0)})
    out["georef_check"] = [chk.status_code, chk.json().get("ok"), chk.json().get("rmse_px", 99) < 0.2, chk.json().get("points")]
    badchk = http.post("/fortress/imagery/georeference/check", files=[("files", plain_png("site_2026-11-09.png"))], data={"gcps": gcps_for(78.0, 34.0, bad=True)})
    out["georef_bad"] = [badchk.status_code, badchk.json()["detail"]["code"]]
    few = http.post("/fortress/imagery/georeference/check", files=[("files", plain_png("a.png"))], data={"gcps": "[]"})
    out["georef_few"] = [few.status_code, few.json()["detail"]["code"]]
    with_points = up([plain_png("site_2026-11-09.png")], {"location_id": 1, "password": PW, "gcps": gcps_for(78.0, 34.0)})
    out["georef_upload"] = [with_points.status_code, with_points.json().get("acquisition_date"), with_points.json().get("cover_percent", 0) >= 99]
    no_points = up([plain_png("site_2026-11-08.png")], {"location_id": 1, "password": PW})
    out["georef_without_points"] = [no_points.status_code, no_points.json()["detail"]["code"]]
    bad_points = up([plain_png("site_2026-11-08.png")], {"location_id": 1, "password": PW, "gcps": gcps_for(78.0, 34.0, bad=True)})
    out["georef_bad_upload"] = [bad_points.status_code, bad_points.json()["detail"]["code"]]
    newplace = up([plain_png("sat_2026-11-07.png")], {"new_place_name": "Georeferenced place", "password": PW, "gcps": gcps_for(81.0, 37.0)}, "/fortress/imagery/upload-new-place")
    out["georef_new_place"] = [newplace.status_code, newplace.json().get("location_name"), newplace.json().get("acquisition_date")]
    out["georef_registered"] = with_ops_read(lambda conn: conn.execute("SELECT provider, CAST(acquisition_date AS VARCHAR) FROM monitoring_imagery_runs WHERE location_id = 1 ORDER BY 2").fetchall())

    # comparisons without a position
    started = http.post("/fortress/analysis/unlocated", files={"before": ("a.png", png_bytes(1), "image/png"), "after": ("b.jpg", png_bytes(2), "image/png")},
                        data={"label": "Site visit", "password": PW})
    aid = started.json()["analysis_id"]
    for _ in range(60):
        rec = http.get(f"/fortress/analysis/{aid}").json()
        if rec["status"] != "running":
            break
        time.sleep(0.2)
    out["analysis"] = [started.status_code, rec["status"], rec["stats"].get("change_percentage"), rec["stats"].get("located"), rec["owner"]]
    out["analysis_files"] = [http.get(f"/fortress/analysis/{aid}/files/{k}").status_code for k in ("overlay", "before", "after", "mask")]
    out["analysis_bad_pw"] = http.post("/fortress/analysis/unlocated", files={"before": ("a.png", png_bytes(1), "image/png"), "after": ("b.png", png_bytes(2), "image/png")}, data={"password": "x"}).status_code
    out["analysis_junk"] = http.post("/fortress/analysis/unlocated", files={"before": ("a.png", b"junk", "image/png"), "after": ("b.png", png_bytes(2), "image/png")}, data={"password": PW}).json()["detail"]["code"]
    out["analysis_list_owner"] = len(http.get("/fortress/analysis").json()["analyses"])
    out["no_alert_no_scan_history"] = with_ops_read(lambda conn: conn.execute("SELECT (SELECT count(*) FROM monitoring_alerts), (SELECT count(*) FROM monitoring_scan_runs), (SELECT count(*) FROM monitoring_change_runs)").fetchone())
    reset(); login("scan-user2@example.org")
    out["analysis_other_user"] = [http.get(f"/fortress/analysis/{aid}").status_code, http.get(f"/fortress/analysis/{aid}/files/overlay").status_code,
                                  http.delete(f"/fortress/analysis/{aid}").status_code, len(http.get("/fortress/analysis?all=true").json()["analyses"])]
    reset(); login("admin@example.org")
    out["analysis_admin"] = [len(http.get("/fortress/analysis?all=true").json()["analyses"]), http.get(f"/fortress/analysis/{aid}").status_code]
    reset(); login("scan-user@example.org")
    out["analysis_delete"] = [http.delete(f"/fortress/analysis/{aid}").status_code, http.get(f"/fortress/analysis/{aid}").status_code]

print(json.dumps(out, default=str))
'''


def test_uploaded_pictures_and_comparisons_follow_the_same_access_rules_as_scans(tmp_path):
    live, changes, work = tmp_path / "live", tmp_path / "changes", tmp_path / "work"
    for folder in (live, changes, work):
        folder.mkdir()
    (live / ".geoint_nas_ok").write_text("")
    env = {
        "GEOINT_ACCESS_MODE": "enforce", "GEOINT_CUSTOMER": "fortress_sicd", "ACCESS_PEPPER": "p" * 40,
        "GEOINT_ACCESS_DB_PATH": str(tmp_path / "user-management.duckdb"), "GEOINT_ACCESS_DSN": "", "GEOINT_SAT_DB_DSN": "",
        "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "data"), "GEOINT_MASTER_DB_PATH": str(tmp_path / "master.duckdb"),
        "GEOINT_MOSAIC_DB_PATH": str(tmp_path / "master.duckdb"), "GEOINT_ALERT_DB_PATH": str(tmp_path / "master.duckdb"),
        "FORTRESS_CATALOG_DB_PATH": str(tmp_path / "master.duckdb"), "FORTRESS_OPS_DB_PATH": str(tmp_path / "master.duckdb"),
        "SATELLITE_DUCKDB_PATH": str(tmp_path / "master.duckdb"), "FORTRESS_ENABLED": "false", "FORTRESS_AUTO_INGEST_ON_STARTUP": "false",
        "GEOINT_CATALOG_LOCK_DIR": str(tmp_path / "catalog-locks"), "FORTRESS_LOCK_DIR": str(tmp_path / "fortress-locks"),
        "GEOINT_ALERT_LOCK_DIR": str(tmp_path / "alert-locks"), "ACCESS_TEST_FAST": "1",
        "FORTRESS_LIVE_IMAGE_ROOT": str(live), "FORTRESS_BORDER_IMAGE_ROOT": str(tmp_path / "border"), "FORTRESS_REQUIRE_NAS_MARKER": "on",
        "FORTRESS_CHANGE_OUTPUT_ROOT": str(changes), "UPLOAD_TMP": str(work),
    }
    code = "from geoint.access import crypto\ncrypto.SCRYPT_N = 2**12\n" + SCENARIO
    out = probe(code, env, timeout=280)

    assert out["inspect_located"] == [200, True, "upload", "2026-11-12", "geotiff"]
    assert out["inspect_plain"] == [200, False, "georeference_or_run_without_position"]
    assert out["inspect_junk"] == [422, "bad_type"]
    assert out["plain_refused"] == ["not_located"]
    assert out["bad_password"] == 403 and out["unassigned_place"] == 404 and out["future_date"] == "future_date"
    assert out["upload"] == [201, "2026-11-12", True, True]
    assert out["same_date_again"] == [409, "date_taken"]
    assert out["registered"] == [["upload", "completed", "2026-11-12"]]
    assert out["catalog"] == [["upload", "live", "2026-11-12"]]
    assert out["scan_finds_it"] == [True, "upload", True]
    assert out["preflight_uploaded"] == [200, True] and out["preflight_missing"] == [200, False, True]
    assert out["preflight_old"] == 400 and out["preflight_wide"] == 400
    assert out["list_owner"] == [1, True, True]
    assert out["audit"] == [["user:scan-user@example.org"]]
    assert out["other_user_list"] == 0 and out["other_user_delete"] == 404          # someone else on the same place cannot see or delete it
    assert out["no_permission"] == [403, 200]                                    # a User cannot upload imagery to a place (scan right) but can use comparisons
    assert out["user_area_check"] == [503, "no_provider"]                         # permitted; the server has no satellite picture service (as on dev)
    assert out["no_compare"] == [403, 403, 403]
    assert out["admin_list"] == 1
    assert out["owner_delete"] == [200, 0] and out["after_delete"] == [0, 0]
    assert out["new_place"] == [201, "From Picture", True, "2026-11-10"]
    assert out["new_place_visible"] == [True, "user:scan-user@example.org"]
    assert out["new_place_duplicate_name"] == 409 and out["places_after_failed"] == ["From Picture"]    # a failed attempt leaves no extra place
    assert out["nas_down"] == [503, "nas_unavailable", []]                              # the place made for the picture was taken away again
    assert out["georef_check"] == [200, True, True, 4]
    assert out["georef_bad"] == [422, "points_disagree"] and out["georef_few"] == [422, "too_few_points"]
    assert out["georef_upload"] == [201, "2026-11-09", True]                                                    # the date came from the file name; the place got the picture
    assert out["georef_without_points"] == [422, "not_located"] and out["georef_bad_upload"] == [422, "points_disagree"]
    assert out["georef_new_place"] == [201, "Georeferenced place", "2026-11-07"]
    assert out["georef_registered"] == [["upload", "2026-11-09"]]                                               # the refused ones left nothing behind
    assert out["analysis"] == [202, "completed", 2.5, False, "user:scan-user@example.org"]
    assert out["analysis_files"] == [200, 200, 200, 404]
    assert out["analysis_bad_pw"] == 403 and out["analysis_junk"] == "unreadable"
    assert out["analysis_list_owner"] == 1
    assert out["no_alert_no_scan_history"][0] == 0 and out["no_alert_no_scan_history"][2] == 0          # no alert, no change result, no place history
    assert out["analysis_other_user"] == [404, 404, 404, 0]
    assert out["analysis_admin"] == [1, 200]
    assert out["analysis_delete"] == [200, 404]
