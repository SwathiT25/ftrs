import os
import tempfile
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

with sync_playwright() as p:
    # Use a temporary profile directory
    temp_dir = tempfile.mkdtemp()
    
    # Launch Chrome as purely as possible without overriding user agents or injecting stealth scripts.
    # Often, overriding the User-Agent or injecting old stealth scripts causes a fingerprint mismatch
    # which Recaptcha detects, resulting in the broken image.
    context = p.chromium.launch_persistent_context(
        user_data_dir=temp_dir,
        headless=False,
        channel="chrome",
        no_viewport=True,
        # Direct access to instagram.com is blocked from this server; INSTAGRAM_PROXY
        # (e.g. socks5://127.0.0.1:1080) routes the login browser through the proxy.
        **({"proxy": {"server": os.getenv("INSTAGRAM_PROXY")}} if os.getenv("INSTAGRAM_PROXY") else {}),
        args=["--disable-blink-features=AutomationControlled"]
    )

    # Get the automatically created default page
    page = context.pages[0] if context.pages else context.new_page()

    page.goto("https://www.instagram.com/")

    print("Please login manually...")
    input("After login is complete, press ENTER here...")

    session_file = os.path.join(os.path.dirname(__file__), "..", "data", "sessions", "session.json")
    context.storage_state(path=session_file)
    print("Session saved successfully to data/sessions/session.json!")

    context.close()