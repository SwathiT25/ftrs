"""Everything the Summarizer filters on or hands to the UI is in IST (SUMMARIZER_DAY_TZ, Asia/Kolkata), converted from
GDELT's UTC stamps BEFORE any comparison or display; and the country list comes from the live news database."""

import os
import sys

import pytest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)

from summarizer_backend.services import gdelt_filters, summarizer_service as svc  # noqa: E402


class _Conn:
    read_only = False

    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchall(self):
        return self._rows


@pytest.fixture
def rows(monkeypatch):
    holder = {"rows": []}
    monkeypatch.setenv("S2_PG_DSN", "host=h dbname=gdelt user=u password=p")
    monkeypatch.delenv("S2_NEWS_DSN", raising=False)
    monkeypatch.setattr(svc.psycopg, "connect", lambda *a, **k: _Conn(holder["rows"]))
    return holder


def test_the_day_zone_is_ist():
    assert str(svc._DAY_TZ) == "Asia/Kolkata"


def test_an_event_recorded_late_in_the_utc_day_belongs_to_the_next_ist_day(rows):
    rows["rows"] = [
        {"globaleventid": "1", "dateadded": "20261111182959"},   # 23:59:59 IST on 11 Nov
        {"globaleventid": "2", "dateadded": "20261111183000"},   # 00:00:00 IST on 12 Nov
        {"globaleventid": "3", "dateadded": "20261112003000"},   # 06:00 IST on 12 Nov
    ]
    assert svc._resolve_event_dates(["1", "2", "3"]) == {"1": "2026-11-11", "2": "2026-11-12", "3": "2026-11-12"}


def test_event_times_are_returned_in_ist_not_utc(rows):
    rows["rows"] = [{"globaleventid": "2", "dateadded": "20261111183000"}]
    assert svc._resolve_event_times(["2"]) == {"2": "2026-11-12T00:00:00+05:30"}


def test_mention_times_are_in_ist_and_the_earliest_mention_wins_by_instant(rows):
    rows["rows"] = [
        {"mentionidentifier": "http://a", "mentiontimedate": "20261112060000"},
        {"mentionidentifier": "http://a", "mentiontimedate": "20261111183000"},
        {"mentionidentifier": "http://b", "mentiontimedate": "garbage"},
    ]
    assert svc._resolve_mention_times(["http://a", "http://b"]) == {"http://a": "2026-11-12T00:00:00+05:30"}


def test_mention_dates_use_the_ist_day(rows):
    rows["rows"] = [{"mentionidentifier": "http://a", "mentiontimedate": "20261111183000"},
                    {"mentionidentifier": "http://c", "mentiontimedate": "20261111182959"}]
    assert svc._resolve_mention_dates(["http://a", "http://c"]) == {"http://a": "2026-11-12", "http://c": "2026-11-11"}


class _Hit:
    def __init__(self, published_at=None, url="http://x", gid=None):
        self.sourceurl = url
        self.source = {"published_at": published_at, "gdelt": {"globaleventid": gid} if gid else {}}


def test_published_time_fallback_is_normalised_to_ist_and_a_bare_date_stays_a_date():
    assert svc._resolve_hit_time(_Hit("2026-11-11T20:00:00+00:00"), {}, {}) == "2026-11-12T01:30:00+05:30"
    assert svc._resolve_hit_time(_Hit("2026-11-11T20:00:00"), {}, {}) == "2026-11-12T01:30:00+05:30"   # naive = UTC
    assert svc._resolve_hit_time(_Hit("2026-11-11"), {}, {}) == "2026-11-11"
    assert svc._resolve_hit_time(_Hit(None), {}, {}) is None


def test_the_date_prefilter_window_is_cut_at_ist_midnight():
    start, end = svc._day_bounds_utc("2026-11-12", "2026-11-12")
    assert svc._gdelt_compact(start) == "20261111183000" and svc._gdelt_compact(end) == "20261112183000"


class _PgConn:
    def __init__(self, rec):
        self.rec = rec

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def set_session(self, **kw):
        self.rec["session"] = kw

    def cursor(self, cursor_factory=None):
        return self

    def execute(self, sql):
        self.rec["sql"] = sql

    def fetchall(self):
        return [{"code": "IN", "name": "India"}, {"code": "PK", "name": "Pakistan"}]


def test_country_list_comes_from_the_live_news_tables_plus_the_eight_territories(monkeypatch):
    rec = {}
    for k, v in {"PRIMARY_POSTGRES_HOST": "h", "PRIMARY_POSTGRES_USER": "u", "PRIMARY_POSTGRES_PASSWORD": "p",
                 "PRIMARY_POSTGRES_DB": "gdelt"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("NEWS_PG_DBNAME", "shaktidb_news")
    monkeypatch.setattr(gdelt_filters, "_countries_cache", None)
    monkeypatch.setattr(gdelt_filters.psycopg2, "connect", lambda **kw: rec.setdefault("kw", kw) and _PgConn(rec))
    out = gdelt_filters.get_countries()
    assert rec["kw"]["dbname"] == "shaktidb_news"
    assert "tmc.m_geo_metrics" in rec["sql"] and "filtered_ecv2" not in rec["sql"]
    assert rec["session"] == {"readonly": True}
    codes = {r["code"] for r in out}
    assert {"IN", "PK", "FK", "TK", "WQ", "BQ", "IO", "JQ", "LQ", "PF"} <= codes and len(codes) == 10
    assert [r["name"] for r in out] == sorted(r["name"] for r in out)
