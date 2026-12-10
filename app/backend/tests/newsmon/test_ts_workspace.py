"""Day bounds, article filters and the day/month roll-ups for the Trusted Source workspace.
No database: the query function is replaced with canned rows shaped like the real ones."""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from newsmon_backend import db_source as d  # noqa: E402
from newsmon_backend import ts_articles as a  # noqa: E402

UTC = timezone.utc


# ------------------------------ day bounds ------------------------------

def test_ist_day_bounds_are_a_calendar_day_in_india():
    start, end = d.ist_day_bounds(date(2026, 11, 29))
    assert start.astimezone(UTC) == datetime(2026, 11, 28, 18, 30, tzinfo=UTC)   # IST is UTC+5:30
    assert end - start == timedelta(days=1)


def test_articles_table_clock_is_utc_naive():
    start, _ = d.ist_day_bounds(date(2026, 11, 29))
    assert d.articles_naive(start) == datetime(2026, 11, 28, 18, 30)
    assert d.articles_naive(start).tzinfo is None


def test_article_timestamps_carry_their_utc_offset():
    assert d.local_iso(datetime(2026, 11, 29, 10, 16, 21)).endswith("+00:00")
    assert d.local_iso(None) is None


def test_local_sql_converts_only_when_clocks_differ():
    assert d._local_sql("scraped_at", d.DATA_TZ) == "scraped_at"
    assert "AT TIME ZONE 'UTC'" in d._local_sql("scraped_at", "UTC")


def test_zone_names_are_checked_before_going_into_sql():
    with pytest.raises(d.DbSourceError):
        d._zone_sql("UTC'; DROP TABLE x; --")


# --------------------------- article filters ----------------------------

def test_like_pattern_matches_user_text_literally():
    assert a._like("100%_x") == r"%100\%\_x%"
    assert a._like("a\\b") == "%a\\\\b%"


def test_no_filters_means_no_where_clause():
    assert a._where(None, None, None, None, None) == ("", [])


def test_filters_are_parameters_not_text():
    where, params = a._where("balochistan'; --", "Dawn.com", "story", "2026-11-27", "2026-11-28")
    assert "balochistan" not in where and "dawn" not in where.lower() and "story" not in where
    assert where.count("%s") == len(params) == 6
    assert params[2] == ["dawn.com"]
    assert params[4] == datetime(2026, 11, 26, 18, 30)       # start of 27 Nov IST, in UTC
    assert params[5] == datetime(2026, 11, 28, 18, 30)       # end of 28 Nov IST, in UTC


def test_several_websites_in_one_filter():
    where, params = a._where(None, " Dawn.com, tribune.com.pk,,dawn.com ", None, None, None)
    assert where == " WHERE source = ANY(%s)"
    assert params == [["dawn.com", "tribune.com.pk"]]        # trimmed, lower-cased, no duplicates or blanks


def test_article_detail_returns_the_whole_text(monkeypatch):
    text = "x" * 50000
    monkeypatch.setattr(d, "_query", lambda sql, params=(): [{"id": 1, "title": "T", "source": "s", "url": "u", "published_date": None,
                                                               "scraped_at": None, "language": None, "content": text}])
    out = a.get_article(1)
    assert out["content"] == text and out["content_length"] == 50000 and "content_truncated" not in out


def test_unreadable_date_is_rejected():
    with pytest.raises(a.ArticleSearchError):
        a._where(None, None, None, "yesterday", None)


def test_search_pages_and_counts(monkeypatch):
    calls = []

    def fake(sql, params=()):
        calls.append((sql, params))
        if "json_agg" in sql:
            return [{"total": 120, "by_source": [{"source": "dawn.com", "n": 70}], "by_day": [{"d": date(2026, 11, 29), "n": 120}]}]
        return [{"id": 1, "title": "T", "source": "dawn.com", "url": "u", "published_date": None, "scraped_at": datetime(2026, 11, 29, 10, 0), "language": "English"}]

    monkeypatch.setattr(d, "_query", fake)
    out = a.search_articles(q="x", page=2, page_size=500)
    assert out["total"] == 120 and out["page_size"] == a.MAX_PAGE_SIZE and out["pages"] == 2
    assert out["by_source"] == [{"source": "dawn.com", "count": 70}]
    assert out["items"][0]["scraped_at"].endswith("+00:00")
    assert calls[1][1][-2:] == (a.MAX_PAGE_SIZE, a.MAX_PAGE_SIZE)  # LIMIT, OFFSET for page 2


def test_csv_has_bom_header_and_reports_more(monkeypatch):
    row = {"id": 1, "title": 'He said "hi", twice', "source": "s", "url": "u", "published_date": None, "scraped_at": None, "language": None}
    monkeypatch.setattr(d, "_query", lambda sql, params=(): [row] * (a.CSV_MAX_ROWS + 1))
    text, more = a.export_csv()
    assert text.startswith("﻿") and more is True
    assert text.count("\n") == a.CSV_MAX_ROWS + 1          # header + the capped rows
    assert '"He said ""hi"", twice"' in text


# ----------------------------- day / month ------------------------------

def _run(rid, started, status, sites_failed=0):
    return {"run_id": rid, "started_at": started.isoformat(), "last_log_at": (started + timedelta(hours=1)).isoformat(), "status": status,
            "sites_failed": sites_failed}


def _month_query(log_start, arts=()):
    """Canned answers for ts_month's two queries: the first run-log time, and new articles per day."""
    def fake(sql, params=()):
        return [{"t": log_start}] if "min(logged_at)" in sql else [{"d": k, "n": v} for k, v in arts]
    return fake


def test_month_marks_worst_result_and_missing_run_log(monkeypatch):
    runs = [_run("a", datetime(2026, 11, 14, 0, 30, tzinfo=UTC), "SUCCESS"),
            _run("b", datetime(2026, 11, 14, 8, 30, tzinfo=UTC), "FAILED", 5),
            _run("c", datetime(2026, 11, 14, 17, 0, tzinfo=UTC), "PARTIAL", 2)]     # 22:30 IST, still the 14th
    monkeypatch.setattr(d, "ts_fetch_runs", lambda *a, **k: runs)
    log_start = datetime(2026, 11, 14, 0, 30, tzinfo=UTC)

    monkeypatch.setattr(d, "_query", _month_query(log_start, [(date(2026, 11, 14), 4999)]))
    m = d.ts_month(2026, 11)
    by = {x["date"]: x for x in m["days"]}
    assert len(m["days"]) == 30
    assert by["2026-11-14"]["runs"] == 3 and by["2026-11-14"]["worst_result"] == "FAILED"
    assert by["2026-11-14"]["websites_failed"] == 7 and by["2026-11-14"]["new_articles"] == 4999
    assert by["2026-11-13"]["has_run_log"] is False and by["2026-11-13"]["runs"] == 0
    assert by["2026-11-14"]["has_run_log"] is True


def test_a_run_that_starts_just_after_midnight_utc_belongs_to_the_same_ist_day(monkeypatch):
    # 2026-11-14 19:00 UTC is 00:30 IST on the 15th
    monkeypatch.setattr(d, "ts_fetch_runs", lambda *a, **k: [_run("x", datetime(2026, 11, 14, 19, 0, tzinfo=UTC), "SUCCESS")])
    monkeypatch.setattr(d, "_query", _month_query(datetime(2026, 11, 1, tzinfo=UTC)))
    by = {x["date"]: x for x in d.ts_month(2026, 11)["days"]}
    assert by["2026-11-15"]["runs"] == 1 and by["2026-11-14"]["runs"] == 0


def test_december_rolls_into_next_year(monkeypatch):
    monkeypatch.setattr(d, "ts_fetch_runs", lambda *a, **k: [])
    monkeypatch.setattr(d, "_query", _month_query(None))
    m = d.ts_month(2026, 12)
    assert len(m["days"]) == 31 and m["days"][-1]["date"] == "2026-12-31"


# ------------------------------ GDELT articles ------------------------------

def test_gdelt_filters_are_parameters_and_the_site_is_the_link_host():
    from newsmon_backend import gdelt_articles as g
    where, params = g._where("myanmar'; --", "WWW.TheHindu.com, aol.com", None, "2026-11-27", "2026-11-27")
    assert "myanmar" not in where and where.count("%s") == len(params) == 5
    assert "article_title ILIKE" in where and "article_content ILIKE" in where          # keyword: title and full text
    assert params[2] == ["aol.com", "thehindu.com"]                                      # a typed "www." is ignored: the stored host has none
    assert params[3].hour == 0 and params[4].day == 28                                   # one IST calendar day: [27 00:00, 28 00:00)


def test_gdelt_article_detail_has_full_text_and_offset(monkeypatch):
    from newsmon_backend import gdelt_articles as g
    monkeypatch.setattr(d, "_query", lambda sql, params=(): [{"id": 7, "title": "T", "url": "https://a.com/x", "source": "a.com", "scraped_at": datetime(2026, 11, 30, 6, 0),
                                                               "globaleventid": 5, "content": "y" * 9000}])
    out = g.get_article(7)
    assert out["content_length"] == 9000 and out["scraped_at"].endswith("+05:30") and out["event_id"] == 5
