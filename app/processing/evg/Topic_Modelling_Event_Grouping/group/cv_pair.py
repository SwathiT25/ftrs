"""Cross-validated evaluation of the same-event cross-encoder: every real labelled pair is scored out-of-fold, so ALL real positives are used for testing.
Folds = connected components of the article graph (no article is in train and test); synthetic pairs whose source article is in the test fold are dropped.
python group/cv_pair.py [--folds 5] [--epochs 2]  -> store/grp_pair_cv.json (pooled out-of-fold metrics: cosine, zero-shot reranker, fine-tuned, rank-average blend)"""
import os, sys, json, time, argparse, pathlib, hashlib
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("HF_HUB_OFFLINE", "1")
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "group"))
import numpy as np, pandas as pd, torch
from scipy.stats import rankdata
import train_pair as T
from transformers import AutoTokenizer, AutoModelForSequenceClassification, get_cosine_schedule_with_warmup
S = T.S


def components(R):
    par = {}
    def f(x):
        par.setdefault(x, x)
        while par[x] != x:
            par[x] = par[par[x]]; x = par[x]
        return x
    for a, b in zip(R.id_a, R.id_b):
        par[f(T.article_of(a))] = f(T.article_of(b))
    return np.array([f(T.article_of(a)) for a in R.id_a])


def train_model(tok, train, a, dev):
    model = AutoModelForSequenceClassification.from_pretrained(T.BASE, num_labels=1, dtype=torch.float32).to(dev)
    D = pd.concat([train, train.rename(columns={"text_a": "text_b", "text_b": "text_a"})], ignore_index=True)
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=0.01); bs = 8
    steps = a.epochs * (len(D) // bs + 1); sch = get_cosine_schedule_with_warmup(opt, int(0.06 * steps), steps)
    pw = torch.tensor(max(1.0, (len(D) - D.label.sum()) / max(1, D.label.sum())) ** 0.5).to(dev); model.train()
    for ep in range(a.epochs):
        idx = np.random.RandomState(ep).permutation(len(D))
        for i in range(0, len(idx), bs):
            b = D.iloc[idx[i:i + bs]]
            with torch.autocast("cuda", dtype=torch.bfloat16):
                lg = model(**T.enc(tok, b.text_a, b.text_b, dev)).logits.float().squeeze(-1)
            loss = torch.nn.functional.binary_cross_entropy_with_logits(lg, torch.tensor(b.label.values, dtype=torch.float32).to(dev), pos_weight=pw)
            loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step(); sch.step(); opt.zero_grad()
    return model


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--folds", type=int, default=5); ap.add_argument("--epochs", type=int, default=2); ap.add_argument("--lr", type=float, default=1.5e-5)
    ap.add_argument("--ctx", type=int, default=0, help="append the first N chars of the article body to real/spot pair texts (labels came from full text)")
    ap.add_argument("--claude-fix", action="store_true", help="use store/claude_audit_pairs.parquet: Gemma-positive but Claude-different -> 0, Gemma-negative but Claude-same -> 1 (train and test labels)")
    ap.add_argument("--maxlen", type=int, default=320); ap.add_argument("--real-rep", type=int, default=1, help="repeat real training pairs this many times"); ap.add_argument("--tag", default="cv")
    ap.add_argument("--label-file", default="", help="parquet with id_a,id_b,label_adj: replaces the real-pair labels (e.g. Claude-adjusted)"); ap.add_argument("--extra-pairs", default="", help="parquet of extra TRAIN-ONLY pairs (id_a,id_b,text_a,text_b,label), e.g. store/wcep_pairs_train.parquet"); ap.add_argument("--extra-n", type=int, default=5000)
    ap.add_argument("--final-out", default="", help="after CV, fit one model on ALL pairs and save it here")
    a = ap.parse_args()
    T.enc.__defaults__ = (a.maxlen,); torch.set_num_threads(int(os.environ.get("THREADS", "4")))
    dev = "cuda"; tok = AutoTokenizer.from_pretrained(T.BASE)
    R = T.load_pairs().reset_index(drop=True); syn = pd.read_parquet(S / "g8_syn_pairs.parquet")
    if a.claude_fix:
        K = pd.read_parquet(S / "claude_audit_pairs.parquet").drop_duplicates(["id_a", "id_b"]).set_index(["id_a", "id_b"]).claude
        c = pd.Series([K.get((x, y)) for x, y in zip(R.id_a, R.id_b)], index=R.index)
        R.loc[(R.label == 1) & (c == "different"), "label"] = 0; R.loc[(R.label == 0) & (c == "same"), "label"] = 1
        print("claude-fixed labels: positives now", int(R.label.sum()), flush=True)
    if a.label_file:
        LF = pd.read_parquet(a.label_file); mp = {frozenset((x, y)): int(l) for x, y, l in zip(LF.id_a, LF.id_b, LF.label_adj)}
        R["label"] = [mp.get(frozenset((x, y)), l) for x, y, l in zip(R.id_a, R.id_b, R.label)]
        print("labels replaced from", a.label_file, "-> positives", int(R.label.sum()), flush=True)
    if a.ctx:
        full = {}
        for f in ("items.parquet", "run_stream/items_enriched.parquet"):
            Q = pd.read_parquet(S / f, columns=["item_uid", "headline", "event_summary", "text"])
            for r in Q.itertuples():
                full[r.item_uid] = f"{r.headline or ''}. {r.event_summary or ''}".strip()[:520] + " " + (r.text or "")[:a.ctx].replace("\n", " ")
        for c, k in (("text_a", "id_a"), ("text_b", "id_b")):
            R[c] = [full.get(u, t) for u, t in zip(R[k], R[c])]
    EX = None
    if a.extra_pairs:
        E_ = pd.read_parquet(a.extra_pairs); h = a.extra_n // 2
        EX = pd.concat([E_[E_.label == 1].sample(h, random_state=3), E_[E_.label == 0].sample(h, random_state=3)], ignore_index=True)[["id_a", "id_b", "text_a", "text_b", "label", "kind"]]
        print("extra training pairs:", len(EX), "(train only)", flush=True)
    comp = components(R); fold = np.array([int(hashlib.md5(c.encode()).hexdigest(), 16) % a.folds for c in comp])
    print("pairs", len(R), "pos", int(R.label.sum()), "| fold sizes", np.bincount(fold).tolist(), "| fold pos", [int(R.label[fold == k].sum()) for k in range(a.folds)], flush=True)
    E = np.load(S / "run_stream/emb_items.npy").astype(np.float32); E /= np.linalg.norm(E, axis=1, keepdims=True)
    En = pd.read_parquet(S / "run_stream/items_enriched.parquet", columns=["item_uid", "emb_row"]).set_index("item_uid").emb_row
    I0 = pd.read_parquet(S / "items.parquet", columns=["item_uid"]); E0 = np.load(S / "emb_items.npy").astype(np.float32); E0 /= np.linalg.norm(E0, axis=1, keepdims=True); r0 = {u: i for i, u in enumerate(I0.item_uid)}
    emb = lambda u: E[En[u]] if u in En.index else E0[r0[u]]
    cos = np.array([float(emb(r.id_a) @ emb(r.id_b)) for r in R.itertuples()])
    zs = T.score(AutoModelForSequenceClassification.from_pretrained(T.BASE, num_labels=1, dtype=torch.float32).to(dev), tok, R, dev)
    ft = np.zeros(len(R)); art_syn = syn.id_a.map(T.article_of)
    for k in range(a.folds):
        te = fold == k; test_art = {T.article_of(u) for u in pd.concat([R.id_a[te], R.id_b[te]])}
        tr = pd.concat([pd.concat([R[~te]] * a.real_rep).assign(w=1.0), syn[~art_syn.isin(test_art)].assign(w=1.0)] + ([EX.assign(w=1.0)] if EX is not None else []), ignore_index=True).sample(frac=1, random_state=k).reset_index(drop=True)
        t0 = time.time(); m = train_model(tok, tr, a, dev); ft[te] = T.score(m, tok, R[te], dev); del m; torch.cuda.empty_cache()
        print(f"fold {k}: train {len(tr)} test {int(te.sum())} pos {int(R.label[te].sum())} | {time.time() - t0:.0f}s", json.dumps(T.metrics(R.label[te], ft[te], "ft")), flush=True)
    if a.final_out:
        tr = pd.concat([pd.concat([R] * a.real_rep).assign(w=1.0), syn.assign(w=1.0)] + ([EX.assign(w=1.0)] if EX is not None else []), ignore_index=True).sample(frac=1, random_state=99).reset_index(drop=True)
        m = train_model(tok, tr, a, dev); pathlib.Path(a.final_out).mkdir(parents=True, exist_ok=True); m.save_pretrained(a.final_out); tok.save_pretrained(a.final_out)
        print("final model fitted on all", len(R), "real pairs +", len(syn), "synthetic ->", a.final_out, flush=True); del m; torch.cuda.empty_cache()
    rk = lambda x: rankdata(x) / len(x)
    out = {"pairs": len(R), "pos": int(R.label.sum()), "folds": a.folds,
           "cosine": T.metrics(R.label, cos, "cosine BGE-M3"), "reranker_zero_shot": T.metrics(R.label, zs, "bge-reranker zero-shot"), "finetuned_oof": T.metrics(R.label, ft, "fine-tuned (out-of-fold)"),
           "blend_ft_cos_rank_avg": T.metrics(R.label, rk(ft) + rk(cos), "rank-average(ft, cosine)")}
    for k, v in out.items():
        if isinstance(v, dict):
            print(k, json.dumps(v), flush=True)
    R.assign(cos=cos, zs=zs, ft=ft, fold=fold).to_parquet(S / f"grp_pair_{a.tag}_scores.parquet", index=False)
    (S / f"grp_pair_{a.tag}.json").write_text(json.dumps(out, indent=1)); print("wrote", S / f"grp_pair_{a.tag}.json")


if __name__ == "__main__":
    main()
