"""
backend/site_policy.py

Dynamic per-site transport/rendering/tier policy loader backed by config/urls.json
(with mtime caching). Never hardcodes website names, domains, or IDs.
"""
import json
import os
import threading
from typing import Any, Dict, Optional

from backend.url_classifier import bare_domain

_URLS_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "urls.json",
)

_CACHE_LOCK = threading.Lock()
_CACHE_MTIME: float = -1.0
_CACHE_BY_DOMAIN: Dict[str, Dict[str, Any]] = {}


def _reload_if_needed() -> Dict[str, Dict[str, Any]]:
    global _CACHE_MTIME, _CACHE_BY_DOMAIN
    try:
        st = os.stat(_URLS_CONFIG_PATH)
        mtime = st.st_mtime
    except OSError:
        return _CACHE_BY_DOMAIN

    with _CACHE_LOCK:
        if mtime == _CACHE_MTIME and _CACHE_BY_DOMAIN:
            return _CACHE_BY_DOMAIN
        try:
            with open(_URLS_CONFIG_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            mapping: Dict[str, Dict[str, Any]] = {}
            for entry in data.get("urls", []):
                dom = bare_domain(entry.get("url") or "")
                if dom:
                    mapping[dom] = entry
            _CACHE_BY_DOMAIN = mapping
            _CACHE_MTIME = mtime
        except Exception:
            pass
        return _CACHE_BY_DOMAIN


def get_site_policy(url_or_domain: str) -> Dict[str, Any]:
    """Returns config/urls.json entry metadata for the matching bare domain (or {})."""
    dom = bare_domain(url_or_domain)
    if not dom:
        return {}
    mapping = _reload_if_needed()
    if dom in mapping:
        return mapping[dom]
    for cfg_dom, entry in mapping.items():
        if dom.endswith("." + cfg_dom):
            return entry
    return {}


def get_ssl_mode(url_or_domain: str) -> str:
    """Returns configured ssl_mode ('strict', 'relaxed', 'http1', 'http_fallback')."""
    pol = get_site_policy(url_or_domain)
    return (pol.get("ssl_mode") or "strict").strip().lower()


def get_render_mode(url_or_domain: str) -> str:
    """Returns configured render_mode ('http', 'playwright')."""
    pol = get_site_policy(url_or_domain)
    if pol.get("render_js") is True:
        return "playwright"
    return (pol.get("render_mode") or "http").strip().lower()


def get_network_flag(url_or_domain: str) -> Optional[str]:
    """Returns structured network_flag (e.g. 'GEO_BLOCKED_NO_VPN', 'DIRECT_OK')."""
    pol = get_site_policy(url_or_domain)
    val = pol.get("network_flag")
    return str(val).strip() if val else None


import threading
import os
from typing import Any, Dict, List, Optional
from bs4 import BeautifulSoup

_PLAYWRIGHT_SEM = threading.Semaphore(2)
_CHROME_CANDIDATES: List[str] = [
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
]


def get_access_status(url_or_domain: str) -> Optional[str]:
    """Returns structured access_status ('HEALTHY', 'CLEAN_EMPTY', 'BLOCKED', 'GEO_BLOCKED_NO_VPN', 'DEAD')."""
    pol = get_site_policy(url_or_domain)
    val = pol.get("access_status")
    return str(val).strip() if val else None


def looks_like_spa_empty_html(html: Optional[str]) -> bool:
    """True when static SSR HTTP returned an empty JS shell (<100 meaningful text chars)."""
    if not html or len(html) < 40:
        return False
    low = html[:12000].lower()
    has_spa_markers = any(
        m in low
        for m in ('id="root"', 'id="app"', "__next_data__", "enable javascript", "<app-root", "window.__nuxt__")
    )
    if not has_spa_markers:
        return False
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())
    return len(text) < 100


def fetch_rendered_html_playwright(url: str, timeout_ms: int = 18000, wait_ms: int = 2500) -> str:
    """Renders JS/SPA pages with headless Chromium bounded by a 2-slot semaphore."""
    from playwright.sync_api import sync_playwright

    exe = next((p for p in _CHROME_CANDIDATES if os.path.exists(p)), None)
    with _PLAYWRIGHT_SEM:
        with sync_playwright() as p:
            launch_kw: Dict[str, Any] = {
                "headless": True,
                "args": ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
            }
            if exe:
                launch_kw["executable_path"] = exe
            browser = p.chromium.launch(**launch_kw)
            try:
                ctx = browser.new_context(
                    ignore_https_errors=True,
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                    ),
                )
                page = ctx.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                if wait_ms > 0:
                    page.wait_for_timeout(wait_ms)
                return page.content()
            finally:
                browser.close()
