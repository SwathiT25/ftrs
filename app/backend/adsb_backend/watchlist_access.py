"""Who may see / change a watchlist row, and who may see a watchlist alert (pure functions).

  shared  row (added by an admin, and every row that existed before 2026-10-12): visible to everyone
  private row (added by a non-admin): visible to its owner and to admins only
  Admins may change any row; a user may change only their own private rows (shared rows are admin-managed).
  A private watchlist alert (rule_parameters.audience == 'private') is visible to its owner and to admins only.
"""
import json
import re

from fastapi import HTTPException

HEX6 = re.compile(r"^[0-9A-F]{6}$")


def wl_identity(user) -> str:
    return ((user or {}).get("email") or (user or {}).get("username") or "").strip().lower()


def wl_is_admin(user) -> bool:
    return bool(user) and user.get("role") == "admin"


def wl_visible(row, user) -> bool:
    if wl_is_admin(user):
        return True
    if (row["visibility"] or "shared") == "shared":
        return True
    return bool(user) and (row["owner_email"] or "").strip().lower() == wl_identity(user)


def wl_editable(row, user) -> bool:
    if wl_is_admin(user):
        return True
    return bool(user) and (row["visibility"] or "shared") == "private" and (row["owner_email"] or "").strip().lower() == wl_identity(user)


def alert_visible(rule_parameters, user, hidden=()) -> bool:
    """Private alerts: their owner and admins. `hidden` = core rule codes the viewer chose to get only their own version of
    (rule_overrides mode 'edited'): the shared alert of such a rule is not shown to them; "*CODE" hides every alert of the rule."""
    params = rule_parameters
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except Exception:
            params = {}
    if not isinstance(params, dict):
        return True
    code = str(params.get("rule_code") or "").upper()
    if hidden and f"*{code}" in hidden:                      # in-app alerts switched off for this rule: nothing of it is shown
        return False
    if params.get("audience") != "private":
        return not (hidden and code in hidden)
    return wl_is_admin(user) or (bool(user) and str(params.get("owner") or "").strip().lower() == wl_identity(user))


def wl_clean(icao_hex, callsign):
    """Normalise identity fields. ICAO hex must be 6 hex digits (FR24 radar ids can never match a real aircraft)."""
    hx = re.sub(r"\s+", "", str(icao_hex or "")).upper()
    if hx.startswith("0X"):
        hx = hx[2:]
    cs = re.sub(r"\s+", "", str(callsign or "")).upper()
    if hx and not HEX6.match(hx):
        raise HTTPException(status_code=400, detail=f'"{hx}" is not a valid ICAO hex (6 hexadecimal digits, e.g. 7A385C).')
    return hx, cs
