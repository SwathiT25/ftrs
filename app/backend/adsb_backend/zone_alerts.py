"""User-specific zone alerts: which aircraft, which events, in which zones (ADIZ / EEZ / ASR).

Pure logic, no database: the ingestor loads rules, calls `step` per rule and record, persists the returned state and
turns events into alerts. A rule belongs to one user; its alerts are private to that user (and visible to admins).

Events
  enter    aircraft is inside one of the rule's zones (new arrival, or first seen inside)
  exit     aircraft that was inside has left all of them
  dwell    still inside after `dwell_minutes` (once per stay)
  landing  on the ground inside a zone after being airborne          (the "near" case: inside the zone)
  takeoff  airborne inside a zone after being on the ground
  approach (user-drawn areas only) outside the area but within 25 km of its edge and closing in; once per approach
Aircraft filters: category (military / uav / helicopter / any identified / any), registration country (any / foreign /
a list; trusted country only), altitude band, minimum speed. Military, UAV and country decisions use only trusted
identity (data source, stage-1 registry, operator); "any" is an explicit user choice.
"""
from datetime import datetime, timedelta, timezone

try:
    from .nationality import trusted_country, trusted_military, _norm_country
    from .mil_rules import is_grounded
    from . import geofence_schedule as gsched
except ImportError:
    from nationality import trusted_country, trusted_military, _norm_country
    from mil_rules import is_grounded
    import geofence_schedule as gsched

EVENTS = ("enter", "exit", "dwell", "landing", "takeoff", "approach")
CATEGORIES = ("military", "uav", "helicopter", "any_identified", "any")
CONFIRM_POLLS = 2          # an enter/exit must hold for two consecutive polls (border flutter)

_HELI_TYPES = {
    "R44", "R22", "R66", "EC35", "EC45", "EC55", "H135", "H145", "H160", "H125", "H225", "AS50", "AS55", "AS32", "AS65", "B06", "B407", "B412", "B429",
    "B212", "B206", "B505", "UH1", "UH60", "H60", "S70", "S76", "S92", "CH47", "H47", "CH53", "H53", "AH64", "H64", "AH1", "A109", "A119", "A139",
    "A169", "A189", "AW139", "AW169", "AW189", "AW101", "EH10", "MD50", "MD52", "MD60", "MI8", "MI17", "MI24", "MI26", "MI28", "KA52", "NH90", "SH60", "MH60",
}


def _aware(ts):
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    if isinstance(ts, str) and ts:
        try:
            d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def is_helicopter(rec):
    sub = str(rec.get("aircraft_subcategory") or "").lower()
    typ = str(rec.get("aircraft_type") or "").lower()
    tc = str(rec.get("icao_type_code") or "").upper()
    return "helicopter" in sub or "helicopter" in typ or "rotor" in sub or tc in _HELI_TYPES


def aircraft_classes(rec):
    """Which rule categories this record belongs to (trusted identity only for military / uav)."""
    cls = {"any"}
    if trusted_military(rec):
        cls |= {"military", "any_identified"}
    if str(rec.get("aircraft_category") or "") == "UAV" and rec.get("category_source") in ("feed", "registry", "user_verified"):
        cls |= {"uav", "any_identified"}
    if is_helicopter(rec):
        cls.add("helicopter")
    if trusted_country(rec):
        cls.add("any_identified")
    return cls


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def applies(rule, rec, zone_country_iso=None):
    """Does this aircraft pass the rule's aircraft filters?"""
    if not (set(rule.get("categories") or ["military"]) & aircraft_classes(rec)):
        return False
    mode = rule.get("country_mode") or "any"
    if mode in ("foreign", "list"):
        c = trusted_country(rec)
        if not c:
            return False                                      # an unknown/predicted country never satisfies a country filter
        if mode == "list":
            if _norm_country(c) not in {_norm_country(x) for x in (rule.get("countries") or [])}:
                return False
        elif zone_country_iso and _norm_country(c) == _norm_country(zone_country_iso):
            return False                                      # 'foreign' = not the zone owner's own aircraft
    alt = _num(rec.get("alt_geom") if rec.get("alt_geom") is not None else rec.get("alt_baro"))
    if rule.get("min_alt_ft") is not None and (alt is None or alt < rule["min_alt_ft"]):
        return False
    if rule.get("max_alt_ft") is not None and (alt is None or alt > rule["max_alt_ft"]):
        return False
    spd = _num(rec.get("ground_speed", rec.get("gs")))
    if rule.get("min_speed_kts") is not None and (spd is None or spd < rule["min_speed_kts"]):
        return False
    return True


def rule_active(rule, now=None):
    """Is the rule effective now? A rule without a schedule (the default) always is; see geofence_schedule.py."""
    return not rule.get("schedule") or gsched.is_active(rule["schedule"], now)


def split_by_schedule(rules, now=None):
    """-> (rules to evaluate now, ids of scheduled rules that are off). The off ones forget who was inside, so that anyone already inside
    when the geofence switches on is reported as having entered."""
    on, off = [], []
    for r in rules:
        (on if rule_active(r, now) else off).append(r)
    return on, [r["id"] for r in off]


def step(rule, rec, state, inside_ids, now=None, near_ids=None):
    """Advance one aircraft for one rule. Returns (events, new_state). `inside_ids` = rule zones containing the position.

    events: [{"event", "zone_id"}]. State is JSON-serialisable: {inside, since, zone, pending, pending_n, grounded,
    dwell_done, last}.
    """
    now = _aware(now)
    st = dict(state or {})
    st.setdefault("last", {})
    events = []
    cooldown = timedelta(minutes=float(rule.get("cooldown_minutes") or 60))
    wanted = set(rule.get("events") or [])

    def fire(name, zone):
        if name not in wanted:
            return
        prior = st["last"].get(name)
        if prior and now - _aware(prior) < cooldown:
            return
        st["last"][name] = now.isoformat()
        events.append({"event": name, "zone_id": zone})

    is_in = bool(inside_ids)
    zone = inside_ids[0] if is_in else st.get("zone")
    first_sighting = not state
    was_in = bool(st.get("inside"))

    # enter / exit with confirmation (first sighting inside counts at once)
    if is_in != was_in or first_sighting:
        if first_sighting:
            st["inside"], st["pending"], st["pending_n"] = is_in, None, 0
            if is_in:
                st["since"], st["zone"], st["dwell_done"] = now.isoformat(), zone, False
                fire("enter", zone)
        else:
            n = (st.get("pending_n") or 0) + 1 if st.get("pending") == is_in else 1
            st["pending"], st["pending_n"] = is_in, n
            if n >= CONFIRM_POLLS:
                st["inside"], st["pending"], st["pending_n"] = is_in, None, 0
                if is_in:
                    st["since"], st["zone"], st["dwell_done"] = now.isoformat(), zone, False
                    fire("enter", zone)
                else:
                    fire("exit", st.get("zone"))
                    st["zone"], st["since"] = None, None
    else:
        st["pending"], st["pending_n"] = None, 0
        if is_in:
            st["zone"] = zone

    # dwell
    if st.get("inside") and is_in and not st.get("dwell_done") and st.get("since"):
        if now - _aware(st["since"]) >= timedelta(minutes=float(rule.get("dwell_minutes") or 10)):
            st["dwell_done"] = True
            fire("dwell", zone)

    # landing / take-off inside a zone
    grounded = is_grounded(rec)
    prev_grounded = st.get("grounded")
    if is_in and prev_grounded is not None:
        if grounded and not prev_grounded:
            fire("landing", zone)
        elif prev_grounded and not grounded:
            fire("takeoff", zone)
    st["grounded"] = grounded

    # approach: outside, close to the edge and closing in (the caller computes near_ids; only user-drawn areas have it)
    near = [z for z in (near_ids or []) if not is_in]
    if near and not st.get("near"):
        st["near"] = True
        fire("approach", near[0])
    elif not near and st.get("near") and not (near_ids or is_in):
        st["near"] = False
    st["seen"] = now.isoformat()
    return events, st


class HourlyCap:
    """At most `limit` alerts per rule per hour (a runaway rule must not flood its owner)."""

    def __init__(self):
        self.counts = {}

    def allow(self, rule_id, limit, now):
        hour = int(_aware(now).timestamp() // 3600)
        key = (rule_id, hour)
        for k in [k for k in self.counts if k[1] < hour - 1]:
            self.counts.pop(k, None)
        if self.counts.get(key, 0) >= int(limit or 20):
            return False
        self.counts[key] = self.counts.get(key, 0) + 1
        return True


VERBS = {"enter": "entered", "exit": "left", "dwell": "has stayed inside", "landing": "landed in", "takeoff": "took off in", "approach": "is approaching"}


def describe(rule, event, zone_name, rec, dwell_minutes=None):
    cs = rec.get("callsign") or rec.get("registration") or (rec.get("hex") or "").upper()
    country = rec.get("reg_country") or "unknown country"
    verb = VERBS.get(event, event)
    tail = f" for {int(dwell_minutes)} min" if event == "dwell" and dwell_minutes else ""
    eff = f" Effective: {gsched.describe(rule['schedule'])}." if rule.get("schedule") else ""
    return f"[ZONE ALERT] {rule.get('name')}: {cs} ({country}) {verb} {zone_name}{tail}.{eff}"
