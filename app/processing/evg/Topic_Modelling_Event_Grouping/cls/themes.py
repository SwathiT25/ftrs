"""Dynamic sub-themes (unsupervised half of task 3; plan section 5.10).
Per domain, BERTopic (UMAP + HDBSCAN + c-TF-IDF) runs on the precomputed BGE-M3 item vectors; each theme is linked to the nearest EXISTING topic of that domain
(cosine between the theme centroid and the topic centroids learned from the train items) or flagged EMERGING when no known topic is close enough.
No training of any classifier; nothing outside new files is touched.
  python cls/themes.py check   -> Option 1 vs 2 check (planned): BERTopic inside each domain on the train items vs the silver topic ids
                                  (NMI, ARI, Hungarian-mapped accuracy, outlier share) + the EMERGING threshold calibrated on train  -> store/themes_option_check.json
  python cls/themes.py stream  -> themes of the Nov 7-20 stream per domain: nearest known topic, similarity, EMERGING flag, recent share, top terms, example headlines
                                  -> store/themes_stream.parquet
Resource budget: 2 CPU threads, no GPU."""
import os, sys, json, pathlib, argparse
os.environ.setdefault("OMP_NUM_THREADS", "2"); os.environ.setdefault("NUMBA_NUM_THREADS", "2"); os.environ.setdefault("MKL_NUM_THREADS", "2")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
import numpy as np, pandas as pd
import config
from sklearn.metrics import normalized_mutual_info_score, adjusted_rand_score
from sklearn.feature_extraction.text import CountVectorizer
from scipy.optimize import linear_sum_assignment

S = config.STORE
DOMAINS = [f"D0{i}" for i in range(1, 10)]


def unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)


def themes(E, texts, min_cluster):
    """-> (labels per item, -1 = outlier; top terms per theme). BERTopic on precomputed embeddings, 5-d UMAP, HDBSCAN."""
    from bertopic import BERTopic
    from umap import UMAP
    from hdbscan import HDBSCAN
    um = UMAP(n_neighbors=min(15, len(E) - 1), n_components=5, min_dist=0.0, metric="cosine", random_state=0)
    hd = HDBSCAN(min_cluster_size=min_cluster, min_samples=max(2, min_cluster // 3), metric="euclidean", cluster_selection_method="eom", prediction_data=False)
    cv = CountVectorizer(stop_words="english", min_df=2, ngram_range=(1, 2))
    bt = BERTopic(embedding_model=None, umap_model=um, hdbscan_model=hd, vectorizer_model=cv, calculate_probabilities=False, verbose=False, nr_topics=None)
    lab, _ = bt.fit_transform(list(texts), embeddings=E)
    terms = {t: [w for w, _ in (bt.get_topic(t) or [])[:6]] for t in set(lab) if t != -1}
    return np.array(lab), terms


def train_centroids(I, E):
    """per domain: {topic_id: unit centroid} from the train items"""
    out = {}
    for d in DOMAINS:
        m = (I.role == "train") & (I.primary_domain == d) & I.topic_id.notna()
        cen = {}
        for t, g in I[m].groupby("topic_id"):
            if len(g) >= 3:
                cen[t] = unit(E[g.index.values].mean(0, keepdims=True))[0]
        out[d] = cen
    return out


def nearest_topic(cent, v):
    best = max(((float(v @ c), t) for t, c in cent.items()), default=(0.0, None))
    return best[1], best[0]


def check():
    I = pd.read_parquet(S / "items.parquet").reset_index(drop=True); E = unit(np.load(S / "emb_items.npy").astype(np.float32))
    I["text_"] = (I.headline.fillna("") + ". " + I.event_summary.fillna("")).str.strip()
    cents = train_centroids(I, E); rep = {"domains": {}}; sims = []
    for d in DOMAINS:
        g = I[(I.role == "train") & (I.primary_domain == d) & I.topic_id.notna()]
        if len(g) < 150:
            continue
        lab, terms = themes(E[g.index.values], g.text_.values, min_cluster=max(8, len(g) // 40))
        y = g.topic_id.astype(str).values; keep = lab != -1
        nmi = normalized_mutual_info_score(y, lab); ari = adjusted_rand_score(y, lab)
        nmi_in = normalized_mutual_info_score(y[keep], lab[keep]) if keep.sum() > 10 else None
        # Hungarian mapping of themes to silver topics on the non-outliers -> accuracy comparable to a topic head
        T = sorted(set(y)); C = sorted(set(lab[keep])); M = np.zeros((len(C), len(T)))
        for i, c in enumerate(C):
            for j, t in enumerate(T):
                M[i, j] = ((lab == c) & (y == t)).sum()
        r, c_ = linear_sum_assignment(-M) if len(C) else ([], [])
        acc_matched = float(M[r, c_].sum() / max(keep.sum(), 1)); acc_all = float(M[r, c_].sum() / len(y))
        # similarity of each theme centroid to its nearest known topic of the domain (used to calibrate the EMERGING threshold)
        for c in C:
            v = unit(E[g.index.values][lab == c].mean(0, keepdims=True))[0]; sims.append(nearest_topic(cents[d], v)[1])
        rep["domains"][d] = {"n_items": int(len(g)), "n_silver_topics": len(T), "n_themes": len(C), "outlier_share": round(float(1 - keep.mean()), 3), "NMI": round(nmi, 3), "ARI": round(ari, 3),
                             "NMI_non_outliers": None if nmi_in is None else round(nmi_in, 3), "hungarian_acc_on_non_outliers": round(acc_matched, 3), "hungarian_acc_all_items": round(acc_all, 3)}
        print(d, json.dumps(rep["domains"][d]), flush=True)
    dm = rep["domains"]
    rep["mean"] = {k: round(float(np.mean([v[k] for v in dm.values() if v[k] is not None])), 3) for k in ("NMI", "ARI", "outlier_share", "hungarian_acc_on_non_outliers", "hungarian_acc_all_items")}
    rep["emerging_threshold"] = round(float(np.percentile(sims, 10)), 3); rep["theme_to_topic_sim_percentiles"] = {str(p): round(float(np.percentile(sims, p)), 3) for p in (5, 10, 25, 50, 75)}
    rep["note"] = "supervised topic heads reach exact match 0.84-0.87 given the domain; BERTopic is unsupervised, so lower NMI/accuracy is expected. Option 1 (supervised heads + themes for what they miss) stays the design unless these numbers are close."
    (S / "themes_option_check.json").write_text(json.dumps(rep, indent=1)); print("mean", rep["mean"], "| EMERGING threshold", rep["emerging_threshold"], flush=True)


def stream():
    I = pd.read_parquet(S / "items.parquet").reset_index(drop=True); E0 = unit(np.load(S / "emb_items.npy").astype(np.float32)); cents = train_centroids(I, E0)
    thr = json.loads((S / "themes_option_check.json").read_text())["emerging_threshold"] if (S / "themes_option_check.json").exists() else 0.6
    D = pd.read_parquet(S / "run_stream/items_enriched.parquet"); E = unit(np.load(S / "run_stream/emb_items.npy").astype(np.float32))
    D = D[(D.zone != "auto_d00") & D.primary_domain.isin(DOMAINS)].reset_index(drop=True)
    D["day"] = pd.to_datetime(D.published_date.astype(str).str[:10], errors="coerce"); last = D.day.max() - pd.Timedelta(days=3)
    rows = []
    for d in DOMAINS:
        g = D[D.primary_domain == d]
        if len(g) < 30:
            print(d, "only", len(g), "items: skipped", flush=True); continue
        X = E[g.emb_row.values]; txt = (g.headline.fillna("") + ". " + g.event_summary.fillna("")).str.strip().values
        lab, terms = themes(X, txt, min_cluster=max(4, len(g) // 25))
        for c in sorted(set(lab) - {-1}):
            idx = np.where(lab == c)[0]; v = unit(X[idx].mean(0, keepdims=True))[0]; t, sim = nearest_topic(cents[d], v)
            gg = g.iloc[idx]
            rows.append({"domain": d, "theme_id": f"{d}.TH{c:02d}", "size": int(len(idx)), "terms": ", ".join(terms[c][:5]), "nearest_topic": t, "similarity": round(sim, 3), "emerging": bool(sim < thr),
                         "recent_share": round(float((gg.day >= last).mean()), 2), "n_sources": int(gg.source.nunique()),
                         "examples": " | ".join(gg.headline.fillna("").str[:80].head(2)), "item_uids": json.dumps(list(gg.item_uid))})
        print(d, len(g), "items ->", len(set(lab) - {-1}), "themes,", int((lab == -1).sum()), "outliers", flush=True)
    R = pd.DataFrame(rows); R.to_parquet(S / "themes_stream.parquet", index=False)
    print("themes", len(R), "| emerging", int(R.emerging.sum()), "| threshold", thr, flush=True)
    print(R.sort_values("size", ascending=False)[["theme_id", "size", "terms", "nearest_topic", "similarity", "emerging"]].head(12).to_string(index=False), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("mode", choices=["check", "stream"]); a = ap.parse_args()
    check() if a.mode == "check" else stream()
