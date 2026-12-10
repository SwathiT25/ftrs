"""Plain-language layer (narrative.py) and issue grouping (issues.py), on small fixtures shaped like real runs."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from newsmon_backend import issues, narrative  # noqa: E402

T0 = datetime(2026, 11, 25, 0, tzinfo=timezone.utc)


def test_state_and_result_vocabulary():
    assert [narrative.pipeline_state(s) for s in ("HEALTHY", "HEALTHY_PARTIAL", "RUNNING", "WARNING", "CRITICAL", "STOPPED", "NOT_REPORTING")] == \
        ["WORKING", "WORKING", "RUNNING", "ATTENTION", "DOWN", "DOWN", "NOT_REPORTING"]
    assert [narrative.run_result(s) for s in ("SUCCESS", "PARTIAL", "INTERRUPTED", "STALLED", "FAILED", "RUNNING")] == \
        ["COMPLETE", "COMPLETE_WITH_ISSUES", "STOPPED_EARLY", "STOPPED_EARLY", "FAILED", "RUNNING"]
    assert narrative.worst_state(["WORKING", "DOWN", "ATTENTION"]) == "DOWN"
    assert narrative.result_label("FAILED", "Index") == "Failed at index"


def _daily(exits, status="PARTIAL"):
    return {"status": status, "exits": exits}


def test_gdelt_failed_only_if_step_fails_after_retry():
    ok = {"ingest_exit": 0, "scrape_exit": 0, "opensearch_exit": 0, "retry_scrape_exit": 0, "retry_opensearch_exit": 0}
    assert narrative.gdelt_result(_daily(ok, "SUCCESS")) == ("COMPLETE", None)
    # index failed the first time but the retry passed -> complete with issues
    assert narrative.gdelt_result(_daily({**ok, "opensearch_exit": 1}))[0] == "COMPLETE_WITH_ISSUES"
    # still failed after the retry -> Failed at Index
    assert narrative.gdelt_result(_daily({**ok, "opensearch_exit": 1, "retry_opensearch_exit": 1})) == ("FAILED", "Index")
    assert narrative.gdelt_result(_daily({**ok, "ingest_exit": 2})) == ("FAILED", "Download")
    assert narrative.gdelt_result({"status": "RUNNING", "exits": {}}) == ("RUNNING", None)
    assert narrative.gdelt_result({"status": "SKIPPED_NO_WINDOW", "exits": {}}) == ("COMPLETE", None)


def test_gdelt_breakdown_uses_retry_leftovers():
    run = {"scraping": {"outcome_counts": {"DONE": 100, "FAILED": 50, "PENDING": 10}}, "retry_scraping": {"outcome_counts": {"DONE": 20, "FAILED": 30, "PENDING": 10, "SKIPPED": 1}}}
    b = narrative.gdelt_breakdown(run)
    assert b["success"] == 120 and b["failed"] == 30 and b["remaining"] == 10 and b["empty"] == 1 and b["total"] == 161


def test_retry_successes_count_as_success_everywhere():
    first = {"DONE": 1008, "FAILED": 635, "PENDING": 70}
    retry = {"DONE": 403, "FAILED": 211, "PENDING": 92}
    f = narrative.final_outcomes(first, retry)
    assert (f["done"], f["failed"], f["pending"], f["total"], f["recovered_by_retry"]) == (1411, 211, 92, 1714, 403)
    assert f["failure_rate"] == 12.3                                   # 211 of all 1,714, not 211 of the 706 retried
    assert narrative.final_outcomes(first, None)["done"] == 1008       # no retry pass: the first pass is final
    assert narrative.final_outcomes({"DONE": 5, "SKIPPED": 2}, {"DONE": 1, "FAILED": 1})["skipped"] == 2   # not retried, still skipped


def test_screens_share_one_set_of_numbers():
    from newsmon_backend import gdelt_monitor
    run = {"scraping": {"outcome_counts": {"DONE": 1008, "FAILED": 635, "PENDING": 70}}, "retry_scraping": {"outcome_counts": {"DONE": 403, "FAILED": 211, "PENDING": 92}}}
    bar, tiles = narrative.gdelt_breakdown(run), gdelt_monitor._final_scrape(run)
    assert (bar["success"], bar["failed"], bar["remaining"], bar["total"]) == (tiles["done"], tiles["failed"], tiles["pending"], tiles["total"]) == (1411, 211, 92, 1714)
    assert tiles["first_pass"]["failed"] == 635                        # the first pass is still available


def test_sentences_have_no_internal_status_words():
    last = {"result": "STOPPED_EARLY", "sites_total": 250, "sites_success": 119, "sites_empty": 52, "sites_failed": 79, "sites_remaining": 3, "sites_in_progress": 0, "expected_sites": 253}
    text = narrative.ts_sentence("ATTENTION", last, chronic=25)
    assert "250 of 253" in text and "25 websites" in text
    for bad in ("INTERRUPTED", "STALLED", "PARTIAL", "CRITICAL", "HEALTHY"):
        assert bad not in text


def _runs(pipeline, flags, source="gdelt"):
    """flags: list of booleans, oldest first; True = the problem happened in that run."""
    return [{"id": f"{pipeline}{i}", "source": source, "pipeline": pipeline, "started_at": (T0 + timedelta(hours=i)).isoformat(), "result": "FAILED" if f else "COMPLETE",
             "result_label": "x", "raw": {}} for i, f in enumerate(flags)]


def test_issue_open_fixed_and_consecutive():
    runs = _runs("p", [True, False, True, True])
    occ = [r for r, f in zip(runs, [True, False, True, True]) if f]
    i = issues._make("k", "gdelt", "p", "t", issues.DOWN, "e", "c", occ, runs)
    assert i["state"] == "open" and i["consecutive"] == 2 and i["runs_affected"] == 3 and i["runs_checked"] == 4
    runs2 = _runs("p", [True, True, False])
    i2 = issues._make("k", "gdelt", "p", "t", issues.DOWN, "e", "c", runs2[:2], runs2)
    assert i2["state"] == "fixed" and i2["fixed_at"] == runs2[2]["started_at"] and i2["consecutive"] == 0
    assert issues._make("k", "gdelt", "p", "t", issues.DOWN, "e", "c", [], runs2) is None


def test_build_groups_gdelt_index_failures_into_one_open_issue():
    ex_bad = {"ingest_exit": 0, "scrape_exit": 0, "opensearch_exit": 1, "retry_opensearch_exit": 1, "retry_scrape_exit": 0}
    ex_ok = {k: 0 for k in ex_bad}
    daily = []
    for i, ex in enumerate([ex_ok, ex_bad, ex_bad, ex_bad]):
        daily.append({"id": f"d{i}", "source": "gdelt", "pipeline": "gdelt_hourly", "started_at": (T0 + timedelta(hours=i)).isoformat(), "result": "FAILED" if ex is ex_bad else "COMPLETE",
                      "result_label": "x", "raw": {"exits": ex, "embed_error_type": "HTTP 429 from OpenSearch", "blocked_reasons": ["OpenSearch stage blocked: index bootstrap failed"]}})
    found = issues.build({"gdelt_daily": daily, "now": T0 + timedelta(hours=5)})
    idx = [i for i in found if i["key"] == "gdelt:index"]
    assert len(idx) == 1 and idx[0]["state"] == "open" and idx[0]["runs_affected"] == 3 and idx[0]["consecutive"] == 3
    assert "429" in idx[0]["explanation"] and idx[0]["severity"] == "down"
    assert found[0]["key"] == "gdelt:index"  # open + down problems sort first


def test_data_silence_issue_only_when_volume_collapses():
    healthy = {"gdelt": {"typical_day": 60000, "last_6h": 14000, "last_at": "2026-11-25T08:00:00+00:00", "daily": []}}
    assert not [i for i in issues.build({"arrival": healthy, "now": T0}) if i["key"] == "gdelt:no_new_data"]
    broken = {"gdelt": {"typical_day": 60000, "last_6h": 5, "last_at": "2026-11-25T08:00:00+00:00", "daily": [{"day": "2026-11-24", "count": 67845}]}}
    found = [i for i in issues.build({"arrival": broken, "now": T0}) if i["key"] == "gdelt:no_new_data"]
    assert len(found) == 1 and found[0]["state"] == "open" and "15,000" in found[0]["explanation"]


def test_trusted_articles_runs_belong_to_trusted_source():
    from newsmon_backend import tracker
    run = {"run_id": "r1", "started_at": "2026-11-30T00:00:00+00:00", "finished_at": "2026-11-30T00:02:00+00:00", "status": "PARTIAL", "outcome_counts": {"DONE": 5, "FAILED": 1},
           "scrape_exit": 0, "publication_exit": 0, "opensearch_exit": 0, "trigger": "schedule"}
    daily, trusted = tracker.gdelt_summaries({"gdelt": {"daily_ingestion": [], "trusted_scraping": [run]}})
    assert daily == [] and len(trusted) == 1
    assert (trusted[0]["source"], trusted[0]["pipeline"], trusted[0]["pipeline_label"]) == ("trusted", "trusted_articles", "Trusted articles")


def test_workspace_day_and_month_use_ist_days(monkeypatch):
    from datetime import date
    from newsmon_backend import workspace
    def run(i, started, res="COMPLETE", rows=5):
        return {"id": i, "source": "satp", "pipeline": "incidents", "pipeline_label": "Incidents", "result": res, "result_label": res, "started_at": started,
                "finished_at": started, "duration_seconds": 3, "raw": {"rows_new": rows, "warnings": [], "errors": []}}
    runs = [run("a", "2026-11-28T18:40:00+00:00"), run("b", "2026-11-29T00:30:00+00:00", "FAILED", 7), run("c", "2026-11-27T00:30:00+00:00")]
    monkeypatch.setattr(workspace.tracker, "load", lambda: {})
    monkeypatch.setattr(workspace, "_runs", lambda source, ctx: sorted(runs, key=lambda r: r["started_at"]))
    d = workspace.day("satp", date(2026, 11, 29))                  # a (18:40 UTC = 00:10 IST on the 29th) and b belong to the 29th
    assert d["totals"]["runs"] == 2 and d["totals"]["failed"] == 1 and d["totals"]["new_articles"] == 12 and sum(d["chart"]["hours"]) == 12
    assert d["progress"]["rows"][0]["result"] == "FAILED"          # the worst result of the day
    m = workspace.month("satp", 2026, 11)
    by = {x["date"]: x for x in m["days"]}
    assert by["2026-11-29"]["runs"] == 2 and by["2026-11-29"]["worst_result"] == "FAILED" and by["2026-11-28"]["runs"] == 0 and by["2026-11-26"]["has_run_log"] is False


def test_cache_never_makes_a_request_wait_for_a_refresh(monkeypatch):
    import threading, time
    from newsmon_backend import tracker
    tracker._CACHE.clear(); tracker._REFRESHING.clear()
    calls = []
    gate = threading.Event()

    def slow():
        calls.append(1)
        if len(calls) > 1:
            gate.wait(2)                                 # the refresh is slow
        return f"value-{len(calls)}"

    assert tracker._cached("k", 0.01, slow) == "value-1"          # the first call computes inline
    time.sleep(0.05)
    started = time.time()
    assert tracker._cached("k", 0.01, slow) == "value-1"          # stale: returned at once, refresh starts in the background
    assert time.time() - started < 0.5
    assert tracker._cached("k", 0.01, slow) == "value-1"          # a second request does not start a second refresh
    gate.set(); time.sleep(0.2)
    assert len(calls) == 2 and tracker._cached("k", 5, slow) == "value-2"
