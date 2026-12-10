"""Tiny local fetch service around botasaurus-driver (headful Chrome inside Xvfb) for fact-checker sites that reject plain HTTP clients.
Runs in ./bt_env (botasaurus-driver installed there), under `xvfb-run -a`. One browser, one request at a time, 127.0.0.1 only.
  GET /fetch?url=<url>&wait=<seconds>   -> {"status":200,"url":final_url,"html":"..."}   (JSON/XML responses come back as their text)
  GET /ping
Exits by itself after IDLE_EXIT seconds without requests (fc_collect side restarts it on demand: new_sites.bt_get)."""
import json
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from botasaurus_driver import Driver

import os
PORT = int(os.environ.get("FC_BT_PORT", "8802"))
IDLE_EXIT = 1800
lock = threading.Lock()
state = {"driver": None, "last": time.time()}


def driver():
    if state["driver"] is None:
        state["driver"] = Driver(headless=False)
    return state["driver"]


def fetch(url, wait, text=False):
    d = driver()
    d.get(url)
    time.sleep(wait)
    if text:  # sitemaps/XML: the browser renders them as a viewer page, so return the visible text (url<TAB>lastmod rows)
        return d.run_js("return document.body ? document.body.innerText : ''")
    html = d.page_html
    if html.startswith("<html") and "<pre" in html[:400] and ("{" in html[:600] or "<?xml" in html[:600]):  # raw JSON/XML shown by the browser
        try:
            html = d.run_js("return document.body.innerText")
        except Exception:
            pass
    if re.search(r"Just a moment|Checking your browser|Attention Required", html[:4000], re.I):  # challenge still showing: give it more time
        time.sleep(8)
        html = d.page_html
    return html


def collect(url, pat, until, max_scrolls):
    """Open a listing page and keep scrolling / clicking 'load more' until no new links (or the newest-dated link is older than `until`, YYYY-MM-DD,
    when the link itself carries a date). Returns the ordered, de-duplicated links matching regex `pat` (group 1)."""
    d = driver()
    d.get(url)
    time.sleep(6)
    seen, stale = {}, 0
    for i in range(max_scrolls):
        n0 = len(seen)
        for m in re.findall(pat, d.page_html):
            seen.setdefault(m, 1)
        if until:
            ds = [x for x in (re.search(r"20\d\d-\d\d-\d\d", k) for k in seen) if x]
            if ds and min(x.group(0) for x in ds) < until:
                break
        stale = stale + 1 if len(seen) == n0 else 0
        if stale >= 4:
            break
        try:
            d.run_js("""window.scrollTo(0, document.body.scrollHeight);
                const b=[...document.querySelectorAll('button,a')].find(e=>/load more|show more|more stories|more results|view more/i.test((e.innerText||'').trim()) && e.offsetParent);
                if(b) b.click();""")
        except Exception:
            pass
        time.sleep(2.5)
    return list(seen)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/ping":
            return self._send(200, {"ok": True})
        if u.path == "/collect" and "url" in q:
            with lock:
                state["last"] = time.time()
                try:
                    links = collect(q["url"][0], q["pat"][0], q.get("until", [""])[0], int(q.get("max", ["60"])[0]))
                    body = {"status": 200, "links": links}
                except Exception as e:
                    try:
                        state["driver"].close()
                    except Exception:
                        pass
                    state["driver"] = None
                    body = {"status": 599, "links": [], "error": f"{type(e).__name__}: {e}"[:300]}
                state["last"] = time.time()
            return self._send(200, body)
        if u.path != "/fetch" or "url" not in q:
            return self._send(404, {"error": "not found"})
        with lock:
            state["last"] = time.time()
            try:
                html = fetch(q["url"][0], float(q.get("wait", ["4"])[0]), q.get("text", ["0"])[0] == "1")
                body = {"status": 200, "url": q["url"][0], "html": html}
            except Exception as e:
                try:
                    state["driver"].close()
                except Exception:
                    pass
                state["driver"] = None  # next request starts a fresh browser
                body = {"status": 599, "url": q["url"][0], "html": "", "error": f"{type(e).__name__}: {e}"[:300]}
            state["last"] = time.time()
        self._send(200, body)

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def reaper():
    while True:
        time.sleep(60)
        if time.time() - state["last"] > IDLE_EXIT and not lock.locked():
            try:
                state["driver"] and state["driver"].close()
            finally:
                import os
                os._exit(0)


if __name__ == "__main__":
    threading.Thread(target=reaper, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
