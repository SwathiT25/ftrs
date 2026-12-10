"""HTTP client for the model server (serving/server.py) + drop-in remote versions of the local model classes.
Used when MODEL_BACKEND=remote (see run_daily.py and the hooks in cls/embed.py, group/emb.py, group/rerank.py, norm/dynamic.py).
No torch / transformers needed for these calls - only requests and numpy.

Env: MODEL_SERVER_URL (e.g. http://10.10.180.68:8400), MODEL_SERVER_KEY, MODEL_SERVER_TIMEOUT (s per request, default 600),
     MODEL_SERVER_RETRY_WINDOW (seconds to keep retrying one request while the server is unreachable or answers 5xx/429, default 300 - covers a service restart,
     which takes about 30 s to reload the models), MODEL_SERVER_PARALLEL (concurrent requests per call, default 2).
Requests are split into chunks (count and size capped), retried with capped back-off (1, 2, 4, 8, 15, 15 ... s) until the retry window is used up; 4xx errors are raised at once.
Every endpoint is a pure function of its input, so a retried request is safe."""
import os, sys, time, base64, threading
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import requests

URL = os.environ.get("MODEL_SERVER_URL", "http://127.0.0.1:8400").rstrip("/")
KEY = os.environ.get("MODEL_SERVER_KEY", "")
TIMEOUT = float(os.environ.get("MODEL_SERVER_TIMEOUT", "600"))
RETRY_WINDOW = float(os.environ.get("MODEL_SERVER_RETRY_WINDOW", "300"))
PARALLEL = int(os.environ.get("MODEL_SERVER_PARALLEL", "2"))
MAX_CHARS = 600_000                                          # per request body (text characters)
_local = threading.local()


class ModelServerError(RuntimeError):
    pass


def _session():
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
    return _local.s


def _post(path, payload):
    last, attempt, deadline = None, 0, time.time() + RETRY_WINDOW
    while True:
        try:
            r = _session().post(URL + path, json=payload, headers={"X-API-Key": KEY}, timeout=TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as e:
            last = e
        else:
            if r.status_code == 200:
                if attempt:
                    print(f"[model-server] {path}: recovered after {attempt} retries", file=sys.stderr, flush=True)
                return r.json()
            if r.status_code == 429 or r.status_code >= 500:
                last = ModelServerError(f"{path}: HTTP {r.status_code}: {r.text[:300]}")
            else:
                raise ModelServerError(f"{path}: HTTP {r.status_code}: {r.text[:500]}")
        wait = min(15, 2 ** attempt); attempt += 1
        if time.time() + wait > deadline:
            raise ModelServerError(f"{path}: server unavailable for {RETRY_WINDOW:.0f}s ({attempt} attempts): {last}")
        print(f"[model-server] {path}: {type(last).__name__}, retry {attempt} in {wait}s", file=sys.stderr, flush=True)
        time.sleep(wait)


def health():
    r = requests.get(URL + "/health", timeout=15); r.raise_for_status(); return r.json()


def _chunks(n, sizes, max_n, max_chars=MAX_CHARS):
    """split range(n) into index lists of <= max_n items and <= max_chars total characters (sizes[i] = chars of item i)"""
    out, cur, ch = [], [], 0
    for i in range(n):
        if cur and (len(cur) >= max_n or ch + sizes[i] > max_chars):
            out.append(cur); cur, ch = [], 0
        cur.append(i); ch += sizes[i]
    if cur:
        out.append(cur)
    return out


def _run(chunks, fn):
    """fn(chunk_indices) for every chunk, PARALLEL at a time, results in chunk order"""
    if len(chunks) <= 1 or PARALLEL <= 1:
        return [fn(c) for c in chunks]
    with ThreadPoolExecutor(PARALLEL) as ex:
        return list(ex.map(fn, chunks))


# ---------------------------------------------------------------------------------------------------------------- embeddings
def embed(texts, max_len=1024, token_budget=24000, chunk=128):
    """BGE-M3 CLS embeddings -> float16 array [n, 1024], same convention as cls.embed.embed"""
    texts = list(texts)
    if not texts:
        return np.zeros((0, 1024), np.float16)
    def one(idx):
        r = _post("/v1/embed", {"texts": [texts[i] for i in idx], "max_len": max_len, "token_budget": token_budget})
        return np.frombuffer(base64.b64decode(r["data"]), dtype=np.float16).reshape(r["shape"])
    parts = _run(_chunks(len(texts), [len(t) for t in texts], chunk), one)
    return np.concatenate(parts, 0)


def rerank(pairs, max_len=256, chunk=256):
    """pairs: [(text_a, text_b)] -> np.float32 scores in (0,1)"""
    pairs = [list(p) for p in pairs]
    if not pairs:
        return np.zeros(0, np.float32)
    def one(idx):
        return _post("/v1/rerank", {"pairs": [pairs[i] for i in idx], "max_len": max_len})["scores"]
    parts = _run(_chunks(len(pairs), [len(a) + len(b) for a, b in pairs], chunk), one)
    return np.array([s for p in parts for s in p], np.float32)


# ---------------------------------------------------------------------------------------------------------------- T2 classification
def classify(items, chunk=48):
    """items: [{headline, text, embed_text, units:[str]}] -> (rows: list of dicts, one per item, E: float16 [n, 1024] item embeddings).
    T2 heads, evidence gate and D00 zone run on the server (/v1/classify); nothing is loaded locally."""
    items = list(items)
    if not items:
        return [], np.zeros((0, 1024), np.float16)
    sizes = [len(i.get("embed_text") or "") + sum(len(u) for u in (i.get("units") or [])) for i in items]
    def one(idx):
        r = _post("/v1/classify", {"items": [items[i] for i in idx]})
        E = np.frombuffer(base64.b64decode(r["data"]), dtype=np.float16).reshape(r["shape"]) if r["shape"][0] else np.zeros((0, 1024), np.float16)
        return r["rows"], E
    parts = _run(_chunks(len(items), sizes, chunk), one)
    return [row for p in parts for row in p[0]], np.concatenate([p[1] for p in parts], 0)


# ---------------------------------------------------------------------------------------------------------------- M2 dynamic entities
def dynamic_entities(texts, domains, batch=8, chunk=32):
    texts, domains = list(texts), [list(d) for d in domains]
    if not texts:
        return []
    def one(idx):
        return _post("/v1/dynamic-entities", {"texts": [texts[i] for i in idx], "domains": [domains[i] for i in idx], "batch": batch})["results"]
    parts = _run(_chunks(len(texts), [len(t) for t in texts], chunk), one)
    return [x for p in parts for x in p]


# ---------------------------------------------------------------------------------------------------------------- T1 / T3 drop-ins
class RemoteSegmenter:
    """same interface as seg.predict.Segmenter: predict(units) / predict_many(units_list)"""
    def __init__(self, *a, **k):
        health()

    @staticmethod
    def _fix(res):
        for it in res["items"]:
            it["ranges"] = [tuple(x) for x in it["ranges"]]
        return res

    def predict_many(self, units_list, chunk=16, **kw):
        if kw:
            raise TypeError("RemoteSegmenter does not support threshold overrides")
        units_list = list(units_list)
        if not units_list:
            return []
        sizes = [sum(len(u.get("text") or "") for u in us) for us in units_list]
        def one(idx):
            return _post("/v1/segment", {"articles": [{"units": units_list[i]} for i in idx]})["results"]
        parts = _run(_chunks(len(units_list), sizes, chunk), one)
        return [self._fix(r) for p in parts for r in p]

    def predict(self, units, **kw):
        return self.predict_many([units], **kw)[0]


class RemoteFrameExtractor:
    """same interface as ext.predict.FrameExtractor (predict / predict_batch); the models, thresholds and linker run on the server"""
    def __init__(self, *a, **k):
        health()

    def predict_batch(self, bodies, headlines=None, summaries=None, batch_size=8, pub_dates=None, chunk=32):
        n = len(bodies)
        headlines = headlines or [""] * n; summaries = summaries or [""] * n; pub_dates = pub_dates or [None] * n
        if not n:
            return []
        items = [{"text": b, "headline": h, "summary": s, "pub_date": (None if p is None else str(p))} for b, h, s, p in zip(bodies, headlines, summaries, pub_dates)]
        def one(idx):
            return _post("/v1/frames", {"items": [items[i] for i in idx], "batch_size": batch_size})["frames"]
        parts = _run(_chunks(n, [len(i["text"]) for i in items], chunk), one)
        return [f for p in parts for f in p]

    def predict(self, item_text, headline="", summary="", pub_date=None):
        return self.predict_batch([item_text], [headline], [summary], pub_dates=[pub_date])[0]
