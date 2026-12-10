"""Target watch: custom *identity* rules + the watchlist, evaluated on the RAW live feed.

Why a separate step: custom rules and the watchlist used to run only on aircraft that survived the ingestion
filters (commercial airliners dropped, private aircraft dropped, Indian aircraft excluded) - about 250 of the
~13,700 flights in a sweep. A user who adds an aircraft by ICAO hex, callsign or registration expects an alert
as soon as that aircraft is on the air, whatever it is. So identity targets are checked on every raw feed record,
before any filter, with normalised, case-insensitive matching:

  * hex          : trimmed, upper-case, optional 0x prefix removed (also accepted as icao / icao24 / icao_hex)
  * callsign     : trimmed, upper-case, spaces removed; matches with or without hyphens
  * registration : same ("9N-AMQ" == "9NAMQ")

"On task" semantics: an alert is raised when a target is first seen after being absent for ABSENCE_MINUTES (or
first seen since the engine started, unless an alert for it already exists inside that window); it is not
repeated while the aircraft stays on the air, and it fires again for the next sortie.

Pure functions only (no DB); the ingestor does the loading, de-duplication against the database, insert and
notification.
"""
import re

ABSENCE_MINUTES = 30

_KIND = {
    "hex": "hex", "icao": "hex", "icao24": "hex", "icao_hex": "hex", "hex_code": "hex",
    "callsign": "callsign", "flight": "callsign",
    "registration": "registration", "reg": "registration", "tail": "registration",
}
_OPS = {
    "equals", "eq", "==", "not_equals", "neq", "!=", "starts_with", "ends_with", "contains", "not_contains",
    "in_list", "in", "not_in_list", "not_in",
}


def field_kind(field):
    return _KIND.get(str(field or "").strip().lower())


def norm(value, kind):
    s = re.sub(r"\s+", "", str(value or "")).upper()
    if kind == "hex" and s.startswith("0X"):
        s = s[2:]
    return s


def variants(value, kind):
    """Forms a value can be compared in: itself and (callsign/registration) without hyphens."""
    s = norm(value, kind)
    if not s:
        return set()
    return {s, s.replace("-", "")} if kind in ("callsign", "registration") else {s}


def view_of(ac):
    """Normalised identity of a raw feed record."""
    return {
        "hex": norm(ac.get("hex") or ac.get("icao24") or ac.get("icao_hex"), "hex"),
        "callsign": norm(ac.get("callsign") or ac.get("flight"), "callsign"),
        "registration": norm(ac.get("registration") or ac.get("reg") or ac.get("r"), "registration"),
    }


def is_identity_rule(rule):
    conds = (rule or {}).get("conditions") or []
    return bool(conds) and all(
        isinstance(c, dict) and field_kind(c.get("field")) and str(c.get("operator") or "").strip().lower() in _OPS
        for c in conds
    )


def _targets(cond, kind):
    raw = cond.get("value")
    if isinstance(raw, list):
        items = raw
    elif str(cond.get("operator") or "").strip().lower() in ("in_list", "in", "not_in_list", "not_in"):
        items = str(raw or "").split(",")
    else:
        items = [raw]
    out = set()
    for it in items:
        out |= variants(it, kind)
    return out


def cond_matches(view, cond):
    kind = field_kind(cond.get("field"))
    op = str(cond.get("operator") or "").strip().lower()
    have = variants(view.get(kind), kind)
    want = _targets(cond, kind)
    if not want:
        return False
    if op in ("equals", "eq", "==", "in_list", "in"):
        return bool(have & want)
    if op in ("not_equals", "neq", "!=", "not_in_list", "not_in"):
        return bool(have) and not (have & want)
    if op == "starts_with":
        return any(h.startswith(t) for h in have for t in want)
    if op == "ends_with":
        return any(h.endswith(t) for h in have for t in want)
    if op == "contains":
        return any(t in h for h in have for t in want)
    if op == "not_contains":
        return bool(have) and not any(t in h for h in have for t in want)
    return False


def rule_matches(view, rule):
    conds = rule.get("conditions") or []
    results = (cond_matches(view, c) for c in conds)
    return any(results) if str(rule.get("logic_operator") or "AND").upper().strip() == "OR" else all(results)


def build_watchlist_index(entries):
    """entries: [(icao_hex, callsign, notes[, id, owner_email, visibility])] -> ({hex: entry}, {callsign_variant: entry})."""
    by_hex, by_call = {}, {}
    for row in entries:
        icao, callsign, notes = row[0], row[1], row[2]
        e = {"hex": norm(icao, "hex"), "callsign": norm(callsign, "callsign"), "notes": notes,
             "id": row[3] if len(row) > 3 else None, "owner_email": (row[4] or "").strip().lower() if len(row) > 4 else "",
             "visibility": (row[5] if len(row) > 5 else None) or "shared"}
        if e["hex"]:
            by_hex[e["hex"]] = e
        for v in variants(callsign, "callsign"):
            by_call.setdefault(v, e)
    return by_hex, by_call


def scan(raw_pairs, identity_rules, wl_by_hex, wl_by_call, state, now, absence_minutes=ABSENCE_MINUTES, present_out=None):
    """Find targets on the air in this poll.

    raw_pairs: [(ac_dict, source)]; state: dict persisted across polls ((code, hex_or_call) -> last seen seconds).
    Returns hits: [{"code", "kind" ('custom'|'watchlist'), "rule"|"entry", "ac", "src", "view"}] - only targets that
    are new on task (never seen, or absent for >= absence_minutes).
    """
    hits, gap = [], absence_minutes * 60.0
    seen_now = set()
    for ac, src in raw_pairs:
        view = view_of(ac)
        if not (view["hex"] or view["callsign"] or view["registration"]):
            continue
        matched = []
        e = wl_by_hex.get(view["hex"]) if view["hex"] else None
        if e is None:
            for v in variants(view["callsign"], "callsign"):
                if v in wl_by_call:
                    e = wl_by_call[v]
                    break
        if e is not None:
            matched.append(("WATCHLIST-LIVE", "watchlist", e))
            if present_out is not None:        # every poll, not only new arrivals: feeds the on-task history
                present_out.append({"entry": e, "ac": ac, "src": src, "view": view})
        for rule in identity_rules:
            if rule_matches(view, rule):
                matched.append((rule.get("rule_code") or "CUSTOM", "custom", rule))
        for code, kind, obj in matched:
            key = (code if kind != "watchlist" else f"{code}#{obj.get('id')}", view["hex"] or view["callsign"] or view["registration"])
            if key in seen_now:
                continue
            seen_now.add(key)
            last = state.get(key)
            state[key] = now
            if last is None or now - last >= gap:
                hits.append({"code": code, "kind": kind, "obj": obj, "ac": ac, "src": src, "view": view})
    return hits
