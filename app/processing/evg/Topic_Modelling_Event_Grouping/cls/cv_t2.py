"""Grouped 5-fold CV of the T2 heads on train items -> out-of-fold probabilities, then dev/held-out evaluation with models trained on all train items."""
import sys, json, pathlib
import numpy as np, pandas as pd
from sklearn.model_selection import GroupKFold
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H

S = config.STORE
I = pd.read_parquet(S / "items.parquet"); E = np.load(S / "emb_items.npy").astype(np.float32)
keep = I.primary_domain.notna().values
I, E = I[keep].reset_index(drop=True), E[keep]
Hf = np.load(S / "emb_huffpost.npy").astype(np.float32)
tr = (I.role == "train").values
Itr, Etr = I[tr].reset_index(drop=True), E[tr]
L = H.labels(Itr)
oof = {k: None for k in ("prim", "mem", "gate", "topic")}
for k, (a, b) in enumerate(GroupKFold(5).split(Etr, groups=Itr.article_id)):
    La = H.labels(Itr.iloc[a].reset_index(drop=True))
    net = H.train(Etr[a], La, extra_gate=(Hf, 0.3), seed=k)
    p = H.predict(net, Etr[b])
    for key, v in p.items():
        if oof[key] is None:
            oof[key] = np.zeros((len(Etr),) + v.shape[1:], np.float32)
        oof[key][b] = v
    print("fold", k, "done", flush=True)
np.savez(S / "t2_oof.npz", **oof)
prim_t = Itr.primary_domain.map(H.D_IDX).values
acc = (oof["prim"].argmax(1) == prim_t).mean()
print("OOF primary acc vs Gemma primary:", round(acc, 4))
d00 = Itr.primary_domain.eq("D00").values
from sklearn.metrics import roc_auc_score
print("OOF gate AUC:", round(roc_auc_score(d00, oof["gate"]), 4), "| D00 prevalence", round(d00.mean(), 3))
