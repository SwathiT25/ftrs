"""Playwright layer.

collect_posts()       -> scroll a page/profile and return raw post articles (feed scan)
collect_post_detail() -> open ONE post permalink: full text, media, reaction split,
                         video files and every comment/reply with commenter details

Facebook's markup is obfuscated and changes often, so extraction relies on stable
semantic hooks (role="article", aria-labels, data-* attributes) and degrades to
null/empty values instead of guessing.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from extractor.comments import (
    COMMENT_EXTRACT_JS, EXPAND_COMMENTS_JS, SCROLL_COMMENTS_JS, SORT_ALL_JS, SORT_OPEN_JS, comment_key,
)
from extractor.downloader import FetchResult
from extractor import embedded, parser
from extractor.parser import extract_post_id, normalize_post_url, parse_page_stats, raw_key, resolve_published
from extractor.session import has_login_cookie, launch_context
from extractor.timeparse import parse_utc_cutoff

log = logging.getLogger("fbmonitor.browser")
IST = timezone(timedelta(hours=5, minutes=30))

# Runs inside the page. One plain object per top-level post article
# (falls back to <main> on reel/video pages that have no article element).
EXTRACT_JS = r"""
sourceUrl => {
  window.__fbmCounter = window.__fbmCounter || 0;

  const BLOCK = new Set(['DIV','P','LI','UL','OL','H1','H2','H3','H4','BLOCKQUOTE','SECTION','ARTICLE','PRE','TABLE','TR']);
  const nodeText = root => {          // innerText that ALSO keeps emoji (<img alt="😀">) and skips hidden nodes
    let out = '';
    const nl = () => { if (out && !out.endsWith('\n')) out += '\n'; };
    const walk = n => {
      if (n.nodeType === 3) { out += n.nodeValue; return; }
      if (n.nodeType !== 1) return;
      const tag = n.tagName;
      if (tag === 'SCRIPT' || tag === 'STYLE') return;
      if (tag === 'IMG') { out += n.getAttribute('alt') || ''; return; }
      if (tag === 'BR') { out += '\n'; return; }
      let hidden = false;
      try { const cs = getComputedStyle(n); hidden = cs.display === 'none' || cs.visibility === 'hidden'; } catch (e) {}
      if (hidden) return;
      const block = BLOCK.has(tag);
      if (block) nl();
      n.childNodes.forEach(walk);
      if (block) nl();
    };
    walk(root);
    return out.replace(/[ \t\u00a0]+\n/g, '\n').replace(/\n[ \t\u00a0]+/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
  };
  // Match actual post permalinks, not profile navigation such as /photos or
  // search navigation such as /search/videos/. Keep this aligned with
  // parser.is_post_url().
  const POST_RE = /\/posts\/[A-Za-z0-9_.-]+|\/videos\/(?:[^/]+\/)?\d+|\/reels?\/\d+|\/photos?\/[^?]*\/\d+|\/photo\/\?(?:[^#]*&)?(?:story_fbid|fbid)=|\/permalink\/\d+|\/share\/[pvr]\/[A-Za-z0-9]+|[?&](?:story_fbid|fbid|v)=|pfbid/i;
  const STRONG_POST_RE = /\/posts\/[A-Za-z0-9_.-]+|\/videos\/(?:[^/]+\/)?\d+|\/reels?\/\d+|\/permalink\/\d+|\/share\/[pvr]\/[A-Za-z0-9]+|pfbid/i;
  const MSG_SEL = '[data-ad-rendering-role="story_message"], [data-ad-comet-preview="message"], [data-ad-preview="message"]';
  const NESTED_OK = ':not([aria-label^="Comment"]):not([aria-label^="Reply"])';
  const decodeL = h => { try { const u = new URL(h);
      if (/(^|\.)l\.facebook\.com$/.test(u.hostname) && u.searchParams.get('u')) return u.searchParams.get('u'); } catch (e) {} return h; };
  const isFb = h => { try { return /(^|\.)(facebook|fb)\.com$|(^|\.)fb\.watch$/.test(new URL(h).hostname); } catch (e) { return false; } };
  let sourceId = null, sourceSlug = null;
  try {
    const su = new URL(sourceUrl || location.href);
    sourceId = su.searchParams.get('id');
    const parts = su.pathname.split('/').filter(Boolean);
    sourceSlug = parts.length && parts[0].toLowerCase() !== 'profile.php' ? parts[0].toLowerCase() : null;
  } catch (e) {}
  const belongsToSource = href => {
    try {
      const u = new URL(href, location.href);
      const pathParts = u.pathname.toLowerCase().split('/').filter(Boolean);
      return (sourceId && (u.searchParams.get('id') === sourceId || u.searchParams.get('profile_id') === sourceId)) ||
             (sourceSlug && u.hostname.endsWith('facebook.com') && pathParts.includes(sourceSlug));
    } catch (e) { return false; }
  };

  let roots = Array.from(document.querySelectorAll('[role="article"]')).filter(a => {
    const label = a.getAttribute('aria-label') || '';
    if (/^(comment|reply)/i.test(label)) return false;
    return !(a.parentElement && a.parentElement.closest('[role="article"]'));
  });
  // Facebook currently renders some profile feeds without role="article".
  // In that layout the message and its permalink share a small ordinary-div
  // wrapper. Discover those wrappers as a fallback, rather than treating the
  // empty shell article above as a post.
  const fallbackRoots = [];
  const fallbackSeen = new Set();
  // Profile feeds can mix /posts/... and /photo/?fbid=... links. Collect
  // both forms; choosing only the strong-link group drops photo-based feed
  // items whenever the page also contains one ordinary post permalink.
  const candidateLinks = Array.from(document.querySelectorAll('a[href]'))
    .filter(link => POST_RE.test(link.href) && !/\/login_alerts\//i.test(link.href));
  for (const link of candidateLinks) {
    let root = link.parentElement;
    while (root && root !== document.body && !root.querySelector(MSG_SEL)) root = root.parentElement;
    // The engagement footer can be a sibling of the message wrapper. Grow
    // only while the parent still belongs to this one post; stop before a
    // container that contains another post permalink.
    while (root && root.parentElement && root.parentElement !== document.body) {
      const parent = root.parentElement;
      const postLinks = Array.from(parent.querySelectorAll('a[href]'))
        // Count every supported post permalink here, including /photo/?fbid=.
        // Some pages use photo links for every feed item; counting only the
        // strong /posts form makes the fallback root swallow the whole feed.
        .filter(l => POST_RE.test(l.href));
      if (postLinks.length > 1) break;
      root = parent;
    }
    if (root && root !== document.body && !fallbackSeen.has(root)) {
      fallbackSeen.add(root);
      fallbackRoots.push(root);
    }
  }
  roots = roots.concat(fallbackRoots);
  let usingMain = false;
  if (!roots.length) { const m = document.querySelector('[role="main"]'); if (m) { roots = [m]; usingMain = true; } }

  // Facebook may render the timestamp abbr outside the wrapper that contains
  // the post message. Build a URL-keyed map from the smallest timestamp
  // container so extraction remains tied to the correct post.
  const globalTimeByPost = new Map();
  for (const ab of Array.from(document.querySelectorAll('abbr[aria-label], abbr'))) {
    const label = (ab.getAttribute('aria-label') || ab.innerText || '').trim();
    if (!label || !(/^(?:just now|now|today|yesterday)$/i.test(label) ||
      /\b(?:m|min|h|hr|d|day|days|w|week|weeks|mo|month|months)\b/i.test(label))) continue;
    let scope = ab.parentElement;
    while (scope && scope.parentElement && scope.parentElement !== document.body) {
      const parent = scope.parentElement;
      const count = Array.from(parent.querySelectorAll('a[href]')).filter(l => POST_RE.test(l.href)).length;
      if (count > 1) break;
      scope = parent;
    }
    if (!scope) continue;
    for (const link of Array.from(scope.querySelectorAll('a[href]')).filter(l => POST_RE.test(l.href))) {
      if (!globalTimeByPost.has(link.href)) globalTimeByPost.set(link.href, label);
    }
  }

  const out = [];
  for (const a of roots) {
    const isFallback = fallbackSeen.has(a);
    const own = usingMain ? (el => !el.closest('[role="article"]'))
      : isFallback ? (el => el === a || a.contains(el))
      : (el => el.closest('[role="article"]') === a);
    if (!a.dataset.fbmIdx) a.dataset.fbmIdx = String(++window.__fbmCounter);
    const idx = a.dataset.fbmIdx;

    // ---- text
    let text = '';
    let msgs = Array.from(a.querySelectorAll(MSG_SEL)).filter(own);
    msgs = msgs.filter(n => !msgs.some(o => o !== n && o.contains(n)));      // outermost node only
    if (msgs.length) {
      const seenTxt = new Set();
      text = msgs.map(n => nodeText(n))
                 .filter(t => t && !seenTxt.has(t) && seenTxt.add(t)).join('\n');   // each text once
    }
    if (!text) {
      let best = '';
      for (const d of a.querySelectorAll('div[dir="auto"]')) {
        if (!own(d)) continue;
        const t = nodeText(d);
        if (t.length > best.length) best = t;
      }
      text = best.length >= 15 ? best : '';
    }
    const messageLinks = [];
    msgs.forEach(m => m.querySelectorAll('a[href]').forEach(l =>
      messageLinks.push({ href: decodeL(l.href), text: (l.innerText || '').trim() })));

    // ---- permalink + timestamp anchor
    let tsAnchor = null, anyPost = null, fallbackTsAnchor = null;
    const TIME_LINK_RE = /^(?:just now|now|today|yesterday|\d+\s*(?:m|min|h|hr|d|day|w|wk|mo|y)(?:s| ago)?|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}(?:,?\s+\d{4})?|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:,?\s+\d{4})?|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*)(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?$/i;
    for (const l of a.querySelectorAll('a[href]')) {
      if (!own(l) || !POST_RE.test(l.href)) continue;
      if (!anyPost) anyPost = l;
      const t = (l.innerText || '').trim();
      // Keep a post anchor as a hover target even when its visible label is
      // not the timestamp. Facebook often reveals the full publication date
      // only after hovering this anchor.
      if (!fallbackTsAnchor && t.length <= 80) fallbackTsAnchor = l;
      if (t && TIME_LINK_RE.test(t)) { tsAnchor = l; break; }
    }
    tsAnchor = tsAnchor || fallbackTsAnchor;
    // A shared story often places the attachment author's /videos URL before
    // the profile's own permalink. Prefer the permalink belonging to the
    // configured source profile so URL, text, and engagement stay together.
    const sourcePost = Array.from(a.querySelectorAll('a[href]'))
      .find(l => own(l) && POST_RE.test(l.href) && belongsToSource(l.href));
    const linkEl = sourcePost || tsAnchor || anyPost;
    const globalTimestamp = linkEl ? globalTimeByPost.get(linkEl.href) : null;
    if (tsAnchor) tsAnchor.setAttribute('data-fbm-ts', idx);
    // Fallback roots can still be wider than one visual card. Anchor
    // timestamp discovery to the permalink's smallest ancestor that contains
    // only this post link; this excludes notification/sidebar dates and dates
    // from neighboring virtualized cards.
    let timestampScope = a;
    if (linkEl) {
      let candidate = linkEl.parentElement;
      while (candidate && candidate.parentElement && candidate.parentElement !== document.body) {
        const parent = candidate.parentElement;
        const count = Array.from(parent.querySelectorAll('a[href]')).filter(l => POST_RE.test(l.href)).length;
        if (count > 1) break;
        timestampScope = candidate;
        candidate = parent;
      }
    }
    // Facebook search cards often render the relative timestamp in a plain
    // <abbr> without data-utime. Select the element itself first, then use
    // data-utime only when it exists.
    // Search cards may place the timestamp node in a nested wrapper that is
    // not considered part of the card by the strict text/link ownership
    // predicate. The card root is already isolated; discover timestamp
    // elements across that root so aria-label="2 days ago" is retained.
    const abbr = Array.from(timestampScope.querySelectorAll('abbr')).find(el => {
      const value = (el.getAttribute('aria-label') || el.innerText || '').trim();
      return value && (TIME_LINK_RE.test(value) || /\b(?:m|min|h|hr|d|day|days|w|week|weeks|mo|month|months)\b/i.test(value));
    }) || Array.from(timestampScope.querySelectorAll('abbr')).find(own);
    const timeEl = Array.from(timestampScope.querySelectorAll('time[datetime], time')).find(el =>
      el.getAttribute('datetime') || el.getAttribute('aria-label') || el.innerText);
    let timestampEl = null;
    // Some search cards expose only visible text in an abbr/time element,
    // without data-utime or datetime. Preserve that text as the timestamp
    // fallback so the cutoff logic can still evaluate this specific card.
    const TIME_TEXT_RE = /^(?:about\s+)?(?:an?|one|two|three|\d+)\s*(?:m|min|mins|minutes|h|hr|hrs|hours|d|day|days|w|wk|wks|week|weeks|mo|mos|month|months)(?:\s+ago)?(?:\s*[·•].*)?$/i;
    const cardTimeLine = (a.innerText || '').split('\n')
      .map(s => s.trim()).find(s => TIME_TEXT_RE.test(s)) || null;
    const abbrText = abbr && (abbr.innerText || '').trim();
    const timeText = timeEl && (timeEl.innerText || '').trim();
    const timeAttrs = [];
    [abbr, timeEl].forEach(el => {
      if (!el) return;
      for (const name of ['title', 'aria-label', 'data-tooltip-content', 'data-utime', 'datetime']) {
        const value = (el.getAttribute(name) || '').trim();
        if (value) timeAttrs.push(value);
      }
    });
    // Depending on the current Facebook renderer, the timestamp may be a
    // nested span rather than abbr/time. Inspect only short, timestamp-shaped
    // leaf/label text; never accept a generic image-description string.
    for (const el of Array.from(timestampScope.querySelectorAll('span, abbr, time, [title], [aria-label]'))) {
      const values = [el.getAttribute('title'), el.getAttribute('aria-label'),
                      el.getAttribute('data-tooltip-content'), (el.innerText || '').trim(),
                      (el.textContent || '').trim()];
      for (const value of values) {
        if (value && value.length <= 120) {
          timeAttrs.push(value);
          if (!timestampEl && (TIME_TEXT_RE.test(value) || TIME_LINK_RE.test(value) ||
              /^\d{4}-\d{2}-\d{2}/.test(value) || /^\d{1,2}[./-]\d{1,2}[./-]\d{4}/.test(value)))
            timestampEl = el;
        }
      }
    }
    if (timestampEl) timestampEl.setAttribute('data-fbm-ts', idx);
    const visibleTime = globalTimestamp || timeAttrs.find(value => TIME_TEXT_RE.test(value) ||
      TIME_LINK_RE.test(value) ||
      /^\d{4}-\d{2}-\d{2}/.test(value) || /^\d{1,2}[./-]\d{1,2}[./-]\d{4}/.test(value)) ||
      (abbrText && TIME_TEXT_RE.test(abbrText) ? abbrText : null) ||
      (timeText && TIME_TEXT_RE.test(timeText) ? timeText : null) || cardTimeLine;
    const inlineTime = visibleTime;

    // ---- author header
    let authorA = null;
    for (const l of a.querySelectorAll('h2 a[href], h3 a[href], h4 a[href], strong a[href]'))
      if (own(l) && (l.innerText || '').trim()) { authorA = l; break; }
    const avatarEl = Array.from(a.querySelectorAll('svg image')).find(own);
    const author = {
      name: authorA ? (authorA.innerText || '').trim().split('\n')[0] : null,
      href: authorA ? authorA.href : null,
      avatar: avatarEl ? (avatarEl.getAttributeNS('http://www.w3.org/1999/xlink', 'href') || avatarEl.getAttribute('href')) : null,
      verified: !!Array.from(a.querySelectorAll('[aria-label="Verified account"]')).find(own)
    };

    // ---- media
    const images = Array.from(a.querySelectorAll('img')).filter(i =>
      own(i) && /^https?:/.test(i.src) && Math.max(i.naturalWidth || 0, i.width || 0) >= 200
    ).map(i => ({ src: i.src, alt: i.alt || '', w: Math.max(i.naturalWidth || 0, i.width || 0) }));
    const videos = Array.from(a.querySelectorAll('video')).filter(own)
      .map(v => ({ src: /^https?:/.test(v.src || '') ? v.src : null, poster: v.poster || null }));
    let moreImages = 0;
    for (const e of a.querySelectorAll('div, span')) {
      if (!own(e) || e.children.length) continue;
      const m = /^\+\s*(\d+)$/.exec((e.innerText || '').trim());
      if (m) { moreImages = parseInt(m[1], 10); break; }
    }

    // ---- attachments: link card, event, shared post
    let externalCard = null;
    for (const l of a.querySelectorAll('a[href]')) {
      if (!own(l) || msgs.some(m => m.contains(l))) continue;
      const h = decodeL(l.href);
      if (!/^https?:/.test(h) || isFb(h)) continue;
      const t = (l.innerText || '').trim();
      if (!t) continue;
      externalCard = { href: h, title: t.split('\n')[0].slice(0, 300) }; break;
    }
    let eventLink = null;
    for (const l of a.querySelectorAll('a[href*="/events/"]'))
      if (own(l) && /\/events\/\d+/.test(l.href)) { eventLink = { href: l.href, text: (l.innerText || '').trim() }; break; }
    let sharedPost = null;
    const nested = a.querySelector('[role="article"]' + NESTED_OK);
    if (nested && !usingMain) {
      const pl = Array.from(nested.querySelectorAll('a[href]')).find(l => POST_RE.test(l.href));
      const na = nested.querySelector('h2 a, h3 a, h4 a, strong a');
      const nm = nested.querySelector(MSG_SEL);
      sharedPost = { href: pl ? pl.href : null, authorName: na ? (na.innerText || '').trim() : null,
                     text: nm ? (nm.innerText || '').trim() : '' };
    }

    out.push({
      idx, text, messageLinks,
      postLink: linkEl ? linkEl.href : null,
      // A post permalink is a useful fallback anchor, but it is not itself
      // timestamp evidence when Facebook leaves its label empty or replaces
      // it with the author name. Never let that fallback hide a real visible
      // abbr/time/card timestamp.
      tsText: (visibleTime || ((tsAnchor && TIME_LINK_RE.test((tsAnchor.innerText || '').trim()))
        ? (tsAnchor.innerText || '').trim() : null)),
      timestampSource: abbr ? 'abbr' : (timeEl ? 'time' : (inlineTime ? 'card-text' : (tsAnchor ? 'anchor' : null))),
      hasTsAnchor: !!(tsAnchor || timestampEl),
      utime: (abbr && abbr.getAttribute('data-utime')) || (timeEl && timeEl.getAttribute('data-utime')) || null,
      datetime: timeEl ? timeEl.getAttribute('datetime') : null,
      author, images, videos, moreImages, externalCard, eventLink, sharedPost,
      ariaLabels: Array.from(a.querySelectorAll('[aria-label]')).filter(own).map(e => e.getAttribute('aria-label')).slice(0, 200),
      fullText: a.innerText || ''
    });
  }
  return out;
}
"""

# Detail pages can expose the main story and the surrounding feed inside one
# broad DOM root. Extract the outermost story-message node separately so the
# post caption cannot absorb unrelated feed captions.
DETAIL_TEXT_JS = r"""
() => {
  const sel = '[data-ad-rendering-role="story_message"], [data-ad-comet-preview="message"], [data-ad-preview="message"]';
  const nodes = Array.from(document.querySelectorAll(sel)).filter(n => {
    const r = n.getBoundingClientRect();
    const label = n.getAttribute('aria-label') || '';
    return r.width > 0 && r.height > 0 && !/^comment|^reply/i.test(label);
  });
  const outer = nodes.filter(n => !n.parentElement || !n.parentElement.closest(sel));
  const node = outer[0] || nodes[0];
  return node ? (node.innerText || '').trim() : null;
}
"""

PAGE_LINES_JS = r"""
() => (document.body.innerText || '').split('\n').map(s => s.trim()).filter(s => s && s.length <= 70).slice(0, 500)
"""

EXPAND_JS = r"""
() => {
  let n = 0;
  document.querySelectorAll('[role="button"]').forEach(b => {
    const t = (b.innerText || '').trim();
    if (/^(\u2026|\.\.\.)?\s*see more$/i.test(t)) { try { b.click(); n++; } catch (e) {} }
  });
  return n;
}
"""

REACTION_BUTTON_JS = r"""
() => {
  const els = Array.from(document.querySelectorAll('[role="main"] [aria-label], [role="main"] [role="button"]'));
  const el = els.find(e => /see who reacted|all reactions|reactions?:/i.test(e.getAttribute('aria-label') || ''));
  if (!el) return false;
  el.click(); return true;
}
"""

REACTION_TABS_JS = r"""
() => {
  const d = document.querySelector('[role="dialog"]');
  if (!d) return [];
  return Array.from(d.querySelectorAll('[role="tab"]')).map(t => ({
    label: t.getAttribute('aria-label') || '',
    text: (t.innerText || '').trim(),
    alts: Array.from(t.querySelectorAll('img, [aria-label], [title]')).map(i =>
            (i.getAttribute('alt') || '') + ' ' + (i.getAttribute('aria-label') || '') + ' ' + (i.getAttribute('title') || ''))
  }));
}
"""

_DISMISS_SELECTORS = [
    '[aria-label="Decline optional cookies"]',
    '[aria-label="Only allow essential cookies"]',
    'div[role="dialog"] [aria-label="Close"]',
    'div[role="dialog"] [aria-label="Not now"]',
    '[aria-label="Close"][role="button"]',
]
_LOGGED_IN_SEL = '[aria-label="Your profile"], [aria-label="Account controls and settings"], [aria-label="Account"]'
_LOGIN_FORM_SEL = 'input[name="email"], form[action*="login"]'


class FacebookBrowser:
    def __init__(self, cfg: dict, headed: bool | None = None):
        self.cfg = cfg
        self.headless = (not headed) if headed is not None else cfg.get("headless", True)
        self._pw = self._browser = self._context = self._api = None
        self.session_loaded = False
        self._dumped = 0

    # ---------------------------------------------------------- lifecycle
    def __enter__(self) -> "FacebookBrowser":
        self._pw = sync_playwright().start()
        self._context, self._browser, self.user_agent = launch_context(self._pw, self.cfg, self.headless)
        self.session_loaded = has_login_cookie(self._context)
        log.info("Browser ready (%s profile) | login cookie present: %s",
                 "persistent" if self.cfg.get("user_data_dir") else "temporary", self.session_loaded)
        try:                                           # same identity for file downloads
            self._api = self._pw.request.new_context(
                extra_http_headers={"Referer": "https://www.facebook.com/"},
                user_agent=self.user_agent, storage_state=self._context.storage_state(),
                ignore_https_errors=True)
        except Exception:
            self._api = self._pw.request.new_context(
                extra_http_headers={"Referer": "https://www.facebook.com/"}, ignore_https_errors=True)
        self._context.set_default_navigation_timeout(self.cfg.get("navigation_timeout_ms", 60000))
        self._context.set_default_timeout(15000)
        return self

    def __exit__(self, *exc) -> None:
        for closer in (self._api, self._context, self._browser):
            if closer is None:
                continue
            try:
                if closer is self._api:
                    closer.dispose()           # Playwright's APIRequestContext has dispose(), not close()
                else:
                    closer.close()
            except Exception:
                pass
        if self._pw:
            try:
                self._pw.stop()
            except Exception:
                pass

    def restart(self) -> None:
        """Recreate Playwright after the browser/connection has been closed."""
        log.warning("Recycling the Facebook browser connection.")
        self.__exit__(None, None, None)
        self.__enter__()

    def check_login(self, debug_dir: Path | None = None) -> bool:
        """True only if Facebook really treats this browser profile as logged in. Logs the evidence."""
        cookie = has_login_cookie(self._context)
        page = self._context.new_page()
        try:
            self._goto(page, "https://www.facebook.com/")
            page.wait_for_timeout(4500)
            self._dismiss_popups(page)
            url, title = page.url, page.title()
            wall = ("/login" in url or "checkpoint" in url or "two_step" in url
                    or page.locator("form#login_form").count() > 0)
            log.info("Login check | c_user cookie: %s | login form/redirect: %s | url: %s | title: %r",
                     cookie, wall, url, title)
            if debug_dir:
                self._save_debug(page, debug_dir, "check_login")
                log.info("Screenshot of what Facebook showed: %s", Path(debug_dir) / "check_login.png")
            if "checkpoint" in url or "two_step" in url:
                log.error("Facebook is asking for a security checkpoint / 2-step screen. Open the window with "
                          "--headed and complete it, or use save_session.py again.")
            elif not cookie:
                log.error("No Facebook login cookie in this browser profile -> save_session.py did not finish "
                          "a login (or the profile was deleted).")
            elif wall:
                log.error("A login cookie exists but Facebook still shows the login page for this browser "
                          "(common in headless mode). Try:  --headed")
            return cookie and not wall
        except PlaywrightError as exc:
            log.error("Login check failed: %s", exc)
            return cookie
        finally:
            try:
                page.close()
            except PlaywrightError:
                pass

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _dismiss_popups(page) -> None:
        for sel in _DISMISS_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    loc.click(timeout=1500)
                    page.wait_for_timeout(400)
            except PlaywrightError:
                continue
        try:
            page.keyboard.press("Escape")
        except PlaywrightError:
            pass

    @staticmethod
    def _goto(page, url: str) -> None:
        """Navigate once Facebook has committed the document.

        Facebook keeps long-lived requests open on feed and post pages, so waiting
        for ``domcontentloaded`` can time out even when the page is usable.
        Callers wait explicitly for the content they inspect after this returns.
        """
        page.goto(url, wait_until="commit")

    @staticmethod
    def _read_tooltip(page, idx: str) -> str | None:
        try:
            loc = page.locator(f'[data-fbm-ts="{idx}"]').first
            loc.scroll_into_view_if_needed(timeout=2000)
            loc.hover(timeout=3000)
            page.wait_for_timeout(700)
            tip = page.locator('[role="tooltip"]')
            text = tip.last.inner_text(timeout=1500) if tip.count() else None
            page.mouse.move(0, 0)
            return text
        except PlaywrightError:
            return None

    @staticmethod
    def _save_debug(page, debug_dir: Path, label: str) -> None:
        try:
            debug_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(debug_dir / f"{label}.png"), full_page=False)
            (debug_dir / f"{label}.html").write_text(page.content(), encoding="utf-8")
        except PlaywrightError:
            pass

    @staticmethod
    def _is_login_wall(page) -> bool:
        """True when Facebook served its login page INSTEAD of the requested post."""
        try:
            if "/login" in page.url:
                return True
            has_form = page.locator("form#login_form").count() > 0
            has_post = page.locator('[role="article"], [data-ad-rendering-role="story_message"]').count() > 0
            return has_form and not has_post
        except PlaywrightError:
            return False

    @staticmethod
    def _is_logged_in(page) -> bool | None:
        try:
            if page.locator(_LOGGED_IN_SEL).count():
                return True
            if page.locator(_LOGIN_FORM_SEL).count():
                return False
        except PlaywrightError:
            pass
        return None

    # ------------------------------------------------------------ downloads
    def fetch(self, url: str, max_bytes: int) -> FetchResult:
        """Download one file with the browser session's cookies (used by MediaDownloader)."""
        try:
            r = self._api.get(url, timeout=self.cfg.get("download_timeout_sec", 120) * 1000,
                              fail_on_status_code=False)
            ctype = r.headers.get("content-type")
            length = r.headers.get("content-length")
            if not r.ok:
                return FetchResult(False, r.status, ctype, None, f"HTTP {r.status}")
            if length and length.isdigit() and int(length) > max_bytes:
                return FetchResult(False, r.status, ctype, None, f"too large ({int(length) // 1048576} MB)")
            body = r.body()
            if len(body) > max_bytes:
                return FetchResult(False, r.status, ctype, None, f"too large ({len(body) // 1048576} MB)")
            return FetchResult(True, r.status, ctype, body, None)
        except Exception as exc:
            return FetchResult(False, None, None, None, f"{type(exc).__name__}: {exc}"[:200])

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _wait_and_expand(page, cfg) -> None:
        if cfg.get("expand_see_more", True):
            try:
                if page.evaluate(EXPAND_JS):
                    page.wait_for_timeout(600)
            except PlaywrightError:
                pass

    @staticmethod
    def _scroll_feed(page, distance: int) -> None:
        """Scroll while the pointer is over the main feed, not the sidebar."""
        try:
            moved = page.evaluate(
                """distance => {
                    const candidates = Array.from(document.querySelectorAll('body *'))
                      .filter(el => {
                        const s = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return el.clientHeight > 200 && r.width > 300 && r.height > 200 &&
                               el.scrollHeight - el.clientHeight > 80 &&
                               (s.overflowY === 'auto' || s.overflowY === 'scroll');
                      })
                      .sort((a, b) => (b.scrollHeight - b.clientHeight) -
                                      (a.scrollHeight - a.clientHeight));
                    const target = candidates[0];
                    if (!target) return false;
                    const before = target.scrollTop;
                    target.scrollTop = Math.min(target.scrollTop + distance,
                                                target.scrollHeight - target.clientHeight);
                    target.dispatchEvent(new Event('scroll', {bubbles: true}));
                    return target.scrollTop !== before;
                }""",
                distance,
            )
            if moved:
                # PageDown targets the page/feed viewport rather than a
                # carousel under the pointer. Keep it paired with the
                # container advance so virtualized Facebook feeds receive
                # both scroll signals.
                page.keyboard.press("PageDown")
                return
        except PlaywrightError:
            pass
        try:
            width, height = page.evaluate("() => [innerWidth, innerHeight]")
            x = max(20, min(int(width) - 20, int(width * 0.72)))
            y = max(20, min(int(height) - 20, int(height * 0.65)))
            page.mouse.move(x, y)
        except PlaywrightError:
            pass
        page.keyboard.press("PageDown")
        page.mouse.wheel(0, distance)

    @staticmethod
    def _visible_post_signature(page, key_source: str) -> tuple[str, ...]:
        """Return the post IDs currently rendered in the feed viewport/DOM."""
        try:
            links = page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href]'))
                  .map(a => a.href)
                  .filter(h => /\\/posts\\/|\\/videos\\/|\\/reels?\\/|\\/photo\\/\\?|\\/permalink\\/|pfbid/i.test(h))
                  .slice(-120)"""
            )
            return tuple(sorted({raw_key({"postLink": link}, key_source) for link in links if link}))
        except PlaywrightError:
            return ()

    @staticmethod
    def _select_detail_raw(raws: list[dict], post_url: str) -> dict | None:
        """Select the detail article matching the URL, not the first DOM root."""
        wanted = extract_post_id(normalize_post_url(post_url))
        if wanted:
            for raw in raws:
                found = extract_post_id(normalize_post_url(raw.get("postLink")))
                if found == wanted:
                    return raw
        return raws[0] if raws else None

    def _scan_feed(self, page, key_source: str, collected: dict, cfg: dict, *, hover: bool) -> list[dict]:
        """One extraction pass over the page; returns the NEW raw posts (also stored in `collected`)."""
        self._wait_and_expand(page, cfg)
        try:
            raws = page.evaluate(EXTRACT_JS, key_source)
        except PlaywrightError as exc:
            log.warning("  extract failed: %s", exc)
            return []
        new = []
        for raw in raws:
            # Empty shell articles are common on the profile page. They have
            # no text, permalink, author, media, or attachment and must not
            # consume a post slot or become a text-hash record.
            if not any((raw.get("text"), raw.get("postLink"), raw.get("author", {}).get("name"),
                        raw.get("images"), raw.get("videos"), raw.get("externalCard"), raw.get("sharedPost"))):
                continue
            key = raw_key(raw, key_source)
            if key in collected:
                existing = collected[key]
                before_iso = resolve_published(existing)[0]
                if len(raw.get("text") or "") > len(existing.get("text") or ""):
                    existing["text"] = raw["text"]
                # Facebook often adds the timestamp/permalink after the first
                # render. Enrich the existing post so an old timestamp can
                # trigger the cutoff on a later scroll pass.
                for field in ("postLink", "tsText", "utime", "datetime", "tooltip"):
                    if not existing.get(field) and raw.get(field):
                        existing[field] = raw[field]
                if raw.get("hasTsAnchor"):
                    existing["hasTsAnchor"] = True
                if hover and existing.get("hasTsAnchor") and not existing.get("tooltip") \
                        and not existing.get("utime") and not existing.get("datetime"):
                    existing["tooltip"] = self._read_tooltip(page, existing["idx"])
                after_iso = resolve_published(existing)[0]
                if before_iso is None and after_iso is not None:
                    new.append(existing)
                continue
            if hover and raw.get("hasTsAnchor") and not raw.get("utime") and not raw.get("datetime"):
                raw["tooltip"] = self._read_tooltip(page, raw["idx"])
            collected[key] = raw
            new.append(raw)
        return new

    @staticmethod
    def _search_page_timestamp_candidates(page) -> list[dict]:
        """Read timestamp evidence directly from rendered search-card DOM.

        Facebook changes the search-card wrapper frequently. In particular,
        the visible result text is not always inside ``[role=main]`` or
        ``[role=article]`` from the browser's point of view. Anchor the scan
        to real post permalinks and inspect only their nearest one-post DOM
        region. Never use sidebar/page-wide dates as cutoff evidence.
        """
        try:
            return page.evaluate(r"""() => {
              const out = [];
              const seen = new Set();
              const add = (item) => {
                const key = JSON.stringify(item);
                if (!seen.has(key)) { seen.add(key); out.push(item); }
              };
              const postRe = /\/posts\/|\/videos\/|\/reels?\/|\/photo\/\?|\/permalink\/|\/share\/[pvr]\/|[?&](?:fbid|story_fbid|v)=|pfbid/i;
              const links = Array.from(document.querySelectorAll('a[href]'))
                .filter(a => postRe.test(a.href));
              for (const link of links) {
                // Find the smallest ancestor that contains this post link but
                // not a second post link. This remains useful when Facebook
                // omits role=article and prevents a sidebar date from being
                // interpreted as this card's timestamp.
                let root = link.parentElement;
                while (root && root.parentElement && root.parentElement !== document.body) {
                  const parent = root.parentElement;
                  const count = Array.from(parent.querySelectorAll('a[href]'))
                    .filter(a => postRe.test(a.href)).length;
                  if (count > 1) break;
                  root = parent;
                }
                if (!root || root === document.body) continue;
                for (const el of root.querySelectorAll(
                  'time, abbr, [aria-label], [title], [data-tooltip-content], [data-utime], [datetime]')) {
                  const values = [
                    el.getAttribute('datetime'), el.getAttribute('data-utime'),
                    el.getAttribute('aria-label'), el.getAttribute('title'),
                    el.getAttribute('data-tooltip-content'), (el.innerText || '').trim()
                  ];
                  for (const value of values) {
                    const text = (value || '').trim();
                    if (text && text.length <= 120 && /\d|today|yesterday|just now|now/i.test(text))
                      add(el.hasAttribute('data-utime') ? {utime: text} :
                          (el.hasAttribute('datetime') ? {datetime: text} : {tsText: text}));
                  }
                }
                const anchorText = (link.innerText || '').trim();
                if (anchorText && anchorText.length <= 80 && /\d|today|yesterday|just now|now/i.test(anchorText))
                  add({tsText: anchorText});
              }
              return out;
            }""") or []
        except PlaywrightError as exc:
            log.warning("    search timestamp DOM scan failed: %s", exc)
            return []

    def _probe_search_timestamp(self, raw: dict) -> str | None:
        """Read one search result's exact creation time from its own post page.

        Facebook's virtualized search DOM can expose a permalink and caption
        but omit the timestamp from that card. A small timestamp-only probe is
        the reliable fallback: it uses the same post URL, mines only embedded
        story data, and never collects comments/media.
        """
        url = normalize_post_url(raw.get("postLink"))
        if not url:
            return None
        page = self._context.new_page()
        try:
            self._goto(page, url)
            page.wait_for_timeout(min(1800, int(self.cfg.get("initial_wait_ms", 2500))))
            token = extract_post_id(url)
            objs = embedded.objects_from(None, page.content())
            mined = embedded.mine_post(objs, token)
            if mined.get("creation_time"):
                return mined["creation_time"]
            wanted = raw_key(raw, "search")
            candidates = embedded.search_raw_posts(objs)
            for candidate in candidates:
                if candidate.get("datetime") and raw_key(candidate, "search") == wanted:
                    return candidate["datetime"]
            # A detail page may expose one story URL variant that normalizes to
            # the same post id only after its query parameters are expanded.
            for candidate in candidates:
                if candidate.get("datetime") and extract_post_id(
                        normalize_post_url(candidate.get("postLink"))) == extract_post_id(url):
                    return candidate["datetime"]
        except PlaywrightError as exc:
            log.debug("    timestamp probe failed for %s: %s", url, exc)
        finally:
            try:
                page.close()
            except PlaywrightError:
                pass
        return None

    # ------------------------------------------- 1) profile feed (pipeline A)
    def collect_posts(self, source: dict, max_posts: int, debug_dir: Path, *, max_scrolls: int | None = None,
                      max_age_days: float | None = None, min_published_at: str | None = None,
                      stale_streak_stop: int | None = None, idle_stop_after: int | None = None,
                      now: datetime | None = None,
                      cutoff_utc: datetime | str | None = None) -> tuple[list[dict], dict]:
        """Scroll a profile/page and return posts newer than the configured cutoff."""
        cfg = self.cfg
        url = source["url"]
        now = now or datetime.now(timezone.utc)
        cutoff = parse_utc_cutoff(cutoff_utc or min_published_at or cfg.get("min_published_at"))
        if cutoff is None and max_age_days:
            cutoff = now - timedelta(days=max_age_days)
        scrolls_cap = max_scrolls if max_scrolls is not None else cfg.get("max_scrolls", 80)
        idle_limit = int(idle_stop_after if idle_stop_after is not None
                         else cfg.get("stop_after_idle_scrolls", 3) or 0)
        meta = {"page_title": None, "login_wall": False, "scrolls": 0, "warnings": [], "page_stats": {}}
        if cutoff:
            meta["cutoff_utc"] = cutoff.isoformat()
            meta["cutoff_ist"] = cutoff.astimezone(IST).isoformat()
        collected: dict[str, dict] = {}

        page = self._context.new_page()
        try:
            self._goto(page, url)
            page.wait_for_timeout(cfg.get("initial_wait_ms", 4000))
            self._dismiss_popups(page)
            meta["page_title"] = page.title()
            try:
                stats = parse_page_stats(page.evaluate(PAGE_LINES_JS))
            except PlaywrightError:
                stats = {"followers_count": None, "following_count": None}
            if stats.get("followers_count") is None or stats.get("following_count") is None:
                try:                                           # fall back to the numbers inside the page data
                    emb = embedded.mine_profile_stats(embedded.objects_from(None, page.content()))
                    for k in ("followers_count", "following_count"):
                        stats[k] = stats.get(k) if stats.get(k) is not None else emb.get(k)
                except Exception:
                    pass
            meta["page_stats"] = stats

            idle = stale_streak = 0
            repeated_view = 0
            previous_signature: tuple[str, ...] | None = None
            for scroll in range(scrolls_cap + 1):
                meta["scrolls"] = scroll
                new = self._scan_feed(page, url, collected, cfg, hover=cfg.get("hover_for_timestamp", True))
                signature = self._visible_post_signature(page, url)
                if signature and signature == previous_signature and not new:
                    repeated_view += 1
                else:
                    repeated_view = 0
                previous_signature = signature or previous_signature
                old_found_in_scan = False
                for raw in new:
                    if cutoff:
                        iso, _, _ = resolve_published(raw, now)
                        old = iso and datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < cutoff
                        old_found_in_scan = old_found_in_scan or bool(old)
                        stale_streak = stale_streak + 1 if old else 0
                log.info("  scroll %d: +%d new (total %d)", scroll, len(new), len(collected))
                if max_posts and len(collected) >= max_posts:
                    break
                stop_old = int(stale_streak_stop if stale_streak_stop is not None
                               else cfg.get("stale_streak_stop", 6) or 0)
                if cutoff and ((stop_old <= 1 and old_found_in_scan) or stale_streak >= stop_old):
                    log.info("  reached posts older than %s - stopping", cutoff.isoformat())
                    break
                idle = idle + 1 if not new else 0
                # For date-bounded profile scans, an idle pass is not proof
                # that the feed ended: Facebook can pause lazy-loading while
                # the next batch is requested. Continue until a reliably
                # parsed post older than the cutoff is found, or max_scrolls
                # is reached. Idle stopping remains useful for unbounded
                # scans and keyword/search feeds.
                if not cutoff and idle_limit and idle >= idle_limit:
                    break
                advance = 7000 if repeated_view >= 4 else 2800
                if repeated_view >= 4:
                    log.info("  same visible post set repeated 4 times - forcing feed advance")
                    # Facebook may keep the page viewport visually fixed while
                    # the feed's lazy-loader listens for reaching the current
                    # end. End forces that boundary without targeting the
                    # image carousel under the mouse pointer.
                    page.keyboard.press("End")
                    page.wait_for_timeout(1000)
                    repeated_view = 0
                self._scroll_feed(page, advance)
                page.wait_for_timeout(cfg.get("scroll_pause_ms", 2500))
                self._dismiss_popups(page)

            # Profile-feed DOM wrappers frequently omit the real permalink or
            # combine several stories into one article.  The same rendered
            # page contains Facebook's story objects with the canonical URL
            # and exact message.  Enrich only already-visible DOM records so
            # sidebar/recommended stories are not added as false posts.
            try:
                json_raws = embedded.search_raw_posts(embedded.objects_from(None, page.content()))
                source_json_raws = [
                    raw for raw in json_raws
                    if parser.same_profile((raw.get("author") or {}).get("href"), source.get("url"))
                ]
                # Shared stories may not expose the actor URL in the same
                # shape as the profile URL.  Only use them when Facebook did
                # not provide any source-authored story objects at all.
                candidates_json = source_json_raws or [
                    raw for raw in json_raws
                    if not (raw.get("author") or {}).get("href")
                ]
                for json_raw in candidates_json:
                    json_url = normalize_post_url(json_raw.get("postLink"))
                    if not json_url:
                        continue
                    target = collected.get(raw_key(json_raw, url))
                    old_key = None
                    json_text = (json_raw.get("text") or "").strip()
                    if target is None and json_text:
                        # The DOM may already contain a permalink, but it can
                        # be the permalink of a nested/shared story.  Match
                        # by the story message as well, then replace that
                        # misleading URL with the embedded story URL.
                        candidates = [
                            (key, raw) for key, raw in collected.items()
                            if (raw.get("text") or "").strip()
                            and (json_text == (raw.get("text") or "").strip()
                                 or json_text in (raw.get("text") or "")
                                 or (raw.get("text") or "").strip() in json_text)
                        ]
                        if candidates:
                            old_key, target = max(
                                candidates, key=lambda item: len(item[1].get("text") or ""))
                    if target is None:
                        continue
                    target["postLink"] = json_url
                    if json_raw.get("text"):
                        target["text"] = json_raw["text"]
                        target["fullText"] = json_raw.get("fullText") or json_raw["text"]
                    for field in ("datetime", "utime"):
                        if json_raw.get(field):
                            target[field] = json_raw[field]
                    if json_raw.get("images"):
                        target["images"] = json_raw["images"]
                    if json_raw.get("videos"):
                        target["videos"] = json_raw["videos"]
                    new_key = raw_key(target, url)
                    if old_key is not None and old_key != new_key:
                        collected.pop(old_key, None)
                        collected[new_key] = target
            except Exception as exc:
                meta["warnings"].append(f"embedded profile enrichment failed: {type(exc).__name__}: {exc}")

            if not collected:
                meta["login_wall"] = bool(page.locator("form#login_form").count())
                try:
                    shown = (f"url={page.url} | title={page.title()!r} | articles={page.locator('[role=article]').count()}"
                             f" | login form={meta['login_wall']}")
                except PlaywrightError:
                    shown = "page could not be inspected"
                log.warning("  no posts found: %s", shown)
                meta["warnings"].append("No posts found. " + shown)
                if cfg.get("save_debug_on_empty", True):
                    self._save_debug(page, debug_dir, f"empty_{int(time.time())}")
        except PlaywrightTimeout as exc:
            meta["warnings"].append(f"timeout: {exc}")
            self._save_debug(page, debug_dir, f"timeout_{int(time.time())}")
        finally:
            try:
                page.close()
            except PlaywrightError:
                pass
        posts = list(collected.values())
        if cutoff:
            # Keep unknown timestamps for review; discard only posts whose
            # timestamp is known to be older than the configured boundary.
            posts = [
                raw for raw in posts
                if not (iso := resolve_published(raw, now)[0])
                or datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) >= cutoff
            ]
        return (posts[:max_posts] if max_posts else posts), meta

    # --------------------------------------- 2) keyword search (pipeline B)
    @staticmethod
    def search_url(keyword: str) -> str:
        """Facebook post search, sorted by 'Most recent'."""
        flt = json.dumps({"recent_posts:0": json.dumps({"name": "recent_posts", "args": ""}, separators=(",", ":"))},
                         separators=(",", ":"))
        return ("https://www.facebook.com/search/posts/?q=" + quote(keyword) +
                "&filters=" + quote(base64.b64encode(flt.encode()).decode()))

    def _search_from_facebook_box(self, page, keyword: str, cfg: dict, meta: dict) -> None:
        """Submit the keyword through Facebook's visible search box.

        This intentionally follows the same interaction as a user: open
        Facebook, fill the search box, and press Enter. Facebook may choose
        the exact result route and layout for the current account/session, so
        the collector scans the page Facebook actually displays instead of
        assuming a constructed search URL is equivalent.
        """
        self._goto(page, "https://www.facebook.com/")
        page.wait_for_timeout(cfg.get("initial_wait_ms", 4000))
        self._dismiss_popups(page)

        selectors = (
            'input[aria-label*="Search"]',
            'input[placeholder*="Search"]',
            'input[type="search"]',
        )
        search_box = None
        for selector in selectors:
            try:
                candidate = page.locator(selector).first
                if candidate.count() and candidate.is_visible():
                    search_box = candidate
                    break
            except PlaywrightError:
                continue

        if search_box is None:
            # Keep a controlled fallback for locale-specific or temporarily
            # changed Facebook markup, while recording that the UI path was
            # unavailable in this run.
            meta["warnings"].append("Facebook search box was not found; used the direct search fallback.")
            self._goto(page, self.search_url(keyword))
        else:
            search_box.fill(keyword)
            search_box.press("Enter")
            page.wait_for_timeout(cfg.get("search_submit_wait_ms", cfg.get("initial_wait_ms", 4000)))
            # The search-box route normally opens Facebook's general search
            # results. The user's required result set is the visible
            # "Recent posts" feed, so enable that filter after Enter. Use the
            # switch state when available; clicking blindly can turn an
            # already-enabled filter off.
            if cfg.get("keyword", {}).get("ensure_recent_posts", True):
                try:
                    filter_js = r"""(wantOn) => {
                      const labels = Array.from(document.querySelectorAll('body *'))
                        .filter(el => (el.innerText || '').trim() === 'Recent posts');
                      for (const label of labels) {
                        let node = label;
                        for (let i = 0; i < 6 && node; i++, node = node.parentElement) {
                          const control = node.matches('[role="switch"], [role="checkbox"], input[type="checkbox"], button')
                            ? node : node.querySelector('[role="switch"], [role="checkbox"], input[type="checkbox"], button');
                          const target = control || (node.matches('[role="button"], label') ? node : null);
                          if (!target) continue;
                          const ariaChecked = target.getAttribute('aria-checked');
                          const ariaPressed = target.getAttribute('aria-pressed');
                          const dataState = target.getAttribute('data-state');
                          const checked = ariaChecked === 'true' || ariaPressed === 'true' ||
                            dataState === 'checked' || target.checked === true ||
                            target.getAttribute('data-checked') === 'true';
                          const hasState = ariaChecked !== null || ariaPressed !== null ||
                            dataState !== null || target.checked !== undefined ||
                            target.getAttribute('data-checked') !== null;
                          // Some Facebook layouts expose only a clickable label
                          // and no state attribute. Treat that state as unknown:
                          // the reset pass does nothing, and the enable pass
                          // clicks once to turn Recent posts on.
                          const clicked = hasState ? checked !== wantOn : wantOn;
                          if (clicked) target.click();
                          // Read the state again after the click. Returning
                          // the pre-click value made an enabled Recent posts
                          // switch look disabled in the run diagnostics.
                          const afterChecked = target.getAttribute('aria-checked') === 'true' ||
                            target.getAttribute('aria-pressed') === 'true' ||
                            target.getAttribute('data-state') === 'checked' ||
                            target.checked === true ||
                            target.getAttribute('data-checked') === 'true';
                          return {found: true, checked: hasState ? afterChecked : null,
                                  hasState: hasState, clicked: clicked};
                        }
                      }
                      return {found: false, checked: null, hasState: false, clicked: false};
                    }"""
                    # Resetting the switch avoids Facebook reusing a stale
                    # filter state from the persistent browser profile.
                    reset_result = page.evaluate(filter_js, False)
                    meta["recent_posts_reset"] = reset_result
                    if reset_result and reset_result.get("clicked"):
                        page.wait_for_timeout(cfg.get("search_filter_reset_wait_ms", 500))
                    enable_result = page.evaluate(filter_js, True)
                    meta["recent_posts_enabled"] = enable_result
                    if enable_result and enable_result.get("clicked"):
                        page.wait_for_timeout(cfg.get("search_filter_wait_ms", 2000))
                    log.info("  Recent posts filter: reset=%s enabled=%s",
                             bool(reset_result and reset_result.get("checked") is False),
                             bool(enable_result and enable_result.get("checked") is True))
                    if not enable_result or not enable_result.get("found"):
                        meta["warnings"].append("Facebook Recent posts filter control was not found after search.")
                    elif enable_result.get("hasState") and enable_result.get("checked") is False:
                        meta["warnings"].append("Facebook Recent posts filter could not be confirmed enabled.")
                except (AttributeError, PlaywrightError):
                    # Unit fakes and locale-specific layouts may not expose
                    # evaluate or the filter control; keep the search results
                    # rather than failing the entire keyword run.
                    pass
            meta["search_url"] = page.url

    def collect_search(self, keyword: str, window_hours: float, max_results: int, debug_dir: Path,
                       now: datetime | None = None, max_scrolls: int | None = None,
                       cutoff_utc: datetime | str | None = None) -> tuple[list[dict], dict]:
        """Search Facebook for `keyword`; return posts published inside the last `window_hours`."""
        cfg = self.cfg
        now = now or datetime.now(timezone.utc)
        # Keep the comparison in UTC, but expose the equivalent IST value in
        # diagnostics. Facebook's epoch/ISO values are absolute instants; a
        # timezone conversion must not change the cutoff moment.
        now = now.astimezone(timezone.utc)
        cutoff = parse_utc_cutoff(cutoff_utc) if cutoff_utc is not None else None
        if cutoff is None:
            cutoff = now - timedelta(hours=float(window_hours))
        meta = {"search_url": self.search_url(keyword), "login_wall": False, "scrolls": 0, "seen": 0,
                "stale": 0, "warnings": [], "cutoff_utc": cutoff.isoformat(),
                "cutoff_ist": cutoff.astimezone(IST).isoformat()}
        collected: dict[str, dict] = {}
        fresh: list[dict] = []
        page = self._context.new_page()
        try:
            self._search_from_facebook_box(page, keyword, cfg, meta)
            meta["search_url"] = page.url or meta["search_url"]
            if self._is_login_wall(page):
                meta["login_wall"] = True
                meta["warnings"].append("Facebook showed the login page - search needs a logged-in session.")
                return [], meta

            idle = stale_streak = 0
            exact_old_found = False
            repeated_view = 0
            previous_signature: tuple[str, ...] | None = None
            for scroll in range((max_scrolls if max_scrolls is not None else cfg.get("max_scrolls", 12)) + 1):
                meta["scrolls"] = scroll
                new = self._scan_feed(page, "search", collected, cfg, hover=cfg.get("hover_for_timestamp", True))
                # Facebook's search cards frequently omit the timestamp from
                # the rendered DOM, while the same visible story includes an
                # exact creation_time in the page's embedded data. Enrich the
                # already observed card immediately, before cutoff evaluation.
                # Matching is by the same canonical post id only; never attach
                # a date from a neighboring/sidebar story.
                try:
                    embedded_raws = embedded.search_raw_posts(
                        embedded.objects_from(None, page.content()))
                    enriched_keys = set()
                    for embedded_raw in embedded_raws:
                        if not embedded_raw.get("datetime"):
                            continue
                        key = raw_key(embedded_raw, "search")
                        target = collected.get(key)
                        if target is None:
                            continue
                        if not target.get("datetime"):
                            target["datetime"] = embedded_raw["datetime"]
                            enriched_keys.add(key)
                    if enriched_keys:
                        existing_new = {raw_key(raw, "search") for raw in new}
                        for key in enriched_keys:
                            if key not in existing_new:
                                new.append(collected[key])
                        log.info("    embedded timestamps attached: %d", len(enriched_keys))
                except Exception as exc:
                    log.debug("    embedded search timestamp enrichment failed: %s", exc)
                # Last-resort per-post probe. This is intentionally before the
                # cutoff decision: an unresolved card must not cause another
                # blind scroll through older results.
                for raw in new:
                    if resolve_published(raw, now)[0] is None:
                        probed = self._probe_search_timestamp(raw)
                        if probed:
                            raw["datetime"] = probed
                            log.info("    timestamp probe: %s -> %s", raw.get("postLink"), probed)
                signature = self._visible_post_signature(page, "search")
                if signature and signature == previous_signature and not new:
                    repeated_view += 1
                else:
                    repeated_view = 0
                previous_signature = signature or previous_signature
                old_found_in_scan = False
                old_raw_found = False
                for raw in new:
                    meta["seen"] += 1
                    iso, exact, _source_text = resolve_published(raw, now)
                    if iso is None:
                        log.info("    unresolved card: url=%s tsText=%r source=%r lines=%r aria=%r",
                                 raw.get("postLink"), raw.get("tsText"), raw.get("timestampSource"),
                                 [line.strip() for line in (raw.get("fullText") or "").splitlines()[:10] if line.strip()],
                                 [label for label in (raw.get("ariaLabels") or [])
                                  if any(token in str(label).lower() for token in
                                         ("ago", "hour", "minute", "day", "today", "yesterday", "just now", "2026"))][:8])
                    if iso is None:                                # time unknown: keep, verified later
                        fresh.append(raw)
                        continue
                    when = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    if when >= cutoff:
                        fresh.append(raw)
                        stale_streak = 0
                    else:
                        meta["stale"] += 1
                        stale_streak += 1
                        old_found_in_scan = True
                        old_raw_found = True
                        # An exact utime/<time datetime> is tied to this
                        # extracted post, unlike a relative label. It is
                        # sufficient proof that the feed has reached the
                        # cutoff even when Facebook mixes an old card into a
                        # batch containing newer cards.
                        if exact:
                            exact_old_found = True
                timestamped = sum(1 for raw in new if resolve_published(raw, now)[0] is not None)
                timestamp_samples = []
                for raw in new:
                    raw_iso, _, raw_source = resolve_published(raw, now)
                    if raw_iso:
                        raw_dt = datetime.strptime(raw_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                        timestamp_samples.append(
                            f"{raw_source!r}={raw_iso} UTC/{raw_dt.astimezone(IST).isoformat()} IST")
                # A normal Facebook search card can expose its visible date
                # outside the article fields returned by EXTRACT_JS. Check
                # the rendered page before deciding whether to scroll again.
                page_candidates = self._search_page_timestamp_candidates(page)
                parsed_page_times = []
                if not old_found_in_scan:
                    for candidate in page_candidates:
                        iso, _, source_text = resolve_published(candidate, now)
                        if iso:
                            parsed_page_times.append(f"{source_text!r}->{iso}")
                        if iso and datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < cutoff:
                            old_found_in_scan = True
                            break
                if parsed_page_times and not old_found_in_scan:
                    log.info("    page timestamp evidence: %s", "; ".join(parsed_page_times[:5]))
                elif not page_candidates:
                    log.warning("    search page exposed no timestamp candidates at scroll %d", scroll)
                log.info("    scroll %d: +%d results | timestamps: %d/%d | in last %sh: %d | older: %d",
                         scroll, len(new), timestamped, len(new), window_hours, len(fresh), meta["stale"])
                if timestamp_samples:
                    log.info("    timestamps: %s", "; ".join(timestamp_samples[:5]))
                if max_results and len(fresh) >= max_results:
                    break
                # Facebook search results can interleave an older card before
                # another recent card. Require the configured consecutive-old
                # streak instead of stopping on the first old card.
                # Keyword settings are intentionally separate from profile
                # settings. Reading the top-level profile fallback here made
                # a detected old result require six old cards before stopping,
                # even when keyword.stale_streak_stop is configured as 1.
                keyword_cfg = cfg.get("keyword", {}) or {}
                stop_old = int(keyword_cfg.get("stale_streak_stop", cfg.get("stale_streak_stop", 6)) or 0)
                # Page-only timestamps are diagnostic evidence, not a stop
                # signal. Facebook's virtualized search DOM can leave an old
                # timestamp from a reused/sidebar card while newer posts are
                # still loading. Only timestamps attached to extracted post
                # records may advance stale_streak; otherwise valid posts can
                # be cut off before they are discovered.
                if exact_old_found or stale_streak >= stop_old:
                    reason = "exact timestamp reached cutoff" if exact_old_found else f"{stop_old} consecutive old posts"
                    log.info("    %s (%s UTC / %s IST) - stopping", reason,
                             cutoff.isoformat(), cutoff.astimezone(IST).isoformat())
                    break
                idle = idle + 1 if not new else 0
                if idle >= int(keyword_cfg.get("stop_after_idle_scrolls", cfg.get("stop_after_idle_scrolls", 3)) or 0):
                    break
                # Facebook sometimes leaves the same virtualized result cards
                # mounted after a wheel scroll.  Without an explicit escape,
                # the scraper keeps scanning the same post set indefinitely.
                # Force the feed to advance after four identical views, while
                # continuing the normal cutoff checks on the next iteration.
                advance = 7000 if repeated_view >= 4 else 2800
                if repeated_view >= 4:
                    log.info("    same visible search post set repeated 4 times - forcing feed advance")
                    page.keyboard.press("End")
                    page.wait_for_timeout(1000)
                    repeated_view = 0
                self._scroll_feed(page, advance)
                page.wait_for_timeout(cfg.get("scroll_pause_ms", 2500))
                self._dismiss_popups(page)

            # Search result DOM wrappers can contain several shared posts and
            # may expose only navigation links. Facebook's own JSON has one
            # complete story per result, including the permalink and full
            # message. Use that JSON only to enrich a story already observed
            # in the visible search feed. Replacing ``collected`` with every
            # story in page JSON also pulls in recommendations/sidebar posts,
            # which causes URL, text, media, and engagement mismatches.
            try:
                json_raws = embedded.search_raw_posts(embedded.objects_from(None, page.content()))
                if json_raws:
                    json_by_key = {
                        raw_key(raw, "search"): raw for raw in json_raws
                        if raw.get("text") or raw.get("images") or raw.get("videos")
                    }

                    def text_match(a: dict, b: dict) -> bool:
                        left = re.sub(r"\s+", " ", (a.get("text") or "")).strip().lower()
                        right = re.sub(r"\s+", " ", (b.get("text") or "")).strip().lower()
                        if left and right and (left == right or left in right or right in left):
                            return True
                        # Photo/video-only cards may have no caption in the
                        # rendered DOM. Match those cards by a media URL so
                        # the JSON permalink can restore the exact post URL.
                        def media_urls(raw: dict) -> set[str]:
                            values = set()
                            for field in ("images", "videos"):
                                for item in raw.get(field) or []:
                                    if isinstance(item, dict):
                                        for key in ("src", "poster"):
                                            value = item.get(key)
                                            if isinstance(value, str) and value:
                                                values.add(value.split("?")[0])
                            return values
                        return bool(media_urls(a) & media_urls(b))

                    enriched: dict[str, dict] = {}
                    used_json: set[str] = set()
                    for dom_raw in collected.values():
                        dom_url = normalize_post_url(dom_raw.get("postLink"))
                        dom_key = raw_key(dom_raw, "search") if dom_url else None
                        json_raw = json_by_key.get(dom_key) if dom_key else None
                        if json_raw is None:
                            json_raw = next((candidate for key, candidate in json_by_key.items()
                                             if key not in used_json and text_match(dom_raw, candidate)), None)
                        if json_raw is not None:
                            # The JSON permalink is authoritative only after
                            # it matched this visible card; this keeps the
                            # story URL, caption, and detail counters aligned.
                            used_json.add(raw_key(json_raw, "search"))
                            if json_raw.get("postLink"):
                                dom_raw["postLink"] = json_raw["postLink"]
                            # Once the JSON story matched this card by its
                            # canonical post id/URL (or by an unambiguous
                            # text/media match), its message is authoritative
                            # for that URL. Do not retain a longer DOM caption:
                            # fallback roots can include a neighboring
                            # virtualized card's text.
                            if json_raw.get("text"):
                                dom_raw["text"] = json_raw["text"]
                                dom_raw["fullText"] = json_raw.get("fullText") or json_raw["text"]
                            for field in ("datetime", "utime"):
                                if json_raw.get(field):
                                    dom_raw[field] = json_raw[field]
                            for field in ("images", "videos"):
                                if json_raw.get(field):
                                    dom_raw[field] = json_raw[field]
                        enriched[raw_key(dom_raw, "search")] = dom_raw
                    collected = enriched
                # Search pages contain non-post article shells (recommendation
                # cards, loading rows, and reaction/comment fragments). They
                # can have a date and media but are not independently
                # addressable Facebook posts. Do not emit a null or guessed
                # permalink; retain only cards with a canonical post URL.
                unresolved = [raw for raw in collected.values()
                              if not normalize_post_url(raw.get("postLink"))]
                if unresolved:
                    meta["unresolved"] = len(unresolved)
                    meta["warnings"].append(
                        f"Ignored {len(unresolved)} search DOM item(s) without a verified Facebook post permalink."
                    )
                collected = {key: raw for key, raw in collected.items()
                             if normalize_post_url(raw.get("postLink"))}
                fresh = []
                meta["seen"] = len(collected)
                meta["stale"] = 0
                for raw in collected.values():
                    iso, _, _ = resolve_published(raw, now)
                    if iso is None:
                        fresh.append(raw)
                        continue
                    when = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    if when >= cutoff:
                        fresh.append(raw)
                    else:
                        meta["stale"] += 1
            except Exception as exc:
                meta["warnings"].append(f"search page-data extraction failed: {type(exc).__name__}: {exc}")

            if not collected and cfg.get("save_debug_on_empty", True):
                meta["warnings"].append("No search results on the page.")
                self._save_debug(page, debug_dir, f"search_empty_{int(time.time())}")
        except PlaywrightTimeout as exc:
            meta["warnings"].append(f"timeout: {exc}")
        finally:
            try:
                page.close()
            except PlaywrightError:
                pass
        return (fresh[:max_results] if max_results else fresh), meta

    # ----------------------------------------------- 3) one post, in detail
    def _on_response(self, resp, detail: dict, captured: list[str]) -> None:
        try:
            url = resp.url
            if "fbcdn.net" in url or "facebook.com" in url:
                ctype = (resp.headers.get("content-type") or "").lower()
                if ("video" in ctype or re.search(r"\.mp4(\?|$)", url)) and self.cfg.get("capture_video_files", True):
                    clean = re.sub(r"[&?](bytestart|byteend)=\d+", "", url)
                    if clean not in detail["video_urls"]:
                        detail["video_urls"].append(clean)
            if "/api/graphql" in url and sum(map(len, captured)) < 40_000_000:
                body = resp.text()
                if any(k in body for k in embedded._INTERESTING):
                    captured.append(body)
        except Exception:
            pass

    def _dump_debug(self, page, debug_dir: Path, token: str, captured: list[str], mined: dict) -> None:
        """Save what Facebook sent, so extraction can be improved when fields stay null."""
        n = self.cfg.get("debug_dump_posts", 0)
        if not n or self._dumped >= n:
            return
        self._dumped += 1
        try:
            debug_dir.mkdir(parents=True, exist_ok=True)
            stem = re.sub(r"[^A-Za-z0-9]+", "_", token or "post")[:40] + f"_{int(time.time())}"
            (debug_dir / f"post_{stem}.html").write_text(page.content(), encoding="utf-8")
            (debug_dir / f"post_{stem}_graphql.json").write_text(
                json.dumps({"mined": mined, "responses": captured[:60]}, ensure_ascii=False)[:20_000_000], encoding="utf-8")
            page.screenshot(path=str(debug_dir / f"post_{stem}.png"))
            log.info("    debug dump saved: %s", debug_dir / f"post_{stem}.*")
        except Exception:
            pass

    def _select_all_comments(self, page) -> None:
        try:
            if page.evaluate(SORT_OPEN_JS):
                page.wait_for_timeout(800)
                if not page.evaluate(SORT_ALL_JS):
                    page.keyboard.press("Escape")
                page.wait_for_timeout(1200)
        except PlaywrightError:
            pass

    def _read_reaction_tabs(self, page) -> list[dict]:
        try:
            if not page.evaluate(REACTION_BUTTON_JS):
                return []
            page.wait_for_timeout(1400)
            tabs = page.evaluate(REACTION_TABS_JS)
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            return tabs
        except PlaywrightError:
            return []

    def _collect_comments(self, page, detail: dict) -> None:
        cfg = self.cfg
        max_c = cfg.get("max_comments_per_post", 500)
        deadline = time.time() + cfg.get("comment_time_budget_sec", 120)
        if cfg.get("comments_sort_all", True):
            self._select_all_comments(page)

        collected: dict[str, dict] = {}
        idle = 0
        stopped_by_limit = False
        for _ in range(cfg.get("comment_expand_rounds", 30)):
            try:
                clicked = page.evaluate(EXPAND_COMMENTS_JS)
            except PlaywrightError:
                clicked = 0
            page.wait_for_timeout(1300 if clicked else 700)
            try:
                items = page.evaluate(COMMENT_EXTRACT_JS)
            except PlaywrightError:
                items = []
            before = len(collected)
            for it in items:
                collected[comment_key(it)] = it
            grew = len(collected) > before
            if len(collected) >= max_c or time.time() > deadline:
                stopped_by_limit = True
                break
            if not clicked and not grew:
                idle += 1
                try:
                    page.evaluate(SCROLL_COMMENTS_JS)
                except PlaywrightError:
                    pass
                if idle >= 3:
                    break
            else:
                idle = 0
            if not clicked:
                try:
                    page.evaluate(SCROLL_COMMENTS_JS)
                except PlaywrightError:
                    page.mouse.wheel(0, 2500)
                page.wait_for_timeout(900)
        log.info("    comments collected: %d%s", len(collected), " (limit reached)" if stopped_by_limit else "")
        detail["comments_raw"] = list(collected.values())
        detail["comments_truncated"] = stopped_by_limit

    def collect_post_detail(self, post_url: str, debug_dir: Path) -> dict:
        cfg = self.cfg
        detail = {"raw": None, "comments_raw": [], "comments_truncated": False, "reaction_tabs": [],
                  "video_urls": [], "video_poster": None, "login_wall": False, "logged_in": None, "warnings": [],
                  "embedded": None}
        captured: list[str] = []
        page = self._context.new_page()
        page.on("response", lambda r: self._on_response(r, detail, captured))
        try:
            self._goto(page, post_url)
            page.wait_for_timeout(cfg.get("initial_wait_ms", 4000))
            self._dismiss_popups(page)
            detail["logged_in"] = self._is_logged_in(page)

            if self._is_login_wall(page):               # never read content from the login page
                detail["login_wall"] = True
                detail["logged_in"] = False
                detail["warnings"].append(
                    "Facebook showed the login page instead of the post - session not accepted "
                    "(run: uv run python save_session.py).")
                if cfg.get("save_debug_on_empty", True):
                    self._save_debug(page, debug_dir, f"loginwall_{int(time.time())}")
                return detail

            self._wait_and_expand(page, cfg)
            try:
                raws = page.evaluate(EXTRACT_JS, post_url)
                detail["raw"] = self._select_detail_raw(raws, post_url)
                # A detail page can contain the requested story plus a
                # surrounding feed.  EXTRACT_JS intentionally supports feed
                # pages, but on a detail page its broad wrapper may absorb
                # neighbouring captions.  Prefer the visible outermost story
                # message when it is clearly narrower than that wrapper.
                focused_text = page.evaluate(DETAIL_TEXT_JS)
                if detail["raw"] is None:
                    detail["raw"] = {
                        "text": focused_text or "",
                        "postLink": normalize_post_url(post_url),
                    }
                elif focused_text:
                    broad_text = detail["raw"].get("text") or ""
                    if not broad_text or len(broad_text) > max(2000, len(focused_text) * 2):
                        detail["raw"]["text"] = focused_text
                    if not detail["raw"].get("postLink"):
                        detail["raw"]["postLink"] = normalize_post_url(post_url)
                # Some post layouts place the footer outside the detected
                # article wrapper.  The detail page contains one main post,
                # so its visible body text is a safe fallback for counters.
                if detail["raw"] is not None and any(
                        value is None for value in parser.extract_engagement(detail["raw"])[1:]):
                    body_text = page.locator("body").inner_text(timeout=3000)
                    if body_text:
                        detail["raw"]["fullText"] = (
                            (detail["raw"].get("fullText") or "") + "\n" + body_text)
                    labels = page.locator("[aria-label]").evaluate_all(
                        "els => els.map(e => e.getAttribute('aria-label')).filter(Boolean)")
                    detail["raw"]["ariaLabels"] = list(dict.fromkeys(
                        (detail["raw"].get("ariaLabels") or []) + labels))
                detail["video_poster"] = page.evaluate(
                    "() => { const v = document.querySelector('video[poster]'); return v ? v.poster : null; }")
            except PlaywrightError as exc:
                detail["warnings"].append(f"detail extract failed: {exc}")
            if detail["raw"] is not None and detail["raw"].get("hasTsAnchor") and cfg.get("hover_for_timestamp", True) \
                    and not detail["raw"].get("utime") and not detail["raw"].get("datetime"):
                detail["raw"]["tooltip"] = self._read_tooltip(page, detail["raw"]["idx"])

            if cfg.get("collect_comments", True):
                if not page.locator('[role="article"][aria-label^="Comment by"]').count():
                    try:                                       # reels / videos keep comments behind a button
                        # Reels and photo viewers include the count in the label,
                        # e.g. "Comment, 26 comments", not just "Comment".
                        btn = page.locator(
                            '[role="button"][aria-label^="Comment"], '
                            '[role="button"][aria-label^="Comments"]'
                        ).first
                        if btn.count():
                            btn.click(timeout=2500)
                            page.wait_for_timeout(1500)
                    except PlaywrightError:
                        pass
                self._collect_comments(page, detail)
                if not detail["comments_raw"] and page.locator("form#login_form").count():
                    detail["login_wall"] = True
                    detail["warnings"].append("Comments hidden behind a login wall (run save_session.py).")

            # ---- Facebook's own JSON: exact counts, reaction split, exact time, video files, ids
            # Use the canonical post ID for every Facebook permalink form,
            # including /photo/?fbid=... and permalink.php?story_fbid=....
            # Without this, mine_post() falls back to the first feedback
            # block on the page, which may belong to a related story.
            token = extract_post_id(normalize_post_url(post_url))
            try:
                objs = embedded.objects_from(captured, page.content())
                detail["embedded"] = embedded.mine_post(objs, token)
                log.info("    page data: %s", embedded.summarize_found(detail["embedded"]))
            except Exception as exc:
                detail["warnings"].append(f"page-data mining failed: {exc}")

            # ---- on-screen fallback for the reaction split
            e = detail["embedded"] or {}
            if cfg.get("collect_reaction_breakdown", True) and not e.get("reactions_breakdown"):
                detail["reaction_tabs"] = self._read_reaction_tabs(page)

            self._dump_debug(page, debug_dir, token or "", captured, detail["embedded"] or {})
            if detail["raw"] is None and not detail["comments_raw"]:
                detail["warnings"].append("Post page returned no readable content.")
                if cfg.get("save_debug_on_empty", True):
                    self._save_debug(page, debug_dir, f"detail_empty_{int(time.time())}")
        except PlaywrightTimeout as exc:
            detail["warnings"].append(f"timeout opening post: {exc}")
        finally:
            try:
                page.close()
            except PlaywrightError:
                pass
        return detail
