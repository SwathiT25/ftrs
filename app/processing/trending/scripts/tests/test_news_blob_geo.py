"""Location scoring (GDELT FIPS codes, mention counts, demonyms) and blob control (feed/template clusters, maximum chain age, place agreement)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("pycountry")
from lib import news_chains as CH  # noqa: E402
from lib import news_config as C  # noqa: E402
from lib import news_geo as G  # noqa: E402
from lib import news_geoscore as GS  # noqa: E402
from lib import news_ingest as I  # noqa: E402
from test_news_chains import D, _frame, basis, unit  # noqa: E402


def test_fips_codes_are_converted_not_read_as_iso():
    # the bug: these are all valid ISO codes of OTHER countries
    assert [GS.to_iso(c) for c in ("CH", "NI", "AS", "IS", "GM", "RS", "KN", "SN")] == ["CN", "NG", "AU", "IL", "DE", "RU", "KP", "SG"]
    assert GS.to_iso("NG") == "NE" and GS.to_iso("UK") == "GB" and GS.to_iso("XX") is None and GS.to_iso("") is None
    assert [GS.to_fips(c) for c in ("CN", "DE", "AU", "IN", "US")] == ["CH", "GM", "AS", "IN", "US"]
    geo = G.GeoIndex()
    assert geo.iso_to_fips("CN") == "CH" and geo.iso_to_fips("ZZ") is None


def test_mentions_beat_a_stray_event_point_and_demonyms_count_little():
    doc = {"_gkg_codes": ["SP"] * 20 + ["AS", "CA", "CA"], "_gkg_names": ["Spain"] * 15 + ["Spanish"] * 5 + ["Australians", "Canadian", "Canadian"],
           "action_country_fips": "CA", "action_location": "Ottawa, Ontario, Canada", "action_lat": 45.4, "action_lon": -75.7,
           "title": "Canadian citizen confirmed dead after Spain high-speed rail crash"}
    r = GS.score_article(doc)
    assert r["primary"] == "ES" and r["share"] > 0.7
    assert r["place"] is None and r["lat"] is None                      # the event point is in Canada: not used for a Spain story
    doc2 = {"_gkg_codes": ["US"] * 19, "_gkg_names": ["United States"] * 19, "action_country_fips": "IR", "title": "How did Republicans lose a Senate seat in South Carolina?"}
    assert GS.score_article(doc2)["primary"] == "US"
    assert GS.score_article({"title": "Nothing here"})["primary"] is None


def test_event_point_alone_and_title_country_and_no_majority():
    a = GS.score_article({"action_country_fips": "CH", "action_location": "Beijing, Beijing, China", "action_lat": 39.9, "action_lon": 116.4, "title": "x"})
    assert a["primary"] == "CN" and a["place"] == "Beijing, Beijing, China" and a["lat"] == 39.9
    assert GS.title_countries("Floods hit Nigeria and China") == ["NG", "CN"] or set(GS.title_countries("Floods hit Nigeria and China")) == {"NG", "CN"}
    assert GS.title_countries("Jordan scores late as Georgia win") == []                      # first names / US states are not countries
    split = GS.score_article({"_gkg_codes": ["US", "CH", "IN", "UK", "GM"], "_gkg_names": ["United States", "China", "India", "United Kingdom", "Germany"], "title": ""})
    assert split["primary"] is None                                                           # five countries, none holds 40 %


def test_article_location_row_contract():
    geo = G.GeoIndex()
    loc = geo.article_location({"mention_countries_fips": ["CH", "CH"], "action_country_fips": "CH", "action_location": "Shanghai, Shanghai, China",
                                "action_lat": 31.2, "action_lon": 121.5, "title": "Gold rallies as China data lands"})
    assert loc["ev_country_iso"] == "CN" and loc["loc_status"] == "located" and loc["geo_source"] == "gdelt_v2"
    assert loc["mention_countries_iso"] == ["CN"] and loc["geo_scores"].startswith("CN:")
    un = geo.article_location({})
    assert un["ev_country_iso"] is None and un["loc_status"] == "unlocated" and un["geo_scores"] is None


def test_ingest_keeps_the_per_mention_lists():
    h = {"_source": {"gkg": {"locations_country_code": ["SP", "SP", "CA"], "locations_name": ["Spain", "Spain", "Canada"]}}}
    assert I._geo_extra(h) == {"_gkg_codes": ["SP", "SP", "CA"], "_gkg_names": ["Spain", "Spain", "Canada"]}
    assert I._geo_extra({}) == {"_gkg_codes": [], "_gkg_names": []}


# ---------------------------------------------------------------------------------------------------------------------------------
def test_template_clusters_are_recognised_and_real_events_are_not():
    P = C.PARAMS
    assert CH.is_template(17, 2, P)          # 17 earnings-call transcripts from 2 sites
    assert CH.is_template(10, 1, P)          # one feed of CVE records
    assert CH.is_template(13, 3, P)          # horoscope pages from 3 sites
    assert not CH.is_template(35, 10, P)     # an event followed by 10 outlets (some post several items)
    assert not CH.is_template(21, 16, P) and not CH.is_template(158, 107, P)
    assert not CH.is_template(4, 1, P)       # too small to judge


def test_chain_cannot_absorb_clusters_older_than_the_maximum_age():
    P = C.PARAMS
    base = unit(basis(0) + 0.2 * basis(5))
    pool = _frame(["p1"], None, "D01", first="2026-10-19T00:00:00Z")
    pool["chain_id"] = ["c1"]
    Up = Ua = base[None]
    pool["chain_start"] = pd.Timestamp("2026-10-19T00:00:00Z")
    new_ok = _frame(["n1"], None, "D01", first="2026-10-24T00:00:00Z")         # 5 days after the chain began
    a, _ = CH.link_window(new_ok, base[None], pool, Up, Ua, P)
    assert a.loc[0, "chain_id"] == "c1"
    new_old = _frame(["n2"], None, "D01", first="2026-10-30T00:00:00Z")        # 11 days after: a new chain starts instead
    a2, _ = CH.link_window(new_old, base[None], pool, Up, Ua, P)
    assert a2.loc[0, "chain_id"] is None
    pool2 = pool.drop(columns=["chain_start"])                                 # unknown start: no limit (older stores)
    a3, _ = CH.link_window(new_old, base[None], pool2, Up, Ua, P)
    assert a3.loc[0, "chain_id"] == "c1"


def test_place_text_is_tidied_and_needs_agreement():
    assert CH.tidy_place("Kerala, Kerala, India") == "Kerala, India" and CH.tidy_place("Delhi, Delhi, Delhi, India") == "Delhi, India"
    assert CH.tidy_place(None) is None and CH.tidy_place("  ") is None
    assert CH.chain_name("Rain hits the coast", "Kerala, Kerala, India") == "Rain hits the coast (Kerala, India)"
    from lib import news_v2 as V2
    P = C.PARAMS
    one = pd.Series(["Beijing, China", "Shanghai, China", "Lhasa, China", "Xi'an, China", "Wuhan, China"], name="c")
    assert V2._place_mode(one, 5, P) is None                                     # five different places: none is claimed
    agree = pd.Series(["Beijing, China"] * 3 + ["Shanghai, China"], name="c")
    assert V2._place_mode(agree, 4, P) == "Beijing, China"


def test_builder_drops_feed_clusters_but_keeps_the_real_event(tmp_path, monkeypatch):
    from lib import news_store as S
    from lib import news_v2 as V2
    from test_news_v2 import FakeOSC, FakePG, add, T0
    monkeypatch.setattr(V2, "VEC_DIR", tmp_path / "vec")
    st = S.Store(tmp_path / "blob.db")
    try:
        osc, rows = FakeOSC(), []
        for i in range(9):                                   # a feed: 9 look-alike items from ONE publisher
            rows.append((i + 1, 2, i + 1, 300, "feed.com", "D01", "IN"))
        for i in range(9):                                   # a real event: 9 articles from 9 publishers
            rows.append((100 + i, 3, 100 + i, 400, f"p{i}.com", "D01", "IN"))
        rows.append((9000, 40, 9000, 777, "z.com", "D01", "IN"))
        add(st, osc, rows)
        V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=48))
        n = st.df("SELECT n_articles, n_publishers FROM window_cluster")
        assert list(n["n_publishers"]) == [9]                # only the event exists as a cluster
        feed = st.df("SELECT count(*) c FROM window_cluster_member m JOIN article_fact f USING (source_table, article_id) WHERE f.source_domain = 'feed.com'").iloc[0, 0]
        assert feed == 0                                     # the feed's articles belong to no story
    finally:
        st.close()
