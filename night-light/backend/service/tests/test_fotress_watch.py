"""Watching (Fotress night-light monitoring in the ui project): the extra tables, measuring a place, judging a night against its own normal, idempotence, history vs alerts,
reviewer feedback and the accuracy / threshold recommendation, and the HTTP routes. Synthetic rasters, a temporary database, no network."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest
import rasterio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from jpss_live.fotress_store import bridge, db, repository, watch_engine as engine, watch_rules as rules, watch_store as store
from jpss_live.fotress_store.watch_api import make_router

TODAY = date(2026, 11, 20)


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("JPSS_NIGHTLIGHT_DB", str(tmp_path / "nl.duckdb"))
    monkeypatch.delenv("JPSS_NIGHTLIGHT_ROOT", raising=False)
    db.close_connection()
    bridge._LAST_INDEX.clear()
    yield
    db.close_connection()


def night(outputs, day: date, value: float, seen: float = 1.0, sat: str = "noaa21") -> None:
    """A 20 x 20 raster (0.05 degree cells, lon 77-78, lat 13-14) in the ui's own layout; `seen` = share of cells that carry light, the rest are NaN (cloud)."""
    f = outputs / "nightly" / f"{day:%Y}" / f"{day:%m}" / f"vnl_{sat}_{day:%Y%m%d}_radiance.tif"
    f.parent.mkdir(parents=True, exist_ok=True)
    a = np.full((20, 20), np.nan, dtype="float32")
    a.flat[: int(400 * seen)] = value
    with rasterio.open(f, "w", driver="GTiff", height=20, width=20, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(77.0, 14.0, 0.05, 0.05), nodata=float("nan")) as dst:
        dst.write(a, 1)


def place(watched=True):
    g, lat, lon = store.shape_geometry("bbox", 13.5, 77.5, 20)
    return store.add_place("Test city", "bbox", g, lat, lon, watched)


def history(outputs, values, last=TODAY):
    for i, v in enumerate(values):
        night(outputs, last - timedelta(days=len(values) - 1 - i), v)


# ------------------------------------------------------------------------------------------------------ schema
def test_the_fotress_tables_exist_and_the_old_ones_are_untouched():
    db.init()
    names = {r[0] for r in db.nl_read(lambda c: c.execute("SELECT table_name FROM information_schema.tables").fetchall())}
    assert {"nightlight_nights", "nightlight_place_stats", "monitoring_nightlight_settings", "monitoring_nightlight_regions", "monitoring_nightlight_runs",
            "monitoring_nightlight_events", "monitoring_nightlight_feedback"} <= names
    db.close_connection(); db._READY.clear(); db.init()                              # creating them twice changes nothing


# ------------------------------------------------------------------------------------------------------ rules
def test_settings_are_validated_and_nothing_is_half_saved():
    assert store.get_settings() == rules.DEFAULTS
    assert store.set_settings({"drop_percent": 30})["drop_percent"] == 30.0
    for bad in ({"drop_percent": 150}, {"nope": 1}, {"enabled": "yes"}, {"baseline_days": "x"}):
        with pytest.raises(rules.BadSetting):
            store.set_settings({"surge_percent": 200, **bad})
    assert store.get_settings()["surge_percent"] == 100.0


def test_judge_needs_history_and_a_trusted_night():
    s = dict(rules.DEFAULTS)
    row = lambda m, o=100.0: {"mean": m, "observed_percent": o, "max": m * 2}
    earlier = [row(10.0)] * 5
    assert rules.judge(row(5.0), earlier[:2], s) is None                              # fewer than min_baseline_nights: no normal yet
    assert rules.judge(row(5.0, o=30.0), earlier, s) is None                          # too little of the place was seen: not trusted
    j = rules.judge(row(5.0), earlier, s)
    assert j["baseline"] == 10.0 and j["change_percent"] == -50.0
    assert [v.rule for v in rules.evaluate(j, s)] == ["outage"]
    assert [v.rule for v in rules.evaluate(rules.judge(row(25.0), earlier, s), s)] == ["surge"]
    assert rules.evaluate(rules.judge(row(9.0), earlier, s), s) == []                 # -10% is normal
    assert rules.evaluate(rules.judge(row(0.4), [row(0.9)] * 5, s), s) == []         # a normal under min_baseline_radiance is too dim for a percentage


def test_threat_levels():
    assert rules.classify_level("outage", 1, 10, 2, -90) == "BLACKOUT"
    assert rules.classify_level("outage", 5, 10, 6, -50) == "INFO" and rules.classify_level("outage", 4, 10, 6, -60) == "AVERAGE"
    assert rules.classify_level("surge", 35, 10, 40, 250) == "FLOOD"
    assert rules.classify_level("surge", 12, 10, 40, 20, prior_count=2) == "HIGH"


# ------------------------------------------------------------------------------------------------------ measuring
def test_a_place_is_measured_and_cloud_is_a_gap_not_darkness(tmp_path):
    night(tmp_path, TODAY, 12.0, seen=0.5)
    s = engine.zonal_stat(next(tmp_path.glob("nightly/**/*.tif")), place()["geometry"])
    assert s["observed_cells"] > 0 and s["total_cells"] >= s["observed_cells"]
    assert s["mean"] == pytest.approx(12.0) and s["average"] == s["observed_cells"] and s["low"] == 0 and s["high"] == 0
    assert 0.4 < s["observed_cells"] / s["total_cells"] < 0.6                            # about half the cells carry light; the rest are unknown, not dark
    far = store.shape_geometry("circle", 40.0, 10.0, 5)[0]
    assert engine.zonal_stat(next(tmp_path.glob("nightly/**/*.tif")), far) is None       # outside the raster


# ------------------------------------------------------------------------------------------------------ running
def test_an_outage_is_found_once_and_a_repeat_changes_nothing(tmp_path):
    history(tmp_path, [10, 10.5, 9.8, 10.2, 10.1, 3.0])
    p = place()
    r = engine.run_night(TODAY, tmp_path, today=TODAY)
    assert r["status"] == "completed" and r["places_checked"] == 1 and r["alerts_raised"] == 1
    ev = r["events"][0]
    assert ev["rule"] == "outage" and ev["place_id"] == p["id"] and ev["change_percent"] < -60 and ev["level"] in ("AVERAGE", "BLACKOUT")
    again = engine.run_night(TODAY, tmp_path, today=TODAY)
    assert again["status"] == "skipped" and "already judged" in again["reason"]
    forced = engine.run_night(TODAY, tmp_path, force=True, today=TODAY)
    assert forced["new_events"] == 0 and len(store.list_events()) == 1                # one event per place, night and rule


def test_normal_nights_and_unwatched_places_raise_nothing(tmp_path):
    history(tmp_path, [10, 10.5, 9.8, 10.2, 10.1, 9.9])
    place(watched=False)
    assert engine.run_night(TODAY, tmp_path, today=TODAY)["places_checked"] == 0
    store.update_place(1, watched=True)
    r = engine.run_night(TODAY, tmp_path, force=True, today=TODAY)
    assert r["places_checked"] == 1 and r["new_events"] == 0


def test_a_cloudy_night_is_never_an_alert(tmp_path):
    history(tmp_path, [10, 10.5, 9.8, 10.2, 10.1])
    night(tmp_path, TODAY, 3.0, seen=0.2)                                             # 80% cloud: the number is not trusted
    place()
    assert engine.run_night(TODAY, tmp_path, today=TODAY)["new_events"] == 0


def test_the_first_days_raise_no_alert_storm(tmp_path):
    history(tmp_path, [10, 3.0])                                                      # only one earlier night: no normal yet
    place()
    assert engine.run_night(TODAY, tmp_path, today=TODAY)["new_events"] == 0


def test_a_back_filled_old_night_is_stored_quietly(tmp_path):
    history(tmp_path, [10, 10.5, 9.8, 10.2, 10.1, 3.0])
    place()
    r = engine.run_night(TODAY, tmp_path, today=TODAY + timedelta(days=30))           # judged a month later: history
    assert r["quiet"] is True and r["new_events"] == 1 and r["alerts_raised"] == 0
    assert store.recent_runs(1)[0]["quiet"] is True


def test_the_master_switch_and_missing_nights(tmp_path):
    history(tmp_path, [10, 10, 10, 10, 3.0])
    place()
    assert engine.run_night(TODAY - timedelta(days=30), tmp_path, today=TODAY)["status"] == "skipped"
    store.set_settings({"enabled": False})
    assert "switched off" in engine.run_night(TODAY, tmp_path, today=TODAY)["reason"]


def test_a_streak_raises_the_threat_level(tmp_path):
    history(tmp_path, [10, 10.2, 9.9, 10.1, 10.0, 6.0, 5.8, 5.9])
    place()
    store.set_settings({"drop_percent": 30})
    levels = [engine.run_night(TODAY - timedelta(days=2 - i), tmp_path, today=TODAY)["events"][0]["level"] for i in range(3)]
    assert levels[0] == "INFO" and levels[1] == "AVERAGE"                              # the second night in a row is escalated


# ------------------------------------------------------------------------------------------------------ feedback and accuracy
def test_feedback_and_a_threshold_recommendation(tmp_path):
    history(tmp_path, [10, 10.5, 9.8, 10.2, 10.1, 3.0])
    place()
    engine.run_night(TODAY, tmp_path, today=TODAY)
    eid = store.list_events()[0]["event_id"]
    assert store.label_event(eid, "confirmed", by="analyst")["label"] == "confirmed"
    assert store.label_event(eid, "rejected", reason="moonlight")["label"] == "rejected"   # a later label replaces the first
    with pytest.raises(ValueError):
        store.label_event(eid, "maybe")
    assert store.label_event("nope", "confirmed") is None
    a = engine.accuracy()
    assert a["total_labelled"] == 1 and a["rejected"] == 1 and a["rejection_reasons"] == [{"reason": "moonlight", "count": 1}] and a["calibration"]["ready"] is False


def test_calibration_gets_stricter_when_the_false_alarms_are_the_weak_ones():
    ev = lambda rule, chg, lab, obs=90.0: {"rule": rule, "change_percent": chg, "label": lab, "observed_percent": obs, "level": "INFO"}
    rows = [ev("outage", -45, "rejected"), ev("outage", -48, "rejected"), ev("outage", -52, "rejected"), ev("outage", -70, "confirmed"), ev("outage", -80, "confirmed"), ev("outage", -90, "confirmed")]
    a = rules.accuracy_review(rows, rows, dict(rules.DEFAULTS))
    cal = a["calibration"]
    assert cal["ready"] and cal["changed"] and cal["recommended"]["drop_percent"] > 52
    assert cal["after"]["fp"] == 0 and cal["after"]["tp"] == 3 and cal["before"]["fp"] == 3


# ------------------------------------------------------------------------------------------------------ places
def test_place_shapes_and_validation():
    for kind in ("circle", "bbox"):
        g, lat, lon = store.shape_geometry(kind, 13.5, 77.5, 10)
        assert g["type"] == "Polygon" and (lat, lon) == (13.5, 77.5)
    assert store.shape_geometry("point", 1, 2)[0]["type"] == "Point"
    with pytest.raises(ValueError):
        store.shape_geometry("circle", 95, 0, 5)
    with pytest.raises(ValueError):
        store.shape_geometry("polygon")
    with pytest.raises(ValueError):
        store.add_place(" ", "point", {}, 0, 0)


def test_deleting_a_place_keeps_its_events_and_labels(tmp_path):
    history(tmp_path, [10, 10.5, 9.8, 10.2, 10.1, 3.0])
    p = place()
    engine.run_night(TODAY, tmp_path, today=TODAY)
    store.label_event(store.list_events()[0]["event_id"], "confirmed")
    assert store.delete_place(p["id"]) is True
    assert store.stats_of(p["id"], date(2000, 1, 1), date(2100, 1, 1)) == []
    assert store.list_events()[0]["place"] == "(deleted place)" and len(store.labelled_events()) == 1


# ------------------------------------------------------------------------------------------------------ HTTP
def test_the_http_routes(tmp_path):
    history(tmp_path, [10, 10.5, 9.8, 10.2, 10.1, 3.0])
    app = FastAPI()
    app.include_router(make_router(tmp_path))
    c = TestClient(app)
    assert c.get("/api/v1/watch/status").json()["places"] == 0
    r = c.post("/api/v1/watch/places", json={"name": "Bengaluru", "kind": "bbox", "lat": 13.5, "lon": 77.5, "radius_km": 20, "watched": True})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert c.post("/api/v1/watch/places", json={"name": "x", "kind": "circle", "lat": 99, "lon": 0}).status_code == 400
    assert c.put("/api/v1/watch/places/999", json={"watched": True}).status_code == 404
    assert c.put("/api/v1/watch/settings", json={"drop_percent": 500}).status_code == 400
    assert c.put("/api/v1/watch/settings", json={"drop_percent": 35}).json()["settings"]["drop_percent"] == 35
    assert c.get(f"/api/v1/watch/places/{pid}/series").json()["series"][-1]["mean"] == pytest.approx(3.0)
    run = c.post("/api/v1/watch/run", json={"date": TODAY.isoformat()}).json()
    assert run["status"] == "completed" and run["new_events"] == 1
    assert c.post("/api/v1/watch/run", json={"date": "nonsense"}).status_code == 400
    ev = c.get("/api/v1/watch/events").json()["events"]
    assert len(ev) == 1 and ev[0]["place"] == "Bengaluru"
    fb = c.post(f"/api/v1/watch/events/{ev[0]['event_id']}/feedback", json={"label": "confirmed"})
    assert fb.status_code == 200 and fb.json()["label"] == "confirmed"
    assert c.post("/api/v1/watch/events/zzz/feedback", json={"label": "confirmed"}).status_code == 404
    assert c.get("/api/v1/watch/accuracy").json()["confirmed"] == 1
    assert c.delete(f"/api/v1/watch/places/{pid}").json() == {"deleted": True}
