"""Night-light monitoring: rules, store, the delivery path, the per-night run (measure, judge, alert once, e-mail once, history stays quiet) and the routes.
A real temporary operations database and real (tiny) GeoTIFFs; the alert writer and the mailer are fakes. Nothing is downloaded or scanned."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest
import rasterio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from geoint.modules.medium_resolution.store import schema
from geoint.sdk import host, scope
from fortress import services
from fortress.modules.nightlight.api import policy as nl_policy, routes
from fortress.modules.nightlight.application import service
from fortress.modules.nightlight.domain import rules
from fortress.modules.nightlight.infrastructure import regions, store

TODAY = date.today()
SHAPE_LAT, SHAPE_LON = 29.9, 70.1          # the middle of the tiny raster's top-left corner


def write_tif(path, value, origin=(70.0, 30.0)):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.full((20, 20), np.nan, dtype="float32")
    data[0:4, 0:4] = value
    with rasterio.open(path, "w", driver="GTiff", height=20, width=20, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(origin[0], origin[1], 0.1, 0.1), nodata=float("nan")) as dst:
        dst.write(data, 1)


def unit(day, version="v1", valid=100):
    d = day.isoformat()
    return {"key": f"nl:{d}:{version}", "payload": {"date": d, "version": version, "display_png": f"pngs_bright/{d}.png",
                                                    "satellites": [{"satellite": "noaa21", "tif": f"nightly/{day:%Y/%m}/vnl_noaa21_{day:%Y%m%d}_radiance.tif", "valid_cells": valid, "granules": 2, "mean_radiance_nw": 5.0}]}}


@pytest.fixture()
def vol(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    root = tmp_path / "nl"; root.mkdir()
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_ROOT", str(root))
    schema._SCHEMA_READY.clear(); schema.ensure_schema(db)
    from fortress.modules.medium_resolution.border_blocks.infrastructure import reference as border_reference, store as border_store
    border_reference._ready = False; border_store._ready = False                            # each test has its own database: make the Border scan's tables again
    border_reference.ensure_schema(); border_store.ensure_schema()                          # what the app's start-up does for the Border scan; night light reads its borders
    return root


def seed_regions():
    """Two regions of our own (the 20 presets are brought in on first read; clear them so the test stays small): one over the raster, one far outside it."""
    regions.all_regions()
    host.nightlight_write(lambda c: c.execute("DELETE FROM monitoring_nightlight_regions"))
    a = regions.add_drawn("Alpha plant", regions.box_geojson(SHAPE_LAT, SHAPE_LON, 8.0), "u")
    b = regions.add_drawn("Far away", regions.box_geojson(5.0, 5.0, 8.0), "u")
    return a["region_id"], b["region_id"]


def deliver(root, day, value, version="v1"):
    write_tif(root / f"nightly/{day:%Y/%m}/vnl_noaa21_{day:%Y%m%d}_radiance.tif", value)
    (root / "pngs_bright").mkdir(exist_ok=True)
    (root / f"pngs_bright/{day.isoformat()}.png").write_bytes(b"\x89PNG")
    out = service.engine.register([unit(day, version)])
    assert out["rejected"] == [], out
    return out


@pytest.fixture()
def mail(monkeypatch):
    log = {"alerts": [], "mails": []}
    seen: set[str] = set()

    def create(**kw):
        created = kw["key"] not in seen
        seen.add(kw["key"])
        if created:
            log["alerts"].append(kw)
        return len(seen), created
    monkeypatch.setattr(service.alerts, "create_notice_alert_record", create)
    monkeypatch.setattr(service.alerts, "send_notice_email", lambda s, b, h=None, **kw: (log["mails"].append((s, b, h)) or (True, "")))
    return log


# ------------------------------------------------------------------------------------------------ rules
def test_settings_are_validated_and_read_back_typed():
    assert rules.clean_settings({"drop_percent": "30", "baseline_days": 10, "alert_enabled": False}) == {"drop_percent": 30.0, "baseline_days": 10, "alert_enabled": False}
    for bad in ({"nope": 1}, {"drop_percent": 101}, {"baseline_days": 1}, {"enabled": "yes"}, {"surge_percent": "abc"}):
        with pytest.raises(rules.BadSetting):
            rules.clean_settings(bad)
    assert rules.parse_stored({"drop_percent": "25", "enabled": "false", "baseline_days": "7", "junk": "x"}) == {**rules.DEFAULTS, "drop_percent": 25.0, "enabled": False, "baseline_days": 7}


def judged(change, baseline=10.0, mean=None):
    return {"change_percent": change, "baseline": baseline, "mean": mean if mean is not None else baseline * (1 + (change or 0) / 100), "baseline_nights": 5, "observed_percent": 100.0}


def test_only_a_big_enough_move_against_a_real_normal_speaks():
    s = dict(rules.DEFAULTS)
    assert rules.evaluate(None, s) == [] and rules.evaluate(judged(None), s) == []
    assert rules.evaluate(judged(-39.9), s) == [] and rules.evaluate(judged(99.0), s) == []
    [o] = rules.evaluate(judged(-80), s)
    assert o.rule == "outage" and "80% below normal" in o.text
    [u] = rules.evaluate(judged(150), s)
    assert u.rule == "surge"
    assert rules.evaluate(judged(-90, baseline=0.4), s) == []                                   # a normal that dim makes a percentage meaningless
    assert rules.evaluate(judged(-90), {**s, "drop_percent": 0}) == []                          # rule off
    assert rules.title_of("Alpha", o, -80) == "Night light · Alpha · outage -80%"


# ------------------------------------------------------------------------------------------------ regions + store
def test_the_twenty_monitored_regions_come_in_once_and_a_drawn_area_is_checked(vol):
    rows = regions.all_regions()
    assert len(rows) == 20 and {r["kind"] for r in rows} == {"preset"} and all(not r["watched"] for r in rows)
    assert regions.all_regions() == rows                                                     # a second read does not add them again
    y1 = next(r for r in rows if r["name"] == "Yangbajain-1")
    ring = y1["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1] and min(x for x, _ in ring) < y1["lon"] < max(x for x, _ in ring)
    d = regions.add_drawn("  My   area ", regions.box_geojson(30.0, 70.0, 5.0), "user:a")
    assert d["name"] == "My area" and d["kind"] == "drawn" and d["created_by"] == "user:a" and d["watched"] is False
    for bad, why in ((("", regions.box_geojson(1, 1, 1)), "name"), (("x", {"type": "LineString", "coordinates": [[1, 2], [3, 4]]}), "polygon"), (("my AREA", regions.box_geojson(1, 1, 1)), "already"),
                     (("wide", regions.box_geojson(30, 70, 2000)), "wider"), (("x" * 90, regions.box_geojson(1, 1, 1)), "longer"),
                     (("bow", {"type": "Polygon", "coordinates": [[[0, 0], [2, 2], [2, 0], [0, 2], [0, 0]]]}), "valid")):
        with pytest.raises(regions.BadRegion, match=why):
            regions.add_drawn(*bad, "u")
    assert regions.update(d["region_id"], name="Renamed", watched=True)["watched"] is True and regions.watched_ids() == [d["region_id"]]
    assert regions.delete(d["region_id"]) is True and regions.region(d["region_id"]) is None and regions.delete(9999) is False


def test_settings_roundtrip(vol):
    assert store.get_settings() == rules.DEFAULTS
    assert store.set_settings({"drop_percent": 25})["drop_percent"] == 25.0


# ------------------------------------------------------------------------------------------------ the per-night run
def test_an_outage_tonight_raises_one_alert_one_event_and_one_email(vol, mail):
    a, _b = seed_regions()
    regions.set_watched([a], True)
    for i in range(4, 0, -1):                                                                    # four normal nights: history, so quiet, but they build the region's normal
        d = TODAY - timedelta(days=i + 10)
        deliver(vol, d, 20.0)
        service.process_night(d)
    assert mail["alerts"] == [] and mail["mails"] == []                                          # nothing alarming, and old nights never alert
    tonight = TODAY
    deliver(vol, tonight, 4.0)                                                                   # the lights went down by 80%
    run = service.process_night(tonight)
    assert run["status"] == "completed" and run["places_checked"] == 1 and run["alerts"] == 1 and run["emailed"] is True
    [al] = mail["alerts"]
    assert al["source"] == "nightlight" and al["key"] == f"nightlight:{tonight.isoformat()}:{a}:outage" and al["location_id"] is None and "outage -80%" in al["title"]
    assert al["deep_link"] == f"/#/nightlight?region={a}&date={tonight.isoformat()}"
    assert len(mail["mails"]) == 1 and "Alpha plant" in mail["mails"][0][1]
    evs, total = store.events("outage")
    assert total == 1 and evs[0]["place"] == "Alpha plant" and evs[0]["change_percent"] == -80.0 and evs[0]["baseline"] == 20.0
    again = service.process_night(tonight)                                                       # same night, same version: nothing is done twice
    assert again["status"] == "already_done" and len(mail["alerts"]) == 1
    forced = service.process_night(tonight, force=True)
    assert forced["alerts"] == 0 and len(mail["alerts"]) == 1                                    # forced re-run does not duplicate the alert (same key) nor mail


def test_a_late_delivery_stores_the_event_but_stays_quiet(vol, mail):
    a, _b = seed_regions()
    regions.set_watched([a], True)
    for i in range(5, 1, -1):
        d = TODAY - timedelta(days=30 + i)
        deliver(vol, d, 20.0); service.process_night(d)
    old = TODAY - timedelta(days=30)
    deliver(vol, old, 2.0)
    run = service.process_night(old)
    assert run["status"] == "completed" and run["alerts"] == 0 and mail["alerts"] == []
    assert store.events("outage")[1] == 1                                                        # the fact is recorded, only the noise is withheld
    assert store.recent_runs(1)[0]["quiet"] is True


def test_a_night_with_too_little_seen_is_not_trusted_and_a_new_region_has_no_normal_yet(vol, mail):
    a, b = seed_regions()
    regions.set_watched([a, b], True)
    deliver(vol, TODAY - timedelta(days=2), 20.0); service.process_night(TODAY - timedelta(days=2))
    deliver(vol, TODAY, 1.0)
    run = service.process_night(TODAY)                                                            # only one earlier night: no normal, no verdict
    assert run["places_checked"] == 1 and run["alerts"] == 0 and mail["alerts"] == []            # the far region is outside the raster: not counted


def test_alerts_switch_off_and_the_master_switch_off_skips_everything(vol, mail):
    a, _b = seed_regions()
    regions.set_watched([a], True)
    for i in range(5, 0, -1):
        d = TODAY - timedelta(days=i + 10); deliver(vol, d, 20.0); service.process_night(d)
    store.set_settings({"alert_enabled": False})
    deliver(vol, TODAY, 2.0)
    assert service.process_night(TODAY)["alerts"] == 0 and store.events("outage")[1] == 1
    store.set_settings({"enabled": False, "alert_enabled": True})
    deliver(vol, TODAY - timedelta(days=1), 2.0)
    assert service.process_night(TODAY - timedelta(days=1))["places_checked"] == 0


def test_a_night_with_no_accepted_light_checks_nobody(vol, mail):
    a, _b = seed_regions()
    regions.set_watched([a], True)
    write_tif(vol / f"nightly/{TODAY:%Y/%m}/vnl_noaa21_{TODAY:%Y%m%d}_radiance.tif", 5.0)
    (vol / "pngs_bright").mkdir(exist_ok=True); (vol / f"pngs_bright/{TODAY.isoformat()}.png").write_bytes(b"\x89PNG")
    service.engine.register([unit(TODAY, valid=0)])
    assert service.process_night(TODAY)["places_checked"] == 0
    assert service.process_night(TODAY + timedelta(days=9))["status"] == "no_night"


def test_register_measures_in_the_background_and_answers_at_once(vol, mail, monkeypatch):
    seen = []
    monkeypatch.setattr(service, "process_nights", lambda days, **k: seen.append(days))
    write_tif(vol / f"nightly/{TODAY:%Y/%m}/vnl_noaa21_{TODAY:%Y%m%d}_radiance.tif", 5.0)
    (vol / "pngs_bright").mkdir(exist_ok=True); (vol / f"pngs_bright/{TODAY.isoformat()}.png").write_bytes(b"\x89PNG")
    out = service.register([unit(TODAY)])
    assert out["stored"] == [TODAY.isoformat()]
    import time
    for _ in range(50):
        if seen: break
        time.sleep(0.05)
    assert seen == [[TODAY.isoformat()]]
    assert service.known()["nights"] == {TODAY.isoformat(): {"noaa21": "v1"}}


def test_health_says_what_is_wrong_in_words(vol, mail, monkeypatch):
    h = service.health()
    assert h["verdict"] == "down" and not h["checks"][1]["ok"]
    deliver(vol, TODAY - timedelta(days=20), 5.0)
    h = service.health()
    assert h["verdict"] == "degraded" and "older than 5 days" in [c for c in h["checks"] if c["name"] == "fresh"][0]["text"]
    deliver(vol, TODAY, 5.0)
    assert service.health()["verdict"] == "healthy"
    monkeypatch.delenv("GEOINT_NIGHTLIGHT_ROOT")
    assert service.health()["verdict"] == "down"


# ------------------------------------------------------------------------------------------------ routes
def client():
    app = FastAPI(); app.include_router(routes.router)
    return TestClient(app)


def test_routes_dates_picture_footprint_stats_tiers_and_a_drawn_shape(vol, mail, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    deliver(vol, TODAY, 12.0)
    c = client()
    assert c.get("/fortress/nightlight/dates").json()["dates"][0]["date"] == TODAY.isoformat()
    img = c.get(f"/fortress/nightlight/image/{TODAY.isoformat()}")
    assert img.status_code == 200 and img.content.startswith(b"\x89PNG") and "must-revalidate" in img.headers["cache-control"]
    assert c.get(f"/fortress/nightlight/image/{TODAY.isoformat()}?kind=cloud").status_code == 404
    assert c.get("/fortress/nightlight/image/not-a-date").status_code == 422
    assert c.get(f"/fortress/nightlight/bbox/{TODAY.isoformat()}").json()["coordinates"][0] == [70.0, 30.0]
    st = c.get(f"/fortress/nightlight/stats/{TODAY.isoformat()}").json()
    assert st["classes"]["average"]["cells"] > 0 and st["classes"]["low"]["cells"] == 0
    assert c.get(f"/fortress/nightlight/tier/{TODAY.isoformat()}/average").headers["content-type"] == "image/png"
    assert c.get(f"/fortress/nightlight/tier/{TODAY.isoformat()}/loud").status_code == 404
    assert c.get("/fortress/nightlight/stats/2020-01-01").status_code == 404
    sq = {"type": "Polygon", "coordinates": [[[70.0, 29.8], [70.2, 29.8], [70.2, 30.0], [70.0, 30.0], [70.0, 29.8]]]}
    r = c.post("/fortress/nightlight/aoi/stats", json={"geometry": sq, "date": TODAY.isoformat()}).json()
    assert r["stat"]["mean"] == 12.0 and r["stat"]["observed_percent"] == 100.0
    assert c.post("/fortress/nightlight/aoi/stats", json={"geometry": {"type": "LineString", "coordinates": [[1, 2], [3, 4]]}, "date": TODAY.isoformat()}).status_code == 422
    assert c.post("/fortress/nightlight/aoi/timeline", json={"geometry": sq}).json()["points"][0]["mean"] == 12.0
    for name in ("india", "eez", "rigs", "neighbours"):
        assert c.get(f"/fortress/nightlight/reference/{name}").json()["type"] == "FeatureCollection"
    assert c.get("/fortress/nightlight/reference/secret").status_code == 404


def test_routes_regions_draw_watch_rename_delete_and_history(vol, mail):
    deliver(vol, TODAY, 12.0)
    c = client()
    rows = c.get("/fortress/nightlight/regions").json()["regions"]
    assert len(rows) == 20 and rows[0]["geometry"]["type"] == "Polygon"
    sq = {"type": "Polygon", "coordinates": [[[70.0, 29.8], [70.2, 29.8], [70.2, 30.0], [70.0, 30.0], [70.0, 29.8]]]}
    made = c.post("/fortress/nightlight/regions", json={"name": "Drawn one", "geometry": sq})
    assert made.status_code == 201
    rid = made.json()["region"]["region_id"]
    assert c.post("/fortress/nightlight/regions", json={"name": "drawn ONE", "geometry": sq}).status_code == 422
    assert c.post("/fortress/nightlight/regions", json={"name": "Pt", "geometry": {"type": "LineString", "coordinates": [[1, 2], [3, 4]]}}).status_code == 422
    series = c.get(f"/fortress/nightlight/regions/{rid}/series").json()
    assert series["name"] == "Drawn one" and series["points"][0]["mean"] == 12.0
    assert c.get("/fortress/nightlight/regions/9999/series").status_code == 404
    assert c.patch(f"/fortress/nightlight/regions/{rid}", json={"watched": True, "name": "Renamed"}).json()["region"]["watched"] is True
    assert c.post("/fortress/nightlight/regions/bulk", json={"region_ids": [rid, 1], "watched": False}).json() == {"changed": 2}
    preset = rows[0]["region_id"]
    assert c.delete(f"/fortress/nightlight/regions/{preset}").status_code == 409              # the 20 monitored regions stay; they can be switched off
    assert c.delete(f"/fortress/nightlight/regions/{rid}").status_code == 204 and c.delete(f"/fortress/nightlight/regions/{rid}").status_code == 404
    assert c.put("/fortress/nightlight/settings", json={"drop_percent": 33}).json()["settings"]["drop_percent"] == 33.0
    assert c.put("/fortress/nightlight/settings", json={"drop_percent": 500}).status_code == 422
    assert c.get("/fortress/nightlight/settings").json()["defaults"]["drop_percent"] == 40.0
    assert c.get("/fortress/nightlight/events").json() == {"events": [], "total": 0}
    assert c.post("/fortress/nightlight/reprocess", json={"dates": [TODAY.isoformat()]}).json()["runs"][0]["status"] == "completed"
    assert c.get("/fortress/nightlight/status").json()["nights"] == 1


def test_every_route_has_a_policy_and_machine_routes_are_public_only_through_the_token():
    pol = nl_policy.route_policies()
    mine = {(m, r.path) for r in routes.router.routes for m in r.methods if m != "HEAD"}
    assert mine <= {k for k in pol}, mine - set(pol)
    for (m, path), spec in pol.items():
        if path.startswith("/internal/"):
            assert spec.public
        else:
            assert spec.permission and not spec.public
    manage = "fortress_sicd.nightlight.manage"                                           # running the collector, editing regions, the alert rules: the night-light manager's permission, not a scan permission
    for key in (("PUT", "/fortress/nightlight/settings"), ("DELETE", "/fortress/nightlight/regions/{region_id}"), ("PATCH", "/fortress/nightlight/regions/{region_id}"), ("POST", "/fortress/nightlight/collector/run"),
                ("GET", "/fortress/nightlight/download"), ("POST", "/fortress/nightlight/reprocess"), ("POST", "/fortress/nightlight/regions/import/commit")):
        assert pol[key].permission == manage, key
    assert pol[("POST", "/fortress/nightlight/regions")].permission == "fortress_sicd.nightlight.view" and pol[("GET", "/fortress/nightlight/dates")].permission == "fortress_sicd.nightlight.view"
    assert not any(p.permission.startswith("geoint.scan") for k, p in pol.items() if not k[1].startswith("/internal/"))        # night light never needs a satellite scan permission


def test_border_monitoring_uses_the_border_scans_corridor_and_draws_only_that_light(vol, mail, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    deliver(vol, TODAY, 12.0)                       # the tiny raster (70-72 E, 28-30 N) covers a piece of the India-Pakistan border
    tif = vol / f"nightly/{TODAY:%Y/%m}/vnl_noaa21_{TODAY:%Y%m%d}_radiance.tif"
    with rasterio.open(tif, "r+") as dst:           # light on every cell, so whatever the corridor touches is lit
        dst.write(np.full((1, 20, 20), 12.0, dtype="float32"))
    c = client()
    body = {"date": TODAY.isoformat(), "codes": ["PAK"], "india_n": 20, "foreign_n": 20}      # the same tiles-on-each-side setting as the Border scan
    r = c.post("/fortress/nightlight/border/measure", json=body)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["kind"] == "corridor" and j["total"]["cells"] > 0 and j["total"]["mean"] == 12.0 and set(j["parts"]) <= {"PAK:border", "PAK:india", "PAK:foreign"} and j["tiles"]["total_tiles"] > 0
    assert 70.0 <= j["coordinates"][0][0] and j["coordinates"][1][0] <= 72.0
    pic = c.get(f"/fortress/nightlight/clip/{j['token']}")
    assert pic.status_code == 200 and pic.headers["content-type"] == "image/png"
    narrow = c.post("/fortress/nightlight/border/measure", json={**body, "india_n": 0, "foreign_n": 0}).json()
    assert narrow["total"]["cells"] <= j["total"]["cells"]                                      # fewer tiles on each side: less light counted
    assert c.post("/fortress/nightlight/border/measure", json={**body, "codes": ["ZZZ"]}).status_code == 422
    assert c.post("/fortress/nightlight/border/measure", json={**body, "india_n": 900}).status_code == 422
    box = c.post("/fortress/nightlight/border/measure", json={"date": TODAY.isoformat(), "region": {"west": 70.2, "south": 28.2, "east": 70.8, "north": 28.8}}).json()
    assert box["kind"] == "box" and box["total"]["mean"] == 12.0
    assert c.post("/fortress/nightlight/border/measure", json={"date": "2020-01-01", "codes": ["PAK"]}).status_code == 404
    assert c.get("/fortress/nightlight/clip/not-a-token").status_code == 404


def test_one_region_only_light_and_its_spikes(vol, mail, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    deliver(vol, TODAY, 12.0)
    c = client()
    sq = {"type": "Polygon", "coordinates": [[[70.0, 29.8], [70.2, 29.8], [70.2, 30.0], [70.0, 30.0], [70.0, 29.8]]]}
    rid = c.post("/fortress/nightlight/regions", json={"name": "Lit corner", "geometry": sq}).json()["region"]["region_id"]
    j = c.get(f"/fortress/nightlight/regions/{rid}/light/{TODAY.isoformat()}").json()
    assert j["stat"]["mean"] == 12.0 and j["name"] == "Lit corner" and c.get(f"/fortress/nightlight/clip/{j['token']}").status_code == 200
    assert c.get(f"/fortress/nightlight/regions/{rid}/light/2020-01-01").status_code == 404
    assert c.get("/fortress/nightlight/regions/9999/light/2026-01-01").status_code == 404
    sp = c.get(f"/fortress/nightlight/regions/{rid}/spikes").json()
    assert sp["status"] == "no_pair" and sp["features"]["features"] == []                        # one night only: nothing to compare, said in words


def test_rgb_and_maritime_routes(vol, mail, tmp_path, monkeypatch):
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    days = [TODAY - timedelta(days=6), TODAY - timedelta(days=3), TODAY]
    for d, v in zip(days, (12.0, 12.0, 30.0)):
        deliver(vol, d, v)
        with rasterio.open(vol / f"nightly/{d:%Y/%m}/vnl_noaa21_{d:%Y%m%d}_radiance.tif", "r+") as dst:
            dst.write(np.full((1, 20, 20), v, dtype="float32"))
    c = client()
    sq = {"type": "Polygon", "coordinates": [[[70.2, 28.2], [70.8, 28.2], [70.8, 28.8], [70.2, 28.8], [70.2, 28.2]]]}
    rid = c.post("/fortress/nightlight/regions", json={"name": "Composite area", "geometry": sq}).json()["region"]["region_id"]
    plan = c.get(f"/fortress/nightlight/regions/{rid}/rgb/plan").json()
    assert plan["usable"] == [d.isoformat() for d in days] and plan["triplets"] == [plan["usable"]]
    q = ",".join(d.isoformat() for d in days)
    r = c.get(f"/fortress/nightlight/regions/{rid}/rgb?dates={q}&view=rgb").json()
    assert r["view"] == "rgb" and len(r["legend"]) == 6 and c.get(f"/fortress/nightlight/clip/{r['token']}").status_code == 200
    assert c.get(f"/fortress/nightlight/regions/{rid}/rgb?dates={q}&view=change").json()["view"] == "change"
    assert c.get(f"/fortress/nightlight/regions/{rid}/rgb?dates={days[0]},{days[0]},{days[1]}&view=rgb").status_code == 422
    assert c.get(f"/fortress/nightlight/regions/{rid}/rgb?dates=junk&view=rgb").status_code == 422
    assert c.get("/fortress/nightlight/regions/9999/rgb/plan").status_code == 404
    assert c.get("/fortress/nightlight/maritime/eez").json()["count"] == 7
    assert c.get("/fortress/nightlight/maritime/fishing-bans?day=2026-05-01").json()["east_coast"]["status"] == "ACTIVE"
    m = c.get(f"/fortress/nightlight/maritime/lit-vs-ais/{TODAY.isoformat()}")
    assert m.status_code in (200, 404)                                                       # the tiny raster is nowhere near the Indian Ocean window: a plain answer either way
    assert c.get(f"/fortress/nightlight/maritime/lit-vs-ais/{TODAY.isoformat()}?threshold=0.1").status_code == 422


def test_storage_report_lists_sizes_and_ages_and_flags_missing_files(vol, mail):
    deliver(vol, TODAY, 12.0); deliver(vol, TODAY - timedelta(days=9), 12.0)
    (vol / f"pngs_bright/{TODAY.isoformat()}.png").unlink()                                      # a picture that went missing
    j = client().get("/fortress/nightlight/storage").json()
    assert [n["date"] for n in j["nights"]] == [TODAY.isoformat(), (TODAY - timedelta(days=9)).isoformat()] and j["nights"][1]["age_days"] == 9
    assert j["total_bytes"] > 0 and j["total_files"] >= 3 and j["missing_files"] == 1 and j["newest"] == TODAY.isoformat()


def test_the_border_explorer_reads_the_borders_through_night_light_routes_with_the_same_answers(vol):
    c = client()
    ov = c.get("/fortress/nightlight/border/overview").json()
    assert {b["code"] for b in ov["borders"]} >= {"PAK", "CHN"} and ov["limits"]
    assert isinstance(c.get("/fortress/nightlight/border/states").json()["states"], list)
    lines = c.get("/fortress/nightlight/border/lines")
    assert lines.status_code == 200 and lines.json()["type"] == "FeatureCollection" and lines.json()["features"]
    cov = c.post("/fortress/nightlight/border/coverage", json={"codes": ["PAK"], "india_n": 2, "foreign_n": 3}).json()
    assert cov["india_n"] == 2 and cov["foreign_n"] == 3 and cov["runs"]["PAK"]["india"] and cov["total"]["total_tiles"] > 0
    assert c.post("/fortress/nightlight/border/coverage", json={"codes": ["PAK"], "india_n": 900}).status_code == 422
    assert c.post("/fortress/nightlight/border/coverage", json={"codes": ["ZZZ"]}).status_code == 422


def test_regions_by_point_move_export_and_the_excel_import_with_preview(vol, mail):
    import io
    from openpyxl import Workbook, load_workbook
    c = client()
    base = "/fortress/nightlight/regions"
    made = c.post(f"{base}/box", json={"name": "Delhi hub", "latitude": 28.6139, "longitude": 77.209, "half_width_km": 25})
    assert made.status_code == 201
    rid = made.json()["region"]["region_id"]
    assert c.post(f"{base}/box", json={"name": "delhi HUB", "latitude": 1, "longitude": 1, "half_width_km": 5}).status_code == 422          # same name
    assert c.post(f"{base}/box", json={"name": "Bad", "latitude": 95, "longitude": 1, "half_width_km": 5}).status_code == 422                 # not on Earth
    assert c.post(f"{base}/box", json={"name": "Huge", "latitude": 1, "longitude": 1, "half_width_km": 900}).status_code == 422              # wider than 500 km
    # move it: all three of latitude, longitude, half-width are needed
    assert c.patch(f"{base}/{rid}", json={"latitude": 19.07}).status_code == 422
    moved = c.patch(f"{base}/{rid}", json={"latitude": 19.076, "longitude": 72.8777, "half_width_km": 10}).json()["region"]
    assert abs(moved["lat"] - 19.076) < 1e-6 and abs(moved["lon"] - 72.8777) < 1e-6
    # the list says who added it
    row = next(r for r in c.get(base).json()["regions"] if r["region_id"] == rid)
    assert row["created_at"] and "created_by" in row
    # export is a real workbook with a Regions sheet and a how-to sheet; the template has the example row
    xl = c.get(f"{base}/export")
    assert xl.status_code == 200 and "spreadsheetml" in xl.headers["content-type"]
    wb = load_workbook(io.BytesIO(xl.content))
    assert wb.sheetnames == ["Regions", "How to fill"] and any(r[0].value == "Delhi hub" for r in wb["Regions"].iter_rows(min_row=2))
    tpl = load_workbook(io.BytesIO(c.get(f"{base}/export?template=true").content))
    assert tpl["Regions"].max_row == 2
    # import: preview first, nothing saved until commit
    sheet = Workbook()
    ws = sheet.active
    ws.title = "Regions"
    ws.append(["name", "latitude", "longitude", "half_width_km", "watched"])
    ws.append(["Delhi hub", 28.6139, 77.209, 25, "no"])                           # exists -> moved back
    ws.append(["Chennai port", "13°04'N", "80°17'E", 15, "yes"])                 # new, in degrees-minutes
    ws.append(["Broken", "abc", 10, 5, "no"])                                    # problem
    ws.append(["Chennai PORT", 13.1, 80.3, 5, "no"])                             # the same name twice
    buf = io.BytesIO()
    sheet.save(buf)
    before = len(c.get(base).json()["regions"])
    pv = c.post(f"{base}/import/preview", files={"file": ("r.xlsx", buf.getvalue(), "application/octet-stream")}).json()
    assert pv["counts"] == {"new": 1, "update": 1, "problem": 2} and pv["requires_commit"] is True
    assert len(c.get(base).json()["regions"]) == before
    done = c.post(f"{base}/import/commit", json={"import_id": pv["import_id"]}).json()
    assert done["added"] == 1 and done["changed"] == 1 and done["skipped"] == 0
    after = {r["name"]: r for r in c.get(base).json()["regions"]}
    assert abs(after["Chennai port"]["lat"] - (13 + 4 / 60)) < 1e-6 and after["Chennai port"]["watched"] is True and abs(after["Delhi hub"]["lat"] - 28.6139) < 1e-6
    assert c.post(f"{base}/import/commit", json={"import_id": pv["import_id"]}).status_code == 422                                          # a preview is used once
    # a file that is not a sheet, and a sheet without the columns, are sentences not crashes
    assert c.post(f"{base}/import/preview", files={"file": ("x.xlsx", b"not a sheet", "application/octet-stream")}).status_code == 422
    assert c.post(f"{base}/import/preview", files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")}).status_code == 422
    csv_ok = c.post(f"{base}/import/preview", files={"file": ("x.csv", b"name,latitude,longitude\nCsv place,10,20\n", "text/csv")}).json()
    assert csv_ok["counts"]["new"] == 1 and csv_ok["rows"][0]["half_width_km"] == 20.0                                                      # empty half-width -> 20 km


def test_rgb_sets_files_and_contact_sheet(vol, mail, tmp_path, monkeypatch):
    import io
    from PIL import Image
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    days = [TODAY - timedelta(days=k) for k in (8, 6, 4, 2, 0)]
    for d, v in zip(days, (12.0, 14.0, 12.0, 30.0, 12.0)):
        deliver(vol, d, v)
        with rasterio.open(vol / f"nightly/{d:%Y/%m}/vnl_noaa21_{d:%Y%m%d}_radiance.tif", "r+") as dst:
            dst.write(np.full((1, 20, 20), v, dtype="float32"))
    c = client()
    base = "/fortress/nightlight/regions"
    sq = {"type": "Polygon", "coordinates": [[[70.2, 28.2], [70.8, 28.2], [70.8, 28.8], [70.2, 28.8], [70.2, 28.2]]]}
    rid = c.post(base, json={"name": "Composite area", "geometry": sq}).json()["region"]["region_id"]
    plan = c.get(f"{base}/{rid}/rgb/plan").json()
    iso = [d.isoformat() for d in days]
    assert plan["usable"] == iso and len(plan["triplets"]) == 3
    rnd = plan["random"]                                                            # seeded: the same every time, never a plain neighbour set, each in date order
    assert rnd == c.get(f"{base}/{rid}/rgb/plan").json()["random"] and 1 <= len(rnd) <= 8
    assert all(t == sorted(t) and t not in plan["triplets"] for t in rnd)
    # the person's own order: the first night chosen is red
    q = ",".join([iso[4], iso[0], iso[2]])
    ordered = c.get(f"{base}/{rid}/rgb?dates={q}&view=rgb&keep_order=true").json()
    chrono = c.get(f"{base}/{rid}/rgb?dates={q}&view=rgb").json()
    assert ordered["dates"] == [iso[4], iso[0], iso[2]] and chrono["dates"] == sorted([iso[4], iso[0], iso[2]]) and ordered["token"] != chrono["token"]
    # titled picture: a real PNG, bigger than the composite itself (title, axes, legend around it)
    png = c.get(f"{base}/{rid}/rgb/export?dates={q}&view=rgb&format=png&keep_order=true")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png" and "attachment" in png.headers["content-disposition"] and ".png" in png.headers["content-disposition"]
    im = Image.open(io.BytesIO(png.content))
    assert im.width >= 1000 and im.height > 500
    chg = c.get(f"{base}/{rid}/rgb/export?dates={q}&view=change&format=png")
    assert chg.status_code == 200 and Image.open(io.BytesIO(chg.content)).width >= 1000
    # GeoTIFFs for QGIS: the picture (4 bands, uint8) and the stack (3 float bands = the three nights, band 1 = first night chosen)
    tif = c.get(f"{base}/{rid}/rgb/export?dates={q}&view=rgb&format=tif&keep_order=true")
    assert tif.status_code == 200, tif.text[:300]
    with rasterio.open(io.BytesIO(tif.content)) as src:
        assert src.count == 4 and src.dtypes[0] == "uint8" and str(src.crs) == "EPSG:4326"
    stack = c.get(f"{base}/{rid}/rgb/export?dates={q}&view=rgb&format=stack&keep_order=true")
    with rasterio.open(io.BytesIO(stack.content)) as src:
        assert src.count == 3 and src.dtypes[0] == "float32" and src.descriptions == (iso[4], iso[0], iso[2])
        assert abs(float(np.nanmax(src.read(1))) - np.log10(12.0)) < 1e-3                # band 1 is the first night chosen (12 nW)
        assert abs(float(np.nanmax(src.read(3))) - np.log10(12.0)) < 1e-3
    assert c.get(f"{base}/{rid}/rgb/export?dates={iso[0]},{iso[0]},{iso[1]}&format=png").status_code == 422
    assert c.get(f"{base}/{rid}/rgb/export?dates={q}&format=exe").status_code == 422
    assert c.get(f"{base}/9999/rgb/export?dates={q}&format=png").status_code == 404
    # contact sheets: sliding and random, and "not enough nights" is a plain answer
    for which in ("sliding", "random"):
        sh = c.get(f"{base}/{rid}/rgb/sheet?set={which}")
        assert sh.status_code == 200 and Image.open(io.BytesIO(sh.content)).width >= 800
    assert c.get(f"{base}/{rid}/rgb/sheet?set=bogus").status_code == 422


def test_rgb_smoothing_calms_speckle_and_never_adds_light():
    from geoint.modules.nightlight.application import rgb
    rng = np.random.default_rng(3)
    a = 10.0 * (1 + 0.5 * rng.standard_normal((60, 60)))
    a = np.clip(a, 1.0, None)
    a[20:25, 20:25] = np.nan                                       # a hole (cloud): stays a hole
    a[:, 0] = np.nan
    s = rgb._smooth(a, 1.0)
    assert np.array_equal(np.isnan(s), np.isnan(a))               # no data stays no data, nothing is filled in
    assert np.nanstd(s) < np.nanstd(a) * 0.6                      # the speckle is calmer
    assert abs(np.nanmean(s) - np.nanmean(a)) < 0.5               # and the light is the same overall
    assert rgb._smooth(a, 0) is a                                 # off means untouched


def test_the_data_hub_routes_pass_through_to_the_collector_and_say_so_when_it_is_away(vol, monkeypatch):
    import httpx
    from fortress.modules.imagery.feeds.infrastructure import control_client as cc
    monkeypatch.setenv("GEOINT_INGEST_CONTROL_URL", "http://ingest:8780"); monkeypatch.setenv("GEOINT_INGEST_CONTROL_TOKEN", "t")
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path))
        if req.url.path.endswith("test-login"):
            return httpx.Response(409, json={"detail": "The NASA download is switched off (INGEST_NIGHTLIGHT_ACQUIRE)."})
        return httpx.Response(200, json={"acquire_enabled": False, "username_set": True, "password_set": False, "candidates": [], "manifest": [], "counts": {}})
    real = cc.call
    monkeypatch.setattr(cc, "call", lambda m, p, **kw: real(m, p, transport=httpx.MockTransport(handler), **kw))
    c = client()
    j = c.get("/fortress/nightlight/download").json()
    assert j["username_set"] is True and j["acquire_enabled"] is False and seen[0] == ("GET", "/nightlight/download")
    r = c.post("/fortress/nightlight/download/test-login")
    assert r.status_code == 409 and "switched off" in r.json()["detail"]
    monkeypatch.delenv("GEOINT_INGEST_CONTROL_URL")
    monkeypatch.setattr(cc, "call", real)
    assert c.get("/fortress/nightlight/download").status_code == 503


def test_roles_are_one_per_module_and_night_light_is_its_own():
    from fortress.platform.policy import FortressAccessPolicy
    pol = FortressAccessPolicy()
    roles = {r.role_id: set(r.permissions) for r in pol.roles()}
    view, manage = "fortress_sicd.nightlight.view", "fortress_sicd.nightlight.manage"
    assert view not in roles["watchstander"] and view not in roles["osm_analyst"] and manage not in roles["watchstander"]                  # a satellite-imagery User does not get night light
    assert view in roles["nightlight_viewer"] and manage not in roles["nightlight_viewer"] and manage in roles["nightlight_manager"] and view in roles["nightlight_manager"]
    assert "geoint.gis.workspace" in roles["gis_user"] and not any(p.startswith("geoint.scan") for p in roles["nightlight_manager"] | roles["nightlight_viewer"] | roles["gis_user"])
    assert "fortress_sicd.osm.view" not in roles["nightlight_manager"] and "geoint.changes.review" not in roles["nightlight_viewer"]         # the modules do not leak into each other
    implied = pol.implied_roles()
    assert implied["nightlight_manager"] == ("nightlight_viewer",) and {"nightlight_manager", "gis_user", "watchstander", "osm_analyst"} <= set(implied["customer_admin"])
    assert {p.permission_id for p in pol.permissions()} >= {view, manage}


def test_rgb_over_a_drawn_area_with_three_chosen_nights(vol, mail, tmp_path, monkeypatch):
    import io
    from PIL import Image
    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "cache"))
    days = [TODAY - timedelta(days=k) for k in (6, 4, 2, 0)]
    for d, v in zip(days, (12.0, 14.0, 30.0, 12.0)):
        deliver(vol, d, v)
        with rasterio.open(vol / f"nightly/{d:%Y/%m}/vnl_noaa21_{d:%Y%m%d}_radiance.tif", "r+") as dst:
            dst.write(np.full((1, 20, 20), v, dtype="float32"))
    c = client()
    area = {"type": "Polygon", "coordinates": [[[70.2, 28.2], [70.8, 28.2], [70.8, 28.8], [70.2, 28.8], [70.2, 28.2]]]}
    base = "/fortress/nightlight"
    plan = c.post(f"{base}/rgb/plan", json={"geometry": area}).json()
    iso = [d.isoformat() for d in days]
    assert plan["usable"] == iso and len(plan["triplets"]) == 2
    pick = [iso[3], iso[0], iso[2]]                                              # the person's own three nights, in the order they chose
    r = c.post(f"{base}/rgb", json={"geometry": area, "dates": pick, "smooth": 1}).json()
    assert r["dates"] == pick and r["view"] == "rgb" and len(r["legend"]) == 6 and c.get(f"{base}/clip/{r['token']}").status_code == 200
    assert c.post(f"{base}/rgb", json={"geometry": area, "dates": pick, "view": "change"}).json()["view"] == "change"
    png = c.post(f"{base}/rgb/export", json={"geometry": area, "dates": pick, "name": "My area", "format": "png"})
    assert png.status_code == 200 and Image.open(io.BytesIO(png.content)).width >= 1000 and "attachment" in png.headers["content-disposition"]
    tif = c.post(f"{base}/rgb/export", json={"geometry": area, "dates": pick, "format": "stack"})
    with rasterio.open(io.BytesIO(tif.content)) as src:
        assert src.count == 3 and src.descriptions == tuple(pick)
    # the same checks as for a region
    assert c.post(f"{base}/rgb", json={"geometry": area, "dates": [iso[0], iso[0], iso[1]]}).status_code == 422
    assert c.post(f"{base}/rgb", json={"geometry": area, "dates": [iso[0], iso[1]]}).status_code == 422
    assert c.post(f"{base}/rgb", json={"geometry": {"type": "LineString", "coordinates": [[1, 2], [3, 4]]}, "dates": pick}).status_code == 422
    wide = {"type": "Polygon", "coordinates": [[[60, 10], [90, 10], [90, 40], [60, 40], [60, 10]]]}
    assert c.post(f"{base}/rgb/plan", json={"geometry": wide}).status_code == 422                 # a country, not an area


def test_registering_a_night_measures_every_region_so_a_trend_opens_at_once(vol, mail):
    deliver(vol, TODAY, 12.0)
    regions.all_regions()
    mine = regions.add_drawn("Inside the raster", regions.box_geojson(SHAPE_LAT, SHAPE_LON, 8.0), "u")["region_id"]
    other = regions.add_drawn("Another one", regions.box_geojson(SHAPE_LAT, SHAPE_LON, 6.0), "u")["region_id"]
    assert not regions.watched_ids()                                                        # neither is watched: before, only watched regions were measured
    assert not repository_stats(mine) and not repository_stats(other)
    made = service.measure_all_regions([TODAY.isoformat()])
    assert made == 2 and repository_stats(mine) and repository_stats(other)               # every region with light that night now has its number stored (the 20 presets are far away)
    assert service.measure_all_regions([TODAY.isoformat()]) == 2                           # asking again is cheap and changes nothing


def repository_stats(rid):
    from geoint.modules.nightlight.infrastructure import repository
    return repository.stats_of(rid)


def scoped_client(user, perms):
    """A client whose every request carries a signed-in caller (the access guard's job in production)."""
    app = FastAPI(); app.include_router(routes.router)

    @app.middleware("http")
    async def guard(request, call_next):
        token = scope.set_scope(scope.Scope(actor=f"user:{user}", user_id=user, enforcing=True, permissions=frozenset(perms)))
        try:
            return await call_next(request)
        finally:
            scope.reset_scope(token)
    return TestClient(app)


def test_region_groups_grants_and_what_each_kind_of_person_sees(vol, mail):
    VIEW, MANAGE = "fortress_sicd.nightlight.view", "fortress_sicd.nightlight.manage"
    admin = scoped_client("boss", {MANAGE, VIEW})
    base = "/fortress/nightlight"
    ids = [r["region_id"] for r in admin.get(f"{base}/regions").json()["regions"]]
    assert len(ids) == 20                                                                  # a manager sees every region
    g = admin.post(f"{base}/region-groups", json={"name": "Tibet east", "description": "x", "region_ids": ids[:3]})
    assert g.status_code == 201 and g.json()["group"]["region_ids"] == sorted(ids[:3])
    gid = g.json()["group"]["group_id"]
    assert admin.post(f"{base}/region-groups", json={"name": "tibet EAST", "region_ids": []}).status_code == 422          # same name
    assert admin.post(f"{base}/region-groups", json={"name": "Bad", "region_ids": [9999]}).status_code == 422             # unknown region
    assert admin.post(f"{base}/region-groups", json={"name": "!", "region_ids": []}).status_code in (422,)                # not a valid name
    # a viewer with nothing given sees nothing; with the group, only its regions; with one more region, that one too
    me = scoped_client("viewer1", {VIEW})
    assert me.get(f"{base}/regions").json()["regions"] == [] and me.get(f"{base}/my-regions").json() == {"scope": "granted", "total": 0, "of": 20}
    assert me.get(f"{base}/regions/{ids[0]}/series").status_code == 404                  # not theirs: not there
    assert admin.put(f"{base}/users/viewer1/regions", json={"groups": [gid], "regions": [ids[10]]}).json() == {"groups": [gid], "regions": [ids[10]]}
    seen = sorted(r["region_id"] for r in me.get(f"{base}/regions").json()["regions"])
    assert seen == sorted([*ids[:3], ids[10]]) and me.get(f"{base}/my-regions").json()["total"] == 4
    assert me.get(f"{base}/regions/{ids[0]}/series").status_code == 200 and me.get(f"{base}/regions/{ids[5]}/series").status_code == 404
    # what a viewer may not do
    # a viewer who adds an area keeps seeing it
    sq = {"type": "Polygon", "coordinates": [[[70.0, 29.8], [70.2, 29.8], [70.2, 30.0], [70.0, 30.0], [70.0, 29.8]]]}
    mine = me.post(f"{base}/regions", json={"name": "My own area", "geometry": sq}).json()["region"]["region_id"]
    assert mine in [r["region_id"] for r in me.get(f"{base}/regions").json()["regions"]]
    # editing a group changes what its people see; deleting a group takes it away from them
    assert admin.put(f"{base}/region-groups/{gid}", json={"name": "Tibet east", "region_ids": ids[:1]}).json()["group"]["region_ids"] == [ids[0]]
    assert sorted(r["region_id"] for r in me.get(f"{base}/regions").json()["regions"]) == sorted([ids[0], ids[10], mine])
    assert admin.get(f"{base}/region-groups").json()["groups"][0]["people"] == 1
    assert admin.delete(f"{base}/region-groups/{gid}").status_code == 204 and admin.delete(f"{base}/region-groups/{gid}").status_code == 404
    assert sorted(r["region_id"] for r in me.get(f"{base}/regions").json()["regions"]) == sorted([ids[10], mine])
    # an unknown group in a grant is refused and nothing is half saved
    assert admin.put(f"{base}/users/viewer1/regions", json={"groups": [4242], "regions": []}).status_code == 422
    assert admin.get(f"{base}/users/viewer1/regions").json() == {"groups": [], "regions": sorted([ids[10], mine])} or admin.get(f"{base}/users/viewer1/regions").json()["regions"] == [ids[10], mine]
    # removing a region removes it from groups and grants
    admin.delete(f"{base}/regions/{mine}")
    assert mine not in [r["region_id"] for r in me.get(f"{base}/regions").json()["regions"]]


def test_border_measure_refuses_a_night_that_is_not_there_or_has_no_light_in_words(vol, mail):
    write_tif(vol / f"nightly/{TODAY:%Y/%m}/vnl_noaa21_{TODAY:%Y%m%d}_radiance.tif", 12.0)
    (vol / "pngs_bright").mkdir(exist_ok=True); (vol / f"pngs_bright/{TODAY.isoformat()}.png").write_bytes(b"\x89PNG")
    assert service.engine.register([unit(TODAY, valid=0)])["rejected"] == []         # a night with no accepted cells
    c = client()
    body = {"date": TODAY.isoformat(), "codes": ["PAK"], "states": [], "india_km": 5, "foreign_km": 5}
    r = c.post("/fortress/nightlight/border/measure", json=body)
    assert r.status_code == 422 and "No accepted light" in r.json()["detail"]
    assert c.post("/fortress/nightlight/border/measure", json={**body, "date": (TODAY - timedelta(days=30)).isoformat()}).status_code == 404


def test_change_hub_levels_scatter_ranking_resolved_export_and_spike_radar(vol, mail):
    a, b = seed_regions()
    regions.set_watched([a], True)
    # Build 4 baseline nights at 10 nW
    for i in range(6, 2, -1):
        d = TODAY - timedelta(days=i)
        deliver(vol, d, 10.0)
        service.process_night(d)
    # Night -2: blackout (-85%) on region a
    d_blackout = TODAY - timedelta(days=2)
    deliver(vol, d_blackout, 1.5)
    service.process_night(d_blackout)
    # Night -1: flood (+300%) on region a
    d_flood = TODAY - timedelta(days=1)
    deliver(vol, d_flood, 40.0)
    service.process_night(d_flood)
    # Tonight: region a returns to normal (10 nW), resolving earlier anomalies
    deliver(vol, TODAY, 10.0)
    service.process_night(TODAY)

    # Also test level classifier directly across all 5 levels
    assert rules.classify_level("outage", 1.5, 10.0, 2.0, -85.0, 0) == "BLACKOUT"
    assert rules.classify_level("outage", 4.0, 10.0, 5.0, -60.0, 0) == "AVERAGE"
    assert rules.classify_level("outage", 5.5, 10.0, 6.0, -45.0, 0) == "INFO"
    assert rules.classify_level("surge", 35.0, 10.0, 50.0, 250.0, 0) == "FLOOD"
    assert rules.classify_level("surge", 22.0, 10.0, 35.0, 120.0, 0) == "HIGH"
    assert rules.classify_level("surge", 22.0, 10.0, 25.0, 120.0, 0) == "AVERAGE"
    assert rules.classify_level("surge", 14.0, 10.0, 14.0, 40.0, 0) == "INFO"

    c = client()
    hub = c.get("/fortress/nightlight/change-hub").json()
    assert hub["kpis"]["resolved"] == 2
    assert hub["kpis"]["watched_regions"] == 1
    assert any(p["region_id"] == a and p["usual_nw"] > 0 and p["peak_nw"] > 0 for p in hub["scatter"])
    assert hub["ranking"][0]["region_id"] == a and hub["ranking"][0]["blackout"] == 1 and hub["ranking"][0]["flood"] == 1
    assert any(x["date"] == TODAY.isoformat() and x["faded"] == 2 for x in hub["activity"])
    assert {r["level"] for r in hub["resolved_alerts"]} == {"BLACKOUT", "FLOOD"}

    csv_res = c.get("/fortress/nightlight/change-hub/export?tab=resolved")
    assert csv_res.status_code == 200 and "text/csv" in csv_res.headers["content-type"]
    assert "Alpha plant" in csv_res.text and "BLACKOUT" in csv_res.text and "FLOOD" in csv_res.text

    radar = c.get("/fortress/nightlight/spike-radar").json()
    assert radar["status"] == "CLEAR" and radar["counts"]["resolved"] == 2

    # Scoped viewer without grants sees nothing in change-hub and gets 404 for ungranted region
    viewer = scoped_client("viewer_no_grants", {"fortress_sicd.nightlight.view"})
    vhub = viewer.get("/fortress/nightlight/change-hub").json()
    assert vhub["active_alerts"] == [] and vhub["resolved_alerts"] == [] and vhub["scatter"] == []
    assert viewer.get(f"/fortress/nightlight/spike-radar?region_id={a}").status_code == 404


def test_analyst_feedback_calibration_apply_and_accuracy_review(vol, mail):
    a, _b = seed_regions()
    regions.set_watched([a], True)
    for i in range(6, 2, -1):
        d = TODAY - timedelta(days=i)
        deliver(vol, d, 10.0)
        service.process_night(d)
    d_out = TODAY - timedelta(days=2)
    deliver(vol, d_out, 5.5)  # -45% outage
    service.process_night(d_out)
    d_surge = TODAY - timedelta(days=1)
    deliver(vol, d_surge, 35.0)  # +250% surge
    service.process_night(d_surge)

    c = client()
    hub = c.get("/fortress/nightlight/change-hub").json()
    evs = {e["rule"]: e for e in hub["active_alerts"]}
    assert set(evs) == {"outage", "surge"}

    # Reject outage as cloud_artifact, confirm surge
    r1 = c.post(f"/fortress/nightlight/events/{evs['outage']['event_id']}/feedback", json={"label": "rejected", "reason": "cloud_artifact", "note": "Thin cloud"})
    assert r1.status_code == 200 and r1.json()["feedback"]["label"] == "rejected"
    r2 = c.post(f"/fortress/nightlight/events/{evs['surge']['event_id']}/feedback", json={"label": "confirmed", "reason": "true_surge"})
    assert r2.status_code == 200 and r2.json()["feedback"]["label"] == "confirmed"
    assert c.post("/fortress/nightlight/events/nonexistent/feedback", json={"label": "confirmed"}).status_code == 404
    assert c.post(f"/fortress/nightlight/events/{evs['surge']['event_id']}/feedback", json={"label": "confirmed", "reason": "bogus"}).status_code == 422

    # Feedback appears inside change-hub rows
    hub2 = c.get("/fortress/nightlight/change-hub").json()
    by_rule = {e["rule"]: e for e in hub2["active_alerts"]}
    assert by_rule["outage"]["feedback"]["label"] == "rejected"
    assert by_rule["surge"]["feedback"]["label"] == "confirmed"

    # Calibration overview & accuracy review
    cal = c.get("/fortress/nightlight/calibration").json()
    assert cal["total_labeled"] == 2 and cal["confirmed"] == 1 and cal["rejected"] == 1
    assert cal["precision_percent"] == 50.0 and cal["false_alarm_rate_percent"] == 50.0
    assert cal["rejection_reasons"] == [{"reason": "cloud_artifact", "count": 1}]

    # Apply calibrated thresholds and verify settings + audit history
    applied = c.post("/fortress/nightlight/calibration/apply", json={"drop_percent": 55.0, "surge_percent": 120.0, "min_observed_percent": 60.0, "notes": "2-month review"})
    assert applied.status_code == 200
    aj = applied.json()
    assert aj["settings"]["drop_percent"] == 55.0 and aj["settings"]["surge_percent"] == 120.0
    assert len(aj["history"]) == 1 and aj["history"][0]["notes"] == "2-month review"
    assert c.post("/fortress/nightlight/calibration/apply", json={"drop_percent": 999.0, "surge_percent": 100.0, "min_observed_percent": 50.0}).status_code == 422

    # Undo feedback
    cleared = c.post(f"/fortress/nightlight/events/{evs['outage']['event_id']}/feedback", json={"label": ""})
    assert cleared.status_code == 200 and cleared.json()["feedback"] is None

    # Policy check: feedback, calibration apply & retention require manage permission
    pol = nl_policy.route_policies()
    assert pol[("POST", "/fortress/nightlight/events/{event_id}/feedback")].permission == "fortress_sicd.nightlight.manage"
    assert pol[("POST", "/fortress/nightlight/calibration/apply")].permission == "fortress_sicd.nightlight.manage"
    assert pol[("GET", "/fortress/nightlight/calibration")].permission == "fortress_sicd.nightlight.view"
    assert pol[("GET", "/fortress/nightlight/retention")].permission == "fortress_sicd.nightlight.manage"
    assert pol[("POST", "/fortress/nightlight/retention/decision")].permission == "fortress_sicd.nightlight.manage"
    assert pol[("POST", "/fortress/nightlight/retention/decision-all")].permission == "fortress_sicd.nightlight.manage"


def test_retention_proxy_routes_and_decisions(monkeypatch):
    import httpx
    from fortress.modules.imagery.feeds.infrastructure import control_client as cc

    monkeypatch.setenv("GEOINT_INGEST_CONTROL_URL", "http://ingest.test")
    monkeypatch.setenv("GEOINT_INGEST_CONTROL_TOKEN", "secret")
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, str(req.url), req.content.decode()))
        return httpx.Response(200, json={"configured": True, "retention_days": 90, "metrics": {"pending": 1, "total_bytes": 1000, "raw_bytes": 800, "processed_bytes": 200, "kept": 0, "freed_bytes": 0, "dates_total": 1}, "dates": []})

    real = cc.call
    monkeypatch.setattr(cc, "call", lambda m, p, **kw: real(m, p, transport=httpx.MockTransport(handler), **kw))
    c = client()
    assert c.get("/fortress/nightlight/retention").json()["retention_days"] == 90
    assert c.post("/fortress/nightlight/retention/decision", json={"date": "2026-01-01", "action": "keep"}).status_code == 200
    assert c.post("/fortress/nightlight/retention/decision-all", json={"action": "delete"}).status_code == 200
    assert len(seen) == 3 and "/nightlight/retention" in seen[0][1]
    assert c.post("/fortress/nightlight/retention/decision", json={"date": "bad", "action": "keep"}).status_code == 422


def test_point_circle_regions_daily_exports_and_display_fallback(vol, tmp_path, monkeypatch):
    import csv
    import io
    import openpyxl

    monkeypatch.setenv("GEOINT_NIGHTLIGHT_CACHE", str(tmp_path / "nl-cache"))
    deliver(vol, TODAY - timedelta(days=1), 12.0)
    deliver(vol, TODAY, 22.0)
    c = client()

    # Point (~0.5 km circular geometry) and Circle (12 km radius) region creation over lit raster cell
    pt_resp = c.post("/fortress/nightlight/regions/box", json={"name": "Substation Alpha", "latitude": SHAPE_LAT, "longitude": SHAPE_LON, "half_width_km": 0.25, "shape": "point"})
    assert pt_resp.status_code == 201
    pt_reg = pt_resp.json()["region"]
    assert len(pt_reg["geometry"]["coordinates"][0]) == 37

    cir_resp = c.post("/fortress/nightlight/regions/box", json={"name": "Port Circle", "latitude": SHAPE_LAT, "longitude": SHAPE_LON, "half_width_km": 12.0, "shape": "circle"})
    assert cir_resp.status_code == 201
    cir_reg = cir_resp.json()["region"]
    assert len(cir_reg["geometry"]["coordinates"][0]) == 37

    # Ad-hoc GeoJSON Point timeline & stats (converted server-side to ~0.25 km circular polygon)
    point_gj = {"type": "Point", "coordinates": [SHAPE_LON, SHAPE_LAT]}
    tl = c.post("/fortress/nightlight/aoi/timeline", json={"geometry": point_gj, "radius_km": 0.25})
    assert tl.status_code == 200 and len(tl.json()["points"]) == 2
    st = c.post("/fortress/nightlight/aoi/stats", json={"date": TODAY.isoformat(), "geometry": point_gj})
    assert st.status_code == 200 and st.json()["stat"]["mean"] is not None

    # Reprocess so all stored regions have daily statistics
    assert c.post("/fortress/nightlight/reprocess", json={"dates": [(TODAY - timedelta(days=1)).isoformat(), TODAY.isoformat()], "quiet": True}).status_code == 200

    # Per-region daily CSV & Excel export
    rcsv = c.get(f"/fortress/nightlight/regions/{pt_reg['region_id']}/series/export?format=csv")
    assert rcsv.status_code == 200 and "text/csv" in rcsv.headers["content-type"]
    rows = list(csv.reader(io.StringIO(rcsv.text)))
    assert rows[0][0] == "region_id" and len(rows) == 3

    rxlsx = c.get(f"/fortress/nightlight/regions/{pt_reg['region_id']}/series/export?format=xlsx")
    assert rxlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(rxlsx.content))
    assert "Daily Values" in wb.sheetnames and wb["Daily Values"].max_row == 3

    # All-regions daily export & AOI timeline export
    all_xlsx = c.get("/fortress/nightlight/regions/daily-export?format=xlsx")
    assert all_xlsx.status_code == 200
    wb_all = openpyxl.load_workbook(io.BytesIO(all_xlsx.content))
    assert set(["Daily Values", "Summary"]).issubset(wb_all.sheetnames)

    aoi_csv = c.post("/fortress/nightlight/aoi/timeline/export", json={"geometry": point_gj, "format": "csv", "name": "Probe Point"})
    assert aoi_csv.status_code == 200 and "Probe Point" in aoi_csv.text

    # Display PNG fallback: even if pre-rendered display_png is missing on NAS, /image/{day}?kind=display synthesizes cached Mercator PNG instead of 404
    png_path = vol / "pngs_bright" / f"{TODAY.isoformat()}.png"
    assert png_path.is_file()
    png_path.unlink()
    dates_rows = {d["date"]: d for d in c.get("/fortress/nightlight/dates").json()["dates"]}
    assert dates_rows[TODAY.isoformat()]["has_display"] is True
    img = c.get(f"/fortress/nightlight/image/{TODAY.isoformat()}?kind=display")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and len(img.content) > 100
