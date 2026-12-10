"""Plain-language explanations for alert e-mails: what a rule watches for, how it is set right now, and why this alert fired.

Everything that can change (rule description, thresholds, conditions) is read from the rule configuration, so the e-mail always matches
what an admin set in Rule Builder. Only the short "what this means" sentences below are fixed text.
"""
import re

RULE_MEANING = {
    "MIL-001": "A military aircraft registered in another country has entered, or landed in, the airspace of a country on the monitored list. "
               "It is only raised when the aircraft is confirmed military and its country is confirmed.",
    "MIL-002": "A military aircraft that belongs to a monitored country has entered, or landed in, a country that is not on the monitored list "
               "(India included).",
    "MIL-003": "A military aircraft of a monitored country has moved a significant distance inside its own territory, which can indicate a "
               "relocation or a deployment.",
    "RULE-001": "The aircraft is broadcasting an emergency squawk code: 7700 (general emergency), 7600 (radio failure) or 7500 (unlawful interference).",
    "RULE-005": "A foreign non-commercial aircraft is inside a restricted airspace zone.",
    "RULE-006": "The aircraft's livery (the operator painted on it) does not match the operator it is currently flying for, which can indicate spoofing.",
    "RULE-007": "The barometric and GPS altitudes disagree by more than the allowed amount, which can point to a faulty altimeter or deliberate spoofing.",
    "RULE-009": "A low, slow aircraft has been flying in circles for a long time, a pattern typical of surveillance or loitering.",
    "RULE-010": "The flight left the route corridor this aircraft normally flies (its pattern of life).",
    "RULE-011": "The aircraft is flying on a day or at an hour it normally does not.",
    "RULE-012": "The aircraft is cruising at a speed or level outside its usual envelope.",
    "RULE-013": "The GPS altitude feed dropped out while the barometric altitude is still reported, which can indicate GPS jamming or loss.",
    "RULE-014": "The aircraft's ADS-B signal stopped for longer than the allowed gap.",
    "RULE-015": "The aircraft's ICAO hex code has no matching record in the aircraft registry, so it cannot be identified.",
    "RULE-016": "A foreign military aircraft stopped transmitting near the border while flying high, a possible switch-off of its transponder.",
    "RULE-017": "A foreign aircraft has entered restricted airspace repeatedly along its track.",
    "RULE-018": "A strategic military aircraft (bomber, transport or tanker) is in transit.",
    "RULE-019": "An aircraft is flying along the border in a pattern consistent with reconnaissance.",
    "RULE-020": "An aircraft is routing from Pakistan towards strategic proxy hubs.",
    "RULE-021": "The aircraft's altitude changed by more than the allowed amount within a few minutes.",
    "GEO-001": "An aircraft is inside, or landing or taking off within, a circular geofence set on the map.",
    "AIR-001": "An aircraft is landing, taking off, or operating close to a priority airbase.",
    "WATCHLIST-LIVE": "An aircraft on a watchlist is now transmitting ADS-B, so it is on the air.",
    "VIP": "A VIP-fleet aircraft has been detected.",
}

_PARAM_LABELS = {
    "matched": "Matched target", "airspace": "Airspace", "from_airspace": "Came from airspace", "reg_country": "Registration country",
    "squawk": "Squawk code", "squawk_code": "Squawk code", "zone_name": "Zone", "event": "Event", "displacement_km": "Distance moved (km)",
    "incursions_count": "Incursions counted", "landed_at": "Landed at (UTC)", "zone": "Zone",
}
_EVENT_WORDS = {"enter": "entered the zone", "exit": "left the zone", "dwell": "stayed inside the zone", "landing": "landed inside the zone",
                "takeoff": "took off inside the zone"}
_BASIS = {"feed": "the data source", "registry": "the aircraft registry", "user_verified": "an operator verification",
          "inferred": "inference", "predicted": "a prediction"}
_UNITS = (("_ft", "ft"), ("_kts", "kts"), ("_km", "km"), ("_mins", "min"), ("_minutes", "min"), ("_hrs", "h"), ("_deg", "°"), ("_nm", "nm"))


def _label(key):
    k = str(key)
    unit = ""
    for suf, u in _UNITS:
        if k.endswith(suf):
            k, unit = k[: -len(suf)], u
            break
    words = re.sub(r"[_]+", " ", k).strip()
    return (words[:1].upper() + words[1:]), unit


def format_settings(thresholds):
    """['Max altitude: 8,000 ft', ...] from a rule's thresholds object."""
    out = []
    if not isinstance(thresholds, dict):
        return out
    for key, val in thresholds.items():
        if key in ("conditions", "logic_operator") or val in (None, "", []):
            continue
        label, unit = _label(key)
        if isinstance(val, (list, tuple)):
            text = ", ".join(str(v) for v in val)
        elif isinstance(val, float) and val.is_integer():
            text = f"{int(val):,}"
        elif isinstance(val, int) and not isinstance(val, bool):
            text = f"{val:,}"
        else:
            text = str(val)
        out.append(f"{label}: {text}{(' ' + unit) if unit else ''}")
    return out


_OPS = {"equals": "is", "eq": "is", "==": "is", "not_equals": "is not", "neq": "is not", "!=": "is not", "starts_with": "starts with",
        "ends_with": "ends with", "contains": "contains", "not_contains": "does not contain", "in_list": "is one of", "in": "is one of",
        "not_in_list": "is not one of", "not_in": "is not one of", ">": "is above", "<": "is below", ">=": "is at least", "<=": "is at most",
        "within_radius_km": "is within", "outside_radius_km": "is outside"}


def describe_conditions(conditions, logic="AND"):
    """'callsign starts with PAF AND altitude is below 8000' for a custom rule."""
    parts = []
    for c in conditions or []:
        if not isinstance(c, dict):
            continue
        op = str(c.get("operator") or "").lower()
        field = str(c.get("field") or "").replace("_", " ")
        if op in ("within_radius_km", "outside_radius_km"):
            parts.append(f"position {_OPS[op]} {c.get('value')} km of ({c.get('target_lat')}, {c.get('target_lon')})")
        else:
            val = c.get("value")
            val = ", ".join(map(str, val)) if isinstance(val, list) else val
            parts.append(f"{field} {_OPS.get(op, op)} {val}")
    return f" {str(logic or 'AND').upper()} ".join(parts)


def trigger_facts(params, row_hex=None):
    """[(label, value)] from the alert's rule_parameters, in friendly words."""
    p = params if isinstance(params, dict) else {}
    facts = []
    for key in ("matched", "airspace", "from_airspace", "zone_name", "event", "squawk", "squawk_code", "displacement_km", "incursions_count", "landed_at"):
        v = p.get(key)
        if v in (None, "", False):
            continue
        if key == "event":
            v = _EVENT_WORDS.get(str(v), str(v))
        if key == "landed_at":
            v = str(v)[:16].replace("T", " ")
        facts.append((_PARAM_LABELS[key], str(v)))
    if p.get("landed") is True and not any(k == "Landed at (UTC)" for k, _ in facts):
        facts.append(("Landed", "yes"))
    cs, cat = p.get("country_source"), p.get("category_source")
    if cs or cat:
        bits = []
        if cat:
            bits.append(f"military status from {_BASIS.get(cat, cat)}")
        if cs:
            bits.append(f"country from {_BASIS.get(cs, cs)}")
        facts.append(("How it was identified", "; ".join(bits)))
    return facts


def explain(code, name, rule_description, thresholds, conditions, logic, params, anomaly_type):
    """Everything the e-mail needs to explain the rule and this firing."""
    code = str(code or "").upper()
    meaning = RULE_MEANING.get(code)
    if code.startswith("ZONE-"):
        meaning = "An aircraft did what your zone alert asks for (enter, leave, stay in, land in or take off from a zone you chose)."
    elif code.startswith("CUSTOM-") and not meaning:
        meaning = "An aircraft matched all the conditions of a custom rule." if str(logic or "AND").upper() == "AND" else \
                  "An aircraft matched at least one of the conditions of a custom rule."
    if not meaning:
        meaning = f"The system raised a {str(anomaly_type or 'flight').replace('_', ' ')} alert."
    settings = format_settings(thresholds)
    cond = describe_conditions(conditions, logic) if conditions else ""
    return {"rule_description": (rule_description or "").strip(), "settings": settings, "conditions": cond, "meaning": meaning,
            "facts": trigger_facts(params)}
