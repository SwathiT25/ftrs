"""Cancel / resume of a scan run, retries for places without imagery, and the end-of-day report. Temporary databases only: no scan is run."""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from fortress.modules.medium_resolution.daily_scan.application import ingest, pipeline
from geoint.modules.medium_resolution.store import schema


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    monkeypatch.delenv("FORTRESS_ENABLED", raising=False)
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    return db


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _local_today(tz: str = "Asia/Kolkata") -> date:
    return datetime.now(timezone.utc).astimezone(ZoneInfo(tz)).date()


def _place(location_id: int, name: str) -> None:
    now = _utc_now()
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (?, ?, ?, true, 'ui', ?, ?)",
        [location_id, f"k{location_id}", name, now, now]))


def _run_with_items(logical: date, statuses: list[tuple[int, str, str | None]], *, status: str = "queued", attempts: int = 0) -> str:
    run_id = pipeline.create_scan_run(logical, _utc_now(), force=True)
    now = _utc_now()

    def write(c):
        c.execute("DELETE FROM monitoring_scan_items WHERE run_id = ?", [run_id])
        for location_id, item_status, code in statuses:
            c.execute("INSERT INTO monitoring_scan_items (item_id, run_id, location_id, status, error_code, attempt_count) VALUES (?, ?, ?, ?, ?, ?)",
                      [f"{run_id}-{location_id}", run_id, location_id, item_status, code, attempts])
        c.execute("UPDATE monitoring_scan_runs SET status = ? WHERE run_id = ?", [status, run_id])
    schema.with_ops_write(write)
    return run_id


def _status(run_id: str) -> str:
    return schema.with_ops_read(lambda c: c.execute("SELECT status FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone())[0]


def _item_statuses(run_id: str) -> dict[int, str]:
    rows = schema.with_ops_read(lambda c: c.execute("SELECT location_id, status FROM monitoring_scan_items WHERE run_id = ?", [run_id]).fetchall())
    return {int(a): str(b) for a, b in rows}


# ---------------------------------------------------------------------------------------------------- cancel and resume
def test_a_queued_run_is_cancelled_at_once_and_resumed_with_only_the_unfinished_places(ops):
    run_id = _run_with_items(_local_today(), [(1, "completed", None), (2, "queued", None), (3, "queued", None)])
    out = pipeline.cancel_scan_run(run_id, "user:admin")
    assert out == {"run_id": run_id, "status": "cancelled", "stopping": False}
    assert _status(run_id) == "cancelled" and _item_statuses(run_id) == {1: "completed", 2: "cancelled", 3: "cancelled"}
    back = pipeline.resume_scan_run(run_id, "user:admin")
    assert back["places_left"] == 2 and _status(run_id) == "queued"
    assert _item_statuses(run_id) == {1: "completed", 2: "queued", 3: "queued"}          # the finished place is not redone


def test_generic_manual_run_excludes_border_targets_but_explicit_operation_queue_can_include_them(ops):
    _place(301, "Border block")
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_locations SET source = 'border' WHERE location_id = 301"))
    day = _local_today()
    ordinary = pipeline.create_scan_run(day, _utc_now(), force=True, location_ids=[301])
    assert schema.with_ops_read(lambda c: c.execute(
        "SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ?", [ordinary]
    ).fetchone()[0]) == 0
    operation = pipeline.create_scan_run(day + timedelta(days=1), _utc_now(), force=True, location_ids=[301], allow_border=True)
    assert schema.with_ops_read(lambda c: c.execute(
        "SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [operation]
    ).fetchall()) == [(301,)]


def test_cancelling_a_running_run_asks_the_worker_to_stop_between_places(ops, monkeypatch):
    run_id = _run_with_items(_local_today(), [(1, "queued", None), (2, "queued", None)], status="running")
    assert pipeline.cancel_scan_run(run_id, "user:admin")["stopping"] is True
    assert pipeline._control_action(run_id) == "cancel"
    monkeypatch.setattr(pipeline, "process_scan_item", lambda *a, **k: pytest.fail("a cancelled run must not start another place"))
    assert pipeline._scan_item_unless_cancelled(run_id, f"{run_id}-1", {}, _local_today()) == "cancelled"
    pipeline._finish_cancelled_run(run_id, {"completed": 0, "failed": 0, "skipped": 0, "baseline_missing": 0, "cancelled": 2})
    assert _status(run_id) == "cancelled" and set(_item_statuses(run_id).values()) == {"cancelled"}
    assert pipeline._control_action(run_id) is None


def test_new_worker_finishes_a_cancel_requested_run_left_by_an_old_worker(ops):
    run_id = _run_with_items(_local_today(), [(1, "completed", None), (2, "running", None), (3, "queued", None)], status="running")
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET worker_id = 'old-worker' WHERE run_id = ?", [run_id]))
    assert pipeline.cancel_scan_run(run_id, "user:admin")["stopping"] is True

    assert pipeline._recover_orphaned_cancellations("new-worker") == 1
    assert _status(run_id) == "cancelled"
    assert _item_statuses(run_id) == {1: "completed", 2: "cancelled", 3: "cancelled"}
    assert pipeline._control_action(run_id) is None
    messages = schema.with_ops_read(lambda c: c.execute(
        "SELECT location_id, message FROM monitoring_scan_items WHERE run_id = ? ORDER BY location_id", [run_id]
    ).fetchall())
    assert "resume to retry" in messages[1][1]


def test_a_running_place_waits_when_paused_and_resumes_without_being_requeued(ops):
    run_id = _run_with_items(_local_today(), [(1, "queued", None)], status="running")
    assert pipeline.pause_scan_run(run_id, "user:admin")["pausing"] is True
    reached = threading.Event()

    def checkpoint():
        pipeline._scan_control_checkpoint(run_id)
        reached.set()

    worker = threading.Thread(target=checkpoint)
    worker.start()
    time.sleep(0.25)
    assert not reached.is_set()
    resumed = pipeline.resume_scan_run(run_id, "user:admin")
    worker.join(timeout=60)      # returns as soon as the worker resumes; the long limit only protects a busy machine
    assert resumed["status"] == "running" and reached.is_set()
    assert _status(run_id) == "running" and pipeline._control_action(run_id) is None


def test_a_queued_run_can_be_paused_resumed_or_cancelled_without_starting(ops):
    run_id = _run_with_items(_local_today(), [(1, "queued", None)])
    assert pipeline.pause_scan_run(run_id, "user:admin")["status"] == "paused"
    assert _status(run_id) == "paused" and pipeline.scheduler_claim_due() is None
    assert pipeline.resume_scan_run(run_id, "user:admin")["status"] == "queued"
    assert _status(run_id) == "queued"
    assert pipeline.pause_scan_run(run_id, "user:admin")["status"] == "paused"
    assert pipeline.cancel_scan_run(run_id, "user:admin")["status"] == "cancelled"
    assert _item_statuses(run_id) == {1: "cancelled"}


def test_scheduler_pause_holds_a_queued_run_and_resume_releases_it(ops):
    run_id = pipeline.create_scan_run(_local_today(), _utc_now(), force=True)
    schema.with_ops_write(lambda c: c.execute(
        "UPDATE monitoring_scheduler_state SET paused = true, updated_at = ? WHERE state_id = 1", [_utc_now()]
    ))
    assert pipeline.scheduler_claim_due() is None
    schema.with_ops_write(lambda c: c.execute(
        "UPDATE monitoring_scheduler_state SET paused = false, updated_at = ? WHERE state_id = 1", [_utc_now()]
    ))
    assert pipeline.scheduler_claim_due() == run_id


def test_only_a_queued_or_running_run_can_be_cancelled_and_only_a_cancelled_one_resumed(ops):
    done = _run_with_items(_local_today(), [(1, "completed", None)], status="completed")
    with pytest.raises(ValueError):
        pipeline.cancel_scan_run(done, "x")
    with pytest.raises(ValueError):
        pipeline.resume_scan_run(done, "x")
    with pytest.raises(LookupError):
        pipeline.cancel_scan_run("nope", "x")


def test_a_cancelled_day_is_never_claimed_or_restarted_by_the_scheduler(ops):
    run_id = _run_with_items(_local_today(), [(1, "queued", None)])
    pipeline.cancel_scan_run(run_id, "x")
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_config SET enabled = true, local_time = '00:00' WHERE config_id = 'default'"))
    schema.with_ops_write(lambda c: c.execute("INSERT INTO monitoring_audit_log (audit_id, action, actor, entity_type, entity_id, details_json, created_at) VALUES ('a1', 'scan.auto_enable', 'user:x', 'scan_config', 'default', '{}', now())"))
    assert pipeline.scheduler_claim_due() is None and _status(run_id) == "cancelled"


# ---------------------------------------------------------------------------------------------------- retries for missing imagery
def test_places_without_imagery_are_retried_until_the_day_ends_even_when_the_automatic_scan_is_off(ops):
    assert pipeline._fortress_runtime_enabled() is False
    run_id = _run_with_items(_local_today(), [(1, "completed", None), (2, "skipped", "no_imagery"), (3, "baseline_missing", "baseline_missing")], status="completed")
    schema.with_ops_write(lambda c: c.execute(
        "UPDATE monitoring_scan_runs SET skipped_locations = 1, baseline_missing_locations = 1, next_retry_at_utc = ? WHERE run_id = ?", [_utc_now() - timedelta(seconds=5), run_id]))
    assert pipeline.scheduler_claim_due() == run_id                                   # due now: the missing places go back in the queue
    assert _item_statuses(run_id) == {1: "completed", 2: "queued", 3: "queued"}       # the finished place is left alone


def test_a_place_whose_scan_failed_is_tried_again_up_to_three_times(ops):
    run_id = _run_with_items(_local_today(), [(1, "completed", None), (2, "failed", "RuntimeError")], status="completed", attempts=1)
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET failed_locations = 1, next_retry_at_utc = ? WHERE run_id = ?", [_utc_now() - timedelta(seconds=5), run_id]))
    assert pipeline.scheduler_claim_due() == run_id and _item_statuses(run_id) == {1: "completed", 2: "queued"}
    attempts = schema.with_ops_read(lambda c: c.execute("SELECT attempt_count FROM monitoring_scan_items WHERE location_id = 2").fetchone())[0]
    assert attempts == 1                                                      # the count carries on from the earlier tries


def test_a_place_that_failed_three_times_is_left_alone(ops):
    run_id = _run_with_items(_local_today(), [(2, "failed", "RuntimeError")], status="completed", attempts=3)
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET failed_locations = 1, next_retry_at_utc = ? WHERE run_id = ?", [_utc_now() - timedelta(seconds=5), run_id]))
    assert pipeline.scheduler_claim_due() is None and _item_statuses(run_id) == {2: "failed"}


def test_no_retry_before_it_is_due(ops):
    run_id = _run_with_items(_local_today(), [(1, "skipped", "no_imagery")], status="completed")
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET skipped_locations = 1, next_retry_at_utc = ? WHERE run_id = ?", [_utc_now() + timedelta(minutes=5), run_id]))
    assert pipeline.scheduler_claim_due() is None and _item_statuses(run_id) == {1: "skipped"}


# ---------------------------------------------------------------------------------------------------- the end-of-day report
@pytest.fixture()
def mail(monkeypatch):
    sent: dict[str, list] = {"alerts": [], "mails": []}
    monkeypatch.setattr(pipeline, "create_missing_imagery_alert", lambda **kw: (sent["alerts"].append(kw) or 7, True))
    monkeypatch.setattr(pipeline, "send_missing_imagery_email", lambda day, names, link="": (sent["mails"].append((day, list(names))) or True, ""))
    monkeypatch.setattr(pipeline, "update_missing_imagery_delivery", lambda *a, **k: None)
    return sent


def test_the_missing_places_are_reported_once_after_the_day_ends(ops, mail):
    _place(1, "Leh"); _place(2, "Kargil"); _place(3, "Zanskar"); _place(4, "Done place"); _place(5, "Broken")
    yesterday = _local_today() - timedelta(days=1)
    run_id = _run_with_items(yesterday, [(1, "skipped", "no_imagery"), (2, "skipped", "no_imagery"), (3, "baseline_missing", "baseline_missing"), (4, "completed", None), (5, "failed", "RuntimeError")], status="completed", attempts=3)
    assert pipeline.finalize_missing_reports() == 1
    assert mail["mails"] == [(yesterday.isoformat(), ["Broken (the scan failed after several tries)", "Kargil", "Leh", "Zanskar (the previous day's imagery is also missing)"])]
    assert mail["alerts"][0]["regions"] == mail["mails"][0][1] and mail["alerts"][0]["run_id"] == run_id
    assert pipeline.finalize_missing_reports() == 0 and len(mail["mails"]) == 1          # never twice for the same run
    row = schema.with_ops_read(lambda c: c.execute("SELECT missing_count, regions_json FROM monitoring_missing_reports WHERE run_id = ?", [run_id]).fetchone())
    assert row[0] == 4 and json.loads(row[1]) == mail["mails"][0][1]


def test_nothing_is_reported_while_the_day_is_still_open_or_when_nothing_is_missing(ops, mail):
    _place(1, "Leh"); _place(2, "Kargil")
    _run_with_items(_local_today(), [(1, "skipped", "no_imagery")], status="completed")          # today: still being retried
    assert pipeline.finalize_missing_reports() == 0 and mail["mails"] == []
    quiet = _run_with_items(_local_today() - timedelta(days=1), [(2, "completed", None)], status="completed")
    assert pipeline.finalize_missing_reports() == 0 and mail["mails"] == []
    assert schema.with_ops_read(lambda c: c.execute("SELECT missing_count FROM monitoring_missing_reports WHERE run_id = ?", [quiet]).fetchone())[0] == 0
    # once the local day has ended the same run is reported
    late = _utc_now() + timedelta(days=1)
    assert pipeline.finalize_missing_reports(late) == 1 and mail["mails"][0][1] == ["Leh"]


def test_a_failed_mail_does_not_stop_the_report_or_the_scheduler(ops, monkeypatch):
    _place(1, "Leh")
    _run_with_items(_local_today() - timedelta(days=1), [(1, "skipped", "no_imagery")], status="completed")
    monkeypatch.setattr(pipeline, "create_missing_imagery_alert", lambda **kw: (1, True))
    monkeypatch.setattr(pipeline, "send_missing_imagery_email", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("smtp down")))
    monkeypatch.setattr(pipeline, "update_missing_imagery_delivery", lambda *a, **k: None)
    assert pipeline.finalize_missing_reports() == 1                                          # recorded, with the mail marked as not sent
    assert schema.with_ops_read(lambda c: c.execute("SELECT email_sent, email_detail FROM monitoring_missing_reports").fetchone()) == (False, "smtp down")


# ---------------------------------------------------------------------------------------------------- picture check
def test_cancel_running_check_only_acts_on_a_check_that_is_really_running(ops):
    assert ingest.cancel_running_check() is None
    ingest._ACTIVE.add("c1")
    try:
        assert ingest.cancel_running_check() == "c1" and "c1" in ingest._CANCEL
    finally:
        ingest._ACTIVE.discard("c1"); ingest._CANCEL.discard("c1")


def test_the_pause_check_on_the_hot_path_reads_the_database_at_most_twice_a_second(monkeypatch):
    calls = []
    monkeypatch.setattr(pipeline, "_control_action", lambda run_id: calls.append(run_id) or None)
    pipeline._CONTROL_SEEN.clear()
    for _ in range(500):                                                    # hundreds of download threads each checking at every chunk
        pipeline._scan_control_checkpoint("run-x")
    assert len(calls) == 1
    pipeline._CONTROL_SEEN["run-x"] -= 1.0                                  # half a second later it asks again
    pipeline._scan_control_checkpoint("run-x")
    assert len(calls) == 2


def test_a_cancel_request_is_seen_within_half_a_second_and_never_cached(monkeypatch):
    state = {"action": None}
    monkeypatch.setattr(pipeline, "_control_action", lambda run_id: state["action"])
    pipeline._CONTROL_SEEN.clear()
    pipeline._scan_control_checkpoint("run-y")
    state["action"] = "cancel"
    pipeline._CONTROL_SEEN["run-y"] -= 1.0                                  # the remembered "nothing requested" has expired
    try:
        pipeline._scan_control_checkpoint("run-y")
    except pipeline.ScanControlStop:
        pass
    else:
        raise AssertionError("cancel was not noticed")
    assert "run-y" not in pipeline._CONTROL_SEEN
