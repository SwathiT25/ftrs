"""Daily digest tracking: failure categories, the status card's states, what a run records, and a store that keeps
working whether or not the tracking columns exist yet.

Offline: no database. The store runs against a recording fake connection."""

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from summarizer_backend.services import digest_store as store  # noqa: E402
from summarizer_backend.services import scheduler as sch  # noqa: E402
from summarizer_backend.services.emailer import EmailError  # noqa: E402
from summarizer_backend.services.summarizer_service import SummarizerError  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
WS = re.compile(r"\s+")


# --- failure categories ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("exc, kind", [
    (EmailError("daily limit", kind="quota"), "smtp_quota"),
    (EmailError("535", kind="auth"), "smtp_auth"),
    (EmailError("timed out", kind="transient"), "smtp_transient"),
    (EmailError("SMTP_USER missing", kind="config"), "smtp_config"),
    (EmailError("recipient rejected", kind="permanent"), "smtp_rejected"),
    (EmailError("odd", kind="something-new"), "smtp_rejected"),
    (SummarizerError("summarization LLM call failed for keyword='x': timeout"), "llm_unavailable"),
    (SummarizerError("search failed for keyword='x': OpenSearch timeout"), "search_unavailable"),
    (RuntimeError("could not connect to server: Connection refused"), "database"),
    (ValueError("template broke"), "other"),
    ("plain text with an LLM mention", "llm_unavailable"),
])
def test_classify_error(exc, kind):
    assert sch.classify_error(exc) == kind


# --- the status card -------------------------------------------------------------------------------------------

def settings(**kw):
    base = {"user_id": 1, "enabled": True, "send_time": "07:00", "timezone": "Asia/Kolkata", "keyword": "x",
            "to_emails": ["a@example.test"], "taxonomy_codes": [], "countries": [],
            "updated_at": "2026-10-01T00:00:00+00:00"}
    base.update(kw)
    return base


def run(status, at, **kw):
    e = {"id": f"id-{at.isoformat()}-{status}", "date": at.date().isoformat(), "keyword": "x", "count": 3,
         "status": status, "error": None, "sent_at": at.astimezone(UTC).isoformat(), "run_type": "scheduled"}
    e.update(kw)
    return e


def status(s, history, now):
    return sch.build_status(s, sorted(history, key=lambda e: e["sent_at"], reverse=True), now)


def test_not_configured():
    out = sch.build_status(None, [], datetime(2026, 10, 18, 9, 0, tzinfo=IST))
    assert out["configured"] is False and out["state"] == "not_configured" and out["next_run"] is None


def test_waiting_for_todays_send_time():
    out = status(settings(), [run("sent", datetime(2026, 10, 17, 7, 1, tzinfo=IST))], datetime(2026, 10, 18, 6, 0, tzinfo=IST))
    assert out["state"] == "scheduled"
    assert out["next_run"] == datetime(2026, 10, 18, 7, 0, tzinfo=IST).isoformat()
    assert out["last_success"]["status"] == "sent" and out["totals"]["sent"] == 1


def test_due_right_after_the_send_time():
    out = status(settings(), [], datetime(2026, 10, 18, 7, 0, 30, tzinfo=IST))
    assert out["state"] == "due" and out["attempts_in_slot"] == 0


def test_done_for_today_points_at_tomorrow():
    out = status(settings(), [run("sent", datetime(2026, 10, 18, 7, 1, tzinfo=IST))], datetime(2026, 10, 18, 9, 0, tzinfo=IST))
    assert out["state"] == "sent"
    assert out["next_run"] == datetime(2026, 10, 19, 7, 0, tzinfo=IST).isoformat()


def test_nothing_matched_also_counts_as_done():
    out = status(settings(), [run("no_results", datetime(2026, 10, 18, 7, 1, tzinfo=IST), count=0)], datetime(2026, 10, 18, 9, 0, tzinfo=IST))
    assert out["state"] == "sent" and out["totals"]["no_results"] == 1


def test_a_failed_attempt_waits_out_the_retry_gap():
    failed_at = datetime(2026, 10, 18, 7, 1, tzinfo=IST)
    out = status(settings(), [run("failed", failed_at, error="boom", error_kind="smtp_quota", attempt=1)],
                 datetime(2026, 10, 18, 7, 5, tzinfo=IST))
    assert out["state"] == "retrying" and out["attempts_in_slot"] == 1
    assert datetime.fromisoformat(out["next_retry_at"]) == failed_at + sch._RETRY_GAP     # same instant, any offset
    assert out["failures_in_a_row"] == 1


def test_a_retry_that_is_overdue_runs_now_not_in_the_past():
    now = datetime(2026, 10, 18, 8, 0, tzinfo=IST)
    out = status(settings(), [run("failed", datetime(2026, 10, 18, 7, 1, tzinfo=IST), attempt=1)], now)
    assert out["state"] == "retrying" and datetime.fromisoformat(out["next_retry_at"]) == now


def test_gives_up_after_the_attempt_cap_and_points_at_tomorrow():
    fails = [run("failed", datetime(2026, 10, 18, 7, m, tzinfo=IST), attempt=i + 1) for i, m in enumerate((1, 20, 40))]
    out = status(settings(), fails, datetime(2026, 10, 18, 9, 0, tzinfo=IST))
    assert out["state"] == "gave_up" and out["attempts_in_slot"] == sch._MAX_FAILED_ATTEMPTS
    assert out["next_run"] == datetime(2026, 10, 19, 7, 0, tzinfo=IST).isoformat()


def test_catch_up_window_over_without_a_send_is_missed():
    out = status(settings(), [], datetime(2026, 10, 18, 14, 0, tzinfo=IST))      # 7 h after 07:00, nothing ran
    assert out["state"] == "missed" and out["next_run"] == datetime(2026, 10, 19, 7, 0, tzinfo=IST).isoformat()


def test_paused_has_no_next_run():
    out = status(settings(enabled=False), [], datetime(2026, 10, 18, 6, 0, tzinfo=IST))
    assert out["state"] == "paused" and out["next_run"] is None and out["enabled"] is False


def test_a_test_send_never_marks_the_scheduled_digest_done_or_failed():
    history = [run("sent", datetime(2026, 10, 18, 7, 30, tzinfo=IST), run_type="test"),
               run("failed", datetime(2026, 10, 18, 7, 40, tzinfo=IST), run_type="test")]
    out = status(settings(), history, datetime(2026, 10, 18, 7, 50, tzinfo=IST))
    assert out["state"] == "due"                       # the scheduled digest is still owed
    assert out["attempts_in_slot"] == 0 and out["failures_in_a_row"] == 0
    assert out["totals"]["tests"] == 2 and out["totals"]["sent"] == 0


def test_rows_from_before_tracking_count_as_scheduled():
    legacy = {"id": "old", "date": "2026-10-18", "keyword": "x", "count": 2, "status": "sent", "error": None,
              "sent_at": datetime(2026, 10, 18, 7, 1, tzinfo=IST).astimezone(UTC).isoformat()}
    out = status(settings(), [legacy], datetime(2026, 10, 18, 9, 0, tzinfo=IST))
    assert out["state"] == "sent"


def test_a_late_evening_slot_is_still_tracked_after_midnight():
    s = settings(send_time="23:50")
    out = status(s, [run("failed", datetime(2026, 10, 17, 23, 55, tzinfo=IST), attempt=1)], datetime(2026, 10, 18, 0, 30, tzinfo=IST))
    assert out["state"] == "retrying" and out["slot"] == datetime(2026, 10, 17, 23, 50, tzinfo=IST).isoformat()


def test_the_status_carries_the_settings_the_card_shows():
    out = status(settings(to_emails=["a@example.test", "b@example.test"], send_time="19:45"), [], datetime(2026, 10, 18, 6, 0, tzinfo=IST))
    assert out["settings"]["to_emails"] == ["a@example.test", "b@example.test"] and out["settings"]["send_time"] == "19:45"
    assert out["max_attempts"] == sch._MAX_FAILED_ATTEMPTS and out["retry_gap_minutes"] == 15


# --- what a run records ----------------------------------------------------------------------------------------

def _run_job(monkeypatch, *, force, now, send_raises=None, search_raises=None, failed_so_far=0):
    appended = []
    monkeypatch.setattr(sch.digest_store, "load_settings", lambda uid: settings(keyword="x"))
    monkeypatch.setattr(sch.digest_store, "already_ran", lambda uid, since: False)
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda uid, since: (False, failed_so_far, None))
    monkeypatch.setattr(sch.digest_store, "claim_send", lambda *a: True)
    monkeypatch.setattr(sch.digest_store, "release_send", lambda *a: None)
    monkeypatch.setattr(sch.digest_store, "append_history", lambda uid, e: appended.append(e) or e)
    monkeypatch.setattr(sch.gdelt_filters, "country_names", lambda codes: [])
    monkeypatch.setattr(sch.taxonomy_v4, "search_specs", lambda codes: ([], []))
    seen = {}

    def fake_search(*a, **k):
        seen.update(k)
        if search_raises:
            raise search_raises
        return {"count": 2, "events": [], "summary": "s", "all_sources": [], "summary_sources": []}

    def fake_send(**kw):
        if send_raises:
            raise send_raises

    monkeypatch.setattr(sch, "search_and_summarize", fake_search)
    monkeypatch.setattr(sch, "send_digest_email", fake_send)

    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now

    monkeypatch.setattr(sch, "datetime", _Now)
    sch._run_digest_job_locked(1, force=force)
    return appended[0], seen


def test_a_scheduled_run_records_slot_recipients_and_attempt(monkeypatch):
    e, _ = _run_job(monkeypatch, force=False, now=datetime(2026, 10, 18, 7, 20, tzinfo=IST), failed_so_far=1)
    assert e["status"] == "sent" and e["run_type"] == "scheduled" and e["attempt"] == 2
    assert e["scheduled_for"] == datetime(2026, 10, 18, 7, 0, tzinfo=IST).isoformat()
    assert e["recipients"] == ["a@example.test"] and e.get("error_kind") is None


def test_a_test_run_is_marked_as_a_test_with_no_slot_or_attempt(monkeypatch):
    e, _ = _run_job(monkeypatch, force=True, now=datetime(2026, 10, 18, 7, 20, tzinfo=IST))
    assert e["run_type"] == "test" and e["scheduled_for"] is None and e["attempt"] is None


def test_a_failed_send_records_its_category(monkeypatch):
    e, _ = _run_job(monkeypatch, force=False, now=datetime(2026, 10, 18, 7, 20, tzinfo=IST),
                    send_raises=EmailError("550 5.4.5 Daily user sending limit exceeded", kind="quota"))
    assert e["status"] == "failed" and e["error_kind"] == "smtp_quota" and "limit" in e["error"]


def test_a_failed_search_records_its_category(monkeypatch):
    e, _ = _run_job(monkeypatch, force=False, now=datetime(2026, 10, 18, 7, 20, tzinfo=IST),
                    search_raises=SummarizerError("summarization LLM call failed for keyword='x': timeout"))
    assert e["status"] == "failed" and e["error_kind"] == "llm_unavailable"


def test_the_retired_thematic_filters_are_never_applied(monkeypatch):
    monkeypatch.setattr(sch.digest_store, "load_settings", lambda uid: settings(root_codes=["13"], event_codes=["130"]))
    e, seen = _run_job(monkeypatch, force=True, now=datetime(2026, 10, 18, 7, 20, tzinfo=IST))
    monkeypatch.setattr(sch.digest_store, "load_settings", lambda uid: settings(root_codes=["13"], event_codes=["130"]))
    sch._run_digest_job_locked(1, force=True)
    assert seen["root_codes"] == [] and seen["event_codes"] == []


# --- the store keeps working with or without the tracking columns ----------------------------------------------

class FakeCursor:
    def __init__(self, conn):
        self.conn, self.rowcount, self.description = conn, 1, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        self.conn.log.append((WS.sub(" ", sql).strip(), params))

    def fetchall(self):
        return []

    def fetchone(self):
        return self.conn.row


class FakeConn:
    def __init__(self):
        self.log, self.commits, self.row = [], 0, None

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


@pytest.fixture
def db(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(store, "ensure_schema", lambda: None)
    monkeypatch.setattr(store, "_get_pool", lambda: object())
    monkeypatch.setattr(store, "_get_conn", lambda pool: conn)
    monkeypatch.setattr(store, "_release", lambda pool, c: None)
    return conn


def _columns(monkeypatch, cols):
    monkeypatch.setattr(store._cols, "columns", lambda table: frozenset(cols))


ENTRY = {"date": "2026-10-18", "keyword": "x", "count": 1, "status": "sent", "error": None,
         "sent_at": "2026-10-18T01:31:00+00:00", "recipients": ["a@example.test"],
         "scheduled_for": "2026-10-18T01:30:00+00:00", "run_type": "scheduled", "attempt": 1, "error_kind": None}


def test_a_run_is_written_with_the_tracking_columns_when_the_table_has_them(db, monkeypatch):
    _columns(monkeypatch, store._HISTORY_EXTRA)
    store.append_history(1, dict(ENTRY))
    sql, params = db.log[0]
    assert sql.startswith("INSERT INTO digest_history")
    for col in store._HISTORY_EXTRA:
        assert col in sql
    assert sql.count("%s") == len(params) == 8 + len(store._HISTORY_EXTRA)
    assert params[-5] == ["a@example.test"] and params[-2] == 1


def test_a_run_is_still_written_before_the_migration_has_run(db, monkeypatch):
    _columns(monkeypatch, [])                            # the old table: none of the tracking columns
    store.append_history(1, dict(ENTRY))
    sql, params = db.log[0]
    assert not any(col in sql for col in store._HISTORY_EXTRA)
    assert sql.count("%s") == len(params) == 8


def test_history_selects_only_columns_that_exist(db, monkeypatch):
    _columns(monkeypatch, ["recipients", "run_type"])
    store.load_history(1)
    sql = db.log[0][0]
    assert "recipients" in sql and "run_type" in sql and "attempt" not in sql and "error_kind" not in sql


def test_test_runs_are_left_out_of_the_done_and_attempt_checks(db, monkeypatch):
    _columns(monkeypatch, ["run_type"])
    store.already_ran(1, datetime(2026, 10, 18, tzinfo=UTC))
    db.row = (False, 0, None)
    store.today_attempts(1, datetime(2026, 10, 18, tzinfo=UTC))
    for sql, _ in db.log:
        assert "run_type IS DISTINCT FROM 'test'" in sql
    assert len(db.log) == 2


def test_without_the_run_type_column_every_row_counts_as_before(db, monkeypatch):
    _columns(monkeypatch, [])
    store.already_ran(1, datetime(2026, 10, 18, tzinfo=UTC))
    assert "run_type" not in db.log[0][0]


def test_set_enabled_touches_only_the_flag(db, monkeypatch):
    assert store.set_enabled(1, False) is True
    sql, params = db.log[0]
    assert sql.startswith("UPDATE digest_settings SET enabled = %s, updated_at = now() WHERE user_id = %s")
    assert params == (False, 1) and db.commits == 1
