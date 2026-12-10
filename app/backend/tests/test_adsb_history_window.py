"""Offline checks for exact ADS-B history windows and the server-time cap."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_frontend_audit_access_control_luna import install_offline_driver_stubs  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def restore_offline_import_state():
    before = dict(sys.modules)
    yield
    prefixes = ("adsb_backend", "s2grid_backend", "auth", "app")
    stubs = ("asyncpg", "twilio", "numpy", "pandas", "psycopg", "psycopg2")
    for name in list(sys.modules):
        if name not in before and (name.startswith(prefixes) or name in stubs or name.startswith(tuple(f"{s}." for s in stubs))):
            sys.modules.pop(name, None)
    for name in stubs:
        if name in before:
            sys.modules[name] = before[name]


@pytest.fixture(scope="module")
def adsb():
    install_offline_driver_stubs()
    from adsb_backend import main_v3
    return main_v3


NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz else NOW.replace(tzinfo=None)


class FakeConnection:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.fetch_calls = []
        self.fetchval_calls = []

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        return self.rows

    async def fetchval(self, sql, *args):
        self.fetchval_calls.append((sql, args))
        return None


class FakeAcquire:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *_):
        return False


class FakePool:
    def __init__(self, connection):
        self.connection = connection
        self.acquire_calls = 0

    def acquire(self):
        self.acquire_calls += 1
        return FakeAcquire(self.connection)


def freeze_clock(monkeypatch, adsb):
    monkeypatch.setattr(adsb, "datetime", FrozenDateTime)


def test_future_window_returns_empty_without_querying_database(adsb, monkeypatch):
    freeze_clock(monkeypatch, adsb)
    connection = FakeConnection()
    pool = FakePool(connection)
    monkeypatch.setattr(adsb, "pool", pool)

    result = asyncio.run(adsb.get_flight_history(
        window_start="2026-10-09T12:00:00Z", window_end="2026-10-09T12:15:00Z",
    ))

    assert result == []
    assert pool.acquire_calls == 0


def test_window_crossing_now_is_capped_and_empty_results_do_not_fallback(adsb, monkeypatch):
    freeze_clock(monkeypatch, adsb)
    connection = FakeConnection()
    monkeypatch.setattr(adsb, "pool", FakePool(connection))

    result = asyncio.run(adsb.get_flight_history(
        window_start="2026-10-09T11:45:00-00:00", window_end="2026-10-09T12:15:00+00:00",
    ))

    assert result == []
    assert len(connection.fetch_calls) == 1
    _, (start, end) = connection.fetch_calls[0]
    assert start == datetime(2026, 10, 9, 11, 45, tzinfo=timezone.utc)
    assert end == NOW
    assert connection.fetchval_calls == []


@pytest.mark.parametrize(("start", "end"), [
    ("2026-10-09T11:00:00", "2026-10-09T11:15:00Z"),
    ("2026-10-09T11:15:00Z", "2026-10-09T11:00:00Z"),
    ("2026-10-09T11:00:00Z", None),
])
def test_naive_or_reversed_window_is_rejected(adsb, monkeypatch, start, end):
    freeze_clock(monkeypatch, adsb)
    with pytest.raises(HTTPException) as error:
        asyncio.run(adsb.get_flight_history(window_start=start, window_end=end))
    assert error.value.status_code == 400
