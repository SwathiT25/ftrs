import sys, json, pathlib, time, itertools
import numpy as np, pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H, legacy as LG

S = config.STORE
I = pd.read_parquet(S / "items.parquet"); E = np.load(S / "emb_items.npy").astype(np.float32)
keep = I.primary_domain.notna().values; I, E = I[keep].reset_index(drop=True), E[keep]
Hf = np.load(S / "emb_huffpost.npy").astype(np.float32)
tr = (I.role == "train").values; Itr, Etr = I[tr].reset_index(drop=True), E[tr]
leg = LG.load(); k = np.load(S / "legacy_keep.npz")["keep"]
uid = {u: i for i, u in enumerate(I.item_uid)}
ix, ref = [], []
for s in ("dev", "heldout"):
    R = pd.read_parquet(S / f"refs_{s}.parquet"); R = R[R.item_uid.notna()]
    rp = R.blind_primary.values if s == "heldout" else np.array([d[0] if d is not None and len(d) else None for d in R.opus_domains])
    ix += [uid[u] for u in R.item_uid]; ref += list(rp)
ix, ref = np.array(ix), np.array(ref)
gem = np.mean(I.primary_domain.values[ix] == ref)
print(f"pooled n={len(ix)} Gemma primary exact {gem:.3f}", flush=True)
for wl, ep, hid, drop in [(0.3, 40, 768, 0.25), (1.0, 40, 768, 0.25), (0.3, 80, 768, 0.25), (0.3, 40, 1024, 0.4), (0.15, 40, 768, 0.25), (0.6, 60, 1024, 0.4)]:
    Ll = LG.legacy_labels(leg["topic"][k], wl)
    La = H.concat_labels(H.labels(Itr), Ll); Xa = np.vstack([Etr, leg["X"][k]])
    t0 = time.time()
    P = [H.predict(H.train(Xa, La, extra_gate=(Hf, 0.3), seed=s, epochs=ep, hid=hid, drop=drop), E[ix]) for s in range(3)]
    pr = np.mean([p["prim"] for p in P], 0).argmax(1)
    print(f"legacy_w={wl} ep={ep} hid={hid} drop={drop}: pooled primary exact {np.mean(np.array(H.DOMS)[pr]==ref):.3f}  ({time.time()-t0:.0f}s)", flush=True)
