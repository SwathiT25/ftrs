"""Routing study 2: cheap disagreement signals. No new Gemma calls (Gemma p1 samples for the 81 dev items are cached).
Committee = 3 students (v1 production, v2+role tuned, v2b+role). Per item, disagreement = number of actors (initiators+targets) proposed by some but not all students.
Policies (cost in Gemma calls per item):
  student_v1            0
  committee_vote        0     actor kept if >= 2 of 3 students propose it (role by majority)
  committee_route(f)    2f    route the f most-disagreeing items to Gemma p1x2 union
  gemma_one_sample      1     Gemma p1 T0 for every item
  gemma_two_samples     2     Gemma p1x2 union for every item
  gemma_disagree(v1)    1+f   Gemma sample 1 for every item; where it disagrees with v1, use the p1x2 union (needs a 2nd call)
python ext/route_study2.py [--device cuda] -> store/ext_route_study2.json"""
import os, sys, json, argparse, pathlib
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("HF_HUB_OFFLINE", "1")
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "teacher"))
import numpy as np, pandas as pd, torch
import config
from eval import frame_score as FS
from ext.predict import FrameExtractor
import g6_frames as G6
torch.set_num_threads(4)
S = config.STORE
STUDENTS = [("v1", dict(gliner_path=S / "ext_gliner/final", use_role=False), None),
            ("v2", dict(gliner_path=S / "ext_gliner_v2/final", role_path=S / "ext_role_cand"), {"th_i": 0.3, "th_t": 0.4, "th_link": 0.7}),
            ("v2b", dict(gliner_path=S / "ext_gliner_v2b/final", role_path=S / "ext_role_cand"), None)]


def names(fr, role):
    return [a["name"] for a in fr[role]]


def disagreement(frames):
    """actors (any role) proposed by some but not all students"""
    d = 0
    for role in ("initiators", "targets"):
        clusters = []
        for k, fr in enumerate(frames):
            for n in names(fr, role):
                c = next((c for c in clusters if any(FS.same_text(n, m) for m in c["n"])), None)
                if c is None:
                    c = {"n": [], "s": set()}; clusters.append(c)
                c["n"].append(n); c["s"].add(k)
        d += sum(1 for c in clusters if len(c["s"]) < len(frames))
    return d


def vote(frames, base):
    out = {"date": base.get("date"), "initiators": [], "targets": []}
    seen = {}
    for role in ("initiators", "targets"):
        clusters = []
        for k, fr in enumerate(frames):
            for a in fr[role]:
                c = next((c for c in clusters if FS.same_text(a["name"], c["a"][0]["name"])), None)
                if c is None:
                    c = {"a": [], "s": set()}; clusters.append(c)
                c["a"].append(a); c["s"].add(k)
        for c in clusters:
            if len(c["s"]) >= 2:
                out[role].append(max(c["a"], key=lambda a: a.get("score", 0)))
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--device", default="cuda"); a = ap.parse_args()
    I = pd.read_parquet(S / "items.parquet").set_index("item_uid")
    R = pd.read_parquet(S / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna() & R.item_uid.isin(I.index)].reset_index(drop=True)
    raw_g = json.load(open(S / "teacher_g6_qualify_raw.json")); R = R[R.item_uid.isin(raw_g)].reset_index(drop=True); X = I.loc[list(R.item_uid)]
    refs = [FS._ref(x) for x in R.opus_frame]
    fr = {}
    for name, kw, th in STUDENTS:
        fx = FrameExtractor(**kw, thresholds=th, device=a.device)
        raw = fx.raw_spans(list(X.text), list(X.headline.fillna("")), list(X.event_summary.fillna("")), batch_size=4)
        fr[name] = fx.frames_from_raw(raw, th); del fx; torch.cuda.empty_cache() if a.device == "cuda" else None
        print("students done:", name, flush=True)
    n = len(R); dates = [f.get("date") for f in fr["v1"]]
    mk = lambda m, i: {"date": dates[i], "initiators": m["initiators"], "targets": m["targets"]}
    g1 = [mk(G6.merge([[tuple(v) for v in raw_g[u]["p1"][0]]], 1), i) for i, u in enumerate(R.item_uid)]
    g2 = [mk(G6.merge([[tuple(v) for v in s] for s in raw_g[u]["p1"][:2]], 1), i) for i, u in enumerate(R.item_uid)]
    sc = lambda fl: (lambda ag: {"init_f1": ag["initiators"]["f1"], "targ_f1": ag["targets"]["f1"], "iloc": ag["initiators_location"]["recall_on_matched"], "tloc": ag["targets_location"]["recall_on_matched"]})(FS.aggregate([FS.score_pair(f, r) for f, r in zip(fl, refs)]))
    rep = {"n_items": n, "policies": []}
    add = lambda name, cost, fl, frac=None: (rep["policies"].append({"policy": name, "gemma_calls_per_item": round(cost, 2), "routed_frac": frac, **sc(fl)}), print(f"{name:34s} calls/item {cost:4.2f} routed {frac} | init {rep['policies'][-1]['init_f1']} targ {rep['policies'][-1]['targ_f1']} iloc {rep['policies'][-1]['iloc']} tloc {rep['policies'][-1]['tloc']}", flush=True))
    for nm in fr:
        add(f"student_{nm}", 0, fr[nm])
    add("committee_vote (>=2 of 3)", 0, [mk(vote([fr[s][i] for s in fr], fr["v1"][i]), i) for i in range(n)])
    dis = np.array([disagreement([fr[s][i] for s in fr]) for i in range(n)]); order = np.argsort(-dis, kind="stable")
    print("disagreement score: mean %.2f | items with 0: %d | max %d" % (dis.mean(), int((dis == 0).sum()), dis.max()), flush=True)
    for f in (.1, .2, .3, .4, .5, .75):
        k = int(round(f * n)); route = set(order[:k].tolist())
        add(f"committee_route f={f}", 2 * f, [g2[i] if i in route else fr["v1"][i] for i in range(n)], f)
        rnd = [sc([g2[i] if i in set(np.random.RandomState(s).permutation(n)[:k].tolist()) else fr["v1"][i] for i in range(n)]) for s in range(20)]
        rep["policies"][-1]["random_same_f"] = {m: round(float(np.mean([x[m] for x in rnd])), 3) for m in rnd[0]}
        print("   random at same f:", rep["policies"][-1]["random_same_f"], flush=True)
    add("gemma_one_sample (all items)", 1, g1)
    add("gemma_two_samples (all items)", 2, g2)
    dg = [i for i in range(n) if any(not (all(any(FS.same_text(x, y) for y in names(g1[i], r)) for x in names(fr["v1"][i], r)) and all(any(FS.same_text(x, y) for y in names(fr["v1"][i], r)) for x in names(g1[i], r))) for r in ("initiators", "targets"))]
    add("gemma_disagree_with_v1", 1 + len(dg) / n, [g2[i] if i in set(dg) else fr["v1"][i] for i in range(n)], round(len(dg) / n, 2))
    json.dump(rep, open(S / "ext_route_study2.json", "w"), indent=1); print("wrote", S / "ext_route_study2.json")


if __name__ == "__main__":
    main()
