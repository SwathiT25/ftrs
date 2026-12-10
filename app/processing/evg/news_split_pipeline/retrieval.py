"""kNN few-shot retrieval for the domain stage: TF-IDF over the labelled corpus (legacy labels only).
Excludes every article used in the dev/trial/pool sets so evaluation is leak-free.
build(): writes outputs/retrieval_index.joblib ; Retriever.topk(title, text, k, max_sim)."""
import json, re, pathlib
import numpy as np, joblib
import pandas as pd
import config

IDX = config.ROOT_OUT / ("retrieval_index_heldout.joblib" if config.NEWS_SET else "retrieval_index.joblib")


def _ids_from(article_id: str):
    for pre in ("ctrl_same:", "ctrl_diff:"):
        article_id = article_id.replace(pre, "")
    return [x.strip() for x in article_id.split("+") if x.strip()]


def excluded_ids():
    """Everything the model has been tuned or evaluated on (dev trial set, dev smoke ids, the 180 pool) PLUS the held-out set."""
    ex = set()
    for f in (config.ROOT_OUT / "dev_ids.json",):
        if f.exists():
            ex |= set(json.loads(f.read_text()))
    for f in (config.ROOT_OUT / "trial_articles.json", config.ROOT_OUT / "heldout" / "trial_articles.json"):
        if f.exists():
            for a in json.loads(f.read_text()):
                ex |= set(_ids_from(a["article_id"]))
    pool = pd.read_excel(config.SAMPLES_XLSX, sheet_name="articles")
    ex |= set(pool.article_id)
    return ex


def build():
    from sklearn.feature_extraction.text import TfidfVectorizer
    d = np.load(f"{config.ROOT.parent}/LAYA_pack_full/TM_BASE/TM_Data/imbalance/cache/phase_b/data.npz", allow_pickle=True)
    ids, cats, prov = d["article_id"], d["cats"][d["y_cat"]], d["prov"]
    lab = {ids[i]: cats[i] for i in range(len(ids)) if prov[i] == 0}
    ex = excluded_ids()
    keep, titles, docs, domains, topics = [], [], [], [], []
    with open(config.TEXTS_JSONL) as f:
        for line in f:
            r = json.loads(line); aid = r["article_id"]
            if aid in lab and aid not in ex and len(r["text"]) > 200:
                c = lab[aid]
                keep.append(aid); titles.append(((r["title"] or "").strip() or r["text"][:110].replace("\n", " "))[:140])
                docs.append(((r["title"] or "") + " . ") * 2 + r["text"][:700])
                domains.append(c[:3]); topics.append(c[:7])
    vec = TfidfVectorizer(sublinear_tf=True, min_df=2, max_df=0.5, stop_words="english", ngram_range=(1, 2), max_features=400000, dtype=np.float32)
    M = vec.fit_transform(docs)
    joblib.dump({"vec": vec, "M": M, "ids": keep, "titles": titles, "domains": domains, "topics": topics, "excluded": len(ex)}, IDX)
    print("indexed", len(keep), "excluded", len(ex))


class Retriever:
    def __init__(self):
        o = joblib.load(IDX)
        self.vec, self.M, self.ids, self.titles, self.domains, self.topics = o["vec"], o["M"], o["ids"], o["titles"], o["domains"], o["topics"]

    def topk(self, title: str, text: str, k=6, max_sim=0.85, per_domain_cap=3):
        q = self.vec.transform([((title or "") + " . ") * 2 + text[:700]])
        sims = (self.M @ q.T).toarray().ravel()
        order = np.argsort(-sims)[:60]
        out, cnt = [], {}
        for i in order:
            if sims[i] >= max_sim:
                continue   # near-duplicate: skipped so dev evaluation is not inflated by same-event labels
            dm = self.domains[i]
            if cnt.get(dm, 0) >= per_domain_cap:
                continue
            cnt[dm] = cnt.get(dm, 0) + 1
            out.append({"title": self.titles[i], "domain": dm, "topic": self.topics[i], "sim": round(float(sims[i]), 3)})
            if len(out) >= k:
                break
        return out


if __name__ == "__main__":
    build()
