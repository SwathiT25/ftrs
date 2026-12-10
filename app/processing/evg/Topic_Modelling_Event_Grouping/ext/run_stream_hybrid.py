"""Apply the Gemma hybrid (ext/hybrid.py) to the stream frames: low-confidence frames (cap 15%) re-extracted by Gemma, then actors/locations re-normalised."""
import os, sys, json, shutil, pathlib
os.environ.setdefault("OMP_NUM_THREADS", "4")
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from ext import hybrid
from norm.actors import Actors
from norm.geo import Geo

S = config.STORE / "run_stream"
if not (S / "frames_t3only.parquet").exists():
    shutil.copy(S / "frames.parquet", S / "frames_t3only.parquet")
F = pd.read_parquet(S / "frames_t3only.parquet")
C = pd.read_parquet(S / "items_cls.parquet")
print("zones now:", C.zone.value_counts().to_dict())
skip = set(C[C.zone.isin(["gemma_d00", "auto_d00"])].item_uid)
elig = F[~F.item_uid.isin(skip)].reset_index(drop=True)
rows = elig.merge(C[["item_uid", "text", "headline", "event_summary"]], on="item_uid", how="left")
frames = [json.loads(x) for x in elig.frame]
new, n = hybrid.apply(frames, rows, conc=4)
geo = Geo(); act = Actors(geo)
for f in new:
    if f.get("hybrid") == "gemma":
        for k in ("initiators", "targets"):
            for a in f[k]:
                cid, typ, iso = act.canonical(a["name"], a.get("location")); a["canonical_id"], a["actor_type"], a["country"] = cid, typ, iso
                a["geo"] = geo.geocode(a["location"], iso) if a.get("location") else None
upd = {u: f for u, f in zip(elig.item_uid, new)}
out = F.copy()
fr_col, ni, nt = [], [], []
for r in out.itertuples():
    f = upd.get(r.item_uid, json.loads(r.frame))
    fr_col.append(json.dumps(f, default=str)); ni.append(len(f["initiators"])); nt.append(len(f["targets"]))
out["frame"], out["n_initiators"], out["n_targets"] = fr_col, ni, nt
out["hybrid"] = [bool(upd.get(u, {}).get("hybrid")) for u in out.item_uid]
out.to_parquet(S / "frames.parquet", index=False)
print(f"eligible {len(elig)} of {len(F)} | sent to Gemma {n} ({n/len(elig):.1%}) | with initiator {int((out.n_initiators>0).sum())} | with target {int((out.n_targets>0).sum())}")
