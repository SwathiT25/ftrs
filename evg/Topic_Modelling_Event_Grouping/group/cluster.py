"""Clustering of scored candidate pairs into events, with cannot-link constraints (two items of one article are never the same event),
plus incremental daily assignment and a nightly window re-cluster with stable event ids."""
import hashlib, json, collections
import numpy as np, pandas as pd
from scipy.cluster.hierarchy import linkage, fcluster
from scipy.spatial.distance import squareform


class DSU:
    def __init__(self, n): self.p = list(range(n))
    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]; x = self.p[x]
        return x
    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b: self.p[max(a, b)] = min(a, b)


def cluster_pairs(n, S, tau, article_ids):
    """S: DataFrame(a, b, score) over item indices 0..n-1. Average linkage inside connected components of edges >= tau; cannot-link enforced. -> int labels (n,)"""
    S = S[S.score >= tau]
    d = DSU(n)
    for a, b in zip(S.a.values, S.b.values):
        d.union(int(a), int(b))
    comp = collections.defaultdict(list)
    for i in range(n):
        comp[d.find(i)].append(i)
    sc = {(int(a), int(b)): float(s) for a, b, s in zip(S.a.values, S.b.values, S.score.values)}
    labels = -np.ones(n, int); nxt = 0
    for members in comp.values():
        if len(members) == 1:
            labels[members[0]] = nxt; nxt += 1; continue
        m = len(members); D = np.ones((m, m)); np.fill_diagonal(D, 0)
        for x in range(m):
            for y in range(x + 1, m):
                i, j = members[x], members[y]
                s = sc.get((min(i, j), max(i, j)))
                D[x, y] = D[y, x] = 1.0 - s if s is not None else 1.0
                if article_ids[i] == article_ids[j]:
                    D[x, y] = D[y, x] = 3.0                              # cannot-link
        cl = fcluster(linkage(squareform(D, checks=False), "average"), t=1.0 - tau, criterion="distance") if m > 2 else \
            (np.array([1, 1]) if D[0, 1] <= 1.0 - tau else np.array([1, 2]))
        for c in np.unique(cl):
            grp = [members[k] for k in np.where(cl == c)[0]]
            by_art = collections.defaultdict(list)
            for g in grp:
                by_art[article_ids[g]].append(g)
            keep = []
            for art, gs in by_art.items():                                # safety net for cannot-link
                if len(gs) == 1:
                    keep.append(gs[0])
                else:
                    best = max(gs, key=lambda g: sum(sc.get((min(g, o), max(g, o)), 0) for o in grp if o != g)); keep.append(best)
                    for g in gs:
                        if g != best:
                            labels[g] = nxt; nxt += 1
            for g in keep:
                labels[g] = nxt
            nxt += 1
    return labels


def event_id_for(uids):
    return "EV-" + hashlib.sha1(min(uids).encode()).hexdigest()[:10]


def _top(counter, k=5):
    return [{"id": a, "count": c} for a, c in counter.most_common(k)]


def build_events(P, labels, E_hs, dup_group=None, scores_label="rule"):
    """consensus event table (schema in store/SCHEMA.md) + centroid matrix aligned with its rows. Only eligible items become events."""
    rows, cents = [], []
    dup = np.asarray(dup_group) if dup_group is not None else np.arange(len(P))
    for lab in np.unique(labels[P.eligible.values]) if P.eligible.any() else []:
        idx = np.where((labels == lab) & P.eligible.values)[0]
        if len(idx) == 0:
            continue
        sub = P.iloc[idx]
        uids = sub.item_uid.tolist()
        origin = {}                                                       # near-duplicate groups collapse to one origin (first member's source)
        for i in idx:
            origin.setdefault(dup[i], P.source.iloc[i])
        n_src = len({s for s in origin.values()})
        # consensus date: mode of resolved event dates, else of publish dates
        evd = [d for d in sub.ev_start if d is not None and not pd.isna(d)]
        pubs = [d for d in sub.pub if d is not None and not pd.isna(d)]
        date = collections.Counter(evd or pubs).most_common(1)[0][0] if (evd or pubs) else None
        # domains: support = share of member items carrying the domain; a secondary needs support >= .3 and >= 2 independent origins carrying it
        dcnt = collections.Counter(); dor = collections.defaultdict(set)
        for i in idx:
            for dm in set(P.doms.iloc[i]):
                dcnt[dm] += 1; dor[dm].add(dup[i])
        prim_cnt = collections.Counter(P.primary.iloc[i] for i in idx)
        primary = max(dcnt, key=lambda d: (prim_cnt.get(d, 0), dcnt[d]))
        doms = [{"domain": primary, "support": round(dcnt[primary] / len(idx), 3)}] + \
               [{"domain": d, "support": round(c / len(idx), 3)} for d, c in dcnt.most_common() if d != primary and c / len(idx) >= 0.3 and len(dor[d]) >= 2]
        tops = collections.Counter(P.topic.iloc[i] for i in idx if P.primary.iloc[i] == primary and P.topic.iloc[i])
        cats = collections.Counter(P.category.iloc[i] for i in idx if P.primary.iloc[i] == primary and P.category.iloc[i])
        X = E_hs[idx]; c = X.mean(0); c /= (np.linalg.norm(c) + 1e-9)
        med = idx[int(np.argmax(X @ c))]
        ini, tar = collections.Counter(), collections.Counter()
        for i in idx:
            ini.update(set(P.init.iloc[i])); tar.update(set(P.targ.iloc[i]))
        locs = collections.Counter()
        for i in idx:
            for g in P.geos.iloc[i]:
                locs[(g.get("name"), g.get("country"), g.get("admin1"), g.get("level"), g.get("lat"), g.get("lon"))] += 1
        kill = [v for v in sub.killed if pd.notna(v)]; hurt = [v for v in sub.injured if pd.notna(v)]
        rows.append({"event_id": event_id_for(uids), "date": str(date) if date else None, "first_seen": str(min(pubs)) if pubs else None, "last_seen": str(max(pubs)) if pubs else None,
                     "member_item_uids": json.dumps(uids), "n_items": len(idx), "n_unique_sources": n_src, "sources": json.dumps(sorted({s for s in sub.source if isinstance(s, str)})),
                     "domains": json.dumps(doms), "primary_domain": primary, "topic_id": tops.most_common(1)[0][0] if tops else None,
                     "category_id": cats.most_common(1)[0][0] if cats else None, "headline": P.headline.iloc[med], "summary": P.summary.iloc[med],
                     "initiators": json.dumps(_top(ini)), "targets": json.dumps(_top(tar)),
                     "locations": json.dumps([{"name": k[0], "country": k[1], "admin1": k[2], "level": k[3], "lat": k[4], "lon": k[5], "count": v} for k, v in locs.most_common(3)]),
                     "casualties": json.dumps({"killed": max(kill) if kill else None, "killed_median": float(np.median(kill)) if kill else None,
                                               "injured": max(hurt) if hurt else None, "injured_median": float(np.median(hurt)) if hurt else None}),
                     "is_event": True, "scorer": scores_label})
        cents.append(c)
    return pd.DataFrame(rows), (np.stack(cents).astype(np.float32) if cents else np.zeros((0, E_hs.shape[1]), np.float32))


def remap_event_ids(events, prev_events, min_jaccard=0.5):
    """reuse the previous event_id when the member sets overlap with Jaccard >= min_jaccard (greedy, best first); logs nothing, returns (events, n_reused)."""
    if prev_events is None or not len(prev_events) or not len(events):
        return events, 0
    prev = {r.event_id: set(json.loads(r.member_item_uids)) for r in prev_events.itertuples()}
    by_item = collections.defaultdict(list)
    for eid, m in prev.items():
        for u in m:
            by_item[u].append(eid)
    cand = []
    for r in events.itertuples():
        m = set(json.loads(r.member_item_uids)); seen = {e for u in m for e in by_item.get(u, [])}
        for e in seen:
            cand.append((len(m & prev[e]) / len(m | prev[e]), r.event_id, e))
    used_new, used_old, mp = set(), set(), {}
    for j, new_id, old in sorted(cand, reverse=True):
        if j >= min_jaccard and new_id not in used_new and old not in used_old:
            mp[new_id] = old; used_new.add(new_id); used_old.add(old)
    ev = events.copy(); ev["event_id"] = ev.event_id.map(lambda x: mp.get(x, x))
    return ev, len(mp)


def assign_incremental(P, S_new, prev_labels, new_mask, tau, article_ids):
    """New items join the best existing event if their best pair score >= tau and the event has no item from the same article; the rest cluster among themselves.
    P rows = previous members + new items; prev_labels: label per row (-1 for new rows); S_new: DataFrame(a, b, score) with at least one new endpoint. -> labels"""
    labels = prev_labels.copy()
    members = collections.defaultdict(list)
    for i, l in enumerate(labels):
        if l >= 0:
            members[l].append(i)
    best = {}
    for a, b, s in zip(S_new.a.values, S_new.b.values, S_new.score.values):
        for x, y in ((a, b), (b, a)):
            if new_mask[x] and labels[y] >= 0:
                k = (x, labels[y]); best[k] = max(best.get(k, 0.0), s)
    chosen = {}
    for (x, lab), s in sorted(best.items(), key=lambda kv: -kv[1]):
        if s < tau or x in chosen:
            continue
        if any(article_ids[m] == article_ids[x] for m in members[lab]):
            continue
        chosen[x] = lab; members[lab].append(x)
    for x, lab in chosen.items():
        labels[x] = lab
    rest = [i for i in np.where(new_mask)[0] if i not in chosen]
    if rest:
        pos = {i: k for k, i in enumerate(rest)}
        sub = S_new[S_new.a.isin(rest) & S_new.b.isin(rest)].copy(); sub["a"] = sub.a.map(pos); sub["b"] = sub.b.map(pos)
        lab2 = cluster_pairs(len(rest), sub, tau, [article_ids[i] for i in rest]) + (labels.max() + 1)
        for i, l in zip(rest, lab2):
            labels[i] = l
    return labels
