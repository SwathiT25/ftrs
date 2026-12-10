"""The website list stored in the database.

Address checking runs everywhere. The database tests run only with TS_SITES_TEST_DB=1 and NEWS_DB_URL set, and they
use a temporary schema (pg_temp) that disappears when the connection closes, so no real table is touched.
"""
import importlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from newsmon_backend import sites_store as s  # noqa: E402


# ------------------------------ address checks ------------------------------

@pytest.mark.parametrize("typed,url,domain", [
    ("example.com", "https://example.com", "example.com"),
    ("  https://WWW.Example.com/News/  ", "https://WWW.Example.com/News/", "example.com"),
    ("http://en.sun.mv/", "http://en.sun.mv/", "en.sun.mv"),
    ("https://www.fmprc.gov.cn/en/", "https://www.fmprc.gov.cn/en/", "fmprc.gov.cn"),
    ("https://news.example.com:8443/a?b=1", "https://news.example.com:8443/a?b=1", "news.example.com"),
])
def test_good_addresses(typed, url, domain):
    assert s.normalize_url(typed) == (url, domain)


@pytest.mark.parametrize("bad", ["", "   ", "not a url", "ftp://example.com", "https://localhost", "https://exa mple.com", "https://user:pw@example.com",
                                 "https://example", "javascript:alert(1)", "https://" + "a" * 600 + ".com", "https://a..com"])
def test_bad_addresses_are_refused_with_a_reason(bad):
    with pytest.raises(s.SiteError) as exc:
        s.normalize_url(bad)
    assert exc.value.status == 422 and str(exc.value)


def test_same_website_with_and_without_www_has_one_domain():
    assert s.bare_domain("https://www.dawn.com/x") == s.bare_domain("dawn.com") == "dawn.com"


def test_group_names_become_keys():
    assert s.slug("North East India!") == "north_east_india" and s.slug("  ") == ""


def test_field_checks():
    assert s._clean({"language": "ZH", "type": "Think Tank", "label": "  X "}) == {"language": "zh", "type": "think_tank", "label": "X"}
    assert s._clean({"feed_url": ""}) == {"feed_url": None}
    with pytest.raises(s.SiteError):
        s._clean({"language": "english please"})
    with pytest.raises(s.SiteError):
        s._clean({"feed_url": "nope"})


def test_schema_name_is_checked():
    os.environ["TS_SITES_SCHEMA"] = "raw; drop table x"
    try:
        with pytest.raises(RuntimeError):
            importlib.reload(s)
    finally:
        os.environ.pop("TS_SITES_SCHEMA")
        importlib.reload(s)


# ------------------------------ database (opt-in) ------------------------------

needs_db = pytest.mark.skipif(os.getenv("TS_SITES_TEST_DB") != "1" or not os.getenv("NEWS_DB_URL"), reason="set TS_SITES_TEST_DB=1 and NEWS_DB_URL to run")


@pytest.fixture()
def store(monkeypatch):
    monkeypatch.setenv("TS_SITES_SCHEMA", "pg_temp")
    mod = importlib.reload(s)
    mod.reset_for_tests()
    yield mod
    mod.reset_for_tests()
    monkeypatch.delenv("TS_SITES_SCHEMA")
    importlib.reload(s)


@needs_db
def test_add_list_duplicate_update_delete(store):
    a = store.add_site({"url": "https://www.example.org/news", "label": "Example", "group": "Test Group", "language": "en"})
    assert a["domain"] == "example.org" and a["group"] == "test_group" and a["enabled"] and a["crawl_state"] == "requested"
    assert [g["label"] for g in store.list_groups()] == ["Test Group"]

    with pytest.raises(store.SiteError) as dup:                      # same site, different spelling
        store.add_site({"url": "example.org"})
    assert dup.value.status == 409 and dup.value.existing["id"] == a["id"]

    b = store.add_site({"url": "https://other.example.net", "enabled": False})
    assert b["label"] == "other.example.net" and b["crawl_state"] is None     # off: nothing to crawl
    assert [x["domain"] for x in store.list_sites()] == ["example.org", "other.example.net"]

    changed = store.update_site(b["id"], {"enabled": True, "label": "Other"})
    assert changed["enabled"] and changed["label"] == "Other" and changed["crawl_state"] == "requested"    # switching on asks for a crawl
    with pytest.raises(store.SiteError):                                                                     # can't take another site's domain
        store.update_site(b["id"], {"url": "https://example.org/x"})
    assert store.update_site(999999, {"label": "x"}) is None

    assert store.delete_site(a["id"]) is True and store.delete_site(a["id"]) is False
    assert [x["domain"] for x in store.list_sites()] == ["other.example.net"]
    again = store.add_site({"url": "https://example.org"})                  # a deleted domain can be added again
    assert again["id"] != a["id"]


@needs_db
def test_crawl_requests_and_started_state(store):
    a = store.add_site({"url": "https://one.example.org"})
    off = store.add_site({"url": "https://two.example.org", "enabled": False})
    assert [r["id"] for r in store.request_crawl([a["id"], off["id"]])] == [a["id"]]      # a disabled site is skipped
    store._run(lambda cur: cur.execute(f"UPDATE {store.SITES} SET crawl_started_at = now() WHERE id = %s", (a["id"],)))
    assert store.get_site(a["id"])["crawl_state"] == "started"
    store.request_crawl([a["id"]])
    assert store.get_site(a["id"])["crawl_state"] == "requested"                       # asked again after the last start


@needs_db
def test_seed_dry_run_then_apply(store):
    entries = [{"id": 7, "url": "https://a.example.org", "label": "A", "group": "china", "type": "news", "language": "zh", "enabled": True},
               {"id": 9, "url": "https://www.a.example.org/dup", "label": "A again", "group": "china"},
               {"id": 11, "url": "bad address", "label": "Bad"}]
    dry = store.seed(entries, {"china": "China"}, apply=False)
    assert dry["inserted"] == 1 and dry["skipped_existing"] == 1 and len(dry["invalid"]) == 1
    assert store.list_sites() == []                                              # a dry run writes nothing
    store.seed(entries, {"china": "China"}, apply=True)
    sites = store.list_sites()
    assert [(x["id"], x["group"], x["language"]) for x in sites] == [(7, "china", "zh")]
    assert store.add_site({"url": "https://b.example.org"})["id"] > 7         # new ids continue after the copied ones


# ------------------------------ crawl state ------------------------------

def _row(requested=None, started=None):
    return {"crawl_requested_at": requested, "crawl_started_at": started}


def test_crawl_state_and_stalled_warning():
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    assert s._crawl_state(_row()) is None
    assert s._crawl_state(_row(now)) == "requested"
    assert s._crawl_state(_row(now, now + timedelta(seconds=5))) == "started"
    assert s._crawl_state(_row(now, now - timedelta(hours=1))) == "requested"      # asked again after the last start
    assert s._stalled(_row(now)) is False
    assert s._stalled(_row(now - timedelta(minutes=s.PENDING_WARN_MINUTES + 1))) is True
    assert s._stalled(_row(now - timedelta(hours=2), now - timedelta(hours=1))) is False
