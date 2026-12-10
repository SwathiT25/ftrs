"""Per-user changes to core rules. The admin's rule row is never touched: a user's changes are a small overlay stored in
`user_rule_overrides` (only the fields they changed, so everything else keeps following the admin), and every rule can
raise two alert streams:

  original  the shared alert, produced under the admin's settings (as before)
  edited    the user's own version: the same detector run once more with the user's values, its alerts stored as PRIVATE
            alerts owned by that user (so only they, and admins, see them)

`mode` says which streams the user wants: original | edited | both. Pure logic, no database.
"""
import os

MODES = ("original", "edited", "both")
DEFAULT_MODE = "both"
SEVERITIES = ("low", "medium", "high", "critical")
CHANNELS = ("email", "in_app", "sms")
MAX_FIELDS_PER_USER = int(os.getenv("ADSB_MAX_RULE_OVERRIDE_FIELDS", "100"))
MAX_VARIANT_USERS = int(os.getenv("ADSB_MAX_RULE_VARIANT_USERS", "60"))     # users with an active "my version" the engine runs

_TH_ALT = {"type": "int", "min": 0, "max": 50000, "unit": "ft"}
_TH_SPD = {"type": "int", "min": 0, "max": 500, "unit": "kt"}

# What a user may change, per rule. Only rules whose detector actually reads these values appear here; every other rule
# can still be switched on/off and given channels (and a mode has no effect on it).
EDITABLE = {
    "AIR-001": {
        "airports": True,
        "thresholds": {
            "max_proximity_km": {"default": 50, "type": "float", "min": 1, "max": 500, "unit": "km", "label": "Alert when closer than"},
            "approach_max_km": {"default": 100, "type": "float", "min": 1, "max": 500, "unit": "km", "label": "Heading-towards counts within"},
            "heli_max_alt_ft": {**_TH_ALT, "default": 1000, "label": "Helicopter counts as landing/take-off below"},
            "heli_max_speed_kts": {**_TH_SPD, "default": 80, "label": "Helicopter landing/take-off speed below"},
            "other_max_alt_ft": {**_TH_ALT, "default": 2500, "label": "Other aircraft landing/take-off below"},
            "other_max_speed_kts": {**_TH_SPD, "default": 180, "label": "Other aircraft landing/take-off speed below"},
        },
    },
    "GEO-001": {"areas": True, "thresholds": {}},
    "MIL-001": {"countries": True, "thresholds": {}},
    "MIL-002": {"countries": True, "thresholds": {}},
    "MIL-003": {"countries": True, "thresholds": {
        "min_displacement_km": {"default": 50, "type": "float", "min": 1, "max": 2000, "unit": "km", "label": "Moved at least"}}},
}
# Rules for which the engine runs a second, personal evaluation. GEO-001's personal stream is the user's own areas
# (zone alert engine), so it has no detector variant.
VARIANT_RULES = ("AIR-001", "MIL-001", "MIL-002", "MIL-003")
SEVERITY_RULES = VARIANT_RULES + ("GEO-001",)

LIST_FIELDS = ("add_countries", "remove_countries", "add_airports", "remove_airports")
EMPTY = {"mode": DEFAULT_MODE, "thresholds": {}, "add_countries": [], "remove_countries": [], "add_airports": [], "remove_airports": [],
         "severity": None, "channels": {}}


class OverrideError(ValueError):
    """A change that cannot be accepted; the message is shown to the user."""


def norm_country(c):
    return " ".join(str(c or "").strip().lower().split())


def norm_airport(a):
    return str(a or "").strip().upper()


def spec_for(code):
    return EDITABLE.get(str(code or "").upper(), {})


def _clean_value(code, key, spec, v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise OverrideError(f"{spec.get('label', key)} must be a number")
    if f != f or f in (float("inf"), float("-inf")):
        raise OverrideError(f"{spec.get('label', key)} must be a number")
    if not spec["min"] <= f <= spec["max"]:
        raise OverrideError(f"{spec.get('label', key)} must be between {spec['min']} and {spec['max']} {spec.get('unit', '')}".strip())
    return int(round(f)) if spec["type"] == "int" else round(f, 3)


def _list(v, norm, label, limit=300):
    if v is None:
        return []
    if not isinstance(v, (list, tuple)):
        raise OverrideError(f"{label} must be a list")
    out = []
    for x in v:
        n = norm(x)
        if n and n not in out:
            out.append(n)
    if len(out) > limit:
        raise OverrideError(f"{label}: at most {limit} entries")
    return out


def clean_patch(code, patch):
    """Validate a PUT body for rule `code`. Returns only the keys present. Raises OverrideError."""
    code = str(code or "").upper()
    spec = spec_for(code)
    out = {}
    if "mode" in patch:
        if patch["mode"] not in MODES:
            raise OverrideError("Mode must be original, edited or both")
        if code not in EDITABLE:
            raise OverrideError(f"{code} has no version of your own to choose between")
        out["mode"] = patch["mode"]
    if "thresholds" in patch:
        allowed = spec.get("thresholds", {})
        th = {}
        for k, v in (patch["thresholds"] or {}).items():
            if k not in allowed:
                raise OverrideError(f"{k} cannot be changed on {code}")
            th[k] = None if v is None else _clean_value(code, k, allowed[k], v)
        out["thresholds"] = th
    for key, norm, label, flag in (("add_countries", norm_country, "Added countries", "countries"), ("remove_countries", norm_country, "Hidden countries", "countries"),
                                   ("add_airports", norm_airport, "Added airports", "airports"), ("remove_airports", norm_airport, "Hidden airports", "airports")):
        if key in patch:
            if not spec.get(flag):
                raise OverrideError(f"{code} has no {flag} list to change")
            out[key] = _list(patch[key], norm, label)
            if key == "add_countries" and "india" in out[key]:
                raise OverrideError("India is excluded from every rule and cannot be added")
    if "severity" in patch:
        sev = patch["severity"]
        if sev is not None and sev not in SEVERITIES:
            raise OverrideError("Severity must be low, medium, high or critical")
        if sev is not None and code not in SEVERITY_RULES:
            raise OverrideError(f"The severity of {code} cannot be changed")
        out["severity"] = sev
    if "channels" in patch:
        ch = {}
        for k, v in (patch["channels"] or {}).items():
            if k not in CHANNELS:
                raise OverrideError(f"Unknown channel {k}")
            if v is not None and not isinstance(v, bool):
                raise OverrideError(f"Channel {k} must be true, false or null (follow the default)")
            ch[k] = v
        out["channels"] = ch
    return out


def merge(current, patch):
    """Apply a cleaned patch to the stored override (thresholds/channels merge per key, null removes the key; lists replace)."""
    cur = {**EMPTY, **{k: (dict(v) if isinstance(v, dict) else (list(v) if isinstance(v, list) else v)) for k, v in (current or {}).items() if k in EMPTY}}
    for k, v in patch.items():
        if k in ("thresholds", "channels"):
            d = dict(cur[k])
            for kk, vv in v.items():
                if vv is None:
                    d.pop(kk, None)
                else:
                    d[kk] = vv
            cur[k] = d
        else:
            cur[k] = v
    return cur


def count_fields(ov):
    ov = ov or {}
    return (len(ov.get("thresholds") or {}) + sum(len(ov.get(k) or []) for k in LIST_FIELDS) + (1 if ov.get("severity") else 0)
            + len(ov.get("channels") or {}))


def has_variant_change(code, ov):
    """Does the user's version differ from the admin's in a way the detector can see?"""
    if str(code or "").upper() not in VARIANT_RULES or not ov:
        return False
    return bool(ov.get("thresholds") or any(ov.get(k) for k in LIST_FIELDS) or ov.get("severity"))


def is_empty(ov):
    return not ov or (not count_fields(ov) and (ov.get("mode") or DEFAULT_MODE) == DEFAULT_MODE)


def effective_rule(base, ov, system_airports=None):
    """The rule dict the detector should run for this user: the admin's rule with the user's changes applied.
    `system_airports` = idents of the admin's AIR-001 list (the priority airbases when the rule's own list is empty)."""
    rule = dict(base or {})
    th = dict(rule.get("thresholds") or {})
    th.update((ov or {}).get("thresholds") or {})
    rule["thresholds"] = th
    if (ov or {}).get("add_countries") or (ov or {}).get("remove_countries"):
        base_c = [norm_country(c) for c in (rule.get("monitored_countries") or [])]
        rm = {norm_country(c) for c in ov.get("remove_countries") or []}
        rule["monitored_countries"] = [c for c in base_c if c not in rm] + [c for c in (ov.get("add_countries") or []) if c not in base_c and c not in rm]
    if (ov or {}).get("add_airports") or (ov or {}).get("remove_airports"):
        base_a = [norm_airport(a) for a in (system_airports if system_airports is not None else rule.get("monitored_airports") or [])]
        rm = {norm_airport(a) for a in ov.get("remove_airports") or []}
        rule["monitored_airports"] = [a for a in base_a if a not in rm] + [a for a in (ov.get("add_airports") or []) if a not in base_a and a not in rm]
    if (ov or {}).get("severity"):
        rule["severity_level"] = ov["severity"]
    return rule


def changed_fields(code, ov, base):
    """Human list of what differs, for the Rule Builder badge: [{field, label, mine, original}]."""
    out = []
    spec = spec_for(code)
    base_th = (base or {}).get("thresholds") or {}
    for k, v in ((ov or {}).get("thresholds") or {}).items():
        out.append({"field": f"thresholds.{k}", "label": (spec.get("thresholds", {}).get(k) or {}).get("label", k), "mine": v, "original": base_th.get(k)})
    for k in LIST_FIELDS:
        if (ov or {}).get(k):
            out.append({"field": k, "label": k.replace("_", " "), "mine": ov[k], "original": None})
    if (ov or {}).get("severity"):
        out.append({"field": "severity", "label": "severity", "mine": ov["severity"], "original": (base or {}).get("severity_level")})
    return out


def snapshot_base(code, ov, base):
    """Admin values of the fields the user changed, at the time of the edit (to tell the user the admin changed it since)."""
    snap = {}
    base_th = (base or {}).get("thresholds") or {}
    for k in (ov or {}).get("thresholds") or {}:
        snap[f"thresholds.{k}"] = base_th.get(k)
    if (ov or {}).get("severity"):
        snap["severity"] = (base or {}).get("severity_level")
    return snap


def admin_changed_since(ov_snapshot, base):
    """True when the admin has changed a field the user also changed, since the user's edit."""
    base_th = (base or {}).get("thresholds") or {}
    for f, then in (ov_snapshot or {}).items():
        now = (base or {}).get("severity_level") if f == "severity" else base_th.get(f.split(".", 1)[1])
        if now != then:
            return True
    return False
