"""Score the T1 segmenter on dev (tune link threshold) and held-out (final), against the Claude blind references (eval/refs.py), next to Gemma's own scores.
Gate: count match >= 0.95, boundary F1 >= 0.95, over-split <= 0.023 (Gemma held-out: 0.963 / 0.975 / 0.023). Also reports the low-confidence routing rate (articles to send to Gemma)."""
import os
for _k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "4")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
import json, sys, pathlib, itertools
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from seg import common as C
from seg.predict import Segmenter

seg = Segmenter()
data = {}
for s in ("dev", "heldout"):
    ref, A = C.load_refs(s)
    units = {r.article_id: json.loads(r.units) for r in A.itertuples()}
    ids = list(units)
    P = seg.probs([units[a] for a in ids])
    data[s] = {"ref": ref, "units": units, "ids": ids, "P": dict(zip(ids, P)), "gemma": C.gemma_items(s)}


def run(s, link_thr, news_thr=0.5, subset=None, conf_thr=None):
    d = data[s]; pred, ref, lows = {}, {}, 0
    for a in d["ids"]:
        if subset and not subset(a):
            continue
        pn, pl = d["P"][a]
        r = seg.finish(d["units"][a], pn, pl, news_thr, link_thr)
        pred[a] = r["items"]; ref[a] = d["ref"][a]
        lows += r["article_confidence"] < (conf_thr or 0)
    m = C.score(pred, ref); m["low_conf_frac"] = round(lows / max(len(ref), 1), 3)
    return m, pred


# 1) tune link threshold on dev (maximise count match + boundary F1, penalise over-split)
best = None
for lt in np.round(np.arange(0.2, 0.96, 0.05), 2):
    m, _ = run("dev", lt)
    obj = m["count_match"] + m["boundary_f1"] - 2 * (m["oversplit_rate(ref_n==1)"] or 0)
    print(f"dev link_thr={lt}: {m['count_match']} {m['boundary_f1']} oversplit={m['oversplit_rate(ref_n==1)']}")
    if best is None or obj > best[0] + 1e-9:
        best = (obj, lt)
lt = float(best[1])
print("chosen link_thr (tuned on dev):", lt)
# 2) confidence threshold: route articles with margin below conf_thr to Gemma; choose the smallest routing rate on dev that catches the errors
res = {"link_thr": lt}
for s in ("dev", "heldout"):
    m, pred = run(s, lt)
    res[s] = m
    res[s + "_gemma"] = C.score(data[s]["gemma"], data[s]["ref"])
ctrl = lambda a: str(a).startswith("ctrl")
m, _ = run("dev", lt, subset=lambda a: not ctrl(a)); res["dev_no_controls"] = m
m, _ = run("dev", lt, subset=ctrl); res["dev_controls_only"] = m
# routing: how many errors are in low-margin articles
errs = {}
for s in ("dev", "heldout"):
    d = data[s]
    for a in d["ids"]:
        pn, pl = d["P"][a]
        r = seg.finish(d["units"][a], pn, pl, 0.5, lt)
        ok = len(r["items"]) == len(d["ref"][a]) and C.f1_boundaries(C.starts(r["items"]), C.starts(d["ref"][a])) == 1.0
        errs[(s, a)] = (r["article_confidence"], ok)
for ct in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6):
    low = [(k, v) for k, v in errs.items() if v[0] < ct]
    wrong = [k for k, v in errs.items() if not v[1]]
    caught = sum(1 for k in wrong if errs[k][0] < ct)
    print(f"conf_thr={ct}: routes {len(low)/len(errs):.1%} of articles; catches {caught}/{len(wrong)} wrong articles")
    res[f"routing_conf{ct}"] = {"routed_frac": round(len(low) / len(errs), 3), "errors_caught": f"{caught}/{len(wrong)}"}
print(json.dumps(res, indent=1))
json.dump(res, open(config.STORE / "seg_eval.json", "w"), indent=1)
cfg = json.load(open(config.STORE / "seg_model/config.json")); cfg["link_thr"] = lt; cfg["tuned_on"] = "dev"
json.dump(cfg, open(config.STORE / "seg_model/config.json", "w"), indent=1)
