"""Aircraft counting: rules, store, service (scan hook, manual run, alerts, e-mail), routes and the scan-step guard. Real temporary operations database; the model is a fake detector."""
from __future__ import annotations

import time
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from shapely.geometry import Polygon, shape

from geoint.modules.medium_resolution.store import schema
from geoint.sdk import host, scope
from geoint.sdk.core import flight_detection as engine
from fortress import services
from fortress.modules.medium_resolution.daily_scan.application import pipeline
from fortress.modules.medium_resolution.api import flight_policy, flight_routes as routes
from fortress.modules.medium_resolution.flight_detection.place_monitoring import service
from fortress.modules.medium_resolution.flight_detection.rules import thresholds as rules
from fortress.modules.medium_resolution.flight_detection.results import store

TODAY = date.today()


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    return db


def seed_place(lid, name, lat=30.0, lon=78.0):
    host.ops_write(lambda c: services.upsert_scan_location(c, lid, name, lat, lon, 3000.0, "core"))


class FakeDetector:
    """Stands in for the inference service: returns the boxes it was given, with the visibility it was given."""
    calls = 0
    plan: dict = {}

    def __init__(self, min_confidence=0.0, **kw):
        self.name, self.version = "yolo-air", "v1"
        self.min_confidence = min_confidence

    def detect(self, picture):
        FakeDetector.calls += 1
        p = FakeDetector.plan
        if p.get("raise"):
            raise p["raise"]
        f = engine.Found([engine.Detection(picture.picture_id, lon, lat, conf, "aircraft", (1, 2, 3, 4), [[lon, lat]] * 5, cloud) for lon, lat, conf, cloud in p.get("dets", [])])
        f.visible_percent, f.width, f.height = p.get("visible", 95.0), 640, 480
        return f


@pytest.fixture()
def fake(monkeypatch):
    FakeDetector.calls, FakeDetector.plan = 0, {"dets": [(78.001, 30.001, 0.9, False), (78.002, 30.002, 0.6, True), (78.003, 30.003, 0.2, False)]}
    monkeypatch.setattr(service.engine, "InferenceDetector", FakeDetector)
    return FakeDetector


@pytest.fixture()
def mail(monkeypatch):
    log = {"alerts": [], "mails": [], "delivery": []}
    seen: set[str] = set()

    def create(**kw):
        created = kw["key"] not in seen
        seen.add(kw["key"])
        if created:
            log["alerts"].append(kw)
        return len(seen), created
    monkeypatch.setattr(service.alerts, "create_notice_alert_record", create)
    monkeypatch.setattr(service.alerts, "send_notice_email", lambda s, b, h=None: (log["mails"].append((s, b, h)) or (True, "")))
    monkeypatch.setattr(service.alerts, "update_fortress_alert_delivery", lambda key, **kw: log["delivery"].append((key, kw)))
    return log


# ------------------------------------------------------------------------------------------------ rules
def test_settings_are_validated_and_stored_values_are_read_back_typed():
    assert rules.clean_settings({"min_confidence": "0.5", "alert_increase": 3, "enabled": False}) == {"min_confidence": 0.5, "alert_increase": 3, "enabled": False}
    for bad in ({"nope": 1}, {"min_confidence": 2}, {"alert_increase": -1}, {"enabled": "yes"}, {"min_visible_percent": "abc"}):
        with pytest.raises(rules.BadSetting):
            rules.clean_settings(bad)
    assert rules.parse_stored({"min_confidence": "0.7", "enabled": "false", "alert_increase": "2", "junk": "x"}) == {**rules.DEFAULTS, "min_confidence": 0.7, "enabled": False, "alert_increase": 2}
    assert rules.parse_stored({"min_confidence": "garbage"})["min_confidence"] == rules.DEFAULTS["min_confidence"]


def test_the_first_count_is_a_baseline_and_only_a_rise_or_the_alert_level_speaks():
    s = dict(rules.DEFAULTS)
    assert rules.evaluate(5, None, None, s) == []                                             # nothing to compare: no alert storm on the first day
    assert rules.evaluate(5, 5, "2026-11-20", s) == [] and rules.evaluate(4, 5, "2026-11-20", s) == []
    [v] = rules.evaluate(7, 5, "2026-11-20", s)
    assert v.rule == "increase" and "up by 2" in v.text and "2026-11-20" in v.text
    assert [x.rule for x in rules.evaluate(9, 5, "d", {**s, "alert_min_count": 8})] == ["increase", "min_count"]
    assert rules.evaluate(9, 5, "d", {**s, "alert_increase": 0}) == []
    assert rules.title_of("Dingxin", 7, [], 5) == "Aircraft · Dingxin · 7 aircraft, +2" and rules.title_of("X", 3, [], None) == "Aircraft · X · 3 aircraft"


# ------------------------------------------------------------------------------------------------ store
def test_settings_places_and_runs_roundtrip_with_review_and_previous_clear_observation(ops):
    assert store.get_settings() == rules.DEFAULTS
    assert store.set_settings({"min_confidence": 0.55})["min_confidence"] == 0.55 and store.get_settings()["min_confidence"] == 0.55
    seed_place(1, "Alpha"); seed_place(2, "Beta")
    assert not store.place_enabled(1)
    store.set_places([1], True, "user:a")
    assert store.place_enabled(1) and not store.place_enabled(2)
    d1 = TODAY - timedelta(days=2)
    rid, created = store.begin_run(1, d1, "img1", "/p1.png", "scan", None, None)
    assert created
    assert store.begin_run(1, d1, "img1", "/p1.png", "scan", None, None) == (rid, False)                 # the same picture date is not counted twice
    store.finish_run(rid, "completed", model="m", model_version="v", min_confidence=0.5, visible_percent=90.0, size=(640, 480), gaps=[],
                     detections=[{"label": "aircraft", "confidence": 0.9, "lon": 78.0, "lat": 30.0, "box": [1, 2, 3, 4], "polygon": [[78, 30]] * 5, "in_cloud": False},
                                 {"label": "aircraft", "confidence": 0.7, "lon": 78.1, "lat": 30.1, "box": [5, 6, 7, 8], "polygon": None, "in_cloud": True}])
    run = store.get_run(rid)
    assert run["status"] == "completed" and run["count"] == 2 and run["visible_percent"] == 90.0 and run["picture_width"] == 640
    dets = store.detections_of(rid)
    assert [d["confidence"] for d in dets] == [0.9, 0.7] and dets[0]["box"] == [1, 2, 3, 4] and dets[1]["polygon"] is None
    assert store.review(dets[1]["detection_id"], "rejected", "user:a") and store.get_run(rid)["count"] == 1        # a rejected box leaves the count
    assert store.detections_of(rid)[1]["review"] == "rejected" and store.detections_of(rid)[1]["reviewed_by"] == "user:a"
    assert store.review(dets[1]["detection_id"], "", "user:a") and store.get_run(rid)["count"] == 2 and not store.review("nope", "confirmed", None)
    assert store.detection_location(dets[0]["detection_id"]) == 1 and store.detection_location("nope") is None
    # a cloudy observation is not used as the "previous clear" one
    cloudy, _ = store.begin_run(1, d1 + timedelta(days=1), "img2", "/p2.png", "scan", None, None)
    store.finish_run(cloudy, "completed", visible_percent=10.0, size=(1, 1))
    prev = store.previous_clear(1, TODAY, 50.0)
    assert prev["flight_run_id"] == rid and prev["count"] == 2 and store.previous_clear(1, d1, 50.0) is None
    # re-count (force) replaces the earlier run and its detections
    again, created = store.begin_run(1, d1, "img1", "/p1.png", "manual", None, "user:a", force=True)
    assert created and again != rid and store.get_run(rid) is None and store.detections_of(rid) == []
    ov = {p["location_id"]: p for p in store.places_overview(None)}
    assert ov[1]["enabled"] and not ov[2]["enabled"] and ov[1]["latest"]["picture_date"] == str(d1 + timedelta(days=1))
    assert [p["location_id"] for p in store.places_overview(frozenset({2}))] == [2] and store.places_overview(frozenset()) == []


# ------------------------------------------------------------------------------------------------ service
def _scan_item(lid=1, item_id="it1"):
    return {"item_id": item_id, "location_id": lid, "run_id": "r1"}


def test_a_scan_counts_a_switched_on_place_once_stores_the_boxes_and_clips_to_a_polygon_place(ops, fake, mail):
    seed_place(1, "Alpha")
    loc = {"location_name": "Alpha"}
    assert service.count_for_scan_item(_scan_item(), loc, "img", TODAY.isoformat(), "/p.png", None, True) is None          # not switched on: nothing happens, the detector is not touched
    assert fake.calls == 0
    store.set_places([1], True, "u")
    poly = Polygon([(77.9985, 29.9985), (77.9985, 30.0015), (78.0015, 30.0015), (78.0015, 29.9985)])                        # contains the 0.9 box only: the 0.6 box is outside it, the 0.2 box is under the 0.40 floor
    run = service.count_for_scan_item(_scan_item(), loc, "img", TODAY.isoformat(), "/p.png", poly, True)
    assert run["status"] == "completed" and run["count"] == 1 and run["visible_percent"] == 95.0 and run["model"] == "yolo-air" and fake.calls == 1
    assert [round(d["confidence"], 2) for d in store.detections_of(run["flight_run_id"])] == [0.9]                          
    again = service.count_for_scan_item(_scan_item(), loc, "img", TODAY.isoformat(), "/p.png", poly, True)
    assert again["flight_run_id"] == run["flight_run_id"] and fake.calls == 1                                               # a retried scan item does not count twice


def test_polygon_clipping_keeps_a_box_without_a_position_and_drops_one_outside():
    inside = engine.Detection("p", 1.0, 1.0, 0.9)
    outside = engine.Detection("p", 5.0, 5.0, 0.9)
    nopos = engine.Detection("p", None, None, 0.9)
    poly = Polygon([(0, 0), (0, 2), (2, 2), (2, 0)])
    assert service._inside([inside, outside, nopos], poly) == [inside, nopos] and service._inside([inside, outside], None) == [inside, outside]


def test_no_model_failed_picture_and_no_picture_size_are_recorded_never_counted_as_zero(ops, fake, mail):
    seed_place(1, "Alpha"); store.set_places([1], True, "u")
    fake.plan = {"raise": engine.DetectorNotConfigured("No aircraft model found")}
    r = service.count_for_scan_item(_scan_item(), {"location_name": "A"}, "i", TODAY.isoformat(), "/p.png", None, True)
    assert r["status"] == "no_model" and "No aircraft model" in r["error"] and r["count"] == 0 and not mail["alerts"]
    fake.plan = {"raise": RuntimeError("the detection service cannot be reached (ConnectError)")}
    r2 = service.count_for_scan_item(_scan_item(), {"location_name": "A"}, "i", (TODAY - timedelta(days=1)).isoformat(), "/p.png", None, True)
    assert r2["status"] == "failed" and "cannot be reached" in r2["error"] and mail["alerts"] == []


def test_an_increase_over_the_previous_clear_count_raises_one_alert_and_one_email_and_never_twice(ops, fake, mail):
    seed_place(1, "Dingxin Air Base"); store.set_places([1], True, "u")
    fake.plan = {"dets": [(78.0, 30.0, 0.9, False)] * 2}
    d0 = TODAY - timedelta(days=1)
    first = service.count_for_scan_item(_scan_item(), {"location_name": "Dingxin Air Base"}, "i0", d0.isoformat(), "/p0.png", None, True)
    assert first["status"] == "completed" and first["count"] == 2 and first.get("alert") is None and mail["alerts"] == []        # first count: baseline only
    fake.plan = {"dets": [(78.0, 30.0, 0.9, False)] * 5}
    run = service.count_for_scan_item(_scan_item(item_id="it2"), {"location_name": "Dingxin Air Base"}, "i1", TODAY.isoformat(), "/p1.png", None, True)
    assert run["alert"]["created"] and run["alert"]["rules"] == ["increase"] and run["alert"]["emailed"]
    [a] = mail["alerts"]
    assert a["source"] == "aircraft" and a["title"] == "Aircraft · Dingxin Air Base · 5 aircraft, +3" and a["count"] == 5 and a["location_id"] == 1 and a["before_date"] == d0.isoformat()
    assert a["deep_link"] == f"/#/aircraft?place=1&run={run['flight_run_id']}" and a["key"] == f"aircraft:{run['flight_run_id']}"
    assert len(mail["mails"]) == 1 and "up by 3" in mail["mails"][0][1] and "78.00000" in mail["mails"][0][1] and mail["delivery"][0][1]["email_sent"] is True
    assert service._alert(store.get_run(run["flight_run_id"]), "Dingxin Air Base", "scan", True, store.get_settings())["created"] is False and len(mail["mails"]) == 1


def test_no_alert_for_a_manual_count_an_old_picture_a_switched_off_alert_or_no_email_flag(ops, fake, mail):
    seed_place(1, "A"); store.set_places([1], True, "u")
    s = store.get_settings()
    fake.plan = {"dets": [(78.0, 30.0, 0.9, False)] * 1}
    base = service.count_for_scan_item(_scan_item(), {"location_name": "A"}, "i0", (TODAY - timedelta(days=9)).isoformat(), "/p0.png", None, True)
    assert base["status"] == "completed"
    fake.plan = {"dets": [(78.0, 30.0, 0.9, False)] * 6}
    rid, _ = store.begin_run(1, TODAY - timedelta(days=1), "i1", "/p1.png", "manual", None, "u")
    run = service._execute(rid, 1, "A", TODAY - timedelta(days=1), "/p1.png", None, "manual", True)
    assert run.get("alert") is None
    rid2, _ = store.begin_run(1, TODAY - timedelta(days=6), "i2", "/p2.png", "scan", None, None)
    old = service._execute(rid2, 1, "A", TODAY - timedelta(days=6), "/p2.png", None, "scan", True)
    assert old["alert"] is None                                                                                         # 6 days old > the 3-day window: history, not news
    store.set_settings({"alert_enabled": False})
    rid3, _ = store.begin_run(1, TODAY, "i3", "/p3.png", "scan", None, None)
    assert service._execute(rid3, 1, "A", TODAY, "/p3.png", None, "scan", True)["alert"] is None and mail["alerts"] == []
    store.set_settings({"alert_enabled": True})
    fake.plan = {"dets": [(78.0, 30.0, 0.9, False)] * 9}                                                               # 9 vs the 6 of the previous clear count
    rid4, _ = store.begin_run(1, TODAY - timedelta(days=2), "i4", "/p4.png", "scan", None, None)
    quiet = service._execute(rid4, 1, "A", TODAY - timedelta(days=2), "/p4.png", None, "scan", False)
    assert quiet["alert"]["created"] and quiet["alert"]["emailed"] is False and mail["mails"] == []                     # in-app alert only when the run has e-mail off


def test_a_failing_email_is_recorded_on_the_alert_and_does_not_lose_the_count(ops, fake, mail, monkeypatch):
    seed_place(1, "A"); store.set_places([1], True, "u")
    fake.plan = {"dets": [(78.0, 30.0, 0.9, False)] * 1}
    service.count_for_scan_item(_scan_item(), {"location_name": "A"}, "i0", (TODAY - timedelta(days=1)).isoformat(), "/p0.png", None, True)
    monkeypatch.setattr(service.alerts, "send_notice_email", lambda *a, **k: (False, "SMTP host or from/to email address not configured"))
    fake.plan = {"dets": [(78.0, 30.0, 0.9, False)] * 4}
    run = service.count_for_scan_item(_scan_item(item_id="it2"), {"location_name": "A"}, "i1", TODAY.isoformat(), "/p1.png", None, True)
    assert run["count"] == 4 and run["alert"]["emailed"] is False and "SMTP" in run["alert"]["email_error"] and mail["delivery"][-1][1]["email_sent"] is False


def test_a_manual_count_runs_in_the_background_finds_the_picture_and_is_refused_twice(ops, fake, mail, monkeypatch):
    seed_place(1, "Alpha")
    loc = {"location_id": 1, "location_name": "Alpha", "aoi_id": "aoi1"}
    entry = {"imagery_run_id": "img9", "acquisition_date": TODAY.isoformat()}
    monkeypatch.setattr(pipeline, "_location_context", lambda conn, lid: loc if lid == 1 else None)
    monkeypatch.setattr(pipeline, "_latest_after", lambda conn, lid, aoi, d: entry)
    monkeypatch.setattr(pipeline, "_find_requested_imagery", lambda conn, lid, aoi, d, exact: entry if d == TODAY.isoformat() else None)
    monkeypatch.setattr(pipeline, "_imagery_image_path", lambda e: __import__("pathlib").Path("/p.png"))
    monkeypatch.setattr(pipeline, "aoi_polygon", lambda l: None)
    run = service.start_manual(1, None, "user:admin")
    assert run["status"] in ("running", "completed") and run["source"] == "manual" and run["requested_by"] == "user:admin"
    for _ in range(100):
        got = store.get_run(run["flight_run_id"])
        if got["status"] != "running":
            break
        time.sleep(0.05)
    assert got["status"] == "completed" and got["count"] == 2
    again = service.start_manual(1, None, "user:admin")
    assert again["flight_run_id"] == run["flight_run_id"] and fake.calls == 1                                         # the same picture is not counted again...
    forced = service.start_manual(1, None, "user:admin", force=True)
    assert forced["flight_run_id"] != run["flight_run_id"]                                                            # ...unless an administrator asks for a re-count
    for _ in range(100):
        if store.get_run(forced["flight_run_id"])["status"] != "running":
            break
        time.sleep(0.05)
    with pytest.raises(service.NoPicture):
        service.start_manual(1, "2020-01-01", "u")
    with pytest.raises(service.NoPicture):
        service.start_manual(99, None, "u")
    assert alerts_none(mail)


def alerts_none(mail):
    return mail["alerts"] == []


# ------------------------------------------------------------------------------------------------ routes
def _client(limited_ids=None):
    app = FastAPI(); app.include_router(routes.router)
    if limited_ids is not None:
        s = scope.Scope(actor="user:u1", locations=frozenset(limited_ids), enforcing=True)

        @app.middleware("http")
        async def _s(request, call_next):
            tok = scope.set_scope(s)
            try:
                return await call_next(request)
            finally:
                scope.reset_scope(tok)
    return TestClient(app)


def test_routes_settings_switches_runs_review_geojson_and_visibility(ops, fake, mail, monkeypatch):
    seed_place(1, "Alpha"); seed_place(2, "Beta")
    c, limited = _client(), _client({1})
    monkeypatch.setattr(service, "model_status", lambda: {"reachable": True, "loaded": True, "name": "yolo-air", "version": "v1"})
    st = c.get("/fortress/flight/status").json()
    assert st["model"]["loaded"] and st["places_total"] == 2 and st["places_enabled"] == 0
    assert c.put("/fortress/flight/settings", json={"min_confidence": 0.5}).json()["settings"]["min_confidence"] == 0.5
    assert c.put("/fortress/flight/settings", json={"min_confidence": 5}).status_code == 422 and c.put("/fortress/flight/settings", json={"bogus": 1}).status_code == 422
    assert c.put("/fortress/flight/places/1", json={"enabled": True}).json() == {"location_id": 1, "enabled": True}
    assert c.post("/fortress/flight/places/bulk", json={"location_ids": [1, 2, 2], "enabled": True}).json() == {"changed": 2, "skipped": 0}
    assert limited.post("/fortress/flight/places/bulk", json={"location_ids": [1, 2], "enabled": False}).json() == {"changed": 1, "skipped": 1}
    assert [p["location_id"] for p in limited.get("/fortress/flight/places").json()["places"]] == [1] and len(c.get("/fortress/flight/places?search=bet").json()["places"]) == 1
    assert limited.put("/fortress/flight/places/2", json={"enabled": True}).status_code == 404 and limited.get("/fortress/flight/places/2/runs").status_code == 404
    rid, _ = store.begin_run(1, TODAY, "i", "/p", "scan", None, None)
    store.finish_run(rid, "completed", model="m", model_version="v", visible_percent=88.0, size=(640, 480),
                     detections=[{"label": "aircraft", "confidence": 0.9, "lon": 78.0, "lat": 30.0, "box": [1, 2, 3, 4], "polygon": [[78, 30], [78, 31], [79, 31], [79, 30], [78, 30]], "in_cloud": False}])
    runs = c.get("/fortress/flight/places/1/runs").json()["runs"]
    assert runs[0]["count"] == 1 and runs[0]["flight_run_id"] == rid
    detail = c.get(f"/fortress/flight/runs/{rid}").json()
    did = detail["detections"][0]["detection_id"]
    assert detail["run"]["visible_percent"] == 88.0 and detail["detections"][0]["box"] == [1, 2, 3, 4]
    assert c.get(f"/fortress/flight/runs/{rid}/detections.geojson").json()["features"][0]["geometry"]["type"] == "Polygon"
    assert c.post(f"/fortress/flight/detections/{did}/review", json={"review": "rejected"}).json()["review"] == "rejected"
    assert c.get(f"/fortress/flight/runs/{rid}/detections.geojson").json()["features"] == [] and c.get(f"/fortress/flight/runs/{rid}").json()["run"]["count"] == 0
    assert c.post(f"/fortress/flight/detections/{did}/review", json={"review": "maybe"}).status_code == 422 and c.post("/fortress/flight/detections/nope/review", json={"review": ""}).status_code == 404
    assert c.get("/fortress/flight/runs/nope").status_code == 404
    other, _ = store.begin_run(2, TODAY, "i", "/p", "scan", None, None)
    assert limited.get(f"/fortress/flight/runs/{other}").status_code == 404                                           # a run of a place the person cannot see does not exist for them


def test_count_now_and_upload_report_problems_in_plain_status_codes(ops, monkeypatch):
    seed_place(1, "Alpha")
    c = _client()
    def nopic(*a, **k): raise service.NoPicture("This place has no picture yet.")
    monkeypatch.setattr(service, "start_manual", nopic)
    r = c.post("/fortress/flight/places/1/detect", json={}); assert r.status_code == 404 and "no picture" in r.json()["detail"]
    monkeypatch.setattr(service, "start_manual", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("A count for this place is already running.")))
    assert c.post("/fortress/flight/places/1/detect", json={}).status_code == 409
    assert c.post("/fortress/flight/places/1/detect", json={"date": "yesterday"}).status_code == 422
    monkeypatch.setattr(service, "analyse_upload", lambda raw, name, pgw, conf: {"count": 2, "detections": [], "width": 10, "height": 10, "echo": [len(raw), name, pgw, conf]})
    r = c.post("/fortress/flight/analyse", files={"file": ("a.png", b"123456", "image/png"), "pgw": ("a.pgw", b"0.1\n0\n0\n-0.1\n78\n30", "text/plain")}, data={"min_confidence": "0.5"})
    assert r.status_code == 200 and r.json()["echo"] == [6, "a.png", "0.1\n0\n0\n-0.1\n78\n30", 0.5]
    assert c.post("/fortress/flight/analyse", files={"file": ("a.png", b"", "image/png")}).status_code == 422
    monkeypatch.setattr(routes, "MAX_UPLOAD", 4)
    assert c.post("/fortress/flight/analyse", files={"file": ("a.png", b"123456", "image/png")}).status_code == 413
    monkeypatch.setattr(service, "analyse_upload", lambda *a: (_ for _ in ()).throw(engine.DetectorNotConfigured("No aircraft model found")))
    monkeypatch.setattr(routes, "MAX_UPLOAD", 1000)
    r = c.post("/fortress/flight/analyse", files={"file": ("a.png", b"12", "image/png")}); assert r.status_code == 503 and "No aircraft model" in r.json()["detail"]
    monkeypatch.setattr(service, "analyse_upload", lambda *a: (_ for _ in ()).throw(ValueError("The file is not a picture")))
    assert c.post("/fortress/flight/analyse", files={"file": ("a.png", b"12", "image/png")}).status_code == 422
    monkeypatch.setattr(service, "analyse_upload", lambda *a: (_ for _ in ()).throw(RuntimeError("the detection service cannot be reached")))
    assert c.post("/fortress/flight/analyse", files={"file": ("a.png", b"12", "image/png")}).status_code == 502


def test_every_flight_route_has_exactly_one_access_policy():
    table = flight_policy.route_policies()
    made = {(m, r.path) for r in routes.router.routes for m in r.methods if m not in ("HEAD", "OPTIONS")}
    assert made == set(table), (sorted(made - set(table)), sorted(set(table) - made))
    admin_only = {k for k, v in table.items() if v.roles_any}
    assert ("PUT", "/fortress/flight/places/{location_id}") in admin_only and ("POST", "/fortress/flight/places/{location_id}/detect") in admin_only and ("GET", "/fortress/flight/places") not in admin_only


# ------------------------------------------------------------------------------------------------ the scan step
def test_the_scan_step_costs_nothing_when_off_never_fails_the_scan_and_lets_a_pause_through(monkeypatch):
    from fortress.modules.medium_resolution.flight_detection.place_monitoring import service as flight
    calls = []
    monkeypatch.setattr(flight, "enabled_for", lambda lid: False)
    monkeypatch.setattr(flight, "count_for_scan_item", lambda *a: calls.append(a))
    item, loc, after = {"item_id": "it", "location_id": 5, "run_id": "r"}, {"location_name": "L"}, {"imagery_run_id": "i", "acquisition_date": "2026-11-20"}
    pipeline._count_aircraft(item, loc, after, "it", lambda: None)
    assert calls == []
    monkeypatch.setattr(flight, "enabled_for", lambda lid: True)
    monkeypatch.setattr(pipeline, "_imagery_image_path", lambda e: None)
    pipeline._count_aircraft(item, loc, after, "it", lambda: None)
    assert calls == []                                                                       # no picture file: nothing to count
    monkeypatch.setattr(pipeline, "_imagery_image_path", lambda e: __import__("pathlib").Path("/p.png"))
    monkeypatch.setattr(pipeline, "_set_item_progress", lambda *a: None)
    monkeypatch.setattr(pipeline, "with_ops_read", lambda f: None)
    monkeypatch.setattr(pipeline, "_run_sends_email", lambda rid: True)
    monkeypatch.setattr(flight, "count_for_scan_item", lambda *a: (calls.append(a) or {"status": "completed", "count": 3}))
    pipeline._count_aircraft(item, loc, after, "it", lambda: None)
    assert len(calls) == 1 and calls[0][2:5] == ("i", "2026-11-20", "/p.png") and calls[0][6] is True
    def boom(*a): raise RuntimeError("db gone")
    monkeypatch.setattr(flight, "count_for_scan_item", boom)
    pipeline._count_aircraft(item, loc, after, "it", lambda: None)                           # an exception inside is logged, not raised into the scan
    def stop(): raise pipeline.ScanControlStop("pause")
    with pytest.raises(pipeline.ScanControlStop):
        pipeline._count_aircraft(item, loc, after, "it", stop)


def test_the_real_detector_client_against_a_fake_inference_service_stores_the_real_model_name_and_positions(ops, mail, monkeypatch):
    import httpx
    real = engine.InferenceDetector
    body = {"model": "yolo-air", "model_version": "v7", "width": 640, "height": 480, "visible_percent": 62.0, "georeferenced": True, "detections": [
        {"box": [10, 20, 50, 60], "confidence": 0.93, "label": "aircraft", "lon": 78.001, "lat": 30.001, "polygon": [[78.0, 30.0], [78.0, 30.002], [78.002, 30.002], [78.002, 30.0], [78.0, 30.0]], "in_cloud": False},
        {"box": [100, 120, 130, 150], "confidence": 0.55, "label": "aircraft", "lon": 78.01, "lat": 30.01, "polygon": None, "in_cloud": True}]}
    seen = []
    def handler(req):
        seen.append((req.url.path, req.content.decode()))
        return httpx.Response(200, json=body)
    monkeypatch.setattr(service.engine, "InferenceDetector", lambda **kw: real(base_url="http://gpu:8000", transport=httpx.MockTransport(handler), **kw))
    seed_place(1, "Alpha"); store.set_places([1], True, "u")
    run = service.count_for_scan_item(_scan_item(), {"location_name": "Alpha"}, "img", TODAY.isoformat(), "/mnt/mosaics/alpha_2026-11-22.png", None, True)
    assert seen[0][0] == "/detect_paths/aircraft" and "alpha_2026-11-22.png" in seen[0][1] and "min_confidence=0.4" in seen[0][1]
    assert (run["status"], run["count"], run["model"], run["model_version"], run["visible_percent"]) == ("completed", 2, "yolo-air", "v7", 62.0)
    dets = store.detections_of(run["flight_run_id"])
    assert dets[0]["box"] == [10.0, 20.0, 50.0, 60.0] and dets[0]["polygon"][0] == [78.0, 30.0] and dets[1]["in_cloud"] is True and dets[1]["lon"] == pytest.approx(78.01)
