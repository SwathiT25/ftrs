"""Item-level T2 evaluation on dev (tuning) and held-out (final) vs Claude blind references, next to Gemma's own agreement."""
import sys, json, pathlib
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from cls import predict as PR, evidence as EV, heads as H

S = config.STORE
I = pd.read_parquet(S / "items.parquet"); E = np.load(S / "emb_items.npy").astype(np.float32)
keep = I.primary_domain.notna().values; I, E = I[keep].reset_index(drop=True), E[keep]
uid = {u: i for i, u in enumerate(I.item_uid)}
t2 = PR.T2(); UI = EV.UnitIndex()
res = {}
for s in ("dev", "heldout"):
    R = pd.read_parquet(S / f"refs_{s}.parquet"); R = R[R.item_uid.notna()].reset_index(drop=True)
    ix = np.array([uid[u] for u in R.item_uid]); sub = I.iloc[ix].reset_index(drop=True)
    units = [E_ for E_ in (UI.E[UI.item_rows(r.article_id, json.loads(r.ranges))] for r in sub.itertuples())]
    out = t2.predict(sub, E[ix], units)
    ref_p = R.blind_primary.values if s == "heldout" else np.array([d[0] if d is not None and len(d) else None for d in R.opus_domains])
    ref_t = R.blind_topic.values
    auto = (out.zone != "review").values
    print(f"== {s} n={len(R)}  zones: {out.zone.value_counts().to_dict()}")
    print(f"   primary exact  model={np.mean(out.primary_domain.values == ref_p):.3f}  Gemma={np.mean(sub.primary_domain.values == ref_p):.3f}  | auto-decided only: model={np.mean((out.primary_domain.values == ref_p)[auto]):.3f} ({auto.mean():.2f} of items)")
    ok_dom = out.primary_domain.values == ref_p
    print(f"   topic exact (given same domain) model={np.mean((out.topic_id.values == ref_t)[ok_dom]):.3f}  Gemma={np.mean((sub.topic_id.values == ref_t)[sub.primary_domain.values == ref_p]):.3f}; topic exact overall model={np.mean(out.topic_id.values == ref_t):.3f} Gemma={np.mean(sub.topic_id.values == ref_t):.3f}")
    d00 = ref_p == "D00"
    pred_d00 = (out.zone == "auto_d00").values
    print(f"   D00: ref {int(d00.sum())}; auto_d00 predicted {int(pred_d00.sum())} (hits {int((pred_d00 & d00).sum())}, false {int((pred_d00 & ~d00).sum())}); in-scope items auto-dropped as D00: {int((pred_d00 & ~d00).sum())}/{int((~d00).sum())}; ref D00 sent to review {int(((out.zone=='review').values & d00).sum())}")
    if s == "dev":
        ref_sec = [set(d[1:]) if d is not None and len(d) > 1 else set() for d in R.opus_domains]
        ps = [{p["domain"] for p in json.loads(x)} for x in out.secondary]
        tp = sum(len(a & b) for a, b in zip(ps, ref_sec)); fp = sum(len(a - b) for a, b in zip(ps, ref_sec)); fn = sum(len(b - a) for a, b in zip(ps, ref_sec))
        print(f"   secondary (evidence-gated): P={tp/max(tp+fp,1):.3f} R={tp/max(tp+fn,1):.3f}  predicted {tp+fp}, ref {tp+fn}")
    res[s] = out
