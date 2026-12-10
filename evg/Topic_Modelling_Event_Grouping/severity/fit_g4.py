"""Fit per-domain severity weights on Gemma pairwise judgements (store/teacher_g4_pairs.parquet): drop order-inconsistent pairs, ties = half-wins,
5-fold CV per domain to pick the shrinkage strength n0, then fit on all consistent pairs -> store/severity_weights_bt.json. Report -> logs/sev_g4_fit.json."""
import os
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "4")
os.environ["SEVERITY_WEIGHTS"] = "default"                 # features/S for the 'old' comparison use the rubric
import sys, json, pathlib, time
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from severity import score as SC, factors as FA

P0 = pd.read_parquet(config.STORE / "teacher_g4_pairs.parquet")
print("pairs", len(P0), "| inconsistent dropped:", int((~P0.consistent).sum()), "| ties:", int((P0.winner == "tie").sum()))
P = SC.load_pairs(P0[P0.consistent].reset_index(drop=True))
items = pd.read_parquet(config.STORE / "items.parquet").set_index("item_uid")
need = sorted(set(P.a) | set(P.b)); infos = {}; t = time.time()
for u in need:
    infos[u] = FA.build_info(items.loc[u].to_dict())
print("evidence parsed for", len(infos), "items in", round(time.time() - t), "s", flush=True)
feats = {}
def feat(u, d):
    k = (u, d)
    if k not in feats:
        feats[k] = {n: v[0] for n, v in FA.factor_vector(infos[u], d).items()}
    return feats[k]

def acc(df, w, dom):
    names = list(FA.DEFAULT_WEIGHTS[dom]); ww = np.array([w[dom][k] for k in names]); n = 0; ok = 0
    for r in df.itertuples():
        if r.y == 0.5:
            continue
        d = (np.array([feat(r.a, dom)[k] for k in names]) - np.array([feat(r.b, dom)[k] for k in names])) @ ww
        n += 1; ok += (d > 0) == (r.y == 1.0)
    return ok, n

# S-based (current full scorer under rubric weights, certainty+floors included)
S = {}
for dom, g in P.groupby("domain"):
    for u in set(g.a) | set(g.b):
        S[(u, dom)] = SC.score_domain(infos[u], dom, weights=SC.load_weights("default"), cut=SC.DEFAULT_CUTS)["S"]
def acc_S(df, dom):
    n = ok = 0
    for r in df.itertuples():
        if r.y == 0.5 or S[(r.a, dom)] == S[(r.b, dom)]:
            continue
        n += 1; ok += (S[(r.a, dom)] > S[(r.b, dom)]) == (r.y == 1.0)
    return ok, n

N0 = [0, 50, 200, 1000]
rng = np.random.default_rng(0); cv = {n0: [0, 0] for n0 in N0}; cv_def = [0, 0]; cv_S = [0, 0]; per_dom = {}
for dom, g in P.groupby("domain"):
    g = g.sample(frac=1, random_state=0).reset_index(drop=True); folds = np.array_split(np.arange(len(g)), 5)
    pd_ = {n0: [0, 0] for n0 in N0}; pdef = [0, 0]
    for f in folds:
        te, tr = g.iloc[f], g.drop(g.index[f])
        for n0 in N0:
            w, _ = SC.fit_bt(tr, feat, n0=n0)
            o, n = acc(te, w, dom); pd_[n0][0] += o; pd_[n0][1] += n
        o, n = acc(te, {dom: FA.DEFAULT_WEIGHTS[dom]}, dom); pdef[0] += o; pdef[1] += n
    for n0 in N0:
        cv[n0][0] += pd_[n0][0]; cv[n0][1] += pd_[n0][1]
    cv_def[0] += pdef[0]; cv_def[1] += pdef[1]
    o, n = acc_S(g, dom); cv_S[0] += o; cv_S[1] += n
    per_dom[dom] = {"n_pairs": len(g), "rubric_acc": round(pdef[0] / pdef[1], 3), **{f"bt_n0={n0}_acc": round(pd_[n0][0] / pd_[n0][1], 3) for n0 in N0}, "S_acc_insample": round(o / n, 3)}
res = {"n_pairs_used": len(P), "n_ties": int((P.y == 0.5).sum()), "cv_folds": 5, "cv_accuracy_non_tie": {"rubric_weights": round(cv_def[0] / cv_def[1], 4), **{f"bt n0={n0}": round(cv[n0][0] / cv[n0][1], 4) for n0 in N0}},
       "full_S_rubric_accuracy_not_cv": round(cv_S[0] / cv_S[1], 4), "per_domain_cv": per_dom}
best_cv = max(N0, key=lambda n0: cv[n0][0] / cv[n0][1]); best = int(os.environ.get("FORCE_N0", best_cv)); res["cv_best_n0"] = best_cv; res["chosen_n0"] = best
w_final, diag = SC.fit_bt(P, feat, n0=best)
(config.STORE / "severity_weights_bt.json").write_text(json.dumps(w_final, indent=1))
res["diagnostics"] = diag
res["biggest_weight_changes"] = {d: sorted(((k, round(w_final[d][k] - FA.DEFAULT_WEIGHTS[d][k], 3)) for k in w_final[d]), key=lambda kv: -abs(kv[1]))[:3] for d in w_final}
(config.LOGS / "sev_g4_fit.json").write_text(json.dumps(res, indent=1))
print(json.dumps({k: v for k, v in res.items() if k not in ("diagnostics",)}, indent=1))
