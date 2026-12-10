"""Offline tests for the alert-table schema guard (backend/schema_guard.py) and its use by the S2 alert poller.

The summarizer stores (alert sessions, daily digest) are exercised against real scratch copies of the tables by
scripts/alert_schema_guard_rehearsal.py (35 checks); here are the pure helpers, the scripts' tables, and the S2 poller.
"""

import os
import re
import sys

import psycopg
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import schema_guard as sg  # noqa: E402
from s2grid_backend import service  # noqa: E402

IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def test_pick_uses_the_new_name_only_when_the_table_has_it():
    assert sg.pick({"id", "last_window_end"}, "last_window_end", "window_watermark") == "last_window_end"
    assert sg.pick({"id", "window_watermark"}, "last_window_end", "window_watermark") == "window_watermark"
    assert sg.pick(set(), "last_window_end", "window_watermark") == "last_window_end"        # unknown -> behave as before
    assert sg.pick({"last_window_end", "window_watermark"}, "a", "window_watermark") == "window_watermark"


def test_alias_select_keeps_the_logical_name_for_the_rest_of_the_code():
    assert sg.alias_select("last_window_end", "last_window_end") == "last_window_end"
    assert sg.alias_select("window_watermark", "last_window_end") == "window_watermark AS last_window_end"


def test_column_cache_ttl_invalidate_and_failure():
    now = [100.0]
    calls = []

    def loader(table):
        calls.append(table)
        return ["a", "b"] if table == "t" else (_ for _ in ()).throw(RuntimeError("no db"))
    cache = sg.ColumnCache(loader, ttl=15, clock=lambda: now[0])
    assert cache.columns("t") == {"a", "b"} and cache.has("t", "a") and not cache.has("t", "z")
    cache.columns("t")
    assert calls == ["t"]                                   # cached
    now[0] += 16
    cache.columns("t")
    assert calls == ["t", "t"]                              # expired -> reloaded (a rename is noticed within seconds)
    cache.invalidate()
    cache.columns("t")
    assert calls == ["t", "t", "t"]
    assert cache.columns("broken") == frozenset()           # inspection failure -> unknown, never an exception
    assert cache.name("broken", "old", "new") == "old"
    assert not cache.has("broken", "flag")                  # unknown flag column -> claim helpers behave as before


def test_the_tables_to_change_are_well_formed_and_cover_all_three_systems():
    seen = set()
    for key, table, old, new in sg.RENAMES:
        assert key in ("news", "gdelt") and IDENT.match(old) and IDENT.match(new) and old != new
        assert all(IDENT.match(p) for p in table.split("."))
        seen.add(table)
    assert seen == {"alert_sessions", "digest_settings", "alerts.poller_state"}              # alert sessions, daily digest, S2 grid alerts
    for key, table, col, typ in sg.FLAGS:
        assert key in ("news", "gdelt") and IDENT.match(col) and typ in ("TIMESTAMPTZ", "TEXT")
    assert len({(t, c) for _, t, c, _ in sg.FLAGS}) == len(sg.FLAGS)
    assert {t for _, t, _, _ in sg.FLAGS} == {"alert_session_runs", "digest_settings", "alerts.log"}


# ---- the S2 alert poller (service.py) ------------------------------------------------------

class Recorder:
    def __init__(self, rows=None):
        self.calls, self.rows = [], rows or {}

    def __call__(self, sql, params=()):
        self.calls.append((" ".join(sql.split()), params))
        for needle, rows in self.rows.items():
            if needle in sql:
                if isinstance(rows, Exception):
                    raise rows
                return rows
        return []


@pytest.fixture
def poller(monkeypatch):
    class P:
        pass
    p = P()
    p.cols = set()
    p.rec = Recorder()
    monkeypatch.setattr(service, "write_q", p.rec)
    monkeypatch.setattr(service, "_alert_cols", sg.ColumnCache(lambda table: p.cols))
    monkeypatch.setattr(service, "_data_max", lambda: __import__("datetime").datetime(2026, 10, 10, tzinfo=__import__("datetime").timezone.utc))
    monkeypatch.setattr(service, "_active_rules", lambda: [])
    monkeypatch.setattr(service, "check_tier_rules", lambda: 0)
    return p


@pytest.mark.parametrize("cols,name", [({"id", "last_checked_bucket"}, "last_checked_bucket"), ({"id", "watermark_bucket"}, "watermark_bucket"), (set(), "last_checked_bucket")])
def test_poller_reads_and_writes_the_watermark_under_whichever_name_exists(poller, cols, name):
    poller.cols = cols
    poller.rec.rows = {"FROM alerts.poller_state": []}
    service._check_all_rules_locked()
    first = poller.rec.calls[0][0]
    assert first == f"SELECT {name} AS last_checked_bucket FROM alerts.poller_state WHERE id = 1"
    assert f"SET {name} = %s" in poller.rec.calls[1][0] and f"AND {name} IS NULL" in poller.rec.calls[1][0]


def test_poller_compare_and_set_uses_the_resolved_name(poller):
    import datetime as dt
    poller.cols = {"watermark_bucket"}
    poller.rec.rows = {"FROM alerts.poller_state": [{"last_checked_bucket": dt.datetime(2026, 10, 9, tzinfo=dt.timezone.utc)}]}
    service._check_all_rules_locked()
    assert any("SET watermark_bucket = %s WHERE id = 1 AND watermark_bucket = %s" in c for c, _ in poller.rec.calls)
    assert not any("last_checked_bucket =" in c or "SET last_checked_bucket" in c for c, _ in poller.rec.calls)


def test_poller_retries_once_when_the_column_was_renamed_while_it_ran(poller):
    attempts = []

    def flaky(sql, params=()):
        attempts.append(" ".join(sql.split()))
        if len(attempts) == 1:
            poller.cols = {"watermark_bucket"}              # the rename lands between the two statements
            raise psycopg.errors.UndefinedColumn("column last_checked_bucket does not exist")
        return []
    service.write_q = flaky
    service._check_all_rules_locked()
    assert attempts[0].startswith("SELECT last_checked_bucket") and attempts[1].startswith("SELECT watermark_bucket")


def test_poller_does_not_loop_on_a_real_error(poller):
    poller.rec.rows = {"FROM alerts.poller_state": psycopg.errors.UndefinedColumn("still broken")}
    with pytest.raises(psycopg.errors.UndefinedColumn):
        service._check_all_rules_locked()
    assert sum("FROM alerts.poller_state" in c for c, _ in poller.rec.calls) == 2         # one retry, then the error surfaces


# ---- the mail flag on alerts.log ----------------------------------------------------------

@pytest.fixture
def mailer(monkeypatch):
    class M:
        sent = []
    m = M()
    m.sent = []
    monkeypatch.setattr(service, "_smtp_config", lambda: {"host": "h", "port": 587, "user": "", "password": "", "from": "a@b.org"})
    monkeypatch.setattr(service, "_format_alert_email", lambda row: ("s", "plain", "<p>x</p>"))

    class FakeSMTP:
        def __init__(self, *a, **k):
            m.sent.append("connect")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            pass

        def login(self, *a):
            pass

        def send_message(self, msg):
            m.sent.append("message")
    monkeypatch.setattr(service.smtplib, "SMTP", FakeSMTP)
    m.rec = Recorder({"RETURNING id": [{"id": 5}]})
    monkeypatch.setattr(service, "write_q", m.rec)
    m.cols = {"mail_claimed_at"}
    monkeypatch.setattr(service, "_alert_cols", sg.ColumnCache(lambda table: m.cols))
    return m


RULE = {"user_email": "a@x.org", "extra_emails": []}
ROW = {"id": 5}


def test_alert_mail_is_sent_only_by_the_process_that_wins_the_claim(mailer):
    service.send_alert_email(RULE, ROW)
    assert "message" in mailer.sent
    assert any("UPDATE alerts.log SET mail_claimed_at = now() WHERE id = %s AND mail_claimed_at IS NULL RETURNING id" in c for c, _ in mailer.rec.calls)
    mailer.sent.clear()
    mailer.rec.rows = {"RETURNING id": []}                 # somebody else already holds the flag
    service.send_alert_email(RULE, ROW)
    assert mailer.sent == []


def test_alert_mail_behaves_as_before_until_the_flag_column_exists(mailer):
    mailer.cols = set()
    mailer.rec.rows = {"RETURNING id": []}
    service.send_alert_email(RULE, ROW)
    assert "message" in mailer.sent
    assert not any("mail_claimed_at" in c and c.startswith("UPDATE alerts.log SET mail_claimed_at") for c, _ in mailer.rec.calls)
