"""Playwright wrapper: session handling, login persistence, scrolling + tweet extraction."""
import asyncio
import logging
import random
import re
import time
from pathlib import Path
from typing import Optional

from playwright.async_api import async_playwright

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

HREF_ID_RE = re.compile(r"/status/(\d+)")

# Exit code of main.py when X throttles/restricts the account (EX_TEMPFAIL: "try again
# later"). The scheduler in social_media/main.py reads it, pauses the crawl for a
# cooldown and then resumes the target cycle where it stopped.
EXIT_RATE_LIMITED = 75

# Pages X sends a throttled/restricted account to instead of the real page.
RESTRICTED_URL_PARTS = ("/account/access", "/account/suspended")
# Visible text on an empty timeline that means "limited", not "no posts".
LIMIT_TEXTS = (
    "rate limit exceeded",
    "you are rate limited",
    "temporarily restricted",
    "unusual activity",
    "account has been locked",
    "account is locked",
)


class XRateLimited(Exception):
    """X is throttling or restricting this account right now; keep pushing and it only
    gets worse (a restriction was followed by a revoked login). Stop and wait."""


def tweet_id_from_href(href: Optional[str]) -> Optional[str]:
    m = HREF_ID_RE.search(href or "")
    return m.group(1) if m else None


def _upgrade_photo(url: str) -> str:
    """pbs.twimg.com thumbnails -> original-resolution URL."""
    if "name=" in url:
        return re.sub(r"name=\w+", "name=orig", url)
    return url + ("&" if "?" in url else "?") + "name=orig"


def _media_from_legacy(legacy: dict) -> list:
    """Build media entries (photo / video / gif with direct file URLs) from an API tweet."""
    ents = (legacy.get("extended_entities") or legacy.get("entities") or {}).get("media") or []
    out = []
    for m in ents:
        mtype = m.get("type")
        thumb = m.get("media_url_https")
        if mtype == "photo":
            if thumb:
                out.append({"type": "photo", "url": _upgrade_photo(thumb), "thumbnail_url": thumb})
        elif mtype in ("video", "animated_gif"):
            info = m.get("video_info") or {}
            variants = [v for v in info.get("variants", []) if v.get("url")]
            mp4 = [v for v in variants if v.get("content_type") == "video/mp4"]
            best = max(mp4, key=lambda v: v.get("bitrate", 0), default=None)
            url = (best or (variants[0] if variants else {})).get("url")
            out.append({
                "type": mtype,
                "url": url,  # highest-bitrate mp4 (or HLS playlist if no mp4 exists)
                "thumbnail_url": thumb,
                "duration_ms": info.get("duration_millis"),
                "variants": [{"url": v["url"], "bitrate": v.get("bitrate"),
                              "content_type": v.get("content_type")} for v in variants],
            })
    return out


def _user_from_node(node: dict) -> Optional[dict]:
    """If this GraphQL node is a user object, return its profile fields."""
    legacy = node.get("legacy")
    core = node.get("core") if isinstance(node.get("core"), dict) else {}
    if not isinstance(legacy, dict) or not node.get("rest_id"):
        return None
    name = legacy.get("screen_name") or core.get("screen_name")
    if not name or legacy.get("followers_count") is None:
        return None
    avatar = node.get("avatar") if isinstance(node.get("avatar"), dict) else {}
    img = avatar.get("image_url") or legacy.get("profile_image_url_https")
    if img:
        img = re.sub(r"_(normal|bigger|mini)(\.\w+)$", r"_400x400\2", img)
    ver = node.get("verification") if isinstance(node.get("verification"), dict) else {}
    return {
        "user_id": str(node["rest_id"]),
        "username": name,
        "display_name": core.get("name") or legacy.get("name"),
        "verified": bool(node.get("is_blue_verified") or legacy.get("verified")
                         or ver.get("verified")),
        "followers_count": legacy.get("followers_count"),
        "following_count": legacy.get("friends_count"),
        "profile_image_url": img,
        "created_at": core.get("created_at") or legacy.get("created_at"),
    }


def _walk_for_media(node, out: dict, meta: Optional[dict] = None,
                    users: Optional[dict] = None):
    """Recursively find tweet objects in a GraphQL payload and record their media
    (and, if `meta` is given, reply/conversation ids)."""
    if isinstance(node, dict):
        legacy = node.get("legacy")
        rid = node.get("rest_id")
        if users is not None:
            u = _user_from_node(node)
            if u:
                users[u["username"].lower()] = u
        if rid and isinstance(legacy, dict):
            media = _media_from_legacy(legacy)
            if media:
                out[str(rid)] = media
            if meta is not None and "conversation_id_str" in legacy:
                meta[str(rid)] = {
                    "in_reply_to_id": legacy.get("in_reply_to_status_id_str"),
                    "conversation_id": legacy.get("conversation_id_str"),
                }
        for v in node.values():
            _walk_for_media(v, out, meta, users)
    elif isinstance(node, list):
        for v in node:
            _walk_for_media(v, out, meta, users)


# Runs inside the page: reads every tweet <article> currently in the DOM.
EXTRACT_JS = """
() => Array.from(document.querySelectorAll('article[data-testid="tweet"]')).map(a => {
  const timeEl = a.querySelector('time');
  const link = timeEl ? timeEl.closest('a') : null;
  const userBlock = a.querySelector('[data-testid="User-Name"]');
  const textEl = a.querySelector('[data-testid="tweetText"]');
  const group = a.querySelector('div[role="group"][aria-label]');
  const social = a.querySelector('[data-testid="socialContext"]');
  return {
    href: link ? link.getAttribute('href') : null,
    datetime: timeEl ? timeEl.getAttribute('datetime') : null,
    user_block: userBlock ? userBlock.innerText : null,
    text: textEl ? textEl.innerText : '',
    lang: textEl ? textEl.getAttribute('lang') : null,
    links: textEl ? Array.from(textEl.querySelectorAll('a')).map(x => x.href) : [],
    metrics_label: group ? group.getAttribute('aria-label') : null,
    social_context: social ? social.innerText : null,
    media: Array.from(a.querySelectorAll('[data-testid="tweetPhoto"] img')).map(i => i.src),
    videos: Array.from(a.querySelectorAll('video')).map(v => ({src: v.currentSrc || v.src || '', poster: v.poster || ''})),
    has_video: !!a.querySelector('video'),
  };
})
"""


class BrowserClient:
    def __init__(
        self,
        headless: bool = True,
        state_path: str = "config/storage_state.json",
        auth_token: Optional[str] = None,
        ct0: Optional[str] = None,
        delay_range: tuple = (2.0, 4.0),
    ):
        self.headless = headless
        self.state_path = Path(state_path)
        self.auth_token = auth_token
        self.ct0 = ct0
        self.delay_range = delay_range
        self._pw = None
        self.browser = None
        self.context = None
        # tweet_id -> media list, filled from X's own API responses while pages load
        self.api_media: dict = {}
        # tweet_id -> {in_reply_to_id, conversation_id}
        self.api_meta: dict = {}
        # lower-case username -> profile fields (user_id, exact counts, verified, avatar...)
        self.api_users: dict = {}
        # Set (once) when X throttles/restricts the account; crawlers stop on it.
        self.limit_reason: Optional[str] = None
        self._last_429 = 0.0

    # ------------------------------------------------------------------ lifecycle
    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def start(self):
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch(headless=self.headless)

        kwargs = dict(
            viewport={"width": 1280, "height": 1000},
            locale="en-US",
            user_agent=USER_AGENT,
        )
        has_state = self.state_path.exists()
        if has_state:
            kwargs["storage_state"] = str(self.state_path)
        self.context = await self.browser.new_context(**kwargs)
        self.context.on("response", self._on_response)

        if not has_state and self.auth_token:
            cookies = [
                {"name": "auth_token", "value": self.auth_token,
                 "domain": ".x.com", "path": "/", "secure": True, "httpOnly": True},
            ]
            if self.ct0:
                cookies.append({"name": "ct0", "value": self.ct0,
                                "domain": ".x.com", "path": "/", "secure": True})
            await self.context.add_cookies(cookies)

        await self._ensure_logged_in()

    async def close(self):
        try:
            if self.context:
                await self.context.close()
            if self.browser:
                await self.browser.close()
        finally:
            if self._pw:
                await self._pw.stop()

    # ------------------------------------------------------------------ auth
    async def _is_logged_in(self, page) -> bool:
        try:
            await page.wait_for_selector(
                'a[data-testid="AppTabBar_Home_Link"]', timeout=10_000
            )
            return True
        except Exception:
            return False

    async def _ensure_logged_in(self):
        page = await self.context.new_page()
        try:
            await page.goto("https://x.com/home", wait_until="domcontentloaded")
            if await self._is_logged_in(page):
                log.info("Session is logged in.")
                await self._save_state()
                return

            if any(p in (page.url or "") for p in RESTRICTED_URL_PARTS):
                raise XRateLimited(f"X restricted the account at login (redirected to {page.url})")

            if self.headless:
                raise RuntimeError(
                    "Not logged in. Either set X_AUTH_TOKEN (+ X_CT0) in .env, or run "
                    "`python main.py --no-headless` once and log in manually."
                )

            log.info("Please log in manually in the opened browser (waiting up to 5 min)...")
            await page.goto("https://x.com/i/flow/login")
            await page.wait_for_selector(
                'a[data-testid="AppTabBar_Home_Link"]', timeout=300_000
            )
            log.info("Login detected.")
            await self._save_state()
        finally:
            await page.close()

    async def _save_state(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        await self.context.storage_state(path=str(self.state_path))

    # ------------------------------------------------------------------ helpers
    async def new_page(self):
        return await self.context.new_page()

    async def note_limit(self, page) -> bool:
        """Call when a page gave no usable content. True (and self.limit_reason set) if the
        cause is X throttling/restricting the account rather than an empty/missing page."""
        if self.limit_reason:
            return True
        reason = None
        url = page.url or ""
        if any(p in url for p in RESTRICTED_URL_PARTS):
            reason = f"X redirected to {url}"
        elif time.monotonic() - self._last_429 < 60:
            reason = "X API answered HTTP 429 (rate limit)"
        else:
            try:
                body = (await page.locator("body").inner_text(timeout=3000)).lower()
                hit = next((t for t in LIMIT_TEXTS if t in body), None)
                if hit:
                    reason = f"X page says {hit!r}"
            except Exception:
                pass
        if reason:
            self.limit_reason = reason
            log.warning("X rate limit / restriction detected: %s", reason)
            return True
        return False

    async def sleep(self, scale: float = 1.0):
        await asyncio.sleep(random.uniform(*self.delay_range) * scale)

    async def _click_retry_if_present(self, page):
        try:
            btn = page.locator('button:has-text("Retry")')
            if await btn.count() > 0:
                await btn.first.click()
                await self.sleep()
        except Exception:
            pass

    async def _on_response(self, resp):
        """Capture media (incl. real video file URLs) from X's GraphQL JSON."""
        try:
            if "/i/api/graphql/" not in resp.url:
                return
            if resp.status == 429:
                self._last_429 = time.monotonic()
                return
            if resp.status != 200:
                return
            data = await resp.json()
            _walk_for_media(data, self.api_media, self.api_meta, self.api_users)
        except Exception:
            pass  # body unavailable / not JSON -> DOM fallback is used

    def _attach_media(self, raw_tweets: list):
        """Set t['media'] to a list of {type,url,...}; prefer API data, fall back to DOM."""
        for t in raw_tweets:
            tid = tweet_id_from_href(t.get("href"))
            t.update(self.api_meta.get(tid) or {})
            if tid and tid in self.api_media:
                t["media"] = self.api_media[tid]
                continue
            media = [{"type": "photo", "url": _upgrade_photo(src), "thumbnail_url": src}
                     for src in (t.get("media") or []) if src.startswith("http")]
            for v in t.get("videos") or []:
                src = v.get("src") or ""
                media.append({"type": "video",
                              "url": src if src.startswith("http") else None,  # blob: = unusable
                              "thumbnail_url": v.get("poster") or None})
            if any(m["type"] == "video" and not m["url"] for m in media):
                log.warning("Video URL not captured for %s (only thumbnail)", t.get("href"))
            t["media"] = media

    async def extract_tweets(self, page) -> list:
        """One-shot read of every tweet currently rendered (used for single-post pages)."""
        batch = await page.evaluate(EXTRACT_JS)
        await asyncio.sleep(1.5)  # let the API response carrying media land
        self._attach_media(batch)
        return batch

    async def collect_tweets(self, page, max_posts: int, max_idle_scrolls: int = 6,
                             known_ids: Optional[set] = None,
                             stop_after_known: Optional[int] = None,
                             on_scroll=None) -> list:
        """Scroll the current timeline/search page and return raw tweet dicts.

        X virtualises the list (old tweets are removed from the DOM), so we
        harvest after every scroll and merge by tweet href.

        known_ids: tweet ids already stored -> skipped (they don't count towards max_posts).
        stop_after_known: stop scrolling after this many consecutive known tweets
            (pinned posts ignored). Only valid for newest-first feeds.
        on_scroll: optional async callable(page) run after every scroll
            (used to click "Show more replies").
        """
        known_ids = known_ids or set()
        try:
            await page.wait_for_selector('article[data-testid="tweet"]', timeout=20_000)
        except Exception:
            log.warning("No tweets rendered on %s", page.url)
            await self.note_limit(page)
            return []

        collected: dict = {}
        seen: set = set()
        skipped = known_run = idle = 0
        while len(collected) < max_posts and idle < max_idle_scrolls:
            batch = await page.evaluate(EXTRACT_JS)
            new = 0
            for t in batch:
                key = t.get("href")
                if not key or key in seen:
                    continue
                seen.add(key)
                new += 1
                if tweet_id_from_href(key) in known_ids:
                    skipped += 1
                    if "pinned" not in (t.get("social_context") or "").lower():
                        known_run += 1
                    continue
                known_run = 0
                collected[key] = t
            idle = 0 if new else idle + 1
            log.debug("collected=%d (+%d) skipped=%d idle=%d", len(collected), new, skipped, idle)

            if stop_after_known and known_run >= stop_after_known:
                log.info("  reached already-scraped posts, stopping early")
                break

            await page.evaluate("window.scrollBy(0, window.innerHeight * 0.9)")
            await self.sleep(0.6)
            await self._click_retry_if_present(page)
            if on_scroll:
                await on_scroll(page)

        if skipped:
            log.info("  skipped %d already-scraped tweets", skipped)
        await asyncio.sleep(1.0)
        result = list(collected.values())[:max_posts]
        self._attach_media(result)
        return result
