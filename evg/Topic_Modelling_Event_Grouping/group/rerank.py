"""bge-reranker-v2-m3 cross-encoder score for a pair of 'headline. summary' texts (NOT fine-tuned). Cached on disk by (uid_a, uid_b).
Device per coordinator budget: GPU only if store/resmon_status.json flags.gpu_full is false and >= 3 GiB free, else CPU bf16 (small batches, 4 threads)."""
import os, sys, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import numpy as np, pandas as pd
try:
    import torch
    _infer = torch.inference_mode()
except ImportError:                                  # hosted client server (MODEL_BACKEND=remote): the reranker runs on the model server, no torch needed
    torch = None
    def _infer(f):
        return f
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
from group.emb import pick_device

CACHE = config.STORE / "group_rerank_cache.parquet"


def _load_cache():
    if CACHE.exists():
        c = pd.read_parquet(CACHE)
        return {(a, b): s for a, b, s in zip(c.a, c.b, c.score)}
    return {}


@_infer
def rerank_pairs(pairs, bs=8, max_len=256, use_cache=True):
    """pairs: list of (uid_a, text_a, uid_b, text_b) -> np.array of scores in (0,1) (sigmoid of the reranker logit), same order."""
    cache = _load_cache() if use_cache else {}
    key = lambda p: (p[0], p[2]) if p[0] < p[2] else (p[2], p[0])
    todo = [i for i, p in enumerate(pairs) if key(p) not in cache]
    if todo and os.environ.get("MODEL_BACKEND", "remote") == "remote":         # model server (serving/)
        from serving import client
        sc = client.rerank([(pairs[i][1], pairs[i][3]) for i in todo], max_len=max_len)
        for i, s_ in zip(todo, sc):
            cache[key(pairs[i])] = float(s_)
        if use_cache:
            ks = list(cache)
            pd.DataFrame({"a": [k[0] for k in ks], "b": [k[1] for k in ks], "score": [cache[k] for k in ks]}).to_parquet(CACHE, index=False)
    elif todo:
        from transformers import AutoTokenizer, AutoModelForSequenceClassification
        dev = pick_device(min_free_gib=3.0)
        tok = AutoTokenizer.from_pretrained("BAAI/bge-reranker-v2-m3")
        mdl = AutoModelForSequenceClassification.from_pretrained("BAAI/bge-reranker-v2-m3", dtype=torch.float16 if dev == "cuda" else torch.bfloat16).to(dev).eval()
        order = sorted(todo, key=lambda i: len(pairs[i][1]) + len(pairs[i][3]))
        for k in range(0, len(order), bs):
            idx = order[k:k + bs]
            enc = tok([pairs[i][1] for i in idx], [pairs[i][3] for i in idx], padding=True, truncation=True, max_length=max_len, return_tensors="pt").to(dev)
            sc = torch.sigmoid(mdl(**enc).logits.float().squeeze(-1)).cpu().numpy()
            for i, s in zip(idx, np.atleast_1d(sc)):
                cache[key(pairs[i])] = float(s)
            if (k // bs) % 25 == 0:
                print(f"  rerank {k + len(idx)}/{len(order)}", flush=True)
        del mdl
        if use_cache:
            ks = list(cache)
            pd.DataFrame({"a": [k[0] for k in ks], "b": [k[1] for k in ks], "score": [cache[k] for k in ks]}).to_parquet(CACHE, index=False)
    return np.array([cache[key(p)] for p in pairs], dtype=np.float32)
