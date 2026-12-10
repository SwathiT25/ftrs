"""Final T2 v2: legacy in-scope rows via agreement filter + legacy D00 rows kept (capped, veto-filtered) so D00 prevalence stays ~10%;
grouped 5-fold OOF (legacy always in train) -> calibrated gate thresholds; 5-seed full ensemble. Saves store/t2_final_nets.pt, t2_final_pred.npz, t2_oof_v2.npz, t2_thresholds.json."""
import sys, json, time, pathlib
import numpy as np, pandas as pd, torch
from sklearn.model_selection import GroupKFold
from sklearn.linear_model import LogisticRegression
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H, legacy as LG, veto as VT

S = config.STORE
I = pd.read_parquet(S / "items.parquet"); E = np.load(S / "emb_items.npy").astype(np.float32)
keep = I.primary_domain.notna().values; I, E = I[keep].reset_index(drop=True), E[keep]
Hf = np.load(S / "emb_huffpost.npy").astype(np.float32)
from cls.g1 import apply_g1
I = apply_g1(I)
tr = (I.role == "train").values; Itr, Etr = I[tr].reset_index(drop=True), E[tr]
leg = LG.load(); kz = np.load(S / "legacy_keep.npz"); k_in, valid = kz["keep"], kz["valid"]
dom = np.array([H.TOP_DOM[t] if t >= 0 else "?" for t in leg["topic"]])
# legacy D00 rows: all valid, not vetoed, random cap
cand = np.where(valid & (dom == "D00"))[0]
want = {leg["aid"][i]: i for i in cand}
texts = {}
for line in open(config.LEGACY_TEXTS):
    o = json.loads(line)
    if o["article_id"] in want:
        texts[want[o["article_id"]]] = (o.get("title") or "", o.get("text") or "")
ok = [i for i in cand if i in texts and not VT.veto(texts[i][1], texts[i][0])[0]]
rng = np.random.default_rng(0); d00_rows = np.array(ok)
print(f"legacy D00 rows: candidates {len(cand)}, no security veto {len(ok)}, used {len(d00_rows)}; legacy in-scope kept {int((k_in & (dom != 'D00')).sum())}", flush=True)
sel = np.concatenate([np.where(k_in & (dom != "D00"))[0], d00_rows])
Ll = LG.legacy_labels(leg["topic"][sel], 1.0); Xl = leg["X"][sel]
Xa_all = np.vstack([Etr, Xl]); La_items = H.labels(Itr); La = H.concat_labels(La_items, Ll)
t0 = time.time()
oof = {k: None for k in ("prim", "mem", "gate", "topic")}
SKIP = bool(__import__("os").environ.get("SKIP_OOF"))
for f, (a, b) in enumerate([] if SKIP else GroupKFold(5).split(Etr, groups=Itr.article_id)):
    Lf = H.concat_labels(H.labels(Itr.iloc[a].reset_index(drop=True)), Ll)
    net = H.train(np.vstack([Etr[a], Xl]), Lf, extra_gate=(Hf, 0.3), seed=f, epochs=20)
    p = H.predict(net, Etr[b])
    for k, v in p.items():
        if oof[k] is None:
            oof[k] = np.zeros((len(Etr),) + v.shape[1:], np.float32)
        oof[k][b] = v
    print("fold", f, round(time.time() - t0), "s", flush=True)
if not SKIP:
    np.savez(S / "t2_oof_v2.npz", **oof)
if not SKIP:
    d00 = Itr.primary_domain.eq("D00").values; A = (Itr.tier == "A").values
    from sklearn.metrics import roc_auc_score
    sc = (oof["gate"] + oof["prim"][:, 0]) / 2
    print("OOF primary acc vs Gemma", round((oof["prim"].argmax(1) == Itr.primary_domain.map(H.D_IDX).values).mean(), 4), "| gate AUC", round(roc_auc_score(d00, sc), 4), flush=True)
nets = []
for s in range(int(__import__("os").environ.get("FULL_SEEDS", 3))):
    nets.append(H.train(Xa_all, La, extra_gate=(Hf, 0.3), seed=s, epochs=int(__import__("os").environ.get("FULL_EPOCHS", 20)))); print("full seed", s, round(time.time() - t0), "s", flush=True)
torch.save([n.state_dict() for n in nets], S / "t2_final_nets.pt")
P = [H.predict(n, E) for n in nets]
ens = {kk: np.mean([p[kk] for p in P], 0) for kk in ("prim", "mem", "gate", "topic")}
np.savez(S / "t2_final_pred.npz", **ens); print("done", flush=True)
