"""Browser launch + login-session helpers shared by main.py and save_session.py.

Why a persistent profile: Facebook ties a login to the browser it was created in. A bare cookie file
(storage_state) replayed in a *different-looking* browser (e.g. headless, "HeadlessChrome" user agent)
is often rejected -> the login page is served instead of the post. A real profile folder
(auth/profile) keeps cookies, local storage and device identity exactly as the login created them.
"""
from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("fbmonitor.session")

_ARGS = ["--disable-blink-features=AutomationControlled"]


def clean_user_agent(ua: str) -> str:
    """Headless Chromium announces itself as 'HeadlessChrome'; present it as a normal Chrome."""
    return ua.replace("HeadlessChrome", "Chrome")


def has_login_cookie(context) -> bool:
    try:
        return any(c.get("name") == "c_user" for c in context.cookies("https://www.facebook.com"))
    except Exception:
        return False


def launch_context(pw, cfg: dict, headless: bool):
    """Return (context, browser_or_None, user_agent). Persistent profile if cfg['user_data_dir'] is set."""
    channel = cfg.get("browser_channel") or None
    base = dict(
        locale=cfg.get("locale", "en-US"),
        timezone_id=cfg.get("timezone_id", "UTC"),
        viewport=cfg.get("viewport", {"width": 1366, "height": 900}),
    )

    def launch(ua: str | None):
        kw = dict(base)
        if ua:
            kw["user_agent"] = ua
        profile = cfg.get("user_data_dir")
        if profile:
            Path(profile).mkdir(parents=True, exist_ok=True)
            ctx = pw.chromium.launch_persistent_context(
                str(profile), headless=headless, channel=channel, args=_ARGS, **kw)
            return ctx, None
        browser = pw.chromium.launch(headless=headless, channel=channel, args=_ARGS)
        state = cfg.get("storage_state_path")
        if state and Path(state).is_file():
            kw["storage_state"] = str(state)
        return browser.new_context(**kw), browser

    ua = cfg.get("user_agent")
    ctx, browser = launch(ua)
    if not ua:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        real = page.evaluate("navigator.userAgent")
        if "Headless" in real:                      # relaunch once with a normal-looking user agent
            ctx.close()
            if browser:
                browser.close()
            ua = clean_user_agent(real)
            ctx, browser = launch(ua)
        else:
            ua = real
    return ctx, browser, ua
