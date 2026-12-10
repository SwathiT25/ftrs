"""
sitemap_audit.py
Checks whether each source in config/urls.json has an extractable XML
sitemap or RSS/Atom feed, using the crawler's own discovery logic
(sitemap_discovery.py) so results reflect exactly what a real crawl would
find. For sources with neither, does one lightweight homepage GET to give a
concrete reason (blocked, no sitemap exists, TLS error, etc.) instead of a
bare failure.

Runs as a background thread; state is in-memory only (diagnostic tooling,
not app data) -- see the /api/sitemap-audit/* routes in main.py and the
frontend's Sitemap Audit view.
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

from backend.sitemap_discovery import discover_from_sitemap, discover_from_feeds
from backend.url_classifier import is_challenge_or_verification_page, classify_invalid_discovery_reason

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "urls.json")

# Kept modest rather than maximized: a prior manual audit found that running
# this at higher concurrency (10 workers, each spawning its own internal
# discovery thread pool) caused resource contention that produced false
# "no sitemap" negatives on sites that do have one. 4 was validated reliable.
_CONCURRENCY = 4

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; KeywordScout/2.0; +https://github.com/Viswajith06)",
}

_lock = threading.Lock()
_state = {
    "status": "idle",  # idle | running | done | error
    "started_at": None,
    "finished_at": None,
    "total": 0,
    "checked": 0,
    "results": [],
    "error": None,
}


def get_status() -> dict:
    with _lock:
        return dict(_state, results=list(_state["results"]))


def _quick_reason_probe(url: str) -> dict:
    """One lightweight homepage GET, used only when a site has neither a
    sitemap nor a feed, to give the UI a concrete reason instead of a bare
    'none'."""
    try:
        r = requests.get(url, headers=_HEADERS, timeout=(5, 8), allow_redirects=True)
        # Check body-based challenge markers before the generic status-code
        # classification -- a 403 that's actually a Cloudflare/captcha page
        # is a more specific (and more actionable) diagnosis than the
        # generic "access_denied" that classify_invalid_discovery_reason
        # would otherwise fall back to for any bare 403.
        reason = None
        if is_challenge_or_verification_page(r.text):
            reason = "cloudflare_challenge"
        if reason is None:
            reason = classify_invalid_discovery_reason(status_code=r.status_code)
        return {"homepage_status": r.status_code, "reason": reason}
    except requests.exceptions.SSLError:
        return {"homepage_status": None, "reason": "tls_error"}
    except requests.exceptions.ConnectionError:
        return {"homepage_status": None, "reason": "connection_error"}
    except Exception:
        return {"homepage_status": None, "reason": "other_error"}


def _check_one(entry: dict) -> dict:
    url = entry["url"]
    result = {
        "label": entry.get("label", url),
        "url": url,
        "group": entry.get("group", "general"),
        "outcome": "none",  # sitemap | feed | none
        "count": 0,
        "sample": [],
        "homepage_status": None,
        "reason": None,
    }
    try:
        sm_urls = discover_from_sitemap(url, max_urls=5)
    except Exception:
        sm_urls = []
    if sm_urls:
        result["outcome"] = "sitemap"
        result["count"] = len(sm_urls)
        result["sample"] = sm_urls[:3]
        return result

    try:
        feed_urls = discover_from_feeds(url, max_urls=5)
    except Exception:
        feed_urls = []
    if feed_urls:
        result["outcome"] = "feed"
        result["count"] = len(feed_urls)
        result["sample"] = feed_urls[:3]
        return result

    result.update(_quick_reason_probe(url))
    return result


def _run():
    try:
        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        sources = cfg.get("urls", [])
        with _lock:
            _state["total"] = len(sources)

        with ThreadPoolExecutor(max_workers=_CONCURRENCY) as ex:
            futures = {ex.submit(_check_one, entry): entry for entry in sources}
            for fut in as_completed(futures):
                entry = futures[fut]
                try:
                    r = fut.result()
                except Exception as e:
                    r = {
                        "label": entry.get("label", entry["url"]), "url": entry["url"],
                        "group": entry.get("group", "general"), "outcome": "none",
                        "count": 0, "sample": [], "homepage_status": None,
                        "reason": f"crashed: {e}",
                    }
                with _lock:
                    _state["results"].append(r)
                    _state["checked"] += 1
        with _lock:
            _state["status"] = "done"
            _state["finished_at"] = time.time()
    except Exception as e:
        with _lock:
            _state["status"] = "error"
            _state["error"] = str(e)
            _state["finished_at"] = time.time()


def start_audit() -> bool:
    """Starts a background audit run. Returns False if one is already running."""
    with _lock:
        if _state["status"] == "running":
            return False
        _state.update(status="running", started_at=time.time(), finished_at=None,
                       total=0, checked=0, results=[], error=None)
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return True
