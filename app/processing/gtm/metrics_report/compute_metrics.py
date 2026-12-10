"""Read-only recomputation of the A0 (BGE-M3 frozen encoder + 5-seed linear heads) TEST metrics, used by the Word report.

Inputs (never modified):
  TM_Data/imbalance/cache/phase_b/data.npz        BGE-M3 vectors X, labels y_cat, split (0 train / 1 validation / 2 test)
  TM_Data/imbalance/A0_production/assets/*        the 5 heads (byte-identical to GDELT_Topic_Metrics_Pipeline/assets/heads) + taxonomy
  .../benchmark/final_v7/PREDICTIONS_TEST/A0_base.npz   stored per-seed TEST predictions of the published benchmark
  .../benchmark/final_v7/FINAL_TEST_METRICS.csv   published numbers, used as a cross-check
Output: metrics_report/metrics.json
Run: uv run --with numpy --with safetensors python compute_metrics.py
Definitions: single-label multiclass, so micro-precision = micro-recall = micro-F1 = accuracy. Macro = unweighted mean over classes
(a class with no predictions has precision 0). Weighted = support-weighted mean. Labels are legacy labels, not human-verified."""
import csv
import json
from pathlib import Path

import numpy as np
from safetensors.numpy import load_file

ROOT = Path("/data/Sharan/Conflict_Folder")
IMB = ROOT / "TM_Data" / "imbalance"
BM = IMB / "artifacts" / "benchmark" / "final_v7"
OUT = ROOT / "GDELT_Topic_Metrics_Pipeline" / "metrics_report" / "metrics.json"

d = np.load(IMB / "cache" / "phase_b" / "data.npz", allow_pickle=True)
cats = [str(c) for c in d["cats"]]
split, y_cat, X = d["split"], d["y_cat"].astype(int), d["X"]
tax = json.load(open(IMB / "A0_production" / "assets" / "taxonomy_v41.json"))["nodes"]
topics = sorted({tax[c]["parent"] for c in cats})
domains = sorted({tax[t]["parent"] for t in topics})
cat_topic = np.array([topics.index(tax[c]["parent"]) for c in cats])
topic_dom = np.array([domains.index(tax[t]["parent"]) for t in topics])
cat_dom = topic_dom[cat_topic]
name = lambda i: tax[i]["name"]


def prf(y, p, n):
    """per-class precision / recall / F1 / support, and micro / macro / weighted aggregates"""
    cm = np.zeros((n, n), dtype=np.int64)
    np.add.at(cm, (y, p), 1)
    tp = np.diag(cm).astype(float)
    sup = cm.sum(1).astype(float)
    pred = cm.sum(0).astype(float)
    pr = np.divide(tp, pred, out=np.zeros(n), where=pred > 0)
    rc = np.divide(tp, sup, out=np.zeros(n), where=sup > 0)
    f1 = np.divide(2 * pr * rc, pr + rc, out=np.zeros(n), where=(pr + rc) > 0)
    m = sup > 0
    w = sup / sup.sum()
    acc = float(tp.sum() / sup.sum())
    return dict(accuracy=acc, micro_precision=acc, micro_recall=acc, micro_f1=acc,
                macro_precision=float(pr[m].mean()), macro_recall=float(rc[m].mean()), macro_f1=float(f1[m].mean()),
                weighted_precision=float((pr * w).sum()), weighted_recall=float((rc * w).sum()), weighted_f1=float((f1 * w).sum()),
                classes=int(m.sum())), pr, rc, f1, sup, cm


def agg(y, p, n):
    return prf(y, p, n)[0]


tr, va, te = (split == k for k in (0, 1, 2))
ytest = y_cat[te]
res = {"meta": {"train": int(tr.sum()), "validation": int(va.sum()), "test": int(te.sum()), "total": int(len(split)),
                "categories": len(cats), "topics": len(topics), "domains": len(domains), "embedding_dim": int(X.shape[1])}}

# ---- training-data quantity
def dist(mask):
    yc = y_cat[mask]
    return yc, cat_topic[yc], cat_dom[yc]
rows = {}
for nm, mk in (("train", tr), ("validation", va), ("test", te)):
    yc, yt, yd = dist(mk)
    rows[nm] = dict(category=np.bincount(yc, minlength=len(cats)).tolist(), topic=np.bincount(yt, minlength=len(topics)).tolist(),
                    domain=np.bincount(yd, minlength=len(domains)).tolist())
ct = np.array(rows["train"]["category"])
res["data"] = {"by_split": rows, "domains": domains, "domain_names": [name(x) for x in domains], "topics": topics, "topic_names": [name(x) for x in topics],
               "categories": cats, "category_names": [name(c) for c in cats], "real_unique": d["real_unique"].tolist(),
               "train_category_min": int(ct.min()), "train_category_median": float(np.median(ct)), "train_category_max": int(ct.max()),
               "train_category_min_id": cats[int(ct.argmin())], "train_category_max_id": cats[int(ct.argmax())],
               "categories_under_100_train": int((ct < 100).sum()), "categories_under_200_train": int((ct < 200).sum()),
               "n_review_rows": int(d["review"].sum())}

# ---- per-seed stored predictions (published benchmark), re-scored here
P = np.load(BM / "PREDICTIONS_TEST" / "A0_base.npz", allow_pickle=True)
assert np.array_equal(P["test_idx"], np.where(te)[0])
seeds = {"category": [], "topic_derived": [], "topic_direct": [], "domain_derived": [], "domain_direct": []}
for s in range(P["pred_category"].shape[0]):
    pc = P["pred_category"][s]
    seeds["category"].append(agg(ytest, pc, len(cats)))
    seeds["topic_derived"].append(agg(cat_topic[ytest], cat_topic[pc], len(topics)))
    seeds["topic_direct"].append(agg(cat_topic[ytest], P["pred_topic"][s], len(topics)))
    seeds["domain_derived"].append(agg(cat_dom[ytest], cat_dom[pc], len(domains)))
    seeds["domain_direct"].append(agg(cat_dom[ytest], P["pred_domain"][s], len(domains)))
mean = lambda L: {k: float(np.mean([x[k] for x in L])) for k in L[0] if k != "classes"}
sd = lambda L: {k: float(np.std([x[k] for x in L])) for k in L[0] if k != "classes"}
res["per_seed_mean"] = {k: mean(v) for k, v in seeds.items()}
res["per_seed_std"] = {k: sd(v) for k, v in seeds.items()}
res["per_seed_each"] = {k: v for k, v in seeds.items() if k in ("category", "topic_derived")}
pub = {}
for r in csv.DictReader(open(BM / "FINAL_TEST_METRICS.csv")):
    if r["system_variant"] == "A0 base":
        pub[r["metric"]] = dict(value=float(r["value"]), lo=float(r["ci95_lo"]), hi=float(r["ci95_hi"]))
res["published_A0_base"] = pub
chk = {"accuracy": res["per_seed_mean"]["category"]["accuracy"], "macro_f1": res["per_seed_mean"]["category"]["macro_f1"],
       "macro_precision": res["per_seed_mean"]["category"]["macro_precision"], "macro_recall": res["per_seed_mean"]["category"]["macro_recall"],
       "topic_accuracy": res["per_seed_mean"]["topic_direct"]["accuracy"], "topic_macro_f1": res["per_seed_mean"]["topic_direct"]["macro_f1"],
       "domain_accuracy": res["per_seed_mean"]["domain_direct"]["accuracy"], "topic_accuracy_derived_from_category": res["per_seed_mean"]["topic_derived"]["accuracy"],
       "domain_accuracy_derived_from_category": res["per_seed_mean"]["domain_derived"]["accuracy"]}
res["crosscheck_vs_published"] = {k: dict(recomputed=v, published=pub[k]["value"], abs_diff=abs(v - pub[k]["value"])) for k, v in chk.items()}

# ---- production ensemble (mean of the 5 seed softmaxes), decode = category argmax, topic/domain = parents
Xt = X[te].astype(np.float32)
def softmax(z):
    z = z - z.max(1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(1, keepdims=True)
PC = np.zeros((Xt.shape[0], len(cats)), dtype=np.float64)
for s in (42, 43, 44, 45, 46):
    w = load_file(str(IMB / "A0_production" / "assets" / "heads" / f"A0_s{s}_heads_all_tiers.safetensors"))
    z = ((Xt - w["category.mu"]) / w["category.sd"]) @ w["category.weight"].T + w["category.bias"]
    PC += softmax(z.astype(np.float64))
PC /= 5
pc = PC.argmax(1)
tmass = np.zeros((Xt.shape[0], len(topics)))
for j in range(len(cats)):
    tmass[:, cat_topic[j]] += PC[:, j]
ens = {"category": prf(ytest, pc, len(cats)), "topic": prf(cat_topic[ytest], cat_topic[pc], len(topics)), "domain": prf(cat_dom[ytest], cat_dom[pc], len(domains))}
res["ensemble"] = {k: v[0] for k, v in ens.items()}
res["ensemble_agreement_with_per_seed_category_acc"] = float(np.mean([(P["pred_category"][s] == pc).mean() for s in range(5)]))
def table(t, ids, names):
    _, pr, rc, f1, sup, _cm = t
    return [dict(id=ids[i], name=names[i], precision=float(pr[i]), recall=float(rc[i]), f1=float(f1[i]), support=int(sup[i])) for i in range(len(ids))]
res["per_topic"] = table(ens["topic"], topics, [name(x) for x in topics])
res["per_domain"] = table(ens["domain"], domains, [name(x) for x in domains])
res["per_category"] = table(ens["category"], cats, [name(c) for c in cats])
for r_, k in zip(res["per_topic"], range(len(topics))):
    r_["train"] = rows["train"]["topic"][k]
for r_, k in zip(res["per_domain"], range(len(domains))):
    r_["train"] = rows["train"]["domain"][k]
for r_, k in zip(res["per_category"], range(len(cats))):
    r_["train"] = rows["train"]["category"][k]

# ---- confidence floor on topic mass (production derived topic)
tp = tmass.argmax(1)
tm = tmass.max(1)
yt = cat_topic[ytest]
curve = []
for tau in (0.0, 0.3, 0.4, 0.5, 0.6, 0.65, 0.7, 0.8, 0.9):
    k = tm >= tau
    a = agg(yt[k], tp[k], len(topics))
    curve.append(dict(tau=tau, coverage=float(k.mean()), accuracy=a["accuracy"], macro_f1=a["macro_f1"], macro_precision=a["macro_precision"], macro_recall=a["macro_recall"]))
res["topic_mass_floor_test"] = curve
res["topic_by_mass_vs_by_category_parent_agreement"] = float((tp == cat_topic[pc]).mean())

# ---- top topic confusions (production derived topic)
cm = ens["topic"][5]
off = [(int(cm[i, j]), i, j) for i in range(len(topics)) for j in range(len(topics)) if i != j and cm[i, j] > 0]
off.sort(reverse=True)
res["top_topic_confusions"] = [dict(count=c, true=topics[i], true_name=name(topics[i]), pred=topics[j], pred_name=name(topics[j]),
                                    share_of_true=float(c / cm[i].sum())) for c, i, j in off[:12]]
res["errors"] = {"topic_errors": int((tp != yt).sum()) if False else int((cat_topic[pc] != yt).sum()), "n": int(len(yt))}

# ---- other published architectures (same TEST, 5-seed means), for context
arch = {}
for r in csv.DictReader(open(BM / "FINAL_TEST_METRICS.csv")):
    if r["metric"] in ("accuracy", "macro_f1", "macro_precision", "macro_recall") and r["variant"] == "BASE":
        arch.setdefault(r["system"], {})[r["metric"]] = float(r["value"])
res["architectures_category_test"] = arch
OUT.write_text(json.dumps(res, indent=1))
print("ok", OUT)
for k, v in res["crosscheck_vs_published"].items():
    print(f"{k:40s} recomputed {v['recomputed']:.4f} published {v['published']:.4f} diff {v['abs_diff']:.5f}")
for k, v in res["ensemble"].items():
    print(k, {a: round(b, 4) for a, b in v.items() if a != "classes"})
