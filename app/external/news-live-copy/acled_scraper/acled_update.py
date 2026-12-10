#!/usr/bin/env python3
"""Download new ACLED event-level data and merge it into an existing dataset.

Preferred: ACLED API (OAuth). Fallback: Playwright automation of the web export page.
Works on Windows and Linux.

Install:  pip install requests python-dotenv pandas openpyxl
          (fallback only: pip install playwright && playwright install chromium)
.env:     ACLED_USERNAME=...   ACLED_PASSWORD=...        (never hardcode these)
Run:      python acled_update.py
"""
from __future__ import annotations

import logging
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# =============================== CONFIG ======================================
EXISTING_FILE = Path("acled_existing.csv")   # your current dataset (.csv or .xlsx)
OUTPUT_DIR = Path(".")                       # where merged / new-only files are saved
START_DATE: date | None = None               # None = auto: latest event_date in EXISTING_FILE - OVERLAP_DAYS
OVERLAP_DAYS = 14                            # re-fetch the last N days (ACLED revises recent events)
FALLBACK_START = date(2025, 11, 18)          # used if EXISTING_FILE is missing/empty
END_DATE: date = date.today()
CHUNK_MONTHS = 1                             # split the range into chunks of N months
FATALITIES_MIN, FATALITIES_MAX = 0, 4000
PAGE_SIZE = 5000
USE_PLAYWRIGHT_FALLBACK = True               # only used if the API is unusable
PLAYWRIGHT_HEADLESS = True
ENV_FILE = Path("/home/pazil/acled_scraper/.env")   # credentials file; also tries .env next to this script
# =============================================================================

TOKEN_URL = "https://acleddata.com/oauth/token"
API_URL = "https://acleddata.com/api/acled/read"
ID_COL = "event_id_cnty"

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("acled_update")


class ApiUnusable(Exception):
    """API cannot deliver the requested range (auth failure or recency restriction)."""


# ------------------------------ helpers --------------------------------------
def read_table(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in (".xlsx", ".xls"):
        return pd.read_excel(path, dtype=str)
    return pd.read_csv(path, dtype=str, encoding="utf-8-sig", keep_default_na=False)


def month_chunks(start: date, end: date, months: int):
    cur = start
    while cur <= end:
        y, m = cur.year, cur.month - 1 + months
        nxt = date(cur.year + m // 12, m % 12 + 1, 1)
        yield cur, min(end, nxt - timedelta(days=1))
        cur = nxt


def session() -> requests.Session:
    s = requests.Session()
    retry = Retry(total=5, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=frozenset({"GET", "POST"}), respect_retry_after_header=True)
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


# ------------------------------ API download ---------------------------------
def api_download(start: date, end: date) -> pd.DataFrame:
    user, pwd = os.getenv("ACLED_USERNAME"), os.getenv("ACLED_PASSWORD")
    if not user or not pwd:
        raise ApiUnusable("ACLED_USERNAME / ACLED_PASSWORD missing in environment or .env")
    s = session()
    r = s.post(TOKEN_URL, data={"username": user, "password": pwd, "grant_type": "password",
                                "client_id": "acled"}, timeout=(15, 60))
    if r.status_code in (400, 401, 403):
        raise ApiUnusable(f"ACLED login rejected (HTTP {r.status_code})")
    r.raise_for_status()
    token = r.json().get("access_token")
    if not token:
        raise ApiUnusable("ACLED OAuth response had no access_token")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    frames = []
    for c_start, c_end in month_chunks(start, end, CHUNK_MONTHS):
        cursor, rows = 0, []
        while True:
            resp = s.get(API_URL, headers=headers, timeout=(15, 180), params={
                "event_date": f"{c_start}|{c_end}", "event_date_where": "BETWEEN",
                "fatalities": f"{FATALITIES_MIN}|{FATALITIES_MAX}", "fatalities_where": "BETWEEN",
                "limit": PAGE_SIZE, "cursor": cursor})
            resp.raise_for_status()
            body = resp.json()
            if body.get("success") is not True or not isinstance(body.get("data"), list):
                raise ApiUnusable(f"Unexpected API response: {str(body)[:300]}")
            limit = ((body.get("data_query_restrictions") or {}).get("date_recency") or {}).get("date")
            if limit and date.fromisoformat(limit) < c_end:
                raise ApiUnusable(f"Your ACLED account only sees events up to {limit} "
                                  f"(recency restriction); requested up to {c_end}.")
            rows += body["data"]
            nxt = body.get("next_cursor")
            if not body["data"] or nxt is None or int(nxt) == cursor:
                break
            cursor = int(nxt)
            time.sleep(0.3)
        log.info("API chunk %s..%s: %d rows", c_start, c_end, len(rows))
        if rows:
            frames.append(pd.DataFrame(rows).astype(str))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


# --------------------------- Playwright fallback -----------------------------
def playwright_download(start: date, end: date) -> pd.DataFrame:
    """Best effort: ACLED's page markup changes, so selectors may need adjusting
    (set PLAYWRIGHT_HEADLESS=False to watch it)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright not installed: pip install playwright && playwright install chromium") from exc
    user, pwd = os.getenv("ACLED_USERNAME"), os.getenv("ACLED_PASSWORD")
    if not user or not pwd:
        raise RuntimeError("ACLED_USERNAME / ACLED_PASSWORD missing")
    dl_dir = OUTPUT_DIR / "_downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)
    fmt = lambda d: d.strftime("%d/%m/%Y")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=PLAYWRIGHT_HEADLESS)
        page = browser.new_context(accept_downloads=True).new_page()
        page.set_default_timeout(60_000)
        page.goto("https://acleddata.com/user/login")
        page.get_by_label("Email", exact=False).or_(page.get_by_label("Username", exact=False)).first.fill(user)
        page.get_by_label("Password", exact=False).first.fill(pwd)
        page.get_by_role("button", name="Log in").click()
        page.wait_for_load_state("networkidle")
        page.goto("https://acleddata.com/data-export-tool/")
        page.get_by_text("Event-level data", exact=False).first.click()
        page.get_by_text("Date from", exact=False).first.click()
        page.keyboard.type(fmt(start)); page.keyboard.press("Enter")
        page.get_by_text("Date to", exact=False).first.click()
        page.keyboard.type(fmt(end)); page.keyboard.press("Enter")
        page.get_by_text("From", exact=True).first.wait_for()          # chip under "Filters applied"
        page.get_by_text("To", exact=True).first.wait_for()
        if page.get_by_text("Please select a start date").count():
            raise RuntimeError("Start date was not accepted by the export page")
        with page.expect_download(timeout=600_000) as dl:
            page.get_by_role("button", name="Export").or_(page.get_by_role("button", name="Download")).first.click()
        target = dl_dir / dl.value.suggested_filename
        dl.value.save_as(target)
        browser.close()
    log.info("Playwright downloaded %s", target)
    return read_table(target)


# --------------------------------- merge -------------------------------------
def merge(existing: pd.DataFrame, new: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Append and dedupe on event_id_cnty; keep the newer row (by `timestamp`, new data wins ties)."""
    existing, new = existing.copy(), new.copy()
    existing["_order"], new["_order"] = 0, 1
    both = pd.concat([existing, new], ignore_index=True, sort=False)
    ts = pd.to_numeric(both.get("timestamp"), errors="coerce").fillna(0)
    both = both.assign(_ts=ts).sort_values(["_ts", "_order"], kind="stable")
    before = len(both)
    merged = both.drop_duplicates(subset=ID_COL, keep="last")
    removed = before - len(merged)
    merged = merged.sort_values(["event_date", ID_COL]).drop(columns=["_ts", "_order"])
    return merged.reset_index(drop=True), removed


def main() -> int:
    for env in (ENV_FILE, Path(__file__).resolve().with_name(".env")):
        if env.is_file():
            load_dotenv(env)
            log.info("Loaded credentials from %s", env)
            break
    else:
        load_dotenv()
    existing = read_table(EXISTING_FILE) if EXISTING_FILE.is_file() else pd.DataFrame(columns=[ID_COL, "event_date"])
    if not EXISTING_FILE.is_file():
        log.warning("Existing file %s not found; starting from scratch", EXISTING_FILE)

    if START_DATE:
        start = START_DATE
    elif len(existing) and existing["event_date"].replace("", pd.NA).notna().any():
        latest = pd.to_datetime(existing["event_date"], errors="coerce").max().date()
        start = latest - timedelta(days=OVERLAP_DAYS)
        log.info("Latest event_date in existing file: %s -> restarting from %s", latest, start)
    else:
        start = FALLBACK_START
    if start > END_DATE:
        log.error("Start %s is after end %s", start, END_DATE)
        return 1
    log.info("Fetching %s -> %s (last days may be incomplete: ACLED updates weekly)", start, END_DATE)

    try:
        new = api_download(start, END_DATE)
    except ApiUnusable as exc:
        log.error("API not usable: %s", exc)
        if not USE_PLAYWRIGHT_FALLBACK:
            return 1
        log.info("Trying Playwright fallback ...")
        try:
            new = playwright_download(start, END_DATE)
        except Exception as exc2:
            log.error("Playwright fallback failed: %s", exc2)
            return 1
    if new.empty:
        log.error("No rows downloaded; nothing to merge.")
        return 1

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = END_DATE.isoformat()
    new_path = OUTPUT_DIR / f"acled_new_{stamp}.csv"
    merged_path = OUTPUT_DIR / f"acled_merged_{stamp}.csv"
    new.to_csv(new_path, index=False, encoding="utf-8-sig")

    merged, removed = merge(existing, new)
    merged.to_csv(merged_path, index=False, encoding="utf-8-sig")
    dates = pd.to_datetime(merged["event_date"], errors="coerce")
    print("\n========== SUMMARY ==========")
    print(f"Rows downloaded : {len(new):,}")
    print(f"Duplicates removed: {removed:,}")
    print(f"Final row count : {len(merged):,}")
    print(f"Date range      : {dates.min().date()} -> {dates.max().date()}")
    print(f"New-only file   : {new_path}")
    print(f"Merged file     : {merged_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
