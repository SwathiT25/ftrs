"""
backend/botasaurus_routing.py

Domains that need to be fetched through the botasaurus_service container
(docker-compose.yml's `botasaurus` service) instead of any direct-connection
transport -- see config/botasaurus_routed_domains.json for the full
rationale and the list itself. Mirrors backend/warp_routing.py's shape
exactly, same reason: one cheap importable function instead of duplicating
the config-load + domain-match logic at every call site.
"""
import json
import os
from functools import lru_cache
from urllib.parse import urlparse

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "botasaurus_routed_domains.json")


@lru_cache(maxsize=1)
def _botasaurus_domains() -> frozenset:
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return frozenset(d.lower() for d in data.get("domains", []))
    except Exception:
        return frozenset()


def is_botasaurus_routed(url_or_domain: str) -> bool:
    """True if this URL's (or bare domain's) host is in the botasaurus-routed
    set. Matches the bare host and any subdomain of it, same convention as
    url_classifier.is_same_domain() / warp_routing.is_warp_routed()."""
    host = urlparse(url_or_domain).netloc.lower() or url_or_domain.lower()
    host = host.split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    domains = _botasaurus_domains()
    return host in domains or any(host.endswith("." + d) for d in domains)


@lru_cache(maxsize=1)
def _skip_discovery_domains() -> frozenset:
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return frozenset(d.lower() for d in data.get("skip_discovery_guesses", []))
    except Exception:
        return frozenset()


def skip_browser_for_discovery(url_or_domain: str) -> bool:
    """True if sitemap/feed discovery must not fall back to the browser for this host
    (see "skip_discovery_guesses" in config/botasaurus_routed_domains.json)."""
    host = urlparse(url_or_domain).netloc.lower() or url_or_domain.lower()
    host = host.split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    domains = _skip_discovery_domains()
    return host in domains or any(host.endswith("." + d) for d in domains)
