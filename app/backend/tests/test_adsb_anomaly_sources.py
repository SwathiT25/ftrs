"""Offline tests: legacy ADS-B chat context labels every anomaly figure with its source + window."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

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


OLD = datetime(2026, 9, 30, 7, 2, tzinfo=timezone.utc)


class FakeConn:
    def __init__(self, rows=None, total=102, newest=OLD, window_n=0):
        self.rows, self.total, self.newest, self.window_n = rows or [], total, newest, window_n
        self.sql = []

    async def fetchrow(self, sql, *a):
        self.sql.append((sql, a))
        return {"n": self.total, "newest": self.newest}

    async def fetch(self, sql, *a):
        self.sql.append((sql, a))
        return self.rows

    async def fetchval(self, sql, *a):
        self.sql.append((sql, a))
        return self.window_n


def _rows(n):
    return [
        {"hex": f"H{i}", "callsign": f"C{i}", "anomaly_type": "squawk", "severity_level": "critical",
         "description": "d", "altitude_ft": 1, "heading": 1, "ground_speed": 1, "detected_at": OLD, "alert_status": "active"}
        for i in range(n)
    ]


def test_stale_rows_not_labelled_last_24h(adsb):
    out = asyncio.run(adsb._ctx_anomaly_block("critical anomalies", FakeConn(_rows(30))))
    assert "table flight_anomalies" in out
    assert "NOT a time window" in out
    assert "newest detected_at: 2026-09-30 07:02 UTC" in out
    assert "last 24h: 0" in out and "last 6h: 0" in out
    assert "CRITICAL (30 of the 30 listed rows)" in out
    assert "Total CRITICAL Alerts in DB" not in out
    assert "LAST 24H" not in out.upper().replace("LAST 24H: 0", "")


def test_windows_are_half_open_as_of_anchored(adsb):
    conn = FakeConn(_rows(3), window_n=2)
    out = asyncio.run(adsb._ctx_anomaly_block("any anomalies", conn))
    assert "last 24h: 2" in out and "[as_of-window, as_of)" in out
    win = [s for s, a in conn.sql if "detected_at <" in s]
    assert len(win) == 2 and all("detected_at >=" in s for s in win)
    for (s, a) in [(s, a) for s, a in conn.sql if "detected_at <" in s]:
        assert a[1] - a[0] in (timedelta(hours=6), timedelta(hours=24))


def test_empty_table_says_so(adsb):
    out = asyncio.run(adsb._ctx_anomaly_block("anomalies", FakeConn([], total=0, newest=None)))
    assert "No rows in flight_anomalies" in out


def test_squawk_counts_not_called_anomalies(adsb):
    class C(FakeConn):
        async def fetchrow(self, sql, *a):
            if "tactical_flights" in sql:
                return {"total": 5, "military": 0, "private": 0, "uav": 0, "other": 5, "unknown": 0, "heli": 0,
                        "anomaly": 1, "avg_spd": 400, "max_alt": 1, "india_count": 0}
            return {"unique_aircraft": 1, "total_obs": 2, "from_time": OLD, "to_time": OLD, "military_unique": 0,
                    "private_unique": 0, "uav_unique": 0, "anomaly_obs": 32}

        async def fetch(self, sql, *a):
            return []

    fleet = asyncio.run(adsb._fleet_snapshot(C()))
    assert "Live emergency squawks (tactical_flights" in fleet and "NOT stored anomalies" in fleet
    assert "Active anomalies :" not in fleet
    assert "alert_status='active' (table flight_anomalies): NONE" in fleet
    hist = asyncio.run(adsb._historical_summary(C(), 24))
    assert "Emergency-squawk observations (tactical_flight_history" in hist
    assert "Anomaly observations" not in hist
