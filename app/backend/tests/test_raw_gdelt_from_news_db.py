"""The raw GDELT feed is read from shaktidb_news (``raw.gdelt_events`` / ``raw.gdelt_mentions`` /
``raw.gdelt_gkg``), never from the `gdelt` database's ``raw.events`` / ``raw.mentions`` / ``raw.gkg``.

Offline: the database layer is replaced by fakes, so these tests pin the SQL text and the DSN that each query
would use.

Layout
  1. summarizer ``_news_dsn()``          which DSN the raw-feed queries connect with
  2. summarizer raw-feed queries         DSN + table names of each query that reads the feed
  3. s2 thematic ``service.py``          no cross-database join, no ``raw.*`` on the gdelt connection
"""

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import service  # noqa: E402
from summarizer_backend.services import summarizer_service as svc  # noqa: E402

OLD_RAW = re.compile(r"\braw\.(events|mentions|gkg)\b")   # the gdelt-database names that must no longer be queried
ANY_RAW = re.compile(r"\braw\.")


def _flat(sql):
    return " ".join(sql.split())


# =====================================================================================================================
# 1. summarizer: _news_dsn()
# =====================================================================================================================

class TestNewsDsn:
    def test_explicit_setting_wins(self, monkeypatch):
        monkeypatch.setenv("S2_NEWS_DSN", "host=n dbname=elsewhere")
        monkeypatch.setenv("S2_PG_DSN", "host=g dbname=gdelt")
        assert svc._news_dsn() == "host=n dbname=elsewhere"

    @pytest.mark.parametrize("gdelt_dsn, expected", [
        ("host=h port=1 dbname=gdelt user=u password=p", "host=h port=1 dbname=shaktidb_news user=u password=p"),
        ("postgresql://u:p@h:13355/gdelt", "postgresql://u:p@h:13355/shaktidb_news"),
        ("postgresql://u:p@h:13355/gdelt?sslmode=disable", "postgresql://u:p@h:13355/shaktidb_news?sslmode=disable"),
        ("host=h user=u", "host=h user=u dbname=shaktidb_news"),
    ], ids=["key-value", "url", "url-with-options", "no-dbname"])
    def test_database_of_the_gdelt_dsn_is_swapped(self, monkeypatch, gdelt_dsn, expected):
        monkeypatch.delenv("S2_NEWS_DSN", raising=False)
        monkeypatch.setenv("S2_PG_DSN", gdelt_dsn)
        assert svc._news_dsn() == expected

    def test_none_when_nothing_is_configured(self, monkeypatch):
        monkeypatch.delenv("S2_NEWS_DSN", raising=False)
        monkeypatch.delenv("S2_PG_DSN", raising=False)
        assert svc._news_dsn() is None


# =====================================================================================================================
# 2. summarizer: the queries that read the raw feed
# =====================================================================================================================

class _Recorder:
    """Stands in for psycopg.connect: records every DSN and statement, returns no rows."""

    def __init__(self):
        self.dsns, self.sql = [], []

    def __call__(self, dsn, *args, **kwargs):
        self.dsns.append(dsn)
        return _RecordingConn(self)


class _RecordingConn:
    read_only = False

    def __init__(self, recorder):
        self._rec = recorder

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self._rec.sql.append(_flat(sql))

    def fetchall(self):
        return []


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder()
    monkeypatch.setenv("S2_PG_DSN", "host=h dbname=gdelt user=u password=p")
    monkeypatch.delenv("S2_NEWS_DSN", raising=False)
    monkeypatch.setattr(svc.psycopg, "connect", rec)
    monkeypatch.setattr(svc, "_lookup_article_ids_by_url", lambda urls: [])
    return rec


RAW_FEED_QUERIES = {
    "mention_dates": (lambda: svc._resolve_mention_dates(["http://a"]),
                      ["FROM raw.gdelt_mentions"]),
    "mention_times": (lambda: svc._resolve_mention_times(["http://a"]),
                      ["FROM raw.gdelt_mentions"]),
    "event_dates": (lambda: svc._resolve_event_dates(["1"]), ["FROM raw.gdelt_events"]),
    "event_times": (lambda: svc._resolve_event_times(["1"]), ["FROM raw.gdelt_events"]),
    "date_prefilter": (lambda: svc._date_scoped_article_ids("2026-11-01", "2026-11-01",
                                                            include_gdelt=True, include_trusted=False),
                       ["FROM raw.gdelt_events", "FROM raw.gdelt_mentions"]),
}


@pytest.mark.parametrize("run, tables", RAW_FEED_QUERIES.values(), ids=RAW_FEED_QUERIES.keys())
def test_raw_feed_queries_use_the_news_database_and_the_gdelt_prefixed_tables(recorder, run, tables):
    run()
    assert recorder.sql, "expected at least one statement"
    assert all("dbname=shaktidb_news" in dsn for dsn in recorder.dsns)
    for table in tables:
        assert any(table in s for s in recorder.sql), f"{table} was never queried"
    assert not any(OLD_RAW.search(s) for s in recorder.sql)


def test_event_lookups_no_longer_touch_the_frozen_metrics_schema(recorder):
    """Event dates/times come from raw.gdelt_events in shaktidb_news; filtered_ecv2_prod_metrics is never read."""
    svc._resolve_event_dates(["1"])
    svc._resolve_event_times(["1"])
    assert recorder.dsns and all("dbname=shaktidb_news" in dsn for dsn in recorder.dsns)
    assert not any("filtered_ecv2_prod" in s for s in recorder.sql)


# =====================================================================================================================
# 3. s2 thematic service.py: no cross-database join, no raw.* on the gdelt connection
# =====================================================================================================================

class _Db:
    """Stands in for service.q (gdelt) and service.q_news (shaktidb_news); records the SQL sent to each.

    ``q`` always returns ``filtered_rows``; ``q_news`` returns the rows of the first marker found in the SQL.
    """

    def __init__(self, filtered_rows, news_rows_by_marker):
        self.filtered_rows = filtered_rows
        self.news = news_rows_by_marker
        self.gdelt_sql, self.news_sql = [], []

    def q(self, sql, params=()):
        self.gdelt_sql.append(_flat(sql))
        return list(self.filtered_rows)

    def q_news(self, sql, params=()):
        flat = _flat(sql)
        self.news_sql.append(flat)
        return next((list(rows) for marker, rows in self.news.items() if marker in flat), [])


@pytest.fixture
def db(monkeypatch):
    def install(filtered_rows=(), news=None):
        fake = _Db(filtered_rows, news or {})
        monkeypatch.setattr(service, "q", fake.q)
        monkeypatch.setattr(service, "q_news", fake.q_news)
        return fake
    return install


GKG_TITLES = "FROM raw.gdelt_gkg g WHERE"
NEWS_MENTIONS = "FROM raw.gdelt_mentions m"


def _assert_gdelt_connection_reads_no_raw_table(fake):
    assert fake.gdelt_sql and not any(ANY_RAW.search(s) for s in fake.gdelt_sql)


def _assert_no_old_raw_name(fake):
    assert not any(OLD_RAW.search(s) for s in fake.gdelt_sql + fake.news_sql)


class TestResolveMentionUrlsLive:
    def test_urls_from_filtered_table_titles_and_fallback_from_the_news_database(self, db):
        fake = db(
            [{"globaleventid": 1, "url": "http://one"}],
            {GKG_TITLES: [{"url": "http://one", "title": "Tom &amp; Jerry"}],
             NEWS_MENTIONS: [{"globaleventid": "2", "url": "http://two", "title": None}]},
        )
        out = service._resolve_mention_urls_live([1, 2], need_title=True)

        assert out[1] == {"url": "http://one", "title": "Tom & Jerry"}   # news GKG title, unescaped once
        assert out[2]["url"] == "http://two"                             # no filtered row: news mentions fallback
        _assert_gdelt_connection_reads_no_raw_table(fake)                # filtered_table only
        _assert_no_old_raw_name(fake)
        assert all("raw.gdelt_" in s for s in fake.news_sql)

    def test_gkg_is_not_read_when_no_title_is_needed(self, db):
        fake = db([{"globaleventid": 1, "url": "http://one"}])
        service._resolve_mention_urls_live([1], need_title=False)
        assert not any("gdelt_gkg" in s for s in fake.news_sql)

    def test_a_failed_title_lookup_keeps_the_url(self, db, monkeypatch):
        db([{"globaleventid": 1, "url": "http://one"}])
        monkeypatch.setattr(service, "q_news", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
        out = service._resolve_mention_urls_live([1], need_title=True)
        assert out[1] == {"url": "http://one", "title": None}


class TestResolveNews:
    def test_titles_come_from_news_gkg_and_no_raw_table_is_read_from_gdelt(self, db):
        fake = db(
            [{"globaleventid": 1, "url": "http://one", "mentiontimedate": "20261101000000", "mentiondoctone": "-2.5"}],
            {GKG_TITLES: [{"url": "http://one", "title": "Headline &#x2014; here"}]},
        )
        news = service._resolve_news([1])

        assert news and news[0]["url"] == "http://one"
        assert news[0]["title"] == "Headline — here"
        _assert_gdelt_connection_reads_no_raw_table(fake)
        _assert_no_old_raw_name(fake)

    def test_falls_back_to_news_mentions_when_filtered_table_has_nothing(self, db):
        fake = db(news={NEWS_MENTIONS: [
            {"globaleventid": "9", "url": "http://nine", "mentiontimedate": "20261101000000",
             "mentiondoctone": "1.0", "title": "Nine"}]})
        news = service._resolve_news([9])

        assert news and news[0]["url"] == "http://nine"
        assert not any(ANY_RAW.search(s) for s in fake.gdelt_sql)
