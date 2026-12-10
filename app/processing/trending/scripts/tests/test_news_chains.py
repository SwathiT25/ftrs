"""v2 pure core: window clustering, linking, episodes, names (no database)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import news_chains as CH  # noqa: E402
from lib import news_config as C  # noqa: E402

D = 1024


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def basis(i):
    e = np.zeros(D, dtype=np.float32)
    e[i] = 1.0
    return e


def around(center, n, noise, seed):
    r = np.random.default_rng(seed)
    return np.stack([unit(center + noise * r.standard_normal(D).astype(np.float32) / np.sqrt(D)) for _ in range(n)])


def test_window_helpers():
    assert CH.window_start("2026-10-20T13:45:00Z", 12) == pd.Timestamp("2026-10-20T12:00:00Z")
    assert CH.window_start("2026-10-20T11:59:59Z", 12) == pd.Timestamp("2026-10-20T00:00:00Z")
    w = CH.windows_between("2026-10-20T05:00:00Z", "2026-10-21T00:00:01Z", 12)
    assert [str(x) for x in w] == ["2026-10-20 00:00:00+00:00", "2026-10-20 12:00:00+00:00", "2026-10-21 00:00:00+00:00"]


def test_separate_events_separate_clusters_and_noise_alone():
    U = np.concatenate([around(basis(0), 6, 0.2, 1), around(basis(1), 5, 0.2, 2), around(basis(2), 4, 0.2, 3), unit(basis(3))[None]])
    lab = CH.seed_cluster(U)
    assert len(set(lab[:6])) == 1 and len(set(lab[6:11])) == 1 and len(set(lab[11:15])) == 1
    assert len({lab[0], lab[6], lab[11], lab[15]}) == 4          # four different clusters, the stray article is alone


def test_chain_of_similar_articles_does_not_collapse():
    """single-linkage would merge a drifting chain (adjacent cos .85, ends ~.3); the seed rule must not."""
    th = np.arccos(0.85)
    U = np.stack([np.cos(k * th) * basis(0) + np.sin(k * th) * basis(1) for k in range(5)])
    lab = CH.seed_cluster(U)
    assert lab[0] != lab[4]
    # no cluster has two members further apart than the seed rule allows
    for c in set(lab):
        idx = np.flatnonzero(lab == c)
        assert (U[idx] @ U[idx].T).min() > 0.4


def test_cap_splits_large_clusters():
    P = {**C.PARAMS, "v2_cluster_cap": 20}
    U = np.concatenate([around(basis(0) + 0.9 * basis(1), 30, 0.3, 1), around(basis(0) - 0.9 * basis(1), 30, 0.3, 2)])
    lab = CH.seed_cluster(U, {**P, "v2_window_cos": 0.5, "v2_cohesion_floor": 0.3})
    assert np.bincount(lab).max() <= 20


def test_deterministic():
    U = np.concatenate([around(basis(0), 8, 0.3, 4), around(basis(1), 8, 0.3, 5)])
    assert (CH.seed_cluster(U) == CH.seed_cluster(U.copy())).all()


def _frame(ids, vecs, domain, topic="T1", country="IN", first="2026-10-20T00:00:00Z", titles=None):
    n = len(ids)
    t = pd.Timestamp(first)
    return pd.DataFrame({"cluster_id": ids, "first_seen": [t] * n, "last_seen": [t] * n, "domain_id": [domain] * n,
                         "topic_id": [topic] * n, "category_id": [None] * n, "country_iso": [country] * n,
                         "tokens": [CH.title_tokens(x) for x in (titles or ["army border attack"] * n)]})


def test_link_picks_best_parent_and_respects_domain_and_drift():
    P = C.PARAMS
    base = unit(basis(0) + 0.2 * basis(5))
    child_v = unit(base + 0.15 * basis(1))
    pool = _frame(["p1", "p2", "p3"], None, "D01", first="2026-10-19T00:00:00Z")
    pool["chain_id"] = ["c1", "c2", "c3"]
    pool.loc[1, "domain_id"] = "D02"                                   # same vector but another agreed domain
    Up = np.stack([base, child_v, unit(basis(7))])
    Ua = np.stack([base, child_v, unit(basis(7))])
    new = _frame(["n1"], None, "D01", first="2026-10-20T00:00:00Z")
    a, links = CH.link_window(new, child_v[None], pool, Up, Ua, P)
    assert a.loc[0, "chain_id"] == "c1"                                  # p2 has another domain, p3 is unrelated
    assert links.iloc[0]["kind"] == "primary" and "cos=" in links.iloc[0]["components"]
    # drift guard: the chain's FIRST cluster is far away -> no link although the latest cluster is close
    Ua2 = np.stack([unit(basis(9)), child_v, unit(basis(7))])
    a2, _ = CH.link_window(new, child_v[None], pool, Up, Ua2, P)
    assert a2.loc[0, "chain_id"] is None
    # unknown domain needs a higher cosine
    pool2 = pool.copy(); pool2.loc[0, "domain_id"] = None
    far = unit(base + 0.75 * basis(1))
    cosv = float(far @ base)
    assert P["v2_link_cos"] <= cosv < P["v2_link_cos"] + P["v2_link_unassigned_extra"]
    a3, _ = CH.link_window(new, far[None], pool2.iloc[[0]].reset_index(drop=True), Up[[0]], Ua[[0]], P)
    assert a3.loc[0, "chain_id"] is None


def test_link_no_pool():
    a, l = CH.link_window(_frame(["n"], None, "D01"), unit(basis(0))[None], pd.DataFrame(), np.zeros((0, D)), np.zeros((0, D)))
    assert a.loc[0, "chain_id"] is None and len(l) == 0


def test_split_episodes_gap_and_reescalation():
    assert CH.split_episodes([0, 0]) == []
    assert CH.split_episodes([3, 5, 2]) == [(0, 2)]
    assert CH.split_episodes([3, 5, 0, 0, 4, 2]) == [(0, 1), (4, 5)]          # 2 empty windows end an episode
    assert CH.split_episodes([3, 5, 0, 4]) == [(0, 3)]                          # one empty window does not
    # fell to <= 25 % of its peak then rose to >= half of that peak: a new episode
    assert CH.split_episodes([20, 10, 4, 1, 12]) == [(0, 3), (4, 4)]


def test_phase_and_decay():
    assert CH.phase_of([2, 4], 1, 1) == "emerging"
    assert CH.phase_of([2, 4, 8, 15], 3, 3) == "rising"
    assert CH.phase_of([2, 9, 15, 14], 3, 3) == "peaking"
    assert CH.phase_of([2, 9, 15, 6], 3, 3) == "fading"
    assert CH.phase_of([2, 9, 15, 6], 3, 5) == "ended"
    d = CH.decay_stats([5, 20, 40, 30, 22, 16, 12, 9, 7])
    assert d["decay_ok"] and d["half_life_days"] > 0 and 50 < d["saturation_pct"] < 100
    assert not CH.decay_stats([5, 20, 30])["decay_ok"]


def test_names():
    assert CH.clean_title("Army chief visits border - The Hindu") == "Army chief visits border"
    assert CH.chain_name("Army chief visits border - Reuters", "Poonch") == "Army chief visits border (Poonch)"
    assert CH.chain_name("Poonch attack kills two", "Poonch") == "Poonch attack kills two"
    kw = CH.keywords_for({"a": ["Floods hit Assam villages", "Assam floods displace thousands"], "b": ["Stocks rally on rate cut"]})
    assert "assam" in kw["a"] and "stocks" in kw["b"] and "assam" not in kw["b"]
    assert "(Poonch)" not in CH.episode_name("x", "rising", "2026-10-20", "2026-10-21")
    assert CH.episode_name("Story", "rising", "2026-10-20T00:00Z", "2026-10-21T11:00Z") == "Story - rising, 20 Oct-21 Oct"
