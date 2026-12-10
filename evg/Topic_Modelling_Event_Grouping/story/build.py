"""Storylines: Leiden communities over the event link graph (rolling window), persistent story ids by Jaccard matching to the previous run, phases."""
import json, hashlib, collections, datetime as dt
import numpy as np, pandas as pd, igraph as ig, leidenalg
from story.link import prep_events, link_matrix
from story.phase import phase_for


def _sid(event_ids):
    return "ST-" + hashlib.sha1(min(event_ids).encode()).hexdigest()[:10]


def build_stories(events, C, as_of=None, window_days=75, link_min=0.35, resolution=1.0, prev_stories=None, prev_story_events=None, log_path=None, min_events=2, seed=42):
    """events + centroid matrix C (aligned) -> (stories DataFrame, story_events DataFrame, link DataFrame). Singletons are events, not stories."""
    X = prep_events(events).reset_index(drop=True)
    as_of = as_of or max(X.d)
    keep = [k for k, d in enumerate(X.d) if (as_of - d).days <= window_days and d <= as_of]
    X, C = X.iloc[keep].reset_index(drop=True), C[keep]
    L = link_matrix(X, C, window_days, link_min)
    g = ig.Graph(n=len(X), edges=list(zip(L.i, L.j)))
    part = leidenalg.find_partition(g, leidenalg.RBConfigurationVertexPartition, weights=L.link.tolist(), resolution_parameter=resolution, seed=seed) if len(L) else None
    comm = collections.defaultdict(list)
    if part is not None:
        for v, c in enumerate(part.membership):
            comm[c].append(v)
    comms = [sorted(v) for v in comm.values() if len(v) >= min_events]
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
            ids[k] = sid; used_old.add(sid)
    for k, vs in enumerate(comms):
        if k not in ids:
            ids[k] = _sid(X.event_id.iloc[vs].tolist())
            log.append({"type": "new", "story_id": ids[k], "n_events": len(vs)})
    # split / merge bookkeeping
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
    rows, srows = [], []
    for k, vs in enumerate(comms):
        sub = X.iloc[vs]; sid = ids[k]
        mentions = []
        for r in sub.itertuples():
            mentions += [r.d] * int(r.n_items)
        ph, info = phase_for(mentions, as_of)
        dcnt = collections.Counter(sub.primary_domain)
        big = sub.sort_values("n_items", ascending=False).iloc[0]
        actors = collections.Counter(a for s in sub.actors for a in s)
        mylinks = L[(L.i.isin(vs)) & (L.j.isin(vs))]
        rows.append({"story_id": sid, "title": big.headline, "title_source": "largest_event_headline", "summary": None, "primary_domain": dcnt.most_common(1)[0][0],
                     "domains": json.dumps([{"domain": d, "events": c} for d, c in dcnt.most_common()]), "first_date": min(sub.d).isoformat(), "last_date": max(sub.d).isoformat(),
                     "n_events": len(vs), "n_items": int(sub.n_items.sum()), "n_unique_sources": int(sub.n_unique_sources.sum()), "phase": ph, "phase_info": json.dumps(info),
                     "top_actors": json.dumps([a for a, _ in actors.most_common(5)]), "mean_link": float(mylinks.link.mean()) if len(mylinks) else None,
                     "as_of": as_of.isoformat(), "event_ids": json.dumps(sub.event_id.tolist())})
        for v in vs:
            ls = L[((L.i == v) & (L.j.isin(vs))) | ((L.j == v) & (L.i.isin(vs)))]
            srows.append({"story_id": sid, "event_id": X.event_id.iloc[v], "date": X.d.iloc[v].isoformat(), "link_to_story": float(ls.link.mean()) if len(ls) else None, "n_items": int(X.n_items.iloc[v])})
    if log_path is not None and log:
        with open(log_path, "a") as f:
            for e in log:
                f.write(json.dumps({"as_of": as_of.isoformat(), **e}) + "\n")
    return pd.DataFrame(rows), pd.DataFrame(srows), L
