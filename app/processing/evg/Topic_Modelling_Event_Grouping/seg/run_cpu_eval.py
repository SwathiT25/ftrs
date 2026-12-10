"""CPU scoring + threshold tuning (dev) + held-out report; saves tuned thresholds to store/seg_model/config.json."""
import os
os.environ["OMP_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"] = "4"; os.environ["TOKENIZERS_PARALLELISM"] = "false"
import json, sys, pathlib, numpy as np, torch
torch.set_num_threads(4)
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from seg import common as C
from seg.predict import Segmenter
seg = Segmenter(device=os.environ.get("SEG_DEVICE", "cpu")); print("device", seg.device, flush=True)
D = {}
for s in ("dev", "heldout"):
    ref, A = C.load_refs(s); units = {r.article_id: json.loads(r.units) for r in A.itertuples()}; ids = list(units)
    P = [seg.probs([units[a]], token_budget=9000)[0] for a in ids]
    D[s] = (ref, units, ids, dict(zip(ids, P))); print(s, "probs done", flush=True)
def run(s, lt, subset=None):
    ref, units, ids, P = D[s]; pred, rr, conf = {}, {}, {}
    for a in ids:
        if subset and not subset(a): continue
        r = seg.finish(units[a], *P[a], 0.5, lt); pred[a] = r["items"]; rr[a] = ref[a]; conf[a] = r["article_confidence"]
    return C.score(pred, rr), conf
best = None
for lt in np.round(np.arange(0.2, 0.96, 0.05), 2):
    m, _ = run("dev", lt); print("dev", lt, m["count_match"], m["boundary_f1"], m["oversplit_rate(ref_n==1)"])
    obj = m["count_match"] + m["boundary_f1"] - 2 * (m["oversplit_rate(ref_n==1)"] or 0)
    if best is None or obj > best[0] + 1e-9: best = (obj, [lt])
    elif abs(obj - best[0]) <= 1e-9: best[1].append(lt)
lt = float(np.median(best[1])); print("plateau", best[1], "-> link_thr", lt)
res = {"link_thr": lt, "plateau": best[1]}
for s in ("dev", "heldout"):
    res[s] = run(s, lt)[0]; res[s + "_gemma"] = C.score(C.gemma_items(s), D[s][0])
res["dev_no_controls"] = run("dev", lt, lambda a: not str(a).startswith("ctrl"))[0]
for ct in (0.1, 0.2, 0.3, 0.5):
    tot = low = wrong = caught = 0
    for s in ("dev", "heldout"):
        _, conf = run(s, lt); ref, units, ids, P = D[s]
        for a in ids:
            r = seg.finish(units[a], *P[a], 0.5, lt)
            bad = len(r["items"]) != len(ref[a]) or C.f1_boundaries(C.starts(r["items"]), C.starts(ref[a])) < 1
            tot += 1; low += conf[a] < ct; wrong += bad; caught += bad and conf[a] < ct
    res[f"routing_conf{ct}"] = {"routed_frac": round(low / tot, 3), "errors_caught": f"{caught}/{wrong}"}
print(json.dumps(res, indent=1)); json.dump(res, open(config.STORE / "seg_eval.json", "w"), indent=1)
cfg = json.load(open(config.STORE / "seg_model/config.json")); cfg.update(link_thr=lt, conf_thr=0.2, tuned_on="dev"); json.dump(cfg, open(config.STORE / "seg_model/config.json", "w"), indent=1)
