"""Blocking study: how many real same-event pairs does the pipeline's candidate generation (hard 1-day date-gap rule) find, and what happens to the production rule score if the gap is relaxed?
Replicates the stream run of group/run_daily.py (same Prep / embeddings / reranker / rule scorer) WITHOUT writing any production output: the embedding and reranker caches are
copied to *_gapstudy files and the module cache paths are patched. Labels: store/grp_labels_claude_adjusted.parquet (Claude-adjusted; Gemma labels also reported).
python group/gap_study.py [--gaps 1 2 3 4]  -> store/group_gap_study.json"""
import os, sys, json, shutil, argparse, pathlib
for _k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_k, "4")
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
import numpy as np, pandas as pd
import group; group.cap_threads()
import config
S = config.STORE
import group.emb as GE, group.rerank as GR
for src, dst, mod in ((S / "group_emb_hs.npz", S / "group_emb_hs_gapstudy.npz", GE), (S / "group_rerank_cache.parquet", S / "group_rerank_cache_gapstudy.parquet", GR)):
    shutil.copy(src, dst); mod.CACHE = dst                       # production caches are never written
from group.prep import Prep
from group.emb import embed_hs, hs_text
from group.blocking import candidate_pairs
from group.pipeline import score_candidates
from group.score import Scorer
from sklearn.metrics import roc_auc_score, average_precision_score


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--gaps", type=int, nargs="+", default=[1, 2, 3, 4]); a = ap.parse_args()
    tau = json.loads((S / "group_tau.json").read_text())["tau"]
    I = pd.read_parquet(S / "run_stream/items_enriched.parquet"); I = I[I.primary_domain.notna()].reset_index(drop=True)
    P = Prep().run(I, I.emb_row.values)
    as_of = max(d for d in P.pub if d is not None)
    keep = np.array([(p is not None and not pd.isna(p) and 0 <= (as_of - p).days <= 90) for p in P.pub]); P = P[keep].reset_index(drop=True)
    E = embed_hs(P.item_uid.tolist(), [hs_text(h, s) for h, s in zip(P.headline, P.summary)]); Etxt = np.load(S / "run_stream/emb_items.npy").astype(np.float32)[P.emb_row.values]
    L = pd.read_parquet(S / "grp_labels_claude_adjusted.parquet"); lab = {frozenset((x, y)): (g, c) for x, y, g, c in zip(L.id_a, L.id_b, L.label_gemma, L.label_adj)}
    pos_c = {k for k, (g, c) in lab.items() if c == 1}; pos_g = {k for k, (g, c) in lab.items() if g == 1}
    rep = {"tau": tau, "n_items_eligible_window": int(P.eligible.sum()), "n_labelled_pairs": len(lab), "positives_claude_adjusted": len(pos_c), "positives_gemma": len(pos_g), "by_gap": {}}
    for g in a.gaps:
        C = candidate_pairs(P, E, gap_days=g)
        F = score_candidates(P, E, Etxt, C, Scorer("rule"), True)
        F["k"] = [frozenset((P.item_uid.iloc[x], P.item_uid.iloc[y])) for x, y in zip(F.a, F.b)]
        in_c = {k for k in F.k}; pred = F[F.score >= tau]
        row = {"candidates": len(F), "predicted_same_event_at_tau": len(pred), "positives_found_in_candidates_claude": len(pos_c & in_c), "blocking_recall_claude": round(len(pos_c & in_c) / len(pos_c), 3),
               "blocking_recall_gemma": round(len(pos_g & in_c) / len(pos_g), 3)}
        J = F[F.k.isin(lab)].copy(); yv = np.array([lab[k][1] for k in J.k]); pv = J.score.values >= tau
        row["labelled_candidates"] = len(J); row["unlabelled_predicted_pairs"] = int((~pred.k.isin(lab)).sum())
        if yv.sum() >= 3:
            tp = int((pv & (yv == 1)).sum()); row.update({"rule_AUC": round(roc_auc_score(yv, J.score.values), 3), "rule_AP": round(average_precision_score(yv, J.score.values), 3),
                                                          "precision_at_tau_labelled": round(tp / max(pv.sum(), 1), 3), "TP_at_tau": tp, "FP_at_tau_labelled": int(pv.sum() - tp),
                                                          "recall_at_tau_overall": round(tp / len(pos_c), 3)})
        rep["by_gap"][str(g)] = row; print("gap", g, json.dumps(row), flush=True)
    (S / "group_gap_study.json").write_text(json.dumps(rep, indent=1)); print("wrote", S / "group_gap_study.json")


if __name__ == "__main__":
    main()
