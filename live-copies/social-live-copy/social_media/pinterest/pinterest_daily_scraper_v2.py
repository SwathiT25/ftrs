import re
import os
import sys
import json
import time
import base64
import random
import shutil
import subprocess
import threading
import requests

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import quote_plus, urlparse
from pathlib import Path

from psycopg2.extras import Json
from requests.adapters import HTTPAdapter
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

from db_config import get_db_connection
from utils.PipelineRunLogger import PipelineRunLogger

BASE_DIR = Path(__file__).resolve().parent

PIPELINE_LOGGER = None


class PinterestSignedOutError(Exception):
    """Raised when the persistent browser profile has lost its Pinterest login."""


class PinterestAccountLockedError(Exception):
    """
    Raised when Pinterest force-redirects the search page into its own
    account-recovery flow (e.g. /password/reset/). Unlike
    PinterestSignedOutError, re-running `python main.py --pinterest-login`
    will NOT fix this -- the account itself has been put on a security
    hold by Pinterest and needs to be cleared through Pinterest's own
    recovery flow (the email/website challenge) before any session,
    fresh or otherwise, will be allowed to search.
    """


class PinterestChallengeError(Exception):
    """
    Raised when Pinterest serves an invisible reCAPTCHA on the search
    page instead of the pin grid: the page stays on /search/pins/ (no
    redirect) and shows no visible "signed out"/"captcha" text -- it
    just silently renders zero pins every time, no matter how many
    times it's reloaded. This was previously indistinguishable from a
    genuinely empty search result, so the run would burn through every
    remaining keyword at 0 pins each instead of stopping. Like
    PinterestAccountLockedError, re-running --pinterest-login will NOT
    fix this -- the session itself is being challenge-gated.
    """

# =========================
# THREAD SAFETY
# =========================

COUNTER_LOCK = threading.Lock()
JSONL_LOCK = threading.Lock()

OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# =========================
# SHARED HTTP SESSION (comment fetching only)
# =========================

SESSION = requests.Session()

adapter = HTTPAdapter(
    pool_connections=32,
    pool_maxsize=32,
)

SESSION.mount("https://", adapter)
SESSION.mount("http://", adapter)


# =========================
# SETTINGS
# =========================
def _social_media_root_on_path():
    root = str(BASE_DIR.parent)
    if root not in sys.path:
        sys.path.append(root)


def load_keywords():
    # PostgreSQL (public.monitor_targets pinterest/keyword) is the only target
    # source; TargetStoreError propagates (fail closed, no file fallback).
    _social_media_root_on_path()
    from target_store import load_target_rows

    return [
        str(r["value"]).strip().lower()
        for r in load_target_rows("pinterest", "keyword")
        if str(r["value"] or "").strip()
    ]


# Loaded per run in get_keyword_batch() so a DB problem is reported by the run
# logger instead of failing at import time.
KEYWORDS = []

MAX_PINS_PER_KEYWORD = int(os.getenv("PINTEREST_MAX_PINS_PER_KEYWORD", "3"))
MAX_PIN_AGE_DAYS = int(os.getenv("PINTEREST_MAX_PIN_AGE_DAYS", "2"))
# Pins whose date could not be read (blank/odd pin pages) cannot be proven
# fresh. They used to be stored anyway ("missing_date_allowed"), which meant
# every pin stored since 2026-11-02 had posted_at NULL and none was verified
# to be inside the age window. Default: skip them. Set to 1 to keep them.
ALLOW_UNDATED_PINS = os.getenv("PINTEREST_ALLOW_UNDATED_PINS", "0") == "1"
SCROLL_COUNT = int(os.getenv("PINTEREST_SCROLL_COUNT", "2"))

HEADLESS = os.getenv("PINTEREST_HEADLESS", "true").lower() == "true"

KEYWORDS_PER_RUN = int(os.getenv("PINTEREST_KEYWORDS_PER_RUN", "8"))
PIN_SLEEP_MIN = float(os.getenv("PINTEREST_PIN_SLEEP_MIN", "0.5"))
PIN_SLEEP_MAX = float(os.getenv("PINTEREST_PIN_SLEEP_MAX", "1.5"))

SEARCH_RETRY_COUNT = int(os.getenv("PINTEREST_SEARCH_RETRY_COUNT", "2"))
KEYWORD_TIMEOUT_SECONDS = int(os.getenv("PINTEREST_KEYWORD_TIMEOUT_SECONDS", "120"))

STATE_FILE = BASE_DIR / "pinterest_keyword_state.txt"

# Single shared browser profile. No avatar rotation - one persistent,
# already-logged-in Chrome profile drives every run.
PROFILE_PATH = os.getenv(
    "PINTEREST_PROFILE_PATH",
    str(BASE_DIR / "profiles" / "pinterest_001"),
)

# Optional proxy as a JSON string, e.g. {"server": "http://host:port"}
PROXY_JSON = os.getenv("PINTEREST_PROXY")

# Worker pool for the network/DB post-processing stage (comment fetch + insert).
MAX_WORKERS = int(os.getenv("PINTEREST_MAX_WORKERS", "4"))

# 2026-11-11: Pinterest search is relevance-ranked, not date-ranked, and a
# pin's date is only known after opening its page. The scraper used to open
# just the first MAX_PINS_PER_KEYWORD links of every search, and the pins it
# rejected as "too old" were forgotten -- so the next rotation opened the
# very same old top results again and never got deeper into the results.
#   * MAX_CANDIDATES_PER_KEYWORD: how many unique pin links to read from a
#     search page (links are collected after every scroll, because Pinterest
#     drops off-screen pins from the DOM).
#   * MAX_PINS_PER_KEYWORD is now "how many NEW (not stored, not known-old)
#     pins to open per keyword", so every run examines fresh candidates.
#   * Pins found to be older than MAX_PIN_AGE_DAYS are remembered in
#     OLD_PINS_FILE and are not opened again.
MAX_CANDIDATES_PER_KEYWORD = int(os.getenv("PINTEREST_MAX_CANDIDATES_PER_KEYWORD", "40"))
OLD_PINS_FILE = BASE_DIR / "pinterest_old_pins.json"
OLD_PINS_KEEP_DAYS = 60
# 2026-11-11: when the WARP SOCKS proxy (PINTEREST_PROXY) is down every search
# fails with net::ERR_SOCKS_CONNECTION_FAILED. That used to be logged as
# "Processed 8 of 8 keywords successfully" while the keyword rotation moved on,
# silently skipping 8 keywords per run. Network failures are now detected, the
# run stops after NETWORK_FAIL_ABORT_STREAK keywords in a row, is recorded as
# FAILED, and the keyword index is put back so the keywords are retried.
NETWORK_ERROR_MARKERS = (
    "ERR_SOCKS", "ERR_PROXY", "ERR_TUNNEL", "ERR_CONNECTION",
    "ERR_NAME_NOT_RESOLVED", "ERR_INTERNET_DISCONNECTED",
)
NETWORK_FAIL_ABORT_STREAK = 3
_SEARCH_NETWORK_ERROR = [False]
_KNOWN_OLD_PINS = {}   # pin_id -> {"posted_at": iso, "checked": iso}
_OLD_PINS_LOCK = threading.Lock()

# Pinterest redirects a logged-in session to a locale subdomain (e.g.
# in.pinterest.com for India) -- building search URLs against a different
# subdomain (www.pinterest.com) than the one the session actually lives on
# causes every search to get redirected to an unrelated pin page instead of
# real results. Resolved once per run and cached here.
_SEARCH_DOMAIN = None


# =========================
# HELPERS
# =========================

def clean_text(text):
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def deadline_exceeded(deadline):
    return deadline is not None and time.monotonic() > deadline


def remaining_ms(deadline, default_ms=10000, min_ms=1000):
    if deadline is None:
        return default_ms

    remaining = int((deadline - time.monotonic()) * 1000)

    if remaining <= 0:
        return min_ms

    return max(min(remaining, default_ms), min_ms)


def safe_close_page(page):
    try:
        if page and not page.is_closed():
            page.close()
    except Exception:
        pass


# ---------------------------------------------------------------------
# Hang protection.
# Playwright's Locator.count() has no timeout: if Chromium's renderer
# wedges, the call blocks forever, the keyword deadline is never checked
# again, and main.py kills the whole run after 30 min (which then shows
# up as a misleading "BrokenPipeError" because the stdout pipe is gone
# and nothing is merged). Two layers:
#   1. locator_count_bounded(): a timeout-bearing presence check first.
#   2. a watchdog thread that SIGKILLs this process's Chromium if one
#      keyword makes no progress for KEYWORD_TIMEOUT_SECONDS + 90s, so
#      the blocked call raises and the run saves what it already has.
# ---------------------------------------------------------------------
_HEARTBEAT = [time.monotonic()]
_HANG_ABORTED = threading.Event()
_WATCHDOG_STOP = threading.Event()


def heartbeat():
    _HEARTBEAT[0] = time.monotonic()


def locator_count_bounded(page, selector, timeout_ms=2500):
    loc = page.locator(selector)
    try:
        loc.first.wait_for(state="attached", timeout=timeout_ms)
    except Exception:
        return 0
    return loc.count()


def _kill_own_chromium():
    me = os.getpid()
    parent_of = {}
    cmd_of = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                stat = f.read()
            parent_of[int(name)] = int(stat.rsplit(")", 1)[1].split()[1])
            with open(f"/proc/{name}/cmdline", "rb") as f:
                cmd_of[int(name)] = f.read().decode("utf-8", "ignore").lower()
        except Exception:
            continue
    descendants = set()
    changed = True
    while changed:
        changed = False
        for pid, ppid in parent_of.items():
            if pid not in descendants and (ppid == me or ppid in descendants):
                descendants.add(pid)
                changed = True
    killed = 0
    for pid in descendants:
        if "chrom" in cmd_of.get(pid, ""):
            try:
                os.kill(pid, 9)
                killed += 1
            except Exception:
                pass
    return killed


def _watchdog_loop():
    limit = KEYWORD_TIMEOUT_SECONDS + 90
    while not _WATCHDOG_STOP.wait(5):
        if time.monotonic() - _HEARTBEAT[0] > limit:
            _HANG_ABORTED.set()
            try:
                killed = _kill_own_chromium()
                PIPELINE_LOGGER.warning(
                    f"Watchdog: no progress for {limit}s (browser call hung); "
                    f"killed {killed} Chromium process(es) to unblock the run."
                )
            except Exception:
                pass
            return


def start_watchdog():
    heartbeat()
    _WATCHDOG_STOP.clear()
    threading.Thread(target=_watchdog_loop, name="pinterest-watchdog", daemon=True).start()


def stop_watchdog():
    _WATCHDOG_STOP.set()


def extract_pin_id(pin_url):
    match = re.search(r"/pin/(\d+)", pin_url or "")
    return match.group(1) if match else ""


def extract_hashtags(text):
    if not text:
        return []
    return sorted(set(re.findall(r"#\w+", text)))


def first_match(pattern, text, flags=0):
    m = re.search(pattern, text, flags)
    return m.group(1) if m else None


def parse_pinterest_date(date_str):
    """
    Converts:
    Sat, 22 Oct 2022 13:48:21 +0000

    into a datetime object.
    """

    if not date_str:
        return None

    try:
        return datetime.strptime(
            date_str,
            "%a, %d %b %Y %H:%M:%S %z"
        )
    except Exception:
        pass

    # Fallback format: ISO-8601 from the page's datePublished,
    # e.g. 2026-08-01T03:56:41.000Z
    try:
        parsed = datetime.fromisoformat(
            str(date_str).strip().replace("Z", "+00:00")
        )
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except Exception:
        return None


def extract_html_metadata(html):

    return {
        "published_date": (
            first_match(r'"createdAt":"([^"]+)"', html)
            or first_match(r'"datePublished":"([^"]+)"', html)
            or first_match(
                r'<meta[^>]+property="article:published_time"[^>]+content="([^"]+)"',
                html,
                re.IGNORECASE,
            )
        ),

        "creator_name": first_match(
            r'"fullName":"([^"]+)"',
            html,
        ),

        "creator_username": first_match(
            r'"username":"([^"]+)"',
            html,
        ),

        "title": first_match(
            r'<meta property="og:title" content="([^"]+)"',
            html,
            re.IGNORECASE,
        ),

        "description": first_match(
            r'<meta name="description" content="([^"]+)"',
            html,
            re.IGNORECASE,
        ),

        "comment_count": int(
            first_match(
                r'"commentCount":([0-9]+)',
                html,
            ) or 0
        ),
    }


def is_pin_recent_enough(row):

    posted_at = row.get("posted_at")

    # PINTEREST_MAX_PIN_AGE_DAYS <= 0 disables the age filter: every pin
    # is kept and stored together with its posted_at date.
    if MAX_PIN_AGE_DAYS <= 0:
        return True, "age_filter_off" if posted_at else "age_filter_off_missing_date"

    if not posted_at:
        if ALLOW_UNDATED_PINS:
            return True, "missing_date_allowed"
        return False, "missing_date_cannot_verify_fresh"

    parsed = posted_at if isinstance(posted_at, datetime) else parse_pinterest_date(posted_at)

    if not parsed:
        if ALLOW_UNDATED_PINS:
            return True, "unparseable_date_allowed"
        return False, "unparseable_date_cannot_verify_fresh"

    age_days = (
        datetime.now(timezone.utc) - parsed
    ).days

    if age_days > MAX_PIN_AGE_DAYS:

        return (
            False,
            f"old_pin_{age_days}_days"
        )

    return (
        True,
        f"recent_pin_{age_days}_days"
    )


def load_old_pin_cache():
    """Load pins previously found to be older than the age window."""

    _KNOWN_OLD_PINS.clear()

    try:
        with open(OLD_PINS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        print(f"Could not read {OLD_PINS_FILE.name} ({e}); starting with an empty cache.", flush=True)
        return

    cutoff = datetime.now(timezone.utc).timestamp() - OLD_PINS_KEEP_DAYS * 86400

    for pin_id, info in (data or {}).items():
        try:
            checked = datetime.fromisoformat(info["checked"]).timestamp()
        except Exception:
            continue
        if checked >= cutoff and info.get("posted_at"):
            _KNOWN_OLD_PINS[str(pin_id)] = info


def save_old_pin_cache():
    try:
        with _OLD_PINS_LOCK:
            snapshot = dict(_KNOWN_OLD_PINS)
        tmp = OLD_PINS_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snapshot, f)
        os.replace(tmp, OLD_PINS_FILE)
    except Exception as e:
        print(f"Could not save {OLD_PINS_FILE.name}: {e}", flush=True)


def remember_old_pin(row):
    """Remember a pin whose page showed a real date outside the window."""

    pin_id = row.get("pin_id")
    posted_at = row.get("posted_at")

    if not pin_id or not posted_at:
        return

    if not isinstance(posted_at, datetime):
        posted_at = parse_pinterest_date(posted_at)
        if not posted_at:
            return

    with _OLD_PINS_LOCK:
        _KNOWN_OLD_PINS[str(pin_id)] = {
            "posted_at": posted_at.isoformat(),
            "checked": datetime.now(timezone.utc).isoformat(),
        }


def is_known_old_pin(pin_id):
    """True if this pin was already seen with a date older than the window."""

    if MAX_PIN_AGE_DAYS <= 0 or not pin_id:
        return False

    info = _KNOWN_OLD_PINS.get(str(pin_id))
    if not info:
        return False

    parsed = parse_pinterest_date(info.get("posted_at"))
    if not parsed:
        return False

    return (datetime.now(timezone.utc) - parsed).days > MAX_PIN_AGE_DAYS


def hide_login_overlay(page):
    """
    Escape-only. This used to also do page.locator("body").click() to
    dismiss overlays by clicking "outside" them -- but on a Pinterest
    search/results page the body is packed edge-to-edge with pin cards,
    so that click almost always lands on a pin thumbnail instead of
    empty space and navigates the whole tab away to that pin. That was
    the actual cause of "Pinterest redirected away from search" /
    "Redirected while scrolling" on unrelated keywords -- the scraper
    was clicking its own results away, not Pinterest blocking anything.
    Escape is the standard dismissal for overlay/modal UI and carries
    no navigation risk.
    """
    try:
        page.keyboard.press("Escape", timeout=1000)
    except Exception:
        pass


def detect_login_overlay(page):
    try:
        body = clean_text(page.locator("body").inner_text(timeout=2000)).lower()
        login_words = [
            "log in",
            "sign up",
            "continue with google",
            "continue with facebook",
            "welcome to pinterest",
        ]
        return any(word in body for word in login_words)
    except Exception:
        return False


def detect_block_or_challenge(page):
    try:
        body = clean_text(page.locator("body").inner_text(timeout=2000)).lower()
        challenge_words = [
            "captcha",
            "verify you are human",
            "unusual traffic",
            "access denied",
            "blocked",
        ]
        return any(word in body for word in challenge_words)
    except Exception:
        return False


def detect_signed_out(page):
    """
    Distinct from detect_login_overlay(): that one fires on generic
    "log in"/"sign up" text Pinterest shows in places like the footer
    even to logged-in users. These phrases only show up once the
    persistent profile's session has actually been invalidated -- and
    once that happens, the search page renders zero pin results no
    matter how many times it's reloaded, so every keyword this run
    would otherwise silently fail with a useless "zero pins" diagnostic
    instead of the real cause.
    """
    try:
        body = clean_text(page.locator("body").inner_text(timeout=2000)).lower()
        signed_out_phrases = [
            "you are signed out",
            "log in to keep exploring",
        ]
        return any(phrase in body for phrase in signed_out_phrases)
    except Exception:
        return False


def detect_recaptcha_challenge(page):
    """
    detect_block_or_challenge() scans visible body text for words like
    "captcha" -- but the reCAPTCHA Pinterest serves on a gated search
    page is an invisible floating badge inside a cross-origin iframe,
    which never shows up in page.locator("body").inner_text(). Checking
    the DOM for Google's iframe (title="reCAPTCHA" is the same on every
    skin/site) is the only reliable signal for this case.
    """
    try:
        return page.locator('iframe[title="reCAPTCHA"]').count() > 0
    except Exception:
        return False


def is_genuine_empty_result(body_text):
    """
    Pinterest embeds the invisible reCAPTCHA iframe on ordinary pages too,
    so "zero pins + reCAPTCHA iframe" alone also matches a keyword that
    simply has no results. For those Pinterest renders its own visible
    "Sorry, we couldn't find any Pins for this search" message (seen with
    the same keywords on every run, e.g. 'hambantota port'). That is an
    empty keyword, not a challenge-gated session, and must not abort the
    whole run. Matching on "find any pins" avoids apostrophe variants.
    """
    try:
        return "find any pins" in (body_text or "").lower()
    except Exception:
        return False


def save_failure_screenshot(page, label, failure_type):
    try:
        os.makedirs("logs/screenshots", exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_label = label or "unknown_pin"
        path = f"logs/screenshots/{safe_label}_{failure_type}_{timestamp}.png"
        page.screenshot(path=path, full_page=True)
        return path
    except Exception as e:
        print(f"Screenshot failed: {e}", flush=True)
        return None


def decode_aggregated_pin_id(node_id):

    try:

        decoded = (
            base64.b64decode(node_id)
            .decode("utf-8")
        )

        return decoded.split(":")[1]

    except Exception:
        return None


def extract_media(pin):

    videos = pin.get("videos") or {}

    video_list = videos.get("videoList") or {}

    # direct mp4 first
    if (
        "v720P" in video_list
        and video_list["v720P"].get("url")
    ):
        return (
            "video",
            video_list["v720P"]["url"]
        )

    # fallback
    for video in video_list.values():

        if (
            isinstance(video, dict)
            and video.get("url")
        ):
            return (
                "video",
                video["url"]
            )

    image = (
        pin.get("images_orig")
        or pin.get("images")
        or {}
    )

    if image.get("url"):

        return (
            "image",
            image["url"]
        )

    return None, None


def fetch_comments(
    cookies,
    pin_id,
    aggregated_pin_id,
):

    url = (
        "https://www.pinterest.com/"
        "resource/UnifiedCommentsResource/get/"
    )

    params = {
        "source_url": f"/pin/{pin_id}/",
        "data": json.dumps(
            {
                "options": {
                    "aggregated_pin_id": aggregated_pin_id,
                    "comment_featured_ids": [],
                    "page_size": 10,
                    "redux_normalize_feed": True,
                    "is_reversed": False,
                },
                "context": {},
            }
        ),
        "_": str(
            int(time.time() * 1000)
        ),
    }

    headers = {
        "accept":
            "application/json, text/javascript, */*, q=0.01",

        "x-requested-with":
            "XMLHttpRequest",

        "x-pinterest-source-url":
            f"/pin/{pin_id}/",

        "x-pinterest-appstate":
            "active",

        "x-pinterest-pws-handler":
            "www/pin/[id].js",

        "x-app-version":
            "e1e4c4f",

        "referer":
            "https://in.pinterest.com/",

        "user-agent":
            (
                "Mozilla/5.0 "
                "(Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 "
                "(KHTML, like Gecko) "
                "Chrome/148.0.0.0 "
                "Safari/537.36"
            ),
    }

    try:

        response = SESSION.get(
            url,
            params=params,
            headers=headers,
            cookies=cookies,
            timeout=10,
        )

        response.raise_for_status()

        data = response.json()

        return (
            data.get(
                "resource_response",
                {}
            ).get(
                "data",
                []
            )
        )

    except Exception as e:

        PIPELINE_LOGGER.exception(
            e,
            friendly_message="Pinterest comment fetch failed",
            count_as_error=False,
        )

        return []


def extract_pin_payload(html):

    relay_matches = re.findall(
        r'window\.__PWS_RELAY_REGISTER_COMPLETED_REQUEST__\([^,]+,\s*({.*?})\);',
        html,
        re.DOTALL,
    )

    best_pin = None
    best_score = -1

    for payload in relay_matches:

        if "v3GetPinQueryv2" not in payload:
            continue

        try:

            data = json.loads(payload)

            query_data = (
                data.get("data", {})
                .get("v3GetPinQueryv2")
            )

            if (
                isinstance(query_data, dict)
                and query_data.get("__typename") == "PinNotFound"
            ):
                continue

            pin_candidate = (
                data["data"]
                ["v3GetPinQueryv2"]
                ["data"]
            )

            rich_metadata = (
                pin_candidate.get("richMetadata")
                or {}
            )

            score = 0

            if rich_metadata.get("title"):
                score += 1

            if rich_metadata.get("description"):
                score += 3

            if pin_candidate.get(
                "closeupUnifiedDescription"
            ):
                score += 2

            if pin_candidate.get(
                "images_orig"
            ):
                score += 1

            videos = (
                pin_candidate.get("videos")
                or {}
            )

            if videos:
                score += 2

            if score > best_score:

                best_score = score
                best_pin = pin_candidate

        except Exception:
            continue

    return best_pin


def insert_good_row(conn, row):
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pinterest_posts (
                    keyword,
                    search_url,
                    pin_url,
                    pin_id,
                    title,
                    description,
                    hashtags,
                    comment_text,
                    comment_count,
                    creator_name,
                    creator_username,
                    media_url,
                    external_link,
                    posted_at,
                    scraped_at
                )
                VALUES (
                    %(keyword)s,
                    %(search_url)s,
                    %(pin_url)s,
                    %(pin_id)s,
                    %(title)s,
                    %(description)s,
                    %(hashtags)s,
                    %(comment_text)s,
                    %(comment_count)s,
                    %(creator_name)s,
                    %(creator_username)s,
                    %(media_url)s,
                    %(external_link)s,
                    %(posted_at)s,
                    %(scraped_at)s
                )
                ON CONFLICT (pin_id) DO NOTHING;
                """,
                {
                    **row,
                    "hashtags": Json(row.get("hashtags", [])),
                },
            )

            inserted = cur.rowcount == 1
            conn.commit()
            return inserted

    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass

        PIPELINE_LOGGER.exception(
            e,
            friendly_message="Pinterest DB insert failed",
        )

        raise


def write_jsonl(row):
    """
    Append a single Pinterest record to today's JSONL output file.
    """

    output_file = (
        OUTPUT_DIR /
        f"pinterest_results_{datetime.now().strftime('%Y%m%d')}.jsonl"
    )

    with JSONL_LOCK:

        with open(
            output_file,
            "a",
            encoding="utf-8"
        ) as f:

            json.dump(
                row,
                f,
                ensure_ascii=False,
                default=str
            )

            f.write("\n")


def load_existing_pin_ids(conn):
    """
    Load recently-seen pin ids once so the browser loop can skip
    known duplicates in memory instead of hitting the DB per pin.
    """

    cur = conn.cursor()

    cur.execute("""
        SELECT pin_id
        FROM pinterest_posts
        WHERE pin_id IS NOT NULL
            AND scraped_at >= NOW() - INTERVAL '30 days';
    """)

    ids = {
        row[0]
        for row in cur.fetchall()
    }

    cur.close()

    return ids


def get_keyword_batch():

    global KEYWORDS
    KEYWORDS = load_keywords()
    keywords = [k.strip().lower() for k in KEYWORDS]
    total = len(keywords)

    if total == 0:
        raise RuntimeError(
            "No keywords found in public.monitor_targets (pinterest/keyword)"
        )

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            start_index = int(f.read().strip())
    except Exception:
        start_index = 0

    selected = []
    for i in range(KEYWORDS_PER_RUN):
        selected.append(keywords[(start_index + i) % total])

    next_index = (start_index + KEYWORDS_PER_RUN) % total

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(str(next_index))

    return selected, start_index, next_index


# =========================
# SEARCH COLLECTION
# =========================

def resolve_search_domain(context):
    global _SEARCH_DOMAIN

    if _SEARCH_DOMAIN:
        return _SEARCH_DOMAIN

    domain = "www.pinterest.com"

    try:
        page = context.new_page()
        try:
            page.goto("https://www.pinterest.com/", wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(1500)
            domain = urlparse(page.url).netloc or domain
        finally:
            page.close()
    except Exception as e:
        PIPELINE_LOGGER.warning(
            f"Could not resolve the logged-in session's Pinterest domain "
            f"(defaulting to {domain}): {e}"
        )

    _SEARCH_DOMAIN = domain
    PIPELINE_LOGGER.info(f"Resolved Pinterest search domain: {_SEARCH_DOMAIN}")
    return _SEARCH_DOMAIN


def _read_pin_links(page, deadline=None):
    """Unique /pin/<id> links currently in the DOM, in page order."""

    found = []

    links = page.locator("a[href*='/pin/']")
    count = locator_count_bounded(page, "a[href*='/pin/']")

    for i in range(count):

        if deadline_exceeded(deadline):
            break

        try:
            href = links.nth(i).get_attribute("href", timeout=500)
        except Exception:
            continue

        if href and "/pin/" in href:

            if href.startswith("/"):
                href = "https://www.pinterest.com" + href

            href = href.split("?")[0].rstrip("/")

            if re.search(r"/pin/\d+", href):
                found.append(href + "/")

    return found


def collect_pin_links(context, keyword, deadline=None):
    search_url = f"https://{resolve_search_domain(context)}/search/pins/?q={quote_plus(keyword)}"

    if deadline_exceeded(deadline):
        PIPELINE_LOGGER.warning(
            f"Keyword timed out before search started: {keyword}"
        )
        return [], search_url

    _SEARCH_NETWORK_ERROR[0] = False
    network_error_seen = False

    for attempt in range(1, SEARCH_RETRY_COUNT + 1):
        page = None

        try:
            if deadline_exceeded(deadline):
                PIPELINE_LOGGER.warning(
                    f"Keyword timed out before attempt {attempt}: {keyword}"
                )
                return [], search_url

            print(
                f"\nSearching keyword: {keyword} | attempt {attempt}/{SEARCH_RETRY_COUNT}",
                flush=True,
            )

            page = context.new_page()

            page.set_default_timeout(5000)
            page.set_default_navigation_timeout(12000)

            page.goto(
                search_url,
                wait_until="commit",
                timeout=remaining_ms(deadline, 12000),
            )

            # Widened from 2500ms: Pinterest's pin grid hydrates via
            # client-side JS fetches and can genuinely take longer than
            # that to render, especially right after a fresh/just-
            # recovered login (no "warmed up" session history yet) or in
            # headless mode. A too-short wait here was producing
            # "Collected 0 pin URLs" on a page that loaded fine (no
            # redirect) but just hadn't finished rendering pins yet.
            page.wait_for_timeout(min(4500, remaining_ms(deadline, 4500)))
            hide_login_overlay(page)

            if "/search/pins/" not in page.url:
                if "password/reset" in page.url or "/recovery" in page.url:
                    safe_kw = re.sub(r"[^A-Za-z0-9]+", "_", keyword)[:50]
                    screenshot_path = save_failure_screenshot(page, safe_kw, "account_locked")
                    raise PinterestAccountLockedError(
                        f"Pinterest force-redirected the search page to "
                        f"{page.url!r} while searching '{keyword}' -- this "
                        f"is Pinterest's own account-recovery flow, not a "
                        f"stale/signed-out session. Screenshot: {screenshot_path}"
                    )
                # Seen with sensitive/military-flavored keywords: Pinterest
                # doesn't send these to /password/reset/ (full account
                # lock) but instead silently bounces the search request to
                # an unrelated fallback pin (same pin id across retries).
                # No diagnostic evidence was ever captured for this case --
                # save it so the pattern is confirmable instead of guessed
                # at from the URL alone next time it happens.
                safe_kw = re.sub(r"[^A-Za-z0-9]+", "_", keyword)[:50]
                screenshot_path = save_failure_screenshot(page, safe_kw, "redirected")
                print(
                    f"Pinterest redirected away from search: {page.url} "
                    f"(screenshot: {screenshot_path})",
                    flush=True,
                )
                time.sleep(1)
                continue

            body_text = ""

            try:
                body_text = clean_text(
                    page.locator("body").inner_text(timeout=2500)
                )
            except Exception:
                pass

            pin_count_now = locator_count_bounded(page, "a[href*='/pin/']")

            if pin_count_now == 0 and detect_signed_out(page):
                safe_kw = re.sub(r"[^A-Za-z0-9]+", "_", keyword)[:50]
                screenshot_path = save_failure_screenshot(page, safe_kw, "signed_out")
                raise PinterestSignedOutError(
                    f"Pinterest session is signed out (persistent profile at "
                    f"{PROFILE_PATH!r} lost its login) -- search page for "
                    f"'{keyword}' rendered zero results with a 'You are "
                    f"signed out' overlay. Screenshot: {screenshot_path}"
                )

            if (
                pin_count_now == 0
                and detect_recaptcha_challenge(page)
                and not is_genuine_empty_result(body_text)
            ):
                safe_kw = re.sub(r"[^A-Za-z0-9]+", "_", keyword)[:50]
                screenshot_path = save_failure_screenshot(page, safe_kw, "recaptcha_challenge")
                raise PinterestChallengeError(
                    f"Pinterest served an invisible reCAPTCHA on the search "
                    f"page for '{keyword}' instead of the pin grid -- the "
                    f"page stayed on /search/pins/ with zero results. This "
                    f"session is challenge-gated and every remaining "
                    f"keyword will fail the same way. Screenshot: "
                    f"{screenshot_path}"
                )

            # Broadened from "pin_count_now == 0 AND body_text < 50 chars"
            # (only catches a truly blank/stuck page) to just
            # "pin_count_now == 0" -- a page that's still on /search/pins/
            # with plenty of normal-looking body text (nav, footer, an
            # empty-state message) but zero pin links yet is exactly as
            # unusable, and was previously falling straight through to a
            # 0-result extraction with no retry at all.
            if pin_count_now == 0:
                print(
                    f"No pins visible yet on {'a mostly blank' if len(body_text) < 50 else 'a loaded'} "
                    "page. Reloading once...",
                    flush=True,
                )

                page.reload(
                    wait_until="commit",
                    timeout=remaining_ms(deadline, 12000),
                )

                page.wait_for_timeout(
                    min(4500, remaining_ms(deadline, 4500))
                )

                hide_login_overlay(page)

            if deadline_exceeded(deadline):
                PIPELINE_LOGGER.warning(
                    f"Keyword timed out during search load: {keyword}"
                )
                return [], search_url

            # Pinterest virtualises the grid (off-screen pins are removed
            # from the DOM), so links are accumulated after every scroll
            # instead of read once at the end.
            all_links = list(_read_pin_links(page, deadline))

            for i in range(SCROLL_COUNT):

                if deadline_exceeded(deadline):
                    PIPELINE_LOGGER.warning(
                        f"Keyword timed out while scrolling: {keyword}"
                    )
                    return [], search_url

                if "/search/pins/" not in page.url:
                    print(
                        f"Redirected while scrolling: {page.url}",
                        flush=True,
                    )
                    break

                page.mouse.wheel(0, 3500)

                # Widened from 1200ms for the same reason as the initial
                # post-navigation wait above -- each scroll's newly
                # revealed pins load in async, and 1.2s wasn't reliably
                # enough time for them to render before extraction ran.
                page.wait_for_timeout(
                    min(2000, remaining_ms(deadline, 2000))
                )

                hide_login_overlay(page)

                all_links.extend(_read_pin_links(page, deadline))

            if deadline_exceeded(deadline):
                PIPELINE_LOGGER.warning(
                    f"Keyword timed out before link extraction: {keyword}"
                )
                return [], search_url

            # Final read (covers the last scroll's pins), then dedupe keeping
            # page order. The caller decides which candidates are worth
            # opening (not stored, not known-old).
            all_links.extend(_read_pin_links(page, deadline))

            pin_urls = list(dict.fromkeys(all_links))[
                :MAX_CANDIDATES_PER_KEYWORD
            ]

            print(
                f"Collected {len(pin_urls)} pin URLs",
                flush=True,
            )

            if pin_urls:
                return pin_urls, search_url

            # No diagnostic evidence was ever captured for a 0-pin result
            # that wasn't an outright redirect/block -- save_failure_
            # screenshot() only ever ran for blocked_or_challenge on a
            # PIN page, never here on the search page. Without this,
            # "0 pins collected" was undiagnosable after the fact (was it
            # a genuinely empty result, an onboarding overlay Escape/click
            # didn't dismiss, a changed a[href*='/pin/'] markup, etc).
            try:
                safe_kw = re.sub(r"[^A-Za-z0-9]+", "_", keyword)[:50]
                screenshot_path = save_failure_screenshot(page, safe_kw, "zero_pins")
                html_path = f"logs/screenshots/{safe_kw}_zero_pins_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
                os.makedirs("logs/screenshots", exist_ok=True)
                with open(html_path, "w", encoding="utf-8") as f:
                    f.write(page.content())
                print(
                    f"No pins found. Saved diagnostics: {screenshot_path}, {html_path}",
                    flush=True,
                )
            except Exception as e:
                print(f"No pins found (diagnostics failed: {e}). Retrying keyword...", flush=True)

            time.sleep(1)

        except (PinterestSignedOutError, PinterestAccountLockedError, PinterestChallengeError):
            raise

        except Exception as e:
            print(
                f"Search attempt failed for {keyword}: {e}",
                flush=True,
            )
            if any(marker in str(e) for marker in NETWORK_ERROR_MARKERS):
                network_error_seen = True
            time.sleep(1)

        finally:
            safe_close_page(page)

    print(
        f"Collected 0 pin URLs after retries for keyword: {keyword}",
        flush=True,
    )

    _SEARCH_NETWORK_ERROR[0] = network_error_seen

    return [], search_url


# =========================
# PIN SCRAPER (browser phase only - no comment fetch, no DB)
# =========================

def scrape_pin_browser(context, keyword, search_url, pin_url, deadline=None):
    row = {
        "platform": "pinterest",
        "keyword": keyword,
        "search_url": search_url,
        "pin_url": pin_url,
        "pin_id": extract_pin_id(pin_url),
        "title": "",
        "description": "",
        "hashtags": [],
        "media_url": "",
        "comment_text": "",
        "comment_count": 0,

        "creator_name": "",
        "creator_username": "",

        "posted_at": None,
        "external_link": "",
        "scraped_at": datetime.now(),

        # Carried through to the network/DB phase, stripped before insert.
        "cookies": None,
        "aggregated_pin_id": None,
    }

    if deadline_exceeded(deadline):
        row["error"] = "keyword_timeout"
        return row

    page = None

    try:
        print(f"Opening pin: {pin_url}", flush=True)

        page = context.new_page()
        page.set_default_timeout(5000)
        page.set_default_navigation_timeout(12000)

        page.goto(
            pin_url,
            wait_until="commit",
            timeout=remaining_ms(deadline, 12000),
        )

        page.wait_for_timeout(min(2500, remaining_ms(deadline, 2500)))
        hide_login_overlay(page)
        pin = None
        html = ""

        try:
            html = page.content()

            try:
                pin = extract_pin_payload(html)
            except Exception as e:
                print(f"Relay extraction failed: {e}")
        except Exception:
            pass

        metadata = extract_html_metadata(html)

        row["creator_name"] = metadata.get("creator_name") or ""
        row["creator_username"] = metadata.get("creator_username") or ""

        if pin:

            closeup_attribution = (
                pin.get("closeupUnifiedAttribution")
                or {}
            )

            creator_name = closeup_attribution.get("fullName")
            creator_username = closeup_attribution.get("username")

            for creator_source in [
                pin.get("nativeCreator"),
                pin.get("originPinner"),
                pin.get("pinner"),
                pin.get("thirdPartyPinOwner"),
            ]:

                if not isinstance(creator_source, dict):
                    continue

                if not creator_name:
                    creator_name = (
                        creator_source.get("fullName")
                        or creator_source.get("firstName")
                    )

                if not creator_username:
                    creator_username = creator_source.get("username")

            if creator_name:
                row["creator_name"] = creator_name

            if creator_username:
                row["creator_username"] = creator_username

        row["comment_count"] = metadata.get("comment_count") or 0

        published_date_raw = (
            pin.get("createdAt")
            if pin else None
        )

        if not published_date_raw:
            published_date_raw = metadata.get("published_date")

        row["posted_at"] = parse_pinterest_date(published_date_raw)

        if deadline_exceeded(deadline):
            row["error"] = "keyword_timeout"
            return row

        body_text = ""
        try:
            body_text = clean_text(
                page.locator("body").inner_text(timeout=2500)
            )
        except Exception:
            pass

        if not body_text or len(body_text) < 20:
            print("Pin page blank. Reloading once...", flush=True)
            page.reload(
                wait_until="commit",
                timeout=remaining_ms(deadline, 12000),
            )
            page.wait_for_timeout(min(2500, remaining_ms(deadline, 2500)))
            hide_login_overlay(page)

            try:
                body_text = clean_text(page.locator("body").inner_text(timeout=2500))
            except Exception:
                body_text = ""

        if deadline_exceeded(deadline):
            row["error"] = "keyword_timeout"
            return row

        login_overlay_seen = detect_login_overlay(page)
        block_seen = detect_block_or_challenge(page)

        if block_seen:
            screenshot_path = save_failure_screenshot(page, row["pin_id"], "blocked_or_challenge")
            row["error"] = "blocked_or_challenge"
            row["screenshot_path"] = screenshot_path or ""
            return row

        title = ""
        try:
            title = clean_text(page.locator("h1").first.inner_text(timeout=2000))
        except Exception:
            pass

        if pin:

            rich_metadata = pin.get("richMetadata") or {}
            article_metadata = rich_metadata.get("article") or {}

            relay_title = (
                metadata.get("title")
                or rich_metadata.get("title")
                or article_metadata.get("name")
                or pin.get("closeupUnifiedTitle")
                or pin.get("gridTitle")
                or pin.get("title")
                or ""
            ).strip()

            if relay_title:
                title = relay_title

            if (
                title
                and title.lower().strip() == "log in to see more"
            ):
                title = ""

        description = ""
        possible_desc_selectors = [
            "[data-test-id='truncated-description']",
            "[data-test-id='pin-description']",
            "div[data-test-id='pin-closeup-description']",
        ]

        for selector in possible_desc_selectors:
            if deadline_exceeded(deadline):
                row["error"] = "keyword_timeout"
                return row

            try:
                txt = clean_text(page.locator(selector).first.inner_text(timeout=1000))
                if txt and len(txt) > len(description):
                    description = txt
            except Exception:
                pass

        if not description:
            try:
                meta_desc = page.locator("meta[name='description']").get_attribute("content", timeout=1000)
                description = clean_text(meta_desc)
            except Exception:
                pass

        if pin:

            rich_metadata = pin.get("richMetadata") or {}
            article_metadata = rich_metadata.get("article") or {}

            relay_description = (
                rich_metadata.get("description")
                or article_metadata.get("description")
                or pin.get("closeupUnifiedDescription")
                or pin.get("gridDescription")
                or pin.get("description")
                or metadata.get("description")
                or ""
            ).strip()

            if relay_description:
                description = relay_description

        media_url = ""
        try:
            imgs = page.locator("img")
            img_count = min(imgs.count(), 80)

            for i in range(img_count):
                if deadline_exceeded(deadline):
                    break

                try:
                    src = imgs.nth(i).get_attribute("src", timeout=300)
                    if src and "pinimg.com" in src:
                        media_url = src
                        break
                except Exception:
                    continue
        except Exception:
            pass

        if pin:

            media_type, relay_media = extract_media(pin)

            if relay_media:
                media_url = relay_media

        external_link = ""
        try:
            anchors = page.locator("a[href]")
            anchor_count = min(anchors.count(), 120)

            for i in range(anchor_count):
                if deadline_exceeded(deadline):
                    break

                try:
                    href = anchors.nth(i).get_attribute("href", timeout=300)

                    if (
                        href
                        and href.startswith("http")
                        and "pinterest.com" not in href
                        and "pinimg.com" not in href
                    ):
                        external_link = href
                        break
                except Exception:
                    continue
        except Exception:
            pass

        # Capture cookies + aggregated_pin_id now (while the page is open)
        # so the comment fetch itself can run later, off the browser thread.
        if pin:

            aggregated_pin_id = None

            try:
                node_id = pin["aggregatedPinData"]["id"]
                aggregated_pin_id = decode_aggregated_pin_id(node_id)
            except Exception:
                pass

            if aggregated_pin_id:

                row["aggregated_pin_id"] = aggregated_pin_id

                row["cookies"] = {
                    c["name"]: c["value"]
                    for c in page.context.cookies()
                }

        row.update(
            {
                "title": title,
                "description": description,
                "media_url": media_url,
                "external_link": external_link,
            }
        )

        if title or description or media_url:
            row["error"] = (
                "success_with_login_overlay"
                if login_overlay_seen
                else ""
            )
        else:
            if login_overlay_seen:
                row["error"] = "login_overlay_no_data"
                row["screenshot_path"] = (
                    save_failure_screenshot(
                        page,
                        row["pin_id"],
                        "login_overlay_no_data"
                    ) or ""
                )
            else:
                row["error"] = "empty_extraction"

    except PlaywrightTimeoutError:
        row["error"] = "keyword_timeout" if deadline_exceeded(deadline) else "timeout"

    except Exception as e:
        row["error"] = str(e)[:300]

    finally:
        safe_close_page(page)

    return row


# =========================
# POST-PROCESSING (network + DB - multithreaded)
# =========================

def process_row(row, stats):
    """
    Runs off the browser thread: fetches comments over HTTP, finalizes
    hashtags, and inserts into the DB. Safe to run concurrently across
    many pins since it does no Playwright work.
    """

    try:
        comments_text = ""

        if row.get("aggregated_pin_id"):

            comments = fetch_comments(
                row.get("cookies") or {},
                row["pin_id"],
                row["aggregated_pin_id"],
            )

            comments_text = " | ".join(
                c.get("text", "")
                for c in comments
                if c.get("text")
            )

            row["comment_count"] = max(
                len(comments),
                row.get("comment_count") or 0,
            )

        row["comment_text"] = comments_text

        combined_text = clean_text(
            " ".join([row.get("title", ""), row.get("description", ""), comments_text])
        )

        row["hashtags"] = extract_hashtags(combined_text)

        row.pop("cookies", None)
        row.pop("aggregated_pin_id", None)
        row.pop("error", None)
        row.pop("screenshot_path", None)

        conn = get_db_connection()

        try:
            inserted = insert_good_row(conn, row)
        finally:
            conn.close()

        with COUNTER_LOCK:
            if inserted:
                stats["inserted"] += 1
            else:
                stats["insert_conflicts"] += 1

        if inserted:
            write_jsonl(row)
            print(f"Inserted: {row['pin_url']}", flush=True)
        else:
            print(f"Duplicate skipped by DB: {row['pin_url']}", flush=True)

    except Exception as e:
        PIPELINE_LOGGER.exception(e)

        with COUNTER_LOCK:
            stats["failed"] += 1

        raise


# =========================
# MAIN RUN
# =========================

def build_launch_kwargs(profile_path=None):

    launch_kwargs = {
        "user_data_dir": str(profile_path or PROFILE_PATH),
        "headless": HEADLESS,
        "viewport": {"width": 1366, "height": 768},
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "ignore_https_errors": True,
        "args": [
            "--disable-session-crashed-bubble",
            "--disable-infobars",
            "--disable-restore-session-state",
            "--no-first-run",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ],
    }

    if PROXY_JSON:
        try:
            launch_kwargs["proxy"] = json.loads(PROXY_JSON)
        except Exception:
            PIPELINE_LOGGER.warning(
                "Invalid PINTEREST_PROXY value; ignoring proxy setting."
            )

    return launch_kwargs


def scrape_all_keywords(context, selected_keywords, existing_pin_ids, seen_in_run, stats):
    """
    Sequential, browser-driven discovery + scrape for every keyword in
    this batch. Returns (scraped_rows, aborted) where aborted is True if
    a block/challenge page stopped the run early.
    """

    scraped_rows = []

    for keyword in selected_keywords:

        if _HANG_ABORTED.is_set():
            PIPELINE_LOGGER.warning(
                "Stopping the run: the browser hung and was killed by the "
                "watchdog. Keeping the pins collected so far."
            )
            return scraped_rows, True

        heartbeat()
        PIPELINE_LOGGER.log_keyword(keyword)
        stats["keywords_processed"] += 1

        keyword_deadline = time.monotonic() + KEYWORD_TIMEOUT_SECONDS

        try:
            pin_urls, search_url = collect_pin_links(
                context,
                keyword,
                deadline=keyword_deadline,
            )
        except PinterestSignedOutError as e:
            PIPELINE_LOGGER.error(
                f"{e} -- aborting the rest of this run instead of burning "
                f"through the remaining keywords at 0 pins each. "
                f"Re-authenticate with: python main.py --pinterest-login"
            )
            stats["signed_out"] += 1
            return scraped_rows, True

        except PinterestAccountLockedError as e:
            PIPELINE_LOGGER.error(
                f"{e} -- aborting the rest of this run. Re-running "
                f"--pinterest-login will NOT fix this: the account is on "
                f"a Pinterest security hold and must be cleared through "
                f"Pinterest's own recovery flow (check the account's email "
                f"for a Pinterest security/verification message, or sign "
                f"in at pinterest.com directly and complete whatever "
                f"challenge it presents) before any session can search "
                f"again. Do not keep re-running this scraper against a "
                f"locked account -- repeated automated attempts are "
                f"likely what triggered the hold in the first place."
            )
            stats["account_locked"] += 1
            return scraped_rows, True

        except PinterestChallengeError as e:
            PIPELINE_LOGGER.error(
                f"{e} -- aborting the rest of this run instead of burning "
                f"through the remaining keywords at 0 pins each. This is "
                f"session-level, not query-specific: back off (stop "
                f"running this avatar for a while) rather than retrying "
                f"immediately, since repeated automated attempts are "
                f"likely what triggers/extends these challenges."
            )
            stats["blocked"] += 1
            return scraped_rows, True

        if not pin_urls and _SEARCH_NETWORK_ERROR[0]:
            stats["net_streak"] += 1
            PIPELINE_LOGGER.warning(
                f"Search for '{keyword}' failed on the network/proxy "
                f"({stats['net_streak']} in a row)."
            )
            if stats["net_streak"] >= NETWORK_FAIL_ABORT_STREAK:
                stats["network_aborted"] = True
                stats["resume_offset"] = stats["keywords_processed"] - stats["net_streak"]
                PIPELINE_LOGGER.error(
                    f"{stats['net_streak']} keyword searches in a row failed with a "
                    f"network/proxy error -- stopping the run. Check the WARP proxy "
                    f"({PROXY_JSON or 'no proxy configured'}); its DNS/tunnel is "
                    f"probably down. The unprocessed keywords will be retried next run."
                )
                return scraped_rows, True
        else:
            stats["net_streak"] = 0

        with COUNTER_LOCK:
            stats["discovered"] += len(pin_urls)

        if deadline_exceeded(keyword_deadline):
            PIPELINE_LOGGER.warning(f"Skipping keyword after timeout: {keyword}")
            PIPELINE_LOGGER.increment_items_processed()
            continue

        opened_for_keyword = 0

        for index, pin_url in enumerate(pin_urls, start=1):

            if deadline_exceeded(keyword_deadline):
                PIPELINE_LOGGER.warning(
                    f"Stopping pin loop after keyword timeout: {keyword}"
                )
                break

            pin_id = extract_pin_id(pin_url)

            if pin_id and (pin_id in existing_pin_ids or pin_id in seen_in_run):
                stats["seen"] += 1
                print("Skipping extraction: duplicate pin.", flush=True)
                stats["duplicates"] += 1
                continue

            # Already opened in an earlier run and found older than the age
            # window: do not spend a page load on it again.
            if is_known_old_pin(pin_id):
                stats["seen"] += 1
                stats["old_skipped"] += 1
                stats["old_cached"] += 1
                continue

            if opened_for_keyword >= MAX_PINS_PER_KEYWORD:
                break

            opened_for_keyword += 1
            stats["seen"] += 1
            print(
                f"\n[{index}/{len(pin_urls)}] Keyword: {keyword} "
                f"(opening new pin {opened_for_keyword}/{MAX_PINS_PER_KEYWORD})",
                flush=True,
            )

            if pin_id:
                seen_in_run.add(pin_id)

            row = scrape_pin_browser(
                context,
                keyword,
                search_url,
                pin_url,
                deadline=keyword_deadline,
            )

            print(
                f"Comments hint: {row.get('comment_count')} "
                f"Date: {row.get('posted_at')} "
                f"Error: {row.get('error')}",
                flush=True,
            )

            if row.get("error") == "keyword_timeout":
                PIPELINE_LOGGER.warning(
                    f"Keyword timed out while scraping pin. Skipping rest of keyword: {keyword}"
                )
                break

            if row.get("error") == "blocked_or_challenge":
                PIPELINE_LOGGER.warning(
                    f"Blocked/challenge detected on pin {pin_url}. "
                    f"Screenshot: {row.get('screenshot_path')}"
                )
                stats["blocked"] += 1
                return scraped_rows, True

            # A single unusable pin page is not a run-level failure.
            if row.get("error") == "login_overlay_no_data":
                PIPELINE_LOGGER.warning(
                    f"Login overlay with no usable data. Skipping pin only: {pin_url}"
                )
                stats["login_pages"] += 1
                continue

            if row.get("error") == "success_with_login_overlay":
                PIPELINE_LOGGER.info(
                    f"Login overlay appeared but usable data was extracted: {pin_url}"
                )

            if not (row.get("title") or row.get("description") or row.get("media_url")):
                stats["failed"] += 1
                print("Failed row not queued for insert.", flush=True)
                time.sleep(random.uniform(PIN_SLEEP_MIN, PIN_SLEEP_MAX))
                continue

            is_recent, date_reason = is_pin_recent_enough(row)

            if not is_recent:
                stats["old_skipped"] += 1
                remember_old_pin(row)
                print(f"Skipping old pin: {date_reason}", flush=True)
                time.sleep(random.uniform(PIN_SLEEP_MIN, PIN_SLEEP_MAX))
                continue

            print(f"Date check passed: {date_reason}", flush=True)

            scraped_rows.append(row)
            stats["fetched"] += 1

            time.sleep(random.uniform(PIN_SLEEP_MIN, PIN_SLEEP_MAX))

        save_old_pin_cache()
        PIPELINE_LOGGER.increment_items_processed()

    return scraped_rows, False


_xvfb_process = None


def _ensure_headed_display():
    """
    If HEADLESS is False and no real X display is already available,
    start a private Xvfb virtual display and point this process at it
    (os.environ["DISPLAY"]) before Playwright launches Chromium.

    2026-08-07: PINTEREST_HEADLESS=true was getting sessions treated as
    unauthenticated by Pinterest almost immediately after a real,
    successful manual login -- consistent with headless Chromium's
    fingerprint being distrusted independent of having valid cookies.
    Switching to headed Chromium fixes that, but a headed browser needs
    a real X display to render into. main.py's own subprocess launch
    already wraps this script in `xvfb-run` when no DISPLAY is set, but
    a bare `python pinterest_daily_scraper_v2.py` invocation (run
    directly, or from session.py) has no such wrapper -- this makes the
    script self-sufficient regardless of how it's launched, instead of
    crashing with Playwright's "Missing X server or $DISPLAY" error.

    No-op if HEADLESS is True, or a real DISPLAY/WAYLAND_DISPLAY is
    already set (already running under xvfb-run, a real desktop, or a
    VNC/X-forwarded session).
    """

    global _xvfb_process

    if HEADLESS:
        return

    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return

    xvfb_bin = shutil.which("Xvfb")
    if not xvfb_bin:
        PIPELINE_LOGGER.warning(
            "PINTEREST_HEADLESS=false but no DISPLAY is set and Xvfb isn't "
            "installed (`apt install xvfb`) -- launch_persistent_context "
            "is about to fail with 'Missing X server or $DISPLAY'. Install "
            "xvfb, or run this script via `xvfb-run -a python "
            "pinterest_daily_scraper_v2.py`, or set PINTEREST_HEADLESS=true "
            "in .env."
        )
        return

    # Pick a display number nothing else currently holds a lock file for.
    display_num = None
    for candidate in range(99, 199):
        if not os.path.exists(f"/tmp/.X{candidate}-lock"):
            display_num = candidate
            break

    if display_num is None:
        PIPELINE_LOGGER.warning(
            "Could not find a free X display number for Xvfb (99-198 all "
            "locked) -- leaving DISPLAY unset."
        )
        return

    display = f":{display_num}"

    try:
        _xvfb_process = subprocess.Popen(
            [xvfb_bin, display, "-screen", "0", "1366x768x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        PIPELINE_LOGGER.warning(f"Failed to start Xvfb: {e}")
        return

    # Give it a moment to actually bind the display before Chromium tries
    # to connect to it.
    for _ in range(20):
        if os.path.exists(f"/tmp/.X{display_num}-lock"):
            break
        time.sleep(0.25)

    os.environ["DISPLAY"] = display
    PIPELINE_LOGGER.info(
        f"Started a private Xvfb virtual display on {display} for headed Chromium."
    )


def _stop_headed_display():
    global _xvfb_process

    if _xvfb_process is None:
        return

    try:
        _xvfb_process.terminate()
        _xvfb_process.wait(timeout=5)
    except Exception:
        try:
            _xvfb_process.kill()
        except Exception:
            pass

    _xvfb_process = None


def _load_backup_accounts():
    acct_file = BASE_DIR / "config" / "accounts.json"
    if not acct_file.exists():
        return []
    try:
        rows = json.loads(acct_file.read_text(encoding="utf-8"))
        return [
            r for r in rows
            if isinstance(r, dict) and r.get("enabled", True) and r.get("email") and r.get("password")
        ]
    except Exception:
        return []


def _ensure_pinterest_profile_logged_in(context, email: str, password: str) -> bool:
    """Attempt programmatic email+password login on pinterest.com/login/ when a profile is signed out."""
    page = context.pages[0] if context.pages else context.new_page()
    try:
        page.goto("https://www.pinterest.com/login/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        if "_pinterest_sess" in {c.get("name") for c in context.cookies("https://www.pinterest.com")} and "/login" not in page.url:
            return True
        email_inp = page.locator('input#email, input[name="id"], input[type="email"]').first
        pw_inp = page.locator('input#password, input[name="password"], input[type="password"]').first
        email_inp.wait_for(state="visible", timeout=12000)
        email_inp.fill(email)
        pw_inp.fill(password)
        page.locator('button[type="submit"], button:has-text("Log in")').first.click()
        page.wait_for_timeout(6000)
        cookies = {c.get("name") for c in context.cookies("https://www.pinterest.com")}
        return "_pinterest_sess" in cookies and "/login" not in page.url and "password/reset" not in page.url
    except Exception as exc:
        PIPELINE_LOGGER.warning(f"Backup Pinterest login failed for {email}: {exc}")
        return False


def run_browser_phase(selected_keywords, existing_pin_ids, seen_in_run, stats, profile_path=None, login_creds=None):

    target_profile = str(profile_path or PROFILE_PATH)
    os.makedirs(target_profile, exist_ok=True)

    _ensure_headed_display()

    with sync_playwright() as p:

        context = p.chromium.launch_persistent_context(**build_launch_kwargs(target_profile))

        start_watchdog()

        try:
            if login_creds and "_pinterest_sess" not in {c.get("name") for c in context.cookies("https://www.pinterest.com")}:
                _ensure_pinterest_profile_logged_in(context, login_creds[0], login_creds[1])
            return scrape_all_keywords(
                context,
                selected_keywords,
                existing_pin_ids,
                seen_in_run,
                stats,
            )
        finally:
            stop_watchdog()
            save_old_pin_cache()
            try:
                context.close()
            except Exception as e:
                PIPELINE_LOGGER.warning(f"Context close issue: {e}")


def main():

    global PIPELINE_LOGGER

    PIPELINE_LOGGER = PipelineRunLogger(
        pipeline_name="pinterest_keyword_scraper",
        item_type="PIN",
    )

    PIPELINE_LOGGER.start()

    PIPELINE_LOGGER.log_section("Pipeline Configuration")

    PIPELINE_LOGGER.info("Pinterest keyword scraper started")
    PIPELINE_LOGGER.info(f"MAX_PIN_AGE_DAYS = {MAX_PIN_AGE_DAYS}")
    PIPELINE_LOGGER.info(f"MAX_PINS_PER_KEYWORD = {MAX_PINS_PER_KEYWORD}")
    PIPELINE_LOGGER.info(f"SCROLL_COUNT = {SCROLL_COUNT}")
    PIPELINE_LOGGER.info(f"KEYWORDS_PER_RUN = {KEYWORDS_PER_RUN}")
    PIPELINE_LOGGER.info(f"HEADLESS = {HEADLESS}")
    PIPELINE_LOGGER.info(f"SEARCH_RETRY_COUNT = {SEARCH_RETRY_COUNT}")
    PIPELINE_LOGGER.info(f"KEYWORD_TIMEOUT_SECONDS = {KEYWORD_TIMEOUT_SECONDS}")
    PIPELINE_LOGGER.info(f"PROFILE_PATH = {PROFILE_PATH}")
    PIPELINE_LOGGER.info(f"MAX_WORKERS (post-processing) = {MAX_WORKERS}")

    try:
        selected_keywords, start_index, next_index = get_keyword_batch()
    except Exception as e:
        friendly = PIPELINE_LOGGER.exception(e)
        PIPELINE_LOGGER.finish_failed(friendly)
        raise

    PIPELINE_LOGGER.set_items_loaded(len(selected_keywords))
    PIPELINE_LOGGER.info(f"Keyword batch start index: {start_index}")
    PIPELINE_LOGGER.info(f"Next keyword start index: {next_index}")
    PIPELINE_LOGGER.info(f"Selected keywords: {selected_keywords}")

    stats = {
        "keywords_processed": 0,
        "discovered": 0,
        "seen": 0,
        "duplicates": 0,
        "fetched": 0,
        "inserted": 0,
        "insert_conflicts": 0,
        "failed": 0,
        "old_skipped": 0,
        "old_cached": 0,
        "net_streak": 0,
        "network_aborted": False,
        "resume_offset": 0,
        "login_pages": 0,
        "blocked": 0,
        "signed_out": 0,
        "account_locked": 0,
    }

    try:
        startup_conn = get_db_connection()
        existing_pin_ids = load_existing_pin_ids(startup_conn)
        startup_conn.close()
        load_old_pin_cache()
        print(f"Known-old pin cache: {len(_KNOWN_OLD_PINS)} pins.", flush=True)
        print("Connected to Pinterest DB.", flush=True)

    except Exception as e:
        friendly = PIPELINE_LOGGER.exception(e)
        print(f"Pinterest DB connection failed: {e}", flush=True)
        PIPELINE_LOGGER.finish_failed(friendly)
        return

    seen_in_run = set()

    search_start = time.perf_counter()
    aborted = False
    scraped_rows = []

    try:
        scraped_rows, aborted = run_browser_phase(
            selected_keywords,
            existing_pin_ids,
            seen_in_run,
            stats,
        )

        # Failover to backup profile/account pool only if primary profile signed out/locked/challenged.
        if aborted and (stats["signed_out"] or stats["account_locked"] or stats["blocked"]) and not _HANG_ABORTED.is_set():
            resume_from = max(0, stats["keywords_processed"] - 1)
            remaining_keywords = selected_keywords[resume_from:]
            for acct in _load_backup_accounts():
                if not remaining_keywords:
                    break
                backup_prof = BASE_DIR / acct.get("profile", "profiles/pinterest_002")
                if os.path.abspath(str(backup_prof)) == os.path.abspath(PROFILE_PATH):
                    continue
                PIPELINE_LOGGER.warning(
                    f"Primary Pinterest profile unavailable — failing over to backup profile {backup_prof} "
                    f"({acct['email']}) for {len(remaining_keywords)} keyword(s)."
                )
                prev_kw_processed = stats["keywords_processed"]
                stats["signed_out"] = stats["account_locked"] = stats["blocked"] = 0
                extra_rows, backup_aborted = run_browser_phase(
                    remaining_keywords,
                    existing_pin_ids,
                    seen_in_run,
                    stats,
                    profile_path=backup_prof,
                    login_creds=(acct["email"], acct["password"]),
                )
                scraped_rows.extend(extra_rows)
                aborted = backup_aborted
                if not backup_aborted:
                    break
                delta = stats["keywords_processed"] - prev_kw_processed
                if delta > 0:
                    remaining_keywords = remaining_keywords[max(0, delta - 1):]

    except Exception as e:
        friendly = PIPELINE_LOGGER.exception(e)
        PIPELINE_LOGGER.finish_failed(friendly)
        raise

    finally:
        # Only ever tears down a display THIS run started (no-op if
        # _ensure_headed_display() never launched one -- HEADLESS=true,
        # or a real/xvfb-run DISPLAY was already present).
        _stop_headed_display()

    search_duration = time.perf_counter() - search_start

    if aborted and _HANG_ABORTED.is_set():
        PIPELINE_LOGGER.warning(
            "Browser phase aborted early: a browser call hung, so the watchdog killed "
            "Chromium and the run kept the pins collected so far."
        )
    elif aborted:
        PIPELINE_LOGGER.warning(
            "Browser phase aborted early after a block/challenge page was detected."
        )

    print()
    print("=" * 60)
    print(f"Pins queued for processing: {len(scraped_rows)}")
    print("=" * 60)
    print()

    processing_start = time.perf_counter()

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:

        futures = {
            executor.submit(process_row, row, stats): row
            for row in scraped_rows
        }

        for future in as_completed(futures):

            row = futures[future]

            try:
                future.result()
                print(f"Finished: {row['pin_url']}", flush=True)

            except Exception:
                print(f"Failed: {row['pin_url']}", flush=True)

    processing_duration = time.perf_counter() - processing_start

    avg_fetch = (
        processing_duration / stats["fetched"]
        if stats["fetched"] > 0
        else 0
    )

    PIPELINE_LOGGER.set_urls_discovered(stats["discovered"])
    PIPELINE_LOGGER.set_urls_fetched(stats["fetched"])
    # The dashboard's "Collected" column reads rows_collected; it was never set (always 0).
    PIPELINE_LOGGER.set_rows_collected(stats["fetched"])
    PIPELINE_LOGGER.set_login_pages(stats["login_pages"])
    PIPELINE_LOGGER.set_too_old(stats["old_skipped"])
    PIPELINE_LOGGER.set_insert_conflicts(stats["insert_conflicts"])
    PIPELINE_LOGGER.increment_rows_inserted(stats["inserted"])
    PIPELINE_LOGGER.increment_duplicates(stats["duplicates"])
    PIPELINE_LOGGER.set_search_duration(search_duration)
    PIPELINE_LOGGER.set_processing_duration(processing_duration)
    PIPELINE_LOGGER.set_average_fetch_time(avg_fetch)

    print("\nPIPELINE SUMMARY")
    print("=" * 60)
    print(f"Keywords processed        : {stats['keywords_processed']}")
    print(f"Pins discovered           : {stats['discovered']}")
    print(f"Pins seen                 : {stats['seen']}")
    print(f"Duplicates skipped        : {stats['duplicates']}")
    print(f"Pins fetched (browser)    : {stats['fetched']}")
    print(f"Inserted                  : {stats['inserted']}")
    print(f"Insert conflicts          : {stats['insert_conflicts']}")
    print(f"Failed / not inserted     : {stats['failed']}")
    print(f"Old pins skipped          : {stats['old_skipped']}")
    print(f"Login/blocked pin pages   : {stats['login_pages']}")
    print(f"Block/challenge hits      : {stats['blocked']}")
    print(f"Signed-out aborts         : {stats['signed_out']}")
    print(f"Account-locked aborts     : {stats['account_locked']}")

    for line, value in [
        ("Keywords processed", stats["keywords_processed"]),
        ("Pins discovered", stats["discovered"]),
        ("Pins seen", stats["seen"]),
        ("Duplicates skipped", stats["duplicates"]),
        ("Pins fetched", stats["fetched"]),
        ("Inserted", stats["inserted"]),
        ("Insert conflicts", stats["insert_conflicts"]),
        ("Failed", stats["failed"]),
        ("Old pins skipped", stats["old_skipped"]),
        ("  of which known-old (not re-opened)", stats["old_cached"]),
        ("Login/blocked pin pages", stats["login_pages"]),
        ("Block/challenge hits", stats["blocked"]),
        ("Signed-out aborts", stats["signed_out"]),
        ("Account-locked aborts", stats["account_locked"]),
    ]:
        PIPELINE_LOGGER.info(f"{line}: {value}")

    if stats["network_aborted"]:
        resume_index = (start_index + stats["resume_offset"]) % max(len(KEYWORDS), 1)
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                f.write(str(resume_index))
            PIPELINE_LOGGER.info(
                f"Keyword rotation put back to index {resume_index} so the "
                f"keywords that hit the network error are retried."
            )
        except Exception as e:
            PIPELINE_LOGGER.warning(f"Could not restore keyword index: {e}")

        message = (
            "Pinterest searches failed with network/proxy errors "
            "(net::ERR_SOCKS_CONNECTION_FAILED etc.) -- the SOCKS proxy "
            "127.0.0.1:1080 (WARP) is not reaching Pinterest. No keywords were "
            "lost; they will be retried next run."
        )
        if stats["inserted"] or stats["fetched"]:
            PIPELINE_LOGGER.finish_partial_success(message)
        else:
            PIPELINE_LOGGER.finish_failed(message)
    elif stats["account_locked"] > 0:
        PIPELINE_LOGGER.finish_partial_success(
            "Pinterest put this account on a security/password-reset hold -- "
            "zero pins were collected and re-running --pinterest-login will "
            "NOT fix this. Clear the hold through Pinterest's own recovery "
            "flow (account email or pinterest.com directly), and stop "
            "scheduling further automated runs against this account until "
            "it's cleared."
        )
    elif stats["signed_out"] > 0:
        PIPELINE_LOGGER.finish_partial_success(
            "Pinterest session is signed out -- the persistent browser profile "
            "lost its login and produced zero pins. Re-authenticate with: "
            "python main.py --pinterest-login"
        )
    elif stats["blocked"] > 0:
        PIPELINE_LOGGER.finish_partial_success(
            f"Run stopped early after {stats['blocked']} block/challenge detection(s)."
        )
    else:
        PIPELINE_LOGGER.finish_success(
            f"Processed {stats['keywords_processed']} of {len(selected_keywords)} keywords successfully."
        )

    sys.stdout.flush()
    sys.stderr.flush()


if __name__ == "__main__":
    main()
