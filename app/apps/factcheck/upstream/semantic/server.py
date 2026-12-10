"""Semantic search service for Evidence Desk (bge-m3 embeddings, CPU, vectors held in memory).

Listens on 127.0.0.1 only. The Node backend owns all product data; this process only stores one vector per document id
and answers nearest-neighbour queries.

  GET  /status
  POST /upsert  {"collection": "factchecks", "docs": [{"id": "...", "text": "...", "ts": 1700000000}]}  -> embeds ids not yet stored
  POST /search  {"collection": "...", "texts": ["..."], "k": 30, "min_ts": 0}                          -> [{"id", "score"}] best first
  POST /prune   {"collection": "news", "min_ts": 1700000000}                                           -> drops older vectors
  POST /ids     {"collection": "news"}                                                                  -> every stored id (lets the backend find gaps)
  POST /propaganda {"text": "..."}                                                                   -> propaganda technique spans, per-technique max probability, p_prop (opt-in, loaded on first use)
  POST /rerank  {"query": "...", "docs": ["...", ...]}                                                  -> [score 0..1] how well each doc answers the query

Vectors are L2-normalised, kept as float16 on disk (data/vec/<collection>.npz) and float32 in memory.
"""
import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Huge pages are off for this process. On the shared host every huge-page request starts a memory compaction that almost always
# fails (millions of failed attempts), and those stalls count as memory pressure: systemd-oomd then kills all of the user's services.
os.environ.setdefault("NUMPY_MADVISE_HUGEPAGE", "0")      # must be set before numpy is imported
try:
    import ctypes
    ctypes.CDLL(None, use_errno=True).prctl(41, 1, 0, 0, 0)   # PR_SET_THP_DISABLE
except Exception:  # noqa: BLE001  not Linux, or not allowed: carry on
    pass

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("EDUI_VEC_DIR", os.path.join(HERE, "..", "data", "vec"))
PORT = int(os.environ.get("EDUI_SEM_PORT", "8768"))
THREADS = int(os.environ.get("EDUI_SEM_THREADS", "12"))
MODEL = os.environ.get("EDUI_SEM_MODEL", "BAAI/bge-m3")
MAX_LEN = int(os.environ.get("EDUI_SEM_MAXLEN", "128"))
BATCH = 32
DIM = 1024            # bge-m3 vector size
SAVE_EVERY = 60.0     # saves only run when something changed; the service is killed from outside now and then, so keep the loss window short
MAX_BODY = 8 * 1024 * 1024
MAX_DOCS = 512
MAX_TEXT = 1500
RERANK = os.environ.get("EDUI_RERANK", "1") != "0"
RERANK_MODEL = os.environ.get("EDUI_RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
RERANK_MAX_DOCS = 64

# Shared / hosted models. Each is optional: leave the URL empty and the model runs inside this process, as before.
#   EDUI_EMBED_URL   OpenAI-style embeddings endpoint serving bge-m3, e.g. http://192.168.200.22:11450/v1  (requests are cut to MAX_LEN tokens,
#                    the same cut the local model makes, so vectors stay compatible with the ones already stored)
#   EDUI_RERANK_URL  models service (models-service/service.py), e.g. http://10.10.180.241:8771  -> POST /rerank
#   EDUI_PROP_URL    the same service                                                             -> POST /propaganda
# If a remote call fails and EDUI_REMOTE_FALLBACK is not 0, the local model answers instead (it is loaded on first use).
EMBED_URL = os.environ.get("EDUI_EMBED_URL", "").rstrip("/")
EMBED_NAME = os.environ.get("EDUI_EMBED_NAME", "bge-m3")
RERANK_URL = os.environ.get("EDUI_RERANK_URL", "").rstrip("/")
PROP_URL = os.environ.get("EDUI_PROP_URL", "").rstrip("/")
REMOTE_FALLBACK = os.environ.get("EDUI_REMOTE_FALLBACK", "1") != "0"
# Optional first pass before the re-ranker (EDUI_RERANK_PRE_URL): a fast shared re-ranker (OpenAI/Jina-style POST /v1/rerank) scores every
# candidate, and only its best EDUI_RERANK_PRE_KEEP, plus the first EDUI_RERANK_KEEP_FIRST candidates in the order they were sent
# (the backend sends them best-first), go to the real re-ranker. The others get score 0.0 (dropped, as if scored unrelated).
# Any failure of the first pass means every candidate goes to the real re-ranker, as without it.
RERANK_PRE_URL = os.environ.get("EDUI_RERANK_PRE_URL", "").rstrip("/")
RERANK_PRE_MODEL = os.environ.get("EDUI_RERANK_PRE_MODEL", "bge-reranker")
RERANK_PRE_KEEP = int(os.environ.get("EDUI_RERANK_PRE_KEEP", "16"))
RERANK_KEEP_FIRST = int(os.environ.get("EDUI_RERANK_KEEP_FIRST", "8"))
REMOTE_TIMEOUT = {"embed": float(os.environ.get("EDUI_EMBED_TIMEOUT_S", "20")), "rerank": float(os.environ.get("EDUI_RERANK_TIMEOUT_S", "10")),
                  "prop": float(os.environ.get("EDUI_PROP_TIMEOUT_S", "20")), "rerank_pre": float(os.environ.get("EDUI_RERANK_PRE_TIMEOUT_S", "5"))}
_remote = {k: {"calls": 0, "failures": 0, "fallbacks": 0, "last_error": None} for k in ("embed", "rerank", "prop", "rerank_pre")}


def _post_json(url, body, timeout):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _remote_call(kind, url, body):
    """One call to a remote model; counts it. Raises on failure (the caller decides about the local fallback)."""
    st = _remote[kind]
    st["calls"] += 1
    try:
        out = _post_json(url, body, REMOTE_TIMEOUT[kind])
        st["last_error"] = None
        return out
    except Exception as e:  # noqa: BLE001
        st["failures"] += 1
        st["last_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
        raise

# GPU use is opportunistic: only for bulk indexing, only while there is clear headroom, never above a hard cap, and the
# memory is handed back as soon as the work is done or someone else needs it. Queries run on CPU unless the GPU is already loaded.
GPU_MODE = os.environ.get("EDUI_SEM_GPU", "off")             # off (default) | auto: opt-in only
GPU_LOAD_MIN_FREE_GB = float(os.environ.get("EDUI_GPU_LOAD_MIN_FREE_GB", "3.2"))   # free memory needed before loading
GPU_FLOOR_FREE_GB = float(os.environ.get("EDUI_GPU_FLOOR_FREE_GB", "1.0"))         # below this, give the GPU back at once
GPU_CAP_GB = float(os.environ.get("EDUI_GPU_CAP_GB", "2.5"))                      # hard per-process allocation cap
GPU_IDLE_S = float(os.environ.get("EDUI_GPU_IDLE_S", "45"))                      # release after this long without bulk work

os.makedirs(DATA, exist_ok=True)
_model = None
_model_init = threading.Lock()
_model_lock = threading.Lock()      # one encode at a time; bulk upserts are small batches so searches slip in between
_cols = {}
_cols_lock = threading.Lock()
_gpu = None
_gpu_lock = threading.Lock()
_gpu_retry_at = 0.0
_gpu_last_used = 0.0
_gpu_state = {"loaded": False, "last_error": None, "bulk_batches": 0, "backoffs": 0}


def _free_gb():
    import torch
    return torch.cuda.mem_get_info()[0] / 2 ** 30


def _unload_gpu(reason):
    """Hand the GPU memory back. Caller holds _gpu_lock."""
    global _gpu, _gpu_retry_at
    if _gpu is None:
        return
    try:
        import gc
        import torch
        del _gpu
        _gpu = None
        gc.collect()
        torch.cuda.empty_cache()
    finally:
        _gpu = None
        _gpu_state["loaded"] = False
        _gpu_retry_at = time.time() + 90
        print("gpu released (%s)" % reason, flush=True)


def _gpu_model(allow_load):
    """The GPU model if it may be used right now, else None. Checks memory pressure on every call. Caller holds _gpu_lock."""
    global _gpu, _gpu_retry_at
    if GPU_MODE != "auto":
        return None
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        if _gpu is not None:
            if _free_gb() < GPU_FLOOR_FREE_GB:
                _gpu_state["backoffs"] += 1
                _unload_gpu("memory pressure: %.1f GB free" % _free_gb())
                return None
            return _gpu
        if not allow_load or time.time() < _gpu_retry_at:
            return None
        free = _free_gb()
        if free < GPU_LOAD_MIN_FREE_GB:
            _gpu_retry_at = time.time() + 60
            return None
        total = torch.cuda.mem_get_info()[1] / 2 ** 30
        torch.cuda.set_per_process_memory_fraction(min(1.0, GPU_CAP_GB / total))
        from sentence_transformers import SentenceTransformer
        m = SentenceTransformer(MODEL, device="cuda", model_kwargs={"torch_dtype": torch.float16})
        m.max_seq_length = MAX_LEN
        _gpu = m
        _gpu_state["loaded"] = True
        print("gpu model loaded (%.1f GB free before, capped at %.1f GB)" % (free, GPU_CAP_GB), flush=True)
        return _gpu
    except Exception as e:  # noqa: BLE001  any GPU trouble means: use the CPU
        _gpu_state["last_error"] = type(e).__name__ + ": " + str(e)[:100]
        try:
            _unload_gpu("error")
        except Exception:  # noqa: BLE001
            pass
        _gpu_retry_at = time.time() + 300
        return None


def model():
    global _model
    with _model_init:
        if _model is None:
            import torch
            torch.set_num_threads(THREADS)
            from sentence_transformers import SentenceTransformer
            # bf16 uses the CPU's AMX units: about 2.5x faster, vectors agree with fp32 to cosine > 0.998
            m = SentenceTransformer(MODEL, device="cpu", model_kwargs={"torch_dtype": torch.bfloat16})
            m.max_seq_length = MAX_LEN
            _model = m
    return _model


_rr = None
_rr_init = threading.Lock()
_rr_lock = threading.Lock()


def reranker():
    """Cross-encoder that reads the claim and a candidate together. Loaded once, CPU, bf16."""
    global _rr
    with _rr_init:
        if _rr is None:
            import torch
            from sentence_transformers import CrossEncoder
            m = CrossEncoder(RERANK_MODEL, device="cpu", model_kwargs={"torch_dtype": torch.bfloat16}, max_length=256)
            m.model.to(torch.bfloat16)        # every weight the same precision, whatever else was loading at the time
            _rr = m
    return _rr


def pre_select(query, docs):
    """Indexes of the candidates that go to the real re-ranker, or None to send them all (no first pass configured, few candidates, or it failed)."""
    n = len(docs)
    if not RERANK_PRE_URL or n <= RERANK_PRE_KEEP + RERANK_KEEP_FIRST:
        return None
    try:
        r = _remote_call("rerank_pre", RERANK_PRE_URL + "/v1/rerank", {"model": RERANK_PRE_MODEL, "query": query, "documents": docs})
        sc = [None] * n
        for x in r["results"]:
            sc[int(x["index"])] = float(x["relevance_score"])
        if any(s is None for s in sc):
            raise ValueError("missing scores")
    except Exception:  # noqa: BLE001  recorded by _remote_call; send everything instead
        _remote["rerank_pre"]["fallbacks"] += 1
        return None
    best = sorted(range(n), key=lambda i: -sc[i])[:RERANK_PRE_KEEP]
    return sorted(set(best) | set(range(RERANK_KEEP_FIRST)))


def rerank(query, docs):
    q = _safe(query)[:600]
    ds = [_safe(d)[:900] for d in docs]
    sel = pre_select(q, ds)
    if sel is None:
        return _rerank_second(q, ds)
    out = [0.0] * len(ds)
    for i, s in zip(sel, _rerank_second(q, [ds[i] for i in sel])):
        out[i] = s
    return out


def _rerank_second(query, docs):
    pairs = [(query, d) for d in docs]
    if RERANK_URL:
        try:
            sc = _remote_call("rerank", RERANK_URL + "/rerank", {"query": pairs[0][0] if pairs else "", "docs": [p[1] for p in pairs]})["scores"]
            if len(sc) != len(pairs):
                raise ValueError("wrong number of scores")
            return [round(float(x), 4) for x in sc]
        except Exception:  # noqa: BLE001  recorded by _remote_call
            if not REMOTE_FALLBACK:
                raise
            _remote["rerank"]["fallbacks"] += 1
    m = reranker()
    with _rr_lock:
        sc = m.predict(pairs, batch_size=16, show_progress_bar=False)
    return [round(float(x), 4) for x in sc]


# ---- propaganda span encoder (pre-annotation) ---------------------------------------------------------------------------------
# The fine-tuned span encoder of the FNP project, run on the CPU. It is large (the weights alone are 1.2 GB), so it is loaded on the
# first request only and given back after PROP_IDLE_S without use. EDUI_PROP=0 turns it off.
PROP = os.environ.get("EDUI_PROP", "1") != "0"
PROP_FILE = os.environ.get("EDUI_PROP_FILE", "/home/hariramanan/NTRO/FakeNewsPropoganda/fnp/llm/propaganda_enc.py")
PROP_IDLE_S = float(os.environ.get("EDUI_PROP_IDLE_S", "90"))
PROP_MAX_CHARS = 6000
_prop = None
_prop_used = 0.0
_prop_init = threading.Lock()
_prop_lock = threading.Lock()


def _prop_loader(mod):
    """The encoder module's own loader holds the 1.2 GB checkpoint and the model in memory at the same time. This one maps the file instead:
    the same weights and the same results (checked on 40 texts), about 1.2 GB lower at its peak. (Half precision was tried and rejected: its results differ.)"""
    import functools
    import importlib.util

    def load():
        import torch
        s23 = importlib.util.spec_from_file_location("prop_s23", mod.ROOT / "scripts/23_train_span_encoder.py")
        m = importlib.util.module_from_spec(s23)
        s23.loader.exec_module(m)
        ck = torch.load(mod.CKPT, map_location="cpu", mmap=True)
        model = m.SpanTagger()
        model.encoder.load_state_dict(ck["encoder"])
        model.head.load_state_dict(ck["head"])
        model.eval()
        tok = m.AutoTokenizer.from_pretrained(f"{m.BASE}/tokenizer")
        thr = ck["thr"]
        del ck
        return m, model, tok, thr

    return functools.lru_cache(maxsize=1)(load)


def propaganda(text):
    """{spans: [{start, end, technique, confidence, strong}], techniques: {name: max prob}, p_prop, n_tokens, too_short}; offsets are Unicode code points, the same unit the review labels use."""
    global _prop, _prop_used
    if PROP_URL:
        try:
            r = _remote_call("prop", PROP_URL + "/propaganda", {"text": _safe(text)[:PROP_MAX_CHARS]})
            if not isinstance(r, dict) or "spans" not in r:
                raise ValueError("unexpected answer")
            return r
        except Exception:  # noqa: BLE001  recorded by _remote_call
            if not REMOTE_FALLBACK:
                raise
            _remote["prop"]["fallbacks"] += 1
    with _prop_init:
        if _prop is None:
            import importlib.util
            spec = importlib.util.spec_from_file_location("edui_prop_enc", PROP_FILE)
            _prop = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_prop)
            _prop._load = _prop_loader(_prop)
        mod = _prop
        _prop_used = time.time()
    t = _safe(text)[:PROP_MAX_CHARS]
    with _prop_lock:
        r = mod.analyse_enc("x", t)
    _prop_used = time.time()
    spans = [{"start": int(x["start"]), "end": int(x["end"]), "technique": x["technique"],
              "confidence": round(float(x["confidence"]), 4), "strong": bool(x["strong"])} for x in r["spans"]]
    return {"spans": spans, "techniques": r["technique_probs"], "p_prop": r["p_prop"], "n_tokens": r["n_tokens"], "too_short": bool(r["too_short"])}


def _prop_idle_unload():
    global _prop
    with _prop_init:
        if _prop is not None and time.time() - _prop_used > PROP_IDLE_S and _prop_lock.acquire(blocking=False):
            try:
                try:
                    _prop._load.cache_clear()
                except Exception:   # noqa: BLE001
                    pass
                _prop = None
            finally:
                _prop_lock.release()
            import gc
            gc.collect()
            try:
                import ctypes
                ctypes.CDLL("libc.so.6").malloc_trim(0)
            except Exception:   # noqa: BLE001
                pass
            print("propaganda encoder unloaded (idle)", flush=True)


def _safe(t):
    return t[:MAX_TEXT].encode("utf-8", "replace").decode("utf-8", "replace")   # drops lone surrogates


def _run(m, texts, batch):
    return m.encode([_safe(t) for t in texts], batch_size=batch, normalize_embeddings=True,
                    show_progress_bar=False, convert_to_numpy=True)


def _embed_remote(texts):
    """Vectors from the shared bge-m3, cut to MAX_LEN tokens like the local model, L2-normalised. Raises on any problem."""
    out = []
    for i in range(0, len(texts), BATCH):
        part = [_safe(t) for t in texts[i:i + BATCH]]
        r = _remote_call("embed", EMBED_URL + "/embeddings", {"model": EMBED_NAME, "input": part, "truncate_prompt_tokens": MAX_LEN})
        rows = sorted(r["data"], key=lambda d: d["index"])
        if len(rows) != len(part):
            raise ValueError("wrong number of vectors")
        out.append(np.array([d["embedding"] for d in rows], dtype=np.float32))
    v = np.concatenate(out) if out else np.zeros((0, DIM), dtype=np.float32)
    if v.ndim != 2 or v.shape[1] != DIM or not np.isfinite(v).all():
        raise ValueError("unexpected vector shape")
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def encode(texts, bulk=False):
    global _gpu_last_used
    if EMBED_URL:
        try:
            return _embed_remote(texts)
        except Exception:  # noqa: BLE001  recorded by _remote_call (or a bad answer: counted here)
            if not REMOTE_FALLBACK:
                raise
            _remote["embed"]["fallbacks"] += 1
    v = None
    with _gpu_lock:
        g = _gpu_model(allow_load=bulk)
        if g is not None:
            try:
                v = _run(g, texts, 64)
                _gpu_last_used = time.time()
                if bulk:
                    _gpu_state["bulk_batches"] += 1
            except Exception as e:  # noqa: BLE001  out of memory or anything else: back off and use the CPU for this batch
                _gpu_state["backoffs"] += 1
                _gpu_state["last_error"] = type(e).__name__
                _unload_gpu("error during encode")
                v = None
    if v is None:
        m = model()
        with _model_lock:
            v = _run(m, texts, BATCH)
    v = v.astype(np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


class Collection:
    """One set of vectors. The matrix lives in a file (<name>.f32, float32, over-allocated) that is memory-mapped, not read into the
    process: the operating system keeps the recently used pages in its file cache and can drop them when the host needs memory,
    so the service's own (anonymous) memory no longer grows with the archive. Row ids and times are small and stay in memory;
    they are saved next to it in <name>.meta.npz. Rows below len(ids) are real, the rest of the file is spare room."""

    def __init__(self, name):
        self.name = name
        self.legacy = os.path.join(DATA, name + ".npz")           # older format: float16 rows in one archive, read fully into memory
        self.vpath = os.path.join(DATA, name + ".f32")
        self.mpath = os.path.join(DATA, name + ".meta.npz")
        self.lock = threading.RLock()
        self.ids = []
        self.index = {}
        self.ts = np.zeros(0, dtype=np.int64)
        self.vec = np.zeros((0, DIM), dtype=np.float32)
        self.dirty = False
        self.saved_at = time.time()
        self._load()

    GROW = 16384

    def _map(self, path, rows):
        return np.memmap(path, dtype=np.float32, mode="r+", shape=(rows, DIM))

    def _reserve(self, need):
        """Make room for `need` rows. Caller holds the lock. The file only ever grows here (a search already running keeps reading
        its own mapping, and shrinking a mapped file would crash it)."""
        if need <= len(self.vec):
            return
        cap = need + self.GROW
        n = len(self.ids)
        if isinstance(self.vec, np.memmap):
            self.vec.flush()
        with open(self.vpath, "r+b" if os.path.exists(self.vpath) else "wb") as f:
            f.truncate(cap * DIM * 4)
        self.vec = self._map(self.vpath, cap)
        ts = np.zeros(cap, dtype=np.int64)
        ts[:n] = self.ts[:n]
        self.ts = ts

    def _write_meta(self, ids, ts):
        tmp = self.mpath + ".tmp.npz"
        np.savez(tmp, ids=np.array(ids, dtype=str), ts=ts)
        os.replace(tmp, self.mpath)

    def _migrate(self):
        """One-time conversion of the older float16 archive into the mapped float32 file, in slices (no second full-size copy)."""
        z = np.load(self.legacy, allow_pickle=False)
        ids = [str(x) for x in z["ids"].tolist()]
        v16, ts = z["vec"], z["ts"]
        n = len(ids)
        tmp = self.vpath + ".tmp"
        with open(tmp, "wb") as f:
            f.truncate((n + self.GROW) * DIM * 4)
        m = np.memmap(tmp, dtype=np.float32, mode="r+", shape=(n + self.GROW, DIM))
        for i in range(0, n, 20000):
            j = min(i + 20000, n)
            m[i:j] = v16[i:j]
        m.flush()
        del m, v16
        os.replace(tmp, self.vpath)
        self._write_meta(ids, ts.astype(np.int64))
        os.replace(self.legacy, self.legacy + ".legacy")           # kept as a backup, never read again

    def _load(self):
        try:
            if not os.path.exists(self.mpath):
                if not os.path.exists(self.legacy):
                    return
                self._migrate()
            z = np.load(self.mpath, allow_pickle=False)
            ids = [str(x) for x in z["ids"].tolist()]
            ts = z["ts"]
            n = len(ids)
            rows = os.path.getsize(self.vpath) // (DIM * 4)
            if rows < n:
                raise ValueError("vector file shorter than the id list")
            self.vec = self._map(self.vpath, rows)
            self.ts = np.zeros(rows, dtype=np.int64)
            self.ts[:n] = ts
            self.ids = ids
            self.index = {d: i for i, d in enumerate(ids)}
        except Exception as e:  # a damaged file starts the collection empty; the backend re-sends everything
            print("collection %s unreadable (%s: %s); starting empty" % (self.name, type(e).__name__, str(e)[:80]), file=sys.stderr)
            for path in (self.mpath, self.vpath, self.legacy):       # keep the unreadable files: the next save would otherwise overwrite them
                try:
                    if os.path.exists(path):
                        os.replace(path, path + ".unreadable-%d" % int(time.time()))
                except OSError:
                    pass
            self.ids, self.index = [], {}
            self.ts = np.zeros(0, dtype=np.int64)
            self.vec = np.zeros((0, DIM), dtype=np.float32)

    def save(self):
        with self.lock:
            if not self.dirty:
                return
            n = len(self.ids)
            ids = list(self.ids)
            ts = self.ts[:n].copy()
            vec = self.vec
            self.dirty = False
        if isinstance(vec, np.memmap):
            vec.flush()                       # the rows reach the file before the id list that points at them does
        self._write_meta(ids, ts)
        self.saved_at = time.time()

    def upsert(self, docs):
        fresh = []
        with self.lock:
            for d in docs:
                i = str(d.get("id") or "")
                t = str(d.get("text") or "").strip()
                if i and t and i not in self.index:
                    fresh.append((i, t, int(d.get("ts") or 0)))
        if not fresh:
            return 0
        v = encode([t for _, t, _ in fresh], bulk=True)
        with self.lock:
            keep = [k for k, (i, _, _) in enumerate(fresh) if i not in self.index]
            if not keep:
                return 0
            base = len(self.ids)
            self._reserve(base + len(keep))
            self.ts[base:base + len(keep)] = [fresh[k][2] for k in keep]
            self.vec[base:base + len(keep)] = v[keep]
            for n, k in enumerate(keep):
                self.index[fresh[k][0]] = base + n
                self.ids.append(fresh[k][0])          # the id list grows last: readers only look at rows below its length
            self.dirty = True
            return len(keep)

    def search(self, texts, k, min_ts):
        with self.lock:
            n = len(self.ids)
            if n == 0:
                return []
            vec, ts, ids = self.vec, self.ts, self.ids
        q = encode(texts)
        best = {}
        for row in q:
            sc = np.asarray(vec[:n]) @ row
            if min_ts:
                sc = np.where(ts[:n] >= min_ts, sc, -1.0)
            kk = min(k, n)
            top = np.argpartition(-sc, kk - 1)[:kk]
            for j in top:
                s = float(sc[j])
                if s > -0.5 and (ids[j] not in best or s > best[ids[j]]):
                    best[ids[j]] = s
        return sorted(({"id": i, "score": round(s, 4)} for i, s in best.items()), key=lambda r: -r["score"])[:k]

    def prune(self, min_ts):
        with self.lock:
            n = len(self.ids)
            keep = self.ts[:n] >= min_ts
            dropped = int((~keep).sum())
            if dropped:
                rows = np.flatnonzero(keep)
                m = len(rows)
                tmp = self.vpath + ".tmp"
                with open(tmp, "wb") as f:
                    f.truncate((m + self.GROW) * DIM * 4)
                new = np.memmap(tmp, dtype=np.float32, mode="r+", shape=(m + self.GROW, DIM))
                for i in range(0, m, 20000):
                    j = min(i + 20000, m)
                    new[i:j] = self.vec[rows[i:j]]
                new.flush()
                os.replace(tmp, self.vpath)        # a search that is running keeps reading the old file until it finishes
                ts = np.zeros(m + self.GROW, dtype=np.int64)
                ts[:m] = self.ts[:n][keep]
                self.ids = [d for d, ok in zip(self.ids, keep) if ok]
                self.index = {d: i for i, d in enumerate(self.ids)}
                self.vec, self.ts = new, ts
                self.dirty = True
            return dropped

def col(name):
    if not name or not name.replace("_", "").isalnum() or len(name) > 40:
        raise ValueError("bad collection name")
    with _cols_lock:
        if name not in _cols:
            _cols[name] = Collection(name)
        return _cols[name]


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/status":
            names = set(_cols)
            for f in os.listdir(DATA):
                if f.endswith(".meta.npz") and not f.endswith(".tmp.npz"):
                    names.add(f[:-9])
                elif f.endswith(".npz") and not f.endswith(".tmp.npz") and not f.endswith(".meta.npz"):
                    names.add(f[:-4])
            gpu = dict(_gpu_state)
            try:
                if GPU_MODE == "auto":
                    import torch
                    gpu["free_gb"] = round(torch.cuda.mem_get_info()[0] / 2 ** 30, 1) if torch.cuda.is_available() else None
            except Exception:  # noqa: BLE001
                pass
            self._send(200, {"ok": True, "model": MODEL, "loaded": _model is not None, "gpu": gpu,
                             "rerank": {"enabled": RERANK, "model": RERANK_MODEL, "loaded": _rr is not None},
                             "remote": {"embed": {"url": EMBED_URL or None, **_remote["embed"]}, "rerank": {"url": RERANK_URL or None, **_remote["rerank"]},
                                        "prop": {"url": PROP_URL or None, **_remote["prop"]}, "fallback": REMOTE_FALLBACK,
                                        "rerank_pre": {"url": RERANK_PRE_URL or None, "keep": RERANK_PRE_KEEP, "keep_first": RERANK_KEEP_FIRST, **_remote["rerank_pre"]}},
                             "collections": {n: len(col(n).ids) for n in sorted(names)}})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > MAX_BODY:
                return self._send(413, {"error": "too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/rerank":
                if not RERANK:
                    return self._send(404, {"error": "reranker disabled"})
                docs = [str(d) for d in (body.get("docs") or [])]
                if len(docs) > RERANK_MAX_DOCS:
                    return self._send(413, {"error": "too many docs"})
                query = str(body.get("query") or "").strip()
                return self._send(200, {"scores": rerank(query, docs) if query and docs else [0.0] * len(docs)})
            if self.path == "/propaganda":
                if not PROP:
                    return self._send(404, {"error": "propaganda encoder disabled"})
                text = str(body.get("text") or "").strip()
                return self._send(200, propaganda(text) if len(text) >= 8 else {"spans": [], "techniques": {}, "p_prop": None, "n_tokens": 0, "too_short": True})
            c = col(str(body.get("collection") or ""))
            if self.path == "/ids":
                with c.lock:
                    return self._send(200, {"ids": list(c.ids)})
            if self.path == "/upsert":
                docs = body.get("docs") or []
                if len(docs) > MAX_DOCS:
                    return self._send(413, {"error": "too many docs"})
                added = c.upsert(docs)
                return self._send(200, {"added": added, "total": len(c.ids)})
            if self.path == "/search":
                texts = [str(t) for t in (body.get("texts") or [])][:4]
                texts = [t for t in texts if t.strip()]
                if not texts:
                    return self._send(200, {"results": []})
                k = max(1, min(int(body.get("k") or 30), 200))
                return self._send(200, {"results": c.search(texts, k, int(body.get("min_ts") or 0))})
            if self.path == "/prune":
                return self._send(200, {"dropped": c.prune(int(body.get("min_ts") or 0))})
            return self._send(404, {"error": "not found"})
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            return self._send(400, {"error": str(e)[:120]})
        except Exception as e:  # noqa: BLE001
            print("error", type(e).__name__, str(e)[:200], file=sys.stderr, flush=True)
            return self._send(500, {"error": "internal error"})


def _trim():
    """Hand freed heap memory back to the operating system (glibc keeps it otherwise, which is most of what a long-running Python service holds on to)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:   # noqa: BLE001
        pass


def saver(stop):
    last_trim = time.time()
    while not stop.wait(15):
        if time.time() - last_trim > 60:
            _trim()
            last_trim = time.time()
        if _prop is not None:
            _prop_idle_unload()
        if _gpu is not None and time.time() - _gpu_last_used > GPU_IDLE_S:      # no bulk work for a while: give the GPU back
            with _gpu_lock:
                if _gpu is not None and time.time() - _gpu_last_used > GPU_IDLE_S:
                    _unload_gpu("idle")
        with _cols_lock:
            cs = list(_cols.values())
        for c in cs:
            if c.dirty and time.time() - c.saved_at >= SAVE_EVERY:
                c.save()


def main():
    stop = threading.Event()
    srv = ThreadingHTTPServer((os.environ.get("EDUI_SEM_HOST", "127.0.0.1"), PORT), H)
    srv.daemon_threads = True
    threading.Thread(target=saver, args=(stop,), daemon=True).start()
    def warm():                                            # one after the other, the second one later: start-up is the heaviest moment
        if not EMBED_URL:                                  # a hosted model needs no local copy; it is loaded only if a fallback is needed
            model()
        if RERANK and not RERANK_URL:
            time.sleep(float(os.environ.get("EDUI_RERANK_DELAY", "90")))
            reranker()
    threading.Thread(target=warm, daemon=True).start()

    def bye(*_):
        stop.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    print("semantic service on 127.0.0.1:%d (%s, %d threads)" % (PORT, MODEL, THREADS), flush=True)
    srv.serve_forever()
    with _cols_lock:
        for c in _cols.values():
            c.save()


if __name__ == "__main__":
    main()
