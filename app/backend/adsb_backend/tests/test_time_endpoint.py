"""Offline tests for GET /api/time (pool faked)."""
import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import Response

from adsb_backend import main_v3


class FakeConn:
    def __init__(self, row=None, exc=None):
        self.row, self.exc = row, exc

    async def fetchrow(self, sql, timeout=None):
        if self.exc:
            raise self.exc
        return self.row


class FakePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self, timeout=None):
        conn = self.conn

        class Ctx:
            async def __aenter__(self_):
                return conn

            async def __aexit__(self_, *a):
                return False

        return Ctx()


def _call():
    resp = Response()
    body = asyncio.run(main_v3.server_time(resp))
    return body, resp


def test_normal_shape_and_skew(monkeypatch):
    now = datetime.now(timezone.utc)
    row = {"db_now": now - timedelta(seconds=5), "latest": now - timedelta(seconds=30)}
    monkeypatch.setattr(main_v3, "pool", FakePool(FakeConn(row=row)))
    body, resp = _call()
    assert set(body) == {"server_now", "db_now", "server_db_skew_s", "latest_position_at", "data_age_s", "db_ok"}
    assert body["db_ok"] is True
    assert 4.5 <= body["server_db_skew_s"] <= 5.6
    assert 29.5 <= body["data_age_s"] <= 31
    assert body["server_now"].endswith("+00:00")
    assert resp.headers["cache-control"] == "no-store"


def test_no_positions(monkeypatch):
    row = {"db_now": datetime.now(timezone.utc), "latest": None}
    monkeypatch.setattr(main_v3, "pool", FakePool(FakeConn(row=row)))
    body, _ = _call()
    assert body["db_ok"] is True and body["latest_position_at"] is None and body["data_age_s"] is None


def test_db_failure_still_returns_clock(monkeypatch):
    monkeypatch.setattr(main_v3, "pool", FakePool(FakeConn(exc=RuntimeError("boom"))))
    body, resp = _call()
    assert body["db_ok"] is False and body["server_now"]
    assert body["db_now"] is None and body["server_db_skew_s"] is None
    assert body["latest_position_at"] is None and body["data_age_s"] is None
    assert resp.headers["cache-control"] == "no-store"


def test_pool_missing(monkeypatch):
    monkeypatch.setattr(main_v3, "pool", None)
    body, _ = _call()
    assert body["db_ok"] is False and body["server_now"]
