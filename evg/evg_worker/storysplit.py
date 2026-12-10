"""Storylines for the worker: TME's story/build.py with three changes, everything else (link score, ids by Jaccard matching, phases, outputs) as it was.

1. Fast link matrix (storylink.py): the same pairs and scores in seconds instead of ~40 minutes for a 7-day window of ~7,000 events.
2. Oversized communities are split. Leiden at one resolution chains loosely related events once the window is big (a US-elections cluster of 700 events with one Brazilian headline
   on top). A community above `max_events` is re-clustered on its own links with a stricter threshold, step by step, until its parts are small enough. A part of one event
   is not a storyline (the event stays an event); the loosely related events that fall out are the ones whose links were weak.
3. The title of a storyline of 5+ events is the headline of its most central event (the member closest to the storyline's mean embedding), not the one with the most items.

group_runner.py installs it in place of story.build.build_stories (TME source is untouched). Pure functions where possible; see tests/test_storysplit.py.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from evg_paths import TME  # noqa: E402  (EVG_TME_DIR)
if str(TME) not in sys.path:
    sys.path.insert(0, str(TME))
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

MAX_EVENTS = 60
SPLIT_STEPS = (0.45, 0.55, 0.65, 0.75, 0.85)
CENTRAL_MIN_EVENTS = 5


def _leiden(n: int, edges, weights, resolution: float = 1.0, seed: int = 42) -> list[list[int]]:
    import igraph as ig
    import leidenalg
    g = ig.Graph(n=n, edges=list(edges))
    part = leidenalg.find_partition(g, leidenalg.RBConfigurationVertexPartition, weights=list(weights), resolution_parameter=resolution, seed=seed)
    comm = collections.defaultdict(list)
    for v, c in enumerate(part.membership):
        comm[c].append(v)
    return [sorted(v) for v in comm.values()]


def split_oversized(comm: list[int], Li: np.ndarray, Lj: np.ndarray, Lw: np.ndarray, max_events: int = MAX_EVENTS, steps=SPLIT_STEPS, min_events: int = 2) -> list[list[int]]:
    """One community (event indexes) -> communities of at most `max_events` events where its own links allow it. Each step keeps only the links of the community at or above a
    stricter threshold and clusters again; the parts are split further the same way. A part below `min_events` is dropped (those events become plain events)."""
    if len(comm) <= max_events:
        return [comm]
    members = np.asarray(comm)
    inside = np.isin(Li, members) & np.isin(Lj, members)
    pos = {v: k for k, v in enumerate(comm)}
    for k, th in enumerate(steps):
        m = inside & (Lw >= th)
        if not m.any():
            break
        parts = [[comm[x] for x in p] for p in _leiden(len(comm), [(pos[a], pos[b]) for a, b in zip(Li[m], Lj[m])], Lw[m])]
        parts = [p for p in parts if len(p) >= min_events]
        if parts and max(map(len, parts)) < len(comm):
            out: list[list[int]] = []
            for p in parts:
                out += split_oversized(p, Li, Lj, Lw, max_events, steps[k + 1:], min_events)
            return out
    return [comm]


def central_index(C: np.ndarray, n_items: np.ndarray, vs: list[int]) -> int:
    """Position (in `vs`) of the member closest to the mean embedding of the storyline; ties go to the event with more items."""
    M = np.asarray(C[vs], dtype=np.float32)
    mean = M.mean(axis=0)
    nrm = float(np.linalg.norm(mean))
    sims = M @ (mean / nrm) if nrm > 0 else np.zeros(len(vs))
    best = float(sims.max())
    cands = [k for k in range(len(vs)) if sims[k] >= best - 1e-6]
    return max(cands, key=lambda k: int(n_items[vs[k]]))


# column names, so an empty result (no storylines today) still has the columns the store and TME's run_daily read
STORY_COLS = ["story_id", "title", "title_source", "summary", "primary_domain", "domains", "first_date", "last_date", "n_events", "n_items", "n_unique_sources",
              "phase", "phase_info", "top_actors", "mean_link", "as_of", "event_ids"]
STORY_EVENT_COLS = ["story_id", "event_id", "date", "link_to_story", "n_items"]


def build_stories(events, C, as_of=None, window_days=75, link_min=0.35, resolution=1.0, prev_stories=None, prev_story_events=None, log_path=None, min_events=2, seed=42,
                  max_events=MAX_EVENTS, split_steps=SPLIT_STEPS):
    """events + centroid matrix C (aligned) -> (stories DataFrame, story_events DataFrame, link DataFrame). Singletons are events, not stories."""
    from story.build import _sid
    from story.link import prep_events
    from story.phase import phase_for
    from storylink import link_matrix_fast

    X = prep_events(events).reset_index(drop=True)
    as_of = as_of or max(X.d)
    keep = [k for k, d in enumerate(X.d) if (as_of - d).days <= window_days and d <= as_of]
    X, C = X.iloc[keep].reset_index(drop=True), C[keep]
    L = link_matrix_fast(X, C, window_days, link_min)
    # typed: an empty link table (a quiet window, nothing above link_min) has object columns, and np.bincount below refuses object arrays
    Li, Lj, Lw = L.i.values.astype(np.int64), L.j.values.astype(np.int64), L.link.values.astype(np.float64)
    comms: list[list[int]] = []
    if len(L):
        for c in _leiden(len(X), zip(Li, Lj), Lw, resolution, seed):
            if len(c) >= min_events:
                comms += [p for p in split_oversized(c, Li, Lj, Lw, max_events, split_steps, min_events) if len(p) >= min_events]
    comms = sorted((sorted(c) for c in comms), key=lambda c: c[0])
    # persistent ids
    prev = {}
    if prev_story_events is not None and len(prev_story_events):
        for r in prev_story_events.itertuples():
            prev.setdefault(r.story_id, set()).add(r.event_id)
    cand = []
    for k, vs in enumerate(comms):
        eset = set(X.event_id.iloc[vs])
        for sid, pset in prev.items():
            j = len(eset & pset) / len(eset | pset)
            if j > 0:
                cand.append((j, k, sid))
    ids, used_old, log = {}, set(), []
    for j, k, sid in sorted(cand, reverse=True):
        if j >= 0.3 and k not in ids and sid not in used_old:
            ids[k] = sid
            used_old.add(sid)
    for k, vs in enumerate(comms):
        if k not in ids:
            ids[k] = _sid(X.event_id.iloc[vs].tolist())
            log.append({"type": "new", "story_id": ids[k], "n_events": len(vs)})
    for sid, pset in prev.items():
        succ = [(len(set(X.event_id.iloc[vs]) & pset), ids[k]) for k, vs in enumerate(comms) if set(X.event_id.iloc[vs]) & pset]
        if len(succ) > 1:
            log.append({"type": "split", "from": sid, "into": [s for _, s in sorted(succ, reverse=True)]})
    for sid, pset in prev.items():
        if sid not in used_old and not any(set(X.event_id.iloc[vs]) & pset for vs in comms):
            log.append({"type": "retired", "story_id": sid, "n_events": len(pset)})
    for k, vs in enumerate(comms):
        srcs = [sid for sid, pset in prev.items() if set(X.event_id.iloc[vs]) & pset]
        if len(srcs) > 1:
            log.append({"type": "merge", "into": ids[k], "from": srcs})
    # link strength of each event to its storyline, and of each storyline, from the links inside it (array arithmetic, not a filter per event)
    comm_of = np.full(len(X), -1, dtype=np.int64)
    for k, vs in enumerate(comms):
        comm_of[vs] = k
    same = (comm_of[Li] == comm_of[Lj]) & (comm_of[Li] >= 0) if len(L) else np.zeros(0, dtype=bool)
    s_sum = np.bincount(np.concatenate([Li[same], Lj[same]]), weights=np.concatenate([Lw[same], Lw[same]]), minlength=len(X))
    s_cnt = np.bincount(np.concatenate([Li[same], Lj[same]]), minlength=len(X))
    k_sum = np.bincount(comm_of[Li[same]], weights=Lw[same], minlength=len(comms))
    k_cnt = np.bincount(comm_of[Li[same]], minlength=len(comms))
    n_items = X.n_items.values
    rows, srows = [], []
    for k, vs in enumerate(comms):
        sub = X.iloc[vs]
        sid = ids[k]
        mentions = []
        for r in sub.itertuples():
            mentions += [r.d] * int(r.n_items)
        ph, info = phase_for(mentions, as_of)
        dcnt = collections.Counter(sub.primary_domain)
        if len(vs) >= CENTRAL_MIN_EVENTS:
            head, src = sub.headline.iloc[central_index(C, n_items, vs)], "central_event_headline"
        else:
            head, src = sub.sort_values("n_items", ascending=False).iloc[0].headline, "largest_event_headline"
        actors = collections.Counter(a for s in sub.actors for a in s)
        rows.append({"story_id": sid, "title": head, "title_source": src, "summary": None, "primary_domain": dcnt.most_common(1)[0][0],
                     "domains": json.dumps([{"domain": d, "events": c} for d, c in dcnt.most_common()]), "first_date": min(sub.d).isoformat(), "last_date": max(sub.d).isoformat(),
                     "n_events": len(vs), "n_items": int(sub.n_items.sum()), "n_unique_sources": int(sub.n_unique_sources.sum()), "phase": ph, "phase_info": json.dumps(info),
                     "top_actors": json.dumps([a for a, _ in actors.most_common(5)]), "mean_link": float(k_sum[k] / k_cnt[k]) if k_cnt[k] else None,
                     "as_of": as_of.isoformat(), "event_ids": json.dumps(sub.event_id.tolist())})
        for v in vs:
            srows.append({"story_id": sid, "event_id": X.event_id.iloc[v], "date": X.d.iloc[v].isoformat(), "link_to_story": float(s_sum[v] / s_cnt[v]) if s_cnt[v] else None,
                          "n_items": int(n_items[v])})
    if log_path is not None and log:
        with open(log_path, "a") as f:
            for e in log:
                f.write(json.dumps({"as_of": as_of.isoformat(), **e}) + "\n")
    return pd.DataFrame(rows, columns=STORY_COLS), pd.DataFrame(srows, columns=STORY_EVENT_COLS), L
