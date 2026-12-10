"""One-time login. Opens real Chrome with a saved profile so the scraper stays logged in."""
from pathlib import Path
from playwright.sync_api import sync_playwright

PROFILE = Path(__file__).parent / "data" / "browser_profile"
PROFILE.mkdir(parents=True, exist_ok=True)

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        str(PROFILE), headless=False, channel="chrome",
        chromium_sandbox=True,
        ignore_default_args=["--enable-automation"],
        args=["--disable-blink-features=AutomationControlled"],
        viewport=None,
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://www.tiktok.com/login", timeout=60000, wait_until="commit")
    except Exception as e:
        print(f"(first load slow: {type(e).__name__}) - type tiktok.com in the address bar yourself.")
    print("\n1) In the Chrome window, log in to TikTok (use a spare account).")
    print("   If the page is blank, type  tiktok.com  in the address bar and press Enter.")
    print("2) Solve any captcha and wait until your feed loads.")
    input("3) Then press ENTER here to save the session... ")
    ctx.close()
print("Session saved in data/browser_profile")