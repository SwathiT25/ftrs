"""Log in to X once and save the session, for use on a server with no screen.

Run this on a computer that HAS a screen (your own PC), in the project folder:

    python save_login.py

A Chrome window opens. Log in to X by hand. When the home page appears, the
script saves config/storage_state.json and closes the browser.

Then copy that file to the server (same path inside the project):

    scp config/storage_state.json user@SERVER:/path/to/x-crawler/config/

On the server run the crawler normally (headless, no browser window needed):

    python main.py --no-keywords --no-download
"""
import asyncio
import logging

from crawler.browser_client import BrowserClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s")


async def main():
    # headless=False -> visible window; BrowserClient waits up to 5 minutes for you to log in
    async with BrowserClient(headless=False, state_path="config/storage_state.json", allow_manual_login=True):
        print("\nDone. Session saved to config/storage_state.json")
        print("Copy that file to the same folder on the server.")


if __name__ == "__main__":
    asyncio.run(main())