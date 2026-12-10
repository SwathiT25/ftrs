"""
backend/vpn_proxy_routing.py

Per-domain routing through a country-specific VPN *proxy* (an HTTP proxy
exposed by a small VPN container, see docker-compose.yml's `vpn-taiwan` /
`vpn-srilanka` services, profile `vpn`).

Why a proxy and not a host-wide VPN: this server is shared with other
projects; switching the whole machine's IP would change their traffic too.
Why from the first request (unlike warp_routing.py, a post-403 fallback):
these domains block or time out *every* request from this server's IP
(taipeitimes.com: bare 403 even on robots.txt; energymin.gov.lk: connection
timeout), so there is nothing to "fall back" from.

Config: config/vpn_proxy_routed_domains.json
    {"enabled": false, "domains": {"taipeitimes.com": "http://127.0.0.1:8891"}}
Nothing is routed while "enabled" is false (the shipped default), so adding
this module changes no behaviour until the containers are up and verified.
The file is re-read when its mtime changes (no restart needed).
"""
import json
import os
import threading
from typing import Dict, Optional
from urllib.parse import urlparse

_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "config", "vpn_proxy_routed_domains.json"
)
_lock = threading.Lock()
_cache: Dict[str, object] = {"mtime": None, "enabled": False, "domains": {}}


def _load() -> None:
    try:
        mtime = os.stat(_CONFIG_PATH).st_mtime
    except OSError:
        with _lock:
            _cache.update(mtime=None, enabled=False, domains={})
        return
    if _cache["mtime"] == mtime:
        return
    with _lock:
        try:
            with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            domains = {
                str(k).lower().removeprefix("www."): str(v)
                for k, v in (data.get("domains") or {}).items()
                if v
            }
            _cache.update(mtime=mtime, enabled=bool(data.get("enabled")), domains=domains)
        except Exception:
            _cache.update(mtime=mtime, enabled=False, domains={})


def get_vpn_proxies(url_or_domain: str) -> Optional[Dict[str, str]]:
    """Returns a requests/curl_cffi-style ``proxies`` dict for this URL's host, or None.
    Matches the bare host and any subdomain of a configured domain."""
    _load()
    if not _cache["enabled"]:
        return None
    parsed = urlparse(url_or_domain)
    host = (parsed.netloc or url_or_domain).lower().split(":")[0]
    host = host.removeprefix("www.")
    domains: Dict[str, str] = _cache["domains"]  # type: ignore[assignment]
    for dom, proxy in domains.items():
        if host == dom or host.endswith("." + dom):
            return {"http": proxy, "https": proxy}
    return None
