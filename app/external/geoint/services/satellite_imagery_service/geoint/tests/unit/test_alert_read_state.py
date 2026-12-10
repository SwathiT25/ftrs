"""The alert list shows each named person's own read state, not the old shared flag."""
from __future__ import annotations

import asyncio

import duckdb

from geoint.modules.medium_resolution.alerts import evaluator as alerts
from geoint.modules.medium_resolution.api import alert_routes as alerts_api
from geoint.sdk import scope


class _Provider(scope.ReadStateProvider):
    def read_ids(self, user_id):
        return {"2"} if user_id == "u1" else set()

    def mark_read(self, user_id, alert_ids):
        return 0


def _db(tmp_path):
    conn = duckdb.connect(str(tmp_path / "alerts.duckdb"))
    alerts._ensure_alert_tables(conn)
    for i in (1, 2, 3):   # the old shared flag says "read" for all of them
        conn.execute("INSERT INTO alerts (location_id, location_name, after_date, changed_area_sq_m, changed_area_percent, is_read, source) "
                     "VALUES (1, 'A', '2026-09-29', 100000, 1.0, true, 'fortress')")
    return conn


def test_list_uses_the_per_person_read_state(tmp_path, monkeypatch):
    conn = _db(tmp_path)
    class Keep:                                   # the module closes its connection after each call; this one stays open
        execute = staticmethod(conn.execute)
        close = staticmethod(lambda: None)
    monkeypatch.setattr(alerts, "_connect", lambda read_only=False: Keep())
    monkeypatch.setattr(alerts._scope, "per_user_read_state", lambda: (_Provider(), "u1"))
    monkeypatch.setattr(alerts._scope, "sql_location_filter", lambda col: ("", []))
    out = asyncio.run(alerts_api.list_alerts(limit=10, offset=0, location_id=None, start_date=None, end_date=None, min_percent=None, unread_only=False))
    assert {a.alert_id: a.is_read for a in out} == {1: False, 2: True, 3: False}
    only = asyncio.run(alerts_api.list_alerts(limit=10, offset=0, location_id=None, start_date=None, end_date=None, min_percent=None, unread_only=True))
    assert {a.alert_id for a in only} == {1, 3} and not any(a.is_read for a in only)
