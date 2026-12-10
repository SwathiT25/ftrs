"""One-time manual login helper for the X crawler.

Opens a real Chrome window, lets you log in to X by hand (solve Cloudflare /
verification steps yourself), then saves the session to config/storage_state.json
which the crawler loads on every run.

Usage (needs a display: ssh -X, VNC, or xvfb + VNC):
    python x_login.py

Optional env vars (.env in the project folder is loaded automatically):
    X_PROXY       e.g. socks5://127.0.0.1:1080 or http://user:REDACTED@host:port
    STATE_PATH    where to save the session (default: config/storage_state.json)
    X_BROWSER_CHANNEL   chrome (default) | chromium  -- must match the crawler
"""
import os
import stat
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

PROJECT_DIR = Path(__file__).resolve().parent
load_dotenv(PROJECT_DIR / ".env")

STATE_PATH = Path(os.getenv("STATE_PATH", PROJECT_DIR / "config" / "storage_state.json"))
PROXY = os.getenv("X_PROXY") or None
CHANNEL = os.getenv("X_BROWSER_CHANNEL", "chrome")
HOME_LINK = 'a[data-testid="AppTabBar_Home_Link"]'


def main():
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)

    launch_kwargs = dict(
        user_data_dir=tempfile.mkdtemp(prefix="x_login_"),
        headless=False,
        no_viewport=True,
        args=["--disable-blink-features=AutomationControlled"],
    )
    if CHANNEL != "chromium":
        launch_kwargs["channel"] = CHANNEL
    if PROXY:
        launch_kwargs["proxy"] = {"server": PROXY}

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(**launch_kwargs)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://x.com/i/flow/login")

        print("Log in to X in the browser window (finish any Cloudflare / verification steps).")
        print("Waiting for the home timeline (up to 10 minutes)...")
        try:
            page.wait_for_selector(HOME_LINK, timeout=600_000)
            print("Login detected.")
        except Exception:
            print("Home timeline not detected automatically.")
            input("If you are logged in, press ENTER to save the session anyway...")

        # let X finish setting cookies before we snapshot them
        page.wait_for_timeout(3000)
        context.storage_state(path=str(STATE_PATH))
        try:
            os.chmod(STATE_PATH, stat.S_IRUSR | stat.S_IWUSR)  # 600
        except OSError:
            pass
        print(f"Session saved to {STATE_PATH}")
        context.close()


if __name__ == "__main__":
    main()