"""The vectorised link matrix gives the same pairs and scores as TME's loop (small random event set; needs numpy/pandas/scipy, so it runs in the TME venv)."""
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import os; sys.path.insert(0, os.environ.get("EVG_TME_DIR") or str(__import__("pathlib").Path(__file__).resolve().parents[2] / "Topic_Modelling_Event_Grouping"))
import numpy as np
import pandas as pd

import storylink
from story.link import link_matrix, prep_events


def _events(n=120, seed=3):
    rng = np.random.default_rng(seed)
    acts = [f"A{k}" for k in range(25)]
    places = [("IN", "Delhi"), ("IN", "Bihar"), ("BD", "Dhaka"), ("US", "Texas"), ("US", None), ("IR", None)]
    rows = []
    for k in range(n):
        ini = [{"id": a} for a in rng.choice(acts, rng.integers(0, 3), replace=False)]
        tgt = [{"id": a} for a in rng.choice(acts, rng.integers(0, 2), replace=False)]
        locs = [{"country": c, "admin1": a, "name": "x"} for c, a in [places[i] for i in rng.choice(len(places), rng.integers(0, 3), replace=False)]]
        dom = str(rng.choice(["D01", "D02", "D03", "D04", None]))
        rows.append(dict(event_id=f"E{k}", date=(dt.date(2026, 10, 25) + dt.timedelta(days=int(rng.integers(0, 12)))).isoformat(), first_seen=None,
                         initiators=json.dumps(ini), targets=json.dumps(tgt), locations=json.dumps(locs), primary_domain=None if dom == "None" else dom,
                         topic_id=str(rng.choice(["D01.T01", "D02.T02", "", None])) if rng.random() < 0.8 else None, n_items=int(rng.integers(1, 6)), n_unique_sources=1,
                         headline=str(rng.choice(["Troops fight again", "Talks held", "Another strike follows"])), summary=""))
    C = rng.normal(size=(n, 16)).astype(np.float32)
    C /= np.linalg.norm(C, axis=1, keepdims=True)
    return pd.DataFrame(rows), C


def test_fast_link_matrix_matches_the_loop():
    ev, C = _events()
    X = prep_events(ev).reset_index(drop=True)
    slow = link_matrix(X, C, 7, 0.2)
    fast = storylink.link_matrix_fast(X, C, 7, 0.2)
    assert len(slow) > 50
    assert list(zip(slow.i, slow.j)) == list(zip(fast.i, fast.j))
    for c in ("link", "actor", "loc", "topic", "emb", "prior", "decay"):
        assert np.allclose(slow[c].astype(float), fast[c].astype(float), atol=1e-5), c
