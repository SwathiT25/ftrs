"""Final T2: 5-seed ensemble on items (train role) + agreement-filtered legacy rows (weight 1.0) + HuffPost D00 positives. Saves nets and predictions for all items."""
import sys, time, pathlib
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
Ll = LG.legacy_labels(leg["topic"][k], 1.0)
Xa = np.vstack([Etr, leg["X"][k]]); La = H.concat_labels(H.labels(Itr), Ll)
t0 = time.time(); nets = []
for s in range(5):
    nets.append(H.train(Xa, La, extra_gate=(Hf, 0.3), seed=s, epochs=40)); print("seed", s, round(time.time() - t0), "s", flush=True)
torch.save([n.state_dict() for n in nets], S / "t2_final_nets.pt")
P = [H.predict(n, E) for n in nets]
ens = {kk: np.mean([p[kk] for p in P], 0) for kk in ("prim", "mem", "gate", "topic")}
np.savez(S / "t2_final_pred.npz", **ens); I[["item_uid"]].to_parquet(S / "t2_final_pred_index.parquet", index=False)
print("done", flush=True)
