"""Round-trip test of fit_bt: pairs labelled by hidden weights (perturbed rubric) with logistic noise -> recover the weights. Also confirms the G3 table is in use."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
import sys, json, pathlib
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from severity import score as SC, factors as FA

I = pd.read_parquet(config.STORE / "items.parquet"); I = I[I.primary_domain.notna() & (I.primary_domain != "D00")]
rng = np.random.default_rng(0)
true_w = {d: {k: v * rng.uniform(0.4, 1.8) for k, v in w.items()} for d, w in FA.DEFAULT_WEIGHTS.items()}
cache, feats = {}, {}
rows = []
for d in FA.DEFAULT_WEIGHTS:
    pool = I[I.primary_domain == d].sample(min(160, (I.primary_domain == d).sum()), random_state=1)
    ids = list(pool.item_uid)
    for u, r in zip(pool.item_uid, pool.to_dict("records")):
        info = cache[u] = FA.build_info(r); feats[(u, d)] = {k: v[0] for k, v in FA.factor_vector(info, d).items()}
    for _ in range(int(sys.argv[1]) if len(sys.argv) > 1 else 150):
        a, b = rng.choice(ids, 2, replace=False)
        diff = sum(true_w[d][k] * (feats[(a, d)][k] - feats[(b, d)][k]) for k in true_w[d]) * 12            # larger weight scale = less label noise
        rows.append({"domain": d, "item_uid_a": a, "item_uid_b": b, "winner": "A" if rng.random() < 1 / (1 + np.exp(-diff)) else "B"})
P = SC.load_pairs(pd.DataFrame(rows))
w_fit, diag = SC.fit_bt(P, lambda u, d: feats[(u, d)])
res = {}
for d in w_fit:
    ks = list(FA.DEFAULT_WEIGHTS[d]); tw = np.array([true_w[d][k] for k in ks]); tw /= tw.sum()
    fw = np.array([w_fit[d][k] for k in ks]); dw = np.array([FA.DEFAULT_WEIGHTS[d][k] for k in ks])
    res[d] = {"corr_fit_vs_true": round(float(np.corrcoef(fw, tw)[0, 1]), 3), "corr_default_vs_true": round(float(np.corrcoef(dw, tw)[0, 1]), 3), "train_acc": round(diag[d]["train_acc"], 3), "n_pairs": diag[d]["n_pairs"]}
print(pd.DataFrame(res).T.to_string())
print("mean corr fit vs true:", round(np.mean([v["corr_fit_vs_true"] for v in res.values()]), 3), "| default vs true:", round(np.mean([v["corr_default_vs_true"] for v in res.values()]), 3))
g3, src = FA._g3(); print("G3 source in use:", src, "| entries:", len(g3), "| D09.T01 topic intensity:", round(g3.get("D09.T01", float("nan")), 2))
