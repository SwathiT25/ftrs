"""The ONLY door to the public internet.

Every request this service makes to a public site goes through `Egress`. It refuses a host that is not on the allow-list, refuses
redirects (a redirect could leave the list), caps the size of an answer, keeps a polite gap between two requests to one host, and retries
the answers that mean "later" (429, 5xx, timeouts) with a bounded back-off that honours `Retry-After`. Nothing else here opens a socket
to the outside, so the network around this container can be reduced to the same short host list.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx

from ..platform.errors import IngestionError

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class EgressDenied(IngestionError):
    """The request would leave the allow-list (or is not https)."""


class EgressFailed(IngestionError):
    """The site kept failing, or answered something this service refuses."""


class ResponseTooLarge(EgressFailed):
    """The answer is bigger than the allowed size. Not a site failure: the caller may decide to do without that one answer."""


class Egress:
    def __init__(self, allowed_hosts: "frozenset[str] | set[str]", user_agent: str, min_interval_s: float = 1.0,
                 max_response_bytes: int = 256 * 1024 * 1024, attempts: int = 5, backoff_base_s: float = 10.0, backoff_cap_s: float = 300.0,
                 timeout_s: float = 600.0, transport: "httpx.BaseTransport | None" = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 host_intervals: "dict[str, float] | None" = None):
        self.allowed = frozenset(h.lower() for h in allowed_hosts)
        self.min_interval, self.max_bytes, self.attempts = min_interval_s, max_response_bytes, attempts
        self.host_intervals = {k.lower(): v for k, v in (host_intervals or {}).items()}      # a host may be paced faster or slower than the default
        self.base, self.cap = backoff_base_s, backoff_cap_s
        self._sleep, self._clock = sleep, clock
        self._last: dict[str, float] = {}
        self._client = httpx.Client(timeout=timeout_s, follow_redirects=False, headers={"User-Agent": user_agent}, transport=transport)

    def check(self, url: str) -> str:
        u = urlparse(url)
        host = (u.hostname or "").lower()
        if host not in self.allowed:
            raise EgressDenied(f"host {host or url!r} is not on the egress allow-list")
        if u.scheme != "https" and not (u.scheme == "http" and host in self.allowed and self._plain_ok(host)):
            raise EgressDenied(f"only https is allowed for {host}")
        return host

    @staticmethod
    def _plain_ok(host: str) -> bool:
        # plain http only for an explicitly allowed non-public name (an internal mirror); never for the two public OSM hosts
        return host not in {"overpass-api.de", "api.openstreetmap.org"}

    def _pace(self, host: str) -> None:
        wait = self._last.get(host, -1e9) + self.host_intervals.get(host, self.min_interval) - self._clock()
        if wait > 0:
            self._sleep(wait)
        self._last[host] = self._clock()

    def request(self, method: str, url: str, max_bytes: Optional[int] = None, attempts: Optional[int] = None, **kw: Any) -> bytes:
        """`max_bytes` lowers the size limit for this one call (never raises it above the client's own). `attempts` lowers the tries for a call a person is waiting on."""
        host = self.check(url)
        limit = min(self.max_bytes, max_bytes) if max_bytes else self.max_bytes
        last: Optional[str] = None
        tries = min(self.attempts, attempts) if attempts else self.attempts
        for attempt in range(1, tries + 1):
            self._pace(host)
            delay = min(self.cap, self.base * 2 ** (attempt - 1))
            try:
                with self._client.stream(method, url, **kw) as r:
                    if r.is_redirect:
                        raise EgressFailed(f"{host} answered a redirect; refused")
                    if r.status_code in RETRY_STATUS:
                        last = f"HTTP {r.status_code}"
                        ra = r.headers.get("retry-after", "")
                        delay = min(self.cap, float(ra)) if ra.replace(".", "", 1).isdigit() else delay
                    elif r.status_code >= 400:
                        raise EgressFailed(f"{host} answered HTTP {r.status_code}")
                    else:
                        body = bytearray()
                        for chunk in r.iter_bytes():
                            body += chunk
                            if len(body) > limit:
                                raise ResponseTooLarge(f"{host} answer is larger than {limit} bytes; refused")
                        return bytes(body)
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {exc}"
            if attempt < tries:
                self._sleep(delay)
        raise EgressFailed(f"{host} kept failing ({last}) after {tries} tries")

    def post_any(self, urls: "list[str] | tuple[str, ...]", attempts: Optional[int] = None, **kw: Any) -> bytes:
        """POST to the first server of a list that answers. The public Overpass servers are often "at capacity": one try on each server in turn, and only the LAST server gets the full
        number of tries and back-off, so a busy first server costs a second, not a minute. A too-large answer is not a busy server and is raised at once."""
        last: Optional[Exception] = None
        for i, url in enumerate(urls):
            try:
                return self.request("POST", url, attempts=(attempts if i == len(urls) - 1 else 1), **kw)
            except ResponseTooLarge:
                raise
            except EgressFailed as exc:
                last = exc
        assert last is not None
        raise last

    def get(self, url: str, **kw: Any) -> bytes:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw: Any) -> bytes:
        return self.request("POST", url, **kw)
