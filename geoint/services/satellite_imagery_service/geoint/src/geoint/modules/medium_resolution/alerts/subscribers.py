"""Personal alert e-mail. A signed-in person gives their OWN address, confirms it with a code sent to it, and chooses whether they get the satellite-imagery alerts, the night-light alerts, or both.

Rules that keep it safe:
* the address is only used after it is confirmed (a code sent to it, valid 15 minutes, 5 tries), so nobody can subscribe someone else's mailbox;
* each person has one address, kept under their own account; only they can read, change or remove it;
* a person limited to certain places (not allowed to see every alert) gets no alert e-mail: the alerts here are not scoped to places, and a mail must never show more than the bell would;
* every mail goes to one person alone (never a shared To line), after the configured recipients' mail.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from geoint.modules.medium_resolution.store.schema import with_ops_read, with_ops_write

EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}$")
CODE_MINUTES, MAX_TRIES = 15, 5
KINDS = ("imagery", "nightlight")


class BadSubscription(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _hash(code: str, user_key: str) -> str:
    return hashlib.sha256(f"{user_key}:{code}".encode()).hexdigest()


def clean_email(value: Any) -> str:
    email = str(value or "").strip()
    if not EMAIL.match(email) or ".." in email:
        raise BadSubscription("That does not look like an e-mail address.")
    return email


def get(user_key: str) -> Optional[dict[str, Any]]:
    r = with_ops_read(lambda c: c.execute("SELECT email, verified, imagery, nightlight, unrestricted, code_expires FROM monitoring_alert_subscribers WHERE user_key = ?", [user_key]).fetchone())
    if not r:
        return None
    return {"email": r[0], "verified": bool(r[1]), "imagery": bool(r[2]), "nightlight": bool(r[3]), "unrestricted": bool(r[4]), "code_pending": bool(not r[1] and r[5] and r[5] > _now())}


def save(user_key: str, email: Any, imagery: bool, nightlight: bool, unrestricted: bool, send_code: Callable[[str, str], bool]) -> dict[str, Any]:
    """Keep the choices; when the address is new (or changed), send a confirmation code to it and wait for it. Returns the state and whether a code was sent."""
    addr = clean_email(email)
    cur = get(user_key)
    changed = not cur or cur["email"].casefold() != addr.casefold()
    code_sent = False
    if changed:
        code = f"{secrets.randbelow(10**6):06d}"
        # the code goes out first: an address that cannot be mailed is never stored as pending
        if not send_code(addr, code):
            raise BadSubscription("The confirmation code could not be sent. E-mail may not be set up on this server; ask an administrator.")
        code_sent = True

        def write(c: Any) -> None:
            c.execute("DELETE FROM monitoring_alert_subscribers WHERE user_key = ?", [user_key])
            c.execute("INSERT INTO monitoring_alert_subscribers (user_key, email, verified, code_hash, code_expires, attempts, imagery, nightlight, unrestricted, updated_at) VALUES (?, ?, FALSE, ?, ?, 0, ?, ?, ?, ?)",
                      [user_key, addr, _hash(code, user_key), _now() + timedelta(minutes=CODE_MINUTES), bool(imagery), bool(nightlight), bool(unrestricted), _now()])
        with_ops_write(write)
    else:
        with_ops_write(lambda c: c.execute("UPDATE monitoring_alert_subscribers SET imagery = ?, nightlight = ?, unrestricted = ?, updated_at = ? WHERE user_key = ?",
                                           [bool(imagery), bool(nightlight), bool(unrestricted), _now(), user_key]))
    return {**(get(user_key) or {}), "code_sent": code_sent}


def confirm(user_key: str, code: Any) -> bool:
    """True once the code is right. Wrong codes count; after five the person must ask for a new code (by saving the address again)."""
    typed = str(code or "").strip()
    row = with_ops_read(lambda c: c.execute("SELECT code_hash, code_expires, attempts, verified FROM monitoring_alert_subscribers WHERE user_key = ?", [user_key]).fetchone())
    if not row:
        raise BadSubscription("Give an e-mail address first.")
    if row[3]:
        return True
    if not row[0] or not row[1] or row[1] < _now():
        raise BadSubscription("The code has expired. Save the address again to get a new one.")
    if row[2] >= MAX_TRIES:
        raise BadSubscription("Too many wrong codes. Save the address again to get a new one.")
    if not hmac.compare_digest(_hash(typed, user_key), row[0]):
        with_ops_write(lambda c: c.execute("UPDATE monitoring_alert_subscribers SET attempts = attempts + 1 WHERE user_key = ?", [user_key]))
        return False
    with_ops_write(lambda c: c.execute("UPDATE monitoring_alert_subscribers SET verified = TRUE, code_hash = NULL, code_expires = NULL, attempts = 0 WHERE user_key = ?", [user_key]))
    return True


def remove(user_key: str) -> None:
    with_ops_write(lambda c: c.execute("DELETE FROM monitoring_alert_subscribers WHERE user_key = ?", [user_key]))


def emails_for(kind: str) -> list[str]:
    """Confirmed addresses of people who asked for this workspace's alerts and may see every alert (one list, no duplicates)."""
    col = "nightlight" if kind == "nightlight" else "imagery"
    rows = with_ops_read(lambda c: c.execute(f"SELECT email FROM monitoring_alert_subscribers WHERE verified AND unrestricted AND {col} ORDER BY updated_at").fetchall())
    seen: set[str] = set()
    out = []
    for (e,) in rows:
        if e.casefold() not in seen:
            seen.add(e.casefold()); out.append(e)
    return out
