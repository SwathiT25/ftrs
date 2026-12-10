"""Relative periods are read deterministically ('last 3 years' once became 3 months)."""
from datetime import date

import pytest

from geoint.modules.assistant.application import live_resolver
from geoint.modules.assistant.application.dispatcher import _deterministic_flow_hint
from geoint.modules.assistant.domain.temporal import add_months, relative_period_reading, window_start

NOW = date(2026, 10, 15)


@pytest.mark.parametrize("query,start,end", [
    ("change in Amo Chu in the last 3 years", date(2023, 10, 15), NOW),
    ("last three years", date(2023, 10, 15), NOW),
    ("past two years", date(2024, 10, 15), NOW),
    ("over the last 6 months", date(2026, 4, 15), NOW),
    ("last 2 weeks", date(2026, 10, 1), NOW),
    ("last fortnight", date(2026, 10, 1), NOW),          # a fortnight is two weeks
    ("last year", date(2025, 1, 1), date(2025, 12, 31)),
    ("previous month", date(2026, 9, 1), date(2026, 9, 30)),
    ("last quarter", date(2026, 7, 1), date(2026, 9, 30)),
    ("past year", date(2025, 10, 15), NOW),
    ("this year", date(2026, 1, 1), NOW),
    ("year to date", date(2026, 1, 1), NOW),
    ("since 2022", date(2022, 1, 1), NOW),
    ("since March 2024", date(2024, 3, 1), NOW),
    ("a year ago till now", date(2025, 10, 15), NOW),
])
def test_periods(query, start, end):
    r = relative_period_reading(query, NOW)
    assert r and (r["start"], r["end"]) == (start, end), r


def test_no_period_in_plain_questions():
    for q in ("hello", "which region has the most change", "change in 2022", "between 2021-01-01 and 2021-02-01"):
        assert relative_period_reading(q, NOW) is None


def test_calendar_months_not_30_day_blocks():
    assert add_months(date(2026, 3, 31), -1) == date(2026, 2, 28)
    assert window_start(NOW, 6, "months") == date(2026, 4, 15)          # was 180 days back = 18 April
    assert window_start(NOW, 3, "years") == date(2023, 10, 15)


def test_dispatcher_treats_these_as_relative():
    assert _deterministic_flow_hint("change in Amo Chu in the last 3 years 2026-01-05") == "live"
    assert _deterministic_flow_hint("change in Amo Chu past two years 2026-01-05") == "live"
    assert _deterministic_flow_hint("change in Amo Chu since 2022 2026-01-05") == "live"


def test_resolver_knows_weeks_and_years():
    src = open(live_resolver.__file__, encoding="utf-8").read()
    assert '"weeks"' in src and '"years"' in src and "window_start(today, n, unit)" in src
