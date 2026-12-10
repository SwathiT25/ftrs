"""T3 evaluation: dev frame F1 (Claude opus reference), grounding violations, held-out key-entity recall, ACLED date-split slice.
python ext/evaluate.py <gliner_ckpt_dir> [--cpu] [--linker] [--tune]"""
import os
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4")

import os, sys, json, itertools, pathlib, argparse, collections
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
torch.set_num_threads(4)
from gliner import GLiNER
from eval import frame_score as FS
from ext.assemble import assemble

ap = argparse.ArgumentParser(); ap.add_argument("ckpt"); ap.add_argument("--cpu", action="store_true"); ap.add_argument("--linker", action="store_true")
ap.add_argument("--tune", action="store_true"); ap.add_argument("--acled", type=int, default=500); ap.add_argument("--out", default="")
a = ap.parse_args()
dev = "cpu" if a.cpu else "cuda"
model = GLiNER.from_pretrained(a.ckpt).to(dev).eval(); model.config.max_len = 768
LAB = ["initiator", "target", "location", "date"]
I = pd.read_parquet(config.STORE / "items.parquet")


def spans_for(df, prefix):
    texts, starts = [], []
    for r in df.itertuples():
        pre = (r.headline.strip() + ". " + r.event_summary.strip()).strip(". ") + "\n" if prefix and (r.headline or r.event_summary) else ""
        texts.append(pre + r.text); starts.append(len(pre))
    return model.batch_predict_entities(texts, LAB, threshold=0.2, batch_size=4 if a.cpu else 8), starts


def frames(df, sp, st, th):
    return {r.item_uid: assemble(s, b, *th) for r, s, b in zip(df.itertuples(), sp, st)}


D = I[(I.set == "dev") & I.frame.notna()].reset_index(drop=True)
report = {"ckpt": a.ckpt}
best_cfg = None
for prefix in (True, False):
    sp, st = spans_for(D, prefix)
    grid = list(itertools.product((0.3, 0.4, 0.5, 0.6, 0.7), (0.3, 0.4, 0.5, 0.6, 0.7), (0.3, 0.4, 0.5, 0.6, 0.7))) if a.tune else [(0.5, 0.5, 0.5)]
    best = None
    for th in grid:
        m = FS.score_dev(frames(D, sp, st, th))
        tot = m["initiators"]["f1"] + m["targets"]["f1"] + m["date"]["f1"]
        if best is None or tot > best[0]:
            best = (tot, th, m)
    _, th, m = best
    fr = frames(D, sp, st, th)
    viol = sum(len(FS.grounding_violations(f, D.set_index("item_uid").loc[u, "text"])) for u, f in fr.items())
    report[f"dev_prefix={prefix}"] = {"th(i,t,d)": th, "initiators": m["initiators"], "targets": m["targets"], "date": m["date"], "init_loc": m["initiators_location"], "grounding_violations": viol}
    print(f"dev prefix={prefix} th={th}: init F1 {m['initiators']['f1']} (P {m['initiators']['precision']} R {m['initiators']['recall']}) | target F1 {m['targets']['f1']} (P {m['targets']['precision']} R {m['targets']['recall']}) | date F1 {m['date']['f1']} | violations {viol}", flush=True)
    if prefix:
        best_cfg = th
# held-out key-entity recall (no frame reference exists for the held-out set)
H = pd.read_parquet(config.STORE / "refs_heldout.parquet"); H = H[H.item_uid.notna()]
HI = I[(I.set == "heldout") & I.frame.notna()].set_index("item_uid")
sp, st = spans_for(HI.reset_index(), True)
fh = frames(HI.reset_index(), sp, st, best_cfg)
rec = collections.Counter(); gem = collections.Counter()
for r in H.itertuples():
    if r.item_uid not in fh:
        continue
    f = fh[r.item_uid]; g = json.loads(HI.loc[r.item_uid, "frame"])
    gd = {"date": (g.get("date") or {}).get("text") if g.get("date") else None, "initiators": g.get("initiators", []), "targets": g.get("targets", [])}
    for e in json.loads(r.key_entities):
        t = e["type"]
        for key, (typ, fn) in {"initiator": ("ACT_INITIATOR", lambda fr: [x["name"] for x in fr["initiators"]]), "target": ("ACT_TARGET", lambda fr: [x["name"] for x in fr["targets"]]),
                               "date": ("EVT_DATE", lambda fr: [fr["date"]] if fr["date"] else [])}.items():
            if t == typ:
                rec[(key, "n")] += 1; gem[(key, "n")] += 1
                rec[(key, "hit")] += any(FS.same_text(x, e["text"]) for x in fn(f))
                gem[(key, "hit")] += any(FS.same_text(x, e["text"]) for x in fn(gd))
report["heldout_key_entity_recall"] = {k: {"ours": round(rec[(k, "hit")] / rec[(k, "n")], 3), "gemma": round(gem[(k, "hit")] / gem[(k, "n")], 3), "n": rec[(k, "n")]} for k in ("initiator", "target", "date") if rec[(k, "n")]}
print("heldout key-entity recall:", json.dumps(report["heldout_key_entity_recall"]), flush=True)
# ACLED date-split slice (events after 2024-06-01; never in training)
rows = [json.loads(l) for l in open(config.STORE / "ext_acled_eval.jsonl")][:a.acled]
texts = [r["text"] for r in rows]
out = model.batch_predict_entities(texts, LAB, threshold=0.2, batch_size=4 if a.cpu else 8)
cnt = collections.Counter()
for r, s in zip(rows, out):
    f = assemble(s, 0, *best_cfg)
    for role, key in (("initiator", "initiators"), ("target", "targets")):
        if role not in r["labels_annotated"]:
            continue
        pn = [x["name"] for x in f[key]]; gold = r["gold"][role]
        tp = sum(any(FS.same_text(p, g) for g in gold) for p in pn); cnt[(role, "tp")] += tp; cnt[(role, "fp")] += len(pn) - tp
        cnt[(role, "fn")] += sum(not any(FS.same_text(p, g) for p in pn) for g in gold)
    if "date" in r["labels_annotated"]:
        g = r["gold"]["date"]; p = f["date"]
        cnt[("date", "tp")] += bool(p and g and any(FS.same_text(p, x) for x in g)); cnt[("date", "fp")] += bool(p and not any(FS.same_text(p, x) for x in g)); cnt[("date", "fn")] += bool(g and not (p and any(FS.same_text(p, x) for x in g)))
report["acled_slice"] = {k: FS.prf(cnt[(k, "tp")], cnt[(k, "fp")], cnt[(k, "fn")]) for k in ("initiator", "target", "date")}
report["acled_slice"]["n_rows"] = len(rows)
print("ACLED slice (annotated roles only; precision is a lower bound):", json.dumps(report["acled_slice"]), flush=True)
if a.out:
    pathlib.Path(a.out).write_text(json.dumps(report, indent=1)); json.dump({"th_i": best_cfg[0], "th_t": best_cfg[1], "th_d": best_cfg[2]}, open(config.STORE / "ext_thresholds.json", "w")) if a.tune else None
