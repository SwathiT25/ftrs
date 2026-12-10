#!/usr/bin/env python3
"""
session_check.py - is the WhatsApp Web live profile still logged in?

main12.py runs this at the start of every cycle, BEFORE the WhatsApp scraper
(they share the same chrome_profile, so they must never run at the same time).

It opens WhatsApp Web headless on the scraper's persistent profile
(./chrome_profile), waits for either the chat list (logged in) or the QR code
(logged out), then writes the result to:

    logs/session_status.json   - latest status (overwritten each run, atomic)
    logs/session_check.log     - one line per check (history)

Exit code: 0 = logged_in, 2 = logged_out (QR shown, needs a re-scan),
           3 = unknown (page did not load / browser failed).

It never scrapes, never writes to the DB and never touches any other file.
"""
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By

HERE = Path(__file__).resolve().parent
PROFILE = HERE / "chrome_profile"
LOG_DIR = HERE / "logs"
STATUS_FILE = LOG_DIR / "session_status.json"
HISTORY_FILE = LOG_DIR / "session_check.log"
IST = ZoneInfo("Asia/Kolkata")

LOAD_TIMEOUT = 45        # seconds to wait for chat list or QR
QR_GRACE = 10            # QR seen: wait a little longer in case the chat list follows

DEFAULT_LOGGED_IN = ["//div[@id='pane-side']", "//div[@data-testid='chat-list']"]
DEFAULT_QR = [
    "//canvas[@aria-label='Scan this QR code to link a device!']",
    "//div[@data-testid='qrcode']",
]
# WhatsApp changes its markup now and then (2026-11: the QR canvas lost its aria-label), so
# these are always checked IN ADDITION to the config.json xpaths.
EXTRA_LOGGED_IN = ["//div[@aria-label='Chat list']", "//*[@id='pane-side']"]
EXTRA_QR = [
    "//*[@data-ref]//canvas",
    "//div[@data-ref]",
    "//*[normalize-space(text())='Log in with phone number']",
    "//*[contains(normalize-space(text()),'Scan to log in')]",
]


def _xpaths():
    try:
        cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
        s = cfg.get("session", {})
        return (s.get("logged_in_indicator_xpaths", DEFAULT_LOGGED_IN),
                s.get("qr_code_xpaths", DEFAULT_QR))
    except Exception:
        return DEFAULT_LOGGED_IN, DEFAULT_QR


def _present(drv, xpaths) -> bool:
    for xp in xpaths:
        try:
            if drv.find_elements(By.XPATH, xp):
                return True
        except Exception:
            continue
    return False


def _build_driver():
    opts = webdriver.ChromeOptions()
    for a in ("--headless=new", "--window-size=1920,1080", "--no-sandbox",
              "--disable-dev-shm-usage", "--disable-gpu", "--disable-extensions",
              "--remote-debugging-port=0", f"--user-data-dir={PROFILE}",
              "--profile-directory=Default"):
        opts.add_argument(a)
    path = shutil.which("chromedriver")
    drv = webdriver.Chrome(service=Service(path) if path else Service(), options=opts)
    ua = drv.execute_script("return navigator.userAgent")
    if "Headless" in ua:  # WhatsApp Web refuses HeadlessChrome user agents
        drv.execute_cdp_cmd("Network.setUserAgentOverride",
                            {"userAgent": ua.replace("HeadlessChrome", "Chrome")})
    return drv


def check() -> tuple[str, str]:
    if not PROFILE.exists():
        return "logged_out", "chrome_profile folder does not exist (never logged in)"
    logged_in_xp, qr_xp = _xpaths()
    logged_in_xp = list(logged_in_xp) + EXTRA_LOGGED_IN
    qr_xp = list(qr_xp) + EXTRA_QR
    drv = None
    try:
        drv = _build_driver()
        drv.get("https://web.whatsapp.com/")
        end = time.time() + LOAD_TIMEOUT
        qr_seen_at = None
        while time.time() < end:
            if _present(drv, logged_in_xp):
                return "logged_in", "chat list visible"
            if _present(drv, qr_xp):
                if qr_seen_at is None:
                    qr_seen_at = time.time()
                elif time.time() - qr_seen_at >= QR_GRACE:
                    return "logged_out", "QR code is showing - the phone must re-scan (Linked devices)"
            time.sleep(1)
        if qr_seen_at is not None:
            return "logged_out", "QR code is showing - the phone must re-scan (Linked devices)"
        return "unknown", f"neither chat list nor QR appeared within {LOAD_TIMEOUT}s (page title: {drv.title!r})"
    except Exception as exc:
        return "unknown", f"browser error: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
    finally:
        if drv is not None:
            try:
                drv.quit()
            except Exception:
                pass


def main() -> int:
    started = time.time()
    status, detail = check()
    now = datetime.now(IST)
    rec = {
        "status": status,
        "detail": detail,
        "checked_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "checked_at_tz": "Asia/Kolkata",
        "duration_seconds": round(time.time() - started, 1),
        "profile": str(PROFILE),
    }
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    os.replace(tmp, STATUS_FILE)
    with HISTORY_FILE.open("a", encoding="utf-8") as fh:
        fh.write(f"{rec['checked_at']} IST | {status.upper():10} | {detail} | {rec['duration_seconds']}s\n")
    print(f"[whatsapp-session] {status}: {detail}")
    return {"logged_in": 0, "logged_out": 2}.get(status, 3)


if __name__ == "__main__":
    sys.exit(main())
