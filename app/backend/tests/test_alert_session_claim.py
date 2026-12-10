"""claim_run_mail is one claim per WINDOW, serialised by an advisory lock (not one flag per run row).

Offline: a recording fake connection stands in for Postgres. The real two-process race is checked in the schema-guard
rehearsal (scripts/alert_schema_guard_rehearsal.py) against a scratch schema; here the shape of the statements is
asserted: lock first, keyed on the session, the UPDATE refusing a window another run already claimed.
"""

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from summarizer_backend.services import alert_session_store as store  # noqa: E402

WS = re.compile(r"\s+")


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        sql = WS.sub(" ", sql).strip()
        self.conn.log.append((sql, params))
        if sql.startswith("SELECT session_id"):
            self._row = self.conn.session_row
        elif sql.startswith("UPDATE"):
            self._row = (params[1],) if self.conn.claim_wins else None
        else:
            self._row = None

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self.conn.rows)


class FakeConn:
    def __init__(self, session_row=(42,), claim_wins=True):
        self.log, self.session_row, self.claim_wins = [], session_row, claim_wins
        self.commits = self.rollbacks = 0
        self.rows = []

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


import pytest


@pytest.fixture
def db_conn():
    return FakeConn()


def _patch(monkeypatch, conn, flags=True):
    monkeypatch.setattr(store, "_get_pool", lambda: object())
    monkeypatch.setattr(store, "_get_conn", lambda pool: conn)
    monkeypatch.setattr(store, "_release", lambda pool, c: None)
    monkeypatch.setattr(store._cols, "has", lambda table, column: flags)


def test_lock_is_taken_on_the_session_before_the_update(monkeypatch):
    conn = FakeConn()
    _patch(monkeypatch, conn)
    assert store.claim_run_mail(7, "host:1") is True
    kinds = [sql.split(" ", 1)[0] for sql, _ in conn.log]
    assert kinds == ["SELECT", "SELECT", "UPDATE"]
    lock_sql, lock_params = conn.log[1]
    assert "pg_advisory_xact_lock" in lock_sql
    assert lock_params == (store._LOCK_NS_ALERT_MAIL_CLAIM, 42)
    assert store._LOCK_NS_ALERT_MAIL_CLAIM != store._LOCK_NS_ALERT_SESSION   # never the lock held for a whole run
    assert conn.commits == 1 and conn.rollbacks == 0


def test_update_is_keyed_on_the_window_not_only_the_run(monkeypatch):
    conn = FakeConn()
    _patch(monkeypatch, conn)
    store.claim_run_mail(7, "host:1")
    update_sql = conn.log[-1][0]
    for fragment in ("o.session_id = r.session_id", "o.window_start = r.window_start",
                     "o.window_end = r.window_end", "o.id <> r.id", "o.mail_claimed_at IS NOT NULL",
                     "r.mail_claimed_at IS NULL"):
        assert fragment in update_sql, fragment


def test_only_a_finished_run_or_a_fresh_claim_blocks_another_run(db_conn, monkeypatch):
    """A finished run (status <> 'failed') always blocks; an unfinished one blocks only while its claim is younger than
    the stale limit -- an older one is a sender that died after claiming and is taken over."""
    conn = db_conn
    _patch(monkeypatch, conn)
    store.claim_run_mail(7, "host:1")
    sql, params = conn.log[-1]
    assert "o.status <> 'failed'" in sql
    assert "o.mail_claimed_at > now() - make_interval(mins => %s)" in sql
    assert params == ("host:1", 7, store.CLAIM_STALE_MINUTES) and store.CLAIM_STALE_MINUTES == 30
    store.claim_run_mail(7, "host:1", stale_minutes=5)
    assert conn.log[-1][1][2] == 5


def test_the_delivered_lookup_is_lower_cased_sent_only_and_per_window(db_conn, monkeypatch):
    conn = db_conn
    conn.rows = [("one@example.com",), ("two@example.com",)]
    _patch(monkeypatch, conn)
    out = store.delivered_emails(42, "ws", "we")
    sql, params = conn.log[-1]
    assert out == {"one@example.com", "two@example.com"}
    assert "lower(d.email)" in sql and "d.status = 'sent'" in sql
    assert "r.session_id = %s AND r.window_start = %s AND r.window_end = %s" in sql
    assert params == (42, "ws", "we")


def test_a_window_already_claimed_by_another_run_loses(monkeypatch):
    conn = FakeConn(claim_wins=False)
    _patch(monkeypatch, conn)
    assert store.claim_run_mail(7, "host:2") is False
    assert conn.commits == 1            # the lock is released by the commit either way


def test_unknown_run_does_not_claim(monkeypatch):
    conn = FakeConn(session_row=None)
    _patch(monkeypatch, conn)
    assert store.claim_run_mail(999, "host:1") is False
    assert [sql.split(" ", 1)[0] for sql, _ in conn.log] == ["SELECT"] and conn.rollbacks == 1


def test_before_the_flag_columns_exist_it_answers_true(monkeypatch):
    conn = FakeConn()
    _patch(monkeypatch, conn, flags=False)
    assert store.claim_run_mail(7, "host:1") is True
    assert conn.log == []
