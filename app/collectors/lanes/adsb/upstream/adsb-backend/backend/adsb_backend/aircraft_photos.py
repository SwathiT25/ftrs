"""Aircraft photo service: exact airframe (Planespotters) -> aircraft TYPE (Wikimedia Commons) -> nothing (the UI then
shows its own symbol illustration).

Design goals: the map must never wait on, or be broken by, an external service, and no provider may ever be pushed
into rate limiting.
  * Only the backend calls out, from one place, with a descriptive User-Agent that names the app and a contact
    (Planespotters requires this for server-side clients; set PHOTO_CONTACT_EMAIL).
  * Never on the hot path: a lookup happens only when a user asks for a photo, and every answer is cached for everyone
    (found: PHOTO_TTL_DAYS, default 90; "no photo": NEGATIVE_TTL_DAYS, default 10; type photos: 30 days).
  * Hard budgets per provider (token bucket + hourly cap), identical in-flight requests are merged, and a circuit
    breaker honours Retry-After / backs off exponentially after 429/403/5xx/timeouts. When a provider is unavailable or
    over budget the caller gets an immediate "none" (not cached), never an error.
  * Only links + credits are stored for Planespotters (hot-linked by the browser with the required credit and link back);
    Wikimedia thumbnails are freely licensed and carry their licence + author.
  * Privacy: the exact-airframe lookup tells an external site which aircraft we are looking at, so it is skipped for
    military/UAV aircraft and anything on the watchlist unless PHOTO_EXTERNAL_SENSITIVE=true. Type-level lookups do not
    identify an aircraft and are allowed.
"""
import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

PHOTO_TTL_DAYS = float(os.getenv("PHOTO_TTL_DAYS", "90"))
TYPE_TTL_DAYS = float(os.getenv("PHOTO_TYPE_TTL_DAYS", "30"))
NEGATIVE_TTL_DAYS = float(os.getenv("PHOTO_NEGATIVE_TTL_DAYS", "10"))
ENABLED = os.getenv("PHOTO_LOOKUP_ENABLED", "true").lower() in ("1", "true", "yes")
ALLOW_SENSITIVE = os.getenv("PHOTO_EXTERNAL_SENSITIVE", "false").lower() in ("1", "true", "yes")
CONTACT = os.getenv("PHOTO_CONTACT_EMAIL", "").strip()
USER_AGENT = os.getenv("PHOTO_USER_AGENT") or f"FortressADSB/1.0 (aircraft photo lookup; contact: {CONTACT or 'not-set'})"
# Planespotters rejects server requests whose User-Agent has no real contact (email or URL). Without one configured the
# exact-airframe lookup stays off and only type photos are served - never a fake contact.
PLANESPOTTERS_READY = bool(re.search(r"[^@\s]+@[^@\s]+\.[a-z]{2,}|https?://", USER_AGENT + " " + CONTACT, re.I)) if (CONTACT or os.getenv("PHOTO_USER_AGENT")) else False
TIMEOUT_S = 6.0
# V.2 (no route out on the app host): with ADSB_CONTROL_DSN set (app_controller on the ADS-B landing DB) the two provider
# calls are not made here. A cache miss queues an aircraft_photo request (control.requests) and answers "none" at once
# (not cached); the crawler-side relay does the call with this same code and its answer is cached on the next look.
CONTROL_DSN = os.getenv("ADSB_CONTROL_DSN", "").strip()
CONTROL_RETRY_S = 600        # a failed/refused/expired request is asked again after 10 minutes, not on every look
CONTROL_WAIT_S = float(os.getenv("ADSB_PHOTO_CONTROL_WAIT_S", "3.0"))  # brief wait so first hover gets relay result
OFFLINE_NO_DIRECT = os.getenv("ADSB_DIODE_OFFLINE", "false").strip().lower() in ("1", "true", "yes", "on")

TABLE_SQL = """
CREATE TABLE IF NOT EXISTS flight_tracking_adsb.aircraft_photo_cache (
    key_type    TEXT NOT NULL,            -- 'hex' | 'type'
    key         TEXT NOT NULL,
    status      TEXT NOT NULL,            -- 'found' | 'none'
    source      TEXT,
    thumb_url   TEXT,
    link        TEXT,
    credit      TEXT,
    license     TEXT,
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (key_type, key)
)"""

# ICAO type designator -> search name for Wikimedia Commons (type-level photo)
TYPE_NAMES = {
    "F16": "General Dynamics F-16 Fighting Falcon", "F15": "McDonnell Douglas F-15 Eagle", "F18": "McDonnell Douglas F/A-18 Hornet",
    "F22": "Lockheed Martin F-22 Raptor", "F35": "Lockheed Martin F-35 Lightning II", "EUFI": "Eurofighter Typhoon",
    "RFAL": "Dassault Rafale", "GRIF": "Saab JAS 39 Gripen", "SU27": "Sukhoi Su-27", "SU30": "Sukhoi Su-30", "SU35": "Sukhoi Su-35",
    "MIG29": "Mikoyan MiG-29", "J10": "Chengdu J-10", "JF17": "PAC JF-17 Thunder", "M2000": "Dassault Mirage 2000", "A10": "Fairchild Republic A-10 Thunderbolt II",
    "C17": "Boeing C-17 Globemaster III", "C130": "Lockheed C-130 Hercules", "C30J": "Lockheed Martin C-130J Super Hercules",
    "C27J": "Alenia C-27J Spartan", "C5M": "Lockheed C-5 Galaxy", "A400": "Airbus A400M Atlas", "IL76": "Ilyushin Il-76", "AN124": "Antonov An-124 Ruslan",
    "Y20": "Xian Y-20", "C2": "Grumman C-2 Greyhound", "V22": "Bell Boeing V-22 Osprey", "C160": "Transall C-160",
    "KC135": "Boeing KC-135 Stratotanker", "K35R": "Boeing KC-135 Stratotanker", "KC10": "McDonnell Douglas KC-10 Extender",
    "KC46": "Boeing KC-46 Pegasus", "MRTT": "Airbus A330 MRTT", "IL78": "Ilyushin Il-78",
    "P8": "Boeing P-8 Poseidon", "P3": "Lockheed P-3 Orion", "E3TF": "Boeing E-3 Sentry", "E8": "Northrop Grumman E-8 Joint STARS",
    "RC135": "Boeing RC-135", "U2": "Lockheed U-2", "Q9": "General Atomics MQ-9 Reaper", "E737": "Boeing 737 AEW&C",
    "AH64": "Boeing AH-64 Apache", "UH60": "Sikorsky UH-60 Black Hawk", "H60": "Sikorsky UH-60 Black Hawk", "CH47": "Boeing CH-47 Chinook",
    "H47": "Boeing CH-47 Chinook", "CH53": "Sikorsky CH-53 Sea Stallion", "H53": "Sikorsky CH-53 Sea Stallion", "NH90": "NHIndustries NH90",
    "AW101": "AgustaWestland AW101 Merlin", "MI8": "Mil Mi-8", "MI17": "Mil Mi-17", "MI24": "Mil Mi-24", "MI28": "Mil Mi-28", "KA52": "Kamov Ka-52",
    "EC35": "Eurocopter EC135", "EC45": "Eurocopter EC145", "AS50": "Eurocopter AS350 Écureuil", "AS55": "Eurocopter AS355", "R44": "Robinson R44",
    "R22": "Robinson R22", "B06": "Bell 206 JetRanger", "B407": "Bell 407", "B412": "Bell 412", "A109": "AgustaWestland AW109", "A139": "AgustaWestland AW139",
    "S76": "Sikorsky S-76", "S92": "Sikorsky S-92", "H135": "Airbus Helicopters H135", "H145": "Airbus Helicopters H145", "H160": "Airbus Helicopters H160",
    "A320": "Airbus A320", "A321": "Airbus A321", "A319": "Airbus A319", "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A359": "Airbus A350 XWB",
    "A388": "Airbus A380", "B737": "Boeing 737", "B738": "Boeing 737-800", "B744": "Boeing 747-400", "B748": "Boeing 747-8", "B772": "Boeing 777-200",
    "B77W": "Boeing 777-300ER", "B788": "Boeing 787-8 Dreamliner", "B789": "Boeing 787-9 Dreamliner", "B752": "Boeing 757-200", "B763": "Boeing 767-300",
    "E190": "Embraer 190", "AT72": "ATR 72", "DH8D": "De Havilland Canada Dash 8 Q400", "CRJ9": "Bombardier CRJ900",
    "GLF5": "Gulfstream G550", "GLF6": "Gulfstream G650", "GLEX": "Bombardier Global Express", "C56X": "Cessna Citation Excel", "CL35": "Bombardier Challenger 350",
    "FA7X": "Dassault Falcon 7X", "C172": "Cessna 172", "PC12": "Pilatus PC-12", "L39": "Aero L-39 Albatros", "T38": "Northrop T-38 Talon", "PC21": "Pilatus PC-21",
    "AN32": "Antonov An-32", "CN35": "CASA CN-235", "D228": "Dornier 228", "F70": "Fokker 70", "IL38": "Ilyushin Il-38", "TU142": "Tupolev Tu-142",
    "JAGU": "SEPECAT Jaguar", "TEJAS": "HAL Tejas", "LCA": "HAL Tejas", "ALH": "HAL Dhruv", "DHRU": "HAL Dhruv", "LUH": "HAL Light Utility Helicopter",
    "LCH": "HAL Prachand", "HJT16": "HAL HJT-16 Kiran",
}

_GENERIC_TYPE_BLOCKLIST = {
    "UNKNOWN", "UNK", "NONE", "N/A", "NULL", "MILITARY", "CIVIL", "ADSB_ICAO",
    "ADSB_ICAO_NT", "DRON", "DRONE", "UAV", "OTHER", "TEST", "AIRCRAFT", "PLANE",
    "FLIGHT", "RAW", "TARGET", "TRACK"
}

_BANNED_PHOTO_PATTERNS = re.compile(
    r"\b(wreck|wreckage|crash|crashed|accident|debris|destroy|destroyed|damage|damaged|fatal|fatality|derelict|scrapped|hull-loss)\b|"
    r"mick\s*lobb|925596",
    re.I
)

def is_safe_photo(data):
    """Ensure no crashed, wreckage, accident, or destroyed aircraft photo is ever displayed."""
    if not data or not isinstance(data, dict):
        return False
    combined = f"{data.get('thumb_url', '')} {data.get('link', '')} {data.get('credit', '')} {data.get('license', '')}"
    return not bool(_BANNED_PHOTO_PATTERNS.search(combined))

_PS_HEX = "https://api.planespotters.net/pub/photos/hex/{}"
_PS_REG = "https://api.planespotters.net/pub/photos/reg/{}"
_COMMONS = "https://commons.wikimedia.org/w/api.php"
_HEX6 = re.compile(r"^[0-9A-F]{6}$")


class TokenBucket:
    """rate per second with a burst, plus an hourly cap."""

    def __init__(self, rate, burst, hourly_cap, clock=time.monotonic):
        self.rate, self.burst, self.hourly_cap, self.clock = rate, burst, hourly_cap, clock
        self.tokens, self.t = float(burst), clock()
        self.hour_start, self.hour_count = clock(), 0

    def allow(self):
        now = self.clock()
        if now - self.hour_start >= 3600:
            self.hour_start, self.hour_count = now, 0
        if self.hour_count >= self.hourly_cap:
            return False
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        self.hour_count += 1
        return True


class Breaker:
    """Opens after repeated failures or on 429/403; honours Retry-After; backs off exponentially (max 30 min)."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.fails, self.open_until, self.level = clock, 0, 0.0, 0

    def available(self):
        return self.clock() >= self.open_until

    def success(self):
        self.fails, self.level = 0, 0

    def failure(self, retry_after=None, hard=False):
        self.fails += 1
        if hard or self.fails >= 3:
            wait = retry_after if retry_after else min(30 * 60, 60 * (2 ** self.level))
            self.open_until = self.clock() + wait
            self.level += 1
            self.fails = 0


class PhotoService:
    def __init__(self, client=None, clock=time.monotonic):
        self._client = client
        self.ps_bucket = TokenBucket(1.0, 3, int(os.getenv("PHOTO_PLANESPOTTERS_HOURLY", "1200")), clock)
        self.wm_bucket = TokenBucket(1.0, 2, int(os.getenv("PHOTO_WIKIMEDIA_HOURLY", "600")), clock)
        self.ps_breaker, self.wm_breaker = Breaker(clock), Breaker(clock)
        self.wm_lock = asyncio.Semaphore(1)          # Wikimedia asks for one request at a time
        self.inflight = {}
        self.stats = {"cache_hit": 0, "external": 0, "skipped_budget": 0, "skipped_breaker": 0, "skipped_sensitive": 0}

    @property
    def client(self):
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                                             follow_redirects=True)
        return self._client

    # ── cache ────────────────────────────────────────────────────────────────────────────────
    async def _cached(self, conn, key_type, key):
        row = await conn.fetchrow("SELECT * FROM flight_tracking_adsb.aircraft_photo_cache WHERE key_type=$1 AND key=$2 AND expires_at > NOW()", key_type, key)
        return dict(row) if row else None

    async def _store(self, conn, key_type, key, result, ttl_days):
        await conn.execute("""
            INSERT INTO flight_tracking_adsb.aircraft_photo_cache (key_type, key, status, source, thumb_url, link, credit, license, fetched_at, expires_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,NOW(), NOW() + ($9 || ' days')::interval)
            ON CONFLICT (key_type, key) DO UPDATE SET status=EXCLUDED.status, source=EXCLUDED.source, thumb_url=EXCLUDED.thumb_url,
                link=EXCLUDED.link, credit=EXCLUDED.credit, license=EXCLUDED.license, fetched_at=NOW(), expires_at=EXCLUDED.expires_at
        """, key_type, key, "found" if result else "none", (result or {}).get("source"), (result or {}).get("thumb_url"),
            (result or {}).get("link"), (result or {}).get("credit"), (result or {}).get("license"), str(ttl_days))

    # ── control channel (V.2) ────────────────────────────────────────────────────────────────
    async def _control_pool(self):
        if getattr(self, "_cpool", None) is None:
            import asyncpg
            self._cpool = await asyncpg.create_pool(CONTROL_DSN, min_size=0, max_size=2, command_timeout=5)
        return self._cpool

    @staticmethod
    async def _offline_unavailable():
        return "unavailable", None

    async def _via_control(self, payload):
        """('found', dict) | ('none', None) from the relay's answer, else ('unavailable', None) after queueing a request."""
        import json
        try:
            pool = await self._control_pool()
            async with pool.acquire() as conn:
                row = await conn.fetchrow("""
                    SELECT id, status, result, extract(epoch FROM now() - requested_at) AS age FROM control.requests
                    WHERE kind = 'aircraft_photo' AND payload->>'what' = $1 AND payload->>'key' = $2
                    ORDER BY id DESC LIMIT 1""", payload["what"], payload["key"])
                if row and row["status"] == "done":
                    res = json.loads(row["result"]) if isinstance(row["result"], str) else (row["result"] or {})
                    if res.get("status") in ("found", "none") and (res.get("status") == "none" or res.get("data")):
                        return res["status"], res.get("data")
                if row and row["status"] in ("queued", "running"):
                    rid = row["id"]
                elif row and row["age"] < CONTROL_RETRY_S:
                    return "unavailable", None
                else:
                    rid = await conn.fetchval("""INSERT INTO control.requests (lane, kind, payload, requested_by, not_after)
                                                 VALUES ('adsb', 'aircraft_photo', $1::jsonb, 'adsb-photos', now() + interval '1 hour')
                                                 RETURNING id""",
                                              json.dumps(payload))
                    self.stats["external"] += 1
                deadline = time.monotonic() + max(0.0, CONTROL_WAIT_S)
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.15)
                    r2 = await conn.fetchrow("SELECT status, result FROM control.requests WHERE id = $1", rid)
                    if not r2:
                        break
                    if r2["status"] == "done":
                        res = json.loads(r2["result"]) if isinstance(r2["result"], str) else (r2["result"] or {})
                        if res.get("status") in ("found", "none") and (res.get("status") == "none" or res.get("data")):
                            return res["status"], res.get("data")
                        break
                    if r2["status"] in ("failed", "refused", "cancelled"):
                        break
        except Exception:
            self._cpool = None
        return "unavailable", None

    # ── providers ────────────────────────────────────────────────────────────────────────────
    async def _planespotters(self, hex_code, reg):
        """Returns ('found', dict) | ('none', None) | ('unavailable', None)."""
        for url in [_PS_HEX.format(hex_code)] + ([_PS_REG.format(reg)] if reg else []):
            if not self.ps_breaker.available():
                self.stats["skipped_breaker"] += 1
                return "unavailable", None
            if not self.ps_bucket.allow():
                self.stats["skipped_budget"] += 1
                return "unavailable", None
            self.stats["external"] += 1
            try:
                r = await self.client.get(url)
            except Exception:
                self.ps_breaker.failure()
                return "unavailable", None
            if r.status_code in (429, 403):
                ra = r.headers.get("Retry-After")
                self.ps_breaker.failure(retry_after=float(ra) if ra and ra.replace(".", "", 1).isdigit() else None, hard=True)
                return "unavailable", None
            if r.status_code >= 500:
                self.ps_breaker.failure()
                return "unavailable", None
            self.ps_breaker.success()
            try:
                photos = (r.json() or {}).get("photos") or []
            except Exception:
                photos = []
            if photos:
                p = photos[0]
                thumb = (p.get("thumbnail_large") or p.get("thumbnail") or {}).get("src")
                if thumb:
                    return "found", {"source": "planespotters", "thumb_url": thumb, "link": p.get("link"),
                                     "credit": p.get("photographer") or "Planespotters.net", "license": "© photographer, via Planespotters.net"}
        return "none", None

    async def _commons(self, type_code, model):
        name = TYPE_NAMES.get((type_code or "").upper()) or (model or "").strip()
        if not name or name.strip().upper() in _GENERIC_TYPE_BLOCKLIST:
            return "none", None
        if (type_code or "").strip().upper() in _GENERIC_TYPE_BLOCKLIST and (type_code or "").upper() not in TYPE_NAMES:
            return "none", None
        if not self.wm_breaker.available():
            self.stats["skipped_breaker"] += 1
            return "unavailable", None
        if not self.wm_bucket.allow():
            self.stats["skipped_budget"] += 1
            return "unavailable", None
        async with self.wm_lock:
            self.stats["external"] += 1
            try:
                r = await self.client.get(_COMMONS, params={
                    "action": "query", "format": "json", "generator": "search", "gsrsearch": f'"{name}" aircraft filetype:bitmap',
                    "gsrnamespace": 6, "gsrlimit": 6, "prop": "imageinfo", "iiprop": "url|extmetadata|mime", "iiurlwidth": 480})
            except Exception:
                self.wm_breaker.failure()
                return "unavailable", None
        if r.status_code in (429, 403):
            ra = r.headers.get("Retry-After")
            self.wm_breaker.failure(retry_after=float(ra) if ra and ra.replace(".", "", 1).isdigit() else None, hard=True)
            return "unavailable", None
        if r.status_code >= 500:
            self.wm_breaker.failure()
            return "unavailable", None
        self.wm_breaker.success()
        try:
            pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
        except Exception:
            pages = {}
        for page in sorted(pages.values(), key=lambda p: p.get("index", 99)):
            ii = (page.get("imageinfo") or [{}])[0]
            meta = ii.get("extmetadata") or {}
            lic = (meta.get("LicenseShortName") or {}).get("value", "")
            if ii.get("mime") not in ("image/jpeg", "image/png") or not ii.get("thumburl"):
                continue
            if not re.match(r"(CC|Public domain|PD|GFDL)", lic, re.I):
                continue                                   # only freely licensed files
            artist = re.sub(r"<[^>]+>", "", (meta.get("Artist") or {}).get("value", "")).strip() or "Wikimedia Commons contributor"
            title = page.get("title") or ""
            desc_url = ii.get("descriptionurl") or ""
            thumb_url = ii.get("thumburl") or ""
            img_desc = str((meta.get("ImageDescription") or {}).get("value", ""))
            categories = str((meta.get("Categories") or {}).get("value", ""))
            obj_name = str((meta.get("ObjectName") or {}).get("value", ""))
            text_check = f"{title} {desc_url} {thumb_url} {artist} {img_desc} {categories} {obj_name}"
            if _BANNED_PHOTO_PATTERNS.search(text_check):
                continue
            item = {"source": "wikimedia", "thumb_url": ii["thumburl"], "link": ii.get("descriptionurl"), "credit": artist, "license": lic}
            if is_safe_photo(item):
                return "found", item
        return "none", None

    # ── public ───────────────────────────────────────────────────────────────────────────────
    async def lookup(self, pool, hex_code, registration=None, type_code=None, model=None, sensitive=False):
        """Best photo for an aircraft. Never raises; returns {'status': 'found'|'none', 'level': 'airframe'|'type'|None, ...}."""
        if not ENABLED:
            return {"status": "none", "level": None, "reason": "disabled"}
        hex_code = (hex_code or "").strip().upper()
        type_code = (type_code or "").strip().upper() or None
        reg = re.sub(r"[^A-Z0-9-]", "", (registration or "").upper()) or None
        try:
            airframe = None
            if _HEX6.match(hex_code) and PLANESPOTTERS_READY:
                if sensitive and not ALLOW_SENSITIVE:
                    self.stats["skipped_sensitive"] += 1
                else:
                    if CONTROL_DSN:
                        fetch = lambda: self._via_control({"what": "airframe", "key": hex_code, "hex": hex_code, "reg": reg})
                    elif OFFLINE_NO_DIRECT:
                        fetch = self._offline_unavailable
                    else:
                        fetch = lambda: self._planespotters(hex_code, reg)
                    airframe = await self._resolve(pool, "hex", hex_code, fetch, PHOTO_TTL_DAYS)
            if airframe and is_safe_photo(airframe):
                return {"status": "found", "level": "airframe", **airframe}
            tkey = type_code or (re.sub(r"[^A-Z0-9 ]", "", (model or "").upper()).strip() or None)
            if tkey and tkey.upper() not in _GENERIC_TYPE_BLOCKLIST:
                if CONTROL_DSN:
                    fetch = lambda: self._via_control({"what": "type", "key": tkey.upper(), "type_code": type_code, "model": model})
                elif OFFLINE_NO_DIRECT:
                    fetch = self._offline_unavailable
                else:
                    fetch = lambda: self._commons(type_code, model)
                t = await self._resolve(pool, "type", tkey, fetch, TYPE_TTL_DAYS)
                if t and is_safe_photo(t):
                    return {"status": "found", "level": "type", **t}
        except Exception:
            pass
        return {"status": "none", "level": None}

    async def _resolve(self, pool, key_type, key, fetch, ttl_days):
        async with pool.acquire() as conn:
            hit = await self._cached(conn, key_type, key)
        if hit:
            if hit["status"] == "found":
                if not is_safe_photo(hit):
                    async with pool.acquire() as conn:
                        await conn.execute("DELETE FROM flight_tracking_adsb.aircraft_photo_cache WHERE key_type = $1 AND key = $2", key_type, key)
                    return None
                self.stats["cache_hit"] += 1
                return self._public(hit)
            return None
        flight = (key_type, key)
        if flight in self.inflight:                      # merge identical in-flight requests
            return await self.inflight[flight]
        fut = asyncio.get_running_loop().create_future()
        self.inflight[flight] = fut
        result = None
        try:
            status, data = await fetch()
            if status == "found":
                result = data
                async with pool.acquire() as conn:
                    await self._store(conn, key_type, key, data, ttl_days)
            elif status == "none":
                async with pool.acquire() as conn:
                    await self._store(conn, key_type, key, None, NEGATIVE_TTL_DAYS)
            # 'unavailable' (budget / breaker / error): answer "none" now, cache nothing, retry later
        finally:
            self.inflight.pop(flight, None)
            fut.set_result(result)
        return result

    @staticmethod
    def _public(row):
        return {k: row.get(k) for k in ("source", "thumb_url", "link", "credit", "license")}


service = PhotoService()
