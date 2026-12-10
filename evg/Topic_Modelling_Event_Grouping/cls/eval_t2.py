import sys, json, pathlib
import numpy as np, pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H

S = config.STORE
I = pd.read_parquet(S / "items.parquet"); E = np.load(S / "emb_items.npy").astype(np.float32)
keep = I.primary_domain.notna().values
I, E = I[keep].reset_index(drop=True), E[keep]
Hf = np.load(S / "emb_huffpost.npy").astype(np.float32)
tr = (I.role == "train").values
if (S / "t2_pred_all.npz").exists() and "--retrain" not in sys.argv:
    ens = dict(np.load(S / "t2_pred_all.npz"))
else:
    L = H.labels(I[tr].reset_index(drop=True))
    nets = [H.train(E[tr], L, extra_gate=(Hf, 0.3), seed=s) for s in range(5)]
    torch.save([n.state_dict() for n in nets], S / "t2_nets.pt")
    P = [H.predict(n, E) for n in nets]
    ens = {k: np.mean([p[k] for p in P], 0) for k in ("prim", "mem", "gate", "topic")}
    np.savez(S / "t2_pred_all.npz", **ens); I[["item_uid"]].to_parquet(S / "t2_pred_all_index.parquet", index=False)
uid = {u: i for i, u in enumerate(I.item_uid)}
for s in ("dev", "heldout"):
    R = pd.read_parquet(S / f"refs_{s}.parquet"); R = R[R.item_uid.notna()].copy()
    ix = np.array([uid[u] for u in R.item_uid])
    pred_p = np.array(H.DOMS)[ens["prim"][ix].argmax(1)]
    gem_p = I.primary_domain.values[ix]
    ref_p = R.blind_primary.values if s == "heldout" else np.array([d[0] if d is not None and len(d) else None for d in R.opus_domains])
    print(f"== {s}: n={len(R)}  primary exact  model={np.mean(pred_p == ref_p):.3f}  Gemma={np.mean(gem_p == ref_p):.3f}")
    ref_set = [set(d) if d is not None else set() for d in R.opus_domains] if s == "dev" else None
    if ref_set:
        print("   in ref set   model=%.3f  Gemma=%.3f" % (np.mean([p in r for p, r in zip(pred_p, ref_set)]), np.mean([p in r for p, r in zip(gem_p, ref_set)])))
    ref_d00 = ref_p == "D00"
    print(f"   D00 in reference: {int(ref_d00.sum())}; model gate>0.5 hits {int(((ens['gate'][ix] > .5) & ref_d00).sum())}, false D00 {int(((ens['gate'][ix] > .5) & ~ref_d00).sum())}")
