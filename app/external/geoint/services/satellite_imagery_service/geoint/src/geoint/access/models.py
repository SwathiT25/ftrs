"""Data shapes of the Access Engine."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional


@dataclass(frozen=True)
class Principal:
    """The authenticated caller, resolved per request."""

    kind: Literal["user", "service"]
    subject: str                                   # user_id or service-account id
    label: str                                     # email or service-account name (audit: "user:<label>")
    roles: frozenset[str] = frozenset()
    permissions: frozenset[str] = frozenset()
    region_scope: Literal["all", "granted"] = "granted"
    locations: Optional[frozenset[int]] = None     # None = every location
    session_hash: Optional[str] = None
    csrf: Optional[str] = None
    restricted: Optional[str] = None               # "password_change"
    step_up_until: Optional[str] = None
    must_change_password: bool = False
    full_name: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def actor(self) -> str:
        return f"{'user' if self.kind == 'user' else 'service'}:{self.label}"

    def can(self, permission: str) -> bool:
        return permission in self.permissions

    def sees_location(self, location_id: int) -> bool:
        return self.locations is None or int(location_id) in self.locations


@dataclass
class LoginOutcome:
    status: Literal["ok", "password_change_required"]
    session_token: Optional[str] = None
    csrf: Optional[str] = None
    expires_at: Optional[str] = None
    restricted: Optional[str] = None


@dataclass
class UserView:
    user_id: str
    email: str
    full_name: str
    status: str
    roles: list[dict[str, Any]]
    must_change_password: bool
    attributes: dict[str, Any]
    last_login_at: Optional[str]
    created_at: str
    locked_until: Optional[str] = None
