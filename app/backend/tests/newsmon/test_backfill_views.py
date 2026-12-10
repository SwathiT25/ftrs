"""Backfill / catch-up and retry handling in the News Monitoring views (2026-12-08).
No database: only pure functions and canned rows.

Covers: a GDELT run belongs to the day of the hour it covers, not the day it ran; a failed attempt is dropped when a later attempt of
the same window succeeded; the retry pass's SKIPPED is not added to the first pass's; PARTIAL_SUCCESS / BLOCKED site results are
normalised to the three outcomes the UI knows; a run's article window runs on to the next run's start."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from newsmon_backend import db_source as d  # noqa: E402
from newsmon_backend import narrative, workspace  # noqa: E402

UTC = timezone.utc


def run(rid, status, started, ws="2026-12-04T00:30:00+00:00", we="2026-12-04T01:30:00+00:00"):
    return {"run_id": rid, "status": status, "started_at": started, "finished_at": started, "window_start": ws, "window_end": we}


# ------------------------- failed attempt, later success -------------------------

def test_failed_attempt_is_dropped_when_the_same_window_later_succeeds():
    daily = [run("a", "FAILED", "2026-12-04T02:27:26+00:00"), run("b", "SUCCESS", "2026-12-04T02:27:56+00:00")]
    out = d.supersede_gdelt_attempts(daily)
    assert [r["run_id"] for r in out] == ["b"]
    assert out[0]["attempts"] == 2
    assert out[0]["earlier_attempts"][0]["run_id"] == "a"


def test_a_window_that_never_succeeded_keeps_every_attempt():
    daily = [run("a", "FAILED", "2026-12-04T02:00:00+00:00"), run("b", "FAILED", "2026-12-04T03:00:00+00:00")]
    assert [r["run_id"] for r in d.supersede_gdelt_attempts(daily)] == ["a", "b"]


def test_a_success_followed_by_a_failed_rerun_is_not_hidden():
    daily = [run("a", "SUCCESS", "2026-12-04T02:00:00+00:00"), run("b", "FAILED", "2026-12-04T03:00:00+00:00")]
    assert [r["run_id"] for r in d.supersede_gdelt_attempts(daily)] == ["a", "b"]


def test_different_windows_never_supersede_each_other():
    daily = [run("a", "FAILED", "2026-12-04T02:00:00+00:00"),
             run("b", "SUCCESS", "2026-12-04T03:00:00+00:00", ws="2026-12-04T01:30:00+00:00", we="2026-12-04T02:30:00+00:00")]
    assert [r["run_id"] for r in d.supersede_gdelt_attempts(daily)] == ["a", "b"]


def test_runs_without_a_window_are_left_alone():
    daily = [run("a", "FAILED", "2026-12-04T02:00:00+00:00", ws=None, we=None), run("b", "SUCCESS", "2026-12-04T03:00:00+00:00", ws=None, we=None)]
    assert len(d.supersede_gdelt_attempts(daily)) == 2


# ------------------------------ day grouping ------------------------------

def summary(rid, started, window_start=None):
    return {"run_id": rid, "started_at": started, "raw": {"window_start": window_start} if window_start else {}}


def test_gdelt_run_is_grouped_under_the_day_of_its_data_window():
    # window 18:30Z on 04/12 = 00:00 IST on 05/12; it ran at 08:00 IST on 06/12 (catch-up after downtime)
    runs = [summary("late", "2026-12-06T02:30:00+00:00", "2026-12-04T18:30:00+00:00"),
            summary("same-day", "2026-12-05T05:00:00+00:00", "2026-12-05T03:30:00+00:00")]
    grouped = workspace._group_by_day(runs)
    assert sorted(grouped) == ["2026-12-05"]
    late = next(r for r in grouped["2026-12-05"] if r["run_id"] == "late")
    assert late["processed_late"] is True and late["ran_on"] == "2026-12-06"
    assert "processed_late" not in next(r for r in grouped["2026-12-05"] if r["run_id"] == "same-day")


def test_runs_without_a_window_are_grouped_by_when_they_ran():
    grouped = workspace._group_by_day([summary("satp", "2026-12-06T02:30:00+00:00")])
    assert list(grouped) == ["2026-12-06"]


# --------------------------- URL outcomes after retry ---------------------------

def test_retry_pass_skipped_urls_are_counted_once():
    first = {"DONE": 4230, "FAILED": 876, "PENDING": 10, "SKIPPED": 14}
    retry = {"DONE": 182, "FAILED": 694, "PENDING": 10, "SKIPPED": 14}      # real run, 08/12 13:30Z window
    out = narrative.final_outcomes(first, retry)
    assert out["skipped"] == 14 and out["done"] == 4412 and out["failed"] == 694
    assert out["total"] == sum(first.values())                                  # the URL set did not grow


def test_skipped_falls_back_to_the_first_pass_when_the_retry_reports_none():
    out = narrative.final_outcomes({"DONE": 5, "SKIPPED": 3}, {"DONE": 1, "FAILED": 2})
    assert out["skipped"] == 3


# ------------------------ trusted-source site statuses ------------------------

def test_partial_success_and_blocked_are_shown_as_the_outcomes_the_ui_knows():
    assert d._norm_status("PARTIAL_SUCCESS") == "SUCCESS"
    assert d._norm_status("BLOCKED") == "FAILED"
    assert d._norm_status("EMPTY") == "EMPTY"
    assert d._norm_status(None) is None


def test_result_regex_sees_all_five_statuses():
    import re
    pat = re.compile(d._SITE_RESULT_SQL)
    for st in ("SUCCESS", "EMPTY", "FAILED", "PARTIAL_SUCCESS", "BLOCKED"):
        assert pat.search(f"SITE  example.org | status={st} adapter=- discovered=0")


# ----------------------- articles credited to the right run -----------------------

def test_run_window_runs_on_to_the_start_of_the_next_run():
    r = {"started_at": "2026-12-08T00:01:00+00:00", "last_log_at": "2026-12-08T01:07:00+00:00"}
    nxt = datetime(2026, 12, 8, 16, 7, 12, tzinfo=UTC)
    a, b = d._run_window(r, nxt)
    assert a == datetime(2026, 12, 8, 0, 1, tzinfo=UTC)
    assert b == nxt                                                           # 1,132 articles synced 2 s before this were credited to nobody
    assert d._run_window(r)[1] == datetime(2026, 12, 8, 1, 17, tzinfo=UTC)    # last run of the list: unchanged +10 min
    # a next run that starts before the old end never shortens the window
    assert d._run_window(r, datetime(2026, 12, 8, 1, 10, tzinfo=UTC))[1] == datetime(2026, 12, 8, 1, 17, tzinfo=UTC)


# ------------------------- missed schedule slots (Trusted Source) -------------------------

def test_missed_slot_lines_are_parsed_and_junk_is_ignored(monkeypatch):
    rows = [
        {"message": "[ab12cd34] trusted_sources_scheduler | SLOT MISSED slot=2026-12-08T10:30:00+00:00 schedule_id=1 reason=offline_overdue next=2026-12-08T18:30:00+00:00",
         "logged_at": datetime(2026, 12, 8, 16, 5, tzinfo=UTC)},
        {"message": "SLOT MISSED but not in the expected shape", "logged_at": datetime(2026, 12, 8, 16, 6, tzinfo=UTC)},
    ]
    monkeypatch.setattr(d, "_query", lambda sql, params=(): rows)
    out = d.ts_missed_slots(datetime(2026, 12, 8, tzinfo=UTC), datetime(2026, 12, 9, tzinfo=UTC))
    assert len(out) == 1
    assert out[0]["reason"] == "offline_overdue" and out[0]["schedule_id"] == "1"
    assert out[0]["slot"].startswith("2026-12-08T10:30")


def test_missed_slots_degrade_to_empty_when_the_log_table_is_unreachable(monkeypatch):
    def boom(sql, params=()):
        raise d.DbSourceError("down")
    monkeypatch.setattr(d, "_query", boom)
    assert d.ts_missed_slots(datetime(2026, 12, 8, tzinfo=UTC), datetime(2026, 12, 9, tzinfo=UTC)) == []


def test_scheduler_lines_never_count_as_runs():
    src = Path(d.__file__).read_text()
    # every "latest N runs" sub-select and the per-run listing must exclude the scheduler's own pseudo-runs
    assert src.count("pipeline_name <> 'trusted_sources_scheduler'") >= 6
