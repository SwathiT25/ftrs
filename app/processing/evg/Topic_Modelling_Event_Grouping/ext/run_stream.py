"""Run the T3 FrameExtractor on the stream items (zone in_scope/review), normalise date/actors/locations, write store/run_stream/frames.parquet."""
import os, sys, json, pathlib
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4")
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from ext.predict import FrameExtractor
from norm.dates import normalise_date
from norm.actors import Actors
from norm.geo import Geo

D = pd.read_parquet(config.STORE / "run_stream/items_cls.parquet")
D = D[D.zone.isin(["in_scope", "review"])].reset_index(drop=True)
print("items", len(D), flush=True)
ex = FrameExtractor(config.STORE / (sys.argv[1] if len(sys.argv) > 1 else "ext_gliner/final"))
geo = Geo(); act = Actors(geo)
frames = []
for i in range(0, len(D), 32):
    b = D.iloc[i:i + 32]
    frames += ex.predict_batch(list(b.text), list(b.headline.fillna("")), list(b.event_summary.fillna("")))
rows = []
for r, f in zip(D.itertuples(), frames):
    hint = None
    for k in ("initiators", "targets"):
        for a in f[k]:
            cid, typ, iso = act.canonical(a["name"], a.get("location"))
            a["canonical_id"], a["actor_type"], a["country"] = cid, typ, iso
            a["geo"] = geo.geocode(a["location"], iso) if a.get("location") else None
    for l in f["locations"]:
        l["geo"] = geo.geocode(l["name"])
    f["date_norm"] = normalise_date(f["date"], anchor=r.published_date)
    rows.append({"item_uid": r.item_uid, "frame": json.dumps(f, default=str), "date_text": f["date"], "iso_start": f["date_norm"]["iso_start"], "iso_end": f["date_norm"]["iso_end"],
                 "date_granularity": f["date_norm"]["granularity"], "n_initiators": len(f["initiators"]), "n_targets": len(f["targets"]), "conf": f["conf"]})
out = pd.DataFrame(rows); out.to_parquet(config.STORE / "run_stream/frames.parquet", index=False)
print("wrote", len(out), "| with initiator", int((out.n_initiators > 0).sum()), "| with target", int((out.n_targets > 0).sum()), "| date resolved", int(out.iso_start.notna().sum()))
