"""The daily picture check: when it fires, what it reports, and that it never runs twice for the same day."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fortress.api import routes as api
from fortress.modules.medium_resolution.daily_scan.application import ingest, pipeline
from geoint.modules.medium_resolution.store import schema


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    monkeypatch.setenv("FORTRESS_PLANET_API_KEY", "test-key")
    (tmp_path / "live").mkdir()
    monkeypatch.setenv("FORTRESS_LIVE_IMAGE_ROOT", str(tmp_path / "live"))          # a drive that can be written to
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_config SET timezone = 'Asia/Kolkata'"))
    return db


def _place(location_id, name, source="core"):
    schema.with_ops_write(lambda c: pipeline._upsert_location_and_aoi(c, location_id, name, 30.0 + (location_id % 10), 78.0, 3000.0, source=source))


def test_it_is_off_until_switched_on_and_asks_nothing_when_off(ops):
    s = ingest.status()
    assert s["enabled"] is False and s["local_time"] == "00:00" and s["last"] is None and s["running"] is False
    assert ingest.claim_due() is None


def test_it_fires_once_a_day_after_the_chosen_time_for_the_day_that_just_ended(ops):
    ingest.set_auto(True, None, "user:admin")
    check_id = ingest.claim_due()
    assert check_id
    row = ingest.get_check(check_id)
    assert row["trigger"] == "auto" and row["status"] == "running" and row["checked_date"] == ingest.day_to_check().isoformat()
    assert ingest.claim_due() is None                                          # not twice for the same day, and not while one is running
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_ingest_checks SET status = 'completed'"))
    assert ingest.claim_due() is None                                          # today's already happened


def test_it_waits_for_the_chosen_time(ops):
    late = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30) + timedelta(hours=1)).strftime("%H:%M")      # an hour from now, local
    ingest.set_auto(True, late if late > "01:00" else "23:59", "u")
    assert ingest.claim_due() is None


def _fake_sync(monkeypatch, result=None):
    monkeypatch.setattr(ingest, "_nas_sync", lambda check_id, ids: result)


def _wait(check_id):
    import time
    for _ in range(1200):
        got = ingest.get_check(check_id)
        if got["status"] != "running":
            return got
        time.sleep(0.1)
    return got


def test_a_check_reads_the_nas_and_reports_what_it_found(ops, monkeypatch):
    for i, n in ((1, "Alpha"), (2, "Bravo"), (3, "Charlie")):
        _place(i, n)
    _place(1_000_000_001, "Border block", source="border")                    # corridor blocks are not part of the daily check
    calls = {"n": 0, "ids": None}

    def missing(request):
        calls["n"] += 1
        calls["ids"] = request.location_ids
        names = ((2, "Bravo"), (3, "Charlie")) if calls["n"] == 1 else ((3, "Charlie"),)   # the NAS read finds Bravo's picture
        return [{"location_id": i, "location_name": n, "role": "after", "date": request.after_date.isoformat()} for i, n in names]

    monkeypatch.setattr(api, "_missing_requested_imagery", missing)
    _fake_sync(monkeypatch)
    got = _wait(ingest.start_manual(None, "user:admin"))
    assert sorted(calls["ids"]) == [1, 2, 3]
    assert (got["total_places"], got["missing_places"], got["ingested_places"], got["unavailable_places"], got["failed_places"]) == (3, 2, 1, 1, 0)
    assert got["status"] == "completed" and got["progress_percent"] == 100 and "found in the Data Store" in got["message"]
    assert {i["location_name"]: i["status"] for i in got["items"]} == {"Bravo": "ingested", "Charlie": "unavailable"}


def test_an_unreadable_nas_fails_the_check_with_the_reason(ops, monkeypatch):
    _place(1, "Alpha")
    monkeypatch.setattr(api, "_missing_requested_imagery", lambda r: [{"location_id": 1, "location_name": "Alpha", "role": "after", "date": r.after_date.isoformat()}])
    _fake_sync(monkeypatch, "The NAS is not connected to the server.")
    check_id = ingest._create_check(ingest.day_to_check(), "manual", "u")
    ingest.run_check(check_id)
    got = ingest.get_check(check_id)
    assert got["status"] == "failed" and got["failed_places"] == 1 and "not connected" in got["items"][0]["message"]


def test_when_nothing_is_missing_it_says_so(ops, monkeypatch):
    _place(1, "Alpha")
    monkeypatch.setattr(api, "_missing_requested_imagery", lambda r: [])
    check_id = ingest._create_check(ingest.day_to_check(), "manual", "u")
    ingest.run_check(check_id)
    got = ingest.get_check(check_id)
    assert got["status"] == "completed" and got["missing_places"] == 0 and "already has its picture" in got["message"]


def test_only_one_check_runs_at_a_time(ops):
    first = ingest._create_check(ingest.day_to_check(), "manual", "u")
    assert first and ingest._create_check(ingest.day_to_check(), "manual", "u") is None and ingest.start_manual(None, "u") is None
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_ingest_checks SET status = 'completed'"))
    assert ingest._create_check(ingest.day_to_check(), "manual", "u")


# ------------------------------------------------------------------------------------------------ the Data section
def test_the_data_overview_counts_places_by_freshness_and_checks_the_nas(ops, monkeypatch, tmp_path):
    from fortress.modules.imagery.retention.application import data_overview

    today = data_overview._today()
    for i, n in ((1, "Fresh"), (2, "Weekly"), (3, "Old"), (4, "Never")):
        _place(i, n)
    schema.with_ops_write(lambda c: c.execute("""CREATE TABLE IF NOT EXISTS mosaics (mosaic_id BIGINT, location_id INTEGER, acquisition_date DATE)"""))
    schema.with_ops_write(lambda c: c.executemany("INSERT INTO mosaics VALUES (?, ?, ?)", [(1, 1, today - timedelta(days=1)), (2, 1, today - timedelta(days=40)), (3, 2, today - timedelta(days=5)), (4, 3, today - timedelta(days=60))]))
    items = data_overview.places()
    assert [p["location_name"] for p in items] == ["Never", "Old", "Weekly", "Fresh"]            # never-photographed first, then oldest first
    assert {p["location_name"]: (p["pictures"], p["days_old"]) for p in items} == {"Fresh": (2, 1), "Weekly": (1, 5), "Old": (1, 60), "Never": (0, None)}
    s = data_overview.summary()
    assert s["places"] == {"total": 4, "up_to_date": 1, "this_week": 1, "older": 1, "never": 1} and s["pictures"]["stored"] == 4
    assert [p["location_name"] for p in s["stale"]] == ["Never", "Old", "Weekly"]
    assert {h["name"] for h in s["health"]} >= {"Data Store connection", "Picture archive"} and not any(h["name"] == "Saving new pictures" for h in s["health"])
    monkeypatch.setattr(data_overview, "nas_status", lambda: (False, "The NAS is not connected to the server."))
    assert any(h["name"] == "Data Store connection" and not h["ok"] for h in data_overview.summary()["health"])


def test_a_check_for_chosen_places_only_looks_at_those(ops, monkeypatch):
    for i, n in ((1, "Alpha"), (2, "Bravo"), (3, "Charlie")):
        _place(i, n)
    seen = {}
    monkeypatch.setattr(api, "_missing_requested_imagery", lambda r: seen.setdefault("ids", sorted(r.location_ids)) and [])
    _fake_sync(monkeypatch)
    check_id = ingest._create_check(ingest.day_to_check(), "manual", "u", "2 chosen places")
    ingest.run_check(check_id, [1, 3])
    got = ingest.get_check(check_id)
    assert seen["ids"] == [1, 3] and got["total_places"] == 2 and got["scope"] == "2 chosen places"


def test_a_long_scan_holding_the_database_can_still_report_progress_while_others_wait(ops):
    """A NAS scan takes the file lock, then the connection (the same order as every other writer) and reports progress through the ops writer.
    Its own report must go straight through (re-entrant), and a status poll arriving meanwhile waits its turn instead of failing or deadlocking."""
    import threading

    from geoint.platform.database import locked_shared_duckdb

    done = threading.Event()
    with schema.ops_lock(ops), locked_shared_duckdb(ops):
        poll = threading.Thread(target=lambda: (schema.with_ops_write(lambda c: c.execute("SELECT 1")), done.set()), daemon=True)
        poll.start()
        poll.join(0.3)
        assert not done.is_set()                                  # the poll waits behind the scan
        schema.with_ops_write(lambda c: c.execute("SELECT 2"))     # the scan's own progress report goes straight through
    assert done.wait(30)         # generous: this only proves the poll was not lost; a busy machine must not fail it


def test_a_check_left_running_by_a_restart_is_stopped_and_does_not_block_the_next(ops):
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=30)
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_ingest_checks (check_id, checked_date, trigger, status, started_at_utc, started_by, scope) VALUES ('old', ?, 'manual', 'running', ?, 'u', 'All places')",
        [ingest.day_to_check(), old]))
    s = ingest.status()
    assert s["running"] is False and s["recent"][0]["status"] == "failed" and "restarted" in (s["recent"][0]["message"] or "")
    assert ingest._create_check(ingest.day_to_check(), "manual", "u")        # a new one may start
