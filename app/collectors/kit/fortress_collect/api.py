"""Control + observability endpoint (stdlib only).
GET /health, GET /metrics (Prometheus text) are open to the management network.
GET /runs and POST /feeds/<feed>/{run-now,pause,resume} need `Authorization: Bearer <token>`;
the token comes from the file in FC_API_TOKEN_FILE. Without a token file, control is disabled."""
from __future__ import annotations
import hmac, json, os
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

def _token() -> str | None:
    p = os.environ.get("FC_API_TOKEN_FILE")
    if p and os.path.isfile(p):
        t = open(p, encoding="utf-8").read().strip()
        return t or None
    return None

def metrics_text(runner) -> str:
    lines = ["# TYPE fc_runs_total counter"]
    for (feed, status), n in sorted(runner.ledger.counts().items()):
        lines.append(f'fc_runs_total{{feed="{feed}",status="{status}"}} {n}')
    lines += ["# TYPE fc_last_success_timestamp_seconds gauge", "# TYPE fc_running gauge",
              "# TYPE fc_paused gauge", "# TYPE fc_service_restarts_total counter"]
    for f in runner.lane.feeds:
        ok = runner.ledger.last(f.key, "ok")
        if ok and ok["finished_at"]:
            lines.append(f'fc_last_success_timestamp_seconds{{feed="{f.key}"}} {datetime.fromisoformat(ok["finished_at"]).timestamp():.0f}')
        p = runner.running.get(f.key)
        lines.append(f'fc_running{{feed="{f.key}"}} {1 if p is not None and p.poll() is None else 0}')
        lines.append(f'fc_paused{{feed="{f.key}"}} {1 if runner.ledger.control(f.key)[0] else 0}')
        if f.kind == "service":
            lines.append(f'fc_service_restarts_total{{feed="{f.key}"}} {runner.restart_total.get(f.key, 0)}')
    lines.append(f'fc_info{{lane="{runner.lane.lane}",write_mode="{runner.lane.write_mode}"}} 1')
    return "\n".join(lines) + "\n"

def make_handler(runner):
    feeds = {f.name: f for f in runner.lane.feeds}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep container logs for the feeds
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code); self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

        def _authed(self) -> bool:
            tok = _token()
            got = self.headers.get("Authorization", "")
            return bool(tok) and hmac.compare_digest(got, f"Bearer {tok}")

        def do_GET(self):
            if self.path == "/health":
                st = {f.key: (runner.ledger.last(f.key) or {}).get("status", "never") for f in runner.lane.feeds}
                return self._send(200, {"status": "ok", "lane": runner.lane.lane, "write_mode": runner.lane.write_mode, "feeds": st})
            if self.path == "/metrics":
                return self._send(200, metrics_text(runner), "text/plain; version=0.0.4")
            if self.path.startswith("/runs"):
                return self._send(200, runner.ledger.recent()) if self._authed() else self._send(401, {"error": "unauthorized"})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            parts = self.path.strip("/").split("/")
            if len(parts) != 3 or parts[0] != "feeds" or parts[2] not in ("run-now", "pause", "resume"):
                return self._send(404, {"error": "not found"})
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            f = feeds.get(parts[1])
            if not f:
                return self._send(404, {"error": "unknown feed"})
            if parts[2] == "run-now":
                if f.kind != "job":
                    return self._send(409, {"error": "run-now is for jobs; restart the service instead"})
                runner.ledger.set_control(f.key, run_now=True)
            else:
                runner.ledger.set_control(f.key, paused=parts[2] == "pause")
                if parts[2] == "pause":   # pause stops a running service/job too, not only its next start
                    stopped = runner.stop_feed(f.key)
                    return self._send(202, {"feed": f.key, "action": "pause", "stopped_running": stopped})
            self._send(202, {"feed": f.key, "action": parts[2]})
    return H

def serve(runner, host="0.0.0.0", port=8780) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(runner))
    Thread(target=srv.serve_forever, daemon=True).start()
    return srv
