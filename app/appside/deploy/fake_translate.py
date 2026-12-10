"""TEST ONLY (local demo): stands in for the translation service (POST /translate {text, source_lang, target_lang}).
Returns "[<target> demo] <text>" so a translated row is easy to recognise. Never deploy this; the app zone uses the
real translation service (TRANSLATE_SERVICE_URL)."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        out = json.dumps({"translated_text": f"[{body.get('target_lang', 'en')} demo] {body.get('text', '')}",
                          "source_lang": body.get("source_lang"), "latency_ms": 1}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


ThreadingHTTPServer(("0.0.0.0", 8048), H).serve_forever()
