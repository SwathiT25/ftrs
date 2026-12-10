"""Element driver (Playwright). Two modes:
  desktop=True : attach to a running Element Desktop (started with --remote-debugging-port)
                 and reuse its existing login.
  desktop=False: headless Element Web with a saved login profile (needs --login once).
No Matrix API, no tokens: it reads the rendered UI like a user would."""

import logging
import os
import re
import time
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
WEB_URL = os.getenv("ELEMENT_WEB_URL", "https://app.element.io").rstrip("/")
PROFILE_DIR = Path(os.getenv("ELEMENT_PROFILE_DIR", ROOT / "element_profile"))
CDP_URL = os.getenv("ELEMENT_CDP_URL", "http://127.0.0.1:9222")
log = logging.getLogger("element_web")

READ_JS = """
() => {
  const list = document.querySelector('.mx_RoomView_MessageList');
  if (!list) return [];
  const SEP = '.mx_DateSeparator, .mx_TimelineSeparator, [role="separator"]';
  const out = [];
  for (const li of list.children) {
    const tile = li.matches('.mx_EventTile') ? li : li.querySelector('.mx_EventTile');
    if (!tile) {
      const text = (li.innerText || '').trim().split('\\n')[0];
      if (text && (li.matches(SEP) || li.querySelector(SEP + ', h2, h3'))) {
        out.push({kind: 'date', text});
      }
      continue;
    }
    if (tile.classList.contains('mx_EventTile_info')) continue;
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

STATE_JS = """
() => {
  let el = document.querySelector('.mx_RoomView_MessageList');
  while (el && el !== document.body) {
    const s = getComputedStyle(el);
    if (/(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight) {
      const r = el.getBoundingClientRect();
      return {top: el.scrollTop, h: el.scrollHeight,
              x: r.left + r.width / 2, y: r.top + r.height / 2};
    }
    el = el.parentElement;
  }
  return null;
}
"""

# ---- room list (several Element versions: classic RoomTile, new room list, treeitems)
ROOM_SEL = (".mx_RoomTile, .mx_RoomListItemView, [role='treeitem'], "
            "[data-testid='room-list'] [role='option']")

TITLE_JS = """
const titleOf = el => {
  const t = el.querySelector('.mx_RoomTile_title, .mx_RoomListItemView_title, [class*="title" i]');
  const n = t ? t.innerText
            : (el.getAttribute('aria-label') || (el.innerText || '').split('\\n')[0]);
  return (n || '').trim();
};
"""

ROOMS_JS = ("() => {" + TITLE_JS + """
  const out = [];
  document.querySelectorAll("__SEL__").forEach(el => {
    const n = titleOf(el); if (n) out.push(n);
  });
  return out;
}""").replace("__SEL__", ROOM_SEL)

ROOMLIST_SCROLL_JS = """
(dir) => {
  const first = document.querySelector("__SEL__");
  if (!first) return false;
  let el = first.parentElement;
  while (el && el !== document.body) {
    const s = getComputedStyle(el);
    if (/(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight) {
      const before = el.scrollTop;
      el.scrollTop = dir === 'top' ? 0 : before + el.clientHeight * 0.8;
      return dir === 'top' ? true : el.scrollTop !== before;
    }
    el = el.parentElement;
  }
  return false;
}""".replace("__SEL__", ROOM_SEL)

CLICK_ROOM_JS = ("(name) => {" + TITLE_JS + """
  const el = Array.from(document.querySelectorAll("__SEL__")).find(e => titleOf(e) === name);
  if (!el) return false;
  el.scrollIntoView({block: 'center'});
  el.click();
  return true;
}""").replace("__SEL__", ROOM_SEL)


class ElementWeb:
    def __init__(self, headless=True, profile_dir=PROFILE_DIR, desktop=False, cdp_url=CDP_URL):
        self.headless = headless
        self.profile_dir = Path(profile_dir)
        self.desktop = desktop
        self.cdp_url = cdp_url
        self._pw = self._ctx = self._browser = self.page = None

    def start(self):
        self._pw = sync_playwright().start()
        if self.desktop:
            try:
                self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
            except Exception as exc:
                self._pw.stop()
                raise RuntimeError(
                    f"Cannot attach to Element Desktop at {self.cdp_url}. Quit Element fully "
                    "(tray icon > Quit) and start it with --remote-debugging-port=9222."
                ) from exc
            pages = [p for c in self._browser.contexts for p in c.pages]
            self.page = next((p for p in pages if p.url.startswith("vector://")),
                             pages[0] if pages else None)
            if self.page is None:
                raise RuntimeError("Element Desktop is running but exposes no window to attach to.")
            log.info("Attached to Element Desktop: %s", self.page.url)
            return self
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._ctx = self._pw.chromium.launch_persistent_context(
            str(self.profile_dir), headless=self.headless,
            viewport={"width": 1366, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        return self

    def close(self):
        """In desktop mode this only detaches; the Element app stays open."""
        try:
            if self._ctx:
                self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass

    def login_interactive(self):
        """Web mode only. Run once with --login (headed)."""
        if self.desktop:
            log.info("Desktop mode reuses your existing Element Desktop login; nothing to do.")
            return
        self.page.goto(f"{WEB_URL}/#/login")
        input("Log in to Element in the opened window, wait until rooms load, "
              "then press Enter here... ")

    def _logged_in(self):
        return not any(k in self.page.url for k in ("/login", "/welcome", "/register"))

    # ------------------------------------------------------------ rooms
    def list_rooms(self, max_steps=300):
        """Names of every room in the left room list (scrolls through virtualized lists)."""
        names = {}
        self.page.evaluate(ROOMLIST_SCROLL_JS, "top")
        time.sleep(0.5)
        for _ in range(max_steps):
            for n in self.page.evaluate(ROOMS_JS):
                names.setdefault(n, None)
            if not self.page.evaluate(ROOMLIST_SCROLL_JS, "down"):
                break
            time.sleep(0.4)
        self.page.evaluate(ROOMLIST_SCROLL_JS, "top")
        return list(names)

    def open_room_by_name(self, name, max_steps=300):
        """Click the room tile with this exact title. First match wins for duplicate names."""
        self.page.evaluate(ROOMLIST_SCROLL_JS, "top")
        time.sleep(0.4)
        for _ in range(max_steps):
            if self.page.evaluate(CLICK_ROOM_JS, name):
                time.sleep(1.5)
                return True
            if not self.page.evaluate(ROOMLIST_SCROLL_JS, "down"):
                break
            time.sleep(0.3)
        return False

    def current_ref(self):
        """!roomid:server or #alias:server of the room currently open (from the URL)."""
        m = re.search(r"#/room/([^?]+)", self.page.url)
        if not m:
            return None
        return urllib.parse.unquote(m.group(1)).split("/")[0]

    def goto_room(self, ref):
        """ref = !roomid:server or #alias:server."""
        if self.desktop:
            self.page.evaluate("ref => { window.location.hash = '#/room/' + ref; }", ref)
        else:
            self.page.goto(f"{WEB_URL}/#/room/{ref}")
        time.sleep(2)
        if not self._logged_in():
            raise RuntimeError("Element is not logged in.")
        self.page.wait_for_selector(".mx_RoomView_MessageList", timeout=60000)
        time.sleep(2)

    # ------------------------------------------------------------ timeline
    def read_timeline(self):
        return self.page.evaluate(READ_JS)

    def scroll_up(self):
        before = self.page.evaluate(STATE_JS)
        if before is None:
            return False
        self.page.mouse.move(before["x"], before["y"])
        self.page.mouse.wheel(0, -700)       # negative = up, towards older messages
        time.sleep(1.5)                      # let back-pagination load
        after = self.page.evaluate(STATE_JS) or before
        return after["top"] != before["top"] or after["h"] != before["h"]

    def dump(self, out_dir):
        out_dir = Path(out_dir)
        out_dir.mkdir(exist_ok=True)
        (out_dir / "element_dom.html").write_text(self.page.content(), encoding="utf-8")
        self.page.screenshot(path=str(out_dir / "element_dom.png"), full_page=False)
        log.info("DOM dump saved to %s", out_dir)