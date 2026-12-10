"""Same-event pair scorer. Three modes (best available is used):
  'lgbm'  : LightGBM trained on Gemma same-event labels (store/teacher_g2_pairs.parquet from teacher/g2_pairs.py: id_a, id_b, same_event) when >= 300 labelled pairs with >= 30 positives exist
  'logit' : L2 logistic regression on the same features when >= 40 Gemma labels with >= 15 positives exist
  'rule'  : hand-set logistic over the features (UNCALIBRATED; used until Gemma labels exist; calibrate tau with the spot check)
A 'weak' LightGBM (labels from disjoint views) is available via fit_weak() but is never the default: it only distils the weak rule."""
import pathlib
import json, pathlib, sys
import numpy as np, pandas as pd
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
from group.features import FEATS

MODEL_PATH = config.STORE / "group_scorer.json"


def _sig(z):
    return 1.0 / (1.0 + np.exp(-z))


def rule_score(F):
    """hand-set logistic: reranker and headline/summary cosine dominate; actor/place agreement adds, contradicting casualty counts / far apart places subtract."""
    f = F.fillna({"rerank": 0.5, "cas_compat": 1.0, "actor_jacc": 0.0, "init_jacc": 0.0, "targ_jacc": 0.0, "cross_jacc": 0.0, "country_jacc": 0.0, "same_admin": 0.0, "dom_jacc": 0.0})
    z = -6.0 + 14.0 * (f.cos_hs - 0.55) + 4.0 * (f.rerank - 0.5) + 1.8 * f.actor_jacc + 1.0 * f.init_jacc + 0.8 * f.country_jacc + 0.7 * f.same_admin
    z = z - 2.5 * (f.cas_compat < 0.5) - 1.0 * (f.geo_km.fillna(0) > 500) - 0.5 * f.fillna({"gap_days": 0}).gap_days - 0.3 * f.same_source
    return _sig(z.values)


class Scorer:
    def __init__(self, mode="rule", model=None, tau=0.5):
        self.mode, self.model, self.tau = mode, model, tau

    @staticmethod
    def fit_from_labels(F, y, id_cols=None):
        y = np.asarray(y).astype(int)
        if len(y) >= 300 and y.sum() >= 30 and y.min() != y.max():
            import lightgbm as lgb
            m = lgb.LGBMClassifier(n_estimators=200, learning_rate=0.05, num_leaves=15, min_child_samples=10, subsample=0.8, colsample_bytree=0.8, n_jobs=4, verbose=-1)
            m.fit(F[FEATS], y)
            return Scorer("lgbm", m)
        if len(y) >= 40 and y.sum() >= 15 and y.min() != y.max():
            from sklearn.linear_model import LogisticRegression
            X = F[FEATS].fillna(F[FEATS].median()).fillna(0)
            mu, sd = X.mean(), X.std().replace(0, 1)
            m = LogisticRegression(C=0.3, max_iter=2000).fit((X - mu) / sd, y)
            return Scorer("logit", {"m": m, "mu": mu, "sd": sd, "med": F[FEATS].median()})
        return Scorer("rule")

    def predict(self, F):
        if self.mode == "rule":
            return rule_score(F)
        if self.mode == "lgbm":
            return self.model.predict_proba(F[FEATS])[:, 1]
        X = F[FEATS].fillna(self.model["med"]).fillna(0)
        return self.model["m"].predict_proba((X - self.model["mu"]) / self.model["sd"])[:, 1]


def fit_weak(F):
    """WEAK supervision, for comparison only: positives = cos_hs >= .90 & gap_days <= 1 & shared actor; negatives = gap_days >= 3 or no shared domain or cos_hs < .65.
    Trained WITHOUT the label-defining features (cos_hs, gap_days, actor_jacc, init_jacc, targ_jacc) so it learns from the disjoint view (reranker, text cosine, geo, casualties...)."""
    pos = (F.cos_hs >= 0.90) & (F.gap_days.fillna(9) <= 1) & (F.actor_jacc.fillna(0) > 0)
    neg = (F.gap_days.fillna(0) >= 3) | (F.cos_hs < 0.65)
    m = pos | neg
    use = [f for f in FEATS if f not in ("cos_hs", "gap_days", "actor_jacc", "init_jacc", "targ_jacc", "pub_gap")]
    import lightgbm as lgb
    clf = lgb.LGBMClassifier(n_estimators=120, learning_rate=0.05, num_leaves=7, min_child_samples=10, n_jobs=4, verbose=-1).fit(F.loc[m, use], pos[m].astype(int))
    return clf, use, int(pos.sum()), int(neg.sum())


def load_g2_labels(uid_to_idx=None):
    """Gemma G2 labels if present -> DataFrame(id_a, id_b, same_event) (rows with an answer only)."""
    p = pathlib.Path(__import__("os").environ.get("G2_LABELS", config.STORE / "teacher_g2_pairs.parquet"))
    if not p.exists():
        return None
    g = pd.read_parquet(p, columns=["id_a", "id_b", "same_event"]).dropna(subset=["same_event"])
    return g if len(g) else None
