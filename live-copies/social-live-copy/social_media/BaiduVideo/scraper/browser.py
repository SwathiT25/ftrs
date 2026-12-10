"""Playwright driver for Haokan and the Baidu video tab (one persistent browser per worker).

Two extraction strategies are combined: the JSON the page itself fetches (has
timestamps) and the rendered DOM.  If Baidu changes its markup, tune JS_HAOKAN /
JS_BAIDU below; run with --debug to dump page HTML + screenshots into debug/.
"""
import logging
import random
import re
import time
from urllib.parse import quote

from scraper import settings as S
from scraper.parsing import items_from_dom, merge_items, walk_json

log = logging.getLogger("BaiduVideoScraper.worker")


class CaptchaError(Exception):
    pass


JS_HAOKAN = """
() => {
  const out = [], seen = new Set();
  document.querySelectorAll('a[href*="vid="]').forEach(a => {
    const href = a.href;
    if (seen.has(href)) return;
    seen.add(href);
    let card = a;
    for (let i = 0; i < 6; i++) {
      const p = card.parentElement;
      if (!p || p.innerText.length > 600) break;
      if (p.querySelectorAll('a[href*="vid="]').length > 1) break;
      card = p;
    }
    out.push({href, title: a.getAttribute('title') || '', text: (card.innerText || '').slice(0, 600)});
  });
  return out;
}
"""

JS_BAIDU = """
() => {
  const out = [], seen = new Set();
  const sel = '#content_left h3 a, .c-container h3 a, .video-title a, h3 a';
  document.querySelectorAll(sel).forEach(a => {
    const href = a.href;
    if (!href || seen.has(href)) return;
    const title = (a.innerText || a.getAttribute('title') || '').trim();
    if (title.length < 4) return;
    seen.add(href);
    const card = a.closest('.result, .c-container, [tpl]') || a.parentElement.parentElement;
    out.push({href, title, text: (card.innerText || '').slice(0, 600)});
  });
  return out;
}
"""


class Browser:
    def __init__(self, cfg, headless=True, debug=False, worker=0):
        self.cfg, self.headless, self.debug, self.worker = cfg, headless, debug, worker

    def __enter__(self):
        from playwright.sync_api import sync_playwright   # lazy: parsing tests need no browser
        prof = S.PROFILE_DIR if self.worker == 0 else S.PROFILE_DIR / f"w{self.worker}"
        prof.mkdir(parents=True, exist_ok=True)
        self.pw = sync_playwright().start()
        self.ctx = self.pw.chromium.launch_persistent_context(
            str(prof), headless=self.headless, locale="zh-CN", timezone_id="Asia/Shanghai",
            viewport={"width": 1366, "height": 900},
            args=["--disable-blink-features=AutomationControlled"])

        def _route(route):
            if route.request.resource_type in S.BLOCK_RESOURCES:
                route.abort()
            else:
                route.continue_()

        self.ctx.route("**/*", _route)   # skip images/media/fonts = much faster
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.set_default_timeout(self.cfg["PAGE_TIMEOUT_MS"])
        return self

    def __exit__(self, *exc):
        try:
            self.ctx.close()
        finally:
            self.pw.stop()

    # ---- helpers ----
    def _pause(self):
        time.sleep(random.uniform(*self.cfg["DELAY_RANGE"]))

    def _is_captcha(self):
        u = self.page.url.lower()
        if "wappass.baidu.com" in u or "captcha" in u or "verify" in u:
            return True
        try:
            return "安全验证" in self.page.title()
        except Exception:
            return False

    def _check_captcha(self):
        if not self._is_captcha():
            return
        if self.headless:
            raise CaptchaError("Baidu verification page (run with --headed to solve it by hand)")
        log.warning("Captcha shown - solve it in the browser window (waiting up to %ss)",
                    self.cfg["CAPTCHA_WAIT_SECONDS"])
        end = time.time() + self.cfg["CAPTCHA_WAIT_SECONDS"]
        while time.time() < end:
            time.sleep(2)
            if not self._is_captcha():
                return
        raise CaptchaError("captcha not solved in time")

    def _dump(self, tag, kw):
        """Debug dump. Never raises (screenshots can hang on font loading)."""
        if not self.debug:
            return
        try:
            S.DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^\w]+", "_", kw)[:40]
            base = S.DEBUG_DIR / f"{tag}_{slug}"
            base.with_suffix(".html").write_text(self.page.content(), encoding="utf-8")
            try:
                self.page.screenshot(path=str(base.with_suffix(".png")), timeout=5000,
                                     animations="disabled")
            except Exception as e:  # noqa: BLE001
                log.info("screenshot skipped (%s)", str(e).splitlines()[0])
        except Exception as e:  # noqa: BLE001
            log.warning("debug dump failed: %s", e)

    def _diag(self, tag, n_json, n_dom, n_items):
        try:
            title = self.page.title()
        except Exception:
            title = "?"
        log.info("%s diag: title=%r url=%s json_blobs=%d dom_links=%d items=%d",
                 tag, title, self.page.url[:90], n_json, n_dom, n_items)

    # ---- sources ----
    def search_haokan(self, kw):
        captured = []

        def on_resp(resp):
            try:
                if "json" in resp.headers.get("content-type", "") and "baidu" in resp.url:
                    captured.append(resp.json())
            except Exception:
                pass

        self.page.on("response", on_resp)
        try:
            self.page.goto(S.HAOKAN_SEARCH_URL.format(q=quote(kw)), wait_until="domcontentloaded")
            self.page.wait_for_timeout(self.cfg["SETTLE_MS"])
            self._check_captcha()
            for _ in range(self.cfg["HAOKAN_SCROLLS"]):
                self.page.mouse.wheel(0, 3500)
                self.page.wait_for_timeout(self.cfg["SCROLL_WAIT_MS"])
            self._dump("haokan", kw)
            dom_rows = self.page.evaluate(JS_HAOKAN)
        finally:
            self.page.remove_listener("response", on_resp)

        items = []
        for blob in captured:
            walk_json(blob, items)
        items += items_from_dom(dom_rows)
        items = merge_items(items)           # JSON first -> its title/time win
        for it in items:
            it["source"] = "haokan"
        self._diag("haokan", len(captured), len(dom_rows), len(items))
        self._pause()
        return items

    def search_baidu_video(self, kw):
        items = []
        for p in range(self.cfg["BAIDU_PAGES"]):
            self.page.goto(S.BAIDU_VIDEO_URL.format(q=quote(kw), pn=p * 10), wait_until="domcontentloaded")
            self.page.wait_for_timeout(self.cfg["SETTLE_MS"])
            self._check_captcha()
            self._dump(f"baidu_p{p + 1}", kw)
            rows = self.page.evaluate(JS_BAIDU)
            items += items_from_dom(rows)
            self._diag(f"baidu p{p + 1}", 0, len(rows), len(items))
            self._pause()
        items = merge_items(items)
        for it in items:
            it["source"] = "baidu_video"
        return items

    def search(self, source, kw):
        fn = self.search_haokan if source == "haokan" else self.search_baidu_video
        last = None
        for attempt in range(1 + self.cfg["RETRIES"]):
            try:
                return fn(kw)
            except CaptchaError:
                raise
            except Exception as e:  # noqa: BLE001  (includes Playwright timeouts)
                last = e
                log.warning("%s '%s' attempt %d failed: %s", source, kw, attempt + 1, e)
                time.sleep(3 * (attempt + 1))
        log.error("%s '%s' gave up: %s", source, kw, last)
        return []
