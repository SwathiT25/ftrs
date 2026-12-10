"""newsmon_backend fills its database settings from the platform's NEWS_PG_* variables, and never overrides an explicit setting."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from newsmon_backend import apply_db_defaults  # noqa: E402

PG = {"NEWS_PG_HOST": "db.example", "NEWS_PG_PORT": "5433", "NEWS_PG_USER": "news-media", "NEWS_PG_PASSWORD": "p@ss:w/rd", "NEWS_PG_DBNAME": "news"}


def test_builds_url_sources_and_store_from_news_pg():
    env = dict(PG)
    apply_db_defaults(env)
    assert env["NEWS_DB_URL"] == "postgresql://news-media:p%40ss%3Aw%2Frd@db.example:5433/news"   # special characters are escaped
    assert env["DB_SOURCES"] == "ts,satp,gdelt"
    assert env["TS_SITES_STORE"] == "db"


def test_explicit_settings_win():
    env = {**PG, "NEWS_DB_URL": "postgresql://x@y/z", "DB_SOURCES": "ts", "TS_SITES_STORE": "api"}
    apply_db_defaults(env)
    assert env["NEWS_DB_URL"] == "postgresql://x@y/z" and env["DB_SOURCES"] == "ts" and env["TS_SITES_STORE"] == "api"


def test_nothing_configured_stays_off():
    env = {}
    apply_db_defaults(env)
    assert env == {}      # no database -> no sources, no store: the module stays inert (log folders / scraper API still work)
