"""Run state machine, schema-retry coverage, shared schema_guard helpers, batched session reads, _to_ist whitespace.

Offline: the runner tests reuse test_alert_sessions.FakeStore; the store tests use a scripted fake connection pool.
"""

import os
import re
import sys
from datetime import datetime, timezone

import psycopg2.errors
import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import schema_guard  # noqa: E402
import test_alert_sessions as base  # noqa: E402
from test_alert_sessions import FakeStore, _search_result, _session, fake_store  # noqa: E402,F401
from summarizer_backend.services import alert_session_runner as runner  # noqa: E402
from summarizer_backend.services import alert_session_store as store  # noqa: E402
from summarizer_backend.services import digest_store, emailer  # noqa: E402

WS = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
WE = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)
EVENT = {"headline": "h", "url": "https://example.org/1", "source": "example.org", "published_time": "2026-01-01T01:00:00Z"}


@pytest.fixture
def one_article(monkeypatch):
    monkeypatch.setattr(runner, "_search_window", lambda *a, **k: _search_result([EVENT]))
    monkeypatch.setattr(runner, "_retry_due", lambda *a, **k: True)


# ---- run state machine ---------------------------------------------------------------------

def test_run_is_pending_not_sent_until_the_mail_went_out(fake_store, one_article, monkeypatch):
    seen = []

    def send(**kw):
        seen.append([r["status"] for r in fake_store.runs.values()])
    monkeypatch.setattr(runner, "send_session_alert_email", send)
    run = runner._process_one_window(_session(), WS, WE)
    assert seen == [["failed"], ["failed"]]            # pending during both sends
    assert run["status"] == "sent" and fake_store.runs[run["id"]]["error"] is None
    assert fake_store.watermarks[1] == WE


def test_failure_before_the_mail_leaves_the_window_retryable_and_mails_once(fake_store, one_article, monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(kw["to_email"]))
    real = fake_store.create_run_articles
    calls = []

    def boom(run_id, articles):
        calls.append(run_id)
        if len(calls) == 1:
            raise RuntimeError("db down")
        real(run_id, articles)
    monkeypatch.setattr(fake_store, "create_run_articles", boom)

    run1 = runner._process_one_window(_session(), WS, WE)
    assert run1["status"] == "failed" and "db down" in run1["error"]
    assert fake_store.find_non_failed_run(1, WS, WE) is None      # window NOT considered done
    assert sent == [] and 1 not in fake_store.watermarks         # nothing mailed, watermark unmoved

    run2 = runner._process_one_window(_session(), WS, WE)          # next tick
    assert run2["status"] == "sent" and run2["id"] != run1["id"]
    assert sorted(sent) == ["one@example.com", "two@example.com"]
    assert fake_store.watermarks[1] == WE
    runner._process_one_window(_session(), WS, WE)                 # and a third tick does not mail again
    assert len(sent) == 2


def test_crash_while_sending_is_partial_and_never_mailed_twice(fake_store, one_article, monkeypatch):
    sent = []

    def send(*, to_email, **kw):
        if to_email == "two@example.com":
            raise RuntimeError("smtp client exploded")
        sent.append(to_email)
    monkeypatch.setattr(runner, "send_session_alert_email", send)
    run = runner._process_one_window(_session(), WS, WE)
    assert run["status"] == "partial"
    d = fake_store.deliveries_by_run[run["id"]]
    assert d["one@example.com"]["status"] == "sent" and d["two@example.com"]["status"] == "failed"
    assert fake_store.watermarks[1] == WE
    runner._process_one_window(_session(), WS, WE)                 # window is done: no second send to one@
    assert sent == ["one@example.com"]


def test_mail_claim_failure_before_send_marks_failed_and_retries(fake_store, one_article, monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(kw["to_email"]))
    real = fake_store.claim_run_mail
    state = {"n": 0}

    def flaky(run_id, holder):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("claim query failed")
        return real(run_id, holder)
    monkeypatch.setattr(fake_store, "claim_run_mail", flaky)
    assert runner._process_one_window(_session(), WS, WE)["status"] == "failed"
    assert runner._process_one_window(_session(), WS, WE)["status"] == "sent"
    assert len(sent) == 2


def test_rival_that_completes_the_window_first_wins_and_we_send_nothing(fake_store, one_article, monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(1))
    real = fake_store.create_run

    def create_then_rival(**kw):
        out = real(**kw)
        fake_store.runs[99] = {**out[0], "id": 99, "status": "sent", "error": None}
        return out
    monkeypatch.setattr(fake_store, "create_run", create_then_rival)
    run = runner._process_one_window(_session(), WS, WE)
    assert run["id"] == 99 and sent == []


# ---- shared schema_guard helpers + schema retry on the stores' writers ----------------------

class Cur:
    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        self.conn.log.append(sql)
        self.conn.script(self, sql, params)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class Conn:
    closed = 0

    def __init__(self, script, log):
        self.script, self.log = script, log

    def cursor(self):
        return Cur(self)

    def commit(self):
        pass

    def rollback(self):
        pass


@pytest.fixture
def fakedb(monkeypatch):
    log = []
    holder = {"script": lambda cur, sql, params: None}
    monkeypatch.setattr(store, "_get_pool", lambda: object())
    monkeypatch.setattr(store, "_get_conn", lambda pool: Conn(lambda c, q, p: holder["script"](c, q, p), log))
    monkeypatch.setattr(store, "_release", lambda pool, conn: None)
    monkeypatch.setattr(store.taxonomy_store, "ensure_taxonomy_loaded", lambda: None)
    store._cols.invalidate()
    monkeypatch.setattr(store._cols, "_loader", lambda t: ["id", "window_watermark"])
    yield holder, log
    store._cols.invalidate()


def test_advance_watermark_retries_once_with_fresh_columns(fakedb, monkeypatch):
    holder, log = fakedb
    columns = {"v": ["id", "last_window_end"]}
    monkeypatch.setattr(store._cols, "_loader", lambda t: columns["v"])
    assert store._watermark_column() == "last_window_end"          # cached under the old name
    columns["v"] = ["id", "window_watermark"]                      # rename lands inside the 15 s cache window

    def script(cur, sql, params):
        if "SET last_window_end" in sql:
            raise psycopg2.errors.UndefinedColumn("column last_window_end does not exist")
    holder["script"] = script
    store.advance_watermark(1, WE)
    updates = [q for q in log if q.startswith("UPDATE alert_sessions")]
    assert updates == ["UPDATE alert_sessions SET last_window_end = %s, updated_at = now() WHERE id = %s",
                       "UPDATE alert_sessions SET window_watermark = %s, updated_at = now() WHERE id = %s"]


def test_create_session_retries_once_after_a_rename(fakedb, monkeypatch):
    holder, log = fakedb
    columns = {"v": ["id", "last_window_end"]}
    monkeypatch.setattr(store._cols, "_loader", lambda t: columns["v"])
    store._session_columns()
    columns["v"] = ["id", "window_watermark"]

    def script(cur, sql, params):
        if sql.startswith("INSERT INTO alert_sessions"):
            if "RETURNING" in sql and "window_watermark" not in sql:
                raise psycopg2.errors.UndefinedColumn("column last_window_end does not exist")
            cur.description = [("id",), ("name",)]
            cur._rows = [(7, "n")]
        elif sql.startswith("SELECT"):
            cur._rows = []
    holder["script"] = script
    out = store.create_session(name="n", keywords="", mode="current", interval_hours=6, custom_times=None,
                               timezone="UTC", domain_codes=[], category_codes=[], topic_codes=[], recipients=[],
                               created_by=1)
    assert out["id"] == 7 and out["recipients"] == []
    assert sum(q.startswith("INSERT INTO alert_sessions") for q in log) == 2


def test_stores_share_the_schema_guard_helpers():
    assert not hasattr(store, "_load_columns") and not hasattr(digest_store, "_load_columns")
    calls = []

    class Cache(schema_guard.ColumnCache):
        def invalidate(self):
            calls.append(1)
    retry = schema_guard.schema_retry(Cache(lambda t: []))
    n = {"i": 0}

    @retry
    def fn():
        n["i"] += 1
        if n["i"] == 1:
            raise psycopg2.errors.UndefinedColumn("x")
        return "ok"
    assert fn() == "ok" and calls == [1] and n["i"] == 2

    @retry
    def always():
        raise psycopg2.errors.UndefinedColumn("x")
    with pytest.raises(psycopg2.errors.UndefinedColumn):
        always()                                                   # only one retry


# ---- batched session reads -------------------------------------------------------------------

def _batch_script(sessions, joins):
    def script(cur, sql, params):
        m = re.match(r"SELECT session_id, (\w+) FROM (\w+) WHERE session_id = ANY", sql)
        if m:
            col, table = m.groups()
            ids = set(params[0])
            cur._rows = sorted([(sid, v) for sid, v in joins.get(table, []) if sid in ids], key=lambda r: r[1])
        elif sql.startswith("SELECT") and "FROM alert_sessions" in sql:
            cur.description = [("id",), ("name",), ("created_by",)]
            cur._rows = list(sessions)
        else:
            m = re.match(r"SELECT (\w+) FROM (\w+) WHERE session_id = %s", sql)
            assert m, sql
            cur._rows = sorted([(v,) for sid, v in joins.get(m.group(2), []) if sid == params[0]], key=lambda r: r[0])
    return script


def test_list_sessions_is_batched_and_matches_the_single_session_shape(fakedb):
    holder, log = fakedb
    sessions = [(1, "a", 5), (2, "b", 5), (3, "c", 6)]
    joins = {
        "alert_session_recipients": [(1, "z@x"), (1, "a@x"), (3, "q@x")],
        "alert_session_topics": [(2, "T2"), (2, "T1")],
        "alert_session_countries": [(3, "IN")],
    }
    holder["script"] = _batch_script(sessions, joins)
    many = store.list_sessions()
    n_batched = len(log)
    assert n_batched <= 1 + 7 + 2                                  # session select (+ column probe cache) + 7 joins (incl. sources)
    log.clear()
    # same data as the per-session path
    for d in many:
        cur = Cur(Conn(holder["script"], []))
        cur.description = [("id",), ("name",), ("created_by",)]
        ref = store._session_row_to_dict(d["id"], cur, (d["id"], d["name"], d["created_by"]))
        assert d == ref
    assert [d["recipients"] for d in many] == [["a@x", "z@x"], [], ["q@x"]]
    assert [d["topic_codes"] for d in many] == [[], ["T1", "T2"], []]
    # query count does not grow with the number of sessions
    holder["script"] = _batch_script(sessions * 10, joins)
    log.clear()
    store.list_active_sessions()
    assert len([q for q in log if "alert_session" in q]) <= 8


def test_list_sessions_empty(fakedb):
    holder, log = fakedb
    holder["script"] = _batch_script([], {})
    assert store.list_sessions() == []


# ---- emailer whitespace ----------------------------------------------------------------------

def test_to_ist_strips_whitespace_and_handles_z():
    assert emailer._to_ist(" 2026-10-07T00:00:00Z\n") == emailer._to_ist("2026-10-07T00:00:00+00:00")
    assert emailer._to_ist(" 2026-10-07T00:00:00Z\n").startswith("07/10/2026 05:30")
    assert emailer._to_ist("   ") is None
    assert emailer._day(" 2026-10-07\n") == "07/10/2026"


# --- the scheduler survives a database that is down at boot -------------------------------------------------

def test_scheduler_starts_even_when_the_schema_step_fails_and_retries_on_the_tick(monkeypatch):
    from summarizer_backend.services import alert_session_scheduler as sched

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database down at boot")

    monkeypatch.setattr(sched.taxonomy_store, "ensure_taxonomy_loaded", flaky)
    monkeypatch.setattr(sched, "_scheduler", None)
    started = {}

    class _Sched:
        def add_job(self, *a, **k): started["job"] = True
        def start(self): started["started"] = True
        def shutdown(self, wait=False): pass

    monkeypatch.setattr(sched, "AsyncIOScheduler", _Sched)
    try:
        sched.start()                                    # first schema attempt fails: must NOT raise or skip the start
        assert started == {"job": True, "started": True} and sched._scheduler is not None
        listed = []
        monkeypatch.setattr(sched.store, "list_active_sessions", lambda: listed.append(1) or [])
        sched._tick()                                    # second attempt succeeds, then the tick proceeds
        assert calls["n"] == 2 and listed == [1]
    finally:
        sched.stop()


def test_a_tick_while_the_schema_is_still_unavailable_does_nothing(monkeypatch):
    from summarizer_backend.services import alert_session_scheduler as sched

    def down():
        raise RuntimeError("still down")

    monkeypatch.setattr(sched.taxonomy_store, "ensure_taxonomy_loaded", down)
    monkeypatch.setattr(sched.store, "list_active_sessions", lambda: (_ for _ in ()).throw(AssertionError("must not list")))
    sched._tick()                                        # returns quietly; the next tick retries
