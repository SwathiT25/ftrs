"""storysplit.py: the same storylines as TME's builder when nothing is oversized, big communities split into small ones, titles from the central event
(runs in the TME venv: numpy / pandas / igraph / leidenalg)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import os; sys.path.insert(0, os.environ.get("EVG_TME_DIR") or str(__import__("pathlib").Path(__file__).resolve().parents[2] / "Topic_Modelling_Event_Grouping"))
import datetime as dt

import numpy as np

import storysplit
from test_storylink import _events


def test_same_storylines_as_tme_when_nothing_is_oversized():
    from story.build import build_stories as tme_build
    ev, C = _events(n=260, seed=5)
    S0, SE0, L0 = tme_build(ev, C, as_of=dt.date(2026, 11, 5), window_days=30, link_min=0.3)
    S1, SE1, L1 = storysplit.build_stories(ev, C, as_of=dt.date(2026, 11, 5), window_days=30, link_min=0.3, max_events=10 ** 9)
    assert len(S0) > 3 and len(L0) == len(L1)
    a, b = S0.set_index("story_id"), S1.set_index("story_id")
    assert set(a.index) == set(b.index)
    for sid in a.index:
        assert a.loc[sid, "event_ids"] == b.loc[sid, "event_ids"] or sorted(eval(a.loc[sid, "event_ids"])) == sorted(eval(b.loc[sid, "event_ids"]))
        assert a.loc[sid, "phase"] == b.loc[sid, "phase"] and a.loc[sid, "n_items"] == b.loc[sid, "n_items"]
        assert abs(a.loc[sid, "mean_link"] - b.loc[sid, "mean_link"]) < 1e-5
    m0 = SE0.set_index(["story_id", "event_id"]).link_to_story
    m1 = SE1.set_index(["story_id", "event_id"]).link_to_story
    assert len(m0) == len(m1) and np.allclose(m0.sort_index().values.astype(float), m1.sort_index().values.astype(float), atol=1e-5)


def _two_loose_blocks():
    """Two dense blocks of 12 events joined by weak links, plus one single weak event."""
    n = 25
    Li, Lj, Lw = [], [], []
    for off in (0, 12):
        for i in range(12):
            for j in range(i + 1, 12):
                Li.append(off + i); Lj.append(off + j); Lw.append(0.8)
    for i in range(12):
        Li.append(i); Lj.append(12 + i); Lw.append(0.38)                   # weak bridges between the blocks
    Li.append(0); Lj.append(24); Lw.append(0.4)                            # a weakly attached event
    return np.array(Li), np.array(Lj), np.array(Lw), n


def test_an_oversized_community_is_split_along_its_weak_links():
    Li, Lj, Lw, n = _two_loose_blocks()
    parts = storysplit.split_oversized(list(range(n)), Li, Lj, Lw, max_events=15)
    sizes = sorted(len(p) for p in parts)
    assert sizes == [12, 12] and sorted(sum(parts, [])) == list(range(24))      # the weak event (24) is not in any storyline; nothing is in two
    assert storysplit.split_oversized(list(range(n)), Li, Lj, Lw, max_events=100) == [list(range(n))]     # small enough: untouched


def test_the_title_comes_from_the_most_central_event():
    C = np.array([[1, 0], [0.9, 0.1], [0.95, 0.05], [0, 1.0]], dtype=np.float32)
    C /= np.linalg.norm(C, axis=1, keepdims=True)
    n_items = np.array([1, 1, 1, 30])                                          # the outlier has the most items
    k = storysplit.central_index(C, n_items, [0, 1, 2, 3])
    assert k in (0, 1, 2) and k != 3
