"""Gemma-routing study: send the least-confident items to Gemma, keep the student's frame for the rest; score the mix vs the opus dev frames.
No new Gemma calls: Gemma's p1x2 frames for the 81 dev items are cached in store/teacher_g6_qualify_raw.json. CPU only (4 threads).
Student confidence per item = mean actor score (frame['conf']; 0 when no actor was found). Compared with random routing (mean of 20 draws).
python ext/route_study.py [--device cpu]  -> store/ext_route_study.json
Cost model: each routed item = 2 Gemma calls (p1 at T0 and T0.5)."""
import os, sys, json, argparse, pathlib
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("HF_HUB_OFFLINE", "1")
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "teacher"))
import numpy as np, pandas as pd, torch
import config
from eval import frame_score as FS
from ext.predict import FrameExtractor
import g6_frames as G6
torch.set_num_threads(4)


def students(device):
    S = config.STORE
    yield "v1_production", dict(gliner_path=S / "ext_gliner/final", use_role=False, device=device), None
    yield "v2_role_tuned", dict(gliner_path=S / "ext_gliner_v2/final", role_path=S / "ext_role_cand", device=device), {"th_i": 0.3, "th_t": 0.4, "th_link": 0.7}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--device", default="cpu"); a = ap.parse_args()
    I = pd.read_parquet(config.STORE / "items.parquet").set_index("item_uid")
    R = pd.read_parquet(config.STORE / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna() & R.item_uid.isin(I.index)].reset_index(drop=True)
    raw_g = json.load(open(config.STORE / "teacher_g6_qualify_raw.json"))
    R = R[R.item_uid.isin(raw_g)].reset_index(drop=True); S = I.loc[list(R.item_uid)]
    refs = [FS._ref(x) for x in R.opus_frame]
    gem = {u: G6.merge([[tuple(v) for v in s] for s in raw_g[u]["p1"][:2]], 1) for u in R.item_uid}
    rep = {"n_items": len(R)}
    for name, kw, th in students(a.device):
        fx = FrameExtractor(**kw, thresholds=th)
        raw = fx.raw_spans(list(S.text), list(S.headline.fillna("")), list(S.event_summary.fillna("")), batch_size=4)
        fr = fx.frames_from_raw(raw, th)
        conf = np.array([f["conf"] if (f["initiators"] or f["targets"]) else 0.0 for f in fr])
        gfr = [{"date": f.get("date"), "initiators": gem[u]["initiators"], "targets": gem[u]["targets"]} for f, u in zip(fr, R.item_uid)]
        order = np.argsort(conf, kind="stable")                          # least confident first
        def actor_sets(f):
            return {role: [a["name"] for a in f[role]] for role in ("initiators", "targets")}
        g1 = {u: G6.merge([[tuple(v) for v in raw_g[u]["p1"][0]]], 1) for u in R.item_uid}       # Gemma sample 1 (T0): one call per routed item
        def disagree(f, g):
            a, b = actor_sets(f), actor_sets(g)
            return sum(1 for role in ("initiators", "targets") for x in a[role] if not any(FS.same_text(x, y) for y in b[role])) + \
                   sum(1 for role in ("initiators", "targets") for y in b[role] if not any(FS.same_text(x, y) for x in a[role]))
        dis = np.array([disagree(f, g1[u]) for f, u in zip(fr, R.item_uid)])
        dis_route = [i for i in range(len(fr)) if dis[i] > 0]
        def score(route_idx):
            route = set(route_idx); mix = [gfr[i] if i in route else fr[i] for i in range(len(fr))]
            ag = FS.aggregate([FS.score_pair(m, r) for m, r in zip(mix, refs)])
            return {"init_f1": ag["initiators"]["f1"], "targ_f1": ag["targets"]["f1"], "iloc_recall": ag["initiators_location"]["recall_on_matched"], "tloc_recall": ag["targets_location"]["recall_on_matched"]}
        rows = []
        for frac in (0, .1, .2, .3, .4, .5, .75, 1.0):
            k = int(round(frac * len(fr))); conf_route = score(order[:k])
            rnd = [score(np.random.RandomState(s).permutation(len(fr))[:k]) for s in range(20)] if 0 < frac < 1 else [conf_route]
            rows.append({"routed_frac": frac, "n_routed": k, "gemma_calls_per_1000_items": int(2000 * frac), "by_confidence": conf_route,
                         "random_mean": {m: round(float(np.mean([x[m] for x in rnd])), 3) for m in conf_route}})
            print(name, f"{frac:4.2f} routed {k:3d}", "| by conf: init %.3f targ %.3f iloc %.2f tloc %.2f" % tuple(conf_route[m] for m in ("init_f1", "targ_f1", "iloc_recall", "tloc_recall")),
                  "| random: init %.3f targ %.3f" % (rows[-1]["random_mean"]["init_f1"], rows[-1]["random_mean"]["targ_f1"]), flush=True)
        pol = {"disagree_n_routed": len(dis_route), "disagree_frac": round(len(dis_route) / len(fr), 3), "disagree_route_gemma2": score(dis_route),
               "disagree_route_gemma1": None}
        mix1 = [ {"date": f.get("date"), "initiators": g1[u]["initiators"], "targets": g1[u]["targets"]} if i in set(dis_route) else f for i, (f, u) in enumerate(zip(fr, R.item_uid))]
        ag = FS.aggregate([FS.score_pair(m, r) for m, r in zip(mix1, refs)]); pol["disagree_route_gemma1"] = {"init_f1": ag["initiators"]["f1"], "targ_f1": ag["targets"]["f1"]}
        allg1 = [{"date": f.get("date"), "initiators": g1[u]["initiators"], "targets": g1[u]["targets"]} for f, u in zip(fr, R.item_uid)]
        ag1 = FS.aggregate([FS.score_pair(m, r) for m, r in zip(allg1, refs)]); pol["gemma_sample1_all_items"] = {"init_f1": ag1["initiators"]["f1"], "targ_f1": ag1["targets"]["f1"]}
        print(name, "| disagreement routing:", json.dumps(pol), flush=True)
        rep[name + "_policies"] = pol
        rep[name] = rows
        json.dump(rep, open(config.STORE / "ext_route_study.json", "w"), indent=1)
        del fx
    print("wrote", config.STORE / "ext_route_study.json")


if __name__ == "__main__":
    main()
