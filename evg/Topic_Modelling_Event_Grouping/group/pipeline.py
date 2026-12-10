"""Shared steps of the grouping pipeline (used by run_daily.py and the dev scripts)."""
import sys, pathlib
import numpy as np, pandas as pd
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
from group.features import pair_features, FEATS
from group.rerank import rerank_pairs
from group.emb import hs_text


def score_candidates(P, E_hs, E_txt, C, scorer, use_rerank=True, min_cos_rerank=0.0):
    """-> features DataFrame (a, b, FEATS..., score)."""
    rr = None
    if use_rerank and len(C):
        pairs = [(P.item_uid.iloc[a], hs_text(P.headline.iloc[a], P.summary.iloc[a]), P.item_uid.iloc[b], hs_text(P.headline.iloc[b], P.summary.iloc[b])) for a, b in zip(C.a, C.b)]
        rr = rerank_pairs(pairs)
    F = pair_features(P, C, E_hs, E_txt, rr)
    F["score"] = scorer.predict(F) if len(F) else []
    return F
