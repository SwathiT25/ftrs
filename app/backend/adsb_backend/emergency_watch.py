"""Hijack (squawk 7500) watch on the RAW feed, for civilian aircraft anywhere.

Only aircraft squawking 7500 are looked at: nothing else is stored. An aircraft that shows 7500 opens an *episode* (in memory,
by hex). It is confirmed by two sightings (two polls, or two sources) before the critical alert goes to everyone; from then
on every position is kept until it lands or has been silent for SILENCE_MINUTES. FR24 gives the squawk only for emergency codes,
so its 7500 is a real signal; 7700/7600 on FR24 are kept as supporting context (never alerted on their own).

This file is pure logic plus SQL text; the ingestor does the I/O (ingest_shakti._run_emergency_watch).
"""
import json

S = "flight_tracking_adsb"
CODE = "EMG-7500"
ANOMALY_TYPE = "hijack_squawk_7500"
ABNORMAL_TYPE = "hijack_episode_abnormality"
SILENCE_MINUTES = 60
CONFIRM_SIGHTINGS = 2
LAND_ALT_FT = 500
LAND_SPEED_KT = 60
ALT_JUMP_FT = 3000            # between two consecutive sightings
SPEED_JUMP_KT = 100
CONTEXT_CODES = ("7700", "7600")

STATEMENTS = [
    f"""CREATE TABLE IF NOT EXISTS {S}.emergency_episodes (
         id          SERIAL PRIMARY KEY,
         hex         TEXT NOT NULL,
         callsign    TEXT, registration TEXT, aircraft_type TEXT, fr24_id TEXT,
         event_day   DATE NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC')::date,
         started_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         last_seen   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         ended_at    TIMESTAMPTZ,
         end_reason  TEXT,                       -- landed | silent | NULL while active
         confirmed   BOOLEAN NOT NULL DEFAULT FALSE,
         sources     TEXT[] NOT NULL DEFAULT '{{}}',
         abnormal    BOOLEAN NOT NULL DEFAULT FALSE,
         meta        JSONB                       -- FR24 clickhandler metadata (aircraft, airline, route, times, status)
       )""",
    f"CREATE INDEX IF NOT EXISTS idx_emg_ep_active ON {S}.emergency_episodes (ended_at, hex)",
    f"CREATE INDEX IF NOT EXISTS idx_emg_ep_day ON {S}.emergency_episodes (event_day)",
    f"""CREATE TABLE IF NOT EXISTS {S}.emergency_observations (
         episode_id INTEGER NOT NULL REFERENCES {S}.emergency_episodes(id) ON DELETE CASCADE,
         ts         TIMESTAMPTZ NOT NULL,
         lat DOUBLE PRECISION, lon DOUBLE PRECISION, altitude_ft DOUBLE PRECISION, speed_kt DOUBLE PRECISION,
         heading DOUBLE PRECISION, vertical_rate DOUBLE PRECISION, squawk TEXT, source TEXT, flag TEXT,
         PRIMARY KEY (episode_id, ts, source)
       )""",
]


def apply_sync(cur):
    for sql in STATEMENTS:
        cur.execute(sql)


async def apply_async(conn):
    for sql in STATEMENTS:
        await conn.execute(sql)


def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def squawk_of(ac):
    s = str(ac.get("squawk") or "").strip()
    return s if s.isdigit() else ""


def is_military(ac):
    blob = " ".join(str(ac.get(k) or "") for k in ("category", "aircraft_category", "aircraft_subcategory")).lower()
    return "military" in blob or "government" in blob


def is_hijack_signal(ac):
    """A civilian aircraft showing 7500."""
    return squawk_of(ac) == "7500" and not is_military(ac)


def on_ground(ac):
    if ac.get("on_ground") in (True, 1, "1", "true"):
        return True
    alt, spd = _num(ac.get("alt_baro") if ac.get("alt_baro") not in ("ground",) else 0), _num(ac.get("ground_speed"))
    if str(ac.get("alt_baro")).lower() == "ground":
        return True
    return alt is not None and spd is not None and alt <= LAND_ALT_FT and spd <= LAND_SPEED_KT


def observation(ac, src, ts):
    alt = ac.get("alt_geom") if _num(ac.get("alt_geom")) is not None else ac.get("alt_baro")
    return {"ts": ts, "lat": _num(ac.get("lat")), "lon": _num(ac.get("lon")), "altitude_ft": _num(alt), "speed_kt": _num(ac.get("ground_speed")),
            "heading": _num(ac.get("heading")), "vertical_rate": _num(ac.get("vertical_rate")), "squawk": squawk_of(ac), "source": src, "flag": None}


def abnormality(prev, cur):
    """Sudden altitude / speed change between two consecutive sightings of an episode aircraft -> text, or None."""
    if not prev:
        return None
    out = []
    if prev["altitude_ft"] is not None and cur["altitude_ft"] is not None and abs(cur["altitude_ft"] - prev["altitude_ft"]) >= ALT_JUMP_FT:
        out.append(f"altitude {prev['altitude_ft']:.0f} -> {cur['altitude_ft']:.0f} ft")
    if prev["speed_kt"] is not None and cur["speed_kt"] is not None and abs(cur["speed_kt"] - prev["speed_kt"]) >= SPEED_JUMP_KT:
        out.append(f"speed {prev['speed_kt']:.0f} -> {cur['speed_kt']:.0f} kt")
    return "; ".join(out) or None


class Tracker:
    """Episodes by hex. observe() takes one raw record, sweep() ends silent ones; both return events for the caller to persist.

    Event: {"type": new|confirmed|obs|abnormal|ended, "ep": episode dict, "obs": observation, "text": str}
    """

    def __init__(self, silence_minutes=SILENCE_MINUTES, confirm=CONFIRM_SIGHTINGS):
        self.eps = {}
        self.silence = silence_minutes * 60.0
        self.confirm = confirm

    def load(self, ep):
        self.eps[ep["hex"]] = ep

    def observe(self, ac, src, now, wall=None):
        hx = str(ac.get("hex") or "").lower()
        if not hx:
            return []
        ep = self.eps.get(hx)
        sq = squawk_of(ac)
        if ep is None:
            if not is_hijack_signal(ac):
                return []
            ep = {"hex": hx, "id": None, "callsign": ac.get("callsign"), "registration": ac.get("registration"),
                  "aircraft_type": ac.get("aircraft_type"), "fr24_id": ac.get("fr24_id"), "started": now, "last": now,
                  "sightings": 0, "sources": [], "confirmed": False, "abnormal": False, "last_obs": None, "grounded": 0,
                  "context": set(), "enriched_at": 0.0, "seen_airborne": False}
            self.eps[hx] = ep
            ev = [{"type": "new", "ep": ep}]
        else:
            ev = []
        ep["last"] = now
        if src not in ep["sources"]:
            ep["sources"].append(src)
        if ep.get("fr24_id") is None and ac.get("fr24_id"):
            ep["fr24_id"] = ac.get("fr24_id")
        for k in ("callsign", "registration", "aircraft_type"):
            if not ep.get(k) and ac.get(k):
                ep[k] = ac.get(k)
        ob = observation(ac, src, wall if wall is not None else now)
        if sq in CONTEXT_CODES and src == "FR24":
            ep["context"].add(sq)
        if sq == "7500":
            ep["sightings"] += 1
        ep["sq"] = sq or ep.get("sq")
        text = abnormality(ep["last_obs"], ob) if sq else None
        if text and ep["confirmed"]:
            ob["flag"] = text
            if not ep["abnormal"]:
                ep["abnormal"] = True
                ev.append({"type": "abnormal", "ep": ep, "obs": ob, "text": text})
        if not ep["confirmed"] and (ep["sightings"] >= self.confirm or (len(ep["sources"]) >= 2 and ep["sightings"] >= 1)):
            ep["confirmed"] = True
            ev.append({"type": "confirmed", "ep": ep, "obs": ob})
        ev.append({"type": "obs", "ep": ep, "obs": ob})
        ep["last_obs"] = ob
        if on_ground(ac):
            ep["grounded"] += 1 if ep["seen_airborne"] else 0
        else:
            ep["seen_airborne"] = True
            ep["grounded"] = 0
        if ep["grounded"] >= 2:
            ev.append({"type": "ended", "ep": ep, "reason": "landed"})
            self.eps.pop(hx, None)
        return ev

    def sweep(self, now):
        ev = []
        for hx, ep in list(self.eps.items()):
            if now - ep["last"] >= self.silence:
                ev.append({"type": "ended", "ep": ep, "reason": "silent"})
                self.eps.pop(hx, None)
        return ev


def trail_to_observations(trail, base_ts_to_dt):
    """FR24 clickhandler trail [{lat,lng,alt,spd,ts,hd}] -> observation dicts (ts converted by the caller)."""
    out = []
    for p in trail or []:
        try:
            out.append({"ts": base_ts_to_dt(p["ts"]), "lat": _num(p.get("lat")), "lon": _num(p.get("lng")), "altitude_ft": _num(p.get("alt")),
                        "speed_kt": _num(p.get("spd")), "heading": _num(p.get("hd")), "vertical_rate": None, "squawk": None,
                        "source": "FR24-trail", "flag": None})
        except Exception:
            continue
    return out


def slim_meta(d):
    """The useful part of an FR24 clickhandler answer (everything small; the trail goes to observations)."""
    if not isinstance(d, dict):
        return {}
    keep = {k: d.get(k) for k in ("identification", "status", "level", "aircraft", "airline", "airport", "time", "availability", "firstTimestamp")}
    ac = keep.get("aircraft") or {}
    if isinstance(ac, dict):
        ac.pop("images", None)
    return json.loads(json.dumps(keep, default=str))
