"""Tests for `app.tools.analytics_tools` (volume-trend analytics, mocked database).

Verifies:
- `_volume_for_table`'s end_date bound is exclusive-of-the-next-day (same fix,
  applied independently, as `query_scope.sql_filter` - this function builds its
  own SQL and does not go through query_scope).
- `get_volume_trend` returns the MOST RECENT `MAX_DAILY_BUCKETS_RETURNED` days
  when a keyword's activity spans more days than that, not the oldest ones.
"""

from __future__ import annotations

import datetime
from unittest.mock import MagicMock

from app.tools import analytics_tools


def test_volume_for_table_uses_exclusive_end_date_bound():
    cur = MagicMock()
    cur.fetchall = MagicMock(return_value=[])

    analytics_tools._volume_for_table(
        cur, "facebook_posts", "test:*", start_date="2024-01-01", end_date="2024-01-31",
    )

    sql, params = cur.execute.call_args[0]
    assert "timestamp < %s::date + interval '1 day'" in sql
    assert "timestamp <= %s" not in sql
    assert params == ["test:*", "2024-01-01", "2024-01-31"]


def test_volume_for_table_start_date_only_is_unaffected():
    cur = MagicMock()
    cur.fetchall = MagicMock(return_value=[])

    analytics_tools._volume_for_table(
        cur, "facebook_posts", "test:*", start_date="2024-01-01", end_date=None,
    )

    sql, params = cur.execute.call_args[0]
    assert "timestamp >= %s" in sql
    assert "interval '1 day'" not in sql
    assert params == ["test:*", "2024-01-01"]


def test_get_volume_trend_returns_most_recent_days_when_truncated(monkeypatch):
    base = datetime.date(2024, 1, 1)
    total_days = 90
    synthetic = [
        {"date": str(base + datetime.timedelta(days=i)), "count": i + 1}
        for i in range(total_days)
    ]

    monkeypatch.setattr(
        analytics_tools,
        "_volume_for_table",
        lambda cur, table, tsquery, start_date, end_date: synthetic,
    )

    dummy_cur = MagicMock()
    dummy_cur.__enter__ = MagicMock(return_value=dummy_cur)
    dummy_cur.__exit__ = MagicMock(return_value=False)
    dummy_conn = MagicMock()

    monkeypatch.setattr(analytics_tools, "get_connection", lambda: dummy_conn)
    monkeypatch.setattr(analytics_tools, "dict_cursor", lambda conn: dummy_cur)

    result = analytics_tools.get_volume_trend(keyword_query="test", platform="facebook_posts")

    daily = result["daily_totals"]
    assert len(daily) == analytics_tools.MAX_DAILY_BUCKETS_RETURNED
    assert daily[0]["date"] == str(base + datetime.timedelta(days=total_days - analytics_tools.MAX_DAILY_BUCKETS_RETURNED))
    assert daily[-1]["date"] == str(base + datetime.timedelta(days=total_days - 1))
    assert result["daily_bucket_count"] == total_days
    assert result["total_matches"] == sum(i + 1 for i in range(total_days))
    dummy_conn.close.assert_called_once()


def test_get_volume_trend_returns_all_days_when_under_the_cap(monkeypatch):
    base = datetime.date(2024, 1, 1)
    synthetic = [
        {"date": str(base + datetime.timedelta(days=i)), "count": 1}
        for i in range(10)
    ]

    monkeypatch.setattr(
        analytics_tools,
        "_volume_for_table",
        lambda cur, table, tsquery, start_date, end_date: synthetic,
    )

    dummy_cur = MagicMock()
    dummy_cur.__enter__ = MagicMock(return_value=dummy_cur)
    dummy_cur.__exit__ = MagicMock(return_value=False)
    dummy_conn = MagicMock()

    monkeypatch.setattr(analytics_tools, "get_connection", lambda: dummy_conn)
    monkeypatch.setattr(analytics_tools, "dict_cursor", lambda conn: dummy_cur)

    result = analytics_tools.get_volume_trend(keyword_query="test", platform="facebook_posts")

    assert len(result["daily_totals"]) == 10
    assert result["daily_totals"][0]["date"] == str(base)
