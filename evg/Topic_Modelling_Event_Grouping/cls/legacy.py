"""Legacy 87,935 article-level rows -> item-level-compatible training rows.
Legacy rows treat the whole article as one item with older domain definitions, so a legacy row is kept only if the item-level model
(trained on latest-approach items) agrees with its legacy topic with confidence. Rows whose article is in our item store are excluded."""
import sys, json, pathlib
import numpy as np, pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H


def load():
    z = np.load(config.LEGACY_NPZ, allow_pickle=True)
    cats = [str(c) for c in z["cats"]]
    cat_topic = np.array([H.T_IDX.get(".".join(c.split(".")[:2]), -1) for c in cats])
    y_cat = z["y_cat"].astype(int)
    return {"X": z["X"].astype(np.float32), "aid": [str(a) for a in z["article_id"]], "topic": cat_topic[y_cat], "cat": y_cat, "cats": cats,
            "sub": z["y_sub"].astype(int), "subs": [str(s) for s in z["subs"]], "split": z["split"]}


def legacy_labels(topic_idx, w):
    n = len(topic_idx)
    dom = np.array([H.D_IDX[H.TOP_DOM[t]] for t in topic_idx])
    prim = np.zeros((n, 10), np.float32); prim[np.arange(n), dom] = 1.0
    rows = np.stack([np.arange(n), dom, topic_idx, np.ones(n)], 1).astype(np.float64)
    rows = rows[dom != 0]                                                           # D00 has a single topic: nothing to learn
    return {"prim": prim, "mem": np.zeros((n, 9), np.float32), "mem_w": np.zeros(n, np.float32), "topic_rows": rows,
            "d00": (dom == 0).astype(np.float32), "w": np.full(n, w, np.float32),
            "cond": (dom != 0).astype(np.float32), "gate_w": (dom == 0).astype(np.float32)}


def agreement_filter(nets, X, topic_idx, min_prim=0.5, min_topic=0.5):
    """True where the ensemble's primary domain == legacy domain and its masked topic == legacy topic, both confident."""
    P = [H.predict(n, X) for n in nets]
    ens = {k: np.mean([p[k] for p in P], 0) for k in ("prim", "gate", "topic")}
    dom = np.array([H.D_IDX[H.TOP_DOM[t]] for t in topic_idx])
    pd_ = ens["prim"].argmax(1)
    bt, bc = H.best_topic(ens, dom)
    ok = (pd_ == dom) & (ens["prim"][np.arange(len(X)), dom] >= min_prim) & (bt == topic_idx) & (bc >= min_topic)
    return ok, ens
