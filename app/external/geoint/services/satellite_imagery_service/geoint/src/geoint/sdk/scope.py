"""Request-scoped visibility, set by a module's access guard and read by engines.

This is the *neutral* way for GeoInt engines (and customer code) to honour region access without
importing the Access Engine: they only ask "which locations may the current caller see?".

* No guard / access mode ``off`` / shadow mode  -> unrestricted (``visible_locations()`` is ``None``).
* Enforcing guard with a user                    -> the user's granted location ids (possibly empty).

The value lives in a ``ContextVar`` so it follows the request into threadpool workers and into mounted
sub-apps (``/rag``), but never into long-lived background threads (which are trusted system code).
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence


@dataclass(frozen=True)
class Scope:
    actor: Optional[str] = None                     # audit actor, e.g. "user:alice@example.org"
    locations: Optional[frozenset[int]] = None      # None = every location
    enforcing: bool = True                          # False in shadow mode: must not restrict anything
    user_id: Optional[str] = None
    permissions: frozenset[str] = frozenset()       # what the caller may do ("*" = everything): lets a module decide its own visibility (night light: managers see every region)


_scope: contextvars.ContextVar[Optional[Scope]] = contextvars.ContextVar("geoint_scope", default=None)


def set_scope(scope: Optional[Scope]) -> contextvars.Token:
    return _scope.set(scope)


def reset_scope(token: contextvars.Token) -> None:
    _scope.reset(token)


def current_scope() -> Optional[Scope]:
    return _scope.get()


def can(permission: str) -> bool:
    """Whether the current caller holds a permission. True when there is no enforcing guard (system code, tests, access mode off)."""
    s = _scope.get()
    if s is None or not s.enforcing:
        return True
    return "*" in s.permissions or permission in s.permissions


def current_actor(default: Optional[str] = None) -> Optional[str]:
    s = _scope.get()
    return s.actor if s and s.actor else default


def visible_locations() -> Optional[frozenset[int]]:
    """``None`` means unrestricted; otherwise the exact set the caller may see."""
    s = _scope.get()
    if s is None or not s.enforcing:
        return None
    return s.locations


def location_visible(location_id: Any) -> bool:
    allowed = visible_locations()
    if allowed is None:
        return True
    try:
        return int(location_id) in allowed
    except (TypeError, ValueError):
        return False


def filter_rows(rows: Iterable[Any], key: str = "location_id") -> list[Any]:
    """Drop rows (dicts) whose ``key`` is outside the caller's scope. Unrestricted callers get every row."""
    allowed = visible_locations()
    rows = list(rows)
    if allowed is None:
        return rows
    out = []
    for row in rows:
        try:
            if int(row[key]) in allowed:
                out.append(row)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def sql_location_filter(column: str) -> tuple[str, list[int]]:
    """Return ``(" AND col IN (?,?)", [ids])`` for pushdown into a query, or ``("", [])`` when unrestricted.

    An empty grant set yields ``" AND 1=0"``. The clause must be appended to an existing WHERE (never
    post-filter after paging: counts and pages would leak).
    """
    allowed = visible_locations()
    if allowed is None:
        return "", []
    if not allowed:
        return " AND 1=0", []
    ids = sorted(allowed)
    return f" AND {column} IN ({','.join('?' for _ in ids)})", ids


def require_location_visible(location_id: Any, *, what: str = "Not found") -> None:
    """Raise HTTP 404 (indistinguishable from a missing resource) when the location is out of scope."""
    if not location_visible(location_id):
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail=what)


# ------------------------------------------------------------------------------------------------ per-user read state
class ReadStateProvider:
    """Per-user alert read state, supplied by a module's access engine (neutral: engines only see this interface)."""

    def read_ids(self, user_id: str) -> set[str]:  # pragma: no cover - interface
        raise NotImplementedError

    def mark_read(self, user_id: str, alert_ids: Sequence[str]) -> int:  # pragma: no cover - interface
        raise NotImplementedError


_read_state: Optional[ReadStateProvider] = None
_recipient_validator: Optional[Any] = None
_password_confirmer: Optional[Any] = None


def set_read_state_provider(provider: Optional[ReadStateProvider]) -> None:
    global _read_state
    _read_state = provider


def per_user_read_state() -> Optional[tuple[ReadStateProvider, str]]:
    """``(provider, user_id)`` when alerts must use per-user read state for this request, else ``None`` (legacy global flag)."""
    s = _scope.get()
    if _read_state is None or s is None or not s.enforcing or not s.user_id:
        return None
    return _read_state, s.user_id


def set_password_confirmer(confirmer: Optional[Any]) -> None:
    """``confirmer(user_id, password) -> 'ok' | 'bad' | 'locked'``; installed by an access engine so an action can ask the signed-in
    person for their password again (throttled and audited by the engine)."""
    global _password_confirmer
    _password_confirmer = confirmer


def confirm_password(password: str) -> str:
    """Ask the access engine whether ``password`` belongs to the signed-in caller.

    ``'ok'`` when it does, or when nobody is signed in because access control is not enforced (nothing to ask); ``'bad'`` /
    ``'locked'`` otherwise; ``'unavailable'`` when access control is enforced but no confirmer is installed."""
    s = _scope.get()
    if s is None or not s.enforcing:
        return "ok"
    if _password_confirmer is None or not s.user_id:
        return "unavailable"
    return str(_password_confirmer(s.user_id, password or ""))


def set_recipient_validator(validator: Optional[Any]) -> None:
    """``validator(emails) -> list of NOT allowed emails``; installed by an access engine whose policy restricts recipients."""
    global _recipient_validator
    _recipient_validator = validator


def validate_recipients(emails: Iterable[str]) -> None:
    """Raise HTTP 422 if the deployment policy forbids any of ``emails`` (no-op when no policy is installed)."""
    s = _scope.get()
    if _recipient_validator is None or s is None or not s.enforcing:
        return
    bad = _recipient_validator([e for e in emails if e])
    if bad:
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail=f"Recipients not permitted by this deployment's policy: {', '.join(sorted(bad)[:5])}")


# ------------------------------------------------------------------------------------------------ places a person adds
# A person who can add places but only sees granted ones would never see what they just added. The access layer registers a
# hook here; the module calls ``locations_created`` after it wrote the places.
_created_hooks: list[Any] = []


def on_locations_created(hook: Any) -> None:
    if hook not in _created_hooks:
        _created_hooks.append(hook)


def locations_created(location_ids: Iterable[int]) -> None:
    """Tell the access layer that the signed-in caller added these places (it grants them to that caller when needed)."""
    s = _scope.get()
    ids = [int(i) for i in location_ids]
    if not ids or s is None or not s.user_id or not s.enforcing or s.locations is None:
        return                                       # no user, or the caller already sees every place
    for hook in list(_created_hooks):
        hook(s.user_id, ids)
