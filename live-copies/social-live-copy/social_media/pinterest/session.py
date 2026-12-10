"""
pinterest/session.py
======================
One-off interactive helper: logs into Pinterest for real (a human has to
do this — see the big caveat below) using the SAME persistent browser
profile pinterest_daily_scraper_v2.py itself launches on every run
(PINTEREST_PROFILE_PATH, default pinterest/profiles/pinterest_001/),
then immediately runs a real keyword-scraping pass with that
now-authenticated profile — login and pin collection in one command.

WHAT THIS DOES NOT DO: it cannot fabricate a working login out of
nothing. If the account is currently forced into Pinterest's own
password-reset flow (redirects to .../password/reset/), that flow
normally requires access to the account's real email/SMS to complete —
a script can't do that step for you. This tool just opens a real,
visible browser window against the exact profile directory the scraper
uses, so a login (or password-reset) completed here is immediately
picked up by the scraper on its next run — no separate export/copy step
needed, unlike a portable session.json approach.

The scraping step below does NOT duplicate any scraping logic — it
imports pinterest_daily_scraper_v2.py as a module and calls its own
main() directly, after the login browser has fully closed (so the two
never touch the same live browser context; the scraper opens its own
fresh persistent context against the same now-logged-in profile
directory on disk).

Usage (on a machine with a real display):
    python session.py
"""

import os
from pathlib import Path

from dotenv import load_dotenv

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print(
        "playwright is not installed in this Python environment "
        "(pip install playwright && playwright install chromium)."
    )
    raise SystemExit(1)

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")

PROFILE_PATH = Path(
    os.getenv("PINTEREST_PROFILE_PATH", str(BASE_DIR / "profiles" / "pinterest_001"))
)


def main() -> None:
    PROFILE_PATH.mkdir(parents=True, exist_ok=True)

    # Same reasoning as main.py's _pinterest_manual_login(): this blocks on
    # input() waiting for a human to see and click into a real browser
    # window. On a true headless server (no DISPLAY/WAYLAND_DISPLAY) that's
    # impossible -- launch_persistent_context(headless=False, ...) either
    # throws outright, or (if a virtual framebuffer like Xvfb happens to be
    # configured) "succeeds" into a window nobody can see or click into.
    if os.name != "nt" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        print(
            "No graphical display detected on this machine (DISPLAY / "
            "WAYLAND_DISPLAY are both unset) — this looks like a headless "
            "server, so a headed browser window can't actually be seen or "
            "clicked into here.\n\n"
            "Run `python main.py --pinterest-login` (or this script) on a "
            "machine that DOES have a real display instead, pointed at a "
            f"copy of this same pinterest/ folder. It needs to write into "
            f"the SAME {PROFILE_PATH} directory this machine's scraper "
            "reads from — either run it directly on this machine once a "
            "display is available, or log in elsewhere and copy that "
            "profiles/ folder here afterward."
        )
        return

    print("=" * 70)
    print("Pinterest login")
    print(f"Opening the real browser profile: {PROFILE_PATH}")
    print("This is the SAME profile pinterest_daily_scraper_v2.py launches")
    print("for every run — logging in here fixes it for normal runs too.")
    print("=" * 70)

    with sync_playwright() as p:
        try:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_PATH),
                headless=False,
                viewport={"width": 1366, "height": 768},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                ignore_https_errors=True,
                args=[
                    "--disable-session-crashed-bubble",
                    "--disable-infobars",
                    "--disable-restore-session-state",
                    "--no-first-run",
                    "--disable-background-timer-throttling",
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )
        except Exception as exc:
            print(f"Could not open a headed browser here: {exc}")
            print(
                "If this machine has no display (a headless server), this "
                "mode can't work here — run it on a machine with a display "
                "instead."
            )
            return

        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto("https://www.pinterest.com/login/", wait_until="domcontentloaded")
        except Exception as exc:
            print(f"(Could not auto-load the login page: {exc})")
            print("Navigate to pinterest.com and log in manually in the window.")

        print()
        print("In the browser window:")
        print("  1. Log in (complete any password-reset / security challenge,")
        print("     and any 'Continue as...' confirmation Pinterest shows you).")
        print("  2. Once you can see your normal, logged-in feed with pins")
        print("     loaded, come back here.")
        print()
        input("Press Enter once you're fully logged in... ")

        still_stuck = False
        try:
            print(f"Current page: {page.url}")
            if "password/reset" in page.url or "/login" in page.url:
                still_stuck = True
                print(
                    "That still looks like a login/reset page. If you believe "
                    "you're actually logged in, that's fine — the session is "
                    "saved either way; otherwise finish logging in and re-run "
                    "this script."
                )
        except Exception:
            pass

        context.close()

    print()
    print(f"Session saved into: {PROFILE_PATH}")

    if still_stuck:
        print(
            "Skipping the scrape step — the browser still looked stuck on a "
            "login/reset page, so a scrape right now would likely just hit "
            "the same redirect immediately. Re-run `python session.py` once "
            "you're confident the login actually completed."
        )
        return

    print("Login step done. Starting a real keyword-scraping run with this")
    print("now-authenticated profile (pins will be collected + inserted into")
    print("Postgres + written to output/, same as a normal run)...")
    print()

    import pinterest_daily_scraper_v2

    pinterest_daily_scraper_v2.main()


if __name__ == "__main__":
    main()
