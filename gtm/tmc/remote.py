"""Hosted-model client: the bge-m3 encoder and the five A0r heads run on the model server instead of in this process.

Settings (process env, then <project>/.env; see .env.example):
  TMC_MODEL_BACKEND     remote (default in this package) | local (old behaviour: load bge-m3 + the heads from assets/, needs torch)
  TMC_MODEL_SERVER_URL  e.g. http://10.10.180.68:8400          TMC_MODEL_SERVER_KEY  the X-API-Key
  TMC_MODEL_TIMEOUT_S (600) per request    TMC_MODEL_RETRY_WINDOW_S (300) how long one request keeps retrying while the server is down / 5xx / 429
Endpoints used: POST /v1/embed (bge-m3, max_len 8192), POST /v1/a0/probabilities (the 5-seed heads), GET /v1/a0/info (head checksums + encoder identity).
Only requests + numpy are needed here: no torch, transformers, sentence-transformers or safetensors."""
import base64
import sys
import time

import numpy as np

from config.settings import get


def is_remote():
    return (get("TMC_MODEL_BACKEND", "remote") or "remote").strip().lower() == "remote"


def _cfg():
    url = (get("TMC_MODEL_SERVER_URL") or "").rstrip("/")
    if not url:
        raise RuntimeError("TMC_MODEL_SERVER_URL is not set (env or <project>/.env); set TMC_MODEL_BACKEND=local to load the models in-process")
    return url, get("TMC_MODEL_SERVER_KEY") or "", float(get("TMC_MODEL_TIMEOUT_S", "600")), float(get("TMC_MODEL_RETRY_WINDOW_S", "300"))


def _call(method, path, payload=None):
    import requests
    url, key, timeout, window = _cfg()
    last, attempt, deadline = None, 0, time.time() + window
    while True:
        try:
            r = requests.request(method, url + path, json=payload, headers={"X-API-Key": key}, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as e:
            last = e
        else:
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429 or r.status_code >= 500:
                last = RuntimeError(f"{path}: HTTP {r.status_code}: {r.text[:300]}")
            else:
                raise RuntimeError(f"{path}: HTTP {r.status_code}: {r.text[:500]}")      # 4xx: not retried (bad key, bad request)
        wait = min(15, 2 ** attempt); attempt += 1
        if time.time() + wait > deadline:
            raise RuntimeError(f"{path}: model server unavailable for {window:.0f}s ({attempt} attempts): {last}")
        print(f"[model-server] {path}: {type(last).__name__}, retry {attempt} in {wait}s", file=sys.stderr, flush=True)
        time.sleep(wait)


def info(_cache={}):
    if "v" not in _cache:
        _cache["v"] = _call("GET", "/v1/a0/info")
    return _cache["v"]


def embed(texts, max_len=8192, chunk=16):
    """bge-m3 CLS vectors, L2-normalised, float16 -> float32 [n, 1024] (what SentenceTransformer(..., max_seq_length=8192).encode(normalize_embeddings=True) returns)"""
    texts = list(texts)
    out = []
    for i in range(0, len(texts), chunk):
        r = _call("POST", "/v1/embed", {"texts": texts[i:i + chunk], "max_len": max_len, "token_budget": 24000})
        out.append(np.frombuffer(base64.b64decode(r["data"]), dtype=np.float16).reshape(r["shape"]).astype(np.float32))
    return np.concatenate(out, 0) if out else np.zeros((0, 1024), np.float32)


def a0_probabilities(E, chunk=256):
    """{tier: float32 [n, C]}: mean 5-seed softmax of the frozen heads, computed on the server"""
    E = np.ascontiguousarray(E, dtype=np.float32)
    parts = {}
    for i in range(0, len(E), chunk):
        part = np.ascontiguousarray(E[i:i + chunk])
        r = _call("POST", "/v1/a0/probabilities", {"shape": list(part.shape), "dtype": "float32", "data": base64.b64encode(part.tobytes()).decode()})["tiers"]
        for t, v in r.items():
            parts.setdefault(t, []).append(np.frombuffer(base64.b64decode(v["data"]), dtype=np.float32).reshape(v["shape"]))
    return {t: np.concatenate(v, 0) for t, v in parts.items()}
