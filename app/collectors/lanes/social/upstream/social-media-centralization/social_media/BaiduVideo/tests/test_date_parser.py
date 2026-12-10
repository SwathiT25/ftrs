from datetime import datetime

import pytest

from utils.date_parser import parse_published

REF = "2026-10-01T07:41:43.688Z"
REF_DT = datetime(2026, 10, 1, 7, 41, 43)   # parser drops sub-second noise


@pytest.mark.parametrize("text,delta_seconds,precision", [
    ("30分钟前", 30 * 60, "minute"),
    ("5小时前", 5 * 3600, "hour"),
    ("十二小时前", 12 * 3600, "hour"),
    ("半小时前", 1800, "hour"),
    ("1个半小时前", 5400, "hour"),
    ("3天前", 3 * 86400, "day"),
    ("三天前", 3 * 86400, "day"),
    ("2周前", 14 * 86400, "week"),
    ("1个月前", 30 * 86400, "month"),
    ("2个月前", 60 * 86400, "month"),
    ("1年前", 365 * 86400, "year"),
    ("昨天", 86400, "day"),
    ("前天", 2 * 86400, "day"),
    ("刚刚", 0, "minute"),
])
def test_relative_resolves_against_reference(text, delta_seconds, precision):
    p = parse_published(text, REF)
    assert p is not None
    assert (REF_DT - p.dt).total_seconds() == pytest.approx(delta_seconds)
    assert p.precision == precision


def test_relative_uses_reference_not_now():
    a = parse_published("1个月前", "2026-10-01T00:00:00Z")
    b = parse_published("1个月前", "2026-11-01T00:00:00Z")
    assert (b.dt - a.dt).days == 31


def test_date_only_is_cst_and_latest_is_end_of_day():
    p = parse_published("2026-10-01", REF)
    assert p.precision == "date"
    assert p.dt == datetime(2026, 9, 30, 16, 0, 0)          # midnight CST in UTC
    assert p.latest == datetime(2026, 10, 1, 15, 59, 59)    # end of that CST day


def test_date_with_time():
    p = parse_published("2026-10-01 10:00", REF)
    assert p.dt == datetime(2026, 10, 1, 2, 0, 0)
    assert p.precision == "minute"


def test_month_day_infers_previous_year_across_new_year():
    p = parse_published("12-30", "2026-01-02T00:00:00Z")
    assert p.dt.year == 2025


@pytest.mark.parametrize("bad", [None, "", "   ", "garbage", "soon", "99999天前x", True])
def test_unparseable_returns_none(bad):
    assert parse_published(bad, REF) is None


def test_invalid_calendar_date_returns_none():
    assert parse_published("2026-02-31", REF) is None
