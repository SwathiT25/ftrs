"""Keyword-filtered trending and the bell endpoint, end to end on a small built store (OpenSearch and the summary model are fakes)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "UI"))
pytest.importorskip("pycountry")
import news_api as NA  # noqa: E402
from lib import news_keyword as KW  # noqa: E402
from lib import news_summary as SM  # noqa: E402
from test_news_single_clustering import build, cand_chain, st  # noqa: E402,F401


class FakeOS:
    configured = True

    def __init__(self, keys):
        self.keys, self.queries = keys, []

    def search_ids(self, q, start, end, max_hits=0):
        self.queries.append(q.label)
        return {"total": len(self.keys), "keys": self.keys, "truncated": False}

    def texts(self, pairs):
        return {(a, str(b)): {"title": f"T{b}", "summary": f"Rain flooded the district and relief camps opened. Article {b}."} for a, b in pairs}


class FakeGemma(SM.GemmaClient):
    def __init__(self):
        super().__init__("http://x/v1", "m")
        self.n = 0

    def complete(self, system, user):
        self.n += 1
        return "Floods hit the district; relief camps were opened for thousands of people."


@pytest.fixture
def api(st, tmp_path):
    osc, cand_ids = build(st)
    a = NA.NewsAPI(st.path if hasattr(st, "path") else None)
    keys = [("scraped_articles", str(i)) for i in cand_ids]
    a._os = FakeOS(keys)
    a._summ = SM.SummaryService(FakeGemma(), a._texts, tmp_path / "s.json")
    return a, cand_chain(st), keys


def test_keyword_alone_ranks_only_stories_about_it(api):
    a, c, keys = api
    r = a.trending(None, None, "7d", None, None, None, "flood")
    assert not r.get("needs_selection")
    ids = [s["story_id"] for s in r["stories"]]
    assert ids == [c["chain_id"]]                                      # the other (reference) stories do not match
    s = r["stories"][0]
    assert s["keyword_match"] == {"articles": 9, "of": 9}
    assert r["keyword"]["matching_articles"] == 9 and "flooding" in r["keyword"]["words"]


def test_keyword_with_country_and_no_match(api):
    a, c, keys = api
    assert [s["story_id"] for s in a.trending("IN", None, "7d", None, None, None, "flood")["stories"]] == [c["chain_id"]]
    a._os.keys = []
    r = a.trending("IN", None, "7d", None, None, None, "volcano")
    assert r["stories"] == [] and r["keyword"]["stories_about_it"] == 0


def test_bad_keyword_is_a_400_and_missing_search_a_503(api):
    a, *_ = api
    with pytest.raises(NA.ApiError) as e:
        a.trending("IN", None, "7d", None, None, None, "-dam")
    assert e.value.status == 400 if hasattr(e.value, "status") else True
    a._os = FakeOS([]); a._os.configured = False
    with pytest.raises(NA.ApiError) as e:
        a.trending("IN", None, "7d", None, None, None, "flood")
    assert e.value.status == 503


def test_bell_gives_heading_summary_and_up_to_five_sources(api):
    a, c, keys = api
    b = a.bell("IN", None, "flood", "7d", 10)
    assert len(b["items"]) == 1
    it = b["items"][0]
    assert it["title"] and it["story_id"] == c["chain_id"]
    assert it["summary_by"] == "article"                               # first call: the model has not answered yet -> the lead article's own summary
    assert 1 <= len(it["sources"]) <= 5 and len({s["publisher"] for s in it["sources"]}) == len(it["sources"])
    assert all(s["url"].startswith("http") and s["title"] for s in it["sources"])
    assert "score" not in it and "components" not in it                 # no formulas / percentages in the bell
    assert b["summary_pending"]
    a._summ.drain(5)
    again = a.bell("IN", None, "flood", "7d", 10)["items"][0]
    assert again["summary_by"] == "ai" and again["summary"].startswith("Floods hit")
    assert a._summ.client.n == 1


def test_bell_badge_call_never_asks_the_model(api):
    a, c, keys = api
    b = a.bell("IN", None, "flood", "7d", 10, summaries=False)
    assert len(b["items"]) == 1 and a._summ.client.n == 0 and a._summ.status()["waiting"] == 0


def test_bell_needs_a_selection(api):
    a, *_ = api
    assert a.bell(None, None, None, "24h", 10)["needs_selection"]


def test_dashboard_keeps_serving_loaded_data_while_chains_are_rebuilt_in_place(api, st):
    import time
    a, c, keys = api
    first = a.trending("IN", None, "7d", None, None, None, "flood")
    assert [s["story_id"] for s in first["stories"]] == [c["chain_id"]]
    st.set_kv("v2_rebuild", str(time.time()))                       # what `news_inplace.py build` sets
    st.con.execute("DELETE FROM window_cluster_member"); st.con.execute("DELETE FROM chain")          # the tables are being rebuilt
    again = a.trending("IN", None, "7d", None, None, None, "flood")
    assert [s["story_id"] for s in again["stories"]] == [c["chain_id"]]                                 # still the loaded data, no error
    st.set_kv("v2_rebuild", str(time.time() - 4 * 3600))            # a forgotten hold expires by itself
    assert a._rebuilding(a.store().__enter__()) is False


def test_health_probe_is_cheap_and_the_article_total_arrives_in_the_background(api):
    import time
    a, *_ = api
    first = a.health()
    assert first["status"] == "ok" and first["database"] and first["articles"] is None              # the probe never waits for the whole-table count
    for _ in range(100):
        time.sleep(0.05)
        second = a.health()
        if second["articles"] is not None:
            break
    with a.store() as s:
        assert second["articles"] == s.scalar("SELECT count(*) FROM article_fact") > 0


def test_bell_items_carry_the_topic_label_like_the_trending_cards(api):
    a, c, keys = api
    it = a.bell("IN", None, "flood", "7d", 10, summaries=False)["items"][0]
    assert isinstance(it["topic"], str) and it["topic"]                                   # a Domain > Topic path, or an honest status
    assert it["topic"] in ("Mixed topics", "Outside the taxonomy", "Unlabelled") or " \u203a " in it["topic"] or len(it["topic"]) > 3
    assert NA.NewsAPI._topic_label({"taxonomy": {"domain": {"name": "D"}, "topic": {"name": "T"}, "category": None, "subtopic": None}}) == "D \u203a T"
    assert NA.NewsAPI._topic_label({"taxonomy": {"domain": None}, "taxonomy_status": "mixed"}) == "Mixed topics"
    assert NA.NewsAPI._topic_label({"taxonomy_status": "weird"}) == "Unlabelled"


def test_bell_items_carry_the_location_label_like_the_trending_cards(api):
    a, c, keys = api
    it = a.bell("IN", None, "flood", "7d", 10, summaries=False)["items"][0]
    assert isinstance(it["location"], str) and it["location"]
    assert a._location_label({"location": {"country": "IN", "place": "Kolkata, West Bengal, India", "uncertain": True}}) == "India \u00b7 Kolkata, West Bengal, India (uncertain)"
    assert a._location_label({"location": {"country": "IN"}}) == "India"
    assert a._location_label({"location": {"country": None}}) == "Location unknown" and a._location_label({}) == "Location unknown"


def test_dataset_is_reloaded_in_the_background_when_new_data_is_published(api, st):
    a, *_ = api
    v1 = a._warm_once(None)
    assert v1 is not None and a._v2_cache is not None                       # loaded without any reader asking
    assert a._warm_once(v1) == v1                                           # nothing new: nothing to do
    st.set_kv("force_new_version", "1")                                     # (the version is the finish time of the newest successful run)
    st.con.execute("INSERT INTO run_log (run_id, mode, scope, status, started_at, finished_at) VALUES ('warm-test', 'incremental', 'all', 'success', now(), now() + interval '1 minute')")
    v2 = a._warm_once(v1)
    assert v2 != v1                                                         # new data seen and reloaded


# ---- several countries / several topics at once --------------------------------------------------------------------------------
def test_several_countries_and_topics_are_a_union_within_a_filter_and_an_intersection_between_filters(api, st):
    import dataclasses
    from lib import news_trending as TR
    a, c, keys = api
    import pandas as pd
    st.upsert("taxonomy_node", pd.DataFrame([{"code": k, "tier": "domain", "name": n, "parent": None, "in_scope": True, "sort_order": 0, "is_catch_all": False,
                                              "taxonomy_version": "t", "loaded_at": pd.Timestamp.now(tz="UTC")} for k, n in (("D01", "Conflict"), ("D02", "Politics"))]))
    one = a.trending("IN", "D01", "7d", 30)
    assert one["stories"]
    # the same story set when more (empty) countries / topics are added: union only widens
    many = a.trending("IN,US", "D01,D02", "7d", 30)
    assert [s["story_id"] for s in many["stories"]] == [s["story_id"] for s in one["stories"]]
    assert many["scope"]["label"] == "India, United States" and many["scope"]["country"] == ["IN", "US"] and len(many["scope"]["tax"]) == 2
    assert [x["iso2"] for x in many["scope"]["countries"]] == ["IN", "US"]
    assert one["scope"]["country"] == "IN" and one["scope"]["tax"]["code"] == "D01"            # a single choice keeps its old shape
    # repeats collapse; the order of the list does not matter
    assert a.trending("in, IN", "D01,D01", "7d", 30)["scope"]["country"] == "IN"
    assert [s["story_id"] for s in a.trending("US,IN", "D02,D01", "7d", 30)["stories"]] == [s["story_id"] for s in one["stories"]]
    # a country / topic without stories adds nothing, and alone gives an empty list, not an error
    assert a.trending("US,GB", "D01", "7d", 30)["stories"] == []

    # pure union: relabel the reference stories to US / D02 and ask for both countries and both domains
    with a.store() as s_:
        data = a._v2_data(s_).trend
    stories = data.stories.copy()
    ref = [i for i in stories.index if stories.at[i, "story_id"] != c["chain_id"]][:12]
    stories.loc[ref, "country"] = "US"
    stories.loc[ref, "domain"] = "D02"
    d2 = dataclasses.replace(data, stories=stories)
    kw = dict(window="7d", top_n=30, P=a_params())
    D01, D02 = {"tier": "domain", "code": "D01", "name": "x"}, {"tier": "domain", "code": "D02", "name": "y"}
    ids = lambda r: {x["story_id"] for x in r["stories"]}
    in_only, us_only = ids(TR.trending(d2, country="IN", **kw)), ids(TR.trending(d2, country="US", **kw))
    both = ids(TR.trending(d2, country=["IN", "US"], **kw))
    assert both == in_only | us_only
    d1_only, d2_only = ids(TR.trending(d2, tax=D01, **kw)), ids(TR.trending(d2, tax=D02, **kw))
    assert ids(TR.trending(d2, tax=[D01, D02], **kw)) == d1_only | d2_only
    assert ids(TR.trending(d2, country=["IN", "US"], tax=[D02], **kw)) == ids(TR.trending(d2, country=["US"], tax=D02, **kw))
    assert TR.trending(d2, country=["IN"], **kw)["country"] == "IN"
    assert TR.trending(d2, country=["IN", "US"], **kw)["country"] == ["IN", "US"]


def a_params():
    from lib import news_config as C
    return dict(C.PARAMS)


def test_too_many_countries_or_topics_are_refused(api, st):
    a, c, keys = api
    import pandas as pd
    st.upsert("taxonomy_node", pd.DataFrame([{"code": "D01", "tier": "domain", "name": "Conflict", "parent": None, "in_scope": True, "sort_order": 0,
                                              "is_catch_all": False, "taxonomy_version": "t", "loaded_at": pd.Timestamp.now(tz="UTC")}]))
    with pytest.raises(NA.ApiError):
        a.trending("IN,ZZ", None, "7d", 5)
    with pytest.raises(NA.ApiError):
        a.trending("IN", "D01,D99", "7d", 5)
    many = ",".join(["IN", "US", "GB", "FR", "DE", "JP", "CN", "RU", "BR", "AU", "CA", "NZ", "ZA", "EG", "SA", "TR"])
    with pytest.raises(NA.ApiError):
        a.trending(many, None, "7d", 5)


def test_every_time_in_the_api_is_indian_time():
    import datetime as dtm
    import pandas as pd
    assert NA.clean(pd.Timestamp("2026-11-16T00:16:00Z")) == "2026-11-16T05:46:00+05:30"
    assert NA.clean(dtm.datetime(2026, 11, 16, 0, 16, tzinfo=dtm.timezone.utc)) == "2026-11-16T05:46:00+05:30"
    assert NA.clean({"a": ["2026-11-16T00:16:00+00:00", "2026-11-16T00:16:00Z"]}) == {"a": ["2026-11-16T05:46:00+05:30"] * 2}
    assert NA.clean("2026-11-16T05:46:00+05:30") == "2026-11-16T05:46:00+05:30"      # already Indian time: unchanged
    assert NA.clean("Flood news at 2026-11-16T00:16:00Z in Delhi") == "Flood news at 2026-11-16T00:16:00Z in Delhi"   # text is never touched


def test_story_building_runs_by_the_hour_of_the_day_in_ist(monkeypatch):
    import datetime as dtm
    from lib import news_pipeline as PL

    class Ctx:
        scheduled_v2 = True
        touched = set()

        def __init__(self, utc):
            self.now = utc

    seen = []
    monkeypatch.setattr(PL, "assert_live_clustering_is_v2_only", lambda: None)
    monkeypatch.setattr(PL.I, "resolve_pending", lambda ctx: {})
    monkeypatch.setattr(PL, "build_chains", lambda ctx: seen.append(1) or {"touched": set()})
    # 09:45 UTC is 15:15 IST: with the schedule set to IST hours 15 only, it runs; at 10:45 UTC (16:15 IST) it does not
    monkeypatch.setenv("NEWS_V2_CLUSTER_IST_HOURS", "15")
    PL.process_new_articles(Ctx(dtm.datetime(2026, 11, 16, 9, 45, tzinfo=dtm.timezone.utc)))
    PL.process_new_articles(Ctx(dtm.datetime(2026, 11, 16, 10, 45, tzinfo=dtm.timezone.utc)))
    assert seen == [1]
    monkeypatch.delenv("NEWS_V2_CLUSTER_IST_HOURS")                       # default: every hour
    PL.process_new_articles(Ctx(dtm.datetime(2026, 11, 16, 10, 45, tzinfo=dtm.timezone.utc)))
    assert seen == [1, 1]
