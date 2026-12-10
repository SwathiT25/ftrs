"""Headless Element Web driver (Playwright, persistent login profile).
No Matrix API, no tokens: it reads the rendered timeline like a user would."""

import logging
import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
WEB_URL = os.getenv("ELEMENT_WEB_URL", "https://app.element.io").rstrip("/")
PROFILE_DIR = Path(os.getenv("ELEMENT_PROFILE_DIR", ROOT / "element_profile"))
log = logging.getLogger("element_web")

READ_JS = """
() => {
  const list = document.querySelector('.mx_RoomView_MessageList');
  if (!list) return [];
  const out = [];
  for (const li of list.children) {
    const sep = li.matches('.mx_DateSeparator') ? li : li.querySelector('.mx_DateSeparator');
    if (sep) {
      out.push({kind: 'date', text: (sep.innerText || '').trim().split('\\n')[0]});
      continue;
    }
    const tile = li.matches('.mx_EventTile') ? li : li.querySelector('.mx_EventTile');
    if (!tile || tile.classList.contains('mx_EventTile_info')) continue;
    const q = (s) => tile.querySelector(s);
    const bodyEl = q('.mx_EventTile_body') || q('.mx_MTextBody') || q('.mx_MFileBody');
    const classes = new Set(), labels = [];
    tile.querySelectorAll('*').forEach(e => {
      e.classList.forEach(c => classes.add(c.toLowerCase()));
      const a = e.getAttribute('aria-label'); if (a) labels.push(a);
    });
    const atts = [];
    tile.querySelectorAll('.mx_EventTile_body a[href], .mx_MFileBody a[href]').forEach(a => {
      const href = a.getAttribute('href') || '';
      if (!href || href.startsWith('blob:')) return;
      atts.push({name: (a.textContent || '').trim() || href, url: href});
    });
    out.push({
      kind: 'message',
      sender: (q('.mx_DisambiguatedProfile_displayName') || q('.mx_DisambiguatedProfile') || {}).innerText || null,
      body: bodyEl ? bodyEl.innerText.trim() : null,
      time_text: (q('.mx_MessageTimestamp') || {}).textContent || null,
      attachments: atts,
      control_classes: Array.from(classes),
      control_labels: labels,
    });
  }
  return out;
}
"""

SCROLL_JS = """
() => {
  const el = document.querySelector('.mx_RoomView_messagePanel')
          || document.querySelector('.mx_ScrollPanel');
  if (!el) return null;
  const before = {top: el.scrollTop, h: el.scrollHeight};
  el.scrollTop = Math.max(0, el.scrollTop - el.clientHeight * 0.8);
  return before;
}
"""
SCROLL_STATE_JS = """
() => {
  const el = document.querySelector('.mx_RoomView_messagePanel')
          || document.querySelector('.mx_ScrollPanel');
  return el ? {top: el.scrollTop, h: el.scrollHeight} : null;
}
"""


class ElementWeb:
    def __init__(self, headless=True, profile_dir=PROFILE_DIR):
        self.headless = headless
        self.profile_dir = Path(profile_dir)
        self._pw = self._ctx = self.page = None

    def start(self):
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            str(self.profile_dir), headless=self.headless,
            viewport={"width": 1366, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        return self

    def close(self):
        for obj, fn in ((self._ctx, "close"), (self._pw, "stop")):
            try:
                if obj:
                    getattr(obj, fn)()
            except Exception:
                pass

    def login_interactive(self):
        """Run once with --login (headed). Session is saved in the profile."""
        self.page.goto(f"{WEB_URL}/#/login")
        input("Log in to Element in the opened window, wait until rooms load, "
              "then press Enter here... ")

    def _logged_in(self):
        url = self.page.url
        return not any(k in url for k in ("/login", "/welcome", "/register"))

    def goto_room(self, ref):
        """ref = !roomid:server or #alias:server."""
        self.page.goto(f"{WEB_URL}/#/room/{ref}")
        time.sleep(2)
        if not self._logged_in():
            raise RuntimeError("Element session not logged in. Run once with --login.")
        self.page.wait_for_selector(".mx_RoomView_MessageList", timeout=60000)
        time.sleep(2)

    def read_timeline(self):
        return self.page.evaluate(READ_JS)

    def scroll_up(self):
        before = self.page.evaluate(SCROLL_JS)
        if before is None:
            return False
        time.sleep(1.5)                      # let back-pagination load
        after = self.page.evaluate(SCROLL_STATE_JS) or before
        return after["top"] != before["top"] or after["h"] != before["h"]

    def dump(self, out_dir):
        out_dir = Path(out_dir)
        out_dir.mkdir(exist_ok=True)
        (out_dir / "element_dom.html").write_text(self.page.content(), encoding="utf-8")
        self.page.screenshot(path=str(out_dir / "element_dom.png"), full_page=False)
        log.info("DOM dump saved to %s", out_dir)