"""Tiny log endpoint (localhost only): GET /logs?lines=100 (plain text), GET /health"""
import collections, os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "satp_live.log")

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            body = b"ok\n"
        elif u.path == "/logs":
            n = int(parse_qs(u.query).get("lines", ["100"])[0])
            with open(LOG, errors="replace") as f:
                body = "".join(collections.deque(f, maxlen=n)).encode()
        else:
            self.send_error(404); return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass

HTTPServer(("0.0.0.0", 8765), H).serve_forever()
