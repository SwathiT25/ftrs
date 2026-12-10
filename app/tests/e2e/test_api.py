"""API-*: the running app (login as the test admin) returns pipeline-produced data for each feature."""
import datetime as dt


def ok(r, *keys):
    assert r.status_code == 200, f"{r.request.url} -> {r.status_code} {r.text[:200]}"
    return r.json()


def test_API_health(api):
    import requests, os
    assert requests.get(os.environ.get("FC_TEST_API", "http://127.0.0.1:8310") + "/health", timeout=20).json()["status"] == "ok"


def test_API_IC_instability_classic(api):
    ok(api.get("/api/s2/meta"))
    d = ok(api.get("/api/s2/map"))
    assert d, "empty map payload"


def test_API_IA_instability_evg(api):
    ok(api.get("/api/evg/meta")); ok(api.get("/api/evg/pipeline"))
    ev = ok(api.get("/api/evg/events"))
    assert ev


def test_API_SN_summarizer_news(api):
    b = ok(api.get("/api/summarizer/date-bounds"))
    assert b["max_date"] and b["max_date"] >= str(dt.date.today() - dt.timedelta(days=1)), b
    src = ok(api.get("/api/summarizer/sources"))
    assert src["sources"][0]["count"] > 0
    assert len(ok(api.get("/api/summarizer/countries"))) > 50


def test_API_TN_trending(api):
    r = api.get("/api/news/trending_meta")
    assert r.status_code == 200, f"trending_meta {r.status_code}"


def test_API_NM_news_monitoring(api):
    d = ok(api.get("/api/newsmon/api/dashboard"))
    assert d


def test_API_TR_translator(api):
    ok(api.get("/api/translator/news/sources"))
    r = ok(api.get("/api/translator/posts?platform=telegram&lang=non_english&limit=5"))
    assert r["total"] > 0, "no translated non-English telegram posts"
