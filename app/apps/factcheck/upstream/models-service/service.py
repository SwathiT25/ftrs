"""Models service for the Evidence Desk: the re-ranker and the propaganda span encoder, CPU only, over HTTP.

  GET  /status
  POST /rerank      {"query": "...", "docs": ["...", ...]}  -> {"scores": [..]}       (same contract as the semantic service)
  POST /propaganda  {"text": "..."}                         -> {spans, techniques, p_prop, n_tokens, too_short}

Settings (environment):
  EDUI_MODELS_DIR (/models)  EDUI_MODELS_PORT (8771)  EDUI_MODELS_THREADS (8)  EDUI_RERANK_DTYPE (bf16 | fp32, default fp32)
  EDUI_RERANK_MODEL (BAAI/bge-reranker-v2-m3)  EDUI_RERANK_MAX_DOCS (80)  EDUI_PROP (1)  EDUI_RERANK (1)
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("OMP_NUM_THREADS", os.environ.get("EDUI_MODELS_THREADS", "8"))
import torch  # noqa: E402

torch.set_num_threads(int(os.environ.get("EDUI_MODELS_THREADS", "8")))

PORT = int(os.environ.get("EDUI_MODELS_PORT", "8771"))
RERANK = os.environ.get("EDUI_RERANK", "1") != "0"
PROP = os.environ.get("EDUI_PROP", "1") != "0"
RERANK_MODEL = os.environ.get("EDUI_RERANK_MODEL", "/models/bge-reranker-v2-m3")
RERANK_DTYPE = os.environ.get("EDUI_RERANK_DTYPE", "fp32").lower()
RERANK_MAX_DOCS = int(os.environ.get("EDUI_RERANK_MAX_DOCS", "80"))
MAX_TEXT = 1500
PROP_MAX_CHARS = 6000

_rr = None
_rr_init = threading.Lock()
_rr_lock = threading.Lock()
_prop_lock = threading.Lock()
_started = time.time()
_count = {"rerank": 0, "propaganda": 0}


def _safe(t):
    return t[:MAX_TEXT].encode("utf-8", "replace").decode("utf-8", "replace")


def reranker():
    global _rr
    with _rr_init:
        if _rr is None:
            from sentence_transformers import CrossEncoder
            dt = torch.bfloat16 if RERANK_DTYPE == "bf16" else torch.float32
            m = CrossEncoder(RERANK_MODEL, device="cpu", model_kwargs={"torch_dtype": dt}, max_length=256)
            m.model.to(dt)
            _rr = m
    return _rr


def rerank(query, docs):
    m = reranker()
    pairs = [(_safe(query)[:600], _safe(d)[:900]) for d in docs]
    with _rr_lock:
        sc = m.predict(pairs, batch_size=16, show_progress_bar=False)
    return [round(float(x), 4) for x in sc]


def propaganda(text):
    import prop_encoder
    t = text[:PROP_MAX_CHARS].encode("utf-8", "replace").decode("utf-8", "replace")
    with _prop_lock:
        r = prop_encoder.analyse(t)
    return {"spans": [{**x, "confidence": round(float(x["confidence"]), 4)} for x in r["spans"]], "techniques": r["technique_probs"],
            "p_prop": r["p_prop"], "n_tokens": r["n_tokens"], "too_short": bool(r["too_short"])}


class H(BaseHTTPRequestHandler):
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
            return self._send(200, {"ok": True, "rerank": {"enabled": RERANK, "model": RERANK_MODEL, "dtype": RERANK_DTYPE, "loaded": _rr is not None},
                                    "propaganda": {"enabled": PROP}, "threads": torch.get_num_threads(), "calls": _count, "up_s": int(time.time() - _started)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self._send(413, {"error": "too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/rerank":
                if not RERANK:
                    return self._send(404, {"error": "reranker disabled"})
                docs = [str(d) for d in (body.get("docs") or [])]
                if len(docs) > RERANK_MAX_DOCS:
                    return self._send(413, {"error": "too many docs"})
                query = str(body.get("query") or "").strip()
                _count["rerank"] += 1
                return self._send(200, {"scores": rerank(query, docs) if query and docs else [0.0] * len(docs)})
            if self.path == "/propaganda":
                if not PROP:
                    return self._send(404, {"error": "propaganda encoder disabled"})
                text = str(body.get("text") or "").strip()
                _count["propaganda"] += 1
                return self._send(200, propaganda(text) if len(text) >= 8 else {"spans": [], "techniques": {}, "p_prop": None, "n_tokens": 0, "too_short": True})
            self._send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            print("error:", type(e).__name__, str(e)[:200], file=sys.stderr, flush=True)
            self._send(500, {"error": type(e).__name__})


def main():
    def warm():
        try:
            if RERANK:
                rerank("warm up", ["warm up text"])
            if PROP:
                propaganda("This is a short warm up sentence that is long enough to be read by the encoder properly.")
            print("models loaded", flush=True)
        except Exception as e:  # noqa: BLE001
            print("warm-up failed:", type(e).__name__, str(e)[:200], file=sys.stderr, flush=True)
    threading.Thread(target=warm, daemon=True).start()
    print(f"models service on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
