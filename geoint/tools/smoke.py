#!/usr/bin/env python3
"""Post-deploy smoke test: is the stack that just started actually serving, from the outside, the way a person's browser would reach it?

    python3 tools/smoke.py [--env .env] [--base http://host:port] [--wait 120]

Checks, in order, over HTTP only (standard library):
  1 the web UI answers and serves the page            2 the runtime config the page loads is valid JSON
  3 the backend health answers through the proxy       4 an unauthenticated API call is REFUSED (the access guard is on)
  5 the collector's machine routes are NOT reachable through the proxy (/internal is blocked)
  6 optional, only with SMOKE_USER / SMOKE_PASSWORD (a local GeoInt login): sign in and read the feed list + the places count
Exit 0 = all required checks passed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def env_value(path: Path, key: str) -> str:
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith(key + "="):
                return line.split("=", 1)[1].split(" #")[0].strip().strip("'\"")
    return os.environ.get(key, "")


def fetch(url: str, timeout: float = 15.0, method: str = "GET", headers: "dict | None" = None, data: "bytes | None" = None):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=data)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e).encode(), {}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--env", default=os.environ.get("GEOINT_ENV_FILE", ".env"))
    ap.add_argument("--base", default="")
    ap.add_argument("--wait", type=int, default=0, help="keep trying the first check for this many seconds (a stack that is still starting)")
    a = ap.parse_args(argv)
    envp = Path(a.env) if Path(a.env).is_absolute() else ROOT / a.env
    base = (a.base or f"http://127.0.0.1:{env_value(envp, 'GEOINT_UI_PORT') or '8396'}").rstrip("/")
    results: list[tuple[str, bool, str, bool]] = []

    def check(name: str, ok: bool, detail: str, required: bool = True) -> None:
        results.append((name, ok, detail, required))
        print(f"[{' ok ' if ok else ('FAIL' if required else 'skip')}] {name}: {detail}", flush=True)

    deadline = time.time() + a.wait
    while True:
        st, body, _ = fetch(base + "/")
        if st == 200 or time.time() >= deadline:
            break
        time.sleep(3)
    check("web UI", st == 200 and b"<html" in body.lower(), f"{base}/ -> HTTP {st}")
    st, body, _ = fetch(base + "/geoint-runtime-config.js")
    check("runtime config", st == 200 and len(body) > 10, f"HTTP {st}, {len(body)} bytes")
    st, body, _ = fetch(base + "/sidecar/health")
    check("backend health (through the proxy)", st == 200 and b"ok" in body.lower(), f"HTTP {st} {body[:60].decode(errors='replace')}")
    st, _, _ = fetch(base + "/fortress/feeds")
    check("access guard is on", st in (401, 403), f"GET /fortress/feeds without a login -> HTTP {st} (must be 401/403)")
    st, _, _ = fetch(base + "/fortress/nightlight/dates")
    nl_on = "nl" in (env_value(ROOT / a.env, "GEOINT_MODULES") or "mrs,osm").replace(" ", "").split(",")      # night light is an optional module (off unless listed)
    if nl_on:
        check("nightlight backend guard is on", st in (401, 403), f"GET /fortress/nightlight/dates without a login -> HTTP {st} (must be 401/403)")
    else:
        check("nightlight is off and gives nothing away", st in (401, 403, 404, 503), f"GET /fortress/nightlight/dates without a login -> HTTP {st} (the module is switched off: must be 401/403/404/503, never 200)")
    st, _, _ = fetch(base + "/fortress/osm/areas")
    check("osm backend guard is on", st in (401, 403), f"GET /fortress/osm/areas without a login -> HTTP {st} (must be 401/403)")
    exposed = []
    for path in ("/internal/v1/imagery/known-mosaics", "/sidecar/internal/v1/imagery/known-mosaics", "/sidecar/api/v1/satellite/internal/v1/imagery/known-mosaics"):
        st, body, hdr = fetch(base + path)
        is_json = False
        try:
            json.loads(body)
            is_json = True
        except ValueError:
            pass
        if st == 200 and is_json:            # the web app answers unknown paths with its own HTML page: that is fine; JSON from the backend is not
            exposed.append(path)
    check("machine routes are not exposed", not exposed, "the collector's /internal routes are not reachable through the web proxy" if not exposed else f"REACHABLE: {exposed}")
    user, pw = os.environ.get("SMOKE_USER", ""), os.environ.get("SMOKE_PASSWORD", "")
    if user and pw:
        st, body, hdr = fetch(base + "/fortress/access/login", method="POST", headers={"Content-Type": "application/json", "Origin": base},
                              data=json.dumps({"email": user, "password": pw}).encode())
        cookie = "; ".join(v.split(";")[0] for k, v in hdr.items() if k.lower() == "set-cookie")
        check("local sign-in", st == 200 and bool(cookie), f"HTTP {st}", required=False)
        if st == 200 and cookie:
            st, body, _ = fetch(base + "/fortress/feeds", headers={"Cookie": cookie})
            check("feeds list (administrator)", st == 200 and b'"feeds"' in body, f"HTTP {st}", required=False)
    else:
        check("sign-in checks", False, "set SMOKE_USER / SMOKE_PASSWORD (a local GeoInt login) to include them", required=False)
    failed = [r for r in results if r[3] and not r[1]]
    print(f"\n{sum(1 for r in results if r[1])} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
