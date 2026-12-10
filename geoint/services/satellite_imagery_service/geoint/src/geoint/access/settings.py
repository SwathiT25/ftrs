"""Validation of a module's ``access.json`` into immutable settings.

Strict by design: unknown keys, wrong types, out-of-range values and secret-looking keys abort startup
with a precise message (a mis-typed security setting must never be silently ignored).
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from .errors import ConfigurationError

_SECRET_KEY = re.compile(r"(password(?!_)|passwd|secret|token|api[_-]?key|pepper|private[_-]?key)", re.I)
MODES = ("off", "shadow", "enforce")
ORIGIN_CHECKS = ("off", "warn", "enforce")


@dataclass(frozen=True)
class PasswordPolicy:
    min_length: int = 12
    max_length: int = 128
    history: int = 5
    max_age_days: Optional[int] = None
    blocklist: bool = True


@dataclass(frozen=True)
class LockoutPolicy:
    max_failures: int = 5
    window_minutes: int = 15
    base_lock_minutes: int = 5
    max_lock_minutes: int = 240
    ip_max_failures: int = 30


@dataclass(frozen=True)
class SessionPolicy:
    idle_hours: float = 12
    absolute_days: float = 7
    max_concurrent: Optional[int] = None
    bind_ip_subnet: bool = False


@dataclass(frozen=True)
class ResetPolicy:
    self_service: bool = False
    minutes: int = 30


@dataclass(frozen=True)
class StoreConfig:
    """``duckdb`` (default): tables in the ``access`` schema of the module's DuckDB database. ``path`` is optional
    for it (empty = the customer database the module declares, else the master DuckDB); ``sqlite``/``postgres``
    are the alternatives (PostgreSQL is the planned migration target)."""
    engine: str = "duckdb"
    path: Optional[str] = None


@dataclass(frozen=True)
class AccessSettings:
    mode: str = "off"
    protect_core_gis: bool = True
    store: StoreConfig = field(default_factory=StoreConfig)
    password: PasswordPolicy = field(default_factory=PasswordPolicy)
    lockout: LockoutPolicy = field(default_factory=LockoutPolicy)
    session: SessionPolicy = field(default_factory=SessionPolicy)
    step_up_minutes: int = 10
    invitation_hours: int = 72
    reset: ResetPolicy = field(default_factory=ResetPolicy)
    ip_allowlist: tuple[str, ...] = ()
    external_email_recipients: bool = True
    two_person_admin_grants: bool = False
    origin_check: str = "warn"
    locked: tuple[str, ...] = ()

    @property
    def enforcing(self) -> bool:
        return self.mode == "enforce"


def _fail(path: str, msg: str):
    raise ConfigurationError(f"access.json: {path}: {msg}")


def _check_keys(path: str, data: Mapping[str, Any], allowed: set[str]) -> None:
    for key in data:
        if _SECRET_KEY.search(key) and key not in allowed:
            _fail(f"{path}{key}", "secret-looking keys are not allowed in config; supply secrets via the environment")
        if key not in allowed:
            _fail(f"{path}{key}", f"unknown key (allowed: {sorted(allowed)})")


def _num(path: str, value: Any, *, lo: float, hi: float, integer: bool = False, nullable: bool = False):
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(path, f"expected a number, got {type(value).__name__}")
    if integer and int(value) != value:
        _fail(path, "expected an integer")
    if not lo <= value <= hi:
        _fail(path, f"must be between {lo} and {hi}")
    return int(value) if integer else value


def _bool(path: str, value: Any) -> bool:
    if not isinstance(value, bool):
        _fail(path, f"expected true/false, got {type(value).__name__}")
    return value


def _sub(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    val = raw.get(key, {})
    if not isinstance(val, Mapping):
        _fail(key, "expected an object")
    return val


def parse_access_settings(raw: Mapping[str, Any], *, mode_override: Optional[str] = None) -> AccessSettings:
    if not isinstance(raw, Mapping):
        _fail("", "expected a JSON object")
    top = {"mode", "protect_core_gis", "store", "password", "lockout", "session", "mfa", "step_up_minutes",
           "invitation_hours", "reset", "ip_allowlist", "external_email_recipients", "two_person_admin_grants",
           "origin_check", "locked"}
    _check_keys("", raw, top)

    mode = (mode_override or raw.get("mode", "off"))
    if mode not in MODES:
        _fail("mode", f"must be one of {MODES}")

    s = _sub(raw, "store")
    _check_keys("store.", s, {"engine", "path"})
    engine = s.get("engine", "duckdb")
    if engine not in ("duckdb", "sqlite", "postgres"):
        _fail("store.engine", "must be 'duckdb', 'sqlite' or 'postgres'")
    path = s.get("path", "access/access.sqlite" if engine == "sqlite" else None)
    if path is not None and (not isinstance(path, str) or not path or path.startswith("/") or ".." in path.split("/")):
        _fail("store.path", "must be a relative path inside the Customer Data Home (no leading '/' or '..')")
    if engine == "sqlite" and path is None:
        path = "access/access.sqlite"
    store = StoreConfig(engine, path)

    p = _sub(raw, "password")
    _check_keys("password.", p, {"min_length", "max_length", "history", "max_age_days", "blocklist"})
    min_len = _num("password.min_length", p.get("min_length", 12), lo=10, hi=128, integer=True)
    max_len = _num("password.max_length", p.get("max_length", 128), lo=min_len, hi=1024, integer=True)
    password = PasswordPolicy(
        min_len, max_len,
        _num("password.history", p.get("history", 5), lo=0, hi=24, integer=True),
        _num("password.max_age_days", p.get("max_age_days"), lo=1, hi=3650, integer=True, nullable=True),
        _bool("password.blocklist", p.get("blocklist", True)),
    )

    l = _sub(raw, "lockout")
    _check_keys("lockout.", l, {"max_failures", "window_minutes", "base_lock_minutes", "max_lock_minutes", "ip_max_failures"})
    base = _num("lockout.base_lock_minutes", l.get("base_lock_minutes", 5), lo=1, hi=1440, integer=True)
    lockout = LockoutPolicy(
        _num("lockout.max_failures", l.get("max_failures", 5), lo=3, hi=50, integer=True),
        _num("lockout.window_minutes", l.get("window_minutes", 15), lo=1, hi=1440, integer=True),
        base,
        _num("lockout.max_lock_minutes", l.get("max_lock_minutes", 240), lo=base, hi=10080, integer=True),
        _num("lockout.ip_max_failures", l.get("ip_max_failures", 30), lo=5, hi=1000, integer=True),
    )

    se = _sub(raw, "session")
    _check_keys("session.", se, {"idle_hours", "absolute_days", "max_concurrent", "bind_ip_subnet"})
    idle = _num("session.idle_hours", se.get("idle_hours", 12), lo=0.1, hi=720)
    absolute = _num("session.absolute_days", se.get("absolute_days", 7), lo=0.05, hi=90)
    if idle > absolute * 24:
        _fail("session.idle_hours", "cannot exceed session.absolute_days")
    session = SessionPolicy(
        idle, absolute,
        _num("session.max_concurrent", se.get("max_concurrent"), lo=1, hi=100, integer=True, nullable=True),
        _bool("session.bind_ip_subnet", se.get("bind_ip_subnet", False)),
    )

    # Two-step sign-in no longer exists. An old settings file may still carry an "mfa" block: it is accepted and ignored.

    r = _sub(raw, "reset")
    _check_keys("reset.", r, {"self_service", "minutes"})
    reset = ResetPolicy(_bool("reset.self_service", r.get("self_service", False)),
                        _num("reset.minutes", r.get("minutes", 30), lo=5, hi=1440, integer=True))

    allow = raw.get("ip_allowlist", [])
    if not isinstance(allow, list):
        _fail("ip_allowlist", "expected a list of CIDR strings")
    for cidr in allow:
        try:
            ipaddress.ip_network(cidr, strict=False)
        except (ValueError, TypeError):
            _fail("ip_allowlist", f"invalid CIDR {cidr!r}")

    origin = raw.get("origin_check", "warn")
    if origin not in ORIGIN_CHECKS:
        _fail("origin_check", f"must be one of {ORIGIN_CHECKS}")
    locked = raw.get("locked", [])
    if not isinstance(locked, list) or not all(isinstance(x, str) for x in locked):
        _fail("locked", "expected a list of setting names")

    return AccessSettings(
        mode=mode,
        protect_core_gis=_bool("protect_core_gis", raw.get("protect_core_gis", True)),
        store=store, password=password, lockout=lockout, session=session,
        step_up_minutes=_num("step_up_minutes", raw.get("step_up_minutes", 10), lo=0, hi=240, integer=True),   # 0 = never ask again for admin actions
       
        invitation_hours=_num("invitation_hours", raw.get("invitation_hours", 72), lo=1, hi=720, integer=True),
        reset=reset, ip_allowlist=tuple(allow),
        external_email_recipients=_bool("external_email_recipients", raw.get("external_email_recipients", True)),
        two_person_admin_grants=_bool("two_person_admin_grants", raw.get("two_person_admin_grants", False)),
        origin_check=origin, locked=tuple(locked),
    )
