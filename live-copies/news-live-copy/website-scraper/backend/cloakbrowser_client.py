"""
cloakbrowser_client.py
Thin HTTP client for the cloakbrowser_service container (see
cloakbrowser_service/ and docker-compose.yml) -- a stealth-Chromium fetcher
for sites that block the normal HTTP/Selenium crawl paths (Cloudflare
challenges, TLS fingerprint blocks, broken cert chains).

Not wired into the crawl pipeline itself yet -- this backs the "Stealth
Browser" inspector view (POST /api/cloakbrowser/fetch, GET
/api/cloakbrowser/history in main.py) used to manually test whether a given
source is reachable through it.
"""
import os
import threading
import requests

CLOAKBROWSER_SERVICE_URL = os.environ.get("CLOAKBROWSER_SERVICE_URL", "http://localhost:8801")

# cloakbrowser_service runs a single Playwright browser behind one worker
# thread (see cloakbrowser_service/server.py) -- it can only ever run one
# /fetch at a time no matter how many HTTP requests arrive. Without a
# client-side gate, concurrent crawl threads (multi-level discovery's own
# frontier concurrency, plus the thin-content retry in queue_manager.py)
# each fire a /fetch and each block for the server's full 90s wait_timeout
# before 504ing -- live-caught via a burst of ~45 near-simultaneous 504s in
# the container's logs during a verify_all_sites.py run, which starved
# nepjol.info/mod.gov.np's crawl threads long enough to hit the per-domain
# timeout with zero articles (both are CLOAKBROWSER_SEED_DOMAINS members
# with a lot of thin pages). Bound to 1 in-flight request; anything else
# fails fast instead of piling into a queue it can't drain in time.
_FETCH_SEMAPHORE = threading.Semaphore(1)
_BUSY_ACQUIRE_TIMEOUT = 2.0


def fetch(url: str, wait_seconds: float = 5.0, include_screenshot: bool = False,
          include_html: bool = False, max_links: int = 100,
          capture_api_responses: bool = False, try_click_turnstile: bool = False,
          busy_timeout: float = _BUSY_ACQUIRE_TIMEOUT) -> dict:
    """`busy_timeout` overrides how long to wait for the shared browser
    session before giving up. The default (2s, fail-fast) is right for
    speculative retries where losing the race just means falling back to
    what was already fetched. PDF OCR discovery (backend/pdf_ocr.py) passes
    a much longer value instead -- multiple concurrent crawl threads on a
    PDF-heavy domain legitimately need to queue for their turn one at a
    time rather than only the first one ever getting checked, and the
    caller's own watchdog budget for these domains was extended accordingly
    (see PDF_OCR_DOMAINS in queue_manager.py)."""
    if not _FETCH_SEMAPHORE.acquire(timeout=busy_timeout):
        raise RuntimeError("CloakBrowser is busy with another fetch -- skipping rather than queueing")
    try:
        resp = requests.post(
            f"{CLOAKBROWSER_SERVICE_URL}/fetch",
            json={
                "url": url,
                "wait_seconds": wait_seconds,
                "include_screenshot": include_screenshot,
                "include_html": include_html,
                "max_links": max_links,
                "capture_api_responses": capture_api_responses,
                "try_click_turnstile": try_click_turnstile,
            },
            timeout=100,
        )
        resp.raise_for_status()
        return resp.json()
    finally:
        _FETCH_SEMAPHORE.release()


def get_history(limit: int = 50) -> list:
    resp = requests.get(f"{CLOAKBROWSER_SERVICE_URL}/history", params={"limit": limit}, timeout=15)
    resp.raise_for_status()
    return resp.json()


def get_history_detail(entry_id: str) -> dict:
    resp = requests.get(f"{CLOAKBROWSER_SERVICE_URL}/history/{entry_id}", timeout=15)
    resp.raise_for_status()
    return resp.json()


def health() -> dict:
    resp = requests.get(f"{CLOAKBROWSER_SERVICE_URL}/health", timeout=10)
    resp.raise_for_status()
    return resp.json()
