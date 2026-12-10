"""Login throttling: slow down password guessing without letting an attacker lock a victim out.

Pure stdlib and in-process (the unified app runs a single worker). Three independent counters over a sliding window:

* ``(username, ip)``  - a few attempts per person per address; the normal brake on guessing one account,
* ``ip``              - many accounts from one address (credential stuffing),
* ``username``        - a much higher ceiling across all addresses (distributed guessing), deliberately far above the
                        per-address limit so a stranger cannot lock the real owner out with a handful of requests.

A successful login clears that person's ``(username, ip)`` counter. The tables are bounded and pruned.
"""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, Optional, Tuple


class Throttled(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("too many failed sign-in attempts")
        self.retry_after = max(1, int(retry_after))


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


class LoginThrottle:
    def __init__(
        self,
        *,
        per_user_ip: int | None = None,
        per_ip: int | None = None,
        per_user: int | None = None,
        window_seconds: int | None = None,
        max_keys: int = 20_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_user_ip = per_user_ip or _int_env("AUTH_LOGIN_MAX_FAILS_PER_USER_IP", 6)
        self.per_ip = per_ip or _int_env("AUTH_LOGIN_MAX_FAILS_PER_IP", 40)
        self.per_user = per_user or _int_env("AUTH_LOGIN_MAX_FAILS_PER_USER", 60)
        self.window = window_seconds or _int_env("AUTH_LOGIN_WINDOW_SECONDS", 900)
        self.max_keys = max_keys
        self._clock = clock
        self._lock = threading.Lock()
        self._events: Dict[Tuple[str, ...], Deque[float]] = {}

    @staticmethod
    def normalise(username: str) -> str:
        return (username or "").strip().lower()[:200]

    def _keys(self, username: str, ip: str) -> Tuple[Tuple[Tuple[str, ...], int], ...]:
        user = self.normalise(username)
        return (
            (("ui", user, ip), self.per_user_ip),
            (("ip", ip), self.per_ip),
            (("u", user), self.per_user),
        )

    def _live(self, key: Tuple[str, ...], now: float) -> Deque[float]:
        events = self._events.get(key)
        if events is None:
            return deque()
        cutoff = now - self.window
        while events and events[0] <= cutoff:
            events.popleft()
        if not events:
            self._events.pop(key, None)
        return events

    def check(self, username: str, ip: str) -> None:
        """Raise :class:`Throttled` when this attempt must be refused (before any password work is done)."""
        now = self._clock()
        with self._lock:
            worst = 0.0
            for key, limit in self._keys(username, ip):
                events = self._live(key, now)
                if len(events) >= limit:
                    worst = max(worst, events[0] + self.window - now)
            if worst > 0:
                raise Throttled(int(worst) + 1)

    def failure(self, username: str, ip: str) -> None:
        now = self._clock()
        with self._lock:
            if len(self._events) > self.max_keys:
                self._prune(now)
            for key, _limit in self._keys(username, ip):
                self._events.setdefault(key, deque()).append(now)

    def success(self, username: str, ip: str) -> None:
        with self._lock:
            self._events.pop(("ui", self.normalise(username), ip), None)

    def _prune(self, now: float) -> None:
        cutoff = now - self.window
        for key in [k for k, v in self._events.items() if not v or v[-1] <= cutoff]:
            self._events.pop(key, None)
        if len(self._events) > self.max_keys:          # still too many: drop the oldest half
            for key in sorted(self._events, key=lambda k: self._events[k][-1])[: len(self._events) // 2]:
                self._events.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


# The proxy that may set X-Real-IP lives on an internal address. Python's ``is_private`` also covers documentation and other
# special-use ranges, which is too broad for a trust decision, so the trusted networks are listed explicitly.
_DEFAULT_PROXY_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fc00::/7")


def _proxy_networks():
    raw = os.environ.get("AUTH_TRUSTED_PROXY_CIDRS", "").strip()
    cidrs = [c.strip() for c in raw.split(",") if c.strip()] or list(_DEFAULT_PROXY_NETWORKS)
    networks = []
    for cidr in cidrs:
        try:
            networks.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
    return networks


def _is_trusted_proxy(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in _proxy_networks())


def client_ip(peer_host: Optional[str], real_ip_header: str = "") -> str:
    """The caller's address. ``X-Real-IP`` is trusted only when the connection comes from our own proxy (an internal
    address): nginx overwrites that header, whereas ``X-Forwarded-For`` keeps whatever the client sent."""
    peer = (peer_host or "").strip()
    if peer and _is_trusted_proxy(peer):
        candidate = (real_ip_header or "").strip()
        if candidate:
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                pass
    return peer or "unknown"


login_throttle = LoginThrottle()
