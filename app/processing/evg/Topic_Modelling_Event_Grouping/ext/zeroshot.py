"""Baseline pilot: GLiNER (clean M2 checkpoint t2_m2_s1) zero-shot on the dev reference with natural-language role labels and with the DEE type names."""
import os
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4")

import os, sys, json, pathlib, itertools
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import pandas as pd, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from gliner import GLiNER
from eval import frame_score as FS
from ext.assemble import assemble

CKPT = sys.argv[1] if len(sys.argv) > 1 else "/home/sherya/Sharan/Multi_model_Training/runs/t2_m2_s1/best"
model = GLiNER.from_pretrained(CKPT).cuda().eval(); model.config.max_len = 768
I = pd.read_parquet(config.STORE / "items.parquet"); D = I[(I.set == "dev") & I.frame.notna()].reset_index(drop=True)


def run(labels, lab_map, prefix, thr=0.2):
    texts, bs = [], []
    for r in D.itertuples():
        pre = (r.headline.strip() + ". " + r.event_summary.strip()).strip(". ") + "\n" if prefix else ""
        t = pre + r.text
        w = FS.__dict__  # noqa
        texts.append(t); bs.append(len(pre))
    out = model.batch_predict_entities(texts, labels, threshold=thr, batch_size=8)
    return out, bs


def score(out, bs, lab_map, labels, th):
    preds = {}
    for r, sp, b in zip(D.itertuples(), out, bs):
        preds[r.item_uid] = assemble(sp, b, *th, labels=labels, lab_map=lab_map)
    return FS.score_dev(preds), preds


for name, labels, lab_map in [("natural", ["initiator", "target", "location", "date"], {}),
                              ("dee", ["ACT_INITIATOR", "ACT_TARGET", "LOC_COUNTRY", "EVT_DATE"], {"ACT_INITIATOR": "initiator", "ACT_TARGET": "target", "LOC_COUNTRY": "location", "EVT_DATE": "date"})]:
    for prefix in (True, False):
        out, bs = run(labels, lab_map, prefix)
        best = None
        for th in itertools.product((0.3, 0.5, 0.7), (0.3, 0.5, 0.7), (0.3, 0.5, 0.7)):
            m, _ = score(out, bs, lab_map, ["initiator", "target", "location", "date"], th)
            tot = m["initiators"]["f1"] + m["targets"]["f1"] + m["date"]["f1"]
            if best is None or tot > best[0]:
                best = (tot, th, m)
        _, th, m = best
        print(f"[{name} prefix={prefix}] th(i,t,d)={th}  init F1 {m['initiators']['f1']} (P {m['initiators']['precision']} R {m['initiators']['recall']}) | target F1 {m['targets']['f1']} | date F1 {m['date']['f1']}", flush=True)
