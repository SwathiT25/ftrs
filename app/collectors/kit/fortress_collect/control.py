"""Control channel, crawler side (v2, plan 16 step 10; tables: deploy/compose/landing/control.sql).

The app side writes watch-list targets and one-off requests into `control.*` of the lane's landing DB. A lane:
  - reads its active targets, or exports them to a file in the format its crawler already reads (no crawler change):
        python -m fortress_collect.control export --feed trusted-sites --kind keyword --out /work/keywords.txt
  - claims a queued request, does it, and records the outcome; the status reaches the app copy by replication:
        req = claim(conn, kinds=["aircraft_photo"], worker="adsb.photos#42") ... finish(conn, req.id, ok=True, result={...})
Everything that arrives here came from the other zone, so every payload is checked against REQUEST_KINDS before use
and refused (status 'refused', with the reason) when it does not match. The DB connection is any DB-API connection
with %s parameters (psycopg2/psycopg); the CLI uses the standard PG* variables of the lane's landing account.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit

HEX = re.compile(r"^[0-9a-f]{6}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class Refused(ValueError):
    """The request is malformed or not allowed; recorded as status 'refused'."""


def _need(p: dict, allowed: set[str], required: set[str]) -> None:
    extra = set(p) - allowed
    if extra:
        raise Refused(f"unexpected fields: {sorted(extra)}")
    missing = required - set(p)
    if missing:
        raise Refused(f"missing fields: {sorted(missing)}")


def _hex(p: dict) -> dict:
    _need(p, {"hex", "reason"}, {"hex"})
    h = str(p["hex"]).strip().lower()
    if not HEX.match(h):
        raise Refused("hex must be a 6-digit ICAO address")
    return {"hex": h, "reason": str(p.get("reason", ""))[:200]}


def _url(p: dict) -> dict:
    _need(p, {"url", "reason"}, {"url"})
    u = str(p["url"]).strip()
    parts = urlsplit(u)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise Refused("url must be http(s) with a host and no credentials")
    try:
        ipaddress.ip_address(parts.hostname)
        is_ip = True
    except ValueError:
        is_ip = False
    if is_ip:
        raise Refused("url must use a host name, not an IP address")   # the gateway refuses IP literals too
    if len(u) > 2000:
        raise Refused("url too long")
    return {"url": u, "reason": str(p.get("reason", ""))[:200]}


def _scene(p: dict) -> dict:
    _need(p, {"bbox", "date_from", "date_to", "max_cloud", "reason"}, {"bbox", "date_from", "date_to"})
    bbox = p["bbox"]
    if not (isinstance(bbox, list) and len(bbox) == 4 and all(isinstance(v, (int, float)) for v in bbox)):
        raise Refused("bbox must be [west, south, east, north]")
    w, s, e, n = bbox
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90) or (e - w) * (n - s) > 4.0:
        raise Refused("bbox out of range or larger than 4 square degrees")
    if not (DATE.match(str(p["date_from"])) and DATE.match(str(p["date_to"])) and p["date_from"] <= p["date_to"]):
        raise Refused("date_from/date_to must be YYYY-MM-DD, in order")
    cloud = p.get("max_cloud", 30)
    if not isinstance(cloud, (int, float)) or not 0 <= cloud <= 100:
        raise Refused("max_cloud must be 0..100")
    return {"bbox": [float(v) for v in bbox], "date_from": p["date_from"], "date_to": p["date_to"], "max_cloud": cloud,
            "reason": str(p.get("reason", ""))[:200]}


def _photo(p: dict) -> dict:
    """aircraft_photo: one provider lookup for the ADS-B photo cache (the app decides what may be looked up: it never
    asks the airframe level for military/UAV/watchlist aircraft)."""
    _need(p, {"what", "key", "hex", "reg", "type_code", "model"}, {"what", "key"})
    what = p["what"]
    if what == "airframe":
        h = str(p.get("hex", "")).strip().upper()
        if not re.fullmatch(r"[0-9A-F]{6}", h) or str(p["key"]).upper() != h:
            raise Refused("airframe lookup needs a 6-digit ICAO hex equal to key")
        reg = re.sub(r"[^A-Z0-9-]", "", str(p.get("reg") or "").upper())[:10] or None
        return {"what": what, "key": h, "hex": h, "reg": reg}
    if what == "type":
        key = str(p["key"]).strip().upper()
        tc = re.sub(r"[^A-Z0-9]", "", str(p.get("type_code") or "").upper())[:8] or None
        model = str(p.get("model") or "").strip()[:80] or None
        if not re.fullmatch(r"[A-Z0-9 ]{1,80}", key) or any(ord(c) < 32 for c in (model or "")):
            raise Refused("type lookup needs a short type key")
        return {"what": what, "key": key, "type_code": tc, "model": model}
    raise Refused("what must be airframe or type")


# ks_api: News Monitoring's calls to KeywordScout (trusted sites), carried as rows because the app side has no route to
# the crawler zone (relay: control_relay.py). Only these method + path shapes are relayed; anything else is refused.
# Reads = the dashboard's health/stats/runs/logs; writes = add/edit/toggle/delete a source or keyword, start a crawl/search.
_KS_SEG = r"[A-Za-z0-9_.:%-]{1,128}"
KS_API_ROUTES = {
    "GET": [r"/openapi\.json", r"/api/ts/(stats|pipelines|sources|keywords)(/" + _KS_SEG + r"){0,4}"],
    "POST": [r"/api/ts/(sources|keywords)", r"/api/(ts/)?multi-article/collect", r"/api/search"],
    "PUT": [r"/api/ts/(sources|keywords)/" + _KS_SEG],
    "PATCH": [r"/api/ts/(sources|keywords)/" + _KS_SEG + r"(/toggle)?"],
    "DELETE": [r"/api/ts/(sources|keywords)/" + _KS_SEG],
}
_KS_RE = {m: [re.compile("^" + p + "$") for p in ps] for m, ps in KS_API_ROUTES.items()}


def _ks_api(p: dict) -> dict:
    _need(p, {"method", "path", "params", "body", "timeout"}, {"method", "path"})
    method = str(p["method"]).upper()
    path = str(p["path"])
    if method not in _KS_RE:
        raise Refused(f"method {method} not allowed")
    if ".." in path or "//" in path or not any(r.match(path) for r in _KS_RE[method]):
        raise Refused(f"{method} {path[:120]} is not an allowed KeywordScout route")
    params = p.get("params") or {}
    if not isinstance(params, dict) or len(params) > 20 or not all(
            isinstance(k, str) and len(k) <= 64 and (v is None or isinstance(v, (str, int, float, bool)))
            and len(str(v)) <= 512 for k, v in params.items()):
        raise Refused("params must be at most 20 short scalar values")
    timeout = p.get("timeout", 30)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 900:
        raise Refused("timeout must be 1..900 seconds")
    return {"method": method, "path": path, "params": {k: v for k, v in params.items() if v is not None},
            "body": p.get("body"), "timeout": float(timeout)}


def _fr24_search(p: dict) -> dict:
    _need(p, {"mode", "values", "from", "to"}, {"mode", "values", "from", "to"})
    mode = str(p["mode"]).strip().lower()
    if mode not in ("registrations", "callsigns"):
        raise Refused("mode must be registrations or callsigns")
    vals = p["values"]
    if not isinstance(vals, list) or not (1 <= len(vals) <= 5):
        raise Refused("values must be a list of 1..5 items")
    clean_vals = []
    for v in vals:
        s = re.sub(r"[^A-Z0-9-]", "", str(v or "").strip().upper())
        if not s or len(s) > 16:
            raise Refused("invalid registration/callsign value")
        clean_vals.append(s)
    iso_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
    t_from = str(p["from"]).strip()
    t_to = str(p["to"]).strip()
    if not (iso_re.match(t_from) and iso_re.match(t_to)) or t_from > t_to:
        raise Refused("from/to must be UTC ISO timestamps in order")
    return {"mode": mode, "values": clean_vals, "from": t_from, "to": t_to}


def _fr24_tracks(p: dict) -> dict:
    _need(p, {"flight_id"}, {"flight_id"})
    fid = str(p["flight_id"]).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", fid):
        raise Refused("flight_id must be 1..32 alphanumeric chars")
    return {"flight_id": fid}


def _registry_sync(p: dict) -> dict:
    _need(p, {"sources", "update_existing"}, {"sources"})
    srcs = p["sources"]
    if not isinstance(srcs, list) or not srcs:
        raise Refused("sources must be a non-empty list")
    clean = []
    for s in srcs:
        k = str(s or "").strip().lower()
        if k not in ("faa", "adsb", "opensky"):
            raise Refused(f"unsupported registry source {s!r}")
        if k not in clean:
            clean.append(k)
    upd = p.get("update_existing")
    if upd is not None and not isinstance(upd, bool):
        raise Refused("update_existing must be boolean or null")
    return {"sources": clean, "update_existing": upd}


# kind -> (lane, validator). A kind not listed here is refused: adding one is a code review, not a row.
REQUEST_KINDS = {
    "fr24_lookup": ("adsb", _hex),
    "fr24_search": ("adsb", _fr24_search),
    "fr24_tracks": ("adsb", _fr24_tracks),
    "registry_sync": ("adsb", _registry_sync),
    "aircraft_photo": ("adsb", _photo),
    "refetch_url": ("news", _url),
    "planet_scene": ("imagery", _scene),
    "ks_api": ("news", _ks_api),
}
TARGET_KINDS = {"keyword", "handle", "channel", "profile", "hex", "callsign", "site", "aoi",
                # the social crawler's own target types (public.monitor_targets.target_type, 05/12)
                "hashtag", "username", "forum", "server", "source", "aggression_keyword", "phone_number"}


def validate_request(lane: str, kind: str, payload) -> dict:
    if kind not in REQUEST_KINDS:
        raise Refused(f"unknown request kind {kind!r}")
    want_lane, check = REQUEST_KINDS[kind]
    if lane != want_lane:
        raise Refused(f"{kind} belongs to lane {want_lane}, not {lane}")
    if not isinstance(payload, dict):
        raise Refused("payload must be a JSON object")
    return check(payload)


def validate_target(kind: str, value: str) -> str:
    if kind not in TARGET_KINDS:
        raise Refused(f"unknown target kind {kind!r}")
    v = str(value).strip()
    if not 1 <= len(v) <= 512 or any(ord(c) < 32 for c in v):
        raise Refused("value must be 1..512 printable characters")
    if kind == "hex" and not HEX.match(v.lower()):
        raise Refused("hex must be a 6-digit ICAO address")
    return v.lower() if kind == "hex" else v


@dataclass
class Request:
    id: int
    kind: str
    payload: dict


def targets(conn, feed: str, kind: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT value FROM control.targets WHERE feed = %s AND kind = %s AND active ORDER BY id", (feed, kind))
        return [r[0] for r in cur.fetchall()]


def claim(conn, lane: str, kinds: list[str], worker: str) -> Request | None:
    """Take the oldest queued request of these kinds (SKIP LOCKED: several workers never take the same one).
    A request whose payload does not validate is finished as 'refused' and the next one is tried."""
    while True:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE control.requests SET status = 'running', claimed_by = %s, started_at = now(), attempts = attempts + 1
                WHERE id = (SELECT id FROM control.requests
                            WHERE status = 'queued' AND kind = ANY(%s) AND not_after > now()
                            ORDER BY requested_at FOR UPDATE SKIP LOCKED LIMIT 1)
                RETURNING id, kind, payload""", (worker[:128], list(kinds)))
            row = cur.fetchone()
        conn.commit()
        if row is None:
            return None
        rid, kind, payload = row
        if isinstance(payload, str):
            payload = json.loads(payload)
        try:
            return Request(rid, kind, validate_request(lane, kind, payload))
        except Refused as e:
            finish(conn, rid, ok=False, error=str(e), refused=True)


def finish(conn, rid: int, ok: bool, result: dict | None = None, error: str | None = None, refused: bool = False) -> None:
    status = "done" if ok else ("refused" if refused else "failed")
    with conn.cursor() as cur:
        cur.execute("UPDATE control.requests SET status = %s, finished_at = now(), result = %s, error = %s WHERE id = %s",
                    (status, json.dumps(result) if result is not None else None, (error or None) and error[:2000], rid))
    conn.commit()


def expire(conn) -> int:
    """Queued requests past not_after are refused as expired (nobody silently drops them)."""
    with conn.cursor() as cur:
        cur.execute("""UPDATE control.requests SET status = 'refused', finished_at = now(), error = 'expired before a worker took it'
                       WHERE status = 'queued' AND not_after <= now()""")
        n = cur.rowcount
    conn.commit()
    return n


def write_targets(values: list[str], out: str, fmt: str) -> None:
    text = json.dumps(values, ensure_ascii=False, indent=1) + "\n" if fmt == "json" else "".join(v + "\n" for v in values)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, out)          # atomic: the crawler never reads a half-written file


def _connect():
    import psycopg2                 # lane images ship psycopg2; PG* env = the lane's landing account
    return psycopg2.connect(application_name=os.environ.get("PGAPPNAME", "control"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="fortress_collect.control")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export", help="write the feed's active targets to a file its crawler reads")
    ex.add_argument("--feed", required=True); ex.add_argument("--kind", required=True)
    ex.add_argument("--out", required=True); ex.add_argument("--format", choices=["lines", "json"], default="lines")
    ex.add_argument("--keep-if-empty", action="store_true", help="leave the existing file when no target is active")
    sub.add_parser("expire", help="refuse queued requests past their deadline")
    a = ap.parse_args(argv)
    conn = _connect()
    try:
        if a.cmd == "export":
            vals = targets(conn, a.feed, a.kind)
            if not vals and a.keep_if_empty and os.path.exists(a.out):
                print(f"no active {a.kind} targets for {a.feed}; kept {a.out}")
                return 0
            write_targets(vals, a.out, a.format)
            print(f"{len(vals)} {a.kind} targets -> {a.out}")
        elif a.cmd == "expire":
            print(f"expired {expire(conn)}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
