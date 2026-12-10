#!/usr/bin/env python3
"""Post-start end-to-end test (`python -m geoint.ops.verify`), run as the one-shot `verify` service AFTER the frontend is healthy.

It exercises the same path a person's browser takes, from inside the stack: nginx -> backend -> SNSF. For every trusted SNSF it checks that
sign-in can really work, and when it cannot it says exactly which setting on which side to change. READ-ONLY: it signs nobody in, writes nothing,
and prints no secret.

  GEOINT_VERIFY=enforce (default)  a FAIL exits 1 (read the result with `docker compose logs verify`; `docker ps -a` shows Exited (1))
  GEOINT_VERIFY=warn               report only, always exit 0
  GEOINT_VERIFY=off                skip
"""
from __future__ import annotations

import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

RESULTS: list[tuple[str, str, str]] = []
TODO: list[str] = []


def add(level: str, check: str, msg: str, todo: str = "") -> None:
    RESULTS.append((level, check, msg))
    if todo:
        TODO.append(todo)


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def get(url: str, timeout: float = 8.0, headers: dict | None = None, limit: int = 3_000_000) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "geoint-verify/1", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(limit)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), (e.read(2000) if e.fp else b"")


def post_json(url: str, body: dict, timeout: float = 8.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "geoint-verify/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(2000)
    except urllib.error.HTTPError as e:
        return e.code, (e.read(2000) if e.fp else b"")


def origin(u: str) -> str:
    s = urlsplit(u.strip())
    return f"{s.scheme}://{s.netloc}".lower() if s.scheme and s.netloc else ""


def trusted_snsfs() -> list[str]:
    raw = f"{env('GEOINT_SSO_SNSF_URLS')} {env('GEOINT_SSO_SNSF_URL')}"
    out: list[str] = []
    for u in re.split(r"[,\s]+", raw):
        o = origin(u)
        if o and o not in out:
            out.append(o)
    return out


def check_stack(front: str) -> None:
    host = urlsplit(front)
    try:
        status, hdr, body = get(f"{front}/healthz")
        add("OK" if status == 200 else "FAIL", "frontend", f"{front}/healthz answers {status}")
    except OSError as exc:
        add("FAIL", "frontend", f"cannot reach {front}: {exc.__class__.__name__}")
        return
    try:
        status, hdr, body = get(f"{front}/fortress/access/session")
        data = json.loads(body or b"{}")
        sso = data.get("sso") or {}
        if status == 200 and sso.get("enabled"):
            add("OK", "api", f"through nginx to the backend: sign-in is on (mode {sso.get('mode')}), {len(sso.get('snsfOrigins') or [])} trusted SNSF(s)")
        elif status == 200:
            add("WARN", "api", "the backend answers, but SNSF sign-in is not enabled (GEOINT_SSO_MODE)")
        else:
            add("FAIL", "api", f"/fortress/access/session answered {status}")
    except (OSError, ValueError) as exc:
        add("FAIL", "api", f"the backend did not answer through nginx: {exc.__class__.__name__}")


def frame_ancestors(front: str, snsfs: list[str]) -> None:
    try:
        status, hdr, _ = get(f"{front}/")
    except OSError:
        return
    csp = next((v for k, v in hdr.items() if k.lower() == "content-security-policy"), "")
    m = re.search(r"frame-ancestors([^;]*)", csp)
    if not m:
        add("WARN", "frame", "no frame-ancestors rule found in the page headers")
        return
    allowed = m.group(1)
    missing = [] if "*" in allowed else [o for o in snsfs if o not in allowed]
    add("FAIL" if missing else "OK", "frame",
        ("these SNSFs may NOT frame GeoInt (the browser will refuse): " + ", ".join(missing)) if missing else "every trusted SNSF is allowed to frame GeoInt",
        todo=("GeoInt: add the SNSF address(es) to GEOINT_SSO_SNSF_URLS in .env and run docker compose up -d: " + ", ".join(missing)) if missing else "")


def snsf_frame_address(base: str) -> list[str] | None:
    """The GeoInt address baked into that SNSF's Satellite Imagery page (None when it cannot be read)."""
    try:
        status, _, html = get(base + "/")
        if status != 200:
            return None
        index = re.search(rb'/assets/index-[A-Za-z0-9_-]+\.js', html)
        if not index:
            return None
        _, _, js = get(base + index.group(0).decode())
        page = re.search(rb'SatelliteImagery-[A-Za-z0-9_-]+\.js', js)
        if not page:
            return None
        _, _, chunk = get(f"{base}/assets/{page.group(0).decode()}")
        return sorted({origin(u.decode()) for u in re.findall(rb"https?://[0-9A-Za-z.\-]+:\d+/?", chunk)})
    except OSError:
        return None


def own_origins() -> list[str]:
    """Every address this GeoInt is reachable on (its web port and TLS port on each allowed host): an SNSF may frame any of them."""
    ports = {env("GEOINT_UI_PORT", "8096"), env("GEOINT_TLS_PORT", "8443")}
    found = [origin(o) for o in env("GEOINT_ACCESS_ALLOWED_ORIGINS").replace(" ", ",").split(",") if o.strip()]
    return [o for o in dict.fromkeys(found) if o and o.rsplit(":", 1)[-1] in ports]


def check_snsf(front: str, base: str, geoint_origin: str, own: list[str] | None = None) -> None:
    name = f"snsf {base.split('//', 1)[1]}"
    host = urlsplit(front)
    # 1. GeoInt starts a sign-in for this SNSF (trusted-list + redirect)
    try:
        conn = http.client.HTTPConnection(host.hostname, host.port or 80, timeout=8)
        conn.request("GET", f"/fortress/access/sso/start?snsf={base}", headers={"Host": urlsplit(geoint_origin).netloc or host.netloc})
        r = conn.getresponse()
        loc = r.getheader("Location") or ""
        conn.close()
    except OSError as exc:
        add("FAIL", name, f"GeoInt could not start a sign-in: {exc.__class__.__name__}")
        return
    if r.status == 302 and loc.startswith(base + "/sso/authorize"):
        add("OK", name, "GeoInt starts the sign-in and sends the browser to this SNSF")
    else:
        add("FAIL", name, f"GeoInt refused to start a sign-in (HTTP {r.status}): is the SNSF on the trusted list?",
            todo=f"GeoInt: add {base} to GEOINT_SSO_SNSF_URLS in .env, then docker compose up -d")
        return
    # 2. GeoInt's server can reach this SNSF's sign-in API, and the API is switched on there
    try:
        code, _ = post_json(f"{base}/api/auth/sso/sessions/check", {"sessions": []})
    except OSError as exc:
        add("WARN", name, f"not reachable from GeoInt's server ({exc.__class__.__name__}): firewall, address, or the SNSF is down")
        return
    if code == 200:
        add("OK", name, "GeoInt's server reaches this SNSF's sign-in API")
    elif code == 404:
        add("FAIL", name, "this SNSF's sign-in API is OFF (404): it has no GeoInt address configured",
            todo=f"{base}: set VITE_SATELLITE_IMAGERY_URL={geoint_origin}/ in that SNSF's .env and rebuild its frontend/backend")
        return
    else:
        add("WARN", name, f"the SNSF's sign-in API answered {code}: a shared secret may be required on one side only")
    # 3. the sign-in page exists on that SNSF
    try:
        code, _, _ = get(f"{base}/sso/authorize")
        add("OK" if code == 200 else "WARN", name, "the SNSF sign-in page answers" if code == 200 else f"the SNSF sign-in page answered {code}")
    except OSError:
        pass
    # 4. the SNSF frames THIS GeoInt (its baked-in address matches where GeoInt really is)
    seen = snsf_frame_address(base)
    if seen is None:
        add("WARN", name, "could not read which GeoInt address this SNSF frames (a different SNSF build?): open Satellite Imagery there to confirm")
    elif geoint_origin in seen or any(o in seen for o in (own or [])):
        add("OK", name, f"this SNSF frames GeoInt at {next((o for o in seen if o == geoint_origin or o in (own or [])), geoint_origin)}")
    elif own:
        add("WARN", name, f"this SNSF frames {', '.join(seen) or 'nothing'}, which is not this GeoInt (this one is at {', '.join(own)}): Satellite Imagery there opens another GeoInt, for example a test stack",
            todo=f"{base}: set VITE_SATELLITE_IMAGERY_URL={geoint_origin}/ in that SNSF's .env and rebuild its frontend, if it should open this GeoInt")
    else:
        add("FAIL", name, f"this SNSF frames {', '.join(seen) or 'nothing'}, but GeoInt is at {geoint_origin}: Satellite Imagery there will not open",
            todo=f"{base}: set VITE_SATELLITE_IMAGERY_URL={geoint_origin}/ in that SNSF's .env and rebuild its frontend (the address is baked in at build time)")


def main() -> int:
    mode = env("GEOINT_VERIFY", "enforce").lower()
    if mode == "off":
        print("verify: skipped (GEOINT_VERIFY=off)")
        return 0
    front = env("GEOINT_VERIFY_FRONTEND", "http://frontend").rstrip("/")
    own = own_origins()
    geoint_origin = origin(env("FORTRESS_PUBLIC_BASE_URL")) or next((o for o in own if o.startswith("http://")), "")
    snsfs = trusted_snsfs()
    if not geoint_origin and snsfs:
        for b in snsfs:
            seen = snsf_frame_address(b)
            if seen:
                geoint_origin = seen[0]
                break
    print("GeoInt post-start test (the browser's path, from inside the stack)")
    check_stack(front)
    if env("GEOINT_SSO_MODE").lower() == "production":
        frame_ancestors(front, snsfs)
        if geoint_origin:
            for base in snsfs:
                check_snsf(front, base, geoint_origin, own)
        if not snsfs:
            add("FAIL", "sso", "no trusted SNSF")
    width = max((len(c) for _, c, _ in RESULTS), default=8)
    for level, check, msg in RESULTS:
        print(f"  {level:<5} {check:<{width}}  {msg}")
    fails = sum(1 for r in RESULTS if r[0] == "FAIL")
    warns = sum(1 for r in RESULTS if r[0] == "WARN")
    if TODO:
        print("\nTo do by hand (one line each):")
        for t in dict.fromkeys(TODO):
            print(f"  - {t}")
    print(f"\nverify: {fails} failure(s), {warns} warning(s)" + ("" if fails else "  -> SNSF people can sign in to GeoInt."))
    return 1 if (fails and mode == "enforce") else 0


if __name__ == "__main__":
    sys.exit(main())
