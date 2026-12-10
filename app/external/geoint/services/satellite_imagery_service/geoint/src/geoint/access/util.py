"""Small shared helpers (time, ids, client IP)."""
from __future__ import annotations

import ipaddress
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional

_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(_FMT)


def now_iso() -> str:
    return iso(utcnow())


def parse_iso(text: str) -> datetime:
    return datetime.strptime(text, _FMT).replace(tzinfo=timezone.utc)


def in_future(text: Optional[str], *, now: Optional[datetime] = None) -> bool:
    return bool(text) and parse_iso(text) > (now or utcnow())


def expired(text: Optional[str], *, now: Optional[datetime] = None) -> bool:
    return bool(text) and parse_iso(text) <= (now or utcnow())


def plus(dt: datetime, **kw: float) -> str:
    return iso(dt + timedelta(**kw))


def new_id() -> str:
    return uuid.uuid4().hex


def normalize_email(email: str) -> str:
    """The sign-in name, lower-cased. It is an e-mail address or a plain username (the column is still called ``email``)."""
    return (email or "").strip().lower()


_LOGIN_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
_LOGIN_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
LOGIN_RULE = "a username of 3 to 64 letters, digits, dots, dashes or underscores (or an e-mail address)"


def is_valid_login(value: str) -> bool:
    """A sign-in name is a username (``kavin_r``) or an e-mail address; people without an e-mail address can use a username."""
    v = normalize_email(value)
    return bool(_LOGIN_EMAIL.match(v) or _LOGIN_NAME.match(v))


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def parse_cidrs(cidrs: Iterable[str]):
    return [ipaddress.ip_network(c, strict=False) for c in cidrs]


def ip_in(ip: Optional[str], networks) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in networks)


def subnet_key(ip: Optional[str]) -> Optional[str]:
    """/24 for IPv4, /64 for IPv6 (used for optional session IP binding)."""
    if not ip:
        return None
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    prefix = 24 if addr.version == 4 else 64
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


_TRUSTED_DEFAULT = ["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"]


def client_ip(scope: Mapping[str, Any], trusted_proxies=None) -> Optional[str]:
    """The caller's IP. ``X-Forwarded-For`` is honoured only when the direct peer is a trusted proxy.

    nginx appends the real peer to the header, so the right-most address that is *not* itself a trusted
    proxy is the client; anything the client put to the left is attacker-controlled and ignored.
    """
    peer = (scope.get("client") or (None, None))[0]
    nets = trusted_proxies if trusted_proxies is not None else parse_cidrs(_TRUSTED_DEFAULT)
    if not peer or not ip_in(peer, nets):
        return peer
    xff = ""
    for k, v in scope.get("headers", []):
        if k == b"x-forwarded-for":
            xff = v.decode("latin-1")
            break
    hops = [h.strip() for h in xff.split(",") if h.strip()]
    for hop in reversed(hops):
        if not ip_in(hop, nets):
            try:
                ipaddress.ip_address(hop)
            except ValueError:
                continue
            return hop
    return peer
