"""
cloakbrowser_service/server.py
Thin FastAPI wrapper around the `cloakbrowser` stealth-Chromium package
(https://github.com/CloakHQ/CloakBrowser), for fetching sites that block
KeywordScout's normal HTTP/Selenium crawl paths (Cloudflare challenges, TLS
fingerprint blocks, broken cert chains -- see the sitemap-reachability audit
that motivated this).

Runs a single dedicated worker thread that owns the one Playwright-sync
browser instance for the process lifetime (Playwright's sync API is not
thread-safe, so all browser calls are funneled through one thread via a
queue) and lazily launches the browser on first use.

Every fetch is recorded in an in-memory ring buffer so the inspection UI
(KeywordScout's "Stealth Browser" view) can show recent attempts without a
database.
"""
import base64
import queue
import threading
import time
import uuid
from collections import deque
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from cloakbrowser import launch
from url_classifier import is_challenge_or_verification_page

app = FastAPI(title="CloakBrowser Inspector Service")

HISTORY_MAXLEN = 200
_history = deque(maxlen=HISTORY_MAXLEN)
_history_lock = threading.Lock()

_job_queue = queue.Queue()
_browser = None
_browser_launched_at = None


class FetchRequest(BaseModel):
    url: str
    wait_seconds: float = 5.0
    include_screenshot: bool = False
    include_html: bool = False
    max_links: int = 100
    capture_api_responses: bool = False
    try_click_turnstile: bool = False


def _ensure_browser():
    global _browser, _browser_launched_at
    if _browser is None:
        _browser = launch(headless=False, humanize=True)
        _browser_launched_at = time.time()
    return _browser


def _run_fetch(req: FetchRequest) -> dict:
    started = time.time()
    entry = {
        "id": str(uuid.uuid4()),
        "url": req.url,
        "started_at": started,
        "status_code": None,
        "final_url": None,
        "title": None,
        "content_length": None,
        "num_links": None,
        "sample_links": [],
        "challenged": None,
        "screenshot_base64": None,
        "html": None,
        "error": None,
        "duration_ms": None,
        "api_responses": [],
        "turnstile_click_attempted": None,
        "turnstile_click_error": None,
    }
    try:
        browser = _ensure_browser()
        page = browser.new_page()
        try:
            # Client-side-rendered SPAs (Next.js etc.) often hold their real
            # content only in JS state, populated via a fetch/XHR call to a
            # backend API -- the static HTML/links never mention it at all.
            # Capturing every JSON response during the page's load window
            # surfaces that API's URL and payload without needing to
            # reverse-engineer minified bundle JS by hand. Confirmed useful
            # on presidentsoffice.gov.lk: its /news/ listing renders article
            # cards as onClick-only <button> elements with no href and no
            # slug anywhere in the DOM -- the article list (with real
            # slugs/dates) only exists in whatever JSON this captures.
            if req.capture_api_responses:
                def _on_response(response):
                    try:
                        ct = response.headers.get("content-type", "")
                        if "application/json" not in ct:
                            return
                        entry["api_responses"].append({
                            "url": response.url,
                            "status": response.status,
                            "body": response.text()[:20000],
                        })
                    except Exception:
                        pass
                page.on("response", _on_response)

            resp = page.goto(req.url, timeout=45000, wait_until="domcontentloaded")

            if req.try_click_turnstile:
                # Cloudflare Turnstile's explicit "Verify you are human"
                # checkbox (as opposed to its invisible/non-interactive mode)
                # is shown specifically when it doesn't trust the browser's
                # own signals enough to auto-pass -- a scripted click on it
                # is exactly the kind of low-entropy, unnaturally-precise
                # interaction Turnstile is designed to catch, so this is a
                # long shot, not an expected fix. Tried anyway since it's
                # free to attempt: locate the checkbox inside Turnstile's
                # iframe and click it once real content has a chance to
                # settle.
                try:
                    time.sleep(8.0)  # the challenge iframe is injected by JS, not present at domcontentloaded
                    clicked = False
                    for frame in page.frames:
                        if "challenges.cloudflare.com" not in (frame.url or ""):
                            continue
                        try:
                            frame.locator("input[type='checkbox']").first.click(timeout=5000)
                            clicked = True
                            break
                        except Exception:
                            try:
                                box = frame.locator("body").bounding_box()
                                if box:
                                    page.mouse.click(box["x"] + 30, box["y"] + box["height"] / 2)
                                    clicked = True
                                    break
                            except Exception:
                                continue
                    entry["turnstile_click_attempted"] = clicked
                    if not clicked:
                        entry["turnstile_click_error"] = f"no matching frame among {len(page.frames)} frames"
                except Exception as click_exc:
                    entry["turnstile_click_attempted"] = False
                    entry["turnstile_click_error"] = f"{type(click_exc).__name__}: {click_exc}"

            time.sleep(max(0.0, req.wait_seconds))
            entry["status_code"] = resp.status if resp else None
            entry["final_url"] = page.url
            entry["title"] = page.title()
            content = page.content()
            entry["content_length"] = len(content)
            entry["challenged"] = is_challenge_or_verification_page(content)
            if req.include_html:
                entry["html"] = content
            links = page.eval_on_selector_all(
                "a[href]", "els => els.map(e => e.href)"
            )
            entry["sample_links"] = links[: req.max_links]
            entry["num_links"] = len(links)
            if req.include_screenshot:
                png_bytes = page.screenshot()
                entry["screenshot_base64"] = base64.b64encode(png_bytes).decode("ascii")
        finally:
            page.close()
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
        "browser_launched": _browser is not None,
        "browser_uptime_seconds": (time.time() - _browser_launched_at) if _browser_launched_at else None,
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
        _history.appendleft(result)
    return result


@app.get("/history")
def history(limit: int = 50):
    with _history_lock:
        items = list(_history)[:limit]
    # Trim screenshots/html from the list view -- fetch a single entry for that.
    return [{k: v for k, v in item.items() if k not in ("screenshot_base64", "html")} for item in items]


@app.get("/history/{entry_id}")
def history_detail(entry_id: str):
    with _history_lock:
        for item in _history:
            if item["id"] == entry_id:
                return item
    raise HTTPException(status_code=404, detail="not found")
