"""TEST ONLY (local demo): stands in for satellite_imagery_service's internal API on the app side. Serves one small watched
area and empty "known" lists, accepts ingest batches and counts them (GET /received). Never deploy this.
env: OWNER_TOKEN (required), PORT (8000)."""
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ["OWNER_TOKEN"]
REF = {
    "/internal/v1/osm/watch-areas": {"areas": [{"area_id": "demo-connaught-place", "name": "Connaught Place (demo)",
                                                "bbox": [28.628, 77.212, 28.637, 77.224]}]},
    "/internal/v1/nightlight/known-nights": {"nights": {}},
    "/internal/v1/imagery/known-mosaics": {"places": {}},
    "/internal/v1/imagery/known-annotations": {"places": {}},
}
RECEIVED: dict[str, dict] = {}


class H(BaseHTTPRequestHandler):
    def _send(self, status, doc):
        data = json.dumps(doc).encode()
        self.send_response(status); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def _ok(self):
        return hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {TOKEN}")

    def do_GET(self):
        if self.path == "/received":
            return self._send(200, {ep: len(keys) for ep, keys in RECEIVED.items()})
        if not self._ok():
            return self._send(401, {"error": "token"})
        return self._send(200, REF[self.path]) if self.path in REF else self._send(404, {"error": "unknown"})

    def do_POST(self):
        if not self._ok():
            return self._send(401, {"error": "token"})
        ep = self.path.rsplit("/", 1)[-1]
        units = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))).get("units", [])
        RECEIVED.setdefault(ep, {}).update({u["key"]: u["payload"] for u in units})
        return self._send(200, {"accepted": len(units)})


ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8000"))), H).serve_forever()
