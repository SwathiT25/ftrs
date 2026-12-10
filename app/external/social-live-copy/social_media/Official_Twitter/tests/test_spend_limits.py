"""Spending limits: a run, and a day, can never use more credits than the config allows."""

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.run_daily import run

NAMES = [f"user{i:02d}" for i in range(1, 11)]


def add_accounts(fake_client, posts_each=10):
    for i, name in enumerate(NAMES, start=1):
        fake_client.add_user(str(i), name)
        for j in range(posts_each):
            fake_client.add_post(str(i), str(1000 * i + j))


def runs(settings):
    conn = sqlite3.connect(settings.sqlite_path)
    try:
        return conn.execute("SELECT status, users_ok FROM runs ORDER BY rowid").fetchall()
    finally:
        conn.close()


def test_run_stops_cleanly_at_its_allowance_and_the_rest_goes_next_run(fake_client, make_settings, caplog):
    add_accounts(fake_client)                                 # each account costs 10 x $0.005 = $0.05
    settings = make_settings(NAMES, max_run_cost_usd=0.12, max_daily_cost_usd=0)

    with caplog.at_level(logging.INFO, logger="x_monitor"):
        assert run(settings, client=fake_client) == 0

    first = runs(settings)[0]
    assert first[0] == "success" and first[1] < len(NAMES)     # stopped early, not a failure
    assert "Credit limit reached" in caplog.text
    # the user lookups (10 x $0.01) count too, so the run ends after only a few accounts
    assert fake_client.credit_balance > 100.0 - 0.5

    done_first = first[1]
    run(settings, client=fake_client)
    assert runs(settings)[1][1] >= 1 and done_first >= 1       # the next run carries on with the others


def test_no_collection_once_the_day_is_used_up(fake_client, make_settings, caplog):
    add_accounts(fake_client)
    settings = make_settings(NAMES, max_run_cost_usd=0, max_daily_cost_usd=5.0)
    run(settings, client=fake_client)                           # creates the database
    conn = sqlite3.connect(settings.sqlite_path)
    conn.execute("INSERT INTO runs (run_id, started_at, credits_used) VALUES (?, ?, ?)",
                 ("earlier", datetime.now(timezone.utc).replace(microsecond=0).isoformat(), 5.0))
    conn.commit()
    conn.close()
    fake_client.calls.clear()

    with caplog.at_level(logging.INFO, logger="x_monitor"):
        run(settings, client=fake_client)

    assert not [c for c in fake_client.calls if c[0].endswith("/tweets")]    # no posts requested
    assert "Credit allowance today: $0.00 of $5.00 left." in caplog.text
    assert "Credit limit reached" in caplog.text


def test_stale_state_database_is_warned_about(fake_client, make_settings, caplog):
    fake_client.add_user("1", "alice")
    settings = make_settings(["alice"], stale_state_warning_hours=36)
    run(settings, client=fake_client)
    old = (datetime.now(timezone.utc) - timedelta(days=6)).replace(microsecond=0).isoformat()
    conn = sqlite3.connect(settings.sqlite_path)
    conn.execute("UPDATE runs SET started_at = ?", (old,))
    conn.commit()
    conn.close()

    with caplog.at_level(logging.WARNING, logger="x_monitor"):
        run(settings, client=fake_client)

    assert "state database's last run was" in caplog.text
    assert "NEWEST copy" in caplog.text


def test_limits_off_means_no_limit(fake_client, make_settings):
    add_accounts(fake_client)
    settings = make_settings(NAMES, max_run_cost_usd=0, max_daily_cost_usd=0)
    assert run(settings, client=fake_client) == 0
    assert runs(settings)[0][1] == len(NAMES)
