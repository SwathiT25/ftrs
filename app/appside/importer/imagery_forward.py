"""Imagery forwarder (v2, app side). Two jobs, one loop:

  1. forward  units that crossed the air gap (app copy imagery_in.units, replicated from landing) to the real owner's
              internal ingest endpoint INSIDE the app zone (satellite_imagery_service `web`), exactly the batches SICD
              used to POST there itself. Tracked per (endpoint, key, content hash) in appside.imagery_forwarded, so a
              changed unit is sent again and an unchanged one never twice. A failed batch stops the cycle; nothing is
              marked sent, the next cycle retries (no loss).
  2. publish  the owner's reference documents (watch areas, what it already has) into landing control.reference, as
              app_controller, so the crawler-zone relay can answer SICD without ever reaching the app.

Targets come from the environment only, and every host must be in APPSIDE_ALLOWED_HOSTS.
  APPSIDE_ALLOWED_HOSTS=app-pg,landing-pg,imagery-web  PGHOST=app-pg PGDATABASE=app_imagery PGUSER=... PGPASSWORD=...
  CONTROL_HOST=landing-pg CONTROL_PORT=5432 CONTROL_DB=landing_imagery CONTROL_USER=app_controller CONTROL_PASSWORD=...
  OWNER_BASE_URL=http://imagery-web:8000 OWNER_TOKEN=...   python -m importer.imagery_forward [--once] [--interval 60]
An owner split into services (GeoInt: pictures/annotations, night-light, OSM) takes two optional addresses, each defaulting to
OWNER_BASE_URL and each host also checked against APPSIDE_ALLOWED_HOSTS:
  OWNER_OSM_BASE_URL         osm-events, osm-status and the osm.watch-areas document
  OWNER_NIGHTLIGHT_BASE_URL  nightlight and the nightlight.known-nights document
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from urllib.parse import urlsplit

import requests

REQUIRED_ENV = ("APPSIDE_ALLOWED_HOSTS", "PGHOST", "PGDATABASE", "PGUSER", "CONTROL_HOST", "CONTROL_DB", "CONTROL_USER",
                "OWNER_BASE_URL")
REFERENCE = {   # name in control.reference -> the owner's own GET endpoint
    "osm.watch-areas": "/internal/v1/osm/watch-areas",
    "nightlight.known-nights": "/internal/v1/nightlight/known-nights",
    "imagery.known-mosaics": "/internal/v1/imagery/known-mosaics",
    "imagery.known-annotations": "/internal/v1/imagery/known-annotations",
}
# schema appside is created for this account by the DBA (sql/appside_imagery.sql); the worker cannot create schemas
STATE_SQL = """
CREATE TABLE IF NOT EXISTS appside.imagery_forwarded (
  endpoint text NOT NULL, unit_key text NOT NULL, content_hash text NOT NULL,
  forwarded_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (endpoint, unit_key));
"""
PENDING_SQL = """
SELECT u.endpoint, u.unit_key, u.payload, u._content_hash
FROM imagery_in.units u LEFT JOIN appside.imagery_forwarded f USING (endpoint, unit_key)
WHERE f.content_hash IS DISTINCT FROM u._content_hash
ORDER BY u.endpoint, u._ingest_seq LIMIT %s"""


class TargetRefused(SystemExit):
    pass


OWNER_ROUTES = {  # optional per-service owner address -> the ingest endpoints and reference paths it serves
    "OWNER_OSM_BASE_URL": ({"osm-events", "osm-status"}, {"/internal/v1/osm/watch-areas"}),
    "OWNER_NIGHTLIGHT_BASE_URL": ({"nightlight"}, {"/internal/v1/nightlight/known-nights"}),
}


def owner_urls(env: dict) -> list[str]:
    return [env["OWNER_BASE_URL"]] + [env[k] for k in OWNER_ROUTES if env.get(k, "").strip()]


def check_targets(env: dict) -> None:
    missing = [k for k in REQUIRED_ENV if not env.get(k, "").strip()]
    if missing:
        raise TargetRefused(f"refused: set {', '.join(missing)}")
    allowed = {h.strip().lower() for h in env["APPSIDE_ALLOWED_HOSTS"].split(",") if h.strip()}
    hosts = [env["PGHOST"].lower(), env["CONTROL_HOST"].lower()] + [(urlsplit(u).hostname or "").lower() for u in owner_urls(env)]
    bad = [h for h in hosts if h not in allowed]
    if bad:
        raise TargetRefused(f"refused: {', '.join(bad)} not in APPSIDE_ALLOWED_HOSTS")


class Owner:
    def __init__(self, base: str, token: str, session=None):
        self.base, self.s = base.rstrip("/"), session or requests.Session()
        self.s.trust_env = False                       # the app zone has no proxy; never pick one up from the env
        self.h = {"Authorization": f"Bearer {token}"} if token else {}

    def ingest(self, endpoint: str, units: list[dict]) -> None:
        r = self.s.post(f"{self.base}/internal/v1/ingest/{endpoint}", json={"units": units}, headers=self.h, timeout=120)
        if r.status_code >= 300:
            raise RuntimeError(f"owner refused {endpoint}: HTTP {r.status_code} {r.text[:200]}")

    def get(self, path: str) -> dict:
        r = self.s.get(self.base + path, headers=self.h, timeout=120)
        if r.status_code != 200:
            raise RuntimeError(f"owner {path}: HTTP {r.status_code}")
        doc = r.json()
        if not isinstance(doc, dict):
            raise RuntimeError(f"owner {path}: not a JSON object")
        return doc


class Owners:
    """Same interface as Owner; sends each endpoint / reference path to the service that owns it (OWNER_ROUTES)."""

    def __init__(self, env: dict, session=None):
        token = env.get("OWNER_TOKEN", "")
        self.default = Owner(env["OWNER_BASE_URL"], token, session)
        self.by_ep, self.by_path = {}, {}
        for key, (eps, paths) in OWNER_ROUTES.items():
            if env.get(key, "").strip():
                o = Owner(env[key], token, session)
                self.by_ep.update({e: o for e in eps})
                self.by_path.update({p: o for p in paths})

    def ingest(self, endpoint: str, units: list[dict]) -> None:
        self.by_ep.get(endpoint, self.default).ingest(endpoint, units)

    def get(self, path: str) -> dict:
        return self.by_path.get(path, self.default).get(path)


def forward(app, owner: Owner, batch: int = 200) -> tuple[int, int]:
    """-> (units forwarded, batches failed). Groups by endpoint; stops at the first failed batch."""
    sent = 0
    while True:
        with app.cursor() as cur:
            cur.execute(PENDING_SQL, (batch,))
            rows = cur.fetchall()
        app.commit()
        if not rows:
            return sent, 0
        by_ep: dict[str, list] = {}
        for ep, key, payload, h in rows:
            by_ep.setdefault(ep, []).append((key, payload if not isinstance(payload, str) else json.loads(payload), h))
        for ep, items in by_ep.items():
            try:
                owner.ingest(ep, [{"key": k, "payload": p} for k, p, _ in items])
            except Exception as e:  # noqa: BLE001
                print(f"forward {ep}: {e}; {len(items)} units stay pending", file=sys.stderr)
                return sent, 1
            with app.cursor() as cur:
                cur.executemany("""INSERT INTO appside.imagery_forwarded (endpoint, unit_key, content_hash) VALUES (%s, %s, %s)
                                   ON CONFLICT (endpoint, unit_key) DO UPDATE SET content_hash = EXCLUDED.content_hash, forwarded_at = now()""",
                                [(ep, k, h) for k, _, h in items])
            app.commit()
            sent += len(items)
        if len(rows) < batch:
            return sent, 0


def publish_reference(control, owner: Owner, who: str = "appside.imagery_forward") -> dict[str, str]:
    """-> {name: 'ok' | error}. A document the owner cannot serve keeps its previous version in landing."""
    out = {}
    for name, path in REFERENCE.items():
        try:
            body = owner.get(path)
        except Exception as e:  # noqa: BLE001
            out[name] = str(e)[:200]
            continue
        with control.cursor() as cur:
            cur.execute("""INSERT INTO control.reference (name, body, updated_by) VALUES (%s, %s::jsonb, %s)
                           ON CONFLICT (name) DO UPDATE SET body = EXCLUDED.body, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                        (name, json.dumps(body), who))
        control.commit()
        out[name] = "ok"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="importer.imagery_forward")
    ap.add_argument("--once", action="store_true"); ap.add_argument("--interval", type=int, default=60)
    a = ap.parse_args(argv)
    env = dict(os.environ)
    check_targets(env)
    import psycopg2
    app = psycopg2.connect(host=env["PGHOST"], port=env.get("PGPORT", "5432"), dbname=env["PGDATABASE"], user=env["PGUSER"],
                           password=env.get("PGPASSWORD"), application_name="appside.imagery_forward")
    control = psycopg2.connect(host=env["CONTROL_HOST"], port=env.get("CONTROL_PORT", "5432"), dbname=env["CONTROL_DB"],
                               user=env["CONTROL_USER"], password=env.get("CONTROL_PASSWORD"), application_name="appside.imagery_forward")
    with app.cursor() as cur:
        cur.execute(STATE_SQL)
    app.commit()
    owner = Owners(env)
    while True:
        refs = publish_reference(control, owner)
        sent, failed = forward(app, owner)
        print(json.dumps({"forwarded": sent, "failed_batches": failed, "reference": refs}), flush=True)
        if a.once:
            return 1 if failed else 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
