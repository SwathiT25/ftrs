"""OSM add-on: rules, areas, ingest, grouped alerts, the internal token, and the person-facing routes (real temporary operations database)."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from geoint.modules.medium_resolution.store import schema
from geoint.sdk import scope
from fortress.modules.osm.api import internal as internal_api, routes as user_api
from fortress.modules.osm.application import service
from fortress.modules.osm.domain import areas as dom, rules
from fortress.modules.osm.infrastructure import ingest_client, store

SQUARE = {"type": "Polygon", "coordinates": [[[78.0, 30.0], [78.0, 31.0], [79.0, 31.0], [79.0, 30.0], [78.0, 30.0]]]}
TOKEN = "collector-secret"


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    monkeypatch.setenv("GEOINT_INGEST_TOKEN", TOKEN)
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    monkeypatch.setattr(store, "_ready", False)
    store.ensure_schema()
    return db


@pytest.fixture()
def sent(monkeypatch):
    """Replace the two alert-service calls that need the alert database / SMTP; record what would be raised and sent."""
    log = {"alerts": [], "mails": [], "delivery": []}
    seen: set[str] = set()

    def create(**kw):
        created = kw["key"] not in seen
        seen.add(kw["key"])
        if created:
            log["alerts"].append(kw)
        return len(seen), created
    monkeypatch.setattr(service.alerts, "create_osm_alert_record", create)
    monkeypatch.setattr(service.alerts, "send_notice_email", lambda s, b, h=None: (log["mails"].append((s, b, h)) or (True, "")))
    monkeypatch.setattr(service.alerts, "update_fortress_alert_delivery", lambda key, **kw: log["delivery"].append((key, kw)))
    return log


def _ts(hours_ago=1):
    return (store.now() - timedelta(hours=hours_ago)).isoformat() + "Z"


def edit(i=1, version=2, changes=None, disp=None, editor="bob", areas=("A",), run_id=7, hours_ago=1, quiet=False):
    ch = changes if changes is not None else [{"op": "CHANGED", "key": "name", "old": "x", "new": "y"}]
    return {"key": f"osm:node:{i}:v{version}:{','.join(areas)}", "payload": {
        "type": "node", "osm_id": i, "version": version, "ts": _ts(hours_ago), "editor": editor, "uid": "9", "changeset": "5", "comment": "c", "name": "N", "lat": 30.5, "lon": 78.5,
        "tag_changes": "CHANGED name: 'x' -> 'y'", "changes": ch, "displacement_m": disp, "area_ids": list(areas), "run_id": run_id, "quiet": quiet}}


# ------------------------------------------------------------------ rules (pure)
def test_rules_sensitive_tags_displacement_and_bulk():
    assert rules.evaluate({"changes": [{"key": "name:zh"}]}) == [rules.RULE_SENSITIVE]
    assert rules.evaluate({"changes": [{"key": "ISO3166-1:alpha2"}, {"key": "highway"}]}) == [rules.RULE_SENSITIVE]
    assert rules.evaluate({"changes": [{"key": "highway"}, {"key": "surface"}]}) == []
    assert rules.evaluate({"changes": [], "displacement_m": 250}) == [rules.RULE_DISPLACEMENT] and rules.evaluate({"changes": [], "displacement_m": 150}) == []
    assert rules.evaluate({"changes": [], "displacement_m": None}) == []                      # a way/relation never trips displacement
    assert rules.bulk_editors([{"editor": "a"}] * 20 + [{"editor": "b"}] * 19) == {"a": 20}


def test_clean_edit_rejects_garbage_and_trims_the_rest():
    with pytest.raises(rules.BadEdit): rules.clean_edit({"type": "planet", "osm_id": 1, "version": 1, "ts": "2026-11-21T00:00:00Z"})
    with pytest.raises(rules.BadEdit): rules.clean_edit({"type": "node", "osm_id": 1, "version": 1, "ts": "2026-11-21T00:00:00Z", "lat": 123})
    with pytest.raises(rules.BadEdit): rules.clean_edit({"type": "node"})
    e = rules.clean_edit(edit()["payload"])
    assert e["hits"] == [rules.RULE_SENSITIVE] and e["osm_id"] == 1


# ------------------------------------------------------------------ areas
def test_area_checks_shape_limits_and_relation_ids(monkeypatch):
    geom, facts = dom.check_shape(SQUARE)
    assert facts["area_km2"] > 1000 and dom.bbox_snwe(geom) == [30.0, 78.0, 31.0, 79.0]
    with pytest.raises(dom.AreaError, match="smallest"): dom.check_shape({"type": "Polygon", "coordinates": [[[0, 0], [0, 0.0001], [0.0001, 0.0001], [0, 0]]]})
    monkeypatch.setenv("FORTRESS_OSM_MAX_AREA_KM2", "100")
    with pytest.raises(dom.AreaError, match="largest"): dom.check_shape(SQUARE)
    with pytest.raises(dom.AreaError): dom.check_shape({"type": "Point", "coordinates": [1, 1]})
    assert dom.check_relation("2027346") == 2027346
    with pytest.raises(dom.AreaError): dom.check_relation("abc")


def test_areas_crud_and_the_collector_only_sees_active_ones(ops):
    a = store.add_area("Border A", "polygon", SQUARE, None, [30.0, 78.0, 31.0, 79.0], "user:u1")
    r = store.add_area("Arunachal", "relation", None, 2027346, None, "user:admin")
    assert {x["area_id"] for x in service.areas_for_collector()} == {a["area_id"], r["area_id"]}
    store.set_area(a["area_id"], active=False)
    got = service.areas_for_collector()
    assert [x["area_id"] for x in got] == [r["area_id"]] and got[0]["relation_id"] == 2027346
    assert [x["area_id"] for x in store.list_areas(only_created_by="user:u1")] == [a["area_id"]]
    assert store.delete_area(a["area_id"]) and not store.delete_area(a["area_id"]) and store.get_area(a["area_id"]) is None


# ------------------------------------------------------------------ ingest + alerts
def test_ingest_is_idempotent_links_areas_and_drops_bad_or_unknown_units(ops):
    a = store.add_area("A", "polygon", SQUARE, None, [30, 78, 31, 79], "u")
    u = edit(areas=(a["area_id"],))
    bad = {"key": "k", "payload": {"type": "node"}}
    nowhere = edit(i=2, areas=("gone",))
    r = service.ingest_events([u, bad, nowhere])
    assert r["accepted"] == 1 and r["new"] == 1 and {x["key"] for x in r["rejected"]} == {"k", nowhere["key"]}
    assert service.ingest_events([u])["new"] == 0                                              # same edit again: no duplicate row
    both = store.add_area("B", "polygon", SQUARE, None, [30, 78, 31, 79], "u")
    assert service.ingest_events([edit(areas=(a["area_id"], both["area_id"]))])["new"] == 0   # a new area re-sends an old edit: only the link is new
    ch = store.query_changes(None, None, "All", "", 0, 10)
    assert len(ch) == 1 and ch[0]["areas"] in ("A, B", "B, A") and ch[0]["sensitive"] and ch[0]["url"].endswith("/node/1")
    assert store.query_changes(None, both["area_id"], "Sensitive", "", 0, 10) and not store.query_changes(None, None, "ADDED", "", 0, 10)
    assert store.query_changes([], None, "All", "", 0, 10) == []                               # a person with no areas sees nothing


def _status(run_id=7, quiet=False, areas=None, failures=None):
    return {"run_id": run_id, "changes": 3, "quiet": quiet, "since": "2026-11-21T00:00:00+00:00", "areas": areas or [], "failures": failures or []}


def test_close_run_raises_one_alert_per_area_and_rule_and_one_email_and_never_twice(ops, sent):
    a = store.add_area("Arunachal", "polygon", SQUARE, None, [30, 78, 31, 79], "u")
    aid = a["area_id"]
    units = [edit(1, changes=[{"op": "CHANGED", "key": "name", "old": "a", "new": "b"}], areas=(aid,)),
             edit(2, changes=[{"op": "ADDED", "key": "admin_level", "old": None, "new": "3"}], areas=(aid,)),
             edit(3, changes=[{"op": "ADDED", "key": "highway", "old": None, "new": "road"}], disp=900.0, areas=(aid,)),
             edit(4, changes=[], areas=(aid,), hours_ago=100)]                                   # old edit: stored, never alerted
    service.ingest_events(units)
    out = service.close_run(_status(areas=[{"area_id": aid, "ok": True, "found": 4, "error": ""}]))
    keys = sorted(x["key"] for x in sent["alerts"])
    assert keys == [f"osm:7:{aid}:displacement", f"osm:7:{aid}:sensitive_tag"] and out["alerts"] == 2 and out["status"] == "ok"
    titles = {x["key"].rsplit(":", 1)[1]: x["title"] for x in sent["alerts"]}
    assert titles["sensitive_tag"] == "OSM · Arunachal · 2 sensitive tag changes" and "1 object moved over 200 m" in titles["displacement"]
    assert len(sent["mails"]) == 1 and "https://www.openstreetmap.org/node/1" in sent["mails"][0][1]                # ONE mail for the run, with links
    assert all(d[1]["email_sent"] for d in sent["delivery"])
    again = service.close_run(_status(areas=[{"area_id": aid, "ok": True, "found": 4, "error": ""}]))
    assert again["alerts"] == 0 and len(sent["mails"]) == 1                                          # the same run delivered twice raises nothing new


def test_bulk_edits_alert_and_a_quiet_backfill_raises_nothing(ops, sent):
    a = store.add_area("A", "polygon", SQUARE, None, [30, 78, 31, 79], "u"); aid = a["area_id"]
    service.ingest_events([edit(i, changes=[{"op": "ADDED", "key": "highway", "old": None, "new": "x"}], editor="bot", areas=(aid,), run_id=8) for i in range(1, 21)])
    out = service.close_run(_status(8, areas=[{"area_id": aid, "ok": True, "found": 20, "error": ""}]))
    assert [x["key"] for x in sent["alerts"]] == [f"osm:8:{aid}:bulk_edit"] and out["alerts"] == 1
    sent["alerts"].clear()
    service.ingest_events([edit(i + 100, areas=(aid,), run_id=9, quiet=True) for i in range(5)])
    q = service.close_run(_status(9, quiet=True, areas=[{"area_id": aid, "ok": True, "found": 5, "error": ""}]))
    assert q["alerts"] == 0 and not sent["alerts"] and store.last_runs(1)[0]["quiet"] is True


def test_a_failed_or_partial_run_alerts_that_the_monitor_has_a_problem(ops, sent):
    a = store.add_area("A", "polygon", SQUARE, None, [30, 78, 31, 79], "u"); aid = a["area_id"]
    r = service.close_run(_status(11, areas=[{"area_id": aid, "ok": False, "found": 0, "error": "boom"}], failures=[f"{aid}: boom"]))
    assert r["status"] == "failed" and sent["alerts"][0]["key"] == "osm:11:pipeline" and "all areas failed" in sent["alerts"][0]["title"]
    assert "boom" in sent["mails"][0][1]


def test_email_failure_is_recorded_and_does_not_break_the_run(ops, sent, monkeypatch):
    a = store.add_area("A", "polygon", SQUARE, None, [30, 78, 31, 79], "u"); aid = a["area_id"]
    monkeypatch.setattr(service.alerts, "send_notice_email", lambda *x, **k: (False, "SMTP host or from/to email address not configured"))
    service.ingest_events([edit(areas=(aid,), run_id=12)])
    out = service.close_run(_status(12, areas=[{"area_id": aid, "ok": True, "found": 1, "error": ""}]))
    assert out["alerts"] == 1 and out["emailed"] is False and "SMTP" in out["email_error"] and sent["delivery"][0][1]["email_sent"] is False


# ------------------------------------------------------------------ internal routes: the token is the only door
def _internal_client():
    app = FastAPI(); app.include_router(internal_api.router)
    return TestClient(app)


def test_internal_routes_demand_the_collector_token_and_fail_closed(ops, monkeypatch):
    c = _internal_client(); H = {"authorization": f"Bearer {TOKEN}"}
    for method, path in (("get", "/internal/v1/osm/watch-areas"), ("post", "/internal/v1/ingest/osm-events"), ("post", "/internal/v1/ingest/osm-status")):
        assert getattr(c, method)(path).status_code == 401
        assert getattr(c, method)(path, headers={"authorization": "Bearer wrong"}).status_code == 401
    store.add_area("A", "relation", None, 5, None, "u")
    assert c.get("/internal/v1/osm/watch-areas", headers=H).json()["areas"][0]["relation_id"] == 5
    assert c.post("/internal/v1/ingest/osm-events", headers=H, json={"units": []}).json()["accepted"] == 0
    assert c.post("/internal/v1/ingest/osm-events", headers=H, json={"units": [{}] * 501}).status_code == 422
    monkeypatch.delenv("GEOINT_INGEST_TOKEN")
    assert c.get("/internal/v1/osm/watch-areas", headers=H).status_code == 401 and c.get("/internal/v1/osm/watch-areas", headers={"authorization": "Bearer "}).status_code == 401


# ------------------------------------------------------------------ person-facing routes
def _user_client(limited_actor=None):
    app = FastAPI(); app.include_router(user_api.router)
    if limited_actor:
        s = scope.Scope(actor=limited_actor, locations=frozenset({1}), enforcing=True)
        @app.middleware("http")
        async def _scope(request, call_next):
            tok = scope.set_scope(s)
            try:
                return await call_next(request)
            finally:
                scope.reset_scope(tok)
    return TestClient(app)


def test_a_person_adds_an_area_by_shape_or_relation_and_a_limited_person_sees_only_their_own(ops, monkeypatch):
    monkeypatch.setattr(user_api, "_confirm_password", lambda p: None)
    admin, limited = _user_client(), _user_client("user:u1")
    assert admin.post("/fortress/osm/areas", json={"name": "Border", "geometry": SQUARE}).status_code == 201
    assert admin.post("/fortress/osm/areas", json={"name": "Rel", "relation_id": 2713465}).json()["kind"] == "relation"
    assert admin.post("/fortress/osm/areas", json={"name": "Both", "geometry": SQUARE, "relation_id": 1}).status_code == 422
    assert admin.post("/fortress/osm/areas", json={"name": "None"}).status_code == 422
    mine = limited.post("/fortress/osm/areas", json={"name": "Mine", "geometry": SQUARE}).json()
    assert [a["name"] for a in limited.get("/fortress/osm/areas").json()["areas"]] == ["Mine"]
    assert len(admin.get("/fortress/osm/areas").json()["areas"]) == 3
    other = [a for a in admin.get("/fortress/osm/areas").json()["areas"] if a["name"] == "Border"][0]["area_id"]
    assert limited.delete(f"/fortress/osm/areas/{other}").status_code == 404
    assert limited.patch(f"/fortress/osm/areas/{mine['area_id']}", json={"active": False}).json()["active"] is False
    assert limited.delete(f"/fortress/osm/areas/{mine['area_id']}").json() == {"deleted": True}


def test_area_limit_per_limited_person_and_shape_check_endpoint(ops, monkeypatch):
    monkeypatch.setattr(user_api, "_confirm_password", lambda p: None); monkeypatch.setenv("FORTRESS_OSM_MAX_AREAS_PER_PERSON", "1")
    limited = _user_client("user:u1")
    assert limited.post("/fortress/osm/areas", json={"name": "One", "geometry": SQUARE}).status_code == 201
    r = limited.post("/fortress/osm/areas", json={"name": "Two", "geometry": SQUARE}); assert r.status_code == 409 and r.json()["detail"]["code"] == "area_limit"
    assert _user_client().post("/fortress/osm/areas/check", json={"geometry": SQUARE}).json()["facts"]["area_km2"] > 1000
    assert _user_client().post("/fortress/osm/areas/check", json={"geometry": {"type": "Point", "coordinates": [1, 1]}}).status_code == 422


def test_collector_client_talks_to_the_control_api_with_the_token(monkeypatch):
    import httpx
    monkeypatch.setenv("GEOINT_INGEST_CONTROL_URL", "http://ingest:8780"); monkeypatch.setenv("GEOINT_INGEST_CONTROL_TOKEN", "t")
    seen = []
    def h(req):
        seen.append((req.method, req.url.path, dict(req.url.params), req.headers["authorization"]))
        return httpx.Response(200, json={"feeds": {"osm_sync": {"configured": True}}} if req.url.path == "/health/ready" else {"queued": True})
    t = httpx.MockTransport(h)
    assert ingest_client.health(transport=t) == {"configured": True} and ingest_client.run_now(transport=t) == {"queued": True}
    ingest_client.backfill(30, True, transport=t)
    assert seen[-1] == ("POST", "/feeds/osm_sync/backfill", {"days": "30", "quiet": "true"}, "Bearer t")
    with pytest.raises(ingest_client.CollectorUnavailable, match="refused"): ingest_client.health(transport=httpx.MockTransport(lambda r: httpx.Response(401)))


# --------------------------------------------------------------------------------------------------------- managed areas (places + regions)
def _place(lid, name, active=True, source="ui", geom=SQUARE, as_feature=False):
    from datetime import datetime
    now = datetime(2026, 11, 1)
    body = json.dumps({"type": "Feature", "properties": {}, "geometry": geom} if as_feature else geom)

    def w(c):
        c.execute("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (?,?,?,?,?,?,?)", [lid, f"k{lid}", name, active, source, now, now])
        c.execute("INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, "
                  "square_mode, source, effective_from_utc, active, created_at) VALUES (?,?,1,30,78,3000,'circle','{}','{}',?,'bounding','ui',?,TRUE,?)", [f"a{lid}", lid, body, now, now])
    schema.with_ops_write(w)


@pytest.fixture()
def managed(ops, monkeypatch):
    monkeypatch.setattr(service, "_last_sync", 0.0)
    monkeypatch.delenv("FORTRESS_OSM_DEFAULT_RELATIONS", raising=False)
    monkeypatch.delenv("FORTRESS_OSM_WATCH_PLACES", raising=False)
    return ops


def test_every_monitored_place_becomes_a_watched_area_but_border_blocks_never_do(managed):
    _place(1, "Alpha"); _place(2, "Beta", as_feature=True); _place(3, "Gamma", active=False); _place(1000000001, "Block", source="border"); _place(4, "Broken", geom={})
    out = service.sync_managed_areas(force=True)
    assert out["places"] == {"added": 3, "updated": 0, "removed": 0}
    by = {a["name"]: a for a in store.list_areas()}
    assert set(by) == {"Alpha", "Beta", "Gamma"}                                          # the block and the place without a usable shape are left out
    assert by["Alpha"]["origin"] == "place" and by["Alpha"]["area_id"] == "p1" and by["Alpha"]["created_by"] == "system:place"
    assert by["Beta"]["geometry"]["type"] == "Polygon" and by["Beta"]["bbox"] == [30.0, 78.0, 31.0, 79.0]
    assert by["Gamma"]["active"] is False                                                 # a place switched off for scans is not watched either
    assert [a["name"] for a in service.areas_for_collector()] == ["Alpha", "Beta"]        # the collector reads only the active ones, with their shapes


def test_syncing_again_changes_nothing_and_keeps_an_administrators_pause(managed):
    _place(1, "Alpha"); _place(2, "Beta")
    service.sync_managed_areas(force=True)
    store.set_area("p2", active=False)                                                    # an administrator pauses Beta
    again = service.sync_managed_areas(force=True)
    assert again["places"] == {"added": 0, "updated": 0, "removed": 0}
    assert {a["name"]: a["active"] for a in store.list_areas()} == {"Alpha": True, "Beta": False}


def test_a_renamed_place_follows_and_a_removed_place_leaves_with_its_links(managed):
    _place(1, "Alpha"); _place(2, "Beta")
    service.sync_managed_areas(force=True)
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_locations SET location_name = 'Alpha North' WHERE location_id = 1"))
    schema.with_ops_write(lambda c: c.execute("DELETE FROM monitoring_location_aois WHERE location_id = 2"))
    out = service.sync_managed_areas(force=True)
    assert out["places"] == {"added": 0, "updated": 1, "removed": 1}
    assert [(a["area_id"], a["name"]) for a in store.list_areas()] == [("p1", "Alpha North")]


def test_a_place_switched_off_later_is_switched_off_here_and_not_back_on_by_itself(managed):
    _place(1, "Alpha")
    service.sync_managed_areas(force=True)
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_locations SET active = FALSE WHERE location_id = 1"))
    service.sync_managed_areas(force=True)
    assert store.get_area("p1")["active"] is False
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_locations SET active = TRUE WHERE location_id = 1"))
    service.sync_managed_areas(force=True)
    assert store.get_area("p1")["active"] is False                                        # reactivating is an explicit choice on the OSM page


def test_configured_regions_are_watched_as_relations_and_bad_entries_are_ignored(managed, monkeypatch):
    monkeypatch.setenv("FORTRESS_OSM_DEFAULT_RELATIONS", "Arunachal Pradesh=2027346, Aksai Chin=2713465 ,broken,=,Nothing=abc, 99")
    assert service.default_regions() == {"2027346": ("Arunachal Pradesh", 2027346), "2713465": ("Aksai Chin", 2713465), "99": ("OSM relation 99", 99)}
    out = service.sync_managed_areas(force=True)
    assert out["regions"]["added"] == 3
    by = {a["name"]: a for a in service.areas_for_collector()}
    assert by["Arunachal Pradesh"]["relation_id"] == 2027346 and by["Arunachal Pradesh"]["geometry"] is None
    monkeypatch.setenv("FORTRESS_OSM_DEFAULT_RELATIONS", "Aksai Chin=2713465")           # a region taken out of the setting is taken out of the watch list
    assert service.sync_managed_areas(force=True)["regions"] == {"added": 0, "updated": 0, "removed": 2}


def test_places_can_be_switched_off_as_a_whole_and_people_areas_are_never_touched(managed, monkeypatch):
    _place(1, "Alpha")
    mine = store.add_area("Mine", "polygon", SQUARE, None, dom.bbox_snwe(SQUARE), "user:me")
    service.sync_managed_areas(force=True)
    assert {a["name"] for a in store.list_areas()} == {"Alpha", "Mine"}
    monkeypatch.setenv("FORTRESS_OSM_WATCH_PLACES", "off")
    service.sync_managed_areas(force=True)
    assert [a["name"] for a in store.list_areas()] == ["Mine"] and store.get_area(mine["area_id"])["origin"] == "user"


def test_the_sync_is_throttled_so_a_busy_page_does_not_hammer_the_database(managed, monkeypatch):
    _place(1, "Alpha")
    assert service.sync_managed_areas()["places"]["added"] == 1
    _place(2, "Beta")
    assert service.sync_managed_areas() == {"skipped": True}                              # within a minute: skipped
    assert service.sync_managed_areas(force=True)["places"]["added"] == 1


def test_managed_areas_can_be_paused_but_not_renamed_or_deleted_through_the_routes(managed, monkeypatch):
    _place(1, "Alpha")
    app = FastAPI(); app.include_router(user_api.router)
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "admin@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: None)
    c = TestClient(app)
    listed = c.get("/fortress/osm/areas").json()["areas"]                                  # opening the page already shows the places
    assert [(a["name"], a["origin"]) for a in listed] == [("Alpha", "place")]
    assert c.delete("/fortress/osm/areas/p1").status_code == 409
    assert c.patch("/fortress/osm/areas/p1", json={"name": "Other"}).status_code == 409
    assert c.patch("/fortress/osm/areas/p1", json={"active": False}).json()["active"] is False
    assert store.get_area("p1") is not None


def test_each_area_remembers_when_it_was_last_read_what_that_found_and_why_it_failed(ops, sent):
    a = store.add_area("A", "polygon", SQUARE, None, dom.bbox_snwe(SQUARE), "user:me")["area_id"]
    b = store.add_area("B", "polygon", SQUARE, None, dom.bbox_snwe(SQUARE), "user:me")["area_id"]
    c = store.add_area("C", "polygon", SQUARE, None, dom.bbox_snwe(SQUARE), "user:me")["area_id"]
    assert all(x["last_read"] is None and x["last_found"] is None for x in store.list_areas())          # never read: the page says so, not "0 changes"
    service.close_run({"run_id": 1, "quiet": True, "areas": [{"area_id": a, "ok": True, "found": 57, "error": ""}, {"area_id": b, "ok": False, "found": 0, "error": "Overpass timed out"}], "failures": ["B: Overpass timed out"], "changes": 0})
    by = {x["name"]: x for x in store.list_areas()}
    assert by["A"]["last_found"] == 57 and by["A"]["last_read"].endswith("Z") and by["A"]["last_error"] is None
    assert by["B"]["last_read"] is None and by["B"]["last_error"] == "Overpass timed out"
    assert by["C"]["last_read"] is None and by["C"]["last_error"] is None                                  # not part of that run
    service.close_run({"run_id": 2, "quiet": True, "read_at": "2026-11-25T04:20:00Z", "areas": [{"area_id": b, "ok": True, "found": 0, "error": ""}], "failures": [], "changes": 0})
    assert store.get_area(b)["last_error"] is None and store.get_area(b)["last_found"] == 0               # a later good read clears the error; "0 found" is a real answer now
    assert store.get_area(b)["last_read"] == "2026-11-25T04:20:00Z"
    collector_areas = {x["area_id"]: x for x in service.areas_for_collector()}
    assert collector_areas[b]["last_read"] == "2026-11-25T04:20:00Z" and collector_areas[c]["last_read"] is None


def test_ingest_events_double_verifies_coordinates_and_user_sees_owned_places(ops, monkeypatch):
    from fortress.modules.osm.api import routes
    from fortress.modules.osm.application import service
    from geoint.sdk import scope
    poly = {"type": "Polygon", "coordinates": [[[78.0, 34.0], [79.0, 34.0], [79.0, 35.0], [78.0, 35.0], [78.0, 34.0]]]}
    a = store.add_area("Aksai", "polygon", poly, None, [34.0, 78.0, 35.0, 79.0], "admin")
    aid = a["area_id"]
    out = service.ingest_events([
        {"key": "in", "payload": {"run_id": 10, "area_ids": [aid], "type": "node", "osm_id": 101, "version": 1, "ts": "2026-11-25T01:00:00Z", "lat": 34.5, "lon": 78.5, "tag_changes": "ADDED x=1", "changes": []}},
        {"key": "out", "payload": {"run_id": 10, "area_ids": [aid], "type": "node", "osm_id": 102, "version": 1, "ts": "2026-11-25T01:00:00Z", "lat": 31.0, "lon": 75.0, "tag_changes": "ADDED x=1", "changes": []}},
    ])
    assert out["accepted"] == 1 and len(out["rejected"]) == 1
    assert "outside watched area" in out["rejected"][0]["reason"]
    store.sync_managed("place", {"42": {"name": "User Place", "kind": "polygon", "geometry": poly, "relation_id": None, "bbox": [34.0, 78.0, 35.0, 79.0], "active": True}})
    monkeypatch.setattr(scope, "current_actor", lambda *a, **k: "alice@x")
    monkeypatch.setattr(scope, "visible_locations", lambda *a, **k: [42])
    monkeypatch.setattr(service, "sync_managed_areas", lambda force=False: {})
    mine = routes.list_areas()["areas"]
    assert [x["name"] for x in mine] == ["User Place"]
