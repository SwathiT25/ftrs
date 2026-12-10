"""An OSM alert row: created once per key, shown in the list next to picture alerts, filterable, and never mistaken for a picture change."""
from __future__ import annotations

import asyncio

import duckdb
import pytest

from geoint.modules.medium_resolution.api import alert_routes as alerts_api
from geoint.modules.medium_resolution.alerts import evaluator as alerts


def _setup(tmp_path, monkeypatch):
    conn = duckdb.connect(str(tmp_path / "alerts.duckdb"))
    alerts._ensure_alert_tables(conn)

    class Keep:
        execute = staticmethod(conn.execute)
        close = staticmethod(lambda: None)
    monkeypatch.setattr(alerts, "_connect", lambda read_only=False: Keep())
    monkeypatch.setattr(alerts._scope, "per_user_read_state", lambda: None)
    monkeypatch.setattr(alerts._scope, "sql_location_filter", lambda col: ("", []))
    return conn


def _list(kind=None):
    return asyncio.run(alerts_api.list_alerts(limit=50, offset=0, location_id=None, start_date=None, end_date=None, min_percent=None, unread_only=False, kind=kind))


def test_osm_alert_is_created_once_listed_and_filtered(tmp_path, monkeypatch):
    conn = _setup(tmp_path, monkeypatch)
    conn.execute("INSERT INTO alerts (location_id, location_name, after_date, changed_area_sq_m, changed_area_percent, source) VALUES (1, 'Place', '2026-11-20', 100000, 1.0, 'fortress')")
    first = alerts.create_osm_alert_record(key="osm:1:a:sensitive_tag", title="OSM · A · 2 sensitive tag changes", before_date="2026-11-21", after_date="2026-11-22", deep_link="/#/osm?area=a", count=2)
    again = alerts.create_osm_alert_record(key="osm:1:a:sensitive_tag", title="x", before_date=None, after_date=None, deep_link="/#/osm")
    assert first[1] is True and again == (first[0], False)
    rows = {a.location_name: a for a in _list()}
    assert set(rows) == {"Place", "OSM · A · 2 sensitive tag changes"}
    osm = rows["OSM · A · 2 sensitive tag changes"]
    assert osm.source == "osm_change" and osm.location_id is None and osm.changed_area_percent == 2.0 and osm.deep_link == "/#/osm?area=a"
    assert [a.location_name for a in _list("osm")] == ["OSM · A · 2 sensitive tag changes"]
    assert [a.location_name for a in _list("places")] == ["Place"]                   # OSM rows are not "places"


def test_a_zero_area_picture_alert_is_still_hidden_but_an_osm_alert_is_not(tmp_path, monkeypatch):
    conn = _setup(tmp_path, monkeypatch)
    conn.execute("INSERT INTO alerts (location_id, location_name, after_date, changed_area_sq_m, changed_area_percent, source) VALUES (1, 'Tiny', '2026-11-20', 0, 0, 'fortress')")
    alerts.create_osm_alert_record(key="osm:2:a:bulk_edit", title="OSM · A · bulk editing (20 edits)", before_date=None, after_date="2026-11-22", deep_link="/#/osm")
    assert [a.location_name for a in _list()] == ["OSM · A · bulk editing (20 edits)"]


def test_an_aircraft_alert_belongs_to_a_place_is_listed_filtered_and_follows_place_scope(tmp_path, monkeypatch):
    conn = _setup(tmp_path, monkeypatch)
    conn.execute("INSERT INTO alerts (location_id, location_name, after_date, changed_area_sq_m, changed_area_percent, source) VALUES (1, 'Place', '2026-11-20', 100000, 1.0, 'fortress')")
    made = alerts.create_notice_alert_record(source="aircraft", key="aircraft:r1", title="Aircraft · Dingxin · 5 aircraft, +3", before_date="2026-11-20", after_date="2026-11-21",
                                             deep_link="/#/aircraft?place=7&run=r1", count=5, location_id=7)
    assert made[1] is True and alerts.create_notice_alert_record(source="aircraft", key="aircraft:r1", title="x", before_date=None, after_date=None, deep_link="/#/aircraft", location_id=7) == (made[0], False)
    rows = {a.location_name: a for a in _list()}
    air = rows["Aircraft · Dingxin · 5 aircraft, +3"]
    assert air.source == "aircraft" and air.location_id == 7 and air.changed_area_percent == 5.0 and air.deep_link == "/#/aircraft?place=7&run=r1"
    assert [a.location_name for a in _list("aircraft")] == ["Aircraft · Dingxin · 5 aircraft, +3"]
    assert "Aircraft · Dingxin · 5 aircraft, +3" in [a.location_name for a in _list("places")] and [a.location_name for a in _list("osm")] == []
    monkeypatch.setattr(alerts._scope, "sql_location_filter", lambda col: (f" AND {col} IN (?)", [1]))                 # a person who sees only place 1 does not see the alert of place 7
    assert [a.location_name for a in _list()] == ["Place"]
    border = alerts.create_notice_alert_record(source="aircraft", key="aircraft:r2", title="Aircraft · block", before_date=None, after_date="2026-11-21", deep_link="/#/aircraft", location_id=1_000_000_005)
    assert border[1] is True and conn.execute("SELECT location_id FROM alerts WHERE fortress_change_run_id = 'aircraft:r2'").fetchone()[0] is None         # a border block has no core place row
    with pytest.raises(ValueError):
        alerts.create_notice_alert_record(source="fortress", key="k", title="t", before_date=None, after_date=None, deep_link="/")
