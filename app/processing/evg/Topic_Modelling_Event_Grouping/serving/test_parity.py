"""Parity check: every remote endpoint vs the same model run locally (needs the model server up and the weights on this machine).
  MODEL_SERVER_URL=http://127.0.0.1:8400 MODEL_SERVER_KEY=... python -m serving.test_parity [--only seg,embed,frames,dyn,rerank] [-n 12]
Exit code 1 if any check fails. Local models are loaded one after another and freed in between."""
import os, sys, json, argparse, pathlib, gc
os.environ["MODEL_BACKEND"] = "local"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd, torch
import config
from serving import client

ap = argparse.ArgumentParser(); ap.add_argument("--only", default="seg,embed,frames,dyn,rerank"); ap.add_argument("-n", type=int, default=12)
a = ap.parse_args(); only = a.only.split(",")
A = pd.read_parquet(config.STORE / "stream_articles.parquet").head(a.n)
I = pd.read_parquet(config.STORE / "run_stream/items_enriched.parquet"); I = I[I.zone != "auto_d00"].head(a.n).reset_index(drop=True)
fails = []


def check(name, ok, msg=""):
    print(("PASS " if ok else "FAIL ") + name + (" - " + msg if msg else ""), flush=True)
    if not ok:
        fails.append(name)


def free():
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


print("server:", client.health())
if "embed" in only:
    from cls.embed import embed, item_text
    texts = [item_text(r) for r in I.to_dict("records")]
    for ml in (1536, 192):
        loc = embed(texts, max_len=ml).astype(np.float32); rem = client.embed(texts, max_len=ml).astype(np.float32)
        cos = (loc * rem).sum(1)
        check(f"embed max_len={ml}", rem.shape == loc.shape and cos.min() > 0.999, f"n={len(texts)} min cosine {cos.min():.5f}")
    free()
if "seg" in only:
    from seg.predict import Segmenter, prepare_units
    seg = Segmenter(device="cuda"); rseg = client.RemoteSegmenter()
    U = [prepare_units(t)[1] for t in A.text]; U = [u for u in U if u]
    loc = seg.predict_many(U); rem = rseg.predict_many(U)
    same = [[tuple(map(tuple, i["ranges"])) for i in l["items"]] == [tuple(map(tuple, i["ranges"])) for i in r["items"]] for l, r in zip(loc, rem)]
    dp = max(float(np.abs(np.array(l["p_news"]) - np.array(r["p_news"])).max()) for l, r in zip(loc, rem))
    check("segment", all(same) and dp < 1e-3, f"{sum(same)}/{len(same)} articles identical items, max |dp_news| {dp:.2e}")
    del seg; free()
if "frames" in only:
    from ext.predict import FrameExtractor
    fx = FrameExtractor(); rfx = client.RemoteFrameExtractor()
    loc = [fx.predict(r.text, r.headline, r.event_summary) for r in I.itertuples()]
    rem = rfx.predict_batch(list(I.text), list(I.headline), list(I.event_summary))
    def key(f):
        return json.dumps({k: [(x["name"], x.get("location")) for x in f.get(k, [])] if k in ("initiators", "targets") else f.get(k) for k in ("initiators", "targets", "date")}, sort_keys=True, default=str)
    same = [key(l) == key(r) for l, r in zip(loc, rem)]
    check("frames", sum(same) >= len(same) - 1, f"{sum(same)}/{len(same)} identical actors/dates (batch padding may flip a borderline span)")
    del fx; free()
if "dyn" in only:
    from norm import dynamic as DY
    doms = [[d] for d in I.primary_domain]
    loc = DY.extract(list(I.text), doms); rem = client.dynamic_entities(list(I.text), doms)
    k = lambda x: sorted((e["type"], e["text"].lower()) for e in x)
    same = [k(l) == k(r) for l, r in zip(loc, rem)]
    check("dynamic-entities", all(same), f"{sum(same)}/{len(same)} items identical entity sets ({sum(len(x) for x in loc)} entities)")
    free()
if "rerank" in only:
    from group.rerank import rerank_pairs
    pr = [(f"a{i}", I.headline[i] + ". " + I.event_summary[i], f"b{i}", I.headline[(i + 1) % len(I)] + ". " + I.event_summary[(i + 1) % len(I)]) for i in range(len(I))]
    loc = rerank_pairs(pr, use_cache=False); rem = client.rerank([(p[1], p[3]) for p in pr])
    check("rerank", float(np.abs(loc - rem).max()) < 5e-3, f"max |diff| {float(np.abs(loc - rem).max()):.2e}")
    free()
print("\nALL PASS" if not fails else "\nFAILED: " + ", ".join(fails))
sys.exit(1 if fails else 0)
