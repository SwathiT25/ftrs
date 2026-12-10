"""Fine-tune the same-event cross-encoder (BAAI/bge-reranker-v2-m3 -> 1 logit) on G8 pairs; evaluate on REAL pairs only.
python group/train_pair.py [--epochs 2] [--syn-weight 1.0] [--out store/grp_pair_ce] [--eval-only]
Train: synthetic pairs (store/g8_syn_pairs.parquet: rewrite = positive, different-event rewrite = hard negative) + a random half of the real labelled pairs
       (store/g8_real_pairs.parquet) + the 179 existing spot-check labels. Test: the other half of the real pairs (grouped by article so no article is in both).
Reports AUC / AP / best-F1 and precision at recall 0.5 / 0.8 for: baseline bge-reranker (not fine-tuned), cos_hs (BGE-M3), and the fine-tuned model.
Writes only store/grp_* (never store/group_scorer.json, group_rerank_cache.parquet or store/run_stream/*)."""
import os, sys, json, time, argparse, pathlib, hashlib
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("HF_HUB_OFFLINE", "1")
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
import numpy as np, pandas as pd, torch
from sklearn.metrics import roc_auc_score, average_precision_score, precision_recall_curve
from transformers import AutoTokenizer, AutoModelForSequenceClassification, get_cosine_schedule_with_warmup
import config
torch.set_num_threads(4)
S = config.STORE
BASE = "BAAI/bge-reranker-v2-m3"


def load_pairs():
    real = pd.concat([pd.read_parquet(S / f) for f in ("g8_real_pairs.parquet", "g8_real_pairs2.parquet") if (S / f).exists()], ignore_index=True).rename(columns={"same_event": "label"}); real["kind"] = "real"
    real["label"] = real.label.astype(int)
    I = pd.read_parquet(S / "items.parquet").set_index("item_uid")
    sp = pd.read_parquet(S / "group_g2_spotcheck.parquet").dropna(subset=["same_event"])
    sp = sp[sp.id_a.isin(I.index) & sp.id_b.isin(I.index)]
    f = lambda u: f"{I.loc[u].headline or ''}. {I.loc[u].event_summary or ''}".strip()[:520]
    spot = pd.DataFrame({"id_a": sp.id_a, "id_b": sp.id_b, "text_a": [f(u) for u in sp.id_a], "text_b": [f(u) for u in sp.id_b], "label": sp.same_event.astype(int), "kind": "spot"})
    return pd.concat([real[["id_a", "id_b", "text_a", "text_b", "label", "kind"]], spot], ignore_index=True)


def article_of(uid):
    return uid.split("#")[0]


def split_real(R):
    """deterministic split by the pair's two article ids so no article appears in both train and test"""
    def side(r):
        return min(int(hashlib.md5(article_of(r.id_a).encode()).hexdigest(), 16) % 2, int(hashlib.md5(article_of(r.id_b).encode()).hexdigest(), 16) % 2)
    s = np.array([side(r) for r in R.itertuples()])
    both0 = np.array([int(hashlib.md5(article_of(r.id_a).encode()).hexdigest(), 16) % 2 == int(hashlib.md5(article_of(r.id_b).encode()).hexdigest(), 16) % 2 for r in R.itertuples()])
    h = np.array([int(hashlib.md5(article_of(r.id_a).encode()).hexdigest(), 16) % 2 for r in R.itertuples()])
    test = both0 & (h == 1)                       # test = both articles hash to 1; train = both hash to 0; mixed pairs dropped (no leakage)
    train = both0 & (h == 0)
    return R[train].reset_index(drop=True), R[test].reset_index(drop=True)


def enc(tok, a, b, dev, max_len=320):
    return tok(list(a), list(b), padding=True, truncation=True, max_length=max_len, return_tensors="pt").to(dev)


@torch.no_grad()
def score(model, tok, df, dev, bs=32):
    model.eval(); out = []
    for i in range(0, len(df), bs):
        b = df.iloc[i:i + bs]
        with torch.autocast("cuda", dtype=torch.bfloat16):
            out.append(torch.sigmoid(model(**enc(tok, b.text_a, b.text_b, dev)).logits.float().squeeze(-1)).cpu())
    return torch.cat(out).numpy() if out else np.array([])


def metrics(y, s, name):
    y = np.asarray(y); m = {"n": int(len(y)), "pos": int(y.sum())}
    if y.min() == y.max() or len(y) < 5:
        return {**m, "name": name, "note": "single class"}
    p, r, t = precision_recall_curve(y, s); f = 2 * p * r / np.maximum(p + r, 1e-9)
    k = int(np.nanargmax(f[:-1]))
    prec_at = lambda rec: float(p[:-1][r[:-1] >= rec].max()) if (r[:-1] >= rec).any() else 0.0
    return {**m, "name": name, "auc": round(float(roc_auc_score(y, s)), 3), "ap": round(float(average_precision_score(y, s)), 3), "best_f1": round(float(f[k]), 3),
            "best_thr": round(float(t[k]), 3), "prec@rec0.5": round(prec_at(0.5), 3), "prec@rec0.8": round(prec_at(0.8), 3)}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--epochs", type=int, default=2); ap.add_argument("--bs", type=int, default=8); ap.add_argument("--lr", type=float, default=1.5e-5)
    ap.add_argument("--syn-weight", type=float, default=1.0); ap.add_argument("--out", default=str(S / "grp_pair_ce")); ap.add_argument("--eval-only", action="store_true")
    a = ap.parse_args()
    dev = "cuda"
    tok = AutoTokenizer.from_pretrained(BASE)
    R = load_pairs(); R_train, R_test = split_real(R)
    syn = pd.read_parquet(S / "g8_syn_pairs.parquet") if (S / "g8_syn_pairs.parquet").exists() else pd.DataFrame(columns=R.columns)
    print(f"real train {len(R_train)} (pos {R_train.label.sum()}) | real TEST {len(R_test)} (pos {R_test.label.sum()}) | synthetic {len(syn)} (pos {int(syn.get('label', pd.Series(dtype=int)).sum())})", flush=True)
    model = AutoModelForSequenceClassification.from_pretrained(BASE, num_labels=1, dtype=torch.float32).to(dev)
    rep = {"counts": {"real_train": len(R_train), "real_test": len(R_test), "test_pos": int(R_test.label.sum()), "syn": len(syn)}}
    rep["baseline_bge_reranker"] = metrics(R_test.label, score(model, tok, R_test, dev), "bge-reranker-v2-m3 (not fine-tuned)")
    E = np.load(S / "run_stream/emb_items.npy").astype(np.float32); E /= np.linalg.norm(E, axis=1, keepdims=True)
    En = pd.read_parquet(S / "run_stream/items_enriched.parquet", columns=["item_uid", "emb_row"]).set_index("item_uid").emb_row
    I0 = pd.read_parquet(S / "items.parquet", columns=["item_uid"]); E0 = np.load(S / "emb_items.npy").astype(np.float32); E0 /= np.linalg.norm(E0, axis=1, keepdims=True); r0 = {u: i for i, u in enumerate(I0.item_uid)}
    def emb(u):
        return E[En[u]] if u in En.index else E0[r0[u]]
    try:
        rep["baseline_cos_bge_m3"] = metrics(R_test.label, np.array([float(emb(r.id_a) @ emb(r.id_b)) for r in R_test.itertuples()]), "cosine BGE-M3 headline+summary")
    except Exception as e:  # noqa: BLE001
        rep["baseline_cos_bge_m3"] = {"error": str(e)[:100]}
    print(json.dumps(rep["baseline_bge_reranker"]), json.dumps(rep["baseline_cos_bge_m3"]), flush=True)
    if not a.eval_only:
        T = pd.concat([R_train.assign(w=1.0), syn.assign(w=a.syn_weight)], ignore_index=True).sample(frac=1, random_state=0).reset_index(drop=True)
        # symmetric augmentation: every pair also seen as (b, a)
        T = pd.concat([T, T.rename(columns={"text_a": "text_b", "text_b": "text_a"})], ignore_index=True).sample(frac=1, random_state=1).reset_index(drop=True)
        opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=0.01)
        steps = a.epochs * (len(T) // a.bs + 1); sch = get_cosine_schedule_with_warmup(opt, int(0.06 * steps), steps)
        pw = torch.tensor(max(1.0, (len(T) - T.label.sum()) / max(1, T.label.sum())) ** 0.5).to(dev)     # soften class imbalance
        t0 = time.time(); step = 0; model.train()
        for ep in range(a.epochs):
            idx = np.random.RandomState(ep).permutation(len(T))
            for i in range(0, len(idx), a.bs):
                b = T.iloc[idx[i:i + a.bs]]
                with torch.autocast("cuda", dtype=torch.bfloat16):
                    lg = model(**enc(tok, b.text_a, b.text_b, dev)).logits.float().squeeze(-1)
                loss = (torch.nn.functional.binary_cross_entropy_with_logits(lg, torch.tensor(b.label.values, dtype=torch.float32).to(dev), pos_weight=pw, reduction="none")
                        * torch.tensor(b.w.values, dtype=torch.float32).to(dev)).mean()
                loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step(); sch.step(); opt.zero_grad(); step += 1
                if step % 100 == 0:
                    print(json.dumps({"ep": ep, "step": step, "of": steps, "loss": round(loss.item(), 4), "t": round(time.time() - t0)}), flush=True)
            m = metrics(R_test.label, score(model, tok, R_test, dev), f"fine-tuned epoch {ep}"); rep[f"finetuned_ep{ep}"] = m; print(json.dumps(m), flush=True); model.train()
        pathlib.Path(a.out).mkdir(parents=True, exist_ok=True); model.save_pretrained(a.out); tok.save_pretrained(a.out)
    (S / "grp_pair_eval.json").write_text(json.dumps(rep, indent=1)); print("wrote", S / "grp_pair_eval.json")


if __name__ == "__main__":
    main()
