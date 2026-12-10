"""Pair features for the same-event scorer."""
import math
import numpy as np, pandas as pd

FEATS = ["cos_hs", "cos_txt", "rerank", "actor_jacc", "init_jacc", "targ_jacc", "cross_jacc", "country_jacc", "same_admin", "geo_km", "geo_known",
         "gap_days", "pub_gap", "cas_compat", "same_source", "dom_jacc", "same_primary", "same_topic"]


def _jacc(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if (a or b) else float("nan")


def _hav(la1, lo1, la2, lo2):
    p = math.pi / 180
    h = math.sin((la2 - la1) * p / 2) ** 2 + math.cos(la1 * p) * math.cos(la2 * p) * math.sin((lo2 - lo1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def _pts(geos):
    return [(g["lat"], g["lon"]) for g in geos if g.get("lat") is not None and g.get("lon") is not None]


def _cas_compat(P, a, b):
    """1.0 identical counts, ratio min/max for differing counts, nan when either side states no count; the minimum over killed/injured that both state."""
    vals = []
    for k in ("killed", "injured"):
        x, y = P[k].iloc[a], P[k].iloc[b]
        if pd.notna(x) and pd.notna(y):
            vals.append(min(x, y) / max(x, y))
    return min(vals) if vals else float("nan")


def pair_features(P, C, E_hs, E_txt=None, rerank=None):
    """P prepared items, C candidate pairs (a, b, cos_hs), E_hs headline+summary embeddings aligned with P, E_txt optional item-text embeddings aligned with P,
    rerank optional array of cross-encoder scores aligned with C. -> DataFrame with C's a, b + FEATS."""
    rows = []
    for k, (a, b, c) in enumerate(zip(C.a.values, C.b.values, C.cos_hs.values)):
        ia, ib = P.init.iloc[a], P.init.iloc[b]; ta, tb = P.targ.iloc[a], P.targ.iloc[b]
        pa, pb = _pts(P.geos.iloc[a]), _pts(P.geos.iloc[b])
        km = min((_hav(*x, *y) for x in pa for y in pb), default=float("nan"))
        adm_a, adm_b = set(P.admin.iloc[a]), set(P.admin.iloc[b])
        lo_a, hi_a, lo_b, hi_b = P.lo.iloc[a], P.hi.iloc[a], P.lo.iloc[b], P.hi.iloc[b]
        gap = float("nan") if pd.isna(lo_a) or pd.isna(lo_b) else max(0, (lo_b - hi_a).days, (lo_a - hi_b).days)
        pub = float("nan") if pd.isna(P.pub.iloc[a]) or pd.isna(P.pub.iloc[b]) else abs((P.pub.iloc[a] - P.pub.iloc[b]).days)
        rows.append({"a": a, "b": b, "cos_hs": c,
                     "cos_txt": float(E_txt[a] @ E_txt[b]) if E_txt is not None else float("nan"),
                     "rerank": float(rerank[k]) if rerank is not None else float("nan"),
                     "actor_jacc": _jacc(list(ia) + list(ta), list(ib) + list(tb)), "init_jacc": _jacc(ia, ib), "targ_jacc": _jacc(ta, tb),
                     "cross_jacc": _jacc(ia, tb) if (ia and tb) else _jacc(ta, ib),
                     "country_jacc": _jacc(P.countries.iloc[a], P.countries.iloc[b]), "same_admin": float(bool(adm_a & adm_b)) if (adm_a and adm_b) else float("nan"),
                     "geo_km": km, "geo_known": float(bool(pa and pb)), "gap_days": gap, "pub_gap": pub, "cas_compat": _cas_compat(P, a, b),
                     "same_source": float(P.source.iloc[a] == P.source.iloc[b]), "dom_jacc": _jacc(P.doms.iloc[a], P.doms.iloc[b]),
                     "same_primary": float(P.primary.iloc[a] == P.primary.iloc[b]), "same_topic": float(P.topic.iloc[a] == P.topic.iloc[b])})
    return pd.DataFrame(rows)
