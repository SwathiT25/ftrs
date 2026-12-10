"""
backend/warp_routing.py

Domains that need to be routed through the Cloudflare WARP SOCKS5 proxy
(docker-compose.yml's `warp` service) instead of a direct connection --
see config/warp_routed_domains.json for the full rationale and the list
itself. Kept as a tiny standalone module (mirrors url_classifier.py's
is_chinese_url() pattern for the ExpressVPN-routed set) so every transport
call site (backend/adapters/transport.py, backend/crawler.py,
backend/sitemap_discovery.py) can import one cheap function instead of
duplicating the config-load + domain-match logic three times.
"""
import json
import os
from functools import lru_cache
from urllib.parse import urlparse

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "warp_routed_domains.json")

WARP_PROXIES = {
    "http": "socks5h://127.0.0.1:1080",
    "https": "socks5h://127.0.0.1:1080",
}


@lru_cache(maxsize=1)
def _warp_domains() -> frozenset:
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return frozenset(d.lower() for d in data.get("domains", []))
    except Exception:
        return frozenset()


def is_warp_routed(url_or_domain: str) -> bool:
    """True if this URL's (or bare domain's) host is in the WARP-routed
    set. Matches the bare host and any subdomain of it, same convention as
    url_classifier.is_same_domain()."""
    host = urlparse(url_or_domain).netloc.lower() or url_or_domain.lower()
    host = host.split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    domains = _warp_domains()
    return host in domains or any(host.endswith("." + d) for d in domains)
