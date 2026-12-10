"""Daily digest: a late-evening send time keeps its retries and 6 h grace past local midnight; settings saved after a
slot do not inherit it; the report date follows the slot; any send failure is recorded and releases the claim."""

import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from summarizer_backend.services import scheduler as sch  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def _settings(**kw):
    base = {"user_id": 43, "enabled": True, "send_time": "23:50", "timezone": "Asia/Kolkata",
            "keyword": "x", "to_emails": ["a@example.test"], "updated_at": "2026-10-01T00:00:00+00:00"}
    base.update(kw)
    return base


def test_late_evening_digest_is_still_due_after_midnight(monkeypatch):
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda u, since: (False, 1, None))
    now = datetime(2026, 10, 18, 0, 30, tzinfo=IST)                      # 40 min after yesterday's 23:50 slot
    local_now, slot = sch._local_send_time(_settings(), now)
    assert slot == datetime(2026, 10, 17, 23, 50, tzinfo=IST)
    assert sch._is_due(_settings(), now)


def test_catch_up_stops_when_the_window_has_passed(monkeypatch):
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda u, since: (False, 0, None))
    now = datetime(2026, 10, 18, 6, 0, tzinfo=IST)                       # 6 h 10 min after the 23:50 slot
    _, slot = sch._local_send_time(_settings(), now)
    assert slot == datetime(2026, 10, 18, 23, 50, tzinfo=IST)           # back to today's (future) slot
    assert not sch._is_due(_settings(), now)


def test_settings_saved_after_the_slot_do_not_inherit_it(monkeypatch):
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda u, since: (False, 0, None))
    saved_at_0200 = datetime(2026, 10, 18, 2, 0, tzinfo=IST).astimezone(timezone.utc).isoformat()
    s = _settings(send_time="22:00", updated_at=saved_at_0200)
    now = datetime(2026, 10, 18, 2, 30, tzinfo=IST)
    assert not sch._is_due(s, now)                                       # no catch-up for "yesterday 22:00"


def test_the_ordinary_daytime_case_is_unchanged(monkeypatch):
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda u, since: (False, 0, None))
    s = _settings(send_time="07:00")
    assert not sch._is_due(s, datetime(2026, 10, 18, 6, 59, tzinfo=IST))
    assert sch._is_due(s, datetime(2026, 10, 18, 7, 1, tzinfo=IST))
    assert sch._local_send_time(s, datetime(2026, 10, 18, 7, 1, tzinfo=IST))[1] == datetime(2026, 10, 18, 7, 0, tzinfo=IST)


def _run_at(monkeypatch, local_now, *, send_raises=None, force=False):
    seen = {"history": [], "released": [], "claims": []}
    monkeypatch.setattr(sch.digest_store, "load_settings", lambda uid: _settings())
    monkeypatch.setattr(sch.digest_store, "already_ran", lambda uid, since: False)
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda uid, since: (False, 0, None))
    monkeypatch.setattr(sch.digest_store, "append_history", lambda uid, e: seen["history"].append(e) or e)
    monkeypatch.setattr(sch.digest_store, "claim_send", lambda uid, at, who: seen["claims"].append(at) or True)
    monkeypatch.setattr(sch.digest_store, "release_send", lambda uid, at: seen["released"].append(at))
    monkeypatch.setattr(sch.gdelt_filters, "country_names", lambda codes: [])
    monkeypatch.setattr(sch.taxonomy_v4, "search_specs", lambda codes: ([], []))
    monkeypatch.setattr(sch, "search_and_summarize", lambda *a, **k: {
        "count": 1, "events": [], "summary": "s", "all_sources": [], "summary_sources": []})

    def fake_send(**kw):
        seen["report_date"] = kw["report_date"]
        if send_raises:
            raise send_raises

    monkeypatch.setattr(sch, "send_digest_email", fake_send)

    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return local_now.astimezone(tz) if tz else local_now

    monkeypatch.setattr(sch, "datetime", _Now)
    result = sch._run_digest_job_locked(43, force=force)
    return seen, result


def test_a_caught_up_digest_is_dated_by_its_slot_not_by_the_clock(monkeypatch):
    seen, _ = _run_at(monkeypatch, datetime(2026, 10, 18, 0, 30, tzinfo=IST))
    assert seen["report_date"] == "2026-10-17"
    assert seen["claims"] == [datetime(2026, 10, 17, 23, 50, tzinfo=IST)]


def test_send_test_now_is_dated_by_the_clock(monkeypatch):
    seen, _ = _run_at(monkeypatch, datetime(2026, 10, 18, 0, 30, tzinfo=IST), force=True)
    assert seen["report_date"] == "2026-10-18"
    assert seen["claims"] == []                                          # a test send is never claimed


def test_an_unexpected_send_error_is_recorded_and_releases_the_claim(monkeypatch):
    seen, result = _run_at(monkeypatch, datetime(2026, 10, 17, 23, 55, tzinfo=IST), send_raises=ValueError("template broke"))
    assert seen["history"][0]["status"] == "failed" and "template broke" in seen["history"][0]["error"]
    assert seen["released"] == seen["claims"] == [datetime(2026, 10, 17, 23, 50, tzinfo=IST)]


# --- strict summarization: an LLM outage is a failure, not a report ---------------------------------------------

def test_digest_asks_for_strict_summarization(monkeypatch):
    captured = {}
    monkeypatch.setattr(sch.digest_store, "load_settings", lambda uid: _settings())
    monkeypatch.setattr(sch.digest_store, "already_ran", lambda uid, since: False)
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda uid, since: (False, 0, None))
    monkeypatch.setattr(sch.digest_store, "append_history", lambda uid, e: e)
    monkeypatch.setattr(sch.gdelt_filters, "country_names", lambda codes: [])
    monkeypatch.setattr(sch.taxonomy_v4, "search_specs", lambda codes: ([], []))
    monkeypatch.setattr(sch, "search_and_summarize", lambda *a, **k: captured.update(k) or
                        {"count": 0, "events": [], "summary": "", "all_sources": []})
    sch._run_digest_job_locked(43, force=True)
    assert captured.get("strict") is True


def test_an_llm_failure_under_strict_raises_and_a_digest_records_it_as_failed(monkeypatch):
    seen = {}
    monkeypatch.setattr(sch.digest_store, "load_settings", lambda uid: _settings())
    monkeypatch.setattr(sch.digest_store, "already_ran", lambda uid, since: False)
    monkeypatch.setattr(sch.digest_store, "append_history", lambda uid, e: seen.update(entry=e) or e)
    monkeypatch.setattr(sch.gdelt_filters, "country_names", lambda codes: [])
    monkeypatch.setattr(sch.taxonomy_v4, "search_specs", lambda codes: ([], []))

    from summarizer_backend.services.summarizer_service import SummarizerError

    def boom(*a, **k):
        raise SummarizerError("summarization LLM call failed")

    monkeypatch.setattr(sch, "search_and_summarize", boom)
    monkeypatch.setattr(sch, "send_digest_email", lambda **kw: (_ for _ in ()).throw(AssertionError("must not mail")))
    sch._run_digest_job_locked(43, force=True)
    assert seen["entry"]["status"] == "failed" and "LLM" in seen["entry"]["error"]
