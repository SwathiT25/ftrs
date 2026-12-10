# =========================================================
# IMPORTS
# =========================================================

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

from selenium.common.exceptions import (
    StaleElementReferenceException,
    NoSuchElementException,
    TimeoutException,
    ElementClickInterceptedException
)

from apscheduler.schedulers.blocking import BlockingScheduler

from langdetect import detect
from langdetect.lang_detect_exception import LangDetectException

import json
import os
import time
import hashlib
import sys
import logging
import traceback
from logging.handlers import RotatingFileHandler
from datetime import datetime, timedelta

# =========================================================
# DASHBOARD INTEGRATION (Social Monitoring Dashboard)
# ---------------------------------------------------------
# These additions wire this scraper into the dashboard:
#   - DB credentials come from a .env file (same variable
#     names the dashboard backend uses: DB_HOST, DB_PORT,
#     DB_NAME, DB_USER, DB_PASSWORD), so switching from your
#     local Postgres to the shared server DB is just editing
#     .env — nothing in this script needs to change.
#   - Scraped messages are inserted into `whatsapp_messages`
#     (created by social_media/whatsapp/whatsapp_db_setup.py)
#     in addition to the existing JSON output file, so the
#     dashboard's Overview/Statistics pages have real data.
#   - Each crawl records a row in `whatsapp_pipeline_runs` so
#     the dashboard's Overview/Pipelines pages show run status.
#   - The channel list is read from whatsapp_channels.json
#     (managed from the dashboard's Channels page) instead of
#     config.json, so adding/disabling a channel in the UI
#     takes effect on the next scheduled crawl automatically.
#     Falls back to config.json's "whatsapp.channels" list if
#     that file is missing, so this still runs standalone.
# =========================================================

import psycopg2
from dotenv import load_dotenv

# Load the .env at the project root (same file backend/database.py
# reads), regardless of which directory this script is run from.
# social_media/whatsapp/whatsapp_scraper.py -> project root is
# two levels up.
_ENV_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", ".env"
)
load_dotenv(_ENV_PATH)

DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT"),
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
}

PIPELINE_NAME = "whatsapp_channel_monitor"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

CHANNELS_CONFIG_FILE = os.path.join(
    SCRIPT_DIR, "config", "whatsapp_channels.json"
)


def get_db_connection():
    """
    Returns a new psycopg2 connection, or None if the DB is
    unreachable (missing/incomplete .env, DB down, etc). The
    scraper keeps working in JSON-only mode either way — a DB
    outage should never stop message collection.
    """

    if not all(DB_CONFIG.values()):
        return None

    try:
        return psycopg2.connect(**DB_CONFIG)

    except Exception:
        logger.warning("Could not connect to the database — "
                        "continuing in JSON-only mode.")
        logger.warning(traceback.format_exc())
        return None


def load_channels():
    """
    Reads the dashboard-managed channel list (enabled channels
    only) from config/whatsapp_channels.json. Falls back to
    config.json's "whatsapp.channels" list if that file does
    not exist yet, so this script still runs standalone.
    """

    try:
        with open(CHANNELS_CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        channels = [
            item["name"]
            for item in data.get("channels", [])
            if item.get("enabled", True)
        ]

        if channels:
            logger.info(
                f"Loaded {len(channels)} enabled channel(s) from "
                f"{CHANNELS_CONFIG_FILE}"
            )
            return channels

    except FileNotFoundError:
        logger.info(
            f"{CHANNELS_CONFIG_FILE} not found — "
            "falling back to config.json's channel list."
        )

    except Exception:
        logger.error(f"Failed to read {CHANNELS_CONFIG_FILE}")
        logger.error(traceback.format_exc())

    return CONFIG["whatsapp"]["channels"]


_message_id_is_unique = None  # cached after first check


def _check_message_id_unique(conn):
    """
    Detects (once, then caches) whether message_id has a UNIQUE
    constraint/index on whatsapp_posts. The table as given has no such
    constraint, so by default this returns False and every insert is a
    plain INSERT. If you later run:
        ALTER TABLE whatsapp_posts
        ADD CONSTRAINT whatsapp_posts_message_id_key UNIQUE (message_id);
    this will detect it automatically and switch to
    "ON CONFLICT (message_id) DO NOTHING" without any code changes.
    """

    global _message_id_is_unique

    if _message_id_is_unique is not None:
        return _message_id_is_unique

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM pg_index i
                JOIN pg_attribute a
                    ON a.attrelid = i.indrelid
                    AND a.attnum = ANY(i.indkey)
                WHERE i.indrelid = 'whatsapp_posts'::regclass
                    AND a.attname = 'message_id'
                    AND (i.indisunique OR i.indisprimary)
                """
            )
            _message_id_is_unique = cur.fetchone() is not None

    except Exception:
        _message_id_is_unique = False

    return _message_id_is_unique


def insert_message_to_db(conn, data):
    """
    Inserts a single scraped message into whatsapp_posts, mapping this
    script's internal field names to the DB's column names:

        channel        -> channel_id   (channel display name)
        message_datetime -> posted_at
        media.* (image/video/audio/document) -> media_link
            (first non-empty URL, in that priority order — the table
            has one combined media_link column, not one per media type)
        external_links (list) -> external_link
            (joined with ", " — the table has one combined column, not
            a list/array column)

    "platform" and "content_language_confidence" aren't columns on
    whatsapp_posts, so they're only kept in the local JSON output file.

    Uses ON CONFLICT (message_id) DO NOTHING automatically IF a unique
    constraint exists on message_id (see _check_message_id_unique);
    otherwise falls back to a plain INSERT, since the table as given
    doesn't enforce uniqueness at the DB level. Duplicate scrapes are
    still avoided in practice by the Python-level dedup above
    (existing_message_ids, loaded from whatsapp-data.json).
    """

    media = data["media"]

    media_link = (
        media.get("image_url")
        or media.get("video_url")
        or media.get("audio_url")
        or media.get("document_url")
    )

    external_link = (
        ", ".join(data["external_links"])
        if data["external_links"]
        else None
    )

    # message_datetime is stored as str(message_datetime) upstream,
    # which becomes the literal string "None" when parsing failed —
    # normalize that back to a real NULL so it doesn't get sent as
    # invalid input to a TIMESTAMPTZ column.
    posted_at = data["message_datetime"]
    if posted_at in (None, "None", ""):
        posted_at = None

    params = {
        "channel_id": data["channel"],
        "message_id": data["message_id"],
        "language": data["language"],
        "caption": data["caption"],
        "text": data["text"],
        "media_link": media_link,
        "external_link": external_link,
        "posted_at": posted_at,
        "scraped_at": data["scraped_at"],
    }

    use_on_conflict = _check_message_id_unique(conn)

    with conn.cursor() as cur:

        cur.execute(
            f"""
            INSERT INTO whatsapp_posts (
                channel_id, message_id, language, caption, text,
                media_link, external_link, posted_at, scraped_at
            )
            VALUES (
                %(channel_id)s, %(message_id)s, %(language)s,
                %(caption)s, %(text)s, %(media_link)s,
                %(external_link)s, %(posted_at)s, %(scraped_at)s
            )
            {"ON CONFLICT (message_id) DO NOTHING" if use_on_conflict else ""}
            """,
            params,
        )


def record_pipeline_run(run_stats):
    """
    Writes one row per crawl into whatsapp_pipeline_runs so the
    dashboard's Overview / Pipelines / Statistics pages reflect
    real run history. Silently skipped if the DB is unreachable.
    """

    conn = get_db_connection()

    if conn is None:
        return

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO whatsapp_pipeline_runs (
                    pipeline_name, item_type, started_at, finished_at,
                    duration_seconds, status, items_loaded,
                    items_processed, rows_collected, rows_inserted,
                    duplicates_skipped, warnings, warning_summary,
                    errors, error_summary, status_message,
                    channels_attempted, channels_succeeded,
                    channels_failed
                )
                VALUES (
                    %(pipeline_name)s, %(item_type)s, %(started_at)s,
                    %(finished_at)s, %(duration_seconds)s, %(status)s,
                    %(items_loaded)s, %(items_processed)s,
                    %(rows_collected)s, %(rows_inserted)s,
                    %(duplicates_skipped)s, %(warnings)s,
                    %(warning_summary)s, %(errors)s, %(error_summary)s,
                    %(status_message)s, %(channels_attempted)s,
                    %(channels_succeeded)s, %(channels_failed)s
                )
                """,
                run_stats,
            )

        conn.commit()

    except Exception:
        logger.error("Failed to record pipeline run.")
        logger.error(traceback.format_exc())
        conn.rollback()

    finally:
        conn.close()

# =========================================================
# LOGGING SETUP (BEFORE CONFIG LOAD, SO A BAD CONFIG
# IS LOGGED PROPERLY INSTEAD OF CRASHING RAW)
# =========================================================

# Default log path matches the dashboard's expected structure:
# logs/<year>/<month>/whatsapp_channel_monitor.log — computed
# once at startup. config.json's "logging.log_file" still wins
# if explicitly set, so this remains overridable/standalone.
_now = datetime.utcnow()
DEFAULT_LOG_DIR = os.path.join(
    SCRIPT_DIR, "logs", f"{_now.year:04d}", f"{_now.month:02d}"
)
os.makedirs(DEFAULT_LOG_DIR, exist_ok=True)
DEFAULT_LOG_FILE = os.path.join(
    DEFAULT_LOG_DIR, f"{PIPELINE_NAME}.log"
)

logger = logging.getLogger("whatsapp_scraper")
logger.setLevel(logging.DEBUG)
logger.propagate = False

log_formatter = logging.Formatter(
    "%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)

# TERMINAL — shows everything, same as your original print() statements did
# (attached first, so even a bad config.json gets logged instead of crashing raw)
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setLevel(logging.DEBUG)
console_handler.setFormatter(log_formatter)
logger.addHandler(console_handler)

logger.info("=" * 50)
logger.info("WHATSAPP SCRAPER STARTED")
logger.info("=" * 50)

# =========================================================
# LOAD CONFIG
# =========================================================

try:

    with open("config.json", "r", encoding="utf-8") as f:
        CONFIG = json.load(f)

    logger.info("config.json loaded successfully")

    # FILE — rotated so it never grows forever.
    # Log file name comes from config.json (logging.log_file); falls back
    # to DEFAULT_LOG_FILE if the key is missing so an incomplete config
    # doesn't crash the whole script.
    log_file_name = CONFIG.get("logging", {}).get("log_file", DEFAULT_LOG_FILE)

    file_handler = RotatingFileHandler(
        log_file_name,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(log_formatter)
    logger.addHandler(file_handler)

    logger.info(f"Logging to file: {log_file_name}")

except FileNotFoundError:

    logger.error("config.json NOT FOUND in the current folder.")
    logger.error(traceback.format_exc())
    sys.exit(1)

except json.JSONDecodeError as e:

    logger.error(
        f"config.json has INVALID JSON SYNTAX -> "
        f"line {e.lineno}, column {e.colno}: {e.msg}"
    )
    logger.error(
        "Common causes: a trailing comma after the last item in a list/object, "
        "a missing comma between entries, or an unescaped quote/backslash in a string."
    )
    logger.error(traceback.format_exc())
    sys.exit(1)

except Exception:

    logger.error("UNEXPECTED ERROR WHILE LOADING config.json")
    logger.error(traceback.format_exc())
    sys.exit(1)

# =========================================================
# DATE RANGE
# =========================================================

end_date = datetime.utcnow()

start_date = end_date - timedelta(
    days=CONFIG["scraper_settings"]["historical_days"]
)

logger.info("====================================")
logger.info("HISTORICAL DATA SETTINGS")
logger.info("====================================")
logger.info(f"START DATE: {start_date}")
logger.info(f"END DATE: {end_date}")
logger.info("====================================")

# =========================================================
# CHANNELS
# =========================================================
#
# NOTE: The channel list is no longer read once at startup —
# it's re-read from whatsapp_channels.json (see load_channels()
# above) at the start of every run_crawler() call, so channels
# added/edited/disabled from the dashboard take effect on the
# next scheduled crawl without restarting this script.
#

# =========================================================
# OUTPUT FILE
# =========================================================

output_file = CONFIG["scraper_settings"]["output_file"]

# Resolve relative to this script's folder (not the current working
# directory) so it always lands in social_media/whatsapp/output/,
# regardless of where the process/scheduler launches this script from.
if not os.path.isabs(output_file):
    output_file = os.path.join(SCRIPT_DIR, "output", output_file)
    os.makedirs(os.path.dirname(output_file), exist_ok=True)

# =========================================================
# LOAD EXISTING MESSAGE IDS
# =========================================================

existing_message_ids = set()

try:
    with open(output_file, "r", encoding="utf-8") as f:
        existing_data = json.load(f)

        for item in existing_data:
            if "message_id" in item:
                existing_message_ids.add(item["message_id"])

    logger.info(f"Loaded {len(existing_data)} existing messages from {output_file}")

except FileNotFoundError:
    existing_data = []
    logger.info(f"No existing output file found at {output_file}. Starting fresh.")

except Exception:
    existing_data = []
    logger.error(f"Failed to load existing data from {output_file}. Starting fresh.")
    logger.error(traceback.format_exc())

# =========================================================
# CHROME OPTIONS
# =========================================================

options = webdriver.ChromeOptions()

browser = CONFIG["browser_settings"]

if browser["start_maximized"]:
    options.add_argument("--start-maximized")

if browser["disable_dev_shm_usage"]:
    options.add_argument("--disable-dev-shm-usage")

if browser["no_sandbox"]:
    options.add_argument("--no-sandbox")

if browser["disable_gpu"]:
    options.add_argument("--disable-gpu")

# ---------------------------------------------------------
# HEADLESS MODE (optional)
# WhatsApp Web can behave unreliably headless (blank page,
# blocked QR, different selectors). Only enable this AFTER
# you've already logged in once via the persistent profile,
# so no QR scan is needed while headless.
# ---------------------------------------------------------
if browser.get("headless", True):
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    logger.info("Headless mode ENABLED")
else:
    logger.info("Headless mode disabled (browser window will be visible)")

options.add_experimental_option(
    "detach",
    browser["detach_browser"]
)

# ---------------------------------------------------------
# PERSISTENT SESSION (Chrome User Profile)
# Reuses the same Chrome profile so WhatsApp Web stays logged
# in across runs. Login (QR scan) is only needed once, or
# again if WhatsApp itself expires the session.
# ---------------------------------------------------------

user_data_dir = browser.get("user_data_dir")
profile_directory = browser.get("profile_directory", "Default")

if user_data_dir:
    # Resolve to an absolute path. A relative path (e.g. "./chrome_profile")
    # can be interpreted against the wrong working directory depending on
    # how Chrome is launched, especially on Windows — which is a common
    # cause of the "DevToolsActivePort file doesn't exist" crash.
    user_data_dir = os.path.abspath(user_data_dir)
    os.makedirs(user_data_dir, exist_ok=True)

    options.add_argument(f"--user-data-dir={user_data_dir}")
    options.add_argument(f"--profile-directory={profile_directory}")

    # Hardening for the Windows "DevToolsActivePort file doesn't exist"
    # crash. This almost always means either (a) another Chrome process
    # is already holding a lock on this same profile folder, or
    # (b) Chrome failed to open its DevTools port on first try.
    # remote-debugging-port=0 lets Chrome pick a free port itself instead
    # of relying on a fixed one that may already be in use.
    options.add_argument("--remote-debugging-port=0")
    options.add_argument("--disable-extensions")

    logger.info(f"Using persistent Chrome profile: {user_data_dir} ({profile_directory})")
    logger.warning(
        "If Chrome fails to start with 'DevToolsActivePort file doesn't exist', "
        "make sure NO other Chrome windows/processes are open (check Task Manager "
        "for lingering chrome.exe), since only one Chrome process can use this "
        "profile folder at a time."
    )
else:
    logger.warning(
        "No 'user_data_dir' set in browser_settings — session will NOT persist "
        "and you will need to scan the QR code every run."
    )

# =========================================================
# START DRIVER
# =========================================================

logger.info("Starting Chrome...")

try:

    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()),
        options=options
    )

    logger.info("Chrome started successfully")

except Exception:

    logger.error("FAILED TO START CHROME DRIVER")
    logger.error(traceback.format_exc())
    sys.exit(1)

# =========================================================
# OPEN WHATSAPP
# =========================================================

driver.get("https://web.whatsapp.com")

logger.info("WhatsApp Web page requested, checking session state...")

session_cfg = CONFIG.get("session", {})

LOGIN_CHECK_TIMEOUT = session_cfg.get("login_check_timeout_seconds", 20)
QR_SCAN_TIMEOUT = session_cfg.get("qr_scan_timeout_seconds", 120)

LOGGED_IN_XPATHS = session_cfg.get(
    "logged_in_indicator_xpaths",
    ["//div[@id='pane-side']"]
)
QR_XPATHS = session_cfg.get(
    "qr_code_xpaths",
    ["//canvas[@aria-label='Scan this QR code to link a device!']"]
)


def _any_element_present(xpaths, timeout):
    """Return True as soon as any one of the given xpaths appears."""
    end_time = time.time() + timeout
    while time.time() < end_time:
        for xpath in xpaths:
            try:
                if driver.find_elements(By.XPATH, xpath):
                    return True
            except Exception:
                continue
        time.sleep(1)
    return False


# Step 1: is the chat list already visible? (existing/persisted session)
if _any_element_present(LOGGED_IN_XPATHS, LOGIN_CHECK_TIMEOUT):
    logger.info("Existing WhatsApp session detected — no login required, continuing automatically.")

else:
    # Step 2: no session yet — either a QR code is showing (first-time login)
    # or the page is just slow to load. Either way, wait for the chat list to
    # appear (which happens right after a QR scan) instead of blocking on input().
    if _any_element_present(QR_XPATHS, 5):
        logger.warning(
            "No existing session found. QR code displayed in the browser window — "
            f"please scan it. Waiting up to {QR_SCAN_TIMEOUT} seconds..."
        )
    else:
        logger.info("Waiting for WhatsApp Web to finish loading...")

    if _any_element_present(LOGGED_IN_XPATHS, QR_SCAN_TIMEOUT):
        logger.info("Login detected — session established, continuing automatically.")
    else:
        logger.error(
            "Timed out waiting for WhatsApp Web to load/log in. "
            "Check the browser window, or increase 'qr_scan_timeout_seconds' in config.json."
        )
        sys.exit(1)

logger.info("WhatsApp Web loaded, proceeding with scraper")

# =========================================================
# FUNCTION : OPEN CHANNEL
# (HARDENED: explicit waits + retries instead of blind
# time.sleep, so automatic opening succeeds more reliably
# before falling back to manual mode)
# =========================================================

AUTO_OPEN_RETRIES = 3
AUTO_OPEN_WAIT_SECONDS = 10
CHANNELS_TAB_WAIT_SECONDS = 3

CHANNELS_TAB_VERIFY_RETRIES = 2

def open_channels_tab():
    """
    Clicks the 'Channels' tab so the search box searches Channels
    instead of Chats. WhatsApp Web opens on the Chats tab by default,
    so this must run before every channel search.

    Verifies the click actually registered (aria-pressed="true") instead
    of assuming success — a click can silently fail to switch tabs.
    """
    channels_tab_xpaths = CONFIG["xpath_config"].get("channels_tab", [])

    for verify_attempt in range(1, CHANNELS_TAB_VERIFY_RETRIES + 1):

        for xpath in channels_tab_xpaths:
            try:
                tab = WebDriverWait(driver, AUTO_OPEN_WAIT_SECONDS).until(
                    EC.element_to_be_clickable((By.XPATH, xpath))
                )
                tab.click()
                time.sleep(CHANNELS_TAB_WAIT_SECONDS)

                # Re-locate and check aria-pressed to confirm the tab
                # actually switched, rather than trusting the click blindly.
                try:
                    refreshed = driver.find_element(By.XPATH, xpath)
                    if refreshed.get_attribute("aria-pressed") == "true":
                        logger.info("Channels tab opened and verified active")
                        return True
                    else:
                        logger.warning(
                            f"Clicked Channels tab but aria-pressed is not 'true' "
                            f"(verify attempt {verify_attempt})"
                        )
                except Exception:
                    # aria-pressed not present on this xpath variant — treat
                    # the successful click as good enough.
                    logger.info("Channels tab opened (no aria-pressed to verify)")
                    return True

            except TimeoutException:
                continue
            except Exception:
                logger.debug(f"Channels tab xpath failed: {xpath}")
                logger.debug(traceback.format_exc())
                continue

    logger.warning("Could not confirm the Channels tab is active, searching in current tab")
    return False

def open_channel(channel_name):

    logger.info("====================================")
    logger.info(f"OPENING CHANNEL: {channel_name}")
    logger.info("====================================")

    opened = False

    search_xpaths = CONFIG["xpath_config"]["search_boxes"]

    # Click Channels tab ONCE before the retry loop — no need to
    # re-click it on every attempt, that was just adding noise/delay.
    open_channels_tab()

    for attempt in range(1, AUTO_OPEN_RETRIES + 1):

        logger.info(f"Automatic open attempt {attempt}/{AUTO_OPEN_RETRIES} for '{channel_name}'")

        search_box = None

        # Find a working search box, waiting for it to actually be
        # present/clickable instead of assuming it's already there.
        for xpath in search_xpaths:

            try:
                search_box = WebDriverWait(driver, AUTO_OPEN_WAIT_SECONDS).until(
                    EC.element_to_be_clickable((By.XPATH, xpath))
                )
                if search_box:
                    break

            except TimeoutException:
                continue

            except Exception:
                logger.debug(f"Search box xpath failed: {xpath}")
                logger.debug(traceback.format_exc())
                continue

        if not search_box:
            logger.warning(f"No search box found on attempt {attempt}")
            continue

        try:
            try:
                search_box.click()
            except ElementClickInterceptedException:
                # Another element (e.g. a leftover hidden search box from
                # a different tab) is overlapping this one. A JS click
                # bypasses the overlap check and clicks the element directly.
                logger.warning(
                    "Normal click on search box intercepted by an overlapping "
                    "element, retrying with a JS click"
                )
                driver.execute_script("arguments[0].click();", search_box)

            search_box.send_keys(Keys.CONTROL + "a")
            search_box.send_keys(Keys.DELETE)

            search_box.send_keys(channel_name)

            channel_selector_templates = CONFIG["xpath_config"].get(
                "channel_selectors",
                ['//span[@title="{channel_name}"]']
            )

            channel_element = None

            for template in channel_selector_templates:
                xpath = template.replace("{channel_name}", channel_name)
                try:
                    channel_element = WebDriverWait(driver, AUTO_OPEN_WAIT_SECONDS).until(
                        EC.element_to_be_clickable((By.XPATH, xpath))
                    )
                    if channel_element:
                        break
                except TimeoutException:
                    continue

            if not channel_element:
                raise TimeoutException(f"No channel_selectors matched for '{channel_name}'")

            try:
                channel_element.click()
            except ElementClickInterceptedException:
                logger.warning(
                    "Normal click on channel result intercepted, "
                    "retrying with a JS click"
                )
                driver.execute_script("arguments[0].click();", channel_element)

            opened = True
            logger.info(f"Channel '{channel_name}' opened automatically")

            # Small settle time for the chat to render, kept intentionally
            # (not a wait-for-search substitute, just letting the DOM settle).
            time.sleep(2)

            break

        except TimeoutException:
            logger.warning(
                f"Timed out waiting for channel '{channel_name}' to appear "
                f"in search results (attempt {attempt})"
            )
            continue

        except StaleElementReferenceException:
            logger.warning(f"Stale element while opening '{channel_name}' (attempt {attempt})")
            continue

        except Exception:
            logger.error(f"Automatic open failed for '{channel_name}' on attempt {attempt}")
            logger.error(traceback.format_exc())
            continue

    if not opened:
        logger.warning(f"Automatic open FAILED for '{channel_name}' after {AUTO_OPEN_RETRIES} attempts")

        # DEBUG DUMP — saves a screenshot + page source so the actual
        # search-box HTML inside the Channels tab can be inspected and
        # the search_boxes xpaths in config.json corrected.
        try:
            safe_name = "".join(c if c.isalnum() else "_" for c in channel_name)[:50]
            debug_dir = os.path.join(os.getcwd(), "debug_dumps")
            os.makedirs(debug_dir, exist_ok=True)

            screenshot_path = os.path.join(debug_dir, f"{safe_name}_search_fail.png")
            html_path = os.path.join(debug_dir, f"{safe_name}_search_fail.html")

            driver.save_screenshot(screenshot_path)

            with open(html_path, "w", encoding="utf-8") as f:
                f.write(driver.page_source)

            logger.info(f"Debug dump saved: {screenshot_path} and {html_path}")

        except Exception:
            logger.error("Failed to save debug dump")
            logger.error(traceback.format_exc())

        print("\n====================================")
        print("MANUALLY OPEN THIS CHANNEL:")
        print(channel_name)
        print("Then press ENTER")
        print("====================================")
        input()
        logger.info(f"Channel '{channel_name}' opened manually by user")

# =========================================================
# FUNCTION : LOAD HISTORICAL MESSAGES
# =========================================================

def load_historical_messages():

    logger.info("====================================")
    logger.info("LOADING HISTORICAL DATA")
    logger.info("====================================")

    previous_message_count = 0
    same_count_scrolls = 0

    cfg = CONFIG["historical_scraping"]

    for i in range(cfg["max_scroll_attempts"]):

        try:

            chat_container = None

            possible_containers = CONFIG["xpath_config"]["chat_containers"]

            for xpath in possible_containers:

                try:
                    elements = driver.find_elements(By.XPATH, xpath)

                    if elements:
                        chat_container = elements[0]
                        break
                except Exception:
                    logger.debug(f"Chat container xpath failed: {xpath}")
                    logger.debug(traceback.format_exc())

            if not chat_container:
                logger.warning("Chat container not found")
                break

            messages_before = driver.find_elements(
                By.XPATH,
                CONFIG["xpath_config"]["message_container"]
            )

            before_count = len(messages_before)

            logger.info(f"Historical Scroll: {i+1} | Messages Loaded: {before_count}")

            driver.execute_script(
                """
                arguments[0].scrollTop =
                arguments[0].scrollTop - arguments[1];
                """,
                chat_container,
                cfg["scroll_pixels"]
            )

            time.sleep(cfg["scroll_wait_seconds"])

            messages_after = driver.find_elements(
                By.XPATH,
                CONFIG["xpath_config"]["message_container"]
            )

            after_count = len(messages_after)

            if after_count == previous_message_count:
                same_count_scrolls += 1
            else:
                same_count_scrolls = 0

            previous_message_count = after_count

            if same_count_scrolls >= cfg["stop_after_same_count"]:
                logger.info("Reached oldest available messages")
                break

        except StaleElementReferenceException:
            logger.debug("Stale element during historical scroll, retrying")
            time.sleep(cfg["retry_wait_seconds"])
            continue

        except NoSuchElementException:
            logger.debug("Element not found during historical scroll, retrying")
            time.sleep(cfg["retry_wait_seconds"])
            continue

        except Exception:
            logger.error("Historical scroll error")
            logger.error(traceback.format_exc())
            time.sleep(cfg["retry_wait_seconds"])
            continue

    logger.info("Historical loading completed")

# =========================================================
# FUNCTION : CONVERT TIMESTAMP
# =========================================================

def parse_message_datetime(timestamp):

    try:
        if not timestamp:
            return None

        clean_time = timestamp.split("]")[0]
        clean_time = clean_time.replace("[", "")

        return datetime.strptime(
            clean_time,
            "%d/%m/%Y, %I:%M:%S %p"
        )

    except Exception:
        logger.debug(f"Failed to parse timestamp: {timestamp}")
        logger.debug(traceback.format_exc())
        return None

# =========================================================
# SCRAPE CHANNEL (UNCHANGED LOGIC)
# =========================================================

def scrape_channel(channel_name):

    global existing_data
    global existing_message_ids

    load_historical_messages()

    messages = driver.find_elements(
        By.XPATH,
        CONFIG["xpath_config"]["message_container"]
    )

    logger.info(f"Messages Found: {len(messages)}")

    current_seen = set()
    new_count = 0
    new_messages = []

    for msg in messages:

        try:

            text = ""
            caption = ""
            language = "unknown"
            content_language_confidence = None
            timestamp = None
            external_links = []

            image_url = None
            video_url = None
            audio_url = None
            document_url = None

            try:
                text_element = msg.find_element(
                    By.XPATH,
                    './/span[contains(@class,"selectable-text")]'
                )
                text = text_element.text.strip()
            except Exception:
                pass

            try:
                caption_elements = msg.find_elements(
                    By.XPATH,
                    './/div[contains(@class,"copyable-text")]//span'
                )
                caption = " ".join([x.text for x in caption_elements if x.text.strip()])
            except Exception:
                pass

            try:
                timestamp = msg.get_attribute("data-pre-plain-text")
            except Exception:
                pass

            message_datetime = parse_message_datetime(timestamp)

            if message_datetime:
                if message_datetime < start_date or message_datetime > end_date:
                    continue

            combined_text = f"{text} {caption}".strip()

            if combined_text:

                try:

                    language = detect(
                        combined_text
                    )

                    # langdetect does not provide probability scores.
                    # Since detection succeeded, assign a default confidence.
                    content_language_confidence = 1.0

                except LangDetectException:

                    language = "unknown"
                    content_language_confidence = None

            try:
                links = msg.find_elements(By.TAG_NAME, "a")

                for link in links:
                    href = link.get_attribute("href")
                    if href and href.startswith("http"):
                        external_links.append(href)
            except Exception:
                pass

            if not text and not caption and not external_links:
                continue

            unique_string = (
                channel_name.strip().lower() +
                text.strip().lower() +
                caption.strip().lower() +
                str(timestamp).strip()
            )

            message_id = hashlib.md5(
                unique_string.encode("utf-8")
            ).hexdigest()

            if message_id in current_seen:
                continue

            if message_id in existing_message_ids:
                continue

            current_seen.add(message_id)
            existing_message_ids.add(message_id)

            data = {
                "message_id": message_id,
                "platform": "whatsapp",
                "channel": channel_name,
                "scraped_at": str(datetime.utcnow()),
                "timestamp": timestamp,
                "message_datetime": str(message_datetime),
                "language": language,
                "content_language_confidence": content_language_confidence,
                "text": text,
                "caption": caption,
                "external_links": external_links,
                "media": {
                    "image_url": image_url,
                    "video_url": video_url,
                    "audio_url": audio_url,
                    "document_url": document_url
                }
            }

            existing_data.append(data)
            new_messages.append(data)
            new_count += 1

        except Exception:
            logger.error("Message Error")
            logger.error(traceback.format_exc())

    try:
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(existing_data, f, indent=4, ensure_ascii=False)

    except Exception:
        logger.error(f"FAILED TO WRITE OUTPUT FILE: {output_file}")
        logger.error(traceback.format_exc())
        raise

    #
    # Mirror the new messages into whatsapp_messages so the
    # dashboard sees them. The JSON file above remains the
    # source of truth / local backup either way — a DB outage
    # here only logs a warning, it never fails the crawl.
    #

    if new_messages:

        db_conn = get_db_connection()

        if db_conn is not None:

            try:
                for message in new_messages:
                    insert_message_to_db(db_conn, message)

                db_conn.commit()

                logger.info(
                    f"Inserted {len(new_messages)} message(s) "
                    "into whatsapp_messages"
                )

            except Exception:
                logger.error("Failed to insert messages into the database.")
                logger.error(traceback.format_exc())
                db_conn.rollback()

            finally:
                db_conn.close()

        else:
            logger.warning(
                "Database unavailable — messages saved to "
                f"{output_file} only."
            )

    logger.info(f"CHANNEL COMPLETED: {channel_name}")
    logger.info(f"NEW POSTS: {new_count}")
    logger.info(f"TOTAL POSTS: {len(existing_data)}")

# =========================================================
# CRAWLER
# =========================================================

def run_crawler():

    logger.info("STARTING SCHEDULED CRAWL")

    started_at = datetime.utcnow()

    channels = load_channels()

    items_loaded_start = len(existing_data)

    channels_succeeded = 0
    channels_failed = 0
    errors = 0

    for channel_name in channels:
        try:
            open_channel(channel_name)
            scrape_channel(channel_name)
            channels_succeeded += 1
        except Exception:
            logger.error(f"Channel Error: {channel_name}")
            logger.error(traceback.format_exc())
            channels_failed += 1
            errors += 1

    logger.info("CRAWL COMPLETED")
    driver.refresh()

    finished_at = datetime.utcnow()

    rows_inserted = len(existing_data) - items_loaded_start

    status = (
        "SUCCESS" if channels_failed == 0
        else "PARTIAL_SUCCESS" if channels_succeeded > 0
        else "FAILED"
    )

    record_pipeline_run({
        "pipeline_name": PIPELINE_NAME,
        "item_type": "channel",
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds":
            int((finished_at - started_at).total_seconds()),
        "status": status,
        "items_loaded": items_loaded_start,
        "items_processed": len(channels),
        "rows_collected": rows_inserted,
        "rows_inserted": rows_inserted,
        "duplicates_skipped": 0,
        "warnings": 0,
        "warning_summary": None,
        "errors": errors,
        "error_summary":
            f"{channels_failed} channel(s) failed" if errors else None,
        "status_message":
            f"{channels_succeeded}/{len(channels)} channels succeeded",
        "channels_attempted": len(channels),
        "channels_succeeded": channels_succeeded,
        "channels_failed": channels_failed,
    })

# =========================================================
# SCHEDULER
# =========================================================

scheduler = BlockingScheduler()

def scheduled_crawler():

    try:
        run_crawler()
    except Exception:
        logger.error("CRAWL FAILED")
        logger.error(traceback.format_exc())

    next_run = datetime.now() + timedelta(
        minutes=CONFIG["scraper_settings"]["crawl_interval_minutes"]
    )

    logger.info("====================================")
    logger.info(f"NEXT CRAWL SCHEDULED AT: {next_run}")
    logger.info("====================================")

    try:
        scheduler.add_job(
            scheduled_crawler,
            trigger="date",
            run_date=next_run,
            id=f"crawl_{next_run.timestamp()}"
        )
    except Exception:
        logger.error("FAILED TO SCHEDULE NEXT CRAWL")
        logger.error(traceback.format_exc())

# =========================================================
# FIRST RUN IMMEDIATELY
# =========================================================

scheduled_crawler()

# =========================================================
# START SCHEDULER
# =========================================================

logger.info("====================================")
logger.info("APSCHEDULER STARTED")
logger.info("FIRST CRAWL COMPLETED")
logger.info("NEXT CRAWL = 15 MIN AFTER COMPLETION")
logger.info("====================================")

try:
    scheduler.start()

except KeyboardInterrupt:
    logger.info("CTRL + C DETECTED, STOPPING SCRAPER")

except Exception:
    logger.error("UNEXPECTED SCHEDULER ERROR")
    logger.error(traceback.format_exc())

finally:
    try:
        scheduler.shutdown(wait=False)
    except Exception:
        logger.error("Error shutting down scheduler")
        logger.error(traceback.format_exc())

    try:
        driver.quit()
    except Exception:
        logger.error("Error closing browser")
        logger.error(traceback.format_exc())

    logger.info("WHATSAPP SCRAPER STOPPED")