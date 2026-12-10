"""WhatsApp Web driver helpers (adapted copies of vendor/whatsapp/whatsapp_scraper.py logic:
Chrome options, headless-UA patch, session check, Channels tab). Uses its own profile copy."""
import json, os, shutil, time
from pathlib import Path
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By

HERE = Path(__file__).resolve().parent
PROFILE = HERE / "vendor" / "whatsapp" / "chrome_profile"
CFG = json.load(open(HERE / "vendor" / "whatsapp" / "config.json"))
XP = CFG["xpath_config"]


def start_driver(headless=True):
    for lock in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try: os.unlink(PROFILE / lock)
        except OSError: pass
    o = webdriver.ChromeOptions()
    for a in ("--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--window-size=1920,1080",
              f"--user-data-dir={PROFILE}", "--profile-directory=Default", "--remote-debugging-port=0",
              "--disable-extensions", "--disable-background-networking"):
        o.add_argument(a)
    if headless:
        o.add_argument("--headless=new")
    drv = webdriver.Chrome(service=Service(shutil.which("chromedriver")), options=o)
    ua = drv.execute_script("return navigator.userAgent")
    if "Headless" in ua:
        drv.execute_cdp_cmd("Network.setUserAgentOverride", {"userAgent": ua.replace("HeadlessChrome", "Chrome")})
    return drv


def wait_logged_in(drv, timeout=150):
    drv.get("https://web.whatsapp.com/")
    end = time.time() + timeout
    while time.time() < end:
        for x in CFG["session"]["logged_in_indicator_xpaths"]:
            if drv.find_elements(By.XPATH, x):
                return True
        if any(drv.find_elements(By.XPATH, x) for x in CFG["session"]["qr_code_xpaths"]):
            return False   # logged out: QR shown
        time.sleep(2)
    raise RuntimeError("WhatsApp Web did not load")
