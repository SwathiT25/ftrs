"""Deterministic, versioned classifier for Class A certified ADS-B chat tools.

Rule-based only (no LLM). Anything not confidently matched returns ``None`` so
the caller falls back to the legacy LLM path. Message text is untrusted: it is
only ever matched against fixed patterns and never reaches SQL except as a
validated, normalised identifier passed as a bind parameter.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

CLASSIFIER_VERSION = "adsb-chat-classifier-v2"
IST = ZoneInfo("Asia/Kolkata")
MAX_MESSAGE_CHARS = 300
MAX_HISTORY_DAYS = 14
MAX_ANOMALY_HOURS = 14 * 24
MAX_ACTIVITY_HOURS = 7 * 24  # classifier accepts up to 7 days; the tool bounds what it actually scans
DEFAULT_ACTIVITY_HOURS = 6

HEX_RE = re.compile(r"^[0-9a-f]{6}$", re.I)
_HEX_TOKEN = re.compile(r"(?<![A-Za-z0-9-])(?:(?:hex|icao24?)\s*[:=]?\s*)?([0-9A-Fa-f]{6})(?![A-Za-z0-9-])", re.I)
_HEX_PREFIXED = re.compile(r"\b(?:hex|icao24?)\s*[:=]?\s*([0-9a-f]{6})\b", re.I)
_REG_TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,2}-[A-Za-z0-9]{3,5}|N\d{1,5}[A-Z]{0,2})(?![A-Za-z0-9-])")
_CALL_TOKEN = re.compile(r"(?<![A-Za-z0-9-])([A-Za-z]{3}\d{1,4}[A-Za-z]{0,2})(?![A-Za-z0-9-])")
_CALL_PREFIXED = re.compile(r"\bcall\s*sign\s*[:=]?\s*([A-Za-z]{3}\d{1,4}[A-Za-z]{0,2})\b", re.I)
_DEICTIC = re.compile(r"\b(this|selected|it|its|current)\b", re.I)

_INJECTION = re.compile(
    r"ignore (all |any |the )?(previous|prior|above)|system prompt|developer message|"
    r"\b(select|insert|update|delete|drop|alter|truncate|union)\b.{0,40}\b(from|table|into|set)\b|"
    r"--|;|/\*|\bpg_|\bpassword|\bsecret|\btoken\b|jailbreak|pretend|you are now|act as",
    re.I,
)
_ANALYTICAL = re.compile(
    r"\b(why|how come|compare|comparison|versus|vs|than|explain|assess|assessment|analy[sz]e|analysis|"
    r"threat|risk|should|recommend|suspicious|intent|likely|probab|could|might|would|trend|"
    r"correlat|rank|top|most|least|average|avg|busiest|biggest|summar[iy]ze|interpret|mean)\b",
    re.I,
)
_COMMERCIAL = re.compile(r"\b(commercial|civil|civilian|airline|airlines|cargo|passenger)\b", re.I)
_REGION_WORDS = re.compile(
    r"\b(india|indian|pakistan|china|chinese|nepal|bangladesh|myanmar|sri lanka|bhutan|afghanistan|"
    r"delhi|mumbai|chennai|kolkata|bengaluru|bangalore|hyderabad|kashmir|ladakh|arunachal|"
    r"border|borders|airspace|region|zone|sector|fir|km|nm|miles|radius|nearby|near|around|within|"
    r"inside|across|along|country|countries|state|airport|airports|airbase|route|routes)\b",
    re.I,
)
_PREP_REGION = re.compile(
    r"\b(?:in|over|at|from|to|into|near|around|across)\s+(?!the\b|last\b|past\b|my\b|total\b|this\b|"
    r"a\b|an\b|live\b|now\b|today\b|yesterday\b|\d|all\b|general\b|flight\b|air\b|total\b|daily\b|"
    r"our\b|database\b|db\b|system\b|fleet\b|tracking\b|recent\b|real\b)[a-z]+",
    re.I,
)

_TIME_REL = re.compile(r"\b(?:in\s+)?(?:the\s+)?(?:last|past|previous)\s+(\d{1,4})\s*(hours?|hrs?|h|days?|d)\b", re.I)
_TIME_REL_ONE = re.compile(r"\b(?:in\s+)?(?:the\s+)?(?:last|past)\s+(hour|day)\b", re.I)
# Calendar phrases parse_window does not resolve (months, "last month", ISO dates). Stage 2 declines them
# (its tools take rolling windows); Stage 3 hands aggregates to the NL2SQL planner, which turns them into IST
# dates while the guard enforces each view's span. A bare "may" is a modal verb, so it needs context.
_MONTHS = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_CAL_WINDOW = re.compile(
    r"\b(?:in|during|for|of|since|throughout|over|on)\s+(?:the\s+month\s+of\s+)?" + _MONTHS + r"\b|\b" + _MONTHS
    + r"\s+(?:20\d\d|\d{1,2})\b|\b\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTHS + r"\b|\b(?:in|during|for|of|since)\s+may\b|"
    r"\bmay\s+(?:20\d\d|\d{1,2})\b|\b(?:this|last|previous|past)\s+(?:week|month)\b|\b20\d\d-\d\d-\d\d\b|"
    r"\b(?:last|past|previous)\s+\d{1,2}\s+(?:weeks?|months?)\b", re.I)
_TIME_TODAY = re.compile(r"\btoday\b", re.I)
_TIME_YESTERDAY = re.compile(r"\byesterday\b", re.I)

_KW = {
    "fleet_summary": re.compile(
        r"\b(how many|number of|count of|count|total)\b.*\b(aircraft|aeroplanes?|airplanes?|planes?|flights?|"
        r"tracked|live|airborne|military|uavs?|drones?|private|helicopters?|choppers?|unknown)\b|"
        r"\b(live|current)\s+(fleet|summary|snapshot)\b|\bfleet\s+(summary|snapshot|status|count)\b|"
        r"\b(summary|snapshot)\s+of\s+(the\s+)?(live\s+)?(fleet|aircraft)\b",
        re.I,
    ),
    "emergency_squawks": re.compile(
        r"\b(7500|7600|7700|emergency squawks?|squawking (an )?emergenc\w*|emergenc(y|ies)|hijack\w*|mayday)\b", re.I),
    "anomalies": re.compile(r"\banomal(y|ies)\b", re.I),
    "pol": re.compile(r"\b(pol|pattern[- ]of[- ]life|baseline profile|pol profile)\b", re.I),
    "prediction": re.compile(r"\b(predict\w*|forecast\w*|projected)\b", re.I),
    "history": re.compile(r"\b(history|historical|daily summar\w*|observations?|past (activity|movements?))\b", re.I),
    "status": re.compile(
        r"\b(where is|where's|position|status|altitude|speed|squawk(ing)?|last seen|currently|"
        r"tracking|details|info|information|heading|category|callsign|registration|what is .* doing|"
        r"is .* (live|airborne|flying|visible))\b",
        re.I,
    ),
}
_NEEDS_ENTITY = {"status", "history", "pol", "prediction"}


@dataclass(frozen=True)
class Entity:
    kind: str  # "hex" | "hex_or_callsign" | "callsign" | "registration"
    value: str  # normalised: hex lower, callsign/registration upper

    def variants(self) -> list[str]:
        """Case/padding spellings used for equality binds (indexes stay usable)."""
        v = self.value
        if self.kind == "stored_identifier":
            # This identifier is not an ICAO24 hex value. Preserve the exact
            # caller spelling and bind only that value; never case-fold it.
            return [v]
        if self.kind in ("hex", "hex_or_callsign"):
            out = [v.upper(), v.lower()]
            if self.kind == "hex_or_callsign":
                out.append(v.upper().ljust(8))
            return list(dict.fromkeys(out))
        if self.kind == "callsign":
            return [v.upper(), v.upper().ljust(8)]
        return [v.upper()]


@dataclass(frozen=True)
class Plan:
    intent: str
    entity: Optional[Entity] = None
    category: Optional[str] = None  # fleet summary filter
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    window_label: str = ""
    classifier_version: str = CLASSIFIER_VERSION
    direction: Optional[str] = None  # airport_activity: "departures" | "arrivals"
    direction_defaulted: bool = False


def _is_hex_like(tok: str) -> bool:
    return bool(HEX_RE.match(tok))


def extract_entities(message: str) -> Optional[list[Entity]]:
    """All distinct aircraft identifiers in the message (uppercase-insensitive)."""
    found: dict[tuple[str, str], Entity] = {}
    prefixed = {m.group(1).lower() for m in _HEX_PREFIXED.finditer(message)}
    for m in _HEX_PREFIXED.finditer(message):
        found[("hex", m.group(1).lower())] = Entity("hex", m.group(1).lower())
    for m in _HEX_TOKEN.finditer(message):
        tok = m.group(1)
        if tok.lower() in prefixed:
            continue
        # bare 6-hex tokens need a digit AND a letter, or they are ordinary words/numbers
        if any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok):
            letters3 = re.fullmatch(r"[A-Za-z]{3}\d{3}", tok)
            kind = "hex_or_callsign" if letters3 else "hex"
            found[(kind, tok.lower())] = Entity(kind, tok.lower())
    for m in list(_CALL_PREFIXED.finditer(message)) + list(_CALL_TOKEN.finditer(message)):
        tok = m.group(1).upper()
        if _is_hex_like(tok):  # already handled as hex / hex_or_callsign
            continue
        found[("callsign", tok)] = Entity("callsign", tok)
    for m in _REG_TOKEN.finditer(message):
        found[("registration", m.group(1).upper())] = Entity("registration", m.group(1).upper())
    return list(found.values())


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_window(message: str, as_of: datetime, max_hours: int = MAX_ANOMALY_HOURS) -> tuple[Optional[tuple[datetime, datetime, str]], bool]:
    """Return ((start_utc, end_utc_exclusive, label) | None, ok).

    ok=False means a time phrase was present but unsupported/conflicting -> caller must fall back.
    """
    as_of = _utc(as_of)
    hits: list[tuple[datetime, datetime, str]] = []
    for m in _TIME_REL.finditer(message):
        n = int(m.group(1))
        unit = m.group(2).lower()
        hours = n * 24 if unit.startswith("d") else n
        if n <= 0 or hours > max_hours:
            return None, False
        label = f"last {n} {'day' if unit.startswith('d') else 'hour'}{'s' if n != 1 else ''}"
        hits.append((as_of - timedelta(hours=hours), as_of, label))
    for m in _TIME_REL_ONE.finditer(message):
        w = m.group(1).lower()
        hours = 1 if w == "hour" else 24
        hits.append((as_of - timedelta(hours=hours), as_of, "last hour" if hours == 1 else "last day"))
    now_ist = as_of.astimezone(IST)
    midnight = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    if _TIME_TODAY.search(message):
        hits.append((midnight.astimezone(timezone.utc), as_of, "today (IST calendar day so far)"))
    if _TIME_YESTERDAY.search(message):
        hits.append(((midnight - timedelta(days=1)).astimezone(timezone.utc), midnight.astimezone(timezone.utc),
                     "yesterday (IST calendar day)"))
    if len(hits) > 1:
        return None, False
    return (hits[0] if hits else None), True


# --- airport_activity (derived departures/arrivals per airport) ----------------
_ACT_DEP = re.compile(r"\b(departures?|departed|departing|depart|take-?offs?|took off|origin(?:ating|ated)?|left|leaving)\b", re.I)
_ACT_ARR = re.compile(r"\b(arrivals?|arrived|arriving|arrive|landed|landings?|destination)\b", re.I)
_ACT_BUSIEST = re.compile(r"\b(busiest|most active)\s+airports?\b|\bairports?\s+(?:are |is |were |was )?(?:the )?(?:busiest|most active)\b", re.I)
_ACT_AIRPORT_WORD = re.compile(r"\bairports?\b", re.I)
_ACT_ANALYTICAL = re.compile(
    r"\b(why|how come|compare|comparison|versus|vs|than|explain|assess|assessment|analy[sz]e|analysis|threat|risk|"
    r"should|recommend|suspicious|intent|likely|probab|could|might|would|trend|correlat|average|avg|summar[iy]ze|"
    r"interpret|mean|delay\w*|late|cancel\w*|schedul\w*|on-time|runway|gate|and|or|between|each|both|per|by)\b",
    re.I,
)
_ACT_REGION = re.compile(
    r"\b(india|indian|pakistan|china|chinese|nepal|bangladesh|myanmar|sri lanka|bhutan|afghanistan|kashmir|ladakh|"
    r"arunachal|border|borders|airspace|region|zone|sector|fir|km|nm|miles|radius|nearby|near|around|within|"
    r"inside|across|along|country|countries|state|states|route|routes|airbase|military)\b",
    re.I,
)
_ACT_PREP_FROM = re.compile(r"\b(from)\b", re.I)
_ACT_PREP_TO = re.compile(r"\b(to|into)\b", re.I)
_ACT_ENT_PREP = re.compile(r"\b(from|to|into|at|of|for|in)\s+(?:the\s+)?", re.I)
_ACT_CODE4 = re.compile(r"(?<![A-Za-z0-9-])([A-Z]{4})(?![A-Za-z0-9-])")
_ACT_CODE3_CTX = re.compile(r"\b(?:from|to|into|at|of|for)\s+([A-Z]{3})(?![A-Za-z0-9-])")
_ACT_NOT_CODES = {"ADSB", "ADS", "LAST", "PAST", "FROM", "INTO", "WITH", "THAT", "THIS", "HAVE", "WERE", "MOST", "TOP"}
_ACT_NAME = re.compile(
    r"\b(from|to|into|at|of|for|in)\s+(?:the\s+)?([A-Za-z][A-Za-z.'-]*(?:\s+[A-Za-z][A-Za-z.'-]*){0,3}?)"
    r"(?:\s+(?:international\s+)?airports?|\s*$|\s+(?:today|yesterday|now|please|in|during|over|within)\b)",
    re.I,
)
_ACT_NAME_STOP = {"the", "all", "any", "each", "every", "a", "an", "this", "that", "total", "general", "last", "past",
                  "now", "today", "yesterday", "flight", "flights", "aircraft", "airport", "airports", "international", "intl", "our", "my", "database"}


def _activity_plan(msg: str, as_of: datetime, window, selected_hex: Optional[str]) -> Optional[Plan]:
    """Plan for 'airport_activity', or None (caller falls through to the generic classifier)."""
    dep, arr = bool(_ACT_DEP.search(msg)), bool(_ACT_ARR.search(msg))
    busiest = bool(_ACT_BUSIEST.search(msg))
    if dep and arr:
        return None
    if _ACT_ANALYTICAL.search(msg) or _ACT_REGION.search(msg):
        return None
    stripped = _TIME_REL.sub(" ", _TIME_REL_ONE.sub(" ", msg))
    # aircraft identifiers belong to the per-aircraft tools; airport codes (4 letters, no digit) never match these
    if extract_entities(stripped):
        return None
    ent: Optional[Entity] = None
    prep = None
    codes = [c for c in _ACT_CODE4.findall(stripped) if c not in _ACT_NOT_CODES]
    iata = _ACT_CODE3_CTX.findall(stripped)
    if len(codes) + len(iata) > 1:
        return None
    if codes:
        ent = Entity("airport_code", codes[0])
        m = re.search(r"\b(from|to|into|at|of|for|in)\s+" + re.escape(codes[0]) + r"\b", stripped)
        prep = m.group(1).lower() if m else None
    elif iata:
        ent = Entity("airport_iata", iata[0])
        m = re.search(r"\b(from|to|into|at|of|for)\s+" + re.escape(iata[0]) + r"\b", stripped)
        prep = m.group(1).lower() if m else None
    else:
        nm = _ACT_NAME.search(stripped)
        if nm:
            words = [w for w in re.sub(r"\binternational\b|\bintl\b", " ", nm.group(2), flags=re.I).split() if w]
            if words and all(w.lower() not in _ACT_NAME_STOP for w in words):
                name = " ".join(words).lower()
                if len(name) < 4 or len(name) > 40 or not re.fullmatch(r"[a-z][a-z .'-]*", name):
                    return None
                ent = Entity("airport_name", name)
                prep = nm.group(1).lower()
    if not (dep or arr or busiest):
        return None
    if busiest and ent is not None:
        return None
    if ent is None and not _ACT_AIRPORT_WORD.search(msg):
        return None  # "how many flights departed today" is not an airport question
    if ent is None and not (busiest or re.search(r"\bairports\b", msg, re.I)):
        return None
    defaulted = False
    if not (dep or arr):
        direction, defaulted = "departures", True
    else:
        direction = "departures" if dep else "arrivals"
    if prep == "from" and direction == "arrivals":
        return None  # "arrivals from X" is an origin question; never guess
    if prep in ("to", "into") and direction == "departures":
        return None
    if len(_ACT_PREP_FROM.findall(stripped)) + len(_ACT_PREP_TO.findall(stripped)) > 1:
        return None  # route-style "from X to Y"
    if window is None:
        end = _utc(as_of)
        start, label = end - timedelta(hours=DEFAULT_ACTIVITY_HOURS), f"last {DEFAULT_ACTIVITY_HOURS} hours (default)"
    else:
        start, end, label = window
    if (end - start) > timedelta(hours=MAX_ACTIVITY_HOURS):
        return None
    return Plan(intent="airport_activity", entity=ent, start=start, end=end, window_label=label,
                direction=direction, direction_defaulted=defaulted)


def classify(message: str, selected_hex: Optional[str], as_of: datetime) -> Optional[Plan]:
    """Map a chat message to a certified-tool Plan, or None (use the legacy path)."""
    if not isinstance(message, str):
        return None
    msg = " ".join(message.split())
    if not msg or len(msg) > MAX_MESSAGE_CHARS:
        return None
    if _INJECTION.search(msg) or _COMMERCIAL.search(msg):
        return None

    window, ok = parse_window(msg, as_of)
    if not ok or _CAL_WINDOW.search(msg):
        return None
    act = _activity_plan(msg, as_of, window, selected_hex)
    if act is not None:
        return act
    if _ANALYTICAL.search(msg):
        return None
    stripped = _TIME_REL.sub(" ", _TIME_REL_ONE.sub(" ", msg))

    ents = extract_entities(stripped)
    # an aircraft identifier is not a region; remove it before region checks
    probe = stripped
    for e in ents:
        probe = re.sub(re.escape(e.value), " ", probe, flags=re.I)
    if _REGION_WORDS.search(probe) or _PREP_REGION.search(probe):
        return None
    if len(ents) > 1:
        return None

    intents = {name for name, rx in _KW.items() if rx.search(stripped)}
    entity: Optional[Entity] = ents[0] if ents else None
    if entity is not None:
        intents.discard("emergency_squawks")
        intents.discard("fleet_summary")  # "how many flights did X make" is not a fleet count
        if "anomalies" in intents:
            intents.discard("status")
    elif "emergency_squawks" in intents:
        intents.discard("status")  # "squawk 7700" without an aircraft
        intents.discard("fleet_summary")
    if "fleet_summary" in intents:
        intents.discard("status")
    if len(intents) != 1:
        return None
    intent = next(iter(intents))

    if entity is None and (intent in _NEEDS_ENTITY or (intent == "anomalies" and _DEICTIC.search(msg))):
        sel = (selected_hex or "").strip()
        if _DEICTIC.search(msg) and HEX_RE.match(sel):  # hint only, and only when message points at it
            entity = Entity("hex", sel.lower())
        elif intent in _NEEDS_ENTITY:
            return None

    if intent in ("fleet_summary", "emergency_squawks") and entity is not None:
        return None

    category = None
    if intent == "fleet_summary":
        cats = set()
        low = msg.lower()
        if "military" in low: cats.add("Military")
        if "private" in low: cats.add("Private")
        if re.search(r"\b(uavs?|drones?)\b", low): cats.add("UAV")
        if re.search(r"\b(helicopters?|choppers?)\b", low): cats.add("Helicopter")
        if re.search(r"\bunknown\b", low): cats.add("Unknown")
        if len(cats) > 1:
            return None
        category = next(iter(cats)) if cats else None
        if window is not None:
            return None  # fleet counts are live-now only

    start = end = None
    label = ""
    if window is not None:
        start, end, label = window
        if intent in ("fleet_summary", "emergency_squawks", "pol", "prediction", "status"):
            return None
        if intent == "history" and (end - start) > timedelta(days=MAX_HISTORY_DAYS):
            return None
    return Plan(intent=intent, entity=entity, category=category, start=start, end=end, window_label=label)
