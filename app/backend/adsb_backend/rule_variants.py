"""The personal ("my version") stream of core rules: which users have one, and the rule each one should be evaluated with.

The ingestor refreshes `Variants` every minute and, after the normal evaluation of a rule, runs the same detector once more per
user whose version differs from the admin's (rule_overrides.has_variant_change). Alerts from that run are private to the user.
"""
import json
import time

try:
    from . import rule_overrides as ro
except ImportError:
    import rule_overrides as ro

SCHEMA = "flight_tracking_adsb"
_COLS = "owner_user_id, rule_code, owner_email, mode, thresholds, add_countries, remove_countries, add_airports, remove_airports, severity, channels, base_snapshot"


def _j(v, default):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default if v is None else v


def row_to_override(r):
    """A user_rule_overrides row (dict or tuple in _COLS order) -> the override dict used by rule_overrides."""
    if not isinstance(r, dict):
        r = dict(zip([c.strip() for c in _COLS.split(",")], r))
    return {"mode": r["mode"], "thresholds": _j(r["thresholds"], {}), "add_countries": _j(r["add_countries"], []),
            "remove_countries": _j(r["remove_countries"], []), "add_airports": _j(r["add_airports"], []),
            "remove_airports": _j(r["remove_airports"], []), "severity": r["severity"], "channels": _j(r["channels"], {}),
            "base_snapshot": _j(r.get("base_snapshot"), {})}


def load_rows(cur):
    cur.execute(f"SELECT {_COLS} FROM {SCHEMA}.user_rule_overrides")
    cols = [c.strip() for c in _COLS.split(",")]
    return [r if isinstance(r, dict) else dict(zip(cols, r)) for r in cur.fetchall()]


def build(rows, base_rule, system_airports, users, max_users=None):
    """-> {user_id: {"email": str, "rules": {code: effective rule}}} for users with a personal stream.

    base_rule(code) -> the admin's rule dict; system_airports() -> the admin's AIR-001 idents; users = {id: {email, active}}.
    """
    out = {}
    for r in sorted(rows, key=lambda x: x["owner_user_id"]):
        code = str(r["rule_code"]).upper()
        ov = row_to_override(r)
        if ov["mode"] not in ("edited", "both") or not ro.has_variant_change(code, ov):
            continue
        u = users.get(r["owner_user_id"]) or {}
        email = (u.get("email") or r.get("owner_email") or "").strip().lower()
        if not email or u.get("active") is False:
            continue
        base = base_rule(code)
        if not base or not base.get("enabled", True):
            continue
        entry = out.setdefault(r["owner_user_id"], {"email": email, "rules": {}})
        entry["rules"][code] = ro.effective_rule(base, ov, system_airports() if code == "AIR-001" else None)
    limit = max_users if max_users is not None else ro.MAX_VARIANT_USERS
    if len(out) > limit:
        out = {k: out[k] for k in sorted(out)[:limit]}            # a runaway number of personal versions must not slow the engine
    return out


class Variants:
    def __init__(self, every=60):
        self.every, self.t, self.by_user = every, -1e9, {}

    def refresh(self, cur, base_rule, system_airports, users_fn):
        if time.monotonic() - self.t < self.every:
            return
        self.t = time.monotonic()
        self.by_user = build(load_rows(cur), base_rule, system_airports, users_fn())

    def for_rule(self, code):
        """[(user_id, email, effective rule)] for users with a personal version of `code`."""
        return [(uid, v["email"], v["rules"][code]) for uid, v in self.by_user.items() if code in v["rules"]]

    def for_rules(self, codes):
        """{user_id: (email, {code: rule})} limited to `codes` (MIL-001/002/003 run together)."""
        out = {}
        for uid, v in self.by_user.items():
            mine = {c: v["rules"][c] for c in codes if c in v["rules"]}
            if mine:
                out[uid] = (v["email"], mine)
        return out
