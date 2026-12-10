"""PROTOTYPE (not imported by the ingestor): everything Flightradar24 tells us about an aircraft, taken from FR24 itself.

Why: the live ingestor only reads the 19-field map feed (hex, type, registration, callsign, airline code) and then GUESSES the
category from its own rules. FR24 also states, for every aircraft, the OPERATOR ("Bangladesh - Navy"), the model name, the
registration country and, for a flight in progress, the whole track so far. Those are facts, not guesses.

Three FR24 sources, cheapest first:
  1. feed.js          one call per area, 19 positional fields per aircraft          (what the ingestor uses today)
  2. flight card      data-live.flightradar24.com/clickhandler/?flight=<fr24 id>    operator, model, status, trail (>= 4.5 s apart)
  3. registration     api.flightradar24.com/common/v1/flight/list.json?fetchBy=reg  operator, model, country name+codes, hex, last 7 days of flights
Squawk: FR24 sends none in the map feed or the card (0 of 903 aircraft in a South Asia sweep). It must come from an ADS-B or OpenSky
source; an aircraft only FR24 sees has no squawk anywhere, and that is reported as "not available", never invented.
"""
import json
import re
import threading
import time

import requests

HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Origin": "https://www.flightradar24.com",
    "Referer": "https://www.flightradar24.com/",
}
FEED = ("https://data-cloud.flightradar24.com/zones/fcgi/feed.js?bounds={b}&faa=1&satellite=1&mlat=1&flarm=1&adsb=1"
        "&gnd=1&air=1&vehicles=1&estimated=1&maxage=14400&gliders=1&stats=1")
CARD = "https://data-live.flightradar24.com/clickhandler/"
REG_LIST = "https://api.flightradar24.com/common/v1/flight/list.json"
CARD_SPACING_S = 4.5          # FR24 answers 429 below ~4 s between flight-card calls

# feed.js row, positional
FEED_FIELDS = ["icao24", "lat", "lon", "track", "alt_ft", "gs_kt", "squawk", "receiver", "type", "registration", "ts", "origin",
               "destination", "flight_no", "on_ground", "vrate_fpm", "callsign", "_unused", "airline_icao"]

# FR24 names military operators "<Country> - <Service>". Matching the operator is a statement by FR24, not our guess.
MILITARY_OPERATOR = re.compile(
    r"\b(air force|navy|naval|army|marine corps|marines|coast guard|border guard|air defen[cs]e|armed forces|ministry of defen[cs]e|"
    r"national guard|gendarmerie|air corps|air arm|defen[cs]e force|aviation corps|air wing)\b", re.I)
GOVERNMENT_OPERATOR = re.compile(r"\b(government|ministry|police|customs|state flight|presidential|royal flight)\b", re.I)


def operator_category(operator, airline_icao=""):
    """('Military'|'Government'|None, why). `operator` is the airline/operator name FR24 prints on the flight card."""
    name = (operator or "").strip()
    if not name:
        return None, "FR24 gives no operator"
    if MILITARY_OPERATOR.search(name):
        return "Military", f'FR24 operator "{name}"'
    if GOVERNMENT_OPERATOR.search(name) and not airline_icao:
        return "Government", f'FR24 operator "{name}"'
    return None, f'FR24 operator "{name}" is not military'


class Throttle:
    def __init__(self, spacing):
        self.spacing, self._t, self._lock = spacing, 0.0, threading.Lock()

    def wait(self):
        with self._lock:
            d = self.spacing - (time.monotonic() - self._t)
            if d > 0:
                time.sleep(d)
            self._t = time.monotonic()


_card_throttle = Throttle(CARD_SPACING_S)
_session = requests.Session()
_session.headers.update(HEADERS)


def feed_rows(bounds):
    """{fr24_id: dict with named fields} for one 'north,south,west,east' box. Truncated boxes must be split by the caller."""
    d = _session.get(FEED.format(b=bounds), timeout=20).json()
    out = {}
    for k, v in d.items():
        if isinstance(v, list) and len(v) >= 19:
            row = dict(zip(FEED_FIELDS, v))
            row["icao24"] = (row["icao24"] or "").upper()
            row["fr24_id"] = k
            out[k] = row
    return out, d.get("full_count")


def flight_card(fr24_id):
    """The flight card of one flight (live or past): operator, model, status, times, airports and the trail so far."""
    _card_throttle.wait()
    r = _session.get(CARD, params={"version": "1.5", "flight": fr24_id}, timeout=20)
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}"}
    d = r.json()
    ac, al = d.get("aircraft") or {}, d.get("airline") or {}
    ap = d.get("airport") or {}
    return {
        "operator": al.get("name"),
        "owner": (d.get("owner") or {}).get("name") if isinstance(d.get("owner"), dict) else None,
        "model_code": (ac.get("model") or {}).get("code"),
        "model_name": (ac.get("model") or {}).get("text"),
        "registration": ac.get("registration"),
        "icao24": (ac.get("hex") or "").upper() or None,
        "country_id": ac.get("countryId"),
        "msn": ac.get("msn"),
        "status": (d.get("status") or {}).get("text"),
        "live": (d.get("status") or {}).get("live"),
        "origin": ((ap.get("origin") or {}).get("code") or {}).get("iata") if ap.get("origin") else None,
        "destination": ((ap.get("destination") or {}).get("code") or {}).get("iata") if ap.get("destination") else None,
        "trail_points": len(d.get("trail") or []),
        "trail_first": (d.get("trail") or [None])[-1],
    }


def registration_lookup(reg):
    """By registration (works when the aircraft is not flying): model, country name + codes, hex, operator, flights of the last 7 days."""
    r = _session.get(REG_LIST, params={"query": reg, "fetchBy": "reg", "page": 1, "limit": 25}, timeout=20)
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}"}
    data = (r.json().get("result", {}).get("response", {}) or {}).get("data") or []
    if not data:
        return {"error": "no flights listed"}
    ac, al = data[0].get("aircraft") or {}, data[0].get("airline") or {}
    flights = []
    for it in data:
        t = (it.get("time") or {}).get("real") or {}
        flights.append({"fr24_id": (it.get("identification") or {}).get("id"), "departure_utc": t.get("departure"),
                        "arrival_utc": t.get("arrival"), "status": (it.get("status") or {}).get("text")})
    return {
        "operator": al.get("name"),
        "model_code": (ac.get("model") or {}).get("code"),
        "model_name": (ac.get("model") or {}).get("text"),
        "registration": ac.get("registration"),
        "icao24": (ac.get("hex") or "").upper() or None,
        "country": (ac.get("country") or {}).get("name"),
        "country_alpha2": (ac.get("country") or {}).get("alpha2"),
        "flights": flights,
    }


def describe(feed_row=None, reg=None):
    """One merged record with the source of every field. Use the feed row when the aircraft is flying, else the registration."""
    out = {"sources": {}}
    card = reg_info = None
    if feed_row:
        for k in ("icao24", "registration", "type", "callsign", "airline_icao", "origin", "destination", "alt_ft", "gs_kt", "lat", "lon"):
            out[k] = feed_row.get(k) or None
            out["sources"][k] = "FR24 feed"
        out["squawk"] = feed_row.get("squawk") or None
        out["sources"]["squawk"] = "FR24 feed" if out["squawk"] else "not available from FR24"
        card = flight_card(feed_row["fr24_id"])
    reg = reg or (feed_row or {}).get("registration")
    if reg:
        reg_info = registration_lookup(reg)
    for label, src in (("FR24 flight card", card), ("FR24 registration lookup", reg_info)):
        if not src or src.get("error"):
            continue
        for k in ("operator", "owner", "model_name", "model_code", "country", "country_alpha2", "msn", "status", "icao24", "registration"):
            if src.get(k) and not out.get(k):
                out[k] = src[k]
                out["sources"][k] = label
    cat, why = operator_category(out.get("operator"), out.get("airline_icao") or "")
    out["category"], out["category_basis"] = cat, why
    out["card"] = card
    out["registration_flights"] = (reg_info or {}).get("flights")
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(describe(reg=sys.argv[1]), indent=2, default=str))
