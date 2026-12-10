"""LOCAL TEST ONLY: an OpenAI-style /v1/embeddings stand-in for BGE-M3 (1024 dims, deterministic from the text).
The app's internal network cannot reach the real embedding server from a laptop; this proves the indexer's plumbing
(read clean rows -> embed -> bulk index -> checkpoint). Vectors carry no meaning. Never deploy it."""
import hashlib, json, math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIM = 1024


def vec(text: str) -> list[float]:
    out, seed = [], hashlib.sha256(text.encode()).digest()
    while len(out) < DIM:
        seed = hashlib.sha256(seed).digest()
        out += [b / 255 - 0.5 for b in seed]
    n = math.sqrt(sum(x * x for x in out[:DIM])) or 1.0
    return [x / n for x in out[:DIM]]


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
        data = json.dumps({"object": "list", "model": body.get("model"),
                           "data": [{"object": "embedding", "index": i, "embedding": vec(t)} for i, t in enumerate(texts)]})
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(data.encode())

    def log_message(self, *a):
        pass


ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
