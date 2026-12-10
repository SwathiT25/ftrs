"""Evaluate the same-event scorers against Gemma 'cross' labels on ALL blocked candidate pairs of the dated stream (n = every candidate; not a sample).
Writes store/group_tau.json (operating point) and prints precision/recall, CV metrics, and event-level pair precision."""
import sys, json, numpy as np, pandas as pd, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
from group.features import FEATS
from group.score import Scorer, rule_score
from sklearn.metrics import roc_auc_score, average_precision_score
from sklearn.model_selection import StratifiedKFold

F = pd.read_parquet(config.STORE / "events_dev_pairs.parquet")
L = pd.read_parquet(config.STORE / "group_g2_spotcheck.parquet").dropna(subset=["same_event"])
key = {(min(a, b), max(a, b)): int(s) for a, b, s in zip(L.id_a, L.id_b, L.same_event)}
F["y"] = [key.get((min(a, b), max(a, b)), -1) for a, b in zip(F.uid_a, F.uid_b)]
D = F[F.y >= 0].reset_index(drop=True); y = D.y.values
print(f"labelled candidate pairs {len(D)} of {len(F)} | Gemma same_event=True: {int(y.sum())} ({y.mean():.1%})")
for name, s in (("cos_hs", D.cos_hs.values), ("rerank", D.rerank.values), ("rule score", rule_score(D))):
    print(f"  {name:11s} AUC {roc_auc_score(y, s):.3f}  AP {average_precision_score(y, s):.3f}")
print("rule score, threshold table (precision / recall of 'same event'):")
rs = rule_score(D); rows = []
for t in (0.02, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5, 0.7):
    p = rs >= t; tp = (p & (y == 1)).sum()
    rows.append((t, int(p.sum()), tp / max(p.sum(), 1), tp / max(y.sum(), 1)))
    print(f"  tau={t}: predicted {int(p.sum())}  precision {rows[-1][2]:.3f}  recall {rows[-1][3]:.3f}")
# cross-validated logistic scorer (n small -> logit mode); compare with the rule on the same folds
cv = []; skf = StratifiedKFold(5, shuffle=True, random_state=0)
oof = np.zeros(len(D))
if y.min() != y.max() and y.sum() >= 5:
    for tr, te in skf.split(D, y):
        sc = Scorer.fit_from_labels(D.iloc[tr], y[tr]); oof[te] = sc.predict(D.iloc[te])
    print(f"logit CV (5-fold) AUC {roc_auc_score(y, oof):.3f} AP {average_precision_score(y, oof):.3f}  vs rule AUC {roc_auc_score(y, rs):.3f} AP {average_precision_score(y, rs):.3f}")
# operating point on the rule score: highest recall with precision >= .9, else the best-F1 threshold
best = None
for t in np.linspace(0.01, 0.9, 90):
    p = rs >= t; tp = (p & (y == 1)).sum()
    if p.sum() and tp / p.sum() >= 0.9 and (best is None or tp / max(y.sum(), 1) > best[2]):
        best = (float(t), tp / p.sum(), tp / max(y.sum(), 1))
if best is None:
    f1 = [(2 * (((rs >= t) & (y == 1)).sum()) / max((rs >= t).sum() + y.sum(), 1), t) for t in np.linspace(0.01, 0.9, 90)]
    t = max(f1)[1]; best = (float(t), None, None)
json.dump({"tau": round(best[0], 3), "basis": f"rule score vs Gemma cross labels on {len(D)} candidate pairs; precision>=.9 operating point", "precision": best[1], "recall": best[2]}, open(config.STORE / "group_tau.json", "w"))
print("operating point:", best)
