"""The dates a person asks a scan for must be possible."""
from __future__ import annotations

from datetime import date

import pytest
from fastapi import HTTPException

from fortress.api import routes as api

TODAY = date(2026, 11, 14)


def _refused(before, after) -> str:
    with pytest.raises(HTTPException) as err:
        api._check_date_window(before, after, TODAY)
    assert err.value.status_code == 400
    return str(err.value.detail)


def test_good_dates_pass():
    api._check_date_window(None, TODAY, TODAY)
    api._check_date_window(date(2026, 11, 1), date(2026, 11, 14), TODAY)
    api._check_date_window(date(2016, 1, 1), date(2016, 3, 1), TODAY)


def test_future_dates_are_refused_with_the_scan_time_zone_date():
    assert "after_date cannot be in the future" in _refused(None, date(2026, 11, 15)) and "2026-11-14" in _refused(None, date(2026, 11, 15))
    assert "before_date cannot be in the future" in _refused(date(2026, 12, 1), date(2026, 12, 2))


def test_dates_before_the_archive_are_refused():
    assert "2016" in _refused(None, date(2015, 12, 31))
    assert "before_date is before" in _refused(date(2010, 1, 1), date(2026, 1, 1))


def test_two_dates_too_far_apart_are_refused_and_the_limit_can_be_changed(monkeypatch):
    assert "days apart" in _refused(date(2024, 1, 1), date(2026, 11, 14))
    monkeypatch.setenv("FORTRESS_MAX_COMPARE_DAYS", "1100")
    api._check_date_window(date(2024, 1, 1), date(2026, 11, 14), TODAY)
    monkeypatch.setenv("FORTRESS_MAX_COMPARE_DAYS", "nonsense")
    assert api._max_compare_days() == 400
