# =========================================================
# IMPORTS
# =========================================================

import shutil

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
import signal
import subprocess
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
#   - The channel list is read from PostgreSQL public.monitor_targets
#     (platform='whatsapp', target_type='channel'; managed from the
#     dashboard's Channels page), so adding/disabling a channel in the
#     UI takes effect on the next scheduled crawl automatically.
#     There is no file fallback: if the DB cannot be read the crawl fails.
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

# social_media/ holds target_store.py (monitor_targets reader) and central_logging/
_SOCIAL_MEDIA_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
from target_store import load_target_rows

# --- central pipeline logging (fail-open) ---
try:
    from central_logging.run_scope import central_run, report_run
except Exception:  # never let central logging stop the scraper
    def central_run(*_a, **_k):
        return lambda _fn: _fn

    def report_run(*_a, **_k):
        return None
# --------------------------------------------

DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "port": os.getenv("DB_PORT"),
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
}

PIPELINE_NAME = "whatsapp_channel_monitor"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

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
    Enabled channel names from PostgreSQL public.monitor_targets
    (platform='whatsapp', target_type='channel'). Fails closed
    (TargetStoreError) - there is no file fallback.
    """

    channels = [r["value"] for r in load_target_rows("whatsapp", "channel")]

    logger.info(
        f"Loaded {len(channels)} enabled channel(s) from "
        "monitor_targets (whatsapp/channel)"
    )

    return channels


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
# it's re-read from monitor_targets (see load_channels()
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
# CHROME OPTIONS  +  DRIVER LIFECYCLE
# =========================================================

browser = CONFIG["browser_settings"]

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

# ---------------------------------------------------------
# PERSISTENT SESSION (Chrome User Profile)
# Reuses the same Chrome profile so WhatsApp Web stays logged
# in across runs. Login (QR scan) is only needed once, or
# again if WhatsApp itself expires the session.
# Resolve to an absolute path up front — a relative path can be
# interpreted against the wrong working directory depending on how
# Chrome is launched (a common cause of "DevToolsActivePort file
# doesn't exist").
# ---------------------------------------------------------
user_data_dir = browser.get("user_data_dir")
profile_directory = browser.get("profile_directory", "Default")

if user_data_dir:
    user_data_dir = os.path.abspath(user_data_dir)
    os.makedirs(user_data_dir, exist_ok=True)
else:
    logger.warning(
        "No 'user_data_dir' set in browser_settings — session will NOT persist "
        "and you will need to scan the QR code every run."
    )


def build_chrome_options():
    """
    Build a FRESH ChromeOptions on every call. A ChromeOptions instance
    can't be safely reused across webdriver.Chrome() constructions, and
    restart_driver() has to build a brand new browser mid-run.
    """
    options = webdriver.ChromeOptions()

    if browser["start_maximized"]:
        options.add_argument("--start-maximized")

    if browser["disable_dev_shm_usage"]:
        options.add_argument("--disable-dev-shm-usage")

    if browser["no_sandbox"]:
        options.add_argument("--no-sandbox")

    if browser["disable_gpu"]:
        options.add_argument("--disable-gpu")

    # ---------------------------------------------------------
    # MEMORY HARDENING
    # This scraper has repeatedly had Chrome's renderer killed
    # mid-scroll on memory-tight hosts (usually the OOM killer):
    # the chromedriver port then refuses every connection for the
    # rest of the run — "[Errno 111] Connection refused". Cap
    # Chrome's memory footprint and cut its background work so a
    # single heavy channel is less likely to tip the box over.
    # ---------------------------------------------------------
    options.add_argument("--renderer-process-limit=1")
    options.add_argument("--js-flags=--max-old-space-size=512")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-background-networking")
    options.add_argument("--disable-background-timer-throttling")
    options.add_argument("--disable-renderer-backgrounding")
    options.add_argument("--disable-features=Translate,MediaRouter,OptimizationHints")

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

    options.add_experimental_option("detach", browser["detach_browser"])

    if user_data_dir:
        options.add_argument(f"--user-data-dir={user_data_dir}")
        options.add_argument(f"--profile-directory={profile_directory}")

        # remote-debugging-port=0 lets Chrome pick a free port itself
        # instead of relying on a fixed one that may already be in use
        # (a cause of the "DevToolsActivePort file doesn't exist" crash).
        options.add_argument("--remote-debugging-port=0")
        options.add_argument("--disable-extensions")

        logger.info(f"Using persistent Chrome profile: {user_data_dir} ({profile_directory})")

    return options


def _kill_stale_profile_processes():
    """
    When Chrome's renderer gets OOM-killed mid-run, driver.quit() can no
    longer reach the dead chromedriver to tell it to close its child Chrome
    process — that Chrome (and chromedriver) is left running as an orphan,
    still holding user_data_dir open. If restart_driver() then launches a
    NEW Chrome against the same profile while that orphan is still alive,
    the new Chrome can't properly acquire the profile and WhatsApp Web
    hangs forever (never shows the chat list or a QR code), which is what
    made establish_whatsapp_session() time out during recovery instead of
    the crawl actually recovering.

    Mirrors main.py's post-exit _whatsapp_kill_chrome_profile() sweep, but
    runs INSIDE the still-alive scraper process before it tries to start a
    replacement Chrome, which that post-exit sweep can't cover.
    """
    if not user_data_dir:
        return

    profile_str = os.path.abspath(user_data_dir)

    try:
        result = subprocess.run(
            ["ps", "-eo", "pid,args"],
            capture_output=True, text=True, timeout=15,
        )
        lines = result.stdout.splitlines()[1:]
    except Exception:
        logger.warning("Could not list system processes to sweep for a stale Chrome profile lock.")
        return

    killed = []
    for line in lines:
        line = line.strip()
        if not line or profile_str not in line or "chrome" not in line.lower():
            continue

        parts = line.split(None, 1)
        if not parts:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue

        if pid == os.getpid():
            continue

        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except ProcessLookupError:
            pass
        except Exception:
            logger.warning(f"Failed to kill lingering Chrome PID {pid}.")

    if killed:
        logger.warning(
            f"Killed {len(killed)} lingering Chrome/chromedriver process(es) still "
            f"holding profile {profile_str} before restarting: PID(s) {killed}."
        )


def _clear_stale_profile_locks():
    """
    A Chrome process that was killed (rather than quit cleanly) leaves
    Singleton* lock files in the profile folder. The next Chrome then
    refuses to reuse that profile. Safe to remove now that
    _kill_stale_profile_processes() has ensured no Chrome is actually
    running against it.
    """
    if not user_data_dir:
        return
    for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            os.unlink(os.path.join(user_data_dir, lock_name))
        except OSError:
            pass


def start_driver():
    """Launch Chrome + chromedriver and return the driver. Raises on failure."""
    # Prefer the OS-managed chromedriver (kept version-matched to the
    # installed browser by the package manager, e.g. the chromium snap
    # on Linux) over webdriver_manager's own download, which can drift
    # out of sync with the installed browser version and fail with
    # SessionNotCreatedException.
    system_chromedriver = shutil.which("chromedriver")
    driver_path = system_chromedriver or ChromeDriverManager().install()

    drv = webdriver.Chrome(
        service=Service(driver_path),
        options=build_chrome_options()
    )

    logger.info("Chrome started successfully")

    # WhatsApp Web sniffs the User-Agent and refuses to load (shows a
    # "works with Google Chrome 100+" notice instead of the QR/chat UI)
    # if it contains "HeadlessChrome" — which `--headless=new` still
    # reports on some Chromium builds even though the renderer is
    # otherwise identical to normal Chrome. Strip it via CDP so headless
    # runs behave the same as a visible window.
    current_ua = drv.execute_script("return navigator.userAgent")
    if "Headless" in current_ua:
        patched_ua = current_ua.replace("HeadlessChrome", "Chrome")
        drv.execute_cdp_cmd("Network.setUserAgentOverride", {"userAgent": patched_ua})
        logger.info("Patched headless User-Agent so WhatsApp Web doesn't reject it")

    return drv


def _any_element_present(drv, xpaths, timeout):
    """Return True as soon as any one of the given xpaths appears."""
    end_time = time.time() + timeout
    while time.time() < end_time:
        for xpath in xpaths:
            try:
                if drv.find_elements(By.XPATH, xpath):
                    return True
            except Exception:
                continue
        time.sleep(1)
    return False


def establish_whatsapp_session(drv):
    """
    Open WhatsApp Web on drv and wait until the chat list is visible.
    Raises RuntimeError if login/loading times out.
    """
    drv.get("https://web.whatsapp.com")
    logger.info("WhatsApp Web page requested, checking session state...")

    # Step 1: is the chat list already visible? (existing/persisted session)
    if _any_element_present(drv, LOGGED_IN_XPATHS, LOGIN_CHECK_TIMEOUT):
        logger.info("Existing WhatsApp session detected — no login required, continuing automatically.")
        logger.info("WhatsApp Web loaded, proceeding with scraper")
        return

    # Step 2: no session yet — either a QR code is showing (first-time login)
    # or the page is just slow to load. Either way, wait for the chat list to
    # appear (which happens right after a QR scan) instead of blocking on input().
    if _any_element_present(drv, QR_XPATHS, 5):
        logger.warning(
            "No existing session found. QR code displayed in the browser window — "
            f"please scan it. Waiting up to {QR_SCAN_TIMEOUT} seconds..."
        )
    else:
        logger.info("Waiting for WhatsApp Web to finish loading...")

    if _any_element_present(drv, LOGGED_IN_XPATHS, QR_SCAN_TIMEOUT):
        logger.info("Login detected — session established, continuing automatically.")
        logger.info("WhatsApp Web loaded, proceeding with scraper")
        return

    raise RuntimeError(
        "Timed out waiting for WhatsApp Web to load/log in. "
        "Check the browser window, or increase 'qr_scan_timeout_seconds' in config.json."
    )


# =========================================================
# START DRIVER
# =========================================================

logger.info("Starting Chrome...")

try:
    driver = start_driver()
except Exception:
    logger.error("FAILED TO START CHROME DRIVER")
    logger.error(traceback.format_exc())
    sys.exit(1)

try:
    establish_whatsapp_session(driver)
except Exception:
    logger.error(traceback.format_exc())
    sys.exit(1)


def dismiss_whats_new_popup(timeout=3):
    """
    WhatsApp Web occasionally shows a "What's new on WhatsApp Web" feature
    announcement modal (role='dialog', aria-modal='true') that covers the
    Channels tab and blocks every click underneath it. It only needs a
    click on its "Continue" button (or the X close icon) to go away, but
    in headless mode nobody is there to click it, so every subsequent
    click silently fails with ElementClickIntercepted. Dismiss it
    proactively wherever it might appear instead of waiting to hit it.
    """
    dismiss_xpaths = [
        "//div[@role='dialog']//button[contains(normalize-space(.), 'Continue')]",
        "//div[@role='dialog']//button[contains(normalize-space(.), 'Got it')]",
        "//div[@role='dialog']//button[contains(normalize-space(.), 'Not now')]",
        "//div[@role='dialog']//button[contains(normalize-space(.), 'OK')]",
        "//div[@role='dialog']//button[@aria-label='Close']",
    ]
    end_time = time.time() + timeout
    while time.time() < end_time:
        for xpath in dismiss_xpaths:
            try:
                buttons = driver.find_elements(By.XPATH, xpath)
                if buttons and buttons[0].is_displayed():
                    buttons[0].click()
                    logger.info("Dismissed a 'What's new' popup that was covering the page")
                    time.sleep(1)
                    return True
            except Exception:
                continue
        time.sleep(0.5)
    return False


dismiss_whats_new_popup()

# =========================================================
# FUNCTION : OPEN CHANNEL
# (HARDENED: explicit waits + retries instead of blind
# time.sleep, so automatic opening succeeds more reliably
# before falling back to manual mode)
# =========================================================

AUTO_OPEN_RETRIES = 2
AUTO_OPEN_WAIT_SECONDS = 5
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

    dismiss_whats_new_popup(timeout=1)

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

        # This scraper runs unattended (cron/systemd, no controlling terminal), so
        # there is never a human available to manually open the channel and press
        # Enter here - input() used to raise OSError [Errno 9] Bad file descriptor
        # instead of ever letting a human intervene. Fail this channel cleanly so
        # run_crawler()'s existing per-channel error handling logs it and moves on
        # to the next channel; the debug dump above still has what's needed to fix
        # the search_boxes/channel_selectors xpaths in config.json.
        raise RuntimeError(
            f"Automatic open failed for '{channel_name}' after {AUTO_OPEN_RETRIES} "
            f"attempts - no manual fallback available in unattended mode."
        )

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
            # If Chrome itself has died there's nothing left to scroll —
            # bail out now instead of grinding through every remaining
            # attempt. run_crawler() will notice and try to restart it.
            try:
                driver.execute_script("return 1")
            except Exception:
                logger.error("Browser session lost during historical scroll — aborting scroll")
                break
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
# DRIVER RESTART (recover from a browser that died mid-run)
# =========================================================

def driver_is_alive():
    """Cheap liveness probe — False once chromedriver/Chrome has gone."""
    try:
        driver.execute_script("return 1")
        return True
    except Exception:
        return False


def restart_driver():
    """
    Rebuild Chrome after its renderer / chromedriver has been killed
    mid-run (the OOM killer on a memory-tight host is the usual cause).
    Reassigns the module-level `driver` so every other function picks
    up the fresh session. Returns True on a clean, logged-in restart.
    """
    global driver

    logger.warning("Browser session looks dead — attempting to restart Chrome...")

    try:
        driver.quit()
    except Exception:
        pass

    # driver.quit() above can't reach a chromedriver that's already dead,
    # so the crashed Chrome (and chromedriver) may still be alive as an
    # orphan holding the profile. Kill it by PID before starting a
    # replacement Chrome against the same profile, or the new Chrome will
    # hang instead of loading WhatsApp Web.
    _kill_stale_profile_processes()
    _clear_stale_profile_locks()

    try:
        driver = start_driver()
        establish_whatsapp_session(driver)
        dismiss_whats_new_popup()
        logger.info("Chrome restarted successfully — resuming crawl")
        return True
    except Exception:
        logger.error("Failed to restart Chrome after crash")
        logger.error(traceback.format_exc())
        return False


# =========================================================
# CRAWLER
# =========================================================

CHANNEL_BATCH_STATE_FILE = os.path.join(SCRIPT_DIR, "channel_batch_state.json")


def _load_channel_batch_offset(total: int) -> int:
    try:
        with open(CHANNEL_BATCH_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return int(data.get("offset", 0)) % total
    except Exception:
        pass
    return 0


def _save_channel_batch_offset(offset: int, total: int) -> None:
    try:
        with open(CHANNEL_BATCH_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "offset": offset % total,
                "total": total,
                "updated_at": datetime.utcnow().isoformat(),
            }, f, indent=2)
    except Exception as exc:
        logger.warning(f"Failed to save WhatsApp channel batch cursor: {exc}")


@central_run("whatsapp", PIPELINE_NAME, target_type="channel")
def run_crawler():

    logger.info("STARTING SCHEDULED CRAWL")

    started_at = datetime.utcnow()

    all_channels = load_channels()
    channels_per_cycle = int(
        os.getenv("WHATSAPP_CHANNELS_PER_CYCLE")
        or CONFIG.get("scraper_settings", {}).get("channels_per_cycle", 0)
        or 0
    )
    batch_offset = 0
    if channels_per_cycle > 0 and len(all_channels) > channels_per_cycle:
        batch_offset = _load_channel_batch_offset(len(all_channels))
        channels = [
            all_channels[(batch_offset + i) % len(all_channels)]
            for i in range(channels_per_cycle)
        ]
        logger.info(
            f"[BATCH] WhatsApp channel rotation: {len(channels)}/{len(all_channels)} "
            f"channels (offset={batch_offset})"
        )
    else:
        channels = all_channels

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

            # A dead browser makes every remaining channel fail the same
            # way (Connection refused on the chromedriver port). Try once
            # to bring Chrome back; if that fails, stop the crawl now
            # instead of spinning through the rest of the list.
            if not driver_is_alive():
                logger.error(f"Browser session is dead after '{channel_name}'")
                if not restart_driver():
                    logger.error("Could not recover the browser — ending this crawl early")
                    break

    # NOT "CRAWL COMPLETED" here: main.py sends SIGINT the moment it reads that text, which killed this process in
    # driver.refresh() below, before record_pipeline_run() ran (whatsapp_pipeline_runs stayed empty). The marker is
    # logged once the run row is written, at the end of this function.
    logger.info("CRAWL LOOP FINISHED - recording the run")
    if channels_per_cycle > 0 and len(all_channels) > channels_per_cycle:
        processed = channels_succeeded + channels_failed
        if processed > 0:
            next_offset = (batch_offset + processed) % len(all_channels)
            _save_channel_batch_offset(next_offset, len(all_channels))
            logger.info(
                f"[BATCH] WhatsApp cursor advanced: {batch_offset} -> {next_offset} "
                f"(total={len(all_channels)})"
            )
    try:
        driver.refresh()
    except Exception:
        logger.debug("driver.refresh() after crawl failed (browser gone) — ignoring")

    finished_at = datetime.utcnow()

    rows_inserted = len(existing_data) - items_loaded_start

    status = (
        "SUCCESS" if channels_failed == 0
        else "PARTIAL_SUCCESS" if channels_succeeded > 0
        else "FAILED"
    )

    report_run(
        status=status,
        targets_loaded=len(channels),
        targets_processed=channels_succeeded + channels_failed,
        items_processed=rows_inserted,
        items_saved=rows_inserted,
        duplicates=0,
        errors=errors,
        message=f"{channels_succeeded}/{len(channels)} channels succeeded",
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

    # "CRAWL COMPLETED" (the marker main.py SIGINTs on) is logged by scheduled_crawler() AFTER this function returns: the central_run wrapper
    # finalises the run row only when run_crawler() returns, and a SIGINT 5 ms after the marker landed inside it (run marked FAILED, KeyboardInterrupt).

# =========================================================
# SCHEDULER
# =========================================================

scheduler = BlockingScheduler()

def scheduled_crawler():
    """Run one crawl. Returns True on success, False if it failed (the next crawl is still scheduled)."""
    crawl_ok = True

    try:
        run_crawler()
        logger.info("CRAWL COMPLETED")   # marker main.py waits for: the run row is saved and closed by now
    except Exception:
        crawl_ok = False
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

    return crawl_ok

# =========================================================
# FIRST RUN IMMEDIATELY
# =========================================================

_first_crawl_ok = scheduled_crawler()

# =========================================================
# START SCHEDULER
# =========================================================

logger.info("====================================")
logger.info("APSCHEDULER STARTED")
if _first_crawl_ok:
    logger.info("FIRST CRAWL COMPLETED")
else:
    logger.error("FIRST CRAWL FAILED (see the error above); the scheduler will retry at the next interval")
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