"""End to end on the REAL assembled app (enforce mode, seeded master database): every data path honours region scope.

Runs in a fresh interpreter because the app (and its module-level DB paths) is built at import time.
"""
from __future__ import annotations

import textwrap

from ..helpers import probe

SCENARIO = r'''
import json, os, sys
import duckdb

DB = os.environ["GEOINT_MASTER_DB_PATH"]
from geoint.platform.master_db import ensure_master_runtime
ensure_master_runtime(DB)

# ---- seed (before the app opens the file): 3 sectors, mosaics, change runs, features, alerts -------------------------
c = duckdb.connect(DB)
for lid, name, lat, lon in ((1, "Alpha_1", 30.0, 78.0), (2, "Bravo_2", 31.0, 79.0), (3, "Charlie_3", 32.0, 80.0)):
    c.execute("INSERT INTO locations (location_id, location_name, center_lat, center_lon, radius_m, active) VALUES (?,?,?,?,?,TRUE)", [lid, name, lat, lon, 3000])
    for k in (1, 2):
        c.execute("INSERT INTO mosaics (mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level, mosaic_path, source) VALUES (?,?,?,?,?,?,?)",
                  [lid * 100 + k, lid, k, f"2025-0{k}-15", 15, f"//nas/{name}/{k}.png", "historical"])
    c.execute("INSERT INTO change_runs (change_id, location_id, before_date, after_date, status, model_name, total_area_sq_m, valid_area_sq_m, changed_area_sq_m,"
              " changed_area_percent, feature_count, source_dummy) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)".replace(", source_dummy", "").replace(",?)", ")") if False else
              "INSERT INTO change_runs (change_id, location_id, before_date, after_date, status, model_name, total_area_sq_m, valid_area_sq_m, changed_area_sq_m, changed_area_percent, feature_count) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              [f"c{lid}", lid, "2025-01-15", "2025-02-15", "completed", "mccanet", 1e6, 1e6, 1000.0 * lid, 0.1 * lid, 2])
    c.execute("INSERT INTO change_features (feature_id, change_id, location_id, feature_index, feature_type, area_sq_m) VALUES (?,?,?,?,?,?)",
              [f"f{lid}", f"c{lid}", lid, 0, "change", 1000.0 * lid])
    c.execute("INSERT INTO alerts (location_id, location_name, before_date, after_date, total_area_sq_m, changed_area_sq_m, changed_area_percent, source)"
              " VALUES (?,?,?,?,?,?,?, 'fortress')", [lid, name, "2025-01-15", "2025-02-15", 1e6, 1000.0 * lid, 0.1 * lid])
c.close()

from fastapi.testclient import TestClient
from geoint.main import app
from geoint import sdk

engine = sdk.current().access_engine
svc = engine.service
import dataclasses; svc.settings = dataclasses.replace(svc.settings, two_person_admin_grants=False)   # these scenarios seed admins directly; the two-person rule is tested separately
PW = "Tr1cky-Horse-Staple-7!"

def user(email, role, locs=()):
    root = _root()
    r = svc.create_user(root, email=email, full_name=email.split("@")[0], role_ids=[role], send_invite=False)
    svc.accept_invite(r["invite_token"], PW)
    if locs:
        svc.set_user_regions(root, r["user"]["user_id"], direct=[{"location_id": i} for i in locs])
    return r["user"]["user_id"]

_r = {}
def _root():
    if not _r:
        from geoint.access.models import Principal
        with svc.store.read() as c2:
            row = c2.one("SELECT user_id FROM users WHERE email='root@example.org'")
        if row is None:
            svc.bootstrap_admin("root@example.org", PW)
            with svc.store.read() as c2:
                row = c2.one("SELECT user_id FROM users WHERE email='root@example.org'")
        _r["p"] = Principal(kind="user", subject=row["user_id"], label="root@example.org", roles=frozenset({"platform_admin"}),
                            permissions=frozenset(p["permission_id"] for p in svc.list_permissions()), region_scope="all", locations=None)
    return _r["p"]

out = {}
with TestClient(app, client=("203.0.113.5", 50000)) as http:
    def login(email):
        r = http.post("/fortress/access/login", json={"email": email, "password": PW})
        assert r.status_code == 200 and r.json().get("authenticated"), r.text
        http.headers["X-GeoInt-CSRF"] = r.json()["csrf"]
        return r.json()
    def reset():
        http.cookies.clear(); http.headers.pop("X-GeoInt-CSRF", None)

    # scan targets live in their own table (created by the module's schema startup)
    from geoint.modules.medium_resolution.store.schema import with_ops_write
    def seed_targets(conn):
        for lid, key, name in ((1, "alpha_1", "Alpha_1"), (2, "bravo_2", "Bravo_2"), (3, "charlie_3", "Charlie_3")):
            conn.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, created_at, updated_at)"
                         " VALUES (?,?,?,TRUE, now(), now())", [lid, key, name])
    with_ops_write(seed_targets)

    user("east@example.org", "watchstander", locs=(1,))        # sees Alpha_1 only
    user("duo@example.org", "watchstander", locs=(1, 2))
    user("nobody@example.org", "watchstander", locs=())

    # ---------------- anonymous
    out["anon_mosaics"] = http.get("/mosaics/locations").status_code
    out["anon_health"] = http.get("/health").status_code

    # ---------------- region-limited user: lists
    login("east@example.org")
    out["locations_east"] = sorted(l["location_id"] for l in http.get("/mosaics/locations").json()["locations"])
    out["dates_ok"] = len(http.get("/mosaics/dates?location_id=1").json()["mosaics"])
    out["dates_hidden"] = http.get("/mosaics/dates?location_id=2").json()
    out["dates_missing"] = http.get("/mosaics/dates?location_id=99").json()
    out["sizes_hidden"] = http.get("/mosaics/sizes?location_id=2").json()
    out["mosaic_bbox_hidden"] = http.get("/mosaics/bbox/201").status_code
    out["mosaic_bbox_missing"] = http.get("/mosaics/bbox/99999").status_code
    out["mosaic_image_hidden"] = http.get("/mosaics/image/201").status_code
    out["alerts_east"] = sorted(a["location_id"] for a in http.get("/alerts/list").json())
    out["alerts_count_east"] = http.get("/alerts/count").json()
    out["alerts_locations_east"] = [l["location_id"] for l in http.get("/alerts/locations").json()]
    out["alerts_unread_east"] = http.get("/alerts/unread-count").json()
    out["alerts_filter_hidden"] = http.get("/alerts/list?location_id=2").json()
    out["trend_locations_east"] = sorted(l["location_id"] for l in http.get("/trend/locations").json())
    out["trend_hidden"] = [http.get("/trend/analyze?location_id=2&days_back=365").status_code, http.get("/trend/analyze?location_id=2&days_back=365").json()]
    out["trend_missing"] = [http.get("/trend/analyze?location_id=99&days_back=365").status_code, http.get("/trend/analyze?location_id=99&days_back=365").json()]
    out["locations_fortress_east"] = sorted(l["location_id"] for l in http.get("/fortress/locations").json())
    out["location_hidden"] = http.get("/fortress/locations/2").status_code

    # per-user read state: marking everything read for east must not touch anyone else's unread alerts
    r = http.post("/alerts/mark-read", json={"alert_ids": []})
    out["mark_read"] = r.status_code
    out["alerts_unread_east_after"] = http.get("/alerts/unread-count").json()
    out["alerts_east_unread_only"] = http.get("/alerts/list?unread_only=true").json()
    reset()

    login("duo@example.org")
    out["alerts_unread_duo"] = http.get("/alerts/unread-count").json()          # unaffected by east's read state
    out["alerts_duo"] = sorted(a["location_id"] for a in http.get("/alerts/list").json())
    reset()

    login("nobody@example.org")
    out["nobody_locations"] = http.get("/mosaics/locations").json()
    out["nobody_alerts"] = http.get("/alerts/list").json()
    out["nobody_alert_count"] = http.get("/alerts/count").json()
    reset()

    # ---------------- admin sees everything
    admin_pw_user = user("admin@example.org", "customer_admin")
    r = http.post("/fortress/access/login", json={"email": "admin@example.org", "password": PW})
    http.headers["X-GeoInt-CSRF"] = r.json()["csrf"]
    out["admin_locations"] = sorted(l["location_id"] for l in http.get("/mosaics/locations").json()["locations"])
    out["admin_alerts"] = sorted(a["location_id"] for a in http.get("/alerts/list").json())
    out["admin_unread"] = http.get("/alerts/unread-count").json()
    reset()

    # ---------------- assistant analytics: aggregates only over the caller's data
    from geoint.modules.assistant.application import scoped_data
    from geoint.sdk import scope
    tok = scope.set_scope(scope.Scope(actor="user:east", locations=frozenset({1}), enforcing=True, user_id="u"))
    try:
        cur = scoped_data.scoped_views_cursor(frozenset({1}))
        out["scoped_view_counts"] = {v: cur.execute(f"SELECT COUNT(*) FROM {v}").fetchone()[0] for v in scoped_data.SCOPED_VIEWS}
        out["scoped_total_changed"] = cur.execute("SELECT SUM(changed_area_sq_m) FROM geoint_change_events").fetchone()[0]
        from geoint.modules.assistant.infrastructure.live_db import resolve_location as live_resolve, LocationNotFoundError as LNF
        from geoint.modules.assistant.infrastructure.live_config import DBConfig
        cfg = DBConfig()
        out["resolve_visible"] = live_resolve(cfg, "Alpha_1")["location_id"]
        try:
            live_resolve(cfg, "Bravo_2"); out["resolve_hidden"] = "RESOLVED (LEAK)"
        except LNF as e:
            out["resolve_hidden"] = str(e)
        try:
            live_resolve(cfg, "Brav"); out["resolve_hidden_fuzzy"] = "RESOLVED (LEAK)"
        except LNF as e:
            out["resolve_hidden_fuzzy"] = [str(e), e.candidates]
        # the semantic snapshot (NL-to-SQL) is scoped too
        from geoint.modules.assistant.domain.semantic_layer import get_snapshot_manager
        snap = get_snapshot_manager(cfg).get_for_scope()
        out["snapshot_locations"] = snap.location_names
        out["snapshot_events"] = snap.cursor().execute("SELECT COUNT(*) FROM v_change_events").fetchone()[0]
    finally:
        scope.reset_scope(tok)
    cfg2 = DBConfig()
    from geoint.modules.assistant.domain.semantic_layer import get_snapshot_manager as gsm
    out["global_snapshot_locations"] = gsm(cfg2).get_for_scope().location_names      # no scope -> everything
print(json.dumps(out, default=str))
'''


def test_region_scope_on_the_real_app(tmp_path):
    env = {
        "GEOINT_ACCESS_MODE": "enforce", "GEOINT_CUSTOMER": "fortress_sicd", "ACCESS_PEPPER": "p" * 40,
        "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "data"), "GEOINT_MASTER_DB_PATH": str(tmp_path / "m.duckdb"),
        "GEOINT_MOSAIC_DB_PATH": str(tmp_path / "m.duckdb"), "GEOINT_ALERT_DB_PATH": str(tmp_path / "m.duckdb"),
        "FORTRESS_CATALOG_DB_PATH": str(tmp_path / "m.duckdb"), "FORTRESS_OPS_DB_PATH": str(tmp_path / "m.duckdb"),
        "SATELLITE_DUCKDB_PATH": str(tmp_path / "m.duckdb"), "FORTRESS_ENABLED": "false", "FORTRESS_AUTO_INGEST_ON_STARTUP": "false",
        "GEOINT_CATALOG_LOCK_DIR": str(tmp_path / "locks"), "FORTRESS_LOCK_DIR": str(tmp_path / "flocks"), "GEOINT_ALERT_LOCK_DIR": str(tmp_path / "alocks"),
        "ACCESS_TEST_FAST": "1",
    }
    code = "from geoint.access import crypto\ncrypto.SCRYPT_N = 2**12\n" + SCENARIO
    out = probe(code, env, timeout=280)

    assert out["anon_mosaics"] == 401 and out["anon_health"] == 200
    # --- a user limited to sector 1
    assert out["locations_east"] == [1]
    assert out["dates_ok"] == 2
    assert out["dates_hidden"] == out["dates_missing"] | {"location_id": 2} == {"location_id": 2, "mosaics": []}   # hidden == missing
    assert out["sizes_hidden"] == {"location_id": 2, "sizes": []}
    assert out["mosaic_bbox_hidden"] == out["mosaic_bbox_missing"] == 404
    assert out["mosaic_image_hidden"] == 404
    assert out["alerts_east"] == [1] and out["alerts_count_east"] == {"count": 1} and out["alerts_locations_east"] == [1]
    assert out["alerts_unread_east"] == {"count": 1}
    assert out["alerts_filter_hidden"] == []                                  # asking for a hidden sector explicitly yields nothing
    assert out["trend_locations_east"] == [1]
    assert out["trend_hidden"] == out["trend_missing"] or out["trend_hidden"][0] == out["trend_missing"][0] == 404
    assert out["trend_hidden"][0] == 404 and "99" not in out["trend_hidden"][1]["detail"]
    assert out["locations_fortress_east"] == [1] and out["location_hidden"] == 404
    # --- per-user read state
    assert out["mark_read"] == 200 and out["alerts_unread_east_after"] == {"count": 0} and out["alerts_east_unread_only"] == []
    assert out["alerts_unread_duo"] == {"count": 2}                           # duo's unread alerts untouched by east
    assert out["alerts_duo"] == [1, 2]
    # --- a user with no grants sees nothing
    assert out["nobody_locations"] == {"locations": []} and out["nobody_alerts"] == [] and out["nobody_alert_count"] == {"count": 0}
    # --- admins see everything
    assert out["admin_locations"] == [1, 2, 3] and out["admin_alerts"] == [1, 2, 3] and out["admin_unread"] == {"count": 3}
    # --- assistant: scoped analytics
    assert out["scoped_view_counts"]["geoint_locations"] == 1 and out["scoped_view_counts"]["geoint_change_events"] == 1
    assert out["scoped_total_changed"] == 1000.0                                # NOT 6000: aggregates exclude hidden sectors
    assert out["resolve_visible"] == 1
    assert out["resolve_hidden"].startswith("Sector not found in your assigned operational area")
    assert "Bravo" not in out["resolve_hidden"] or "Bravo_2" not in out["resolve_hidden"].split("Did you mean")[-1]
    assert out["resolve_hidden_fuzzy"][1] == [] and "Bravo" not in " ".join(out["resolve_hidden_fuzzy"][1])
    assert out["snapshot_locations"] == ["Alpha_1"] and out["snapshot_events"] == 1
    assert out["global_snapshot_locations"] == ["Alpha_1", "Bravo_2", "Charlie_3"]
