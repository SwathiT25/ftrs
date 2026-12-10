import re
import os
import base64
import requests
import json
import sys
import time
import random
from datetime import datetime, timezone
from urllib.parse import quote_plus
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

from avatar_manager import (
    get_available_avatar,
    release_avatar,
    mark_success,
    mark_failure,
    mark_blocked_or_challenge,
    log_avatar_event,
)

BASE_DIR = Path(__file__).resolve().parent

OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

DEDUP_FILE = OUTPUT_DIR / "seen_pin_ids.json"
SEEN_PIN_IDS = set()

# =========================
# SETTINGS
# =========================
def load_keywords():
    config_path = BASE_DIR / "config" / "keywords.json"

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        keywords = data.get("keywords", [])

        return [
            k.strip().lower()
            for k in keywords
            if isinstance(k, str) and k.strip()
        ]

    except Exception as e:
        print(f"Failed to load keywords.json: {e}", flush=True)
        return []
    

KEYWORDS = load_keywords()

MAX_PINS_PER_KEYWORD = int(os.getenv("PINTEREST_MAX_PINS_PER_KEYWORD", "3"))
MAX_PIN_AGE_DAYS = int(os.getenv("PINTEREST_MAX_PIN_AGE_DAYS", "2"))
SCROLL_COUNT = int(os.getenv("PINTEREST_SCROLL_COUNT", "2"))

HEADLESS = os.getenv("PINTEREST_HEADLESS", "true").lower() == "true"

KEYWORDS_PER_RUN = int(os.getenv("PINTEREST_KEYWORDS_PER_RUN", "8"))
PIN_SLEEP_MIN = float(os.getenv("PIN_SLEEP_MIN", "0.5"))
PIN_SLEEP_MAX = float(os.getenv("PIN_SLEEP_MAX", "1.5"))

SEARCH_RETRY_COUNT = int(os.getenv("SEARCH_RETRY_COUNT", "2"))
KEYWORD_TIMEOUT_SECONDS = int(os.getenv("PINTEREST_KEYWORD_TIMEOUT_SECONDS", "120"))

STATE_FILE = BASE_DIR / "pinterest_keyword_state.txt"


# =========================
# HELPERS
# =========================

def get_daily_jsonl_file():
    
    today = datetime.now().strftime("%Y-%m-%d")

    return OUTPUT_DIR / f"pinterest_{today}.jsonl"


def load_seen_pin_ids():

    if not DEDUP_FILE.exists():
        return set()

    try:
        with open(DEDUP_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def save_seen_pin_ids(seen_ids):

    with open(DEDUP_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_ids)), f)

def already_exists_json(pin_id):
    
    return pin_id in SEEN_PIN_IDS




def write_jsonl_row(row):

    jsonl_file = get_daily_jsonl_file()

    output_row = dict(row)

    if isinstance(output_row.get("published_date"), datetime):
        output_row["published_date"] = (
            output_row["published_date"].isoformat()
        )

    if isinstance(output_row.get("scraped_at"), datetime):
        output_row["scraped_at"] = (
            output_row["scraped_at"].isoformat()
        )

    with open(
        jsonl_file,
        "a",
        encoding="utf-8"
    ) as f:

        f.write(
            json.dumps(
                output_row,
                ensure_ascii=False
            )
            + "\n"
        )

    SEEN_PIN_IDS.add(output_row["pin_id"])

    save_seen_pin_ids(SEEN_PIN_IDS)

    return True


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
        return None


def extract_html_metadata(html):

    return {
        "published_date": first_match(
            r'"createdAt":"([^"]+)"',
            html,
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

    published_date = row.get("published_date")

    if not published_date:
        return True, "missing_date_allowed"

    parsed = published_date if isinstance(published_date, datetime) else parse_pinterest_date(published_date)

    if not parsed:
        return True, "unparseable_date_allowed"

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


def hide_login_overlay(page):
    try:
        page.locator("body").click(timeout=1000)
    except Exception:
        pass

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


def save_failure_screenshot(page, avatar_id, failure_type):
    try:
        os.makedirs("logs/screenshots", exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_avatar_id = avatar_id or "unknown_avatar"
        path = f"logs/screenshots/{safe_avatar_id}_{failure_type}_{timestamp}.png"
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

        response = requests.get(
            url,
            params=params,
            headers=headers,
            cookies=cookies,
            timeout=20,
        )
        # print("\nCOMMENT STATUS:")
        # print(response.status_code)

        # print("\nCOMMENT BODY:")
        # print(response.text[:5000])

        response.raise_for_status()

        data = response.json()

        # print(
        #     json.dumps(
        #         data,
        #         indent=2
        #     )[:5000]
        # )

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

        print(
            f"Comment extraction failed: {e}"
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

    for i, payload in enumerate(relay_matches):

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


        except Exception as e:

            print(
                f"MATCH {i} FAILED:",
                e
            )


    return best_pin






def get_keyword_batch():

    keywords = [k.strip().lower() for k in KEYWORDS]
    total = len(keywords)

    if total == 0:
        raise RuntimeError(
            "No keywords found in config/keywords.json"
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

def collect_pin_links(context, keyword, avatar_id=None, deadline=None):
    search_url = f"https://www.pinterest.com/search/pins/?q={quote_plus(keyword)}"

    if deadline_exceeded(deadline):
        log_avatar_event(
            "keyword_timeout",
            avatar_id,
            platform="pinterest",
            reason=f"Keyword timed out before search started: {keyword}",
        )
        return [], search_url

    for attempt in range(1, SEARCH_RETRY_COUNT + 1):
        page = None

        try:
            if deadline_exceeded(deadline):
                log_avatar_event(
                    "keyword_timeout",
                    avatar_id,
                    platform="pinterest",
                    reason=f"Keyword timed out before attempt {attempt}: {keyword}",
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

            page.wait_for_timeout(min(2500, remaining_ms(deadline, 2500)))
            hide_login_overlay(page)

            if "/search/pins/" not in page.url:
                print(
                    f"Pinterest redirected away from search: {page.url}",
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

            pin_count_now = page.locator("a[href*='/pin/']").count()

            if pin_count_now == 0 and len(body_text) < 50:
                print(
                    "Blank/stuck Pinterest page detected. Reloading once...",
                    flush=True,
                )

                page.reload(
                    wait_until="commit",
                    timeout=remaining_ms(deadline, 12000),
                )

                page.wait_for_timeout(
                    min(2500, remaining_ms(deadline, 2500))
                )

                hide_login_overlay(page)

            if deadline_exceeded(deadline):
                log_avatar_event(
                    "keyword_timeout",
                    avatar_id,
                    platform="pinterest",
                    reason=f"Keyword timed out during search load: {keyword}",
                )
                return [], search_url

            for i in range(SCROLL_COUNT):

                if deadline_exceeded(deadline):
                    log_avatar_event(
                        "keyword_timeout",
                        avatar_id,
                        platform="pinterest",
                        reason=f"Keyword timed out while scrolling: {keyword}",
                    )
                    return [], search_url

                print(
                    f"Scrolling search page {i + 1}/{SCROLL_COUNT}",
                    flush=True,
                )

                if "/search/pins/" not in page.url:
                    print(
                        f"Redirected while scrolling: {page.url}",
                        flush=True,
                    )
                    break

                #print("BEFORE page.mouse.wheel()", flush=True)
                page.mouse.wheel(0, 3500)
                #print("AFTER page.mouse.wheel()", flush=True)

                print("BEFORE wait_for_timeout()", flush=True)
                page.wait_for_timeout(
                    min(1200, remaining_ms(deadline, 1200))
                )
                print("AFTER wait_for_timeout()", flush=True)

                #print("BEFORE hide_login_overlay()", flush=True)
                hide_login_overlay(page)
                #print("AFTER hide_login_overlay()", flush=True)

            if deadline_exceeded(deadline):
                log_avatar_event(
                    "keyword_timeout",
                    avatar_id,
                    platform="pinterest",
                    reason=f"Keyword timed out before link extraction: {keyword}",
                )
                return [], search_url

            pin_urls = []

            #print("BEFORE links locator", flush=True)
            #print("\nCURRENT URL:")
            #print(page.url)

            #print("\nPAGE TITLE:")
            #print(page.title())
            links = page.locator("a[href*='/pin/']")
            #print("AFTER links locator", flush=True)

            #print("BEFORE links.count()", flush=True)
            # page.screenshot(
            #     path="search_debug.png",
            #     full_page=True
            # )
            count = links.count()
            #print(f"AFTER links.count() -> {count}", flush=True)

            for i in range(count):

                if deadline_exceeded(deadline):
                    break

                try:
                    href = links.nth(i).get_attribute(
                        "href",
                        timeout=500,
                    )

                    if href and "/pin/" in href:

                        if href.startswith("/"):
                            href = "https://www.pinterest.com" + href

                        href = href.split("?")[0].rstrip("/")

                        if re.search(r"/pin/\d+", href):
                            pin_urls.append(href + "/")

                except Exception:
                    continue

            pin_urls = list(dict.fromkeys(pin_urls))[
                :MAX_PINS_PER_KEYWORD
            ]

            print(
                f"Collected {len(pin_urls)} pin URLs",
                flush=True,
            )

            if pin_urls:
                return pin_urls, search_url

            print(
                "No pins found. Retrying keyword...",
                flush=True,
            )

            time.sleep(1)

        except Exception as e:
            print(
                f"Search attempt failed for {keyword}: {e}",
                flush=True,
            )
            time.sleep(1)

        finally:
            safe_close_page(page)


    print(
        f"Collected 0 pin URLs after retries for keyword: {keyword}",
        flush=True,
    )

    return [], search_url

    
# =========================
# PIN SCRAPER
# =========================

def scrape_pin(context, keyword, search_url, pin_url, avatar_id=None, deadline=None):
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

        "published_date": None,
        "external_link": "",
        "scraped_at": datetime.now()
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

                print(
                    f"Relay extraction failed: {e}"
                )
        except Exception:
            pass

        metadata = extract_html_metadata(html)

        row["creator_name"] = metadata.get("creator_name") or ""
        row["creator_username"] = metadata.get("creator_username") or ""
        if pin:

            closeup_attribution = (
                pin.get(
                    "closeupUnifiedAttribution"
                )
                or {}
            )

            creator_name = (
                closeup_attribution.get(
                    "fullName"
                )
            )

            creator_username = (
                closeup_attribution.get(
                    "username"
                )
            )

            for creator_source in [

                pin.get("nativeCreator"),
                pin.get("originPinner"),
                pin.get("pinner"),
                pin.get("thirdPartyPinOwner"),

            ]:

                if not isinstance(
                    creator_source,
                    dict
                ):
                    continue

                if not creator_name:

                    creator_name = (
                        creator_source.get(
                            "fullName"
                        )
                        or creator_source.get(
                            "firstName"
                        )
                    )

                if not creator_username:

                    creator_username = (
                        creator_source.get(
                            "username"
                        )
                    )

            if creator_name:
                row["creator_name"] = creator_name

            if creator_username:
                row["creator_username"] = (
                    creator_username
                )

        row["comment_count"] = metadata.get("comment_count") or 0

        published_date_raw = (
            pin.get("createdAt")
            if pin else None
        )

        if not published_date_raw:
            published_date_raw = (
                metadata.get("published_date")
            )

        row["published_date"] = parse_pinterest_date(
            published_date_raw
        )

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
            screenshot_path = save_failure_screenshot(page, avatar_id, "blocked_or_challenge")
            row["error"] = "blocked_or_challenge"
            row["screenshot_path"] = screenshot_path or ""
            return row

        title = ""
        try:
            title = clean_text(page.locator("h1").first.inner_text(timeout=2000))
        except Exception:
            pass

        if pin:
            
            rich_metadata = (
                pin.get("richMetadata")
                or {}
            )

            article_metadata = (
                rich_metadata.get("article")
                or {}
            )

            relay_title = (
                metadata.get("title")
                or rich_metadata.get("title")
                or article_metadata.get("name")
                or pin.get(
                    "closeupUnifiedTitle"
                )
                or pin.get("gridTitle")
                or pin.get("title")
                or ""
            ).strip()

            if relay_title:

                title = relay_title

            if (
                title
                and title.lower().strip()
                == "log in to see more"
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
            
            rich_metadata = (
                pin.get("richMetadata")
                or {}
            )

            article_metadata = (
                rich_metadata.get("article")
                or {}
            )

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
            
            media_type, relay_media = (
                extract_media(pin)
            )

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

        
        comments_text = ""

        if pin:

            aggregated_pin_id = None

            try:

                node_id = (
                    pin[
                        "aggregatedPinData"
                    ]["id"]
                )

                aggregated_pin_id = (
                    decode_aggregated_pin_id(
                        node_id
                    )
                )

            except Exception:
                pass

            if aggregated_pin_id:
    
                cookies = {
                    c["name"]: c["value"]
                    for c in (
                        page.context.cookies()
                    )
                }

                comments = (
                    fetch_comments(
                        cookies,
                        row["pin_id"],
                        aggregated_pin_id,
                    )
                )

                comments_text = " | ".join(
                    [
                        c.get("text", "")
                        for c in comments
                        if c.get("text")
                    ]
                )

                row["comment_count"] = max(
                    len(comments),
                    metadata.get("comment_count") or 0
                )



        combined_text = clean_text(" ".join([title, description, comments_text]))
        hashtags = extract_hashtags(combined_text)


        row.update(
            {
                "title": title,
                "description": description,
                "hashtags": hashtags,
                "comment_text": comments_text,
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
                        avatar_id,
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
# MAIN RUN
# =========================

def run_with_avatar(selected_keywords, stats):
    avatar = get_available_avatar("pinterest")

    if not avatar:
        log_avatar_event("job_failed", platform="pinterest", reason="no_active_avatar")
        return False

    avatar_id = avatar["avatar_id"]
    avatar_had_success = False

    try:
        with sync_playwright() as p:
            launch_kwargs = {
                "user_data_dir": avatar["profile_path"],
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

            if avatar.get("proxy"):
                launch_kwargs["proxy"] = avatar["proxy"]

            #print("BEFORE launch_persistent_context()", flush=True)

            context = p.chromium.launch_persistent_context(**launch_kwargs)
            #print("AFTER launch_persistent_context()", flush=True)

            try:
                for keyword in selected_keywords:
                    stats["keywords_processed"] += 1
                    keyword_deadline = time.monotonic() + KEYWORD_TIMEOUT_SECONDS

                    pin_urls, search_url = collect_pin_links(
                        context,
                        keyword,
                        avatar_id=avatar_id,
                        deadline=keyword_deadline,
                    )

                    if deadline_exceeded(keyword_deadline):
                        log_avatar_event(
                            "keyword_timeout",
                            avatar_id,
                            platform="pinterest",
                            reason=f"Skipping keyword after timeout: {keyword}",
                        )
                        print(f"Keyword timed out. Skipping keyword: {keyword}", flush=True)
                        continue

                    for index, pin_url in enumerate(pin_urls, start=1):
                        if deadline_exceeded(keyword_deadline):
                            log_avatar_event(
                                "keyword_timeout",
                                avatar_id,
                                platform="pinterest",
                                reason=f"Stopping pin loop after keyword timeout: {keyword}",
                            )
                            print(f"Keyword timed out during pin loop. Moving on: {keyword}", flush=True)
                            break

                        stats["seen"] += 1
                        print(f"\n[{index}/{len(pin_urls)}] Keyword: {keyword}", flush=True)

                        pin_id = extract_pin_id(pin_url)

                        if already_exists_json(pin_id):
                            print("Skipping extraction: duplicate pin already seen.", flush=True)
                            stats["duplicates"] += 1
                            avatar_had_success = True
                            continue

                        row = scrape_pin(
                            context,
                            keyword,
                            search_url,
                            pin_url,
                            avatar_id=avatar_id,
                            deadline=keyword_deadline,
                        )

                        print(
                            f"Comments: {row.get('comment_count')} "
                            f"Date: {row.get('published_date')} "
                            f"Error: {row.get('error')}",
                            flush=True,
                        )

                        if row.get("error") == "keyword_timeout":
                            log_avatar_event(
                                "keyword_timeout",
                                avatar_id,
                                platform="pinterest",
                                reason=f"Keyword timed out while scraping pin. Skipping rest of keyword: {keyword}",
                            )
                            print(f"Keyword timeout. Skipping rest of keyword: {keyword}", flush=True)
                            break

                        if row.get("error") == "blocked_or_challenge":
                            mark_blocked_or_challenge(
                                avatar_id,
                                reason="Pinterest block/challenge detected during pin scrape",
                                screenshot_path=row.get("screenshot_path"),
                            )
                            return False

                        # IMPORTANT:
                        # For Pinterest, this is a bad/unusable pin page, NOT an avatar failure.
                        # Do not cooldown/switch avatar here.
                        if row.get("error") == "login_overlay_no_data":
                            log_avatar_event(
                                "pin_skipped_login_overlay_no_data",
                                avatar_id,
                                platform="pinterest",
                                reason=(
                                    "Single Pinterest pin showed login/loading state with no usable data. "
                                    "Skipping pin, not blaming avatar."
                                ),
                                screenshot_path=row.get("screenshot_path"),
                            )
                            stats["failed"] += 1
                            print("Skipping this pin only. Avatar remains usable.", flush=True)
                            continue

                        if row.get("error") == "success_with_login_overlay":
                            log_avatar_event(
                                "success_with_login_overlay",
                                avatar_id,
                                platform="pinterest",
                                reason="Login overlay appeared but usable data was extracted",
                            )

                        if (
                            row.get("title")
                            or row.get("description")
                            or row.get("media_url")
                        ):
                            is_recent, date_reason = is_pin_recent_enough(row)

                            if not is_recent:
                                stats["old_skipped"] += 1
                                print(f"Skipping old pin: {date_reason}", flush=True)
                                avatar_had_success = True
                                continue

                            print(f"Date check passed: {date_reason}", flush=True)

                            write_jsonl_row(row)

                            stats["inserted"] += 1

                            print(
                                "Written to daily JSONL.",
                                flush=True
                            )

                            avatar_had_success = True

                        else:
                            stats["failed"] += 1
                            print("Failed row not inserted into JSONL.", flush=True)

                        time.sleep(random.uniform(PIN_SLEEP_MIN, PIN_SLEEP_MAX))

                if avatar_had_success:
                    print("BEFORE mark_success()", flush=True)
                    mark_success(avatar_id)
                    print("AFTER mark_success()", flush=True)
                else:
                    release_avatar(avatar_id)

                return True

            finally:
                try:
                    print("BEFORE context.close()", flush=True)
                    context.close()
                    print("AFTER context.close()", flush=True)
                except Exception as e:
                    print(f"Context close issue: {e}", flush=True)

    except PlaywrightTimeoutError as e:
        mark_failure(avatar_id, "timeout", reason=str(e)[:300])
        return False

    except Exception as e:
        reason = str(e)[:300]

        db_error_indicators = [
            "server closed the connection unexpectedly",
            "connection already closed",
            "connection not open",
            "terminating connection",
            "ssl connection has been closed",
            "could not connect to server",
            "connection refused",
            "database",
            "psycopg2",
        ]

        if any(x.lower() in reason.lower() for x in db_error_indicators):

            log_avatar_event(
                "db_connection_error",
                avatar_id,
                platform="pinterest",
                reason=reason,
            )

            release_avatar(avatar_id)

        elif "ERR_INTERNET_DISCONNECTED" in reason or "net::" in reason:

            mark_failure(
                avatar_id,
                "network_error",
                reason=reason,
            )

        else:

            mark_failure(
                avatar_id,
                "job_failed",
                reason=reason,
            )

        return False


def main():
    print("Starting Pinterest scheduler-friendly scraper", flush=True)
    print(f"MAX_PIN_AGE_DAYS = {MAX_PIN_AGE_DAYS}", flush=True)
    print(f"MAX_PINS_PER_KEYWORD = {MAX_PINS_PER_KEYWORD}", flush=True)
    print(f"SCROLL_COUNT = {SCROLL_COUNT}", flush=True)
    print(f"KEYWORDS_PER_RUN = {KEYWORDS_PER_RUN}", flush=True)
    print(f"HEADLESS = {HEADLESS}", flush=True)
    print(f"SEARCH_RETRY_COUNT = {SEARCH_RETRY_COUNT}", flush=True)
    print(f"KEYWORD_TIMEOUT_SECONDS = {KEYWORD_TIMEOUT_SECONDS}", flush=True)

    
    global SEEN_PIN_IDS

    SEEN_PIN_IDS = load_seen_pin_ids()

    selected_keywords, start_index, next_index = get_keyword_batch()

    print(f"Keyword batch start index: {start_index}", flush=True)
    print(f"Next keyword start index: {next_index}", flush=True)
    print(f"Selected keywords: {selected_keywords}", flush=True)


    stats = {
        "seen": 0,
        "inserted": 0,
        "duplicates": 0,
        "failed": 0,
        "old_skipped": 0,
        "keywords_processed": 0,
    }


    try:
        success = False

        # Try available avatars only if real avatar-level failure occurs.
        # Single bad pins should NOT trigger avatar switching.
        for _ in range(5):
            try:
                success = run_with_avatar(
                    selected_keywords,
                    stats,
                )

            except Exception as e:

                log_avatar_event(
                    "db_connection_error",
                    platform="pinterest",
                    reason=str(e)[:300],
                )

                break
            if success:
                break

        if not success:
            log_avatar_event(
                "job_failed",
                platform="pinterest",
                reason="All available avatars failed or unavailable",
            )

    finally:
        pass

    print("\nDONE", flush=True)
    print(f"Keywords processed: {stats['keywords_processed']}", flush=True)
    print(f"Seen: {stats['seen']}", flush=True)
    print(f"Inserted: {stats['inserted']}", flush=True)
    print(f"Duplicates skipped: {stats['duplicates']}", flush=True)
    print(f"Failed/not inserted: {stats['failed']}", flush=True)
    print(f"Old pins skipped: {stats['old_skipped']}", flush=True)

    sys.stdout.flush()
    sys.stderr.flush()


if __name__ == "__main__":
    main()