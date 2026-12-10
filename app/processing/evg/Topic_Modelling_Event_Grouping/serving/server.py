"""GPU model server: hosts every neural model the daily pipeline calls and exposes them over HTTP.

  python -m uvicorn serving.server:app --host 0.0.0.0 --port 8400        (see serving/run_server.sh)

Endpoints (all POST JSON, header X-API-Key; GET /health is open):
  /v1/segment           T1 ModernBERT unit tagger   {"articles":[{"units":[{text,is_separator,...}]}]}       -> {"results":[{items,article_confidence,low_confidence,p_news,p_link}]}
  /v1/prepare_units     pipeline's deterministic splitter   {"texts":[...]}                                    -> {"results":[{"text","units"}]}
  /v1/embed             BGE-M3 CLS embeddings (L2-normalised, fp16)  {"texts","max_len","token_budget"}        -> {"shape","dtype","data"(base64)}
  /v1/frames            T3 GLiNER + DeBERTa linker (+role verifier if present)  {"items":[{text,headline,summary,pub_date}]} -> {"frames":[...]}
  /v1/dynamic-entities  M2 GLiNER (98 entity types)  {"texts","domains"}                                       -> {"results":[[{type,text,start,end,score,domain}]]}
  /v1/rerank            bge-reranker-v2-m3 (zero-shot)  {"pairs":[[text_a,text_b],...],"max_len"}              -> {"scores":[...]}
Models load lazily on first use (MODEL_SERVER_PRELOAD=seg,embed,frames,dyn,rerank loads them at start-up). One lock serialises GPU work
(the GPU is shared with other jobs); requests queue and the queue depth is reported by /health.

Env: MODEL_SERVER_KEY (required unless MODEL_SERVER_ALLOW_NOAUTH=1), MODEL_SERVER_PRELOAD, MODEL_SERVER_MAX_ITEMS (per-request cap, default 512)."""
import os, sys, time, base64, threading, pathlib, logging
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["MODEL_BACKEND"] = "local"                      # the server always runs the models itself
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
import torch
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import config

log = logging.getLogger("model_server")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

KEY = os.environ.get("MODEL_SERVER_KEY", "")
if not KEY and os.environ.get("MODEL_SERVER_ALLOW_NOAUTH") != "1":
    raise RuntimeError("MODEL_SERVER_KEY is not set (set it, or MODEL_SERVER_ALLOW_NOAUTH=1 for a closed network)")
MAX_ITEMS = int(os.environ.get("MODEL_SERVER_MAX_ITEMS", "512"))

_GPU = threading.Lock()                                    # one GPU job at a time
_waiting = 0
_wlock = threading.Lock()
_models = {}
_mlock = threading.Lock()
_stats = {"started": time.time(), "requests": {}, "errors": 0}


def _clean(o):
    """make a result JSON-safe (numpy scalars/arrays, tuples, non-str keys)"""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    return o


def _get(name):
    with _mlock:
        if name not in _models:
            t = time.time(); log.info("loading %s ...", name)
            if name == "seg":
                from seg.predict import Segmenter
                _models[name] = Segmenter(device="cuda")
            elif name == "embed":
                from cls import embed as E
                E._load(); _models[name] = E
            elif name == "frames":
                from ext.predict import FrameExtractor
                _models[name] = FrameExtractor()
            elif name == "dyn":
                from norm import dynamic as DY
                DY._load(); DY._cfg(); _models[name] = DY
            elif name == "rerank":
                from transformers import AutoTokenizer, AutoModelForSequenceClassification
                tok = AutoTokenizer.from_pretrained("BAAI/bge-reranker-v2-m3")
                mdl = AutoModelForSequenceClassification.from_pretrained("BAAI/bge-reranker-v2-m3", dtype=torch.float16).to("cuda").eval()
                _models[name] = (tok, mdl)
            else:
                raise KeyError(name)
            log.info("loaded %s in %.1fs", name, time.time() - t)
        return _models[name]


class _Locked:
    """context: wait for the GPU lock, track queue depth"""
    def __enter__(self):
        global _waiting
        with _wlock:
            _waiting += 1
        _GPU.acquire()
        with _wlock:
            _waiting -= 1
        return self

    def __exit__(self, *a):
        _GPU.release()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


app = FastAPI(title="News pipeline model server", version="1.0")


def _auth(x_api_key):
    if KEY and x_api_key != KEY:
        raise HTTPException(status_code=401, detail="bad or missing X-API-Key")


def _cap(n):
    if n > MAX_ITEMS:
        raise HTTPException(status_code=413, detail=f"too many items in one request ({n} > {MAX_ITEMS}); split the request")


@app.middleware("http")
async def _count(request: Request, call_next):
    t = time.time()
    try:
        resp = await call_next(request)
    except Exception:  # noqa: BLE001
        _stats["errors"] += 1; raise
    r = _stats["requests"].setdefault(request.url.path, {"n": 0, "seconds": 0.0})
    r["n"] += 1; r["seconds"] = round(r["seconds"] + time.time() - t, 3)
    return resp


@app.exception_handler(Exception)
async def _err(request: Request, exc: Exception):
    _stats["errors"] += 1
    log.exception("error in %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": f"{type(exc).__name__}: {exc}"})


@app.get("/health")
def health():
    free = total = None
    if torch.cuda.is_available():
        f, t = torch.cuda.mem_get_info(); free, total = round(f / 2**30, 2), round(t / 2**30, 2)
    return {"status": "ok", "loaded": sorted(_models), "queue": _waiting, "gpu_free_gb": free, "gpu_total_gb": total,
            "uptime_s": round(time.time() - _stats["started"]), "stats": _stats["requests"], "errors": _stats["errors"]}


# ---------------------------------------------------------------------------------------------------------------- T1
class SegReq(BaseModel):
    articles: list[dict] = Field(..., description="[{units:[{text,is_separator,boilerplate_hint,duplicate_hint,headline_list_hint}]}]")


@app.post("/v1/segment")
def segment(req: SegReq, x_api_key: str = Header(default="")):
    _auth(x_api_key); _cap(len(req.articles))
    m = _get("seg")
    with _Locked():
        res = m.predict_many([a["units"] for a in req.articles])
    return {"results": _clean(res)}


class PrepReq(BaseModel):
    texts: list[str]


@app.post("/v1/prepare_units")
def prepare(req: PrepReq, x_api_key: str = Header(default="")):
    _auth(x_api_key); _cap(len(req.texts))
    from seg.units import prepare_units
    out = []
    for t in req.texts:
        pt, units = prepare_units(t); out.append({"text": pt, "units": units})
    return {"results": _clean(out)}


# ---------------------------------------------------------------------------------------------------------------- embeddings
class EmbReq(BaseModel):
    texts: list[str]
    max_len: int = 1024
    token_budget: int = 24000


@app.post("/v1/embed")
def embed(req: EmbReq, x_api_key: str = Header(default="")):
    _auth(x_api_key); _cap(len(req.texts))
    if not req.texts:
        return {"shape": [0, 1024], "dtype": "float16", "data": ""}
    E = _get("embed")
    with _Locked():
        v = E.embed(req.texts, max_len=req.max_len, token_budget=req.token_budget, log_every=10**9)
    v = np.ascontiguousarray(v.astype(np.float16))
    return {"shape": list(v.shape), "dtype": "float16", "data": base64.b64encode(v.tobytes()).decode()}


# ---------------------------------------------------------------------------------------------------------------- T3
class FrameReq(BaseModel):
    items: list[dict] = Field(..., description="[{text, headline, summary, pub_date}]")
    batch_size: int = 8


@app.post("/v1/frames")
def frames(req: FrameReq, x_api_key: str = Header(default="")):
    _auth(x_api_key); _cap(len(req.items))
    if not req.items:
        return {"frames": []}
    fx = _get("frames")
    with _Locked():
        out = fx.predict_batch([i.get("text") or "" for i in req.items], [i.get("headline") or "" for i in req.items],
                               [i.get("summary") or "" for i in req.items], batch_size=req.batch_size, pub_dates=[i.get("pub_date") for i in req.items])
    return {"frames": _clean(out)}


# ---------------------------------------------------------------------------------------------------------------- M2 dynamic entities
class DynReq(BaseModel):
    texts: list[str]
    domains: list[list[str]]
    batch: int = 8


@app.post("/v1/dynamic-entities")
def dynamic(req: DynReq, x_api_key: str = Header(default="")):
    _auth(x_api_key); _cap(len(req.texts))
    if len(req.texts) != len(req.domains):
        raise HTTPException(status_code=422, detail="texts and domains must have the same length")
    if not req.texts:
        return {"results": []}
    DY = _get("dyn")
    with _Locked():
        out = DY.extract(req.texts, req.domains, batch=req.batch)
    return {"results": _clean(out)}


# ---------------------------------------------------------------------------------------------------------------- reranker
class RerankReq(BaseModel):
    pairs: list[list[str]]
    max_len: int = 256
    batch: int = 8


@app.post("/v1/rerank")
def rerank(req: RerankReq, x_api_key: str = Header(default="")):
    _auth(x_api_key); _cap(len(req.pairs))
    if not req.pairs:
        return {"scores": []}
    tok, mdl = _get("rerank")
    scores = np.zeros(len(req.pairs), np.float32)
    order = sorted(range(len(req.pairs)), key=lambda i: len(req.pairs[i][0]) + len(req.pairs[i][1]))
    with _Locked(), torch.inference_mode():
        for k in range(0, len(order), req.batch):
            idx = order[k:k + req.batch]
            enc = tok([req.pairs[i][0] for i in idx], [req.pairs[i][1] for i in idx], padding=True, truncation=True, max_length=req.max_len, return_tensors="pt").to("cuda")
            sc = torch.sigmoid(mdl(**enc).logits.float().squeeze(-1)).cpu().numpy()
            scores[idx] = np.atleast_1d(sc)
    return {"scores": scores.tolist()}


@app.on_event("startup")
def _preload():
    for n in [x.strip() for x in os.environ.get("MODEL_SERVER_PRELOAD", "").split(",") if x.strip()]:
        _get(n)
