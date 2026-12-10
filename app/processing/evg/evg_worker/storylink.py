"""Event-to-event link scores for storylines, the same numbers as TME's story/link.py link_matrix, computed in blocks with numpy / sparse algebra instead of a Python loop over
every pair (a window of 7,000 events took 38 minutes in the loop and takes seconds here). Nothing about the score changes; tests/test_storylink.py checks the two against each other.

link = (w_actor*actor + w_loc*loc + w_topic*topic + w_emb*emb + w_prior*prior) * exp(-dt / tau)    (see story/link.py for the meaning of each term)
kept when link >= link_min and the two events share an actor or a place, and the time decay is at least 0.08.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import sparse

from evg_paths import TME  # noqa: E402  (EVG_TME_DIR)
if str(TME) not in sys.path:
    sys.path.insert(0, str(TME))
from story.link import W, tau_of  # noqa: E402

BLOCK = 800


def _incidence(sets: list[set]) -> sparse.csr_matrix:
    vocab: dict = {}
    rows, cols = [], []
    for i, s in enumerate(sets):
        for x in s:
            rows.append(i)
            cols.append(vocab.setdefault(x, len(vocab)))
    return sparse.csr_matrix((np.ones(len(rows), dtype=np.float32), (rows, cols)), shape=(len(sets), max(1, len(vocab))))


def _codes(values, none_as_value: bool = False) -> np.ndarray:
    """Integer code per value, -1 for a missing one (which never equals anything)."""
    out, seen = [], {}
    for v in values:
        if v is None:
            k = "\0None" if none_as_value else None
        elif isinstance(v, float) and v != v:
            k = None
        else:
            k = v
        out.append(-1 if k is None else seen.setdefault(k, len(seen)))
    return np.asarray(out, dtype=np.int64)


def link_matrix_fast(X: pd.DataFrame, C: np.ndarray, window_days: int = 90, link_min: float = 0.35) -> pd.DataFrame:
    """X: prepared events (story.link.prep_events), C: centroid embeddings aligned with X -> DataFrame(i, j, link, actor, loc, topic, emb, prior, decay) for i < j."""
    n = len(X)
    cols = ["i", "j", "link", "actor", "loc", "topic", "emb", "prior", "decay"]
    if n < 2:
        return pd.DataFrame([], columns=cols)
    C = np.asarray(C, dtype=np.float32)
    d = np.array([x.toordinal() for x in X.d], dtype=np.int64)
    prim_vals = list(X.primary_domain.values)
    tau = np.array([tau_of(p) for p in prim_vals], dtype=np.float64)
    prim = _codes(prim_vals, none_as_value=True)
    tid_vals = [v if (v is not None and not (isinstance(v, float) and v != v) and bool(v)) else None for v in X.topic_id.values]
    tid = _codes(tid_vals)
    cue = np.asarray(X.prior_cue.values, dtype=bool)
    A = _incidence(list(X.actors))
    Adm = _incidence(list(X.admins))
    Cty = _incidence(list(X.countries))
    na = np.asarray(A.sum(axis=1)).ravel()
    out = []
    for i0 in range(0, n, BLOCK):
        i1 = min(n, i0 + BLOCK)
        rows = np.arange(i0, i1)[:, None]
        cols_ = np.arange(n)[None, :]
        dtd = np.abs(d[i0:i1, None] - d[None, :])
        tau_avg = (tau[i0:i1, None] + tau[None, :]) / 2.0
        decay = np.exp(-dtd / tau_avg)
        ok = (cols_ > rows) & (dtd <= window_days) & (decay >= 0.08)
        if not ok.any():
            continue
        inter = (A[i0:i1] @ A.T).toarray()
        union = na[i0:i1, None] + na[None, :] - inter
        with np.errstate(divide="ignore", invalid="ignore"):
            actor = np.where(union > 0, inter / union, 0.0)
        adm = (Adm[i0:i1] @ Adm.T).toarray() > 0
        cty = (Cty[i0:i1] @ Cty.T).toarray() > 0
        loc = np.where(adm, 1.0, np.where(cty, 0.6, 0.0))
        same_prim = (prim[i0:i1, None] == prim[None, :]) & (prim[i0:i1, None] >= 0)
        same_tid = (tid[i0:i1, None] == tid[None, :]) & (tid[i0:i1, None] >= 0)
        topic = np.where(same_tid, 1.0, np.where(same_prim, 0.5, 0.0))
        cos = C[i0:i1] @ C.T
        emb = np.clip((cos.astype(np.float64) - 0.4) / 0.6, 0.0, 1.0)
        later_cue = np.where(d[None, :] >= d[i0:i1, None], cue[None, :], cue[i0:i1, None])           # the later event's own text (ties: the second one)
        prior = np.where(later_cue & ((actor > 0) | (loc > 0)), 1.0, 0.0)
        raw = W["actor"] * actor + W["loc"] * loc + W["topic"] * topic + W["emb"] * emb + W["prior"] * prior
        link = raw * decay
        keep = ok & (link >= link_min) & ((actor > 0) | (loc > 0))
        ri, cj = np.nonzero(keep)
        if len(ri):
            out.append(pd.DataFrame({"i": ri + i0, "j": cj, "link": link[ri, cj], "actor": actor[ri, cj], "loc": loc[ri, cj], "topic": topic[ri, cj], "emb": emb[ri, cj],
                                     "prior": prior[ri, cj], "decay": decay[ri, cj]}))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame([], columns=cols)
