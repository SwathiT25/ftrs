#!/usr/bin/env python3
"""Log in to Facebook ONCE by hand. The login is kept in a real browser profile (auth/profile)
that main.py reuses, so Facebook sees the same browser both times.

    uv run python save_session.py

A browser window opens on the Facebook login page. Log in completely (2-step / "Is this you?"
screens too). The script notices the login by itself, saves it and closes the window.
Do NOT close the window yourself and do not press anything in the terminal.

Use a dedicated account. auth/ contains your login - never share it or commit it.
"""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from extractor.session import launch_context

ROOT = Path(__file__).resolve().parent
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
cfg["user_data_dir"] = str(ROOT / (cfg.get("user_data_dir") or "auth/profile"))
STATE = ROOT / "auth" / "state.json"
WAIT_MINUTES = 15


def logged_in(context) -> bool | None:
    """True/False, or None if the browser window was closed."""
    try:
        return any(c["name"] == "c_user" for c in context.cookies("https://www.facebook.com"))
    except Exception:
        return None


ok = False
with sync_playwright() as pw:
    context, browser, ua = launch_context(pw, cfg, headless=False)
    print("Browser identity:", ua)
    page = context.pages[0] if context.pages else context.new_page()
    page.goto("https://www.facebook.com/login")
    print(f"\nLog in in the browser window (waiting up to {WAIT_MINUTES} minutes).")
    print("Finish every security screen. This script continues by itself - do not close the window.\n")

    deadline = time.time() + WAIT_MINUTES * 60
    while time.time() < deadline:
        state = logged_in(context)
        if state is None:
            print("The browser window was closed before the login was detected.")
            break
        if state:
            print("Login detected - letting Facebook finish setting up the session...")
            time.sleep(6)
            try:
                page.goto("https://www.facebook.com/", wait_until="domcontentloaded")
                time.sleep(3)
                context.storage_state(path=str(STATE))     # backup copy
            except Exception:
                pass
            ok = True
            break
        time.sleep(2)

    try:
        context.close()
        if browser:
            browser.close()
    except Exception:
        pass

if ok:
    print("\nLogin saved to auth/profile.\nNow run:  uv run python main.py --check-login")
else:
    print("\nNo Facebook login was detected. Run this script again, log in completely "
          "and leave the window open until it closes by itself.")
    sys.exit(1)
