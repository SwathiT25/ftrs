"""The schedule chosen on the Settings tab: several times a day, every N hours, manual; stored in the ledger; the area filter of a run."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from ingestion_service.api.app import create_app
from ingestion_service.platform.config import load_settings
from ingestion_service.runner import schedule as sc
from ingestion_service.runner.ledger import Ledger

IST = 330


def at(y, mo, d, h, mi):                      # an IST wall-clock time as a UTC datetime
    from datetime import timedelta
    return datetime(y, mo, d, h, mi, tzinfo=timezone(timedelta(minutes=IST))).astimezone(timezone.utc)


def test_several_times_a_day_pick_the_next_one_then_tomorrow():
    s = sc.parse_schedule("times:02:30,14:30@330")
    assert s.next_after(at(2026, 11, 23, 1, 0)) == at(2026, 11, 23, 2, 30)
    assert s.next_after(at(2026, 11, 23, 2, 30)) == at(2026, 11, 23, 14, 30)
    assert s.next_after(at(2026, 11, 23, 15, 0)) == at(2026, 11, 24, 2, 30)


def test_settings_round_trip_and_plain_words():
    for mode, kw, text in (("manual", {}, "manual"), ("interval", {"every_hours": 6}, "every 6 hours"), ("daily", {"times": ["14:30", "02:30"]}, "every day at 02:30, 14:30 IST")):
        spec = sc.from_settings(mode, **kw)
        assert sc.describe(sc.parse_schedule(spec)).startswith(text)
        assert sc.to_settings(spec)["mode"] == mode
    assert sc.to_settings("daily:02:30:330") == {"mode": "daily", "times": ["02:30"], "every_hours": None}      # the built-in default reads as one daily time
    for bad in (dict(mode="daily", times=[]), dict(mode="daily", times=["25:00"]), dict(mode="interval", every_hours=0.1), dict(mode="interval", every_hours=500), dict(mode="weekly")):
        with pytest.raises(ValueError):
            sc.from_settings(**bad)


def test_the_api_stores_the_chosen_schedule_and_can_return_to_the_default(monkeypatch):
    monkeypatch.setenv("INGEST_CONTROL_TOKEN", "t")
    monkeypatch.setenv("INGEST_DELIVERY_BASE_URL", "http://x"); monkeypatch.setenv("INGEST_DELIVERY_TOKEN", "d")
    led = Ledger(":memory:")
    c = TestClient(create_app(load_settings(), led)); h = {"authorization": "Bearer t"}
    g = c.get("/feeds/osm_sync/schedule", headers=h).json()
    assert g["mode"] == "daily" and g["times"] == ["02:30"] and not g["chosen"]
    r = c.put("/feeds/osm_sync/schedule", headers=h, json={"mode": "daily", "times": ["02:30", "14:30"]}).json()
    assert r["chosen"] and r["times"] == ["02:30", "14:30"] and "02:30, 14:30" in r["text"] and led.get_schedule("osm_sync") == "times:02:30,14:30@330"
    f = next(x for x in c.get("/feeds", headers=h).json()["feeds"] if x["feed"] == "osm_sync")
    assert "02:30, 14:30" in f["schedule"] and f["schedule_chosen"]
    assert c.put("/feeds/osm_sync/schedule", headers=h, json={"mode": "interval", "every_hours": 6}).json()["every_hours"] == 6
    assert c.put("/feeds/osm_sync/schedule", headers=h, json={"mode": "manual"}).json()["mode"] == "manual"
    f = next(x for x in c.get("/feeds", headers=h).json()["feeds"] if x["feed"] == "osm_sync")
    assert f["next_run"] == "on request"
    assert c.put("/feeds/osm_sync/schedule", headers=h, json={"mode": "daily", "times": ["99:99"]}).status_code == 422
    assert c.put("/feeds/osm_sync/schedule", headers=h, json={"mode": "default"}).json()["chosen"] is False


def test_a_run_for_named_areas_reads_only_those():
    from ingestion_service.runner.feed import run_feed
    from ingestion_service.workers import osm_sync
    seen = []

    class Areas:
        def areas(self): return [{"area_id": "a", "name": "A"}, {"area_id": "b", "name": "B"}]

    class Src:
        def fetch_changes(self, areas, since, cutoff=None):
            seen.append([a["area_id"] for a in areas]); return [], [{"area_id": a["area_id"], "ok": True, "found": 0, "error": ""} for a in areas]

    class Sink:
        def send(self, units): pass
    f = osm_sync.OsmSyncFeed(Areas(), Src(), events_sink=Sink(), status_sink=Sink(), attempts=1, base=0, cap=0)
    run_feed(f, Ledger(":memory:"), options={"area_ids": ["b"], "hours": 720})
    assert seen == [["b"]]


def test_the_osm_api_is_paced_faster_than_overpass():
    from ingestion_service.infrastructure.egress import Egress
    waits = []
    t = [0.0]
    e = Egress({"overpass-api.de", "api.openstreetmap.org"}, "ua", 1.0, host_intervals={"api.openstreetmap.org": 0.4}, sleep=lambda s: (waits.append(round(s, 2)), t.__setitem__(0, t[0] + s)), clock=lambda: t[0])
    e._pace("api.openstreetmap.org"); e._pace("api.openstreetmap.org")
    e._pace("overpass-api.de"); e._pace("overpass-api.de")
    assert waits == [0.4, 1.0]
