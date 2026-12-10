import sys, json, pathlib, time
import numpy as np, pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import heads as H, legacy as LG

S = config.STORE
I = pd.read_parquet(S / "items.parquet"); E = np.load(S / "emb_items.npy").astype(np.float32)
keep = I.primary_domain.notna().values; I, E = I[keep].reset_index(drop=True), E[keep]
Hf = np.load(S / "emb_huffpost.npy").astype(np.float32)
tr = (I.role == "train").values
Itr, Etr = I[tr].reset_index(drop=True), E[tr]
t0 = time.time()
nets = [H.train(Etr, H.labels(Itr), extra_gate=(Hf, 0.3), seed=s) for s in range(3)]
print("item-only nets", round(time.time() - t0), "s", flush=True)
leg = LG.load()
ours = set(I.article_id)
excl = np.array([a in ours for a in leg["aid"]])
valid = (leg["topic"] >= 0) & ~excl
print("legacy rows", len(leg["aid"]), "| in our store (excluded)", int(excl.sum()), "| usable", int(valid.sum()))
ok, ens = LG.agreement_filter(nets, leg["X"], leg["topic"])
keep_leg = ok & valid
print("kept after agreement filter:", int(keep_leg.sum()), "of", int(valid.sum()), f"({keep_leg.sum()/valid.sum():.1%})")
dom = np.array([H.TOP_DOM[t] if t >= 0 else "?" for t in leg["topic"]])
print(pd.Series(dom[keep_leg]).value_counts().sort_index().to_dict())
# filter precision on the bulk crosswalk: bulk articles are legacy rows; compare legacy topic vs new item label for single-item articles
aid2i = {a: i for i, a in enumerate(leg["aid"])}
B = I[(I.set == "bulk") & (I.n_items_in_article == 1)]
xs = [(aid2i[a], t) for a, t in zip(B.article_id, B.topic_id) if a in aid2i]
li = np.array([x[0] for x in xs]); newt = np.array([x[1] for x in xs]); oldt = np.array([H.TOP[leg["topic"][i]] if leg["topic"][i] >= 0 else "?" for i in li])
Xb = leg["X"][li]; okb, _ = LG.agreement_filter(nets, Xb, leg["topic"][li])
print(f"bulk crosswalk n={len(li)}: legacy==new topic overall {np.mean(oldt==newt):.3f} | filter passes {okb.mean():.3f} of rows | among passing, legacy==new {np.mean((oldt==newt)[okb]):.3f} (in-sample model)")
np.savez(S / "legacy_keep.npz", keep=keep_leg, valid=valid)
# train augmented heads (w=0.3 for legacy) and evaluate
Ll = LG.legacy_labels(leg["topic"][keep_leg], 0.3)
Xa = np.vstack([Etr, leg["X"][keep_leg]]); La = H.concat_labels(H.labels(Itr), Ll)
t0 = time.time()
nets2 = [H.train(Xa, La, extra_gate=(Hf, 0.3), seed=s, epochs=40) for s in range(5)]
print("augmented nets", round(time.time() - t0), "s", flush=True)
torch.save([n.state_dict() for n in nets2], S / "t2_nets_aug.pt")
P = [H.predict(n, E) for n in nets2]
ens2 = {k: np.mean([p[k] for p in P], 0) for k in ("prim", "mem", "gate", "topic")}
np.savez(S / "t2_pred_all_aug.npz", **ens2)
uid = {u: i for i, u in enumerate(I.item_uid)}
for s in ("dev", "heldout"):
    R = pd.read_parquet(S / f"refs_{s}.parquet"); R = R[R.item_uid.notna()]
    ix = np.array([uid[u] for u in R.item_uid])
    ref_p = R.blind_primary.values if s == "heldout" else np.array([d[0] if d is not None and len(d) else None for d in R.opus_domains])
    for name, e in (("items-only", None), ("augmented", ens2)):
        if e is None:
            e = dict(np.load(S / "t2_pred_all.npz"))
        pp = np.array(H.DOMS)[e["prim"][ix].argmax(1)]
        print(f"{s:8s} {name:10s} primary exact {np.mean(pp==ref_p):.3f}  (Gemma {np.mean(I.primary_domain.values[ix]==ref_p):.3f})")
