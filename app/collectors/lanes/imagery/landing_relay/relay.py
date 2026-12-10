"""Imagery landing relay (v2, crawler zone): the SICD ingestion_service keeps calling the same internal API it calls
today, but the address (INGEST_DELIVERY_BASE_URL) is this relay instead of the app. Nothing in SICD changes.

  POST /internal/v1/ingest/<endpoint>   {"units": [{"key": ..., "payload": {...}}]}  -> landing_imagery.imagery_in.units
                                         (idempotent by endpoint + key, like the owner's own endpoint)
  GET  /internal/v1/osm/watch-areas, /internal/v1/nightlight/known-nights, /internal/v1/imagery/known-mosaics,
       /internal/v1/imagery/known-annotations
                                         -> the document the APP side last published into control.reference
                                            (appside imagery_forward refreshes them from the real owner)
  GET  /health/live

The app side pulls imagery_in.units by replication and forwards them to the real owner inside the air-gapped zone.
The relay holds no credential for the app side and cannot reach it. It accepts only the endpoints below, only with
the shared token, and bounds every request (size, unit count, key shape).
"""
from __future__ import annotations

import hmac
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

INGEST = {"osm-events", "osm-status", "nightlight", "mosaics", "annotations"}
REFERENCE = {
    "/internal/v1/osm/watch-areas": "osm.watch-areas",
    "/internal/v1/nightlight/known-nights": "nightlight.known-nights",
    "/internal/v1/imagery/known-mosaics": "imagery.known-mosaics",
    "/internal/v1/imagery/known-annotations": "imagery.known-annotations",
}
MAX_BODY = int(os.environ.get("RELAY_MAX_BODY_BYTES", str(20 * 1024 * 1024)))
MAX_UNITS = 2000
KEY = re.compile(r"^[\w.:/@+=,-]{1,512}$")


class Rejected(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def parse_units(body: bytes) -> list[tuple[str, str]]:
    """-> [(key, payload_json)]; Rejected(400) on anything malformed."""
    try:
        doc = json.loads(body)
    except ValueError:
        raise Rejected(400, "body is not JSON")
    units = doc.get("units") if isinstance(doc, dict) else None
    if not isinstance(units, list) or not units:
        raise Rejected(400, "expected {\"units\": [...]} with at least one unit")
    if len(units) > MAX_UNITS:
        raise Rejected(413, f"at most {MAX_UNITS} units per request")
    out = []
    for u in units:
        if not isinstance(u, dict) or set(u) - {"key", "payload"} or not isinstance(u.get("payload"), dict):
            raise Rejected(400, "each unit is {\"key\": str, \"payload\": object}")
        key = u.get("key")
        if not isinstance(key, str) or not KEY.match(key):
            raise Rejected(400, "unit key missing or not a plain identifier")
        out.append((key, json.dumps(u["payload"], ensure_ascii=False)))
    return out


class Store:
    """psycopg2 store; the account (collector_imagery) may only INSERT/UPDATE imagery_in.units and read control.reference."""

    def __init__(self):
        import psycopg2
        self._pg = psycopg2
        self._conn = None

    def _c(self):
        if self._conn is None or self._conn.closed:
            self._conn = self._pg.connect(application_name=os.environ.get("PGAPPNAME", "imagery.relay"))
        return self._conn

    def put(self, endpoint: str, units: list[tuple[str, str]]) -> int:
        conn = self._c()
        try:
            with conn.cursor() as cur:
                cur.executemany("""INSERT INTO imagery_in.units (endpoint, unit_key, payload) VALUES (%s, %s, %s::jsonb)
                                   ON CONFLICT (endpoint, unit_key) DO UPDATE SET payload = EXCLUDED.payload, received_at = now()
                                   WHERE imagery_in.units.payload IS DISTINCT FROM EXCLUDED.payload""",
                                [(endpoint, k, p) for k, p in units])
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return len(units)

    def reference(self, name: str):
        conn = self._c()
        with conn.cursor() as cur:
            cur.execute("SELECT body FROM control.reference WHERE name = %s", (name,))
            row = cur.fetchone()
        conn.commit()
        return None if row is None else (row[0] if not isinstance(row[0], str) else json.loads(row[0]))


def make_handler(store, token: str):
    class H(BaseHTTPRequestHandler):
        server_version = "imagery-relay"

        def _send(self, status: int, doc: dict):
            data = json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self) -> bool:
            got = self.headers.get("Authorization", "")
            return bool(token) and hmac.compare_digest(got, f"Bearer {token}")

        def do_GET(self):
            if self.path == "/health/live":
                return self._send(200, {"ok": True})
            if not self._authorised():
                return self._send(401, {"error": "token required"})
            name = REFERENCE.get(self.path.split("?", 1)[0])
            if name is None:
                return self._send(404, {"error": "unknown endpoint"})
            body = store.reference(name)
            if body is None:      # the app side has not published it yet: say so, never invent an empty "nothing known"
                return self._send(503, {"error": f"{name} not published by the app side yet"})
            return self._send(200, body)

        def do_POST(self):
            if not self._authorised():
                return self._send(401, {"error": "token required"})
            m = re.fullmatch(r"/internal/v1/ingest/([a-z-]+)", self.path)
            if not m or m.group(1) not in INGEST:
                return self._send(404, {"error": "unknown endpoint"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return self._send(413, {"error": f"body must be 1..{MAX_BODY} bytes"})
            try:
                units = parse_units(self.rfile.read(length))
                n = store.put(m.group(1), units)
            except Rejected as e:
                return self._send(e.status, {"error": str(e)})
            except Exception as e:  # noqa: BLE001 - the deliverer retries a 5xx, then dead-letters: nothing is lost
                return self._send(503, {"error": f"landing write failed: {type(e).__name__}"})
            return self._send(200, {"accepted": n})

        def log_message(self, fmt, *args):
            sys.stderr.write("relay %s %s\n" % (self.address_string(), fmt % args))

    return H


def main() -> int:
    token = os.environ.get("INGEST_DELIVERY_TOKEN", "")
    if not token:
        print("INGEST_DELIVERY_TOKEN is not set: refusing to start an unauthenticated relay", file=sys.stderr)
        return 2
    port = int(os.environ.get("RELAY_PORT", "8790"))
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(Store(), token)).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
