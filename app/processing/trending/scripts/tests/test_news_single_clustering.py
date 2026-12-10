"""ONE clustering (window clusters -> chains): the event machinery that used to run on the first-release event clusters must keep producing
every metric on chains - event metrics (incl. exact-duplicate counts / syndication share), AOI events, the emerging-event test + alert, the
new-development test, location confidence - and the views must hand the old SQL the shapes it expects."""
import sys
from pathlib import Path
import types

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("pycountry")                       # the geography index needs it (installed in the engine image)
from lib import news_aoi as A  # noqa: E402
from lib import news_config as C  # noqa: E402
from lib import news_events as EV  # noqa: E402
from lib import news_geo as G  # noqa: E402
from lib import news_metrics as M  # noqa: E402
from lib import news_store as S  # noqa: E402
from lib import news_v2 as V2  # noqa: E402
from test_news_v2 import FakeOSC, FakePG, add, T0  # noqa: E402


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setattr(V2, "VEC_DIR", tmp_path / "vec")
    s = S.Store(tmp_path / "single.db")
    yield s
    s.close()


H = pd.Timedelta(hours=1)
T = T0 + 64 * H                                        # evaluation time of the tests


def build(st):
    """24 small reference stories in the first 10 hours, then one story (CAND, base 500) with 5 old articles at ~37 h and 4 new ones at ~62 h."""
    osc = FakeOSC()
    rows, i = [], 1
    for s_ in range(24):                               # reference population: 3 articles / 2 publishers each, all in IN
        for k in range(3):
            rows.append((i, 1 + s_ // 4, i, 100 + s_, f"r{k % 2}.com", "D01", "IN")); i += 1
    cand_ids = []
    for k in range(5):                                 # old coverage of the candidate (before T-24h)
        rows.append((i, 36, i, 500, f"p{k}.com", "D01", "IN")); cand_ids.append(i); i += 1
    for k in range(4):                                 # new coverage inside the last 24 h
        rows.append((i, 62, i, 500, f"p{k + 1}.com", "D01", "IN")); cand_ids.append(i); i += 1
    rows.append((i + 5000, 90, i + 5000, 777, "z.com", "D01", "IN"))     # data moves on: every window of the story is closed
    add(st, osc, rows)
    # three exact duplicates (syndicated copies) of the first candidate article
    first = cand_ids[0]
    st.upsert("article_fact", pd.DataFrame([{"source_table": "scraped_articles", "article_id": 90000 + n, "os_id": f"dup-{n}", "published_at": T0 + 37 * H, "day": (T0 + 37 * H).date(),
                                              "source_domain": f"copy{n}.com", "title": "copy", "url": "https://x/copy", "is_duplicate": True,
                                              "dup_of": f"scraped_articles-{first}", "has_label": True} for n in range(3)]), replace_all=False)
    V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + 96 * H)
    return osc, cand_ids


def cand_chain(st):
    return st.df("SELECT * FROM chain WHERE n_articles = 9 AND is_event").iloc[0]


def test_views_give_the_old_sql_its_shapes(st):
    build(st)
    ce = st.df("SELECT * FROM chain_event")
    cols = {"event_id", "first_seen", "last_seen", "n_articles", "n_publishers", "n_copies", "is_event", "loc_country_iso", "loc_adm1_code", "loc_confidence",
            "loc_share", "n_located", "rep_title", "rep_url", "centroid_sum", "domain_id", "topic_id", "category_id", "ref_sim", "ref_votes"}
    assert cols <= set(ce.columns)
    c = cand_chain(st)
    row = ce[ce["event_id"] == c["chain_id"]].iloc[0]
    assert row["loc_confidence"] == "high" and row["loc_country_iso"] == "IN" and row["n_copies"] == 3 and bool(row["is_event"])
    ac = st.df("SELECT * FROM article_chain WHERE cluster_id = ?", [c["chain_id"]])
    assert len(ac) == 9 and ac["cluster_sim"].notna().all() and {"title", "published_at", "source_domain", "is_duplicate"} <= set(ac.columns)
    assert not ac["is_duplicate"].any()                                                   # copies are counted, never members
    # reference stories are events too (>= 3 articles from 2 publishers) and keep their members
    assert int(ce["is_event"].sum()) >= 25


def test_event_metrics_on_chains_incl_syndication_share(st):
    build(st)
    c = cand_chain(st)
    n = EV.compute_event_metrics(st, C.PARAMS, T0 + 64 * H, None)
    assert n >= 25
    m = st.df("SELECT * FROM event_metrics WHERE event_id = ?", [c["chain_id"]]).iloc[0]
    assert m["n_articles"] == 9 and m["n_publishers"] == 5 and m["n_copies"] == 3
    assert m["syndication_share"] == pytest.approx(3 / 12)                                  # exact duplicates are NOT lost in the switch
    assert pd.notna(m["publisher_pie"]) and pd.notna(m["cross_source_ratio"]) and m["duration_hours"] > 20
    for col in ("growth_24h", "accel_6h", "half_life_days"):                                # present as columns; NULL only with a stated reason
        assert col in m.index
    assert m["support_note"] is None or isinstance(m["support_note"], str)


def test_aoi_events_and_frame_carry_the_chain_id(st):
    build(st)
    c = cand_chain(st)
    geo = G.GeoIndex()
    aoi = A.pilot_aois(geo, ["IN"], include_admin1=False, include_mentioned=False)[0][0]
    ev = A.aoi_events(st, aoi, C.PARAMS)
    r = ev[ev["event_id"] == c["chain_id"]].iloc[0]
    assert r["aoi_share"] == 1.0 and r["loc_confidence"] == "high"
    fr = A.aoi_frame(st, aoi)
    assert fr["cluster_id"].notna().sum() >= 9 * 2 and (fr[fr["cluster_id"] == c["chain_id"]].shape[0] == 9)
    day = M.compute_aoi_day(st, aoi, C.PARAMS, ev)
    assert day["n_events_started"].notna().all() and day["n_events_active"].max() >= 1       # event counts per day still produced


def test_emerging_event_test_and_alert_on_chains(st):
    build(st)
    c = cand_chain(st)
    geo = G.GeoIndex()
    aoi = A.pilot_aois(geo, ["IN"], include_admin1=False, include_mentioned=False)[0][0]
    P = {**C.PARAMS, "emerging_min_ref": 20}
    res = EV.emerging_tests(st, aoi, P, [T.to_pydatetime()], "run1")
    assert res["candidates"] >= 1 and res["alerts"] == 1
    t = st.df("SELECT * FROM event_aoi_test WHERE kind = 'emerging' AND event_id = ?", [c["chain_id"]]).iloc[0]
    assert bool(t["alert_flag"]) and t["q"] < 0.05 and t["n_publishers_at_age"] >= 3 and t["n_ref"] >= 20       # emerging_q produced
    a = st.df("SELECT * FROM alert WHERE kind = 'emerging_event'")
    assert len(a) == 1 and a.iloc[0]["entity_id"] == c["chain_id"]


def test_new_development_test_runs_on_chains(st):
    osc, _ = build(st)
    c = cand_chain(st)
    geo = G.GeoIndex()
    aoi = A.pilot_aois(geo, ["IN"], include_admin1=False, include_mentioned=False)[0][0]
    ctx = types.SimpleNamespace(P=C.PARAMS, store=st, osc=osc, run_id="run1")
    res = EV.detect_developments(ctx, [aoi], [T.to_pydatetime()])
    assert res["tested"] >= 1
    d = st.df("SELECT * FROM event_development WHERE event_id = ?", [c["chain_id"]])
    assert len(d) == 1 and d.iloc[0]["n_new"] == 4 and d.iloc[0]["n_new_publishers"] >= 2 and pd.notna(d.iloc[0]["shift_q"])    # development_q produced


def test_every_registered_metric_still_has_a_producer(st):
    """The acceptance gate for 'one clustering must not miss any metric': each metric of the registry is either computed from labels
    (independent of clustering) or from a column the chain-based event machinery fills. A NEW metric must be added here on purpose."""
    node_level = {"V", "exposure", "share_V", "growth", "accel_smooth", "surprise", "surprise_q", "burst_state", "burst_intensity"}
    event_level = {"publisher_pie": ("event_metrics", "publisher_pie"), "n_articles": ("event_metrics", "n_articles"),
                   "n_publishers": ("event_metrics", "n_publishers"), "syndication_share": ("event_metrics", "syndication_share"),
                   "growth_24h": ("event_metrics", "growth_24h"), "accel_6h": ("event_metrics", "accel_6h"),
                   "half_life_days": ("event_metrics", "half_life_days"), "emerging_q": ("event_aoi_test", "q"),
                   "development_q": ("event_development", "shift_q"), "loc_confidence": ("chain_event", "loc_confidence")}
    keys = {m["metric_key"] for m in M.METRIC_META}
    assert keys == node_level | set(event_level), keys ^ (node_level | set(event_level))
    for key, (table, col) in event_level.items():
        assert col in st.columns(table) or table == "chain_event", (key, table, col)
    assert "loc_confidence" in {r[0] for r in st.con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = 'chain_event'", [st.schema]).fetchall()}
    # node-level metrics are computed from labelled articles and never read clusters
    import inspect
    src = inspect.getsource(M.compute_aoi_panel)
    assert "event_cluster" not in src and "chain_event" not in src and "cluster_id" not in src
