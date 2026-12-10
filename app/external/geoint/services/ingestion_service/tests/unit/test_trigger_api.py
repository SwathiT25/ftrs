"""The one trigger API every feed shares: catalog, validated options, one run at a time, run ids, cancel, time limit, dry run, dead-letter retry."""
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from ingestion_service import feeds as feeds_mod
from ingestion_service.api.app import create_app
from ingestion_service.platform.config import load_settings
from ingestion_service.platform.errors import DeliveryError
from ingestion_service.runner import options as opt
from ingestion_service.runner.feed import RunContext, RunStopped, Stage, run_feed
from ingestion_service.runner.ledger import Ledger

H = {"authorization": "Bearer tok"}


def settings(**extra):
    return load_settings({"INGEST_LEDGER_PATH": ":memory:", "INGEST_CONTROL_TOKEN": "tok", "INGEST_DELIVERY_BASE_URL": "http://backend:8765", "INGEST_DELIVERY_TOKEN": "d", **extra})


def client():
    led = Ledger(":memory:")
    return TestClient(create_app(settings(), led)), led


def test_catalog_lists_every_feed_with_options_schedule_and_state():
    c, led = client()
    body = c.get("/feeds", headers=H).json()["feeds"]
    names = [f["feed"] for f in body]
    assert "osm_sync" in names and "nightlight" in names
    osm = next(f for f in body if f["feed"] == "osm_sync")
    assert osm["configured"] and osm["next_run"] == "due now" and osm["last_run"] is None
    assert set(osm["options"]) >= {"quiet", "dry_run", "hours"} and osm["time_limit_s"] > 0
    assert c.get("/feeds").status_code == 401


def test_trigger_validates_options_and_returns_a_run_id_that_can_be_polled():
    c, led = client()
    assert c.post("/feeds/osm_sync/run", headers=H, json={"options": {"nope": 1}}).status_code == 422
    assert c.post("/feeds/osm_sync/run", headers=H, json={"options": {"hours": -3}}).status_code == 422
    assert c.post("/feeds/osm_sync/run", headers=H, json={"options": {"quiet": "yes"}}).status_code == 422
    r = c.post("/feeds/osm_sync/run", headers=H, json={"options": {"quiet": True, "dry_run": True}})
    assert r.status_code == 202 and r.json()["state"] == "queued" and r.json()["options"] == {"quiet": True, "dry_run": True}
    rid = r.json()["request_id"]
    # one at a time: a second trigger returns the first
    again = c.post("/feeds/osm_sync/run", headers=H, json={}).json()
    assert again["request_id"] == rid and again["already_active"] is True
    # the feed's loop takes it, runs, and links the run
    got = led.take_run_request("osm_sync")
    assert got["request_id"] == rid and got["options"] == {"quiet": True, "dry_run": True}
    assert c.get(f"/requests/{rid}", headers=H).json()["state"] == "running"
    run = run_feed(type("F", (), {"name": "osm_sync", "stages": lambda self: [Stage("one", lambda ctx: setattr(ctx, "rows_in", 7))]})(), led, options=got["options"], request_id=rid)
    done = c.get(f"/requests/{rid}", headers=H).json()
    assert done["state"] == "ok" and done["run"]["run_id"] == run.run_id and done["run"]["rows_in"] == 7
    assert c.get(f"/runs/{run.run_id}", headers=H).json()["stages"][0]["stage"] == "one"
    assert c.get("/requests/999", headers=H).status_code == 404 and c.get("/runs/999", headers=H).status_code == 404
    # after it finished, a new trigger is accepted
    assert c.post("/feeds/osm_sync/run", headers=H, json={}).json()["already_active"] is False


def test_a_queued_request_can_be_cancelled_and_a_unconfigured_feed_refuses():
    c, led = client()
    rid = c.post("/feeds/osm_sync/run", headers=H, json={}).json()["request_id"]
    assert c.post(f"/requests/{rid}/cancel", headers=H).json() == {"result": "cancelled"}
    assert led.take_request("osm_sync") is None
    nolink = TestClient(create_app(load_settings({"INGEST_LEDGER_PATH": ":memory:", "INGEST_CONTROL_TOKEN": "tok"}), Ledger(":memory:")))
    r = nolink.post("/feeds/osm_sync/run", headers=H, json={})
    assert r.status_code == 409 and "INGEST_DELIVERY_BASE_URL" in r.json()["detail"]


def test_cancel_stops_a_running_run_between_stages_and_inside_a_long_stage():
    led = Ledger(":memory:")
    seen = []

    class F:
        name = "x"
        def stages(self):
            def first(ctx):
                seen.append("first")
                led.cancel_run(ctx.run_id)                      # someone presses cancel while the run is going
            def long(ctx):
                for i in range(5):
                    ctx.check(); seen.append(i)
            def last(ctx): seen.append("last")
            return [Stage("first", first), Stage("long", long), Stage("last", last)]
    r = run_feed(F(), led)
    assert r.status == "cancelled" and seen == ["first"] and [s["status"] for s in r.stages] == ["ok", "skipped", "skipped"]

    class G:
        name = "y"
        def stages(self):
            def long(ctx):
                for i in range(5):
                    if i == 2:
                        led.cancel_run(ctx.run_id)
                    ctx.check(); seen.append(("g", i))
            return [Stage("long", long)]
    seen.clear()
    r2 = run_feed(G(), led)
    assert r2.status == "cancelled" and seen == [("g", 0), ("g", 1)] and r2.stages[0]["status"] == "stopped"
    assert led.cancel_run(r2.run_id) == "cancelled" and led.cancel_run(12345) == "unknown"


def test_time_limit_ends_the_run_failed_and_says_why():
    led = Ledger(":memory:")

    class F:
        name = "slow"
        time_limit_s = 0.05
        def stages(self):
            def a(ctx): time.sleep(0.1)
            def b(ctx): raise AssertionError("must not run after the time limit")
            return [Stage("a", a), Stage("b", b)]
    r = run_feed(F(), led)
    assert r.status == "failed" and "time limit" in r.error and r.stages[1]["status"] == "skipped"


def test_options_validation_messages_are_plain():
    spec = opt.spec_for({"places": {"type": "int_list"}, "day": {"type": "date"}, "mode": {"type": "str", "choices": ["a", "b"]}})
    assert opt.validate(spec, {"places": [1, 2], "day": "2026-11-20", "mode": "a", "hours": 5}) == {"places": [1, 2], "day": "2026-11-20", "mode": "a", "hours": 5.0}
    for bad in ({"places": [1, "x"]}, {"day": "20-11"}, {"mode": "c"}, {"hours": 0}, {"hours": 99999}, {"zzz": 1}):
        with pytest.raises(ValueError):
            opt.validate(spec, bad)


def test_dead_letters_can_be_retried_through_the_api(monkeypatch):
    c, led = client()
    led.dead_letter("osm_sync:status", "osm-status:3", {"run_id": 3}, "HTTP 500", 5)
    sent = []

    class Ok:
        def send(self, units): sent.extend(units)

    class Bad:
        def send(self, units): raise DeliveryError("backend down")
    monkeypatch.setattr("ingestion_service.api.app.sinks_of", lambda name, s: {"osm_sync:status": Bad()})
    assert c.post("/dead-letters/1/retry", headers=H).status_code == 502 and led.dead_letters()
    monkeypatch.setattr("ingestion_service.api.app.sinks_of", lambda name, s: {"osm_sync:status": Ok()})
    assert c.post("/dead-letters/1/retry", headers=H).json() == {"result": "delivered"}
    assert sent == [{"key": "osm-status:3", "payload": {"run_id": 3}}] and led.dead_letters() == [] and led.is_delivered("osm_sync:status", "osm-status:3")
    assert c.post("/dead-letters/1/retry", headers=H).json() == {"result": "already resolved"} and c.post("/dead-letters/99/retry", headers=H).status_code == 404


def test_dry_run_delivers_nothing(monkeypatch):
    from ingestion_service.workers import osm_sync
    sent = []

    class Sink:
        def send(self, units): sent.extend(units)

    class Areas:
        def areas(self): return [{"area_id": "a", "name": "A", "relation_id": None, "geometry": None, "bbox": [0, 0, 1, 1]}]

    class Src:
        def fetch_changes(self, areas, since, cutoff=None):
            return [{"type": "node", "osm_id": 1, "version": 2, "ts": "2026-11-21T00:00:00Z", "editor": "u", "area_ids": ["a"], "changes": [], "tag_changes": "x"}], \
                   [{"area_id": "a", "ok": True, "found": 1, "error": ""}]
    led = Ledger(":memory:")
    f = osm_sync.OsmSyncFeed(Areas(), Src(), events_sink=Sink(), status_sink=Sink(), attempts=1, base=0, cap=0)
    r = run_feed(f, led, options={"dry_run": True})
    assert r.status == "ok" and r.rows_in == 1 and r.rows_out == 0 and sent == []
    r2 = run_feed(f, led)
    assert r2.rows_out == 1 and len(sent) == 2


def test_a_restart_neither_reruns_every_feed_nor_leaves_a_cut_off_run_looking_alive():
    from ingestion_service.main import initial_last
    led = Ledger(":memory:")
    assert initial_last(led, "osm_sync") is None                                   # never ran: due at once
    ok = led.start_run("osm_sync"); led.finish_run(ok, "ok")
    last = initial_last(led, "osm_sync")
    assert last is not None and last.tzinfo is not None                            # the schedule continues from the last run, not from "never"
    # a run cut off by a restart is closed as interrupted, and its request is done; a request that never got a run is cancelled
    cut = led.start_run("osm_sync")
    req, _ = led.create_request("osm_sync", {}); led.take_request("osm_sync"); led.link_request(req["request_id"], cut)
    assert initial_last(led, "osm_sync") is not None
    run = led.run(cut)
    assert run["status"] == "interrupted" and run["error"] == "interrupted by a restart" and led.request(req["request_id"])["status"] == "done"
    other = led.start_run("nightlight")                                            # another feed's running run is not touched
    assert initial_last(led, "osm_sync") is not None and led.run(other)["status"] == "running"
    # a failed run also counts as "has run": the next try is at the next scheduled time, not on every restart
    bad = led.start_run("annotations"); led.finish_run(bad, "failed", error="x")
    assert initial_last(led, "annotations") is not None


def test_a_run_cut_off_by_a_restart_is_queued_again_but_never_in_a_loop():
    from ingestion_service.main import initial_last
    led = Ledger(":memory:")
    req, _ = led.create_request("osm_sync", {"hours": 48.0, "quiet": True}); led.take_request("osm_sync")
    cut = led.start_run("osm_sync"); led.link_request(req["request_id"], cut)
    initial_last(led, "osm_sync")                                                  # restart: closes it, queues it again with the same options
    again = led.take_request("osm_sync")
    assert again and again["options"]["hours"] == 48.0 and again["options"]["quiet"] and again["options"]["resume_of"] == cut
    assert led.resume_interrupted("osm_sync") is None                              # one is already running/queued: no second
    # killed every single time: after 4 in a row it stops trying instead of looping
    led2 = Ledger(":memory:")
    for _ in range(4):
        rid = led2.start_run("osm_sync"); led2.finish_run(rid, "interrupted", error="interrupted by a restart")
    assert led2.resume_interrupted("osm_sync") is None
    # a finished run in between ends the streak
    led3 = Ledger(":memory:")
    for st in ("interrupted", "ok", "interrupted"):
        rid = led3.start_run("osm_sync"); led3.finish_run(rid, st)
    assert led3.resume_interrupted("osm_sync") is not None


def test_a_failing_feed_retries_with_backoff_instead_of_waiting_for_tomorrow():
    from datetime import datetime, timedelta, timezone
    from ingestion_service.runner.feed import due
    from ingestion_service.runner.schedule import DailyAt

    # the daily slot is put 12 hours away from the real clock, so the test does not depend on the hour it runs at
    slot = datetime.now(timezone.utc) + timedelta(hours=12) + timedelta(minutes=330)

    class F:
        name = "osm_sync"; schedule = DailyAt(slot.hour, slot.minute, 330)
    led = Ledger(":memory:")
    ok = led.start_run("osm_sync"); led.finish_run(ok, "ok")
    now = datetime.now(timezone.utc)
    last = now - timedelta(minutes=1)
    assert not due(F(), led, now, last)                                             # healthy and on schedule: nothing to do
    bad = led.start_run("osm_sync"); led.finish_run(bad, "failed", error="x")
    assert not due(F(), led, now, last)                                             # just failed: wait 15 min
    assert due(F(), led, now + timedelta(minutes=16), last)
    bad2 = led.start_run("osm_sync"); led.finish_run(bad2, "interrupted")
    assert not due(F(), led, now + timedelta(minutes=16), last) and due(F(), led, now + timedelta(minutes=31), last)   # second failure: 30 min
    good = led.start_run("osm_sync"); led.finish_run(good, "ok")
    assert not due(F(), led, now + timedelta(hours=2), last)                       # healed: back to the schedule


def test_a_stop_signal_closes_the_run_as_interrupted_and_ends_the_process():
    import pytest
    from ingestion_service.runner.feed import Stage, run_feed

    class F:
        name = "osm_sync"
        schedule = None
        def stages(self):
            def boom(ctx): raise SystemExit(0)
            return [Stage("work", boom)]
    led = Ledger(":memory:")
    with pytest.raises(SystemExit):
        run_feed(F(), led)
    r = led.runs("osm_sync")[0]
    assert r["status"] == "interrupted" and r["finished_at"]


def test_a_run_started_by_the_schedule_shows_as_active_and_can_be_stopped(tmp_path):
    from fastapi.testclient import TestClient
    from ingestion_service.api.app import create_app
    from ingestion_service.platform.config import load_settings
    import os
    os.environ["INGEST_CONTROL_TOKEN"] = "t"
    led = Ledger(":memory:")
    app = create_app(load_settings(), led)
    c = TestClient(app); h = {"authorization": "Bearer t"}
    rid = led.start_run("osm_sync")                                              # no request: the schedule (or its retry) started it
    f = next(x for x in c.get("/feeds", headers=h).json()["feeds"] if x["feed"] == "osm_sync")
    assert f["active_request"]["status"] == "running" and f["active_request"]["run_id"] == rid and f["active_request"]["request_id"] is None
    assert c.post(f"/runs/{rid}/cancel", headers=h).json() == {"result": "stopping"} and led.is_cancel_requested(rid)


def test_a_long_run_reports_what_it_is_doing():
    led = Ledger(":memory:")
    rid = led.start_run("osm_sync")
    from ingestion_service.runner.feed import RunContext
    RunContext("osm_sync", rid, (None, None), led).progress("history of object 3 of 40")
    assert "history of object 3 of 40" in led.run(rid)["progress"]
    led.finish_run(rid, "ok")
    led.set_progress(rid, "late")                                                  # a finished run's text is not touched
    assert "late" not in led.run(rid)["progress"]


def test_areas_added_in_a_row_are_never_dropped_while_a_run_is_going():
    led = Ledger(":memory:")
    running, _ = led.create_request("osm_sync", {}); led.take_request("osm_sync")             # a normal run is going
    a, already_a = led.create_request("osm_sync", {"area_ids": ["a"], "hours": 720.0, "quiet": True})
    assert not already_a and a["status"] == "queued" and a["request_id"] != running["request_id"]
    b, already_b = led.create_request("osm_sync", {"area_ids": ["b"], "hours": 720.0, "quiet": True})
    assert already_b and b["request_id"] == a["request_id"] and sorted(b["options"]["area_ids"]) == ["a", "b"]      # joined, not dropped
    plain, already = led.create_request("osm_sync", {})
    assert already and plain["request_id"] == running["request_id"]                                                    # an ordinary request still returns the running one


def test_a_run_reports_a_percentage_that_follows_its_steps_and_never_goes_backwards():
    from ingestion_service.runner.feed import Stage, run_feed
    from ingestion_service.workers.osm_sync import DELIVER_FROM, DELIVER_TO, FETCH_FROM, FETCH_TO, STAGE_START
    assert STAGE_START["fetch_areas"] < FETCH_FROM <= STAGE_START["fetch_changes"] < FETCH_TO <= STAGE_START["deliver_events"] < DELIVER_TO <= STAGE_START["deliver_status"] < 100
    led = Ledger(":memory:")
    seen = []

    class F:
        name = "osm_sync"; schedule = None; stage_start = {"one": 0, "two": 50}
        def stages(self):
            def one(ctx): ctx.progress("reading", 40); ctx.progress("reading more", 20); seen.append(led.run(ctx.run_id)["progress_pct"])      # 20 is lower than 40: ignored
            def two(ctx): seen.append((led.run(ctx.run_id)["stage"], led.run(ctx.run_id)["progress_pct"]))
            return [Stage("one", one), Stage("two", two)]
    run_feed(F(), led)
    assert seen == [40.0, ("two", 50.0)]
    r = led.runs("osm_sync")[0]
    assert r["status"] == "ok" and "reading more" in r["progress"]
    led.set_progress(r["run_id"], "late", 90)                                       # a finished run is not touched
    assert led.run(r["run_id"])["progress_pct"] == 50.0


def test_the_nasa_download_status_endpoint_reads_tables_and_never_shows_credentials(tmp_path, monkeypatch):
    import csv
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from ingestion_service.api.app import create_app
    from ingestion_service.platform.config import load_settings
    from ingestion_service.runner.ledger import Ledger
    monkeypatch.setenv("EARTHDATA_USERNAME", "someone"); monkeypatch.setenv("EARTHDATA_PASSWORD", "very-secret")
    base = load_settings({"INGEST_CONTROL_TOKEN": "tok", "INGEST_LEDGER_PATH": ":memory:"})
    s = replace(base, nightlight_data_dir=str(tmp_path), nightlight_acquire=False)
    raw = tmp_path / "raw"; raw.mkdir()
    (raw / "candidates_log.csv").write_text("sat,night,key,aoi_overlap,moon_index,sun_alt,vza_est,clear_frac,score,status\nNOAA21,2026-11-10,A2026314.1930,0.5,,,,,,ALL-DATA INGESTED (VJ202DNB)\n")
    (raw / "manifest.csv").write_text("night,sat,key,t_utc,dnb,geo,cld,overlap,clear,moon,vza_est,score\n2026-11-10,NOAA21,A2026314.1930,2026-11-10T19:30:00+00:00,/x.nc,,,0.5,1.0,0.0,0.0,0.5\n")
    (raw / "dnb").mkdir(); (raw / "dnb" / "a.nc").write_bytes(b"x" * 100)
    c = TestClient(create_app(s, Ledger(":memory:")))
    h = {"authorization": "Bearer tok"}
    assert c.get("/nightlight/download").status_code == 401
    j = c.get("/nightlight/download", headers=h).json()
    assert j["acquire_enabled"] is False and j["username_set"] is True and j["password_set"] is True and j["configured"] is True
    assert j["defaults"]["satellites"] == ["NOAA20", "NOAA21"]
    assert j["candidates"][0]["status"].startswith("ALL-DATA INGESTED") and j["manifest"][0]["sat"] == "NOAA21" and j["counts"] == {"granules_on_disk": 1, "bytes_on_disk": 100}
    assert "very-secret" not in c.get("/nightlight/download", headers=h).text and "someone" not in c.get("/nightlight/download", headers=h).text
    assert c.post("/nightlight/download/test-login", headers=h).status_code == 409                       # switched off: it does not even try NASA
    old_dir = raw / "dnb" / "SNPP" / "2020-01-01"
    old_dir.mkdir(parents=True)
    (old_dir / "VNP02DNB.a.nc").write_bytes(b"z" * 256)
    assert c.get("/nightlight/retention").status_code == 401
    ret = c.get("/nightlight/retention", headers=h).json()
    assert ret["metrics"]["pending"] == 1 and ret["metrics"]["raw_bytes"] == 256
    kept = c.post("/nightlight/retention/decision", headers=h, json={"date": "2020-01-01", "action": "keep"}).json()
    assert kept["metrics"]["kept"] == 1 and kept["metrics"]["pending"] == 0
    deleted = c.post("/nightlight/retention/decision", headers=h, json={"date": "2020-01-01", "action": "delete"}).json()
    assert deleted["freed_now_bytes"] == 256 and not old_dir.exists()
    assert c.post("/nightlight/retention/decision", headers=h, json={"date": "bad", "action": "delete"}).status_code == 422
    assert c.post("/nightlight/retention/decision-all", headers=h, json={"action": "keep"}).status_code == 200
    j2 = TestClient(create_app(replace(s, nightlight_data_dir=""), Ledger(":memory:"))).get("/nightlight/download", headers=h).json()
    assert j2["configured"] is False and j2["candidates"] == [] and j2["manifest"] == []
