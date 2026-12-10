"""Tests for `app.retrieval.query_scope.sql_filter`'s date-range SQL.

Verifies the end_date bound is exclusive-of-the-next-day (not `<=` against a
bare date, which silently drops the entire last day of the requested range -
see the module's own docstring for why a hard cast-to-midnight comparison is
wrong), and that the `timestamp_is_estimated` exemption is unaffected.
"""

from __future__ import annotations

from app.models.platforms import PLATFORMS
from app.retrieval import query_scope


def _reset():
    query_scope.set_date_range(None, None)


def test_sql_filter_no_scope_returns_empty():
    _reset()
    spec = PLATFORMS["facebook_posts"]
    assert query_scope.sql_filter(spec) == ("", [])


def test_sql_filter_uses_exclusive_end_date_bound():
    spec = PLATFORMS["facebook_posts"]
    query_scope.set_date_range("2024-01-01", "2024-01-31")
    try:
        sql, params = query_scope.sql_filter(spec)
    finally:
        _reset()

    assert "timestamp < %s::date + interval '1 day'" in sql
    assert "timestamp <= %s" not in sql
    assert params == ["2024-01-01", "2024-01-31"]


def test_sql_filter_start_date_only_is_unaffected():
    spec = PLATFORMS["facebook_posts"]
    query_scope.set_date_range("2024-01-01", None)
    try:
        sql, params = query_scope.sql_filter(spec)
    finally:
        _reset()

    assert "timestamp >= %s" in sql
    assert "interval '1 day'" not in sql
    assert params == ["2024-01-01"]


def test_sql_filter_end_date_only_uses_exclusive_bound():
    spec = PLATFORMS["facebook_posts"]
    query_scope.set_date_range(None, "2024-01-31")
    try:
        sql, params = query_scope.sql_filter(spec)
    finally:
        _reset()

    assert "timestamp < %s::date + interval '1 day'" in sql
    assert params == ["2024-01-31"]


def test_sql_filter_exempts_platforms_with_no_usable_timestamp():
    """pinterest_posts carries `posted_at` but it is populated on 0 of 593 rows, so
    `posted_at >= X` is never true and filtering would drop the platform entirely
    rather than bound it. `timestamp_missing` exempts it."""
    spec = PLATFORMS["pinterest_posts"]
    assert spec.timestamp_missing is True
    query_scope.set_date_range("2024-01-01", "2024-01-31")
    try:
        sql, params = query_scope.sql_filter(spec)
    finally:
        _reset()

    assert (sql, params) == ("", [])


def test_reddit_is_now_date_filterable():
    """reddit_posts USED to be exempt via `timestamp_is_estimated=True`, on the
    claim that posted_at equalled scraped_at. Re-measured against live data:
    posted_at is populated on 30,748 of 31,531 rows and zero rows match
    scraped_at, so the exemption was suppressing date filtering on the largest
    text corpus in the set for no reason."""
    spec = PLATFORMS["reddit_posts"]
    assert spec.timestamp_is_estimated is False
    assert spec.timestamp_missing is False
    query_scope.set_date_range("2024-01-01", "2024-01-31")
    try:
        sql, params = query_scope.sql_filter(spec)
    finally:
        _reset()

    assert f"{spec.timestamp_col} >= %s" in sql
    assert params == ["2024-01-01", "2024-01-31"]
