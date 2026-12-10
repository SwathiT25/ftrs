"""The monitor's health: one verdict with reasons, built from plain checks. Pure functions, no database."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fortress.modules.osm.application import monitor_health as mh

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def iso(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).isoformat()


def area(name="Arunachal Pradesh", read_h=1.0, found=17, err=None, active=True):
    return {"name": name, "active": active, "last_read": (NOW - timedelta(hours=read_h)).replace(tzinfo=None) if read_h is not None else None, "last_found": found, "last_error": err}


def collector(**kw):
    base = {"configured": True, "reason": None, "paused": False, "next_run": iso(-10), "last_success": iso(2), "schedule": "daily", "time_limit_s": 21600,
            "last_run": {"status": "ok", "started_at": iso(2.05), "finished_at": iso(2), "rows_in": 17, "error": None}, "active_request": None}
    base.update(kw)
    return base


GOOD_Q = {"total": 100, "with_editor": 100, "with_changeset": 100, "with_comment": 80}


def report(**kw):
    args = dict(areas=[area(), area("Aksai Chin", found=0)], collector=collector(), collector_error=None, runs=[], dead_letters=0, quality=GOOD_Q, mail_configured=True, now=NOW)
    args.update(kw)
    return mh.build(**args)


def by_id(r):
    return {c["id"]: c for c in r["checks"]}


def test_everything_fine_is_ok_and_says_so():
    r = report()
    assert r["overall"]["status"] == "ok" and r["overall"]["headline"] == "All checks pass" and r["overall"]["reasons"] == []
    assert {c["status"] for c in r["checks"]} == {"ok"} and r["overall"]["counts"]["ok"] == len(r["checks"])


def test_an_unreachable_collector_is_a_failure_with_what_to_do():
    r = report(collector=None, collector_error="The ingestion service cannot be reached: ConnectError")
    c = by_id(r)["collector"]
    assert c["status"] == "fail" and "cannot be reached" in c["detail"] and "doctor" in c["hint"]
    assert r["overall"]["status"] == "fail" and r["overall"]["headline"] == "Not working properly" and r["overall"]["reasons"][0].startswith("Collector")


def test_a_collector_without_the_osm_feed_is_a_failure():
    assert by_id(report(collector=collector(configured=False, reason="INGEST_DELIVERY_BASE_URL is not set")))["collector"]["detail"] == "INGEST_DELIVERY_BASE_URL is not set"


def test_nothing_watched_is_a_failure_this_was_the_original_silent_problem():
    r = report(areas=[])
    assert by_id(r)["watch"]["status"] == "fail" and "nothing can be found" in by_id(r)["watch"]["detail"] and r["overall"]["status"] == "fail"


def test_never_read_yet_is_neutral_not_a_failure():
    r = report(areas=[area(read_h=None, found=None), area("Aksai Chin", read_h=None, found=None)], collector=collector(last_success=None, last_run=None))
    assert by_id(r)["regions"]["status"] == "none" and by_id(r)["recent"]["status"] == "none"
    assert r["overall"]["status"] == "none" and r["overall"]["headline"] == "Waiting for the first check to finish"


def test_a_paused_schedule_is_a_warning():
    r = report(collector=collector(paused=True))
    assert by_id(r)["schedule"]["status"] == "warn" and "Resume" in by_id(r)["schedule"]["hint"] and r["overall"]["status"] == "warn"


@pytest.mark.parametrize("hours,status", [(3, "ok"), (26, "ok"), (30, "warn"), (50, "warn"), (55, "fail"), (200, "fail")])
def test_how_late_the_last_good_check_is(hours, status):
    assert by_id(report(collector=collector(last_success=iso(hours))))["recent"]["status"] == status


def test_the_last_run_result_is_reported_in_words():
    ok = lambda s, e=None: by_id(report(collector=collector(last_run={"status": s, "started_at": iso(1.1), "finished_at": iso(1), "error": e})))["last_run"]
    assert ok("ok")["status"] == "ok" and ok("idle")["status"] == "ok" and "no area" in ok("idle")["detail"]
    assert ok("partial", "an optional stage failed")["status"] == "warn" and ok("cancelled")["status"] == "warn"
    f = ok("failed", "required stage 'fetch_changes' failed")
    assert f["status"] == "fail" and "fetch_changes" in f["detail"]
    running = by_id(report(collector=collector(active_request={"state": "running"})))["last_run"]
    assert running["status"] == "info" and "running now" in running["detail"]
    assert "queued" in by_id(report(collector=collector(active_request={"state": "queued"})))["last_run"]["detail"]


def test_areas_that_failed_or_went_stale_are_named():
    r = report(areas=[area("Good"), area("Broken", err="Overpass timed out", read_h=None, found=None), area("Old", read_h=60)])
    c = by_id(r)["regions"]
    assert c["status"] == "fail" and "Broken" in c["detail"] and "1 could not be read" in c["detail"]
    late = by_id(report(areas=[area("Good"), area("Old", read_h=60)]))["regions"]
    assert late["status"] == "warn" and "Old" in late["detail"]
    paused = by_id(report(areas=[area("Good"), area("Off", active=False)]))["regions"]
    assert paused["status"] == "ok" and "1 paused" in paused["detail"]


def test_region_cards_say_why():
    assert mh.region_status(area(), NOW) == ("ok", "Read 60 min ago: 17 object(s) edited in the window.")
    assert mh.region_status(area(err="HTTP 504"), NOW) == ("fail", "The last attempt failed: HTTP 504")
    assert mh.region_status(area(read_h=None, found=None), NOW)[0] == "none" and "Not read yet" in mh.region_status(area(read_h=None, found=None), NOW)[1]
    s, why = mh.region_status(area(read_h=60), NOW)
    assert s == "warn" and "60 h" in why and "every 24 h" in why
    assert mh.region_status(area(active=False), NOW)[0] == "none" and "Paused" in mh.region_status(area(active=False), NOW)[1]


def test_lost_openstreetmap_metadata_is_caught():
    """The old monitor showed every edit as version 1 with no editor: this is the check that would have said so."""
    lost = by_id(report(quality={"total": 300, "with_editor": 0, "with_changeset": 0, "with_comment": 0}))["complete"]
    assert lost["status"] == "fail" and "0% have an editor" in lost["detail"] and "out meta center" in lost["hint"]
    assert by_id(report(quality={"total": 100, "with_editor": 70, "with_changeset": 95, "with_comment": 10}))["complete"]["status"] == "warn"
    assert "complete" not in by_id(report(quality={"total": 0, "with_editor": 0, "with_changeset": 0, "with_comment": 0}))      # nothing stored: nothing to judge


def test_undelivered_work_is_counted():
    assert by_id(report(dead_letters=0))["deliveries"]["status"] == "ok"
    d = by_id(report(dead_letters=3))["deliveries"]
    assert d["status"] == "warn" and "3 item(s)" in d["detail"] and "Retry" in d["hint"]
    assert by_id(report(dead_letters=80))["deliveries"]["status"] == "fail"
    assert "deliveries" not in by_id(report(dead_letters=None))                                                                    # the collector could not say


def test_mail_off_is_information_not_a_pipeline_problem_and_a_long_run_is_noticed():
    m = by_id(report(mail_configured=False))["mail"]
    assert m["status"] == "info" and "bell" in m["detail"] and report(mail_configured=False)["overall"]["status"] == "ok"
    assert "bell" in m["detail"] and "SMTP" in m["hint"]
    slow = collector(last_run={"status": "ok", "started_at": iso(8), "finished_at": iso(2), "rows_in": 9, "error": None}, time_limit_s=21600)
    assert by_id(report(collector=slow))["duration"]["status"] == "warn"
    assert "duration" not in by_id(report())


def test_the_overall_status_is_the_worst_check_and_lists_the_worst_reasons_first():
    r = report(collector=collector(paused=True, last_success=iso(100)), dead_letters=3, mail_configured=False)
    assert r["overall"]["status"] == "fail"
    assert r["overall"]["reasons"][0].startswith("A check ran recently") and len(r["overall"]["reasons"]) == 3
    assert r["overall"]["counts"]["fail"] == 1 and r["overall"]["counts"]["warn"] == 2


def test_recent_runs_are_trimmed_and_carry_their_duration():
    runs = [{"run_id": i, "status": "ok", "started_at": iso(i + 0.5), "finished_at": iso(i), "rows_in": i, "rows_out": 0, "error": None} for i in range(1, 12)]
    r = report(runs=runs)["recent_runs"]
    assert len(r) == 8 and r[0]["seconds"] == 1800 and r[0]["run_id"] == 1
    assert report(runs=[{"run_id": 1, "status": "failed", "started_at": iso(1), "finished_at": None, "error": "x"}])["recent_runs"][0]["seconds"] is None


def test_a_run_cut_off_by_a_restart_is_a_warning_that_heals_by_itself_not_a_failure():
    last = lambda st, **kw: {"status": st, "started_at": iso(1.1), "finished_at": iso(1), "error": "interrupted by a restart"}
    r = by_id(report(collector=collector(last_run=last("interrupted"), failure_streak=1, retry_at=(NOW + timedelta(minutes=9)).isoformat())))["last_run"]
    assert r["status"] == "warn" and "cut off by a restart" in r["detail"] and "again by itself in 9 min" in r["detail"]
    old = by_id(report(collector=collector(last_run=last("failed"), failure_streak=1, retry_at=(NOW + timedelta(minutes=9)).isoformat())))["last_run"]   # runs recorded before the 'interrupted' status existed
    assert old["status"] == "warn"
    real = by_id(report(collector=collector(last_run={"status": "failed", "started_at": iso(1.1), "finished_at": iso(1), "error": "required stage 'fetch_changes' failed"}, failure_streak=3, retry_at=iso(-1))))["last_run"]
    assert real["status"] == "fail" and "failed 3 times in a row" in real["detail"]
    assert "again by itself" not in by_id(report(collector=collector(paused=True, last_run=last("interrupted"))))["last_run"]["detail"]


def test_a_run_in_progress_is_information_not_a_failure():
    r = report(collector=collector(last_run={"status": "running", "started_at": iso(0.3), "finished_at": None, "error": None, "progress": "history of object 3 of 40"}))
    c = by_id(r)["last_run"]
    assert c["status"] == "info" and "Running now" in c["detail"] and "history of object 3 of 40" in c["detail"] and r["overall"]["status"] == "ok"
