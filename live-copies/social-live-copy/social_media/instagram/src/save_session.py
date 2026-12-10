import argparse
import os
import tempfile
from pathlib import Path
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")


def main():
    parser = argparse.ArgumentParser(
        description="Open a real browser window to log into Instagram and save a session JSON."
    )
    parser.add_argument(
        "--username",
        "-u",
        default="",
        help="Account username. Saves to data/sessions/session_<username>.json (or session.json if omitted).",
    )
    parser.add_argument(
        "--proxy",
        default=os.getenv("INSTAGRAM_PROXY", ""),
        help="Optional proxy URL (defaults to INSTAGRAM_PROXY in .env).",
    )
    args = parser.parse_args()

    uname = args.username.strip().lstrip("@")
    sessions_dir = BASE_DIR / "data" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    session_file = (
        sessions_dir / f"session_{uname}.json"
        if uname
        else sessions_dir / "session.json"
    )

    with sync_playwright() as p:
        temp_dir = tempfile.mkdtemp()
        context = p.chromium.launch_persistent_context(
            user_data_dir=temp_dir,
            headless=False,
            channel="chrome",
            no_viewport=True,
            **({"proxy": {"server": args.proxy}} if args.proxy else {}),
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://www.instagram.com/")

        if uname:
            print(f"Log in as '{uname}' in the Chrome window...")
        else:
            print("Please login manually in the Chrome window...")
        input("After login is complete and your home feed loads, press ENTER here...")

        context.storage_state(path=str(session_file))
        print(f"Session saved successfully to {session_file}!")
        context.close()


if __name__ == "__main__":
    main()