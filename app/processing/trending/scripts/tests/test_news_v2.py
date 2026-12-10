"""v2 build on a throwaway PostgreSQL: windows -> clusters -> chains -> episodes, resumability, and the write-only-own-tables rule."""
import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import news_config as C  # noqa: E402
from lib import news_store as S  # noqa: E402
from lib import news_v2 as V2  # noqa: E402
from lib import news_v2_rank as V2R  # noqa: E402

UTC = dt.timezone.utc
D = C.EMBEDDING_DIM
T0 = pd.Timestamp("2026-10-20T00:00:00Z")


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def vec(seed, base_seed, noise=0.15):
    b = unit(np.random.default_rng(base_seed).normal(size=D))
    n = np.random.default_rng(seed).normal(size=D) / np.sqrt(D)
    return unit(b + noise * n)


class FakeOSC:
    def __init__(self):
        self.v = {}
        self.calls = 0

    def fetch_by_ids(self, ids, include_embedding=True, batch=200):
        self.calls += 1
        return {i: {"_id": i, "_source": {"embedding": self.v[i].tolist()}} for i in ids if i in self.v}


class FakePG:
    """GKG tone for the articles listed in `tone`, no GDELT events."""

    def __init__(self, tone=None):
        self.tone, self.sqls = tone or {}, []

    def query(self, sql, params=None):
        self.sqls.append(sql)
        if "gdelt_gkg" in sql:
            t, ids = params
            return [{"article_id": i, "v1_5tone": f"{self.tone[i]},3.0,5.0,8.0,20,0,400"} for i in ids if i in self.tone]
        return []

    def close(self):
        pass


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setattr(V2, "VEC_DIR", tmp_path / "vec")
    s = S.Store(tmp_path / "v2.db")
    yield s
    s.close()


def add(st, osc, rows):
    """rows: (article_id, window_offset_hours, vec_seed, base_seed, publisher, domain, country)."""
    facts, geos = [], []
    for aid, off, seed, base, pub, dom, ctry in rows:
        osid = f"scraped_articles-{aid}"
        osc.v[osid] = vec(seed, base)
        when = T0 + pd.Timedelta(hours=off, minutes=aid % 50)
        facts.append({"source_table": "scraped_articles", "article_id": aid, "os_id": osid, "published_at": when, "day": when.date(),
                      "source_domain": pub, "title": f"Story {base} update {aid}", "url": f"https://{pub}/{aid}", "is_duplicate": False,
                      "domain_id": dom, "topic_id": dom + ".T1", "category_id": None, "subtopic_id": None, "has_label": True})
        geos.append({"source_table": "scraped_articles", "article_id": aid, "ev_country_iso": ctry, "loc_status": "located", "ev_place": "Delhi"})
    st.upsert("article_fact", pd.DataFrame(facts))
    st.upsert("article_geo", pd.DataFrame(geos))


def scenario(st, osc, marker=True):
    rows, i = [], 1
    # story A (base 1) in three consecutive windows, rising then falling; 3-4 publishers; domain D01
    for off, n in ((1, 5), (13, 8), (25, 4)):
        for k in range(n):
            rows.append((i, off, i, 1, f"p{k % 4}.com", "D01", "IN")); i += 1
    # story B (base 2) in the first two windows, another domain
    for off, n in ((2, 4), (14, 3)):
        for k in range(n):
            rows.append((i, off, i, 2, f"q{k % 2}.com", "D02", "PK")); i += 1
    # a stray article
    rows.append((i, 3, i, 99, "z.com", "D01", "IN"))
    if marker:      # ingested data has moved well past the windows under test (43 h) -> they are closed; it is outside the built range
        rows.append((i + 1000, 43, i + 1000, 98, "m.com", "D01", "IN"))
    add(st, osc, rows)
    return i


def test_build_chains_episodes_and_metrics(st):
    osc = FakeOSC()
    scenario(st, osc)
    pg = FakePG(tone={1: -4.0, 2: -6.0, 3: -5.0, 4: -5.0, 5: -5.0})
    b = V2.Builder(st, pg, osc, ref=None, log=lambda *_: None)
    res = b.run(T0, T0 + pd.Timedelta(hours=36))
    assert res["windows"] == 3 and res["articles"] == 5 + 8 + 4 + 4 + 3 + 1
    wc = st.df("SELECT * FROM window_cluster ORDER BY window_start, n_articles DESC")
    a = wc[wc["rep_title"].str.contains("Story 1 ")]
    assert len(a) == 3 and a["chain_id"].nunique() == 1                       # story A: one chain across three windows
    b_ = wc[wc["rep_title"].str.contains("Story 2 ")]
    assert b_["chain_id"].nunique() == 1 and b_["chain_id"].iloc[0] != a["chain_id"].iloc[0]
    assert a.iloc[1]["parent_cluster_id"] == a.iloc[0]["cluster_id"]          # links point backwards in time
    assert not (wc["n_articles"] < 2).any() and wc["rep_title"].notna().all()
    # members: each stored article is in exactly one cluster; counts agree
    assert st.scalar("SELECT count(*) FROM window_cluster_member") == int(wc["n_articles"].sum())
    ch = st.df("SELECT * FROM chain").set_index("chain_id")
    ca = ch.loc[a["chain_id"].iloc[0]]
    assert ca["n_articles"] == 17 and ca["n_publishers"] == 4 and ca["domain_id"] == "D01" and ca["country_iso"] == "IN"
    assert ca["name"].startswith("Story 1 update") and "(Delhi)" in ca["name"]
    cwm = st.df("SELECT * FROM chain_window_metrics WHERE chain_id = ? ORDER BY window_start", [ca.name])
    assert list(cwm["n_articles"]) == [5, 8, 4]
    assert cwm["n_new_publishers"].sum() == 4 and cwm.iloc[0]["n_new_publishers"] == 4      # a publisher is "new" once per chain
    assert cwm.iloc[0]["tone_n"] == 5 and abs(cwm.iloc[0]["tone_mean"] - (-4.0 - 6.0 - 5.0 - 5.0 - 5.0) / 5) < 1e-6
    ep = st.df("SELECT * FROM episode WHERE chain_id = ?", [ca.name])
    assert len(ep) == 1 and ep.iloc[0]["peak_articles"] == 8 and ep.iloc[0]["n_articles"] == 17
    assert ca["phase"] in ("fading", "ended")
    # the stray article never reaches a chain
    assert (ch[ch["is_event"]]["n_articles"] >= 3).all() and (ch[~ch["is_event"]]["n_articles"] < 3).all() and (ch["n_articles"] >= 2).all()
    # status
    assert set(st.df("SELECT status FROM v2_window_done")["status"]) == {"done"}


def test_second_run_does_nothing_and_never_refetches(st):
    osc = FakeOSC()
    scenario(st, osc)
    b = V2.Builder(st, FakePG(), osc, log=lambda *_: None)
    b.run(T0, T0 + pd.Timedelta(hours=36))
    calls, n_chain = osc.calls, st.scalar("SELECT count(*) FROM chain")
    b2 = V2.Builder(st, FakePG(), osc, log=lambda *_: None)
    r = b2.run(T0, T0 + pd.Timedelta(hours=36))
    assert r["windows"] == 0 and osc.calls == calls and st.scalar("SELECT count(*) FROM chain") == n_chain


def test_unchanged_open_windows_are_not_rebuilt_and_a_new_article_costs_one_fetch(st):
    osc = FakeOSC()
    scenario(st, osc, marker=False)               # newest article is at 25 h: windows 2 and 3 are not yet past their grace -> "open"
    V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert st.df("SELECT status FROM v2_window_done ORDER BY window_start")["status"].tolist() == ["done", "open", "open"]
    before = st.df("SELECT cluster_id, chain_id, n_articles FROM window_cluster ORDER BY cluster_id")
    calls = osc.calls
    r = V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert r["windows"] == 0 and osc.calls == calls                          # nothing changed: nothing rebuilt, nothing fetched
    pd.testing.assert_frame_equal(before, st.df("SELECT cluster_id, chain_id, n_articles FROM window_cluster ORDER BY cluster_id"))
    add(st, osc, [(777, 25, 777, 1, "p8.com", "D01", "IN")])                 # one new article in the open third window
    r = V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert r["windows"] == 1 and osc.calls == calls + 1                      # only that window was rebuilt, and only the new vector was fetched


def test_late_article_changes_only_the_rebuilt_windows(st, monkeypatch):
    osc = FakeOSC()
    scenario(st, osc, marker=False)
    V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    add(st, osc, [(500, 25, 500, 1, "p9.com", "D01", "IN")])               # a new story-A article in the open third window
    V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    ca = st.df("SELECT n_articles, n_publishers FROM chain WHERE n_articles > 10").iloc[0]
    assert ca["n_articles"] == 18 and ca["n_publishers"] == 5


def test_v2_writes_only_its_own_tables_and_leaves_the_sources_alone(st):
    osc = FakeOSC()
    scenario(st, osc)
    snap = {t: st.scalar(f"SELECT count(*) FROM {t}") for t in ("article_fact", "article_geo", "checkpoint", "state", "run_log")}
    V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert snap == {t: st.scalar(f"SELECT count(*) FROM {t}") for t in snap}
    for t in ("article_fact", "article_geo", "checkpoint", "state"):
        with pytest.raises(PermissionError):
            V2._put(st, t, pd.DataFrame())
        with pytest.raises(PermissionError):
            V2._del(st, t, "1 = 1")
    # the source queries the builder sent are SELECTs only
    add(st, osc, [(900, 3, 900, 1, "n.com", "D01", "IN")])                   # an article whose tone has not been fetched yet
    pg = FakePG(tone={900: -2.0})
    d = st.df("SELECT source_table, article_id, gdelt_event_id FROM article_fact WHERE article_id = 900")
    assert V2.ensure_tone(st, pg, d) == 1
    assert pg.sqls and all(s.lstrip().upper().startswith("SELECT") for s in pg.sqls)
    assert st.scalar("SELECT tone FROM article_tone WHERE article_id = 900") == -2.0
    assert V2.ensure_tone(st, pg, d) == 0                                      # never asked for twice


def test_tone_is_fetched_once_and_parsed():
    assert V2.parse_gkg_tone("-1.5,2.0,3.5,5.5,22,0,300") == (-1.5, 2.0, 3.5)
    assert V2.parse_gkg_tone("") is None and V2.parse_gkg_tone(None) is None and V2.parse_gkg_tone("x,y,z") is None


def test_ranking_over_chains_has_the_v2_components_and_the_same_shape(st):
    osc = FakeOSC()
    scenario(st, osc)
    assert not V2R.ready(st)                                              # nothing built yet -> callers fall back
    V2.Builder(st, FakePG(tone={1: -4.0, 2: -6.0, 3: -5.0, 4: -5.0, 5: -5.0}), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert V2R.ready(st)
    data = V2R.load(st)
    res = V2R.trending(st, data, country="IN", window="7d", names={})
    assert res["engine"] == "v2" and not res["needs_selection"]
    assert len(res["stories"]) == 1                                       # story B is located in PK, the stray article is not a story
    s = res["stories"][0]
    assert s["title"].startswith("Story 1 update") and s["n_articles"] == 17 and s["n_publishers"] == 4
    assert set(s["components"]) == {"volume", "breadth", "growth", "recency", "evidence", "velocity", "phase", "impact"}
    assert s["chain"]["n_windows"] == 3 and s["chain"]["phase"] in ("emerging", "rising", "peaking", "fading")   # the last window is still filling at as_of and is left out
    assert s["event_ids"] and all(e.startswith("wc_") for e in s["event_ids"])
    assert any(r.startswith("Storyline of 3 half-day windows") for r in s["reasons"])
    assert any(r.startswith("Spreading:") for r in s["reasons"])
    assert s["spread"]["new_publishers"] >= 0 and "in_window" in s and "location" in s and "taxonomy" in s
    pk = V2R.trending(st, data, country="PK", window="7d", names={})["stories"]
    assert len(pk) == 1 and pk[0]["title"].startswith("Story 2 update")
    by_tax = V2R.trending(st, data, tax={"tier": "domain", "code": "D02", "name": "x", "path": []}, window="7d", names={})["stories"]
    assert [x["title"][:7] for x in by_tax] == ["Story 2"]
    assert V2R.trending(st, data, window="3d", names={})["needs_selection"]


def test_v1_ranking_is_unchanged_without_the_v2_hooks(st):
    """news_trending.trending without `weights`/`extra` must not gain components or fields."""
    import inspect
    from lib import news_trending as TR
    sig = inspect.signature(TR.trending)
    assert sig.parameters["weights"].default is None and sig.parameters["extra"].default is None


def test_chain_without_a_known_place_is_built_and_reassemble_rebuilds_from_stored_clusters(st):
    osc = FakeOSC()
    rows, i = [], 1
    for off, n in ((1, 4), (13, 5)):
        for k in range(n):
            rows.append((i, off, i, 7, f"p{k % 3}.com", "D01", "IN")); i += 1
    add(st, osc, rows)
    st.upsert("article_geo", pd.DataFrame([{"source_table": "scraped_articles", "article_id": a, "ev_country_iso": None, "loc_status": "unlocated",
                                            "ev_place": None} for a in range(1, i)]))       # nothing is located: place / country are missing
    b = V2.Builder(st, FakePG(), osc, log=lambda *_: None)
    b.run(T0, T0 + pd.Timedelta(hours=36))
    ch = st.df("SELECT name, place, country_iso FROM chain")
    assert len(ch) == 1 and ch.iloc[0]["place"] is None and ch.iloc[0]["country_iso"] is None and ch.iloc[0]["name"].startswith("Story 7 update")
    n_ep = st.scalar("SELECT count(*) FROM episode")
    st.delete_where("chain", "1 = 1"); st.delete_where("episode", "1 = 1"); st.delete_where("chain_window_metrics", "1 = 1")
    res = V2.Builder(st, FakePG(), osc, log=lambda *_: None).reassemble()
    assert res["chains"] == 1 and st.scalar("SELECT count(*) FROM episode") == n_ep and st.scalar("SELECT count(*) FROM chain_window_metrics") == 2


def test_a_window_the_data_never_reached_stays_open_even_if_the_clock_moved_on(st):
    """engine down for days: wall-clock says the window is old, but no article after it was ingested -> it must NOT be closed."""
    osc = FakeOSC()
    scenario(st, osc, marker=False)
    V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert st.df("SELECT status FROM v2_window_done ORDER BY window_start")["status"].tolist() == ["done", "open", "open"]
    add(st, osc, [(950, 43, 950, 98, "m.com", "D01", "IN")])                 # the data finally moves past them
    r = V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert r["windows"] == 0                                                  # unchanged windows are closed, not rebuilt
    assert set(st.df("SELECT status FROM v2_window_done")["status"]) == {"done"}


def test_a_closed_window_ignores_a_tiny_drift_but_not_a_real_change(st):
    osc = FakeOSC()
    scenario(st, osc)                                    # marker: all three windows are closed
    V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert set(st.df("SELECT status FROM v2_window_done")["status"]) == {"done"}
    add(st, osc, [(880, 1, 880, 1, "p9.com", "D01", "IN")])                    # ONE late article in the first closed window: ignored
    r = V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert r["windows"] == 0
    add(st, osc, [(890 + k, 1, 890 + k, 1, f"q{k}.com", "D01", "IN") for k in range(8)])      # now the drift is real (> max(5, 0.5 %))
    r = V2.Builder(st, FakePG(), osc, log=lambda *_: None).run(T0, T0 + pd.Timedelta(hours=36))
    assert r["windows"] >= 3                                                    # that window and every later one
