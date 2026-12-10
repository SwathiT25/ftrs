"""BGE-M3 embeddings of 'headline. event_summary' (the text the event matcher compares), cached by item_uid.
Same convention as cls/embed.py (CLS pooling, L2-normalised). Device is chosen by free GPU memory (the GPU is shared with training jobs): GPU if >= 3 GiB free else CPU."""
import sys, os, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import numpy as np
try:
    import torch
    _infer = torch.inference_mode()
except ImportError:                                  # hosted client server (MODEL_BACKEND=remote): BGE-M3 runs on the model server, no torch needed
    torch = None
    def _infer(f):
        return f
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config

CACHE = config.STORE / "group_emb_hs.npz"


def pick_device(min_free_gib=3.0):
    from group import flags, cap_threads
    cap_threads()
    if flags().get("gpu_full", False):
        return "cpu"
    if torch.cuda.is_available():
        try:
            free, _ = torch.cuda.mem_get_info()
            if free / 2**30 >= min_free_gib:
                return "cuda"
        except Exception:  # noqa: BLE001
            pass
    return "cpu"


def hs_text(headline, summary):
    return f"{headline or ''}. {summary or ''}".strip()


@_infer
def _embed(texts, device, bs=16, max_len=192):
    from transformers import AutoTokenizer, AutoModel
    tok = AutoTokenizer.from_pretrained("BAAI/bge-m3")
    mdl = AutoModel.from_pretrained("BAAI/bge-m3", dtype=torch.float16 if device == "cuda" else torch.bfloat16).to(device).eval()
    order = np.argsort([-len(t) for t in texts]); out = np.zeros((len(texts), 1024), np.float32)
    for k in range(0, len(order), bs):
        idx = order[k:k + bs]
        enc = tok([texts[j] for j in idx], padding=True, truncation=True, max_length=max_len, return_tensors="pt").to(device)
        h = torch.nn.functional.normalize(mdl(**enc).last_hidden_state[:, 0].float(), dim=-1)
        out[idx] = h.cpu().numpy()
    del mdl
    if device == "cuda":
        torch.cuda.empty_cache()
    return out


def embed_hs(uids, texts, use_cache=True):
    cache = {}
    if use_cache and CACHE.exists():
        z = np.load(CACHE, allow_pickle=True); cache = dict(zip(z["uids"].tolist(), z["emb"]))
    todo = [i for i, u in enumerate(uids) if u not in cache]
    if todo and os.environ.get("MODEL_BACKEND", "remote") == "remote":         # model server (serving/)
        from serving import client
        new = client.embed([texts[i] for i in todo], max_len=192, token_budget=60000).astype(np.float32)
    elif todo:
        dev = pick_device()
        try:
            new = _embed([texts[i] for i in todo], dev)
        except torch.OutOfMemoryError:
            new = _embed([texts[i] for i in todo], "cpu")
    if todo:
        for i, v in zip(todo, new):
            cache[uids[i]] = v
        if use_cache:
            ks = list(cache)
            np.savez(CACHE, uids=np.array(ks, dtype=object), emb=np.stack([cache[k] for k in ks]).astype(np.float16))
    return np.stack([cache[u] for u in uids]).astype(np.float32)
