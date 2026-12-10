"""BGE-M3 CLS embeddings (L2-normalised, fp16), same convention as the frozen ensemble (EP/classify.py): CLS pooling, normalise."""
import os, sys, json, time, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import numpy as np, torch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

_M = {}


def _load(name="BAAI/bge-m3"):
    if name not in _M:
        from transformers import AutoTokenizer, AutoModel
        tok = AutoTokenizer.from_pretrained(name)
        mdl = AutoModel.from_pretrained(name, torch_dtype=torch.float16).cuda().eval()
        _M[name] = (tok, mdl)
    return _M[name]


@torch.inference_mode()
def embed(texts, max_len=1024, token_budget=24000, name="BAAI/bge-m3", log_every=50):
    if os.environ.get("MODEL_BACKEND", "remote") == "remote":          # model server (serving/)
        from serving import client
        return client.embed(texts, max_len=max_len, token_budget=token_budget)
    tok, mdl = _load(name)
    order = np.argsort([-len(t) for t in texts])
    out = np.zeros((len(texts), mdl.config.hidden_size), dtype=np.float16)
    i, b, t0 = 0, 0, time.time()
    while i < len(order):
        # batch of similar length: first (longest) sets the per-sample token cost
        L = min(max_len, max(8, len(texts[order[i]]) // 3))
        bs = max(1, min(256, token_budget // L))
        idx = order[i:i + bs]
        enc = tok([texts[j] for j in idx], padding=True, truncation=True, max_length=max_len, return_tensors="pt").to("cuda")
        h = mdl(**enc).last_hidden_state[:, 0]
        h = torch.nn.functional.normalize(h.float(), dim=-1)
        out[idx] = h.half().cpu().numpy()
        i += bs; b += 1
        if b % log_every == 0:
            print(f"  embedded {i}/{len(texts)} ({time.time()-t0:.0f}s)", flush=True)
    return out


def item_text(row):
    return (row["headline"] + "\n" + row["text"]).strip()


if __name__ == "__main__":
    import pandas as pd
    what = sys.argv[1:] or ["items", "units", "huffpost"]
    S = config.STORE
    if "items" in what:
        I = pd.read_parquet(S / "items.parquet")
        E = embed([item_text(r) for r in I.to_dict("records")], max_len=1536)
        np.save(S / "emb_items.npy", E); print("items", E.shape, flush=True)
    if "units" in what:
        A = pd.read_parquet(S / "articles.parquet")
        keys, texts = [], []
        for r in A.itertuples():
            for u in json.loads(r.units):
                keys.append((r.article_id, u["id"])); texts.append((u["text"] or "")[:1200])
        E = embed(texts, max_len=192, token_budget=60000)
        np.save(S / "emb_units.npy", E)
        pd.DataFrame(keys, columns=["article_id", "unit_id"]).to_parquet(S / "emb_units_index.parquet", index=False); print("units", E.shape, flush=True)
    if "huffpost" in what:
        import random
        random.seed(7)
        D00 = {"SPORTS", "ENTERTAINMENT", "STYLE & BEAUTY", "STYLE", "FOOD & DRINK", "TASTE", "TRAVEL", "WELLNESS", "HEALTHY LIVING", "HOME & LIVING",
               "PARENTING", "PARENTS", "WEDDINGS", "DIVORCE", "COMEDY", "ARTS", "ARTS & CULTURE", "CULTURE & ARTS", "FIFTY", "GOOD NEWS", "WEIRD NEWS"}
        by = {}
        for l in open(config.EXT / "huffpost/data.json"):
            h = json.loads(l)
            if h["category"] in D00 and len(h["short_description"]) > 40:
                by.setdefault(h["category"], []).append(h)
        rows = [h for c, v in by.items() for h in random.sample(v, min(250, len(v)))]
        texts = [h["headline"] + "\n" + h["short_description"] for h in rows]
        E = embed(texts, max_len=256, token_budget=60000)
        np.save(S / "emb_huffpost.npy", E)
        pd.DataFrame({"text": texts, "category": [h["category"] for h in rows]}).to_parquet(S / "huffpost_d00.parquet", index=False); print("huffpost", E.shape, flush=True)
