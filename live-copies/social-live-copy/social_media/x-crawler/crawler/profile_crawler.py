"""Profile crawler: scrape a user's profile info + recent posts."""
import asyncio
import logging
import re
from datetime import datetime

log = logging.getLogger(__name__)

PROFILE_JS = """
() => {
  const txt = sel => { const e = document.querySelector(sel); return e ? e.innerText : null; };
  const count = href => {
    const e = document.querySelector(`a[href$="/${href}"]`);
    return e ? e.innerText : null;
  };
  const av = document.querySelector('a[href$="/photo"] img');
  return {
    display_name: (txt('[data-testid="UserName"]') || '').split('\\n')[0] || null,
    bio: txt('[data-testid="UserDescription"]'),
    location: txt('[data-testid="UserLocation"]'),
    joined: txt('[data-testid="UserJoinDate"]'),
    following: count('following'),
    followers: count('verified_followers') || count('followers'),
    verified: !!document.querySelector('[data-testid="UserName"] [data-testid="icon-verified"]'),
    avatar: av ? av.src : null,
  };
}
"""

_NUM_RE = re.compile(r"([\d.,]+)\s*([KMB]?)", re.I)


def _num(text):
    """'1.2M Followers' -> 1200000, '3,450' -> 3450, None -> None"""
    m = _NUM_RE.search(text or "")
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return int(v * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()])


def _join_date(api_created, dom_joined):
    """-> 'YYYY-MM-DD' or None. API gives the exact day; the page only 'Joined March 2009'."""
    if api_created:
        for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                return datetime.strptime(api_created, fmt).date().isoformat()
            except ValueError:
                pass
    m = re.search(r"([A-Za-z]+ \d{4})", dom_joined or "")
    if m:
        try:
            return datetime.strptime(m.group(1), "%B %Y").date().isoformat()
        except ValueError:
            pass
    return None


def build_profile(username: str, dom: dict, api: dict) -> dict:
    """Combine page data with X's API data (API wins: exact counts + user_id)."""
    dom, api = dom or {}, api or {}
    pick = lambda a, b: a if a is not None else b
    return {
        "username": username,
        "url": f"https://x.com/{username}",
        "user_id": api.get("user_id"),
        "display_name": api.get("display_name") or dom.get("display_name"),
        "bio": dom.get("bio"),
        "location": dom.get("location"),
        "verified": pick(api.get("verified"), dom.get("verified")),
        "followers_count": pick(api.get("followers_count"), _num(dom.get("followers"))),
        "following_count": pick(api.get("following_count"), _num(dom.get("following"))),
        "join_date": _join_date(api.get("created_at"), dom.get("joined")),
        "profile_image_url": api.get("profile_image_url") or dom.get("avatar"),
    }


class ProfileCrawler:
    def __init__(self, client, max_posts: int = 100,
                 known_ids: set = None, known_profiles: set = None):
        self.client = client
        self.max_posts = max_posts
        self.known_ids = known_ids or set()
        # lower-cased usernames whose profile info is already stored
        self.known_profiles = known_profiles or set()

    async def crawl(self, usernames: list):
        """Returns (tweets, profiles).

        Every crawled account yields a profile entry: full info the first time, and a
        light entry (known=True, just posts_last_run) when the info is already stored.
        """
        tweets, profiles = [], []
        page = await self.client.new_page()
        try:
            for username in usernames:
                username = username.lstrip("@").strip()
                if not username:
                    continue
                log.info("Profile crawl: @%s", username)
                try:
                    await page.goto(f"https://x.com/{username}", wait_until="domcontentloaded")
                    await self.client.sleep(0.8)

                    body = (await page.inner_text("body"))[:3000].lower()
                    if "this account doesn" in body or "account suspended" in body:
                        log.warning("@%s does not exist or is suspended", username)
                        continue

                    # Refresh profile fields/counts on every monitoring pass.
                    try:
                        await page.wait_for_selector('[data-testid="UserName"]',
                                                     timeout=15_000)
                    except Exception:
                        pass
                    dom = await page.evaluate(PROFILE_JS)
                    await asyncio.sleep(1.0)  # let the API response with user_id land
                    info = build_profile(username, dom,
                                         self.client.api_users.get(username.lower()))
                    info["known"] = False
                    profiles.append(info)

                    # only posts we don't have yet; stop once we reach ones we do
                    # Monitoring mode: include already-known posts so their metrics and
                    # availability can be refreshed on every run. Do not stop at known IDs.
                    raw = await self.client.collect_tweets(
                        page, self.max_posts, known_ids=set(), stop_after_known=None)
                    if self.client.limit_reason:
                        # The page never loaded (X limited us): don't store an empty snapshot
                        # and don't hit the remaining profiles.
                        profiles.pop()
                        log.warning("Stopping profile crawl at @%s: %s", username, self.client.limit_reason)
                        break
                    info["posts_last_run"] = len(raw)
                except Exception as e:
                    log.error("Profile @%s failed: %s", username, e)
                    continue

                for t in raw:
                    t["source_type"] = "profile"
                    t["source_value"] = username
                log.info("  -> %d tweets from @%s", len(raw), username)
                tweets.extend(raw)
                await self.client.sleep(1.5)
        finally:
            await page.close()
        return tweets, profiles
