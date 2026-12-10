"""Multi-account Instagram session validator & Playwright backup session builder.

Keeps the primary `data/sessions/session.json` first so working runs see zero change.
If `session.json` expires or hits a login/challenge redirect, rotates through cached
`session_<username>.json` files and (if needed) logs into backup accounts configured
in `config/accounts.json`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from pathlib import Path
from typing import Optional

log = logging.getLogger("instagram.session_pool")

ROOT = Path(__file__).resolve().parent.parent
SESSIONS_DIR = ROOT / "data" / "sessions"
PRIMARY_SESSION = SESSIONS_DIR / "session.json"
ACCOUNTS_FILE = ROOT / "config" / "accounts.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _account_session_path(username: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", username.strip())
    return SESSIONS_DIR / f"session_{safe}.json"


def load_accounts() -> list[dict]:
    if not ACCOUNTS_FILE.exists():
        return []
    try:
        rows = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
        return [
            r for r in rows
            if isinstance(r, dict) and r.get("enabled", True) and r.get("username") and r.get("password")
        ]
    except Exception as exc:
        log.warning("Could not read %s: %s", ACCOUNTS_FILE, exc)
        return []


def candidate_session_files() -> list[Path]:
    files: list[Path] = []
    if PRIMARY_SESSION.exists():
        files.append(PRIMARY_SESSION)
    if SESSIONS_DIR.exists():
        for p in sorted(SESSIONS_DIR.glob("session_*.json")):
            if p not in files:
                files.append(p)
    return files


async def is_context_logged_in(context, timeout_ms: int = 25_000) -> tuple[bool, str]:
    """Check whether `context` holds a live Instagram session (has `sessionid` + not login/challenge)."""
    cookies = await context.cookies("https://www.instagram.com/")
    has_sid = any(c.get("name") == "sessionid" and c.get("value") for c in cookies)
    if not has_sid:
        return False, "missing sessionid cookie"

    page = await context.new_page()
    try:
        await page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=timeout_ms)
        await page.wait_for_timeout(3000)
        url = (page.url or "").lower()
        if any(bad in url for bad in ("/accounts/login", "/challenge", "/accounts/suspended")):
            return False, f"redirected to {page.url}"
        login_form = await page.locator('input[name="username"]').count()
        if login_form > 0:
            return False, "login form visible on instagram.com"
        return True, "ok"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        await page.close()


async def login_account_to_session(
    browser,
    username: str,
    password: str,
    *,
    save_as_primary: bool = False,
) -> tuple[bool, Optional[Path], str]:
    """Attempt clean Playwright login for one Instagram account and save session_<user>.json."""
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    ctx = await browser.new_context(viewport={"width": 1920, "height": 1080}, user_agent=USER_AGENT)
    page = await ctx.new_page()
    try:
        await page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded", timeout=45_000)
        await page.wait_for_timeout(3000)

        # Dismiss cookie consent popup if present
        for btn_text in ("Allow all cookies", "Allow essential and optional cookies", "Only allow essential cookies"):
            btn = page.get_by_role("button", name=btn_text)
            if await btn.count() > 0:
                try:
                    await btn.first.click(timeout=2000)
                    await page.wait_for_timeout(1000)
                    break
                except Exception:
                    pass

        u_inp = page.locator('input[name="username"], input[name="email"]').first
        p_inp = page.locator('input[name="password"], input[name="pass"]').first
        await u_inp.wait_for(state="visible", timeout=20_000)
        await u_inp.fill(username)
        await p_inp.fill(password)

        submit = page.locator('button[type="submit"], div[role="button"]:has-text("Log in")').first
        if await submit.count() > 0:
            await submit.click()
        else:
            await page.keyboard.press("Enter")

        await page.wait_for_timeout(7000)
        url = (page.url or "").lower()
        body_text = ""
        try:
            body_text = (await page.locator("body").inner_text(timeout=3000))[:240].replace("\n", " | ")
        except Exception:
            pass

        if any(bad in url for bad in ("/challenge", "/two_factor", "/accounts/suspended", "auth_platform")):
            return False, None, f"challenge/verification at {page.url} ({body_text[:120]})"

        cookies = await ctx.cookies("https://www.instagram.com/")
        has_sid = any(c.get("name") == "sessionid" and c.get("value") for c in cookies)
        if not has_sid:
            return False, None, f"no sessionid cookie (url={page.url} text={body_text[:120]})"

        target_path = _account_session_path(username)
        await ctx.storage_state(path=str(target_path))
        try:
            os.chmod(target_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        if save_as_primary:
            await ctx.storage_state(path=str(PRIMARY_SESSION))
        return True, target_path, f"logged in cleanly -> {target_path.name}"
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {exc}"
    finally:
        await page.close()
        await ctx.close()


async def open_healthy_context(browser, user_agent: Optional[str] = None):
    """Return `(context, session_source_label)` from the first working session or account pool."""
    ua = user_agent or USER_AGENT

    for sess_path in candidate_session_files():
        ctx = await browser.new_context(
            storage_state=str(sess_path),
            viewport={"width": 1920, "height": 1080},
            user_agent=ua,
        )
        ok, reason = await is_context_logged_in(ctx)
        if ok:
            return ctx, sess_path.name
        log.warning("Instagram session %s invalid (%s); trying next...", sess_path.name, reason)
        await ctx.close()

    for acct in load_accounts():
        username = acct["username"]
        ok, saved_path, msg = await login_account_to_session(
            browser, username, acct["password"], save_as_primary=True
        )
        if ok and saved_path is not None:
            ctx = await browser.new_context(
                storage_state=str(saved_path),
                viewport={"width": 1920, "height": 1080},
                user_agent=ua,
            )
            return ctx, saved_path.name
        log.warning("Instagram backup login %r failed: %s", username, msg)

    raise RuntimeError(
        "All Instagram sessions and backup accounts failed/require verification."
    )
