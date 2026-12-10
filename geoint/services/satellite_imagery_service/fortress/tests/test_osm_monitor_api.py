"""The API behind the OSM Border Monitering screen: the standalone's calls, answered from GeoInt's OSM data, with GeoInt's access rules."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from geoint.modules.medium_resolution.store import schema
from geoint.sdk import scope
from fortress.modules.imagery.feeds.infrastructure import control_client as cc
from fortress.modules.osm.api import monitor, policy
from fortress.modules.osm.application import monitor_facts, service
from fortress.modules.osm.domain import areas as dom
from fortress.modules.osm.infrastructure import store

SQ = {"type": "Polygon", "coordinates": [[[78.0, 30.0], [78.0, 31.0], [79.0, 31.0], [79.0, 30.0], [78.0, 30.0]]]}


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    monkeypatch.setattr(store, "_ready", False)
    store.ensure_schema()
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "admin@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: None)
    return db


@pytest.fixture()
def client(ops):
    app = FastAPI(); app.include_router(monitor.router)
    return TestClient(app)


def _ts(hours_ago=1):
    return (store.now() - timedelta(hours=hours_ago)).isoformat() + "Z"


def area(name, by="admin@x"):
    return store.add_area(name, "polygon", SQ, None, dom.bbox_snwe(SQ), by)["area_id"]


def edit(area_ids, i=1, version=2, tags="CHANGED name: 'a' -> 'b'", hits=(), disp=None, editor="bob", hours_ago=1, lat=30.5, lon=78.5, name="N", comment="c"):
    return {"type": "node", "osm_id": i, "version": version, "ts": _ts(hours_ago), "editor": editor, "uid": "9", "changeset": "5", "comment": comment, "name": name, "lat": lat, "lon": lon,
            "tag_changes": tags, "changes": [], "displacement_m": disp, "hits": list(hits), "area_ids": list(area_ids)}


def test_changes_come_in_the_standalone_shape_and_filter_like_it(client):
    a, b = area("Arunachal Pradesh"), area("Aksai Chin")
    store.store_edits([edit([a], 1, hits=["sensitive_tag"]), edit([a], 2, tags="ADDED highway=track", name="Road"), edit([b], 3, tags="REMOVED barrier=fence", hours_ago=100)], 1)
    rows = client.get("/fortress/osm-monitor/api/changes").json()
    assert len(rows) == 3 and rows[0]["ts"] >= rows[-1]["ts"]
    r = next(x for x in rows if x["osm_id"] == 1)
    assert set(r) >= {"region", "type", "osm_id", "version", "ts", "editor", "uid", "changeset", "comment", "name", "lat", "lon", "tag_changes", "is_sensitive", "displacement", "sensitive"}
    assert r["region"] == "Arunachal Pradesh" and r["sensitive"] is True and r["is_sensitive"] == 1 and r["displacement"] == 0.0
    assert [x["osm_id"] for x in client.get("/fortress/osm-monitor/api/changes?region=Aksai Chin").json()] == [3]
    assert client.get("/fortress/osm-monitor/api/changes?region=Nowhere").json() == []
    assert [x["osm_id"] for x in client.get("/fortress/osm-monitor/api/changes?kind=Sensitive").json()] == [1]
    assert [x["osm_id"] for x in client.get("/fortress/osm-monitor/api/changes?kind=ADDED").json()] == [2]
    assert [x["osm_id"] for x in client.get("/fortress/osm-monitor/api/changes?days=1").json()] == [2, 1] or len(client.get("/fortress/osm-monitor/api/changes?days=1").json()) == 2
    assert [x["osm_id"] for x in client.get("/fortress/osm-monitor/api/changes?q=road").json()] == [2]
    assert len(client.get("/fortress/osm-monitor/api/changes?limit=1").json()) == 1
    assert client.get("/fortress/osm-monitor/api/changes?kind=Evil").json()                      # an unknown kind is treated as All, never an error or an injection
    assert client.get("/fortress/osm-monitor/api/changes?limit=99999").status_code == 422


def test_summary_and_exports(client):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 1, hits=["sensitive_tag"], editor="=cmd|calc"), edit([a], 2, lat=None, lon=None, name="")], 1)
    s = client.get("/fortress/osm-monitor/api/summary?region=Arunachal Pradesh").json()
    assert s["edits"] == 2 and s["editors"] == 2 and s["objects"] == 2 and s["monthly"] and s["top"]
    assert client.get("/fortress/osm-monitor/api/summary?region=Nowhere").json()["edits"] == 0
    fc = client.get("/fortress/osm-monitor/api/changes.geojson").json()
    assert fc["type"] == "FeatureCollection" and len(fc["features"]) == 1                          # only edits with a position can be drawn
    assert fc["features"][0]["properties"]["url"] == "https://www.openstreetmap.org/node/1" and fc["features"][0]["geometry"]["coordinates"] == [78.5, 30.5]
    r = client.get("/fortress/osm-monitor/api/export/csv?region=Arunachal Pradesh")
    assert r.headers["content-type"].startswith("text/csv") and "osm_border_changes_arunachal_pradesh.csv" in r.headers["content-disposition"]
    assert "'=cmd|calc" in r.text and ",=cmd" not in r.text                                         # a spreadsheet formula written by an OSM editor is text, not a formula
    assert r.text.splitlines()[0].startswith("region,type,osm_id,version,timestamp,editor")


def test_health_says_never_read_ok_stale_or_failed(client):
    a, b, c, d = area("Never"), area("Fine"), area("Old"), area("Broken")
    store.record_area_reads([{"area_id": b, "ok": True, "found": 5}, {"area_id": d, "ok": False, "error": "Overpass timed out"}], run_id=1)
    store.record_area_reads([{"area_id": c, "ok": True, "found": 1}], when=store.now() - timedelta(hours=60), run_id=1)
    store.store_edits([edit([b], 1, lat=None, name="")], 1)
    h = client.get("/fortress/osm-monitor/api/health").json()
    assert h["poll_hours"] == 24.0
    st = {n: v["status"] for n, v in h["regions"].items()}
    assert st == {"Never": "none", "Fine": "ok", "Old": "warn", "Broken": "fail"}
    fine = h["regions"]["Fine"]
    assert fine["edits"] == 1 and fine["no_coords"] == 1 and fine["no_name"] == 1 and fine["last_run"]["found"] == 5 and fine["last_run"]["new"] == 1
    assert h["regions"]["Broken"]["last_run"]["err"] == "Overpass timed out" and h["regions"]["Never"]["last_run"] is None


def test_alerts_are_worked_out_from_the_rules_with_ids_that_grow(client, monkeypatch):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 1, hits=["sensitive_tag"], tags="ADDED name=X", name="Jengging"), edit([a], 2, hits=["displacement"], disp=340.0, tags="NO TAG CHANGES"),
                       edit([a], 3, hits=[], tags="ADDED highway=track")] + [edit([a], 100 + i, editor="busy", tags="NO TAG CHANGES") for i in range(21)], 5)
    store.record_run(5, "ok", False, None, 24, [], [])
    store.record_area_reads([{"area_id": a, "ok": False, "error": "HTTP 504"}], run_id=5)
    rows = client.get("/fortress/osm-monitor/api/alerts").json()
    by_rule = {}
    for r in rows:
        by_rule.setdefault(r["rule"], []).append(r)
    assert set(by_rule) == {"Sensitive tag change", "Physical Boundary Displacement", "Bulk edit", "Monitor problem"}
    assert by_rule["Sensitive tag change"][0]["sev"] == "high" and "Jengging" in by_rule["Sensitive tag change"][0]["msg"] and by_rule["Sensitive tag change"][0]["url"].endswith("/node/1")
    assert "340 m" in by_rule["Physical Boundary Displacement"][0]["msg"]
    assert by_rule["Bulk edit"][0]["sev"] == "medium" and "busy made 21 edits" in by_rule["Bulk edit"][0]["msg"] and by_rule["Bulk edit"][0]["region"] == "Arunachal Pradesh"
    assert by_rule["Monitor problem"][0]["sev"] == "high" and "HTTP 504" in by_rule["Monitor problem"][0]["msg"]
    ids = [r["id"] for r in rows]
    assert len(set(ids)) == len(ids) and ids == sorted(ids, reverse=True) and all(set(r) >= {"id", "k", "ts", "region", "sev", "rule", "msg", "url"} for r in rows)
    assert len(client.get("/fortress/osm-monitor/api/alerts?limit=2").json()) == 2
    assert not any(r["k"].endswith(":v2") and r["rule"] == "Bulk edit" for r in rows)              # quiet runs raise no bulk alert (see next test) and a plain add is no incident


def test_a_quiet_run_makes_no_bulk_alert_and_edits_older_than_30_days_are_not_incidents(client):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 100 + i, editor="busy", tags="NO TAG CHANGES") for i in range(25)], 6)
    store.record_run(6, "ok", True, None, 25, [], [])                                              # quiet back-fill
    store.store_edits([edit([a], 1, hits=["sensitive_tag"], hours_ago=24 * 40)], 6)
    assert client.get("/fortress/osm-monitor/api/alerts").json() == []


def test_clear_hides_what_was_logged_and_only_newer_incidents_come_back(client):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 1, hits=["sensitive_tag"])], 1)
    assert len(client.get("/fortress/osm-monitor/api/alerts").json()) == 1
    assert client.post("/fortress/osm-monitor/api/clear-alerts").json() == {"cleared": True}
    assert client.get("/fortress/osm-monitor/api/alerts").json() == []
    assert len(client.get("/fortress/osm-monitor/api/changes").json()) == 1                         # the stored edits (the record) are untouched
    import time as _t
    _t.sleep(1.1)
    store.store_edits([edit([a], 2, hits=["sensitive_tag"], hours_ago=0)], 2)
    assert [r["k"] for r in client.get("/fortress/osm-monitor/api/alerts").json()] == ["sensitive_tag:node:2:v2"]


def test_test_alert_shows_in_the_list_and_tries_the_alert_mail(client, monkeypatch):
    sent = []
    monkeypatch.setattr(service.alerts, "send_notice_email", lambda s, b, h=None: (sent.append(s) or (True, "")))
    r = client.post("/fortress/osm-monitor/api/test-alert").json()
    assert r == {"sent": True, "email_sent": True, "email_error": ""} and sent == ["OSM monitor: test alert"]
    rows = client.get("/fortress/osm-monitor/api/alerts").json()
    assert rows[0]["rule"] == "Sensitive tag change (Test)" and rows[0]["sev"] == "high"
    monkeypatch.setattr(service.alerts, "send_notice_email", lambda s, b, h=None: (False, "no SMTP host"))
    assert client.post("/fortress/osm-monitor/api/test-alert").json()["email_error"] == "no SMTP host"       # the screen still logs it; the mail result is reported honestly
    client.post("/fortress/osm-monitor/api/clear-alerts")
    assert client.get("/fortress/osm-monitor/api/alerts").json() == []


def test_demo_data_is_an_overlay_that_expires_and_never_reaches_exports_or_the_real_tables(client, ops):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 1)], 1)
    assert len(client.get("/fortress/osm-monitor/api/changes").json()) == 1
    assert client.post("/fortress/osm-monitor/api/seed-sample").json() == {"seeded": 7, "minutes": 30}
    rows = client.get("/fortress/osm-monitor/api/changes?limit=100").json()
    assert len(rows) == 8 and sum(1 for r in rows if r["name"].startswith("[DEMO]")) == 7
    assert {r["region"] for r in rows} == {"Arunachal Pradesh", "Aksai Chin"}
    assert [r["name"] for r in client.get("/fortress/osm-monitor/api/changes?region=Aksai Chin").json()] and all(r["region"] == "Aksai Chin" for r in client.get("/fortress/osm-monitor/api/changes?region=Aksai Chin").json())
    assert all(r["sensitive"] for r in client.get("/fortress/osm-monitor/api/changes?kind=Sensitive").json() if r["name"].startswith("[DEMO]"))
    assert "[DEMO]" not in client.get("/fortress/osm-monitor/api/export/csv").text and len(client.get("/fortress/osm-monitor/api/changes.geojson").json()["features"]) == 1
    assert client.get("/fortress/osm-monitor/api/summary").json()["edits"] == 1 and client.get("/fortress/osm-monitor/api/alerts").json() == []
    assert schema.with_ops_read(lambda c: c.execute("SELECT COUNT(*) FROM monitoring_osm_edits").fetchone()[0]) == 1      # the real table never saw the demo rows
    store.state_set("demo_until", (store.now() - timedelta(minutes=1)).isoformat())                  # time is up
    assert len(client.get("/fortress/osm-monitor/api/changes").json()) == 1
    client.post("/fortress/osm-monitor/api/seed-sample")                                              # seeding again replaces, not piles up
    assert len(client.get("/fortress/osm-monitor/api/changes?limit=100").json()) == 8


def test_scan_now_and_backfill_ask_the_collector_with_the_right_options(client, monkeypatch):
    calls = []

    def fake(method, path, **kw):
        calls.append((method, path, kw.get("json")))
        return {"request_id": 9, "already_active": False}
    monkeypatch.setattr(cc, "call", fake)
    assert client.post("/fortress/osm-monitor/api/run").json() == {"started": True, "request_id": 9, "already_running": False}
    assert client.post("/fortress/osm-monitor/api/run?hours=48").status_code == 200
    assert client.post("/fortress/osm-monitor/api/backfill?days=7").status_code == 200
    assert calls[0][1:] == ("/feeds/osm_sync/run", {"options": {}}) and calls[1][2] == {"options": {"hours": 48.0}} and calls[2][2] == {"options": {"hours": 168.0, "quiet": True}}
    assert client.post("/fortress/osm-monitor/api/backfill?days=9999").status_code == 422

    def down(method, path, **kw):
        raise cc.IngestionUnavailable("The ingestion service cannot be reached")
    monkeypatch.setattr(cc, "call", down)
    r = client.post("/fortress/osm-monitor/api/run")
    assert r.status_code == 503 and "cannot be reached" in r.json()["detail"]

    def refuse(method, path, **kw):
        raise cc.IngestionRefused(409, "osm_sync is not configured")
    monkeypatch.setattr(cc, "call", refuse)
    assert client.post("/fortress/osm-monitor/api/run").status_code == 409


def test_a_person_limited_to_their_own_areas_sees_only_those_and_never_the_demo(client, monkeypatch):
    mine, theirs = area("Mine", "me@x"), area("Theirs", "other@x")
    store.store_edits([edit([mine], 1, hits=["sensitive_tag"]), edit([theirs], 2, hits=["sensitive_tag"])], 1)
    client.post("/fortress/osm-monitor/api/seed-sample")
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "me@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: [1])                           # limited
    assert [r["osm_id"] for r in client.get("/fortress/osm-monitor/api/changes").json()] == [1]
    assert client.get("/fortress/osm-monitor/api/changes?region=Theirs").json() == []
    assert list(client.get("/fortress/osm-monitor/api/health").json()["regions"]) == ["Mine"]
    assert [r["k"] for r in client.get("/fortress/osm-monitor/api/alerts").json()] == ["sensitive_tag:node:1:v2"]
    assert client.get("/fortress/osm-monitor/api/summary").json()["edits"] == 1


def test_every_route_has_a_policy_reads_for_viewers_actions_for_administrators():
    pol = policy.route_policies()
    mine = {(m, r.path) for r in monitor.router.routes for m in getattr(r, "methods", set()) if m not in ("HEAD", "OPTIONS")}
    assert len(mine) == 23 and mine <= set(pol), sorted(mine - set(pol))
    for (method, path) in mine:
        spec = pol[(method, path)]
        assert not spec.public
        if method != "GET":
            assert spec.permission == "geoint.scan.run" and set(spec.roles_any) == {"customer_admin", "platform_admin"}
        else:
            assert spec.permission == "fortress_sicd.osm.view" and not spec.roles_any


def test_health_adds_the_pipeline_verdict_checks_collector_and_recent_runs(client, monkeypatch):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 1, hits=["sensitive_tag"])], 1)
    store.record_area_reads([{"area_id": a, "ok": True, "found": 17}], run_id=1)
    monkeypatch.setattr(monitor_facts, "_cache", {"at": 0.0, "value": None})
    nowz = store.now().isoformat() + "Z"

    def fake(method, path, **kw):
        if path == "/feeds":
            return {"feeds": [{"feed": "osm_sync", "configured": True, "reason": None, "paused": False, "next_run": nowz, "last_success": nowz, "schedule": "daily", "time_limit_s": 21600,
                               "last_run": {"status": "ok", "started_at": nowz, "finished_at": nowz, "rows_in": 17, "error": None}, "active_request": None}]}
        if path == "/runs":
            return {"runs": [{"run_id": 7, "status": "ok", "started_at": nowz, "finished_at": nowz, "rows_in": 17, "rows_out": 17, "error": None}]}
        if path == "/dead-letters":
            return {"dead_letters": [{"feed": "osm_sync:status"}, {"feed": "imagery_catalog"}]}
        raise AssertionError(path)
    monkeypatch.setattr(cc, "call", fake)
    monkeypatch.setattr(cc, "configured", lambda: True)
    monkeypatch.setattr(monitor_facts, "mail_configured", lambda: True)
    h = client.get("/fortress/osm-monitor/api/health").json()
    assert set(h) >= {"poll_hours", "regions", "overall", "checks", "recent_runs", "collector"}
    assert h["regions"]["Arunachal Pradesh"]["status"] == "ok" and "Read" in h["regions"]["Arunachal Pradesh"]["reason"]
    ids = {c["id"]: c for c in h["checks"]}
    assert ids["deliveries"]["status"] == "warn" and "1 item" in ids["deliveries"]["detail"]          # only the OSM feed's dead letters count
    assert ids["complete"]["status"] == "ok" and h["overall"]["status"] == "warn"                       # the held delivery is the one thing to look at
    assert h["collector"]["connected"] is True and h["collector"]["running"] is False and h["recent_runs"][0]["run_id"] == 7


def test_health_answers_for_a_brand_new_collector_that_says_due_now_or_on_request(client, monkeypatch):
    """A collector with no success yet reports next_run "due now" (a manual schedule: "on request"): not a date. This once made the health endpoint a 500 on a fresh install."""
    area("Arunachal Pradesh")
    monkeypatch.setattr(monitor_facts, "_cache", {"at": 0.0, "value": None})
    for word in ("due now", "on request"):
        def fake(method, path, _word=word, **kw):
            if path == "/feeds":
                return {"feeds": [{"feed": "osm_sync", "configured": True, "reason": None, "paused": False, "next_run": _word, "last_success": None, "schedule": "daily",
                                   "time_limit_s": 21600, "last_run": None, "active_request": None}]}
            if path == "/runs":
                return {"runs": []}
            if path == "/dead-letters":
                return {"dead_letters": []}
            raise AssertionError(path)
        monkeypatch.setattr(cc, "call", fake)
        monkeypatch.setattr(cc, "configured", lambda: True)
        monkeypatch.setattr(monitor_facts, "mail_configured", lambda: True)
        monkeypatch.setattr(monitor_facts, "_cache", {"at": 0.0, "value": None})
        r = client.get("/fortress/osm-monitor/api/health")
        assert r.status_code == 200, r.text
        schedule = {c["id"]: c for c in r.json()["checks"]}["schedule"]
        assert schedule["status"] == "ok" and word in schedule["detail"]


def test_health_says_so_when_the_collector_cannot_be_reached(client, monkeypatch):
    area("Arunachal Pradesh")
    monkeypatch.setattr(monitor_facts, "_cache", {"at": 0.0, "value": None})

    def down(method, path, **kw):
        raise cc.IngestionUnavailable("The ingestion service cannot be reached: ConnectError")
    monkeypatch.setattr(cc, "call", down)
    monkeypatch.setattr(cc, "configured", lambda: True)
    h = client.get("/fortress/osm-monitor/api/health").json()
    assert h["collector"]["connected"] is False and "cannot be reached" in h["collector"]["error"]
    assert h["overall"]["status"] == "fail" and {c["id"]: c for c in h["checks"]}["collector"]["status"] == "fail"
    assert client.get("/fortress/osm-monitor/api/health").status_code == 200                           # the page keeps working; it just reports the problem


def test_summary_carries_a_daily_series_with_empty_days_filled(client):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 1, hours_ago=1), edit([a], 2, hours_ago=2), edit([a], 3, hours_ago=24 * 5)], 1)
    d = client.get("/fortress/osm-monitor/api/summary").json()["daily"]
    assert len(d) == 30 and d[-1]["d"] == store.now().date().isoformat() and sum(x["n"] for x in d) == 3
    assert [x["n"] for x in d].count(0) >= 27 and all(set(x) == {"d", "n"} for x in d)


def test_not_connected_at_all_is_reported_plainly_and_feeds_the_overview(client, monkeypatch):
    area("Arunachal Pradesh")
    monkeypatch.setattr(monitor_facts, "_cache", {"at": 0.0, "value": None})
    monkeypatch.delenv("GEOINT_INGEST_CONTROL_URL", raising=False)
    monkeypatch.delenv("GEOINT_INGEST_CONTROL_TOKEN", raising=False)
    h = client.get("/fortress/osm-monitor/api/health").json()
    assert h["collector"]["connected"] is False and "not connected" in h["collector"]["error"]
    checks = monitor_facts.overview_checks()
    by = {c.name: c for c in checks}
    assert by["OSM monitor"].ok is False and by["OSM monitor"].severity == "error" and "Collector" in by["OSM monitor"].detail
    assert by["Ingestion service"].ok is False and "not connected" in by["Ingestion service"].detail


def test_overview_checks_are_quiet_when_all_is_well_and_never_raise(client, monkeypatch):
    a = area("Arunachal Pradesh")
    store.record_area_reads([{"area_id": a, "ok": True, "found": 3}], run_id=1)
    monkeypatch.setattr(monitor_facts, "_cache", {"at": 0.0, "value": None})
    nowz = store.now().isoformat() + "Z"
    monkeypatch.setattr(cc, "configured", lambda: True)
    monkeypatch.setattr(monitor_facts, "mail_configured", lambda: True)
    monkeypatch.setattr(cc, "call", lambda m, p, **k: {"feeds": [{"feed": "osm_sync", "configured": True, "paused": False, "next_run": nowz, "last_success": nowz, "time_limit_s": 21600,
                                                                    "last_run": {"status": "ok", "started_at": nowz, "finished_at": nowz, "error": None}, "active_request": None}]} if p == "/feeds"
                        else {"runs": []} if p == "/runs" else {"dead_letters": []})
    by = {c.name: c for c in monitor_facts.overview_checks()}
    assert by["OSM monitor"].ok and by["OSM monitor"].detail == "All checks pass" and by["Ingestion service"].ok and "last good OSM check" in by["Ingestion service"].detail
    monkeypatch.setattr(monitor_facts, "snapshot", lambda ids=None: (_ for _ in ()).throw(RuntimeError("boom")))
    boom = monitor_facts.overview_checks()
    assert len(boom) == 1 and boom[0].ok is False and "RuntimeError" in boom[0].detail


def _dt(h):
    return store.now() - timedelta(hours=h)


def test_past_against_now_counts_two_equal_periods_side_by_side(client):
    a = area("Arunachal Pradesh")
    changes = lambda *keys: [{"op": "CHANGED", "key": k, "old": "a", "new": "b"} for k in keys]
    now_edits = [dict(edit([a], 1, editor="alice", hours_ago=10, hits=["sensitive_tag"]), changes=changes("name", "boundary")), dict(edit([a], 2, editor="alice", hours_ago=30, version=1), changes=changes("highway")),
                 dict(edit([a], 3, editor="bob", hours_ago=60, disp=450.0), changes=changes("name"))]
    before = [dict(edit([a], 10, editor="alice", hours_ago=24 * 7 + 20), changes=changes("name")), dict(edit([a], 11, editor="carol", hours_ago=24 * 7 + 40), changes=changes("barrier"))]
    store.store_edits(now_edits + before, 1)
    r = client.get("/fortress/osm-monitor/api/compare?days=7").json()
    t = r["totals"]
    assert t["edits"] == {"now": 3, "before": 2, "diff": 1, "pct": 50} and t["sensitive"]["now"] == 1 and t["sensitive"]["before"] == 0 and t["sensitive"]["pct"] is None
    assert t["editors"]["now"] == 2 and t["editors"]["before"] == 2 and t["new_objects"]["now"] == 1 and t["moved"]["now"] == 1 and t["objects"]["now"] == 3
    assert r["days"] == 7 and len(r["daily"]) == 7 and sum(d["now"] for d in r["daily"]) == 3 and sum(d["before"] for d in r["daily"]) == 2
    ed = {e["editor"]: e for e in r["top_editors"]}
    assert ed["alice"]["now"] == 2 and ed["alice"]["before"] == 1 and ed["carol"] == {"editor": "carol", "now": 0, "before": 1}
    tags = {x["key"]: x for x in r["top_tags"]}
    assert tags["name"]["now"] == 2 and tags["name"]["before"] == 1 and tags["name"]["changed"] == 2 and tags["barrier"]["now"] == 0 and tags["barrier"]["before"] == 1
    assert [m["osm_id"] for m in r["movers"]] == [3] and r["movers"][0]["displacement_m"] == 450.0
    assert [x["osm_id"] for x in r["sensitive"]] == [1] and r["sensitive"][0]["hits"] == ["sensitive_tag"]
    assert client.get("/fortress/osm-monitor/api/compare?days=7&region=Nowhere").json()["totals"]["edits"]["now"] == 0
    assert client.get("/fortress/osm-monitor/api/compare?days=5").status_code == 422 and client.get("/fortress/osm-monitor/api/compare?days=999").status_code == 422
    one = client.get("/fortress/osm-monitor/api/compare?days=1").json()
    assert len(one["daily"]) == 4 and sum(d["now"] for d in one["daily"]) == 1                                 # a single day is shown in 6-hour parts


def test_the_version_history_is_asked_of_the_collector_and_marked_with_what_geoint_knew(client, monkeypatch):
    a = area("Arunachal Pradesh")
    store.store_edits([edit([a], 5, version=2)], 1)
    calls = []

    def fake(method, path, **kw):
        calls.append((method, path, kw.get("params"), kw.get("timeout")))
        return {"kind": "node", "osm_id": 5, "current_version": 3, "total_versions": 3, "shown": 3, "mode": "full", "truncated": False, "versions": [
            {"v": 1, "ts": "2026-11-01T10:00:00Z", "user": "a", "changeset": "1", "comment": "", "visible": True, "lat": 28.0, "lon": 77.0, "tags": {"name": "Old"}, "changes": [], "has_previous": False, "displacement_m": None},
            {"v": 2, "ts": "2026-11-02T10:00:00Z", "user": "b", "changeset": "2", "comment": "x", "visible": True, "lat": 28.0, "lon": 77.0, "tags": {"name": "New"},
             "changes": [{"op": "CHANGED", "key": "name", "old": "Old", "new": "New"}], "has_previous": True, "displacement_m": 0.0},
            {"v": 3, "ts": "2026-11-03T10:00:00Z", "user": "c", "changeset": "3", "comment": "", "visible": True, "lat": 28.02, "lon": 77.0, "tags": {"name": "New"}, "changes": [], "has_previous": True, "displacement_m": 2200.0}]}
    monkeypatch.setattr(cc, "call", fake)
    h = client.get("/fortress/osm-monitor/api/object/node/5/history?limit=40").json()
    assert calls == [("GET", "/osm/node/5/history", {"limit": 40}, 240.0)]
    v1, v2, v3 = h["versions"]
    assert v2["hits"] == ["sensitive_tag"] and v2["sensitive_keys"] == ["name"] and v2["stored_in"] == ["Arunachal Pradesh"] and v1["stored_in"] == []
    assert v3["hits"] == ["displacement"] and v1["hits"] == [] and h["url"] == "https://www.openstreetmap.org/node/5" and v2["url"].endswith("/node/5/history")
    assert client.get("/fortress/osm-monitor/api/object/planet/5/history").status_code == 422
    assert client.get("/fortress/osm-monitor/api/object/node/0/history").status_code == 422
    assert client.get("/fortress/osm-monitor/api/object/node/5/history?limit=999").status_code == 422

    def down(method, path, **kw):
        raise cc.IngestionUnavailable("The ingestion service cannot be reached")
    monkeypatch.setattr(cc, "call", down)
    assert client.get("/fortress/osm-monitor/api/object/node/5/history").status_code == 503

    def refuse(method, path, **kw):
        raise cc.IngestionRefused(502, "OpenStreetMap did not answer: HTTP 503")
    monkeypatch.setattr(cc, "call", refuse)
    r = client.get("/fortress/osm-monitor/api/object/node/5/history")
    assert r.status_code == 502 and "did not answer" in r.json()["detail"]


def test_a_person_limited_to_their_own_areas_cannot_use_the_history_as_a_door_to_other_objects(client, monkeypatch):
    mine, theirs = area("Mine", "me@x"), area("Theirs", "other@x")
    store.store_edits([edit([mine], 1), edit([theirs], 2)], 1)
    monkeypatch.setattr(cc, "call", lambda *a, **k: {"versions": [], "kind": "node", "osm_id": 1})
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "me@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: [1])
    assert client.get("/fortress/osm-monitor/api/object/node/1/history").status_code == 200
    assert client.get("/fortress/osm-monitor/api/object/node/2/history").status_code == 404                     # not in their areas
    assert client.get("/fortress/osm-monitor/api/object/node/999/history").status_code == 404                   # never seen by GeoInt at all
    assert client.get("/fortress/osm-monitor/api/compare?days=7").json()["totals"]["edits"]["now"] == 1


def test_an_object_snapshot_is_asked_of_the_collector_with_its_date_and_follows_the_same_visibility_rule(client, monkeypatch):
    mine, theirs = area("Mine", "me@x"), area("Theirs", "other@x")
    store.store_edits([edit([mine], 1), edit([theirs], 2)], 1)
    calls = []
    monkeypatch.setattr(cc, "call", lambda m, p, **k: calls.append((m, p, k.get("params"))) or {"found": True, "features": [], "xml": "<osm/>"})
    base = "/fortress/osm-monitor/api/object"
    assert client.get(f"{base}/node/1/snapshot?at=2026-01-02T03:04:05Z").json()["xml"] == "<osm/>"
    assert calls == [("GET", "/osm/node/1/snapshot", {"at": "2026-01-02T03:04:05Z"})]
    assert client.get(f"{base}/node/1/snapshot").status_code == 200 and calls[-1][2] is None
    for bad in ("node/1/snapshot?at=yesterday", "planet/1/snapshot", "node/0/snapshot"):
        assert client.get(f"{base}/{bad}").status_code == 422
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "me@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: [1])
    assert client.get(f"{base}/node/2/snapshot").status_code == 404 and client.get(f"{base}/node/999/snapshot").status_code == 404


def test_changesets_and_editors_are_grouped_from_the_stored_edits_and_scoped_to_the_person(client):
    a, b = area("Mine", "me@x"), area("Theirs", "other@x")
    e1, e2, e3 = edit([a], 1, hits=["sensitive_tag"], comment="fix border"), edit([a], 2), edit([b], 3, editor="zed")
    e3["changeset"] = "6"
    store.store_edits([e1, e2, e3, edit([a], 4, editor="old", hours_ago=24 * 60)], 1)
    rows = client.get("/fortress/osm-monitor/api/changesets?days=30").json()
    cs5 = next(r for r in rows if r["changeset"] == "5")
    assert cs5["edits"] == 2 and cs5["objects"] == 2 and cs5["sensitive"] == 1 and cs5["editor"] == "bob" and cs5["url"].endswith("/changeset/5") and len(rows) == 2     # the 60-day-old one is outside 30 days
    assert [r["changeset"] for r in client.get("/fortress/osm-monitor/api/changesets?sensitive_only=true").json()] == ["5"]
    assert [r["changeset"] for r in client.get("/fortress/osm-monitor/api/changesets?q=zed").json()] == ["6"]
    eds = {r["editor"]: r for r in client.get("/fortress/osm-monitor/api/editors?days=30").json()}
    assert set(eds) == {"bob", "zed"} and eds["bob"]["edits"] == 2 and eds["bob"]["sensitive"] == 1 and eds["bob"]["new"] is True and eds["bob"]["url"].endswith("/user/bob")
    assert eds["bob"]["in_window"] == 2
    old = client.get("/fortress/osm-monitor/api/editors?days=0").json()
    assert {r["editor"] for r in old} == {"bob", "zed", "old"}
    import fortress.modules.osm.api.monitor as m
    m_scope = scope
    scope_actor, scope_vis = m_scope.current_actor, m_scope.visible_locations
    try:
        m_scope.current_actor = lambda *a, **k: "me@x"; m_scope.visible_locations = lambda *a, **k: [1]
        assert [r["changeset"] for r in client.get("/fortress/osm-monitor/api/changesets?days=0").json()] == ["5"]
        assert {r["editor"] for r in client.get("/fortress/osm-monitor/api/editors?days=0").json()} == {"bob", "old"}
    finally:
        m_scope.current_actor, m_scope.visible_locations = scope_actor, scope_vis


def test_a_changeset_is_asked_of_the_collector_with_what_geoint_stored_and_follows_the_visibility_rule(client, monkeypatch):
    mine, theirs = area("Mine", "me@x"), area("Theirs", "other@x")
    e2 = edit([theirs], 2); e2["changeset"] = "6"
    store.store_edits([edit([mine], 1), e2], 1)
    calls = []
    monkeypatch.setattr(cc, "call", lambda m, p, **k: calls.append((m, p)) or {"found": True, "user": "bob", "xml": "<osmChange/>", "objects": []})
    r = client.get("/fortress/osm-monitor/api/changeset/5").json()
    assert calls == [("GET", "/osm/changeset/5")] and r["user"] == "bob" and r["stored"][0]["osm_id"] == 1 and r["url"].endswith("/changeset/5")
    assert client.get("/fortress/osm-monitor/api/changeset/0").status_code == 422
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "me@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: [1])
    assert client.get("/fortress/osm-monitor/api/changeset/5").status_code == 200
    assert client.get("/fortress/osm-monitor/api/changeset/6").status_code == 404 and client.get("/fortress/osm-monitor/api/changeset/999").status_code == 404


def test_stop_cancels_the_active_request_or_says_nothing_is_running(client, monkeypatch):
    calls = []
    active = {"request_id": 9, "status": "running"}
    def fake(method, path, **kw):
        calls.append((method, path))
        if path == "/feeds":
            return {"feeds": [{"feed": "osm_sync", "active_request": active}]}
        return {"result": "stopping"}
    monkeypatch.setattr(cc, "call", fake)
    assert client.post("/fortress/osm-monitor/api/stop").json() == {"result": "stopping"} and calls[-1] == ("POST", "/requests/9/cancel")
    active = {"request_id": None, "status": "running", "run_id": 41, "scheduled": True}       # started by the schedule / its own retry: the run itself is stopped
    assert client.post("/fortress/osm-monitor/api/stop").json() == {"result": "stopping"} and calls[-1] == ("POST", "/runs/41/cancel")
    active = None
    assert client.post("/fortress/osm-monitor/api/stop").json() == {"result": "nothing is running"}


def test_one_version_xml_is_asked_of_the_collector_and_follows_the_visibility_rule(client, monkeypatch):
    mine, theirs = area("Mine", "me@x"), area("Theirs", "other@x")
    store.store_edits([edit([mine], 1), edit([theirs], 2)], 1)
    calls = []
    monkeypatch.setattr(cc, "call", lambda m, p, **k: calls.append((m, p)) or {"found": True, "xml": "<osm/>"})
    base = "/fortress/osm-monitor/api/object"
    assert client.get(f"{base}/way/1/version/3").json()["xml"] == "<osm/>" and calls == [("GET", "/osm/way/1/version/3")]
    for bad in ("planet/1/version/1", "way/1/version/0", "way/0/version/1"):
        assert client.get(f"{base}/{bad}").status_code == 422
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "me@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: [1])
    assert client.get(f"{base}/way/2/version/1").status_code == 404


def test_settings_show_schedule_retention_and_storage_and_only_administrators_write(client, monkeypatch):
    a = area("Mine")
    store.store_edits([edit([a], i, hours_ago=24 * 400 if i == 1 else 1, comment="x" * 40) for i in range(1, 5)] + [edit([a], 5, comment="C:\\temp \\xZZ 中文 \\n", name="Ünï")], 1)       # real comments hold backslashes and non-ASCII
    calls = []

    def fake(method, path, **kw):
        calls.append((method, path, kw.get("json")))
        return {"mode": "daily", "times": ["02:30"], "every_hours": None, "chosen": False, "text": "every day at 02:30 IST", "default_text": "every day at 02:30 IST"}
    monkeypatch.setattr(cc, "call", fake)
    g = client.get("/fortress/osm-monitor/api/settings").json()
    st = g["storage"]
    assert g["schedule"]["times"] == ["02:30"] and g["retention"] == {"days": 0, "choices": [0, 90, 180, 365, 730, 1095, 1825], "last_purge": None}
    assert st["edits"] == 5 and st["est_bytes"] > 5 * 90 and st["per_area"][0]["area"] == "Mine" and st["edits_last_30_days"] == 4 and st["bytes_per_day_30"] > 0 and st["by_month"]
    r = client.put("/fortress/osm-monitor/api/settings", json={"retention_days": 365, "schedule": {"mode": "daily", "times": ["02:30", "14:30"]}}).json()
    assert store.state_get("retention_days") == "365" and calls[-2][:2] == ("PUT", "/feeds/osm_sync/schedule") and calls[-2][2]["times"] == ["02:30", "14:30"] and r["retention"]["days"] == 365
    assert client.put("/fortress/osm-monitor/api/settings", json={"retention_days": 7}).status_code == 422
    assert client.put("/fortress/osm-monitor/api/settings", json={"schedule": {"mode": "weekly"}}).status_code == 422


def test_purge_removes_only_what_is_older_than_the_retention_time(client):
    a = area("Mine")
    store.store_edits([edit([a], i, hours_ago=24 * 400 if i <= 2 else 1) for i in range(1, 6)], 1)
    assert client.post("/fortress/osm-monitor/api/purge").status_code == 422                 # retention is 'for ever': nothing to do
    out = client.post("/fortress/osm-monitor/api/purge?days=365").json()
    assert out["edits"] == 2 and out["links"] == 2 and out["days"] == 365
    assert store.storage_stats()["edits"] == 3 and json.loads(store.state_get("last_purge"))["edits"] == 2
    store.state_set("retention_days", "90")
    store.store_edits([edit([a], 9, hours_ago=24 * 100)], 2)
    assert service.apply_retention()["edits"] == 1 and store.storage_stats()["edits"] == 3     # run end applies it by itself


def test_a_backfill_can_be_limited_to_one_area_and_only_one_the_person_can_see(client, monkeypatch):
    mine, theirs = area("Mine", "me@x"), area("Theirs", "other@x")
    sent = []
    monkeypatch.setattr(cc, "call", lambda m, p, **k: sent.append(k.get("json")) or {"request_id": 3})
    monkeypatch.setattr(service, "sync_managed_areas", lambda force=False: {})
    assert client.post(f"/fortress/osm-monitor/api/backfill?days=30&area_id={mine}").json()["started"] is True
    assert sent[-1] == {"options": {"hours": 720.0, "quiet": True, "area_ids": [mine]}}
    assert client.post("/fortress/osm-monitor/api/backfill?days=30&area_id=nope").status_code == 404
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "me@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: [1])
    assert client.post(f"/fortress/osm-monitor/api/backfill?area_id={theirs}").status_code == 404


def test_an_openstreetmap_failure_is_reported_as_that_not_as_the_collector_being_down(monkeypatch):
    import httpx
    monkeypatch.setenv("GEOINT_INGEST_CONTROL_URL", "http://ingest"); monkeypatch.setenv("GEOINT_INGEST_CONTROL_TOKEN", "t")
    t502 = httpx.MockTransport(lambda r: httpx.Response(502, json={"detail": "OpenStreetMap did not answer: overpass-api.de kept failing (HTTP 504) after 2 tries"}))
    with pytest.raises(cc.IngestionRefused) as e:
        cc.call("GET", "/osm/node/1/snapshot", transport=t502)
    assert e.value.status == 502 and "kept failing" in e.value.detail
    t500 = httpx.MockTransport(lambda r: httpx.Response(500, text="boom"))
    with pytest.raises(cc.IngestionUnavailable):
        cc.call("GET", "/feeds", transport=t500)


def test_health_carries_the_live_progress_of_a_running_check(client, monkeypatch):
    area("Arunachal Pradesh")
    monkeypatch.setattr(monitor_facts, "_cache", {"at": 0.0, "value": None})
    nowz = store.now().isoformat() + "Z"

    def fake(method, path, **kw):
        if path == "/feeds":
            return {"feeds": [{"feed": "osm_sync", "configured": True, "reason": None, "paused": False, "next_run": nowz, "last_success": nowz, "schedule": "x", "time_limit_s": 21600,
                               "last_run": {"status": "running", "started_at": nowz, "finished_at": None, "rows_in": 0, "error": None, "progress": "history of object 3 of 40", "progress_pct": 31.5, "stage": "fetch_changes"},
                               "active_request": {"request_id": None, "status": "running", "run_id": 9, "taken_at": nowz, "options": {}, "scheduled": True, "progress": "history of object 3 of 40", "progress_pct": 31.5, "stage": "fetch_changes"}}]}
        return {"runs": [], "dead_letters": []}
    monkeypatch.setattr(cc, "call", fake); monkeypatch.setattr(cc, "configured", lambda: True); monkeypatch.setattr(monitor_facts, "mail_configured", lambda: True)
    a = client.get("/fortress/osm-monitor/api/health").json()["collector"]["active"]
    assert a["pct"] == 31.5 and a["stage"] == "fetch_changes" and a["progress"].startswith("history of object 3") and a["scheduled"] is True


def test_a_chosen_date_range_filters_changes_changesets_editors_and_exports(client):
    a = area("Mine")
    old, mid, new = edit([a], 1, hours_ago=24 * 10, editor="old_ed"), edit([a], 2, hours_ago=24 * 5, editor="mid_ed"), edit([a], 3, hours_ago=2, editor="new_ed")
    old["changeset"], mid["changeset"], new["changeset"] = "10", "20", "30"
    store.store_edits([old, mid, new], 1)
    day = lambda h: (store.now() - timedelta(hours=h)).date().isoformat()
    api = "/fortress/osm-monitor/api"
    both = client.get(f"{api}/changes?date_from={day(24 * 6)}&date_to={day(24 * 4)}").json()
    assert [r["osm_id"] for r in both] == [2]                                                   # only the day in the middle
    assert {r["osm_id"] for r in client.get(f"{api}/changes?date_from={day(24 * 6)}").json()} == {2, 3}
    assert {r["osm_id"] for r in client.get(f"{api}/changes?date_to={day(24 * 6)}").json()} == {1}
    assert [r["changeset"] for r in client.get(f"{api}/changesets?days=0&date_from={day(24 * 6)}&date_to={day(24 * 4)}").json()] == ["20"]
    assert [r["editor"] for r in client.get(f"{api}/editors?days=0&date_from={day(24 * 6)}&date_to={day(24 * 4)}").json()] == ["mid_ed"]
    csv = client.get(f"{api}/export/csv?date_from={day(24 * 6)}&date_to={day(24 * 4)}").text
    assert "mid_ed" in csv and "old_ed" not in csv and "new_ed" not in csv
    assert len(client.get(f"{api}/changes.geojson?date_from={day(24 * 6)}&date_to={day(24 * 4)}").json()["features"]) == 1
    assert client.get(f"{api}/changes?date_from={day(1)}&date_to={day(24 * 3)}").status_code == 422          # start after end
    assert client.get(f"{api}/changes?date_from=yesterday").status_code == 422


def test_the_screen_loads_at_most_2000_changes_but_an_export_carries_every_one(client):
    a = area("Mine")
    store.store_edits([edit([a], i, name=f"N{i}") for i in range(1, 2301)], 1)
    api = "/fortress/osm-monitor/api"
    assert len(client.get(f"{api}/changes?limit=2000").json()) == 2000 and client.get(f"{api}/changes?limit=2001").status_code == 422
    csv = client.get(f"{api}/export/csv?limit=100000").text
    assert csv.count("\n") >= 2301                                                   # header + every edit
    assert len(client.get(f"{api}/changes.geojson?limit=100000").json()["features"]) == 2300


def test_changes_come_in_pages_in_the_order_asked_for_with_a_total(client):
    a = area("Mine")
    es = [edit([a], i, hours_ago=i, editor=f"ed{i % 3}", name=f"N{i:02d}", disp=float(i * 10) if i % 2 else None) for i in range(1, 8)]
    store.store_edits(es, 1)
    api = "/fortress/osm-monitor/api"
    ids = lambda q: [r["osm_id"] for r in client.get(f"{api}/changes?{q}").json()]
    assert ids("limit=3") == [1, 2, 3] and ids("limit=3&offset=3") == [4, 5, 6] and ids("limit=3&offset=6") == [7]                   # pages continue each other, newest first
    assert ids("sort=oldest&limit=2") == [7, 6]
    assert ids("sort=moved&limit=3") == [7, 5, 3]                                                                                    # the most moved first (70 m, 50 m, 30 m)
    assert ids("sort=object&limit=2") == [1, 2] and ids("sort=editor&limit=7")[0] in (3, 6)                                          # ed0 = 3 and 6
    assert client.get(f"{api}/changes/count").json() == {"total": 7} and client.get(f"{api}/changes/count?kind=Sensitive").json() == {"total": 0}
    assert client.get(f"{api}/changes/count?q=N03").json() == {"total": 1}
    assert client.get(f"{api}/changes?sort=sideways").status_code == 422


SHAPE = {"kind": "way", "osm_id": 5, "found": True, "version": 3, "timestamp": "2026-11-01T00:00:00Z", "user": "u", "changeset": "1", "tags": {"boundary": "administrative"}, "points": 3, "detail": "geom", "note": None,
         "features": [{"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[1, 2], [3, 4]]}, "properties": {"role": ""}}], "xml": "<osm/>", "xml_bytes": 6, "xml_cut": False}


def test_a_shape_is_read_from_openstreetmap_once_and_then_comes_from_the_database(client, monkeypatch):
    a = area("Mine")
    store.store_edits([edit([a], 5)], 1)
    calls = []
    monkeypatch.setattr(cc, "call", lambda m, p, **k: calls.append((m, p, k.get("params"))) or dict(SHAPE))
    api = "/fortress/osm-monitor/api/object/way/5/snapshot"
    # the first time: asked of the collector and kept under the version the answer reports
    first = client.get(f"{api}?at=2026-11-01T00:00:00Z&v=3").json()
    assert calls == [("GET", "/osm/way/5/snapshot", {"at": "2026-11-01T00:00:00Z", "v": 3})] and first["cached"] is False and first["xml"] == "<osm/>"
    # the second time (a different moment, the same version): from the database, no collector call
    again = client.get(f"{api}?at=2026-11-02T00:00:00Z&v=3").json()
    assert len(calls) == 1 and again["cached"] is True and again["features"] == SHAPE["features"] and again["tags"] == {"boundary": "administrative"} and again["xml"] == ""
    # another version is a different shape: asked again
    client.get(f"{api}?v=4"); assert len(calls) == 2
    assert store.shape_stats()["shapes"] == 1 and store.storage_stats()["edits"] == 1
    # a shape with nothing to draw, or one too large, is not kept
    assert store.shape_put("way", 9, 1, {"found": True, "features": []}) is False and store.shape_put("way", 9, 1, {"found": False, "features": [1]}) is False
    big = {**SHAPE, "features": [{"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[0, 0]] * 700_000}, "properties": {}}]}
    assert store.shape_put("way", 10, 1, big) is False


def test_after_a_check_the_shapes_of_its_sensitive_ways_are_kept_and_a_busy_server_stops_the_warm_up(client, monkeypatch):
    a = area("Mine")
    es = [edit([a], i, version=3, hits=["sensitive_tag"]) for i in (1, 2, 3, 4)]
    for e in es:
        e["type"] = "way"
    es.append({**edit([a], 9, version=2, hits=[]), "type": "way"})                       # not sensitive: not warmed
    store.store_edits(es, 7)
    asked = []

    def fake(m, p, **k):
        asked.append((p, k["params"]["at"]))
        return {**SHAPE, "osm_id": int(p.split("/")[3]), "version": 2 if asked and len(asked) % 2 == 1 else 3}
    monkeypatch.setattr(cc, "call", fake)
    kept = service.warm_shapes(7)
    assert kept == 8 and len(asked) == 8 and all(p.startswith("/osm/way/") for p, _ in asked) and not any("/9/" in p for p, _ in asked)     # before and after, for the four sensitive ones
    assert store.shape_get("way", 1, 2) and store.shape_get("way", 1, 3) and store.shape_get("way", 9, 2) is None
    assert service.warm_shapes(7) == 0 and len(asked) == 8                                  # already kept: nothing is asked again
    busy = []
    monkeypatch.setattr(cc, "call", lambda m, p, **k: busy.append(p) or (_ for _ in ()).throw(cc.IngestionRefused(502, "at capacity")))
    store.store_edits([{**edit([a], 20 + i, version=3, hits=["sensitive_tag"]), "type": "way"} for i in range(5)], 8)
    assert service.warm_shapes(8) == 0 and len(busy) == 3                                   # three failures in a row and it stops: the next check tries again
    assert service._seconds_before("2026-11-24T10:00:05Z") == "2026-11-24T10:00:04Z"


def test_a_border_region_gets_its_outline_and_box_from_the_database_once_read(client, monkeypatch):
    from fortress.modules.osm.application import service
    monkeypatch.setattr(cc, "configured", lambda: False)                                           # no background read in the test
    a = store.add_area("Border", "relation", None, 2713465, None, "admin")
    assert service.with_outlines([a])[0]["bbox"] is None                                           # not read yet: the area is still listed
    store.outline_put(2713465, {"bbox": [32.0, 78.0, 36.0, 80.0], "geometry": {"type": "MultiLineString", "coordinates": [[[78, 32], [80, 36]]]}})
    got = service.with_outlines([a])[0]
    assert got["bbox"] == [32.0, 78.0, 36.0, 80.0] and got["geometry"]["type"] == "MultiLineString"
