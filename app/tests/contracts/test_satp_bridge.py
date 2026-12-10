"""BR-*: the SATP run bridge (processing/enrich/satp_run_bridge.py). Offline: no database. Log shapes are copied from the real raw.pipeline_logs."""
import datetime as dt
import importlib.util
import pathlib

SPEC = importlib.util.spec_from_file_location("satp_run_bridge", pathlib.Path(__file__).resolve().parents[2] / "processing/enrich/satp_run_bridge.py")
B = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(B)
T0 = dt.datetime(2026, 12, 8, 0, 30, tzinfo=dt.timezone.utc)
NOW = T0 + dt.timedelta(hours=12)


def L(log_id, name, msg, minutes, level="INFO"):
    return {"log_id": log_id, "pipeline_name": name, "level": level, "message": msg, "logged_at": T0 + dt.timedelta(minutes=minutes)}


def test_BR1_start_finish_pair_becomes_one_success_run():
    runs = B.pair_runs([L(136, "incidents", "Starting incidents", 0), L(137, "incidents", "Finished incidents — 57 new row(s) in satp_incidents", 1)], NOW)
    assert len(runs) == 1
    r = runs[0]
    assert (r["pipeline_name"], r["status"], r["rows_collected"], r["pipeline_source"]) == ("incidents", "SUCCESS", 57, "SATP")
    assert r["started_at"] == T0 and r["finished_at"] == T0 + dt.timedelta(minutes=1) and r["error_message"] is None


def test_BR2_run_id_is_negative_and_stable():
    logs = [L(136, "incidents", "Starting incidents", 0), L(137, "incidents", "Finished incidents — 57 new row(s) in satp_incidents", 1)]
    a, b = B.pair_runs(logs, NOW)[0], B.pair_runs(logs, NOW + dt.timedelta(hours=5))[0]
    assert a["run_id"] == -137 and a["run_id"] == b["run_id"] < 0   # never collides with the sequence, idempotent across runs


def test_BR3_interleaved_pipelines_are_paired_by_name():
    logs = [L(1, "terrorism_updates", "Starting terrorism_updates", 0), L(2, "terrorism_updates", "Finished terrorism_updates — 34 new row(s) in satp_terrorism_updates", 1),
            L(3, "incidents", "Starting incidents", 1), L(4, "incidents", "Finished incidents — 57 new row(s) in satp_incidents", 2),
            L(5, "second_sight", "Starting second_sight", 2), L(6, "second_sight", "Finished second_sight — 0 new row(s) in satp_second_sight_articles", 3)]
    runs = B.pair_runs(logs, NOW)
    assert [(r["pipeline_name"], r["rows_collected"], r["status"]) for r in runs] == [("terrorism_updates", 34, "SUCCESS"), ("incidents", 57, "SUCCESS"), ("second_sight", 0, "SUCCESS")]


def test_BR4_big_numbers_with_thousands_separators():
    runs = B.pair_runs([L(1, "incidents", "Starting incidents", 0), L(2, "incidents", "Finished incidents — 181,647 new row(s) in satp_incidents", 1)], NOW)
    assert runs[0]["rows_collected"] == 181647


def test_BR5_start_without_finish_is_partial_when_a_new_start_supersedes_it():
    logs = [L(7, "incidents", "Starting incidents", 0), L(36, "incidents", "Starting incidents", 60), L(37, "incidents", "Finished incidents — 181647 new row(s) in satp_incidents", 90)]
    runs = B.pair_runs(logs, NOW)
    assert [r["status"] for r in runs] == ["PARTIAL", "SUCCESS"]
    assert "no 'Finished'" in runs[0]["error_message"] and runs[0]["finished_at"] is None


def test_BR6_recent_unfinished_start_is_running_old_one_is_partial():
    logs = [L(1, "documents", "Starting documents", 0)]
    assert B.pair_runs(logs, T0 + dt.timedelta(minutes=30))[0]["status"] == "RUNNING"
    assert B.pair_runs(logs, T0 + dt.timedelta(hours=4))[0]["status"] == "PARTIAL"


def test_BR7_error_and_warning_lines_inside_a_run_set_its_status():
    base = [L(1, "assessments", "Starting assessments", 0)]
    fin = L(9, "assessments", "Finished assessments — 3 new row(s) in satp_assessment", 5)
    err = B.pair_runs(base + [L(2, "assessments", "HTTP 503 from portal", 2, "ERROR"), fin], NOW)[0]
    assert err["status"] == "FAILED" and err["error_message"] == "HTTP 503 from portal" and err["rows_collected"] == 3
    warn = B.pair_runs(base + [L(2, "assessments", "slow response", 2, "WARNING"), fin], NOW)[0]
    assert warn["status"] == "PARTIAL" and warn["error_message"] == "slow response"


def test_BR8_scheduler_and_unknown_pipelines_never_make_runs():
    logs = [L(1, "scheduler", "Scheduler alive — next check for daily extraction at 06:00 IST", 0), L(2, "other", "Starting other", 1), L(3, "other", "Finished other — 1 new row(s) in x", 2)]
    assert B.pair_runs(logs, NOW) == []


def test_BR9_handover_when_the_crawler_records_its_own_run():
    run = B.pair_runs([L(1, "incidents", "Starting incidents", 0), L(2, "incidents", "Finished incidents — 5 new row(s) in satp_incidents", 1)], NOW)[0]
    real_same = [{"run_id": 12, "pipeline_name": "incidents", "started_at": T0 - dt.timedelta(minutes=1), "finished_at": T0 + dt.timedelta(minutes=2)}]
    real_other_pipeline = [{"run_id": 13, "pipeline_name": "documents", "started_at": T0, "finished_at": T0 + dt.timedelta(minutes=2)}]
    real_other_day = [{"run_id": 14, "pipeline_name": "incidents", "started_at": T0 - dt.timedelta(days=1), "finished_at": T0 - dt.timedelta(days=1) + dt.timedelta(minutes=2)}]
    assert B.covered_by_real_run(run, real_same)
    assert not B.covered_by_real_run(run, real_other_pipeline)
    assert not B.covered_by_real_run(run, real_other_day)


def test_BR10_refuses_production_and_local_hosts(monkeypatch):
    for host in ("10.10.180.241", "10.10.116.215", "localhost", "127.0.0.1", ""):
        monkeypatch.setenv("BRIDGE_PGHOST", host)
        assert B.main(["--dry-run"]) == 3
