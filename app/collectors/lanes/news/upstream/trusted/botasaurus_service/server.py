"""
botasaurus_service/server.py

Thin FastAPI wrapper around `botasaurus-driver`, following the exact same
shape as cloakbrowser_service/server.py (single dedicated worker thread
owns one persistent browser instance for the container's lifetime; every
call funneled through a queue since the underlying CDP driver, like
Playwright's sync API, is not meant to be driven from multiple threads at
once).

Exists specifically for mizzima.com / bdnews24.com (see
config/botasaurus_routed_domains.json) -- a real interactive Cloudflare
Turnstile challenge that curl_cffi, ExpressVPN, CloakBrowser, and
SeleniumBase UC Mode all failed to get past, but botasaurus-driver run
headful against a manually-started Xvfb virtual display (see Dockerfile --
no visible window, fully container-safe) got through cleanly 9/10 attempts
in testing (2026-08-25). Not a generic stealth-browser service like
CloakBrowser -- keep its domain list narrow and only add a new domain here
after confirming it actually needs this specific tool.
"""
import os
import queue
import threading
import time
import uuid
from collections import deque
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from botasaurus_driver import Driver

app = FastAPI(title="Botasaurus Fetch Service")

# If direct-connection fetches ever start failing in production (see
# CLAUDE.md's "botasaurus_service" section -- suspected cause: a
# datacenter-class deployment IP, untested as of 2026-08-25), set this to
# route through the existing `warp` container instead -- already confirmed
# working paired with this exact tool (3/4 in testing). No code change
# needed: just set BOTASAURUS_PROXY=socks5://warp:1080 (container name, if
# both are on the same docker-compose network) or
# socks5://host.docker.internal:1080 (from a standalone container reaching
# the host's published port) and restart this service.
_PROXY = os.environ.get("BOTASAURUS_PROXY") or None

HISTORY_MAXLEN = 200
_history = deque(maxlen=HISTORY_MAXLEN)
_history_lock = threading.Lock()

_job_queue = queue.Queue()
_driver: Optional[Driver] = None
_driver_launched_at = None


class FetchRequest(BaseModel):
    url: str
    wait_seconds: float = 5.0
    include_screenshot: bool = False
    include_html: bool = True


def _ensure_driver() -> Driver:
    global _driver, _driver_launched_at
    if _driver is None:
        _driver = Driver(headless=False, proxy=_PROXY)  # "headful" against the Xvfb display started in the Dockerfile CMD
        _driver_launched_at = time.time()
    return _driver


def _run_fetch(req: FetchRequest) -> dict:
    started = time.time()
    entry = {
        "id": str(uuid.uuid4()),
        "url": req.url,
        "started_at": started,
        "final_title": None,
        "content_length": None,
        "challenged": None,
        "html": None,
        "screenshot_base64": None,
        "raw_body": None,
        "error": None,
        "duration_ms": None,
    }
    try:
        driver = _ensure_driver()

        # `driver.page_html` (used below) is Chrome's post-render DOM, which
        # is unusable for JSON endpoints (a WordPress/Quintype adapter URL) --
        # confirmed live 2026-08-28 on mizzima.com's own /wp-json/wp/v2/posts:
        # Turnstile was bypassed cleanly (challenged=False) but Chrome's
        # native JSON viewer doesn't expose the raw payload as a plain
        # scrapable <pre> the way older Chrome did, so every attempt to
        # regex it back out of page_html failed. Capture the top-level
        # navigated document's own network response body directly via CDP
        # instead -- exactly what it actually is, regardless of how Chrome
        # chooses to render it. Registered before google_get() so the
        # navigation's own response fires while this handler is attached;
        # matches by URL rather than assuming "the first response" since a
        # redirect can produce more than one response before the real one.
        _captured_request_id = {}

        def _on_response(request_id, response, event):
            if response.url.rstrip("/") == req.url.rstrip("/"):
                _captured_request_id["id"] = request_id

        driver.after_response_received(_on_response)
        driver.google_get(req.url, bypass_cloudflare=True, timeout=45)
        time.sleep(max(0.0, req.wait_seconds))

        if _captured_request_id.get("id"):
            try:
                body_resp = driver.collect_response(_captured_request_id["id"])
                if body_resp and body_resp.content:
                    entry["raw_body"] = body_resp.content
            except Exception:
                pass  # fine -- page_html below is still a usable fallback for HTML pages

        if driver.is_bot_detected_by_cloudflare():
            try:
                driver.detect_and_bypass_cloudflare()
            except Exception:
                pass  # still recorded as challenged below if it didn't clear
            time.sleep(max(0.0, req.wait_seconds))

        entry["challenged"] = driver.is_bot_detected_by_cloudflare()
        entry["final_title"] = driver.title
        html = driver.page_html or ""
        entry["content_length"] = len(html)
        if req.include_html:
            entry["html"] = html
        if req.include_screenshot:
            import base64
            import os
            tmp_path = f"/tmp/{entry['id']}.png"
            driver.save_screenshot(tmp_path)
            if os.path.exists(tmp_path):
                with open(tmp_path, "rb") as fh:
                    entry["screenshot_base64"] = base64.b64encode(fh.read()).decode("ascii")
                os.remove(tmp_path)
    except Exception as e:
        entry["error"] = f"{type(e).__name__}: {e}"
    entry["duration_ms"] = round((time.time() - started) * 1000)
    return entry


def _worker_loop():
    while True:
        req, result_holder, done_event = _job_queue.get()
        try:
            result_holder["result"] = _run_fetch(req)
        except Exception as e:
            result_holder["result"] = {"error": f"worker crash: {type(e).__name__}: {e}"}
        finally:
            done_event.set()


_worker_thread = threading.Thread(target=_worker_loop, daemon=True)
_worker_thread.start()


@app.get("/health")
def health():
    return {
        "ok": True,
        "driver_launched": _driver is not None,
        "driver_uptime_seconds": (time.time() - _driver_launched_at) if _driver_launched_at else None,
        "history_count": len(_history),
    }


@app.post("/fetch")
def fetch(req: FetchRequest):
    result_holder = {}
    done_event = threading.Event()
    _job_queue.put((req, result_holder, done_event))
    if not done_event.wait(timeout=90):
        raise HTTPException(status_code=504, detail="fetch timed out")
    result = result_holder["result"]
    with _history_lock:
        _history.appendleft({k: v for k, v in result.items() if k not in ("html", "screenshot_base64", "raw_body")})
    return result


@app.get("/history")
def history(limit: int = 50):
    with _history_lock:
        return list(_history)[:limit]
