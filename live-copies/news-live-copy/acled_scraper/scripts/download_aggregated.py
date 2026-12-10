#!/usr/bin/env python3
"""Download ACLED *aggregated* weekly data from the myACLED Data Export Tool (headless browser)
into inbox/, where watch_imports.py imports it.

Uses your login from .env (ACLED_USERNAME / ACLED_PASSWORD). One request per run.

  python scripts/download_aggregated.py                 # most recent 4 weeks (default; safe overlap)
  python scripts/download_aggregated.py --preset week   # most recent week
  python scripts/download_aggregated.py --preset year   # most recent 52 weeks (large, slow)
  python scripts/download_aggregated.py --from 2026-01-01 --to 2026-06-30   # custom range
  python scripts/download_aggregated.py --show          # visible browser, for debugging
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent.parent
INBOX = BASE / "inbox"
LOG_DIR = BASE / "logs"
INBOX.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                    handlers=[logging.FileHandler(LOG_DIR / "download_aggregated.log"), logging.StreamHandler(sys.stdout)])
log = logging.getLogger("download_aggregated")
LOGIN = "https://acleddata.com/user/login"
TOOL = "https://acleddata.com/conflict-data/data-export-tool"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preset", choices=["week", "month", "year"], default="month")
    ap.add_argument("--from", dest="start", help="custom start YYYY-MM-DD")
    ap.add_argument("--to", dest="end", help="custom end YYYY-MM-DD")
    ap.add_argument("--show", action="store_true", help="show the browser window")
    ap.add_argument("--timeout", type=int, default=900, help="max seconds to wait for the file")
    args = ap.parse_args()

    load_dotenv(BASE / ".env")
    user, pwd = os.getenv("ACLED_USERNAME"), os.getenv("ACLED_PASSWORD")
    if not user or not pwd:
        log.error("ACLED_USERNAME / ACLED_PASSWORD missing in .env")
        return 1
    try:
        from playwright.sync_api import TimeoutError as PWTimeout, sync_playwright
    except ImportError:
        log.error("Playwright missing: pip install playwright && playwright install chromium")
        return 1

    params = {"fatalities[min]": 0, "fatalities[max]": 4000, "grain": "aggregated"}
    if args.start:
        params.update({"date_preset": "custom", "event_date_from": args.start,
                       "event_date_to": args.end or datetime.now().date().isoformat()})
    else:
        params["date_preset"] = args.preset
    url = f"{TOOL}?{urlencode(params)}"

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.show)
            ctx = browser.new_context(accept_downloads=True, viewport={"width": 1400, "height": 1800})
            page = ctx.new_page()
            page.set_default_timeout(60_000)
            page.goto(LOGIN)
            page.wait_for_load_state("networkidle")
            try:
                page.get_by_role("button", name="Accept").click(timeout=3000)   # cookie banner
            except PWTimeout:
                pass
            page.fill("#edit-name", user)
            page.fill("#edit-pass", pwd)
            page.press("#edit-pass", "Enter")
            page.wait_for_load_state("networkidle")
            if "/user/login" in page.url:
                raise RuntimeError("Login failed (still on login page). Check ACLED_USERNAME/ACLED_PASSWORD")
            log.info("Logged in; opening %s", url)
            page.goto(url)
            page.wait_for_load_state("networkidle")
            chips = page.inner_text("body").split("SELECTED FILTERS")[-1][:200].replace("\n", " | ")
            log.info("Filters: %s", chips)
            page.get_by_role("button", name="See results").click()   # apply filters; reveals "Download CSV"
            page.wait_for_load_state("networkidle")
            page.get_by_text("Download CSV", exact=False).first.wait_for(timeout=args.timeout * 1000)
            with page.expect_download(timeout=args.timeout * 1000) as dl:
                page.get_by_text("Download CSV", exact=False).first.click()
            out = INBOX / f"ACLED_aggregated_{stamp}.csv"
            dl.value.save_as(out)
            browser.close()
    except Exception as exc:
        log.error("Download failed: %s", exc)
        return 1
    size = out.stat().st_size
    if size < 200:
        log.error("Downloaded file is empty/too small (%s bytes): %s", size, out)
        out.unlink(missing_ok=True)
        return 1
    log.info("Saved %s (%s bytes)", out, size)
    print(f"DOWNLOAD OK: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
