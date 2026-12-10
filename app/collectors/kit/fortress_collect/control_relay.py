"""Control relay, crawler side: does what the app side asked for in control.* of ONE lane's landing DB.

    app (no route out) --INSERT control.requests/targets--> landing_<lane> <--claim/finish-- this relay --> crawler / internet

The app side never connects into the crawler zone and holds no crawler credential: it writes rows as app_controller and
reads them back. One relay runs per lane (CONTROL_LANE), as that lane's DB account, in the crawler zone:

  news   ks_api requests -> KeywordScout's API (News Monitoring: sites, keywords, runs, logs, "crawl now").
         Own KeywordScout account (KS_RELAY_EMAIL / KS_RELAY_PASSWORD, created by signup on first start). No route out.
  adsb   aircraft_photo requests -> Planespotters (exact airframe) / Wikimedia Commons (aircraft type), with the ADS-B
         app's own budgets and breakers (adsb_backend.aircraft_photos, same code). Through the gateway (lane adsb).
         Answer = {"status": found|none|unavailable, "data": {...}}; the app caches it. One worker (budgets are per process).
  social control.targets -> public.monitor_targets (the table the social crawler reads), every TARGETS_SYNC_SECONDS (60):
         an existing target (same platform, type, value in any group) is switched on/off; a new active one is added in
         group "app". Never deletes. No requests, no route out.

Every request is validated against control.REQUEST_KINDS before use (anything else is refused, with the reason).
It wakes on NOTIFY control_requests (and every 2 s); finished rows of its kinds are pruned after CONTROL_KEEP_HOURS (6).
    python -m fortress_collect.control_relay          Env: PG* (the lane's landing account), CONTROL_LANE, see above.
"""
from __future__ import annotations

import json
import os
import select
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import control

MAX_RESULT = 900_000          # under control.requests' 1 MB result check


# ------------------------------------------------------------------ news: KeywordScout
class KeywordScout:
    def __init__(self, base: str, email: str, password: str):
        self.base, self.email, self.password = base.rstrip("/"), email, password
        self._token = ""
        self._lock = threading.Lock()

    def _raw(self, method: str, path: str, params=None, body=None, token="", timeout=30.0):
        url = self.base + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def _login(self) -> str:
        creds = {"email": self.email, "password": self.password}
        st, raw = self._raw("POST", "/api/auth/login", body=creds)
        if st in (400, 401, 404):
            self._raw("POST", "/api/auth/signup", body={**creds, "full_name": "Fortress control relay"})
            st, raw = self._raw("POST", "/api/auth/login", body=creds)
        if st != 200:
            raise RuntimeError(f"KeywordScout login failed: HTTP {st}")
        return json.loads(raw).get("access_token", "")

    def token(self, renew=False) -> str:
        with self._lock:
            if renew or not self._token:
                self._token = self._login()
            return self._token

    def call(self, method, path, params, body, timeout) -> dict:
        st, raw = self._raw(method, path, params, body, self.token(), timeout)
        if st == 401:
            st, raw = self._raw(method, path, params, body, self.token(renew=True), timeout)
        out = {"http_status": st}
        try:
            out["json"] = json.loads(raw) if raw else {}
        except ValueError:
            out["text"] = raw[:4000].decode("utf-8", "replace")
        if len(json.dumps(out)) > MAX_RESULT:
            out = {"http_status": 502, "text": f"KeywordScout answer too large to relay ({len(raw)} bytes) for {path}"}
        return out


class NewsLane:
    kinds = ["ks_api"]
    workers = int(os.environ.get("CONTROL_WORKERS", "4"))

    def __init__(self):
        self.ks = KeywordScout(os.environ.get("KS_API", "http://172.30.0.12:8020"),
                               os.environ["KS_RELAY_EMAIL"], os.environ["KS_RELAY_PASSWORD"])
        self.ks.token()
        print(f"control relay (news): KeywordScout login ok at {self.ks.base}", flush=True)

    def handle(self, req) -> tuple[dict, str]:
        p = req.payload
        res = self.ks.call(p["method"], p["path"], p["params"], p["body"], p["timeout"])
        return res, f"{p['method']} {p['path']} -> {res['http_status']}"


# ------------------------------------------------------------------ adsb: aircraft photos, FR24 recovery, registry sync
class AdsbLane:
    kinds = ["aircraft_photo", "fr24_search", "fr24_tracks", "registry_sync"]
    workers = 1                     # the photo service's budgets/breakers are per process: one worker keeps them true

    def __init__(self):
        import asyncio
        from adsb_backend import aircraft_photos       # the ADS-B lane image ships the same module as the app
        self.asyncio = asyncio
        self.loop = asyncio.new_event_loop()
        self.svc = aircraft_photos.PhotoService()
        print(f"control relay (adsb): photo lookups, airframe level "
              f"{'on' if aircraft_photos.PLANESPOTTERS_READY else 'off (no PHOTO_CONTACT_EMAIL)'}", flush=True)

    @staticmethod
    def _fr24_recovery_gate() -> tuple[str | None, tuple[dict, str] | None]:
        """Return (token, None) if paid FR24 credit calls are enabled, else (None, error_result)."""
        write_mode = os.environ.get("WRITE_MODE", "").strip().lower()
        enabled = os.environ.get("FR24_RECOVERY_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
        if write_mode == "shadow" or not enabled:
            reason = f"WRITE_MODE={write_mode or 'unset'}, FR24_RECOVERY_ENABLED={os.environ.get('FR24_RECOVERY_ENABLED', 'false')}"
            return None, (
                {"http_status": 503, "error": f"FR24 paid API recovery is gated off until cutover ({reason})"},
                f"fr24_recovery -> 503 (gated off: {reason})",
            )
        raw = os.environ.get("FR24_API_TOKEN", "").strip()
        if raw.startswith("token-"):
            raw = raw[len("token-"):].strip()
        if not raw:
            return None, (
                {"http_status": 503, "error": "FR24_API_TOKEN is not configured in crawler secrets"},
                "fr24_recovery -> 503 (no token)",
            )
        return raw, None

    def _handle_fr24_search(self, p: dict) -> tuple[dict, str]:
        import httpx
        token, blocked = self._fr24_recovery_gate()
        if blocked:
            return blocked
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "Accept-Version": "v1"}
        url = "https://fr24api.flightradar24.com/api/flight-summary/light"
        flights = []
        credits_rem = None
        last_status = 200
        last_err = ""
        with httpx.Client(timeout=15.0) as client:
            for val in p["values"]:
                resp = client.get(url, headers=headers, params={
                    p["mode"]: val,
                    "flight_datetime_from": p["from"],
                    "flight_datetime_to": p["to"],
                })
                last_status = resp.status_code
                if resp.status_code in (401, 402):
                    return {"http_status": resp.status_code, "error": resp.text[:200]}, f"fr24_search -> {resp.status_code}"
                if resp.status_code == 200:
                    data = (resp.json() or {}).get("data") or []
                    if data:
                        flights = data
                        credits_rem = resp.headers.get("x-fr24-credits-remaining")
                        break
                else:
                    last_err = resp.text[:200]
        out = {"http_status": last_status, "data": flights, "credits_remaining": credits_rem, "error": last_err}
        if len(json.dumps(out)) > MAX_RESULT:
            out["data"] = flights[:25]
        return out, f"fr24_search {p['mode']}={p['values']} -> {last_status} ({len(out['data'])} flights)"

    def _handle_fr24_tracks(self, p: dict) -> tuple[dict, str]:
        import httpx
        token, blocked = self._fr24_recovery_gate()
        if blocked:
            return blocked
        fid = p["flight_id"]
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "Accept-Version": "v1"}
        url = f"https://fr24api.flightradar24.com/api/flight-tracks?flight_id={fid}"
        with httpx.Client(timeout=40.0) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code != 200:
                return {"http_status": resp.status_code, "tracks": [], "error": resp.text[:200]}, f"fr24_tracks {fid} -> {resp.status_code}"
            body = resp.json()
            if isinstance(body, list) and body:
                tracks = body[0].get("tracks", [])
            elif isinstance(body, dict):
                tracks = (body.get("data") or {}).get("track") or body.get("track") or body.get("data") or []
            else:
                tracks = []
            credits_rem = resp.headers.get("x-fr24-credits-remaining")
        out = {"http_status": 200, "tracks": tracks, "credits_remaining": credits_rem}
        if len(json.dumps(out)) > MAX_RESULT:
            return {"http_status": 502, "tracks": [], "error": f"FR24 track payload too large ({len(tracks)} pts)"}, f"fr24_tracks {fid} -> too large"
        return out, f"fr24_tracks {fid} -> 200 ({len(tracks)} pts)"

    def _handle_registry_sync(self, p: dict) -> tuple[dict, str]:
        from adsb_backend.services.registry_sync import run_registry_sync
        res = self.loop.run_until_complete(
            run_registry_sync(sources=p["sources"], update_existing=p.get("update_existing"), trigger_type="on_demand")
        )
        return res, f"registry_sync {p['sources']} -> {res.get('status')}"

    def handle(self, req) -> tuple[dict, str]:
        p = req.payload
        if req.kind == "aircraft_photo":
            if p["what"] == "airframe":
                coro = self.svc._planespotters(p["hex"], p.get("reg"))
            else:
                coro = self.svc._commons(p.get("type_code"), p.get("model"))
            status, data = self.loop.run_until_complete(coro)
            return {"status": status, "data": data}, f"photo {p['what']} {p['key']} -> {status}"
        if req.kind == "fr24_search":
            return self._handle_fr24_search(p)
        if req.kind == "fr24_tracks":
            return self._handle_fr24_tracks(p)
        if req.kind == "registry_sync":
            return self._handle_registry_sync(p)
        raise RuntimeError(f"unsupported kind {req.kind}")


# ------------------------------------------------------------------ social: targets
class SocialLane:
    kinds: list[str] = []
    workers = 0
    SYNC_S = float(os.environ.get("TARGETS_SYNC_SECONDS", "60"))

    def __init__(self):
        print("control relay (social): control.targets -> public.monitor_targets", flush=True)

    @staticmethod
    def sync(conn, since) -> tuple[int, int, object]:
        """Apply targets changed since `since` (None = all). Returns (switched, added, new watermark)."""
        with conn.cursor() as cur:
            cur.execute("""SELECT id, feed, kind, value, active, updated_at FROM control.targets
                           WHERE lane = 'social' AND (%s::timestamptz IS NULL OR updated_at > %s::timestamptz)
                           ORDER BY updated_at""", (since, since))
            rows = cur.fetchall()
            switched = added = 0
            mark = since
            for tid, feed, kind, value, active, upd in rows:
                try:
                    value = control.validate_target(kind, value)
                except control.Refused as e:
                    print(f"target {tid} skipped: {e}", flush=True)
                    continue
                cur.execute("""UPDATE public.monitor_targets SET enabled = %s, updated_at = now()
                               WHERE platform = %s AND target_type = %s AND lower(value) = lower(%s) AND enabled IS DISTINCT FROM %s""",
                            (active, feed, kind, value, active))
                switched += cur.rowcount
                if active:
                    cur.execute("""INSERT INTO public.monitor_targets (platform, target_type, value, group_name, enabled, extra)
                                   SELECT %s, %s, %s, 'app', true, jsonb_build_object('source', 'app', 'control_id', %s::bigint)
                                   WHERE NOT EXISTS (SELECT 1 FROM public.monitor_targets
                                                     WHERE platform = %s AND target_type = %s AND lower(value) = lower(%s))""",
                                (feed, kind, value, tid, feed, kind, value))
                    added += cur.rowcount
                mark = upd
        conn.commit()
        return switched, added, mark


LANES = {"news": NewsLane, "adsb": AdsbLane, "social": SocialLane}


# ------------------------------------------------------------------ plumbing
def _connect():
    import psycopg2
    return psycopg2.connect(application_name=os.environ.get("PGAPPNAME", "control-relay"))


def worker(n: int, lane_name: str, lane, wake: threading.Event, stop: threading.Event) -> None:
    conn = None
    while not stop.is_set():
        try:
            conn = conn or _connect()
            req = control.claim(conn, lane_name, lane.kinds, f"control-relay.{lane_name}#{n}")
            if req is None:
                wake.wait(2.0)
                wake.clear()
                continue
            t0 = time.monotonic()
            try:
                res, what = lane.handle(req)
                control.finish(conn, req.id, ok=True, result=res)
                print(f"#{req.id} {what} ({time.monotonic() - t0:.2f}s)", flush=True)
            except Exception as e:  # noqa: BLE001 - recorded on the row, the app shows it
                control.finish(conn, req.id, ok=False, error=f"{type(e).__name__}: {e}"[:2000])
                print(f"#{req.id} {req.kind} failed: {type(e).__name__}", flush=True)
        except Exception as e:  # noqa: BLE001 - DB gone: reconnect after a pause
            print(f"worker {n}: {type(e).__name__}: {str(e)[:200]}", flush=True)
            try:
                conn and conn.close()
            except Exception:  # noqa: BLE001
                pass
            conn = None
            stop.wait(5)


def listener(lane, wake: threading.Event, stop: threading.Event) -> None:
    keep = int(float(os.environ.get("CONTROL_KEEP_HOURS", os.environ.get("KS_RELAY_KEEP_HOURS", "6"))))
    last_house = 0.0
    while not stop.is_set():
        try:
            conn = _connect()
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("LISTEN control_requests")
            while not stop.is_set():
                if select.select([conn], [], [], 5.0)[0]:
                    conn.poll()
                    if conn.notifies:
                        conn.notifies.clear()
                        wake.set()
                if time.monotonic() - last_house > 600:
                    with conn.cursor() as cur:
                        for kind in lane.kinds:
                            cur.execute("SELECT control.prune_requests(%s, make_interval(hours => %s::int))", (kind, keep))
                            print(f"housekeeping: pruned {cur.fetchone()[0]} finished {kind} rows older than {keep} h", flush=True)
                    last_house = time.monotonic()
        except Exception as e:  # noqa: BLE001
            print(f"listener: {type(e).__name__}: {str(e)[:200]}", flush=True)
            stop.wait(5)


def targets_loop(lane, stop: threading.Event) -> None:
    since = None
    while not stop.is_set():
        try:
            conn = _connect()
            try:
                switched, added, since = lane.sync(conn, since)
                if switched or added:
                    print(f"targets: {switched} switched on/off, {added} added", flush=True)
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            print(f"targets: {type(e).__name__}: {str(e)[:200]}", flush=True)
        stop.wait(lane.SYNC_S)


def main() -> int:
    lane_name = os.environ.get("CONTROL_LANE", "news")
    lane = LANES[lane_name]()
    wake, stop = threading.Event(), threading.Event()
    threads = []
    if lane.kinds:
        threads.append(threading.Thread(target=listener, args=(lane, wake, stop), daemon=True))
        threads += [threading.Thread(target=worker, args=(i, lane_name, lane, wake, stop), daemon=True) for i in range(lane.workers)]
    if hasattr(lane, "sync"):
        threads.append(threading.Thread(target=targets_loop, args=(lane, stop), daemon=True))
    for t in threads:
        t.start()
    try:
        while True:
            time.sleep(60)
            if lane.kinds:
                c = _connect()
                try:
                    n = control.expire(c)
                    if n:
                        print(f"expired {n} queued requests past their deadline", flush=True)
                finally:
                    c.close()
    except KeyboardInterrupt:
        stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
