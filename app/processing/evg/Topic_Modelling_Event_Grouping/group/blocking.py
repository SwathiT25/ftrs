"""Candidate pair generation. A pair (a, b) is a candidate when: different articles, both eligible in-scope events, a shared domain (primary or secondary),
event-date intervals within `gap_days` (publish-date based when no event date), and b is in a's FAISS top-k by BGE-M3 cosine on headline+summary."""
import numpy as np, pandas as pd, faiss


def interval_gap(lo_a, hi_a, lo_b, hi_b):
    """days between two closed date intervals (0 when they overlap)"""
    return max(0, (lo_b - hi_a).days, (lo_a - hi_b).days)


def candidate_pairs(P, E, topk=50, min_cos=0.5, gap_days=1, allow_undated=False, only_new=None):
    """P: prepared items (group.prep), E: L2-normalised embedding matrix aligned with P rows.
    only_new: optional boolean mask; if given, keep only pairs with at least one 'new' item (incremental mode). -> DataFrame(a, b, cos_hs) with a < b."""
    idx = np.where(P.eligible.values & (P.lo.notna().values | allow_undated))[0]
    if len(idx) < 2:
        return pd.DataFrame(columns=["a", "b", "cos_hs"])
    X = np.ascontiguousarray(E[idx], dtype=np.float32)
    index = faiss.IndexFlatIP(X.shape[1]); index.add(X)
    sims, nbr = index.search(X, min(topk + 1, len(idx)))
    arts, doms, lo, hi = P.article_id.values, P.doms.values, P.lo.values, P.hi.values
    seen, out = set(), []
    for qi in range(len(idx)):
        a = idx[qi]
        for s, nj in zip(sims[qi], nbr[qi]):
            if nj < 0 or s < min_cos:
                continue
            b = idx[nj]
            if b == a or arts[a] == arts[b]:
                continue
            key = (min(a, b), max(a, b))
            if key in seen:
                continue
            if not (set(doms[a]) & set(doms[b])):
                continue
            if lo[a] is not None and lo[b] is not None and not (pd.isna(lo[a]) or pd.isna(lo[b])):
                if interval_gap(lo[a], hi[a], lo[b], hi[b]) > gap_days:
                    continue
            elif not allow_undated:
                continue
            if only_new is not None and not (only_new[a] or only_new[b]):
                continue
            seen.add(key); out.append((key[0], key[1], float(s)))
    return pd.DataFrame(out, columns=["a", "b", "cos_hs"])
