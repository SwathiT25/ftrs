"""Playwright wrapper: session handling, login persistence, scrolling + tweet extraction."""
import asyncio
import json
import logging
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Optional

from playwright.async_api import async_playwright

log = logging.getLogger(__name__)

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
        delay_range: Optional[tuple] = None,
        proxy: Optional[str] = None,
        channel: Optional[str] = None,
        allow_manual_login: Optional[bool] = None,
    ):
        self.headless = headless
        self.state_path = Path(state_path)
        self.auth_token = auth_token or os.getenv("X_AUTH_TOKEN")
        self.ct0 = ct0 or os.getenv("X_CT0")
        self.proxy = proxy if proxy is not None else (os.getenv("X_PROXY") or "").strip() or None
        self.channel = channel if channel is not None else (os.getenv("X_BROWSER_CHANNEL") or "").strip() or None
        self.allow_manual_login = (
            bool(allow_manual_login)
            if allow_manual_login is not None
            else (os.getenv("X_ALLOW_MANUAL_LOGIN", "").lower() == "true")
        )
        if delay_range is None:
            d_min = float(os.getenv("X_DELAY_MIN", "3.5"))
            d_max = float(os.getenv("X_DELAY_MAX", "7.0"))
            self.delay_range = (d_min, d_max)
        else:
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

    def _cookie_dicts(self, auth_token: str, ct0: Optional[str]) -> list[dict]:
        cookies = [
            {"name": "auth_token", "value": auth_token,
             "domain": ".x.com", "path": "/", "secure": True, "httpOnly": True},
        ]
        if ct0:
            cookies.append({"name": "ct0", "value": ct0,
                            "domain": ".x.com", "path": "/", "secure": True})
        return cookies

    def _load_cookie_candidates(self) -> list[tuple[str, Optional[str], str]]:
        """Collect candidate (auth_token, ct0, label) pairs configured in env."""
        candidates: list[tuple[str, Optional[str], str]] = []
        seen: set[str] = set()

        def _add(token: Optional[str], ct0: Optional[str], label: str) -> None:
            tok = (token or "").strip()
            if not tok or tok in seen:
                return
            seen.add(tok)
            candidates.append((tok, (ct0 or "").strip() or None, label))

        _add(self.auth_token, self.ct0, "primary X_AUTH_TOKEN")
        for idx in range(1, 11):
            _add(os.getenv(f"X_AUTH_TOKEN_{idx}"), os.getenv(f"X_CT0_{idx}"), f"X_AUTH_TOKEN_{idx}")
        _add(os.getenv("X_AUTH_TOKEN_BACKUP"), os.getenv("X_CT0_BACKUP"), "X_AUTH_TOKEN_BACKUP")

        raw_pool = (os.getenv("X_COOKIE_SESSIONS") or "").strip()
        if raw_pool:
            if raw_pool.startswith("["):
                try:
                    for i, entry in enumerate(json.loads(raw_pool), 1):
                        if isinstance(entry, dict):
                            _add(entry.get("auth_token"), entry.get("ct0"), f"X_COOKIE_SESSIONS[{i}]")
                except Exception as exc:
                    log.warning("Could not parse JSON X_COOKIE_SESSIONS: %s", exc)
            else:
                for i, pair in enumerate(raw_pool.split(";"), 1):
                    if ":" in pair:
                        tok, ct = pair.split(":", 1)
                        _add(tok, ct, f"X_COOKIE_SESSIONS[{i}]")
        return candidates

    async def _open_context(self, *, use_saved_state: bool, cookies: Optional[list[dict]] = None):
        """Create a Playwright context (optionally reusing storage_state.json and/or cookies)."""
        kwargs: dict = dict(
            viewport={"width": 1280, "height": 1000},
            locale="en-US",
        )
        if use_saved_state and self.state_path.exists():
            kwargs["storage_state"] = str(self.state_path)
        ctx = await self.browser.new_context(**kwargs)
        ctx.on("response", self._on_response)
        if cookies:
            await ctx.add_cookies(cookies)
        return ctx

    async def _reset_context(self, *, use_saved_state: bool, cookies: Optional[list[dict]] = None):
        if self.context is not None:
            try:
                await self.context.close()
            except Exception:
                pass
        self.context = await self._open_context(use_saved_state=use_saved_state, cookies=cookies)
        return self.context

    async def start(self):
        self._pw = await async_playwright().start()
        launch_kwargs: dict = {
            "headless": self.headless,
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if self.channel and self.channel != "chromium":
            launch_kwargs["channel"] = self.channel
        if self.proxy:
            launch_kwargs["proxy"] = {"server": self.proxy}

        self.browser = await self._pw.chromium.launch(**launch_kwargs)
        initial_cookies = self._cookie_dicts(self.auth_token, self.ct0) if self.auth_token else None
        self.context = await self._open_context(use_saved_state=True, cookies=initial_cookies)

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
        """True only when X shows the logged-in app shell. (A looser check - 'any x.com URL that is not
        /login' - reported 'Session is logged in' while X served the logged-out landing page, so a
        revoked auth_token went unnoticed and every profile came back with 0 tweets.)"""
        url = page.url or ""
        if "/i/flow/login" in url or "/login" in url or any(p in url for p in RESTRICTED_URL_PARTS):
            return False
        try:
            await page.wait_for_selector(
                'a[data-testid="AppTabBar_Home_Link"], [data-testid="SideNav_AccountSwitcher_Button"]',
                timeout=15_000,
            )
            return True
        except Exception:
            return False

    async def _persist_cookies_to_env(self) -> None:
        """If .env exists and fresh auth_token/ct0 cookies were obtained, update them in .env."""
        try:
            cookies = await self.context.cookies("https://x.com")
            by_name = {c.get("name"): c.get("value") for c in cookies}
            new_auth = by_name.get("auth_token")
            new_ct0 = by_name.get("ct0")
            if not new_auth:
                return
            env_path = Path(__file__).resolve().parent.parent / ".env"
            if not env_path.exists():
                return
            lines = env_path.read_text(encoding="utf-8").splitlines()
            out = []
            seen_auth = seen_ct0 = False
            for ln in lines:
                if ln.startswith("X_AUTH_TOKEN="):
                    out.append(f"X_AUTH_TOKEN={new_auth}")
                    seen_auth = True
                elif ln.startswith("X_CT0=") and new_ct0:
                    out.append(f"X_CT0={new_ct0}")
                    seen_ct0 = True
                else:
                    out.append(ln)
            if not seen_auth:
                out.append(f"X_AUTH_TOKEN={new_auth}")
            if new_ct0 and not seen_ct0:
                out.append(f"X_CT0={new_ct0}")
            env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
        except Exception as exc:
            log.warning("Could not persist refreshed X cookies to .env: %s", exc)

    def _account_state_path(self, username: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", username.strip())
        return self.state_path.parent / "sessions" / f"state_{safe}.json"

    def _load_account_pool(self) -> list[dict]:
        """Load ordered list of X accounts from env X_ACCOUNTS / X_USERNAME or config/accounts.json."""
        accounts: list[dict] = []
        seen: set[str] = set()

        def _add(entry: dict) -> None:
            u = (entry.get("username") or "").strip()
            p = (entry.get("password") or "").strip()
            if not (u and p) or not entry.get("enabled", True) or u.lower() in seen:
                return
            seen.add(u.lower())
            accounts.append({
                "username": u,
                "password": p,
                "email": (entry.get("email") or os.getenv("X_EMAIL") or os.getenv("X_PHONE") or "").strip(),
                "totp_secret": (entry.get("totp_secret") or os.getenv("X_TOTP_SECRET") or "").strip(),
            })

        u_env = (os.getenv("X_USERNAME") or "").strip()
        p_env = (os.getenv("X_PASSWORD") or "").strip()
        if u_env and p_env:
            _add({"username": u_env, "password": p_env})

        raw_accounts = (os.getenv("X_ACCOUNTS") or "").strip()
        if raw_accounts:
            try:
                for entry in json.loads(raw_accounts):
                    if isinstance(entry, dict):
                        _add(entry)
            except Exception as exc:
                log.warning("Could not parse X_ACCOUNTS JSON: %s", exc)

        acct_file = Path(__file__).resolve().parent.parent / "config" / "accounts.json"
        if acct_file.exists():
            try:
                for entry in json.loads(acct_file.read_text(encoding="utf-8")):
                    if isinstance(entry, dict):
                        _add(entry)
            except Exception as exc:
                log.warning("Could not read %s: %s", acct_file, exc)
        return accounts

    async def _save_state(self, account_username: Optional[str] = None):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        await self.context.storage_state(path=str(self.state_path))
        if account_username:
            acct_state = self._account_state_path(account_username)
            acct_state.parent.mkdir(parents=True, exist_ok=True)
            await self.context.storage_state(path=str(acct_state))

    async def _auto_login_with_credentials(
        self,
        username: Optional[str] = None,
        password: Optional[str] = None,
        email_or_phone: str = "",
        totp_secret: str = "",
    ) -> bool:
        """Attempt automated login on x.com/i/flow/login using X_USERNAME/X_PASSWORD."""
        username = (username or os.getenv("X_USERNAME") or "").strip()
        password = (password or os.getenv("X_PASSWORD") or "").strip()
        if not (username and password):
            return False
        email_or_phone = (email_or_phone or os.getenv("X_EMAIL") or os.getenv("X_PHONE") or "").strip()
        totp_secret = (totp_secret or os.getenv("X_TOTP_SECRET") or "").strip()

        log.info("Attempting automatic X login for configured account %r...", username)
        await self._reset_context(use_saved_state=False)
        page = await self.context.new_page()
        try:
            await page.goto("https://x.com/i/flow/login", wait_until="domcontentloaded", timeout=30_000)
            user_input = page.locator(
                'input[name="username_or_email"], input[autocomplete*="username"], input[name="text"]'
            ).first
            await user_input.wait_for(timeout=20_000)
            await user_input.click()
            await user_input.fill(username)

            # X's /i/jf/onboarding/web step-1 DOM embeds a hidden password input at the same
            # bounding box, so click Continue unless classic single-step login is already active.
            pw_input = page.locator('input[name="password"], input[type="password"]').first
            if "/i/jf/onboarding/web" in (page.url or "") or not await pw_input.is_visible():
                cont_btn = page.get_by_role("button", name="Continue", exact=True).last
                if await cont_btn.count() > 0:
                    await cont_btn.click()
                else:
                    await page.keyboard.press("Enter")
                await page.wait_for_timeout(2000)

            try:
                if "/i/jf/onboarding/web" in (page.url or ""):
                    await page.wait_for_url("**login_enter_password**", timeout=8_000)
                await pw_input.wait_for(state="visible", timeout=6_000)
            except Exception:
                challenge = page.locator('input[data-testid="ocfEnterTextTextInput"], input[name="text"]').first
                if await challenge.count() > 0 and await challenge.is_visible():
                    hint = email_or_phone or (username if "@" not in username else "")
                    if hint:
                        await challenge.fill(hint)
                        await page.keyboard.press("Enter")
                        await page.wait_for_timeout(2000)
                await pw_input.wait_for(state="visible", timeout=12_000)

            await pw_input.click()
            await pw_input.fill(password)
            login_btn = page.get_by_role("button", name="Log in", exact=True).last
            cont_btn = page.get_by_role("button", name="Continue", exact=True).last
            if await login_btn.count() > 0 and await login_btn.is_visible():
                await login_btn.click()
            elif await cont_btn.count() > 0 and await cont_btn.is_visible():
                await cont_btn.click()
            else:
                await page.keyboard.press("Enter")
            await page.wait_for_timeout(4000)

            if not await self._is_logged_in(page) and totp_secret:
                totp_input = page.locator('input[data-testid="ocfEnterTextTextInput"], input[name="text"]').first
                if await totp_input.count() > 0:
                    try:
                        import pyotp
                        code = pyotp.TOTP(totp_secret).now()
                        await totp_input.fill(code)
                        await page.keyboard.press("Enter")
                        await page.wait_for_timeout(2500)
                    except ImportError:
                        log.warning("X_TOTP_SECRET is set but pyotp is not installed.")

            if await self._is_logged_in(page):
                log.info("Automatic X login succeeded for %r; saving fresh session state.", username)
                await self._save_state(account_username=username)
                await self._persist_cookies_to_env()
                return True
            log.warning("Automatic X login for %r did not reach home timeline (url=%s).", username, page.url)
            return False
        except Exception as exc:
            log.warning("Automatic X login attempt for %r failed: %s", username, exc)
            return False
        finally:
            await page.close()

    async def _ensure_logged_in(self):
        last_url = ""
        page = await self.context.new_page()
        try:
            await page.goto("https://x.com/home", wait_until="domcontentloaded")
            last_url = page.url or ""
            if await self._is_logged_in(page):
                log.info("Session is logged in.")
                await self._save_state()
                return
            if any(p in last_url for p in RESTRICTED_URL_PARTS):
                log.warning("Primary session restricted (%s); trying backup sessions/accounts.", last_url)
        finally:
            await page.close()

        # Tier 2: cached per-account session files in config/sessions/
        accounts = self._load_account_pool()
        for acct in accounts:
            st_path = self._account_state_path(acct["username"])
            if not st_path.exists():
                continue
            log.info("Trying cached session for %r (%s)...", acct["username"], st_path.name)
            await self._reset_context(use_saved_state=False)
            await self.context.close()
            self.context = await self.browser.new_context(
                viewport={"width": 1280, "height": 1000},
                locale="en-US",
                storage_state=str(st_path),
            )
            self.context.on("response", self._on_response)
            p_cached = await self.context.new_page()
            try:
                await p_cached.goto("https://x.com/home", wait_until="domcontentloaded")
                if await self._is_logged_in(p_cached):
                    log.info("Recovered X session cleanly from %s.", st_path.name)
                    await self._save_state(account_username=acct["username"])
                    await self._persist_cookies_to_env()
                    return
            finally:
                await p_cached.close()

        # Tier 3: clean cookie pairs configured in .env
        for tok, ct0, label in self._load_cookie_candidates():
            log.info("Saved session expired/invalid; retrying with fresh context using %s...", label)
            await self._reset_context(use_saved_state=False, cookies=self._cookie_dicts(tok, ct0))
            p2 = await self.context.new_page()
            try:
                await p2.goto("https://x.com/home", wait_until="domcontentloaded")
                last_url = p2.url or ""
                if await self._is_logged_in(p2):
                    log.info("Session recovered cleanly using %s.", label)
                    await self._save_state()
                    return
            finally:
                await p2.close()

        # Tier 4: programmatic login rotation across all configured accounts
        for acct in accounts:
            if await self._auto_login_with_credentials(
                username=acct["username"],
                password=acct["password"],
                email_or_phone=acct.get("email", ""),
                totp_secret=acct.get("totp_secret", ""),
            ):
                return

        # Tier 4: interactive manual login only when explicitly requested by a human (--no-headless / X_ALLOW_MANUAL_LOGIN=true)
        if not self.allow_manual_login:
            raise RuntimeError(
                f"Not logged in (x.com/home redirected to {last_url or 'logged-out page'}). "
                "Existing X_AUTH_TOKEN / storage_state.json cookies are expired/revoked and no "
                "X_USERNAME/X_PASSWORD credentials are set in x-crawler/.env. Set valid X_AUTH_TOKEN "
                "(+ X_CT0), backup X_AUTH_TOKEN_2/X_CT0_2, or X_USERNAME+X_PASSWORD in x-crawler/.env "
                "(or run `python x_login.py` once)."
            )

        page = await self.context.new_page()
        try:
            log.info("Please log in manually in the opened browser (waiting up to 5 min)...")
            await page.goto("https://x.com/i/flow/login")
            await page.wait_for_selector(
                'a[data-testid="AppTabBar_Home_Link"]', timeout=300_000
            )
            log.info("Login detected.")
            await self._save_state()
            await self._persist_cookies_to_env()
        finally:
            await page.close()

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
