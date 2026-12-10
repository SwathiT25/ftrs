import nest_asyncio
nest_asyncio.apply()

from playwright.async_api import async_playwright
from datetime import datetime, timedelta, timezone
import os

# Only posts newer than this are collected. Was a hard-coded 24h, but the run
# only visits some profiles/hashtags per cycle (and Instagram no longer has a
# 'Recent' tab), so a 24h window missed almost everything. Duplicates are
# skipped by post_url (JSON merge + UNIQUE in instagram_posts), so a wider
# window is safe. Override with INSTAGRAM_MAX_AGE_HOURS.
MAX_AGE_HOURS = float(os.getenv("INSTAGRAM_MAX_AGE_HOURS", "168"))
import random
import asyncio
import json
import re
import sys
import logging
import uuid
import time
import traceback
import urllib.parse

# --- Instagram pipeline-run DB logging (mirrors youtube/linkedin pipeline_runs) ---
_INSTAGRAM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SOCIAL_MEDIA_ROOT = os.path.dirname(_INSTAGRAM_ROOT)
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.insert(0, _SOCIAL_MEDIA_ROOT)

from instagram.utils.InstagramPipelineRunLogger import InstagramPipelineRunLogger
from target_store import load_target_rows

if sys.stdout.encoding != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')


class AuditLogger:
    """Production-quality audit logger for Instagram scraper operations."""

    def __init__(self):
        self.execution_id = str(uuid.uuid4())[:8]
        self.logger = logging.getLogger('InstagramAudit')
        self.logger.setLevel(logging.INFO)
        # Prevent duplicate handlers on re-import
        if not self.logger.handlers:
            log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs")
            os.makedirs(log_dir, exist_ok=True)
            fh = logging.FileHandler(os.path.join(log_dir, 'instagram_audit.log'), encoding='utf-8')
            fh.setLevel(logging.INFO)
            formatter = logging.Formatter(
                '%(asctime)s | %(levelname)s | [%(execution_id)s] [%(stage)s] %(message)s',
                datefmt='%Y-%m-%d %H:%M:%S'
            )
            fh.setFormatter(formatter)
            self.logger.addHandler(fh)

    def _log(self, level, stage, message):
        extra = {'execution_id': self.execution_id, 'stage': stage}
        self.logger.log(level, message, extra=extra)

    # --- Execution ---
    def log_execution_start(self):
        self._log(logging.INFO, 'EXECUTION', 'Execution started')

    def log_execution_end(self, success=True, duration_str=''):
        status = 'Completed Successfully' if success else 'Failed'
        msg = f'{status} | Duration={duration_str}' if duration_str else status
        self._log(logging.INFO if success else logging.ERROR, 'EXECUTION', msg)

    # --- Configuration ---
    def log_config(self, hashtags, max_posts):
        self._log(logging.INFO, 'CONFIG', f'Hashtags={hashtags} | MaxPosts={max_posts} | {MAX_AGE_HOURS:g}-hour cutoff applied')

    # --- Session & Browser ---
    def log_session(self, message):
        self._log(logging.INFO, 'SESSION', message)

    # --- Hashtag Processing ---
    def log_hashtag_start(self, hashtag):
        self._log(logging.INFO, 'HASHTAG', f'Processing #{hashtag}')

    def log_hashtag_processing(self, hashtag, intercepted, recent, old, collected):
        self._log(logging.INFO, 'HASHTAG',
                  f'#{hashtag} summary | API_Intercepted={intercepted} | Recent={recent} | Old={old} | Collected={collected}')

    # --- Post Collection ---
    def log_post_collected(self, username, likes, comments, url):
        self._log(logging.INFO, 'COLLECTED',
                  f'Username={username} | Likes={likes} | Comments={comments} | URL={url}')

    # --- Comment Extraction ---
    def log_comment_summary(self, expected, api, embedded, direct, replies, final):
        self._log(logging.INFO, 'COMMENTS',
                  f'Expected={expected} | API={api} | Embedded={embedded} | DirectAPI={direct} | Replies={replies} | Final={final}')

    # --- Pagination ---
    def log_pagination(self, media_id, page, new_found, total, no_more=False):
        msg = f'MediaID={media_id} | Page={page} | New={new_found} | Total={total}'
        if no_more:
            msg += ' | No more pages available'
        self._log(logging.INFO, 'PAGINATION', msg)

    # --- Replies ---
    def log_replies(self, parent_count, fetched):
        self._log(logging.INFO, 'REPLIES',
                  f'ParentsNeedingReplies={parent_count} | RepliesFetched={fetched} | Reply pagination completed')

    # --- Saving ---
    def log_save(self, new_count, duplicate_count, total_count):
        self._log(logging.INFO, 'SAVE',
                  f'New Posts={new_count} | Duplicates={duplicate_count} | Total Posts={total_count}')

    # --- Errors ---
    def log_error(self, stage, url, exception_msg, traceback_msg):
        msg = f'{exception_msg}'
        if url:
            msg += f' | {url}'
        msg += f' | Traceback: {traceback_msg}'
        self._log(logging.ERROR, stage, msg)

    # --- Performance ---
    def log_performance(self, stage, duration_str):
        self._log(logging.INFO, 'PERFORMANCE', f'{stage} | Duration={duration_str}')


audit = AuditLogger()

pipeline_logger = InstagramPipelineRunLogger(
    pipeline_name="instagram_hashtag_scraper",
    item_type="HASHTAG",
)


def format_duration(seconds):
    """Format seconds into human-readable duration string."""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h:
        return f'{h}h {m}m {s}s'
    elif m:
        return f'{m}m {s}s'
    else:
        return f'{s}s'

try:
    from playwright_stealth import stealth_async
except ImportError:
    stealth_async = None

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "hashtags.json")
with open(
    CONFIG_PATH,
    "r",
    encoding="utf-8"
) as f:

    CONFIG = json.load(f)

def _load_hashtags():
    """Enabled hashtags from PostgreSQL public.monitor_targets (instagram/hashtag)."""
    return [r["value"] for r in load_target_rows("instagram", "hashtag")]


ALL_HASHTAGS = _load_hashtags()

STATE_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "states", "instagram_hashtag_state.json")
try:
    with open(STATE_FILE, "r", encoding="utf-8") as state_f:
        state = json.load(state_f)
        current_index = state.get("last_keyword_index", 0)
except (FileNotFoundError, json.JSONDecodeError):
    current_index = 0

if current_index >= len(ALL_HASHTAGS):
    current_index = 0

SELECTED_HASHTAGS = []
for i in range(50):
    idx = (current_index + i) % len(ALL_HASHTAGS)
    if len(SELECTED_HASHTAGS) < len(ALL_HASHTAGS):
        SELECTED_HASHTAGS.append(ALL_HASHTAGS[idx])

# Save the index for the next execution
next_index = (current_index + len(SELECTED_HASHTAGS)) % len(ALL_HASHTAGS)
with open(STATE_FILE, "w", encoding="utf-8") as state_f:
    json.dump({"last_keyword_index": next_index}, state_f)

print(f"Selected Hashtag: {SELECTED_HASHTAGS}")

pipeline_logger.start()
pipeline_logger.set_items_loaded(len(SELECTED_HASHTAGS))

OUTPUT_FILE1 = os.path.join(os.path.dirname(__file__), "..", "data", "output", CONFIG["OUTPUT_FILE1"])
MAX_POSTS1 = CONFIG["MAX_POSTS1"]

# --- Per-hashtag checkpoint ("collect only what is newer than last time") ----
# For each hashtag we remember the timestamp of the newest post we have SAVED.
# The next run collects only posts newer than that (minus a small overlap; the
# merge below dedupes by post_url, so overlap never creates duplicates), so a
# hashtag that is only visited every few runs still loses nothing.
# A hashtag with no checkpoint yet falls back to MAX_AGE_HOURS of lookback.
# The checkpoint is written ONLY after the posts are written to the output
# JSON: if the run is killed (time cap) before that, the checkpoint stays put
# and the same range is simply collected again next run.
WATERMARK_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "states", "instagram_hashtag_watermarks.json")
WATERMARK_OVERLAP_SECONDS = int(float(os.getenv("INSTAGRAM_WATERMARK_OVERLAP_MINUTES", "60")) * 60)

# The runner hard-kills this script at its stage cap (24 min under main12.py),
# and a killed run saves NOTHING. So stop comment scraping at this budget and go
# on to the SAVE step; posts not reached are still saved, just without comments.
COMMENT_BUDGET_SECONDS = int(float(os.getenv("INSTAGRAM_TIME_BUDGET_MINUTES", "20")) * 60)
# Stop opening NEW hashtags at 70% of the budget so there is time left to save.
LOOP_BUDGET_SECONDS = int(COMMENT_BUDGET_SECONDS * 0.7)


def load_watermarks() -> dict:
    try:
        with open(WATERMARK_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k).lower(): int(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError):
        return {}


def save_watermarks(marks: dict) -> None:
    tmp = WATERMARK_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(marks, f, indent=1, sort_keys=True)
    os.replace(tmp, WATERMARK_FILE)  # atomic: never leaves a half-written file

def shortcode_to_mediaid(shortcode):
    """Convert Instagram shortcode to numeric media ID."""
    alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
    media_id = 0
    for char in shortcode:
        media_id = media_id * 64 + alphabet.index(char)
    return media_id

async def scrape():
    now = datetime.now(timezone.utc)
    script_start_ts = time.time()
    processed_hashtags = 0  # set again inside the loop; defined here so a browser-launch failure can't NameError later
    cutoff_time = now - timedelta(hours=MAX_AGE_HOURS)
    cutoff_ts = int(cutoff_time.timestamp())

    collected_posts = []
    watermarks = load_watermarks()
    print(f"[CHECKPOINT] Loaded checkpoints for {len(watermarks)} hashtag(s)")
    api_posts = []  # raw post data from API interception
    seen_shortcodes = set()

    def extract_posts_from_data(data):
        """Recursively search API response JSON for post nodes."""
        posts_found = []

        if isinstance(data, dict):
            # Look for post node with taken_at_timestamp
            if "taken_at_timestamp" in data or "taken_at" in data:
                posts_found.append(data)
                return posts_found

            # Check known container keys for post edges
            for key in ["edge_hashtag_to_media", "edge_hashtag_to_top_posts",
                        "recent", "top", "sections", "edges", "items",
                        "edge_hashtag_to_content_advisory"]:
                if key in data:
                    posts_found.extend(extract_posts_from_data(data[key]))

            # Check for edges array
            if "edges" in data and isinstance(data["edges"], list):
                for edge in data["edges"]:
                    node = edge.get("node", edge)
                    posts_found.extend(extract_posts_from_data(node))

            # Check for medias in sections
            if "layout_content" in data:
                layout = data["layout_content"]
                if "medias" in layout:
                    for media in layout["medias"]:
                        media_node = media.get("media", media)
                        posts_found.extend(extract_posts_from_data(media_node))

            # Recurse into other dict values
            for k, v in data.items():
                if k not in ["edges", "layout_content", "medias"] and isinstance(v, (dict, list)):
                    posts_found.extend(extract_posts_from_data(v))

        elif isinstance(data, list):
            for item in data:
                posts_found.extend(extract_posts_from_data(item))

        return posts_found

    def post_belongs_to_hashtag(caption, hashtag):
        """Instagram only lists a post on a hashtag's page if that hashtag
        literally appears in the post's own caption (that's how hashtag
        indexing works) — so this is a reliable, schema-independent way
        to confirm a candidate post genuinely belongs to the searched
        hashtag's feed, rather than being unrelated sibling data (explore
        recommendations, suggested users, reels tray, ads, etc.) that
        Instagram bundles into the same response or embedded script block."""
        if not caption:
            return False
        return bool(re.search(r'#' + re.escape(hashtag) + r'(?!\w)', caption, re.IGNORECASE))

    def parse_post_node(node):
        """Extract structured data from a single post node."""
        # Get timestamp
        ts = node.get("taken_at_timestamp") or node.get("taken_at")
        if not ts:
            return None

        ts = int(ts)
        shortcode = node.get("shortcode") or node.get("code", "")

        # Skip duplicates
        if shortcode in seen_shortcodes:
            return None
        seen_shortcodes.add(shortcode)

        # Get caption
        caption = ""
        caption_data = node.get("edge_media_to_caption")
        if caption_data and caption_data.get("edges"):
            caption = caption_data["edges"][0].get("node", {}).get("text", "")
        elif node.get("caption"):
            cap = node["caption"]
            if isinstance(cap, dict):
                caption = cap.get("text", "")
            else:
                caption = str(cap)

        # Get username and verification
        username = "Unknown"
        is_verified = False
        owner = node.get("owner") or node.get("user")
        if owner:
            username = owner.get("username") or owner.get("full_name", "Unknown")
            is_verified = owner.get("is_verified", False)

        # Get likes
        likes = 0
        like_data = node.get("edge_media_preview_like") or node.get("edge_liked_by")
        if like_data:
            likes = like_data.get("count", 0)
        elif node.get("like_count"):
            likes = node["like_count"]

        # Get comments count
        comments = 0
        comment_data = node.get("edge_media_to_comment") or node.get("edge_media_preview_comment")
        if comment_data:
            comments = comment_data.get("count", 0)
        elif node.get("comment_count"):
            comments = node["comment_count"]

        # Get shares count
        shares = 0
        share_data = node.get("edge_media_to_share") or node.get("edge_media_preview_share")
        if share_data:
            shares = share_data.get("count", 0)
        elif node.get("share_count"):
            shares = node["share_count"]
        elif node.get("reshare_count"):
            shares = node["reshare_count"]

        # Get image URL
        image_url = node.get("display_url") or node.get("thumbnail_src") or ""
        if not image_url:
            resources = node.get("thumbnail_resources") or node.get("image_versions2", {}).get("candidates", [])
            if resources and isinstance(resources, list):
                image_url = resources[-1].get("src") or resources[-1].get("url", "")

        # Get location
        location_name = "Unknown"
        location_data = node.get("location")
        if location_data:
            location_name = location_data.get("name") or location_data.get("short_name", "Unknown")

        # Build post URL
        post_url = f"https://www.instagram.com/p/{shortcode}/" if shortcode else ""

        return {
            "timestamp": ts,
            "shortcode": shortcode,
            "username": username,
            "is_verified": is_verified,
            "caption": caption,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "image_url": image_url,
            "post_url": post_url,
            "location": location_name,
        }


    async def handle_response(response):
        """Intercept ONLY the hashtag's own media-feed API responses.
        Recommendations, suggested posts, reels, explore content, ads, and
        any other unrelated GraphQL/API traffic on the page are ignored."""
        url = response.url
        url_lower = url.lower()
        tag_lower = HASHTAG.lower()

        # Direct REST endpoints Instagram uses to serve a hashtag's own media
        # feed — no other feature (explore, reels, ads, recommendations) uses
        # these exact paths.
        is_direct_hashtag_endpoint = (
            "/api/v1/tags/" in url_lower or "/api/v1/feed/tag/" in url_lower
        )

        is_graphql = (not is_direct_hashtag_endpoint) and "graphql" in url_lower

        if not (is_direct_hashtag_endpoint or is_graphql):
            return

        try:
            body = await response.json()
        except Exception:
            return

        if is_graphql:
            # Hashtag GraphQL calls are POSTs — the "tag_name" variable lives
            # in the request's POST body, not the URL. Only reject when we
            # have positive proof the call was for a DIFFERENT hashtag;
            # extract_posts_from_data()/parse_post_node() below already
            # require real post fields (taken_at_timestamp, shortcode, etc.),
            # so this can't pick up non-post GraphQL traffic (config, user
            # info, notifications, etc.) either way.
            try:
                post_data = (response.request.post_data or "").lower()
            except Exception:
                post_data = ""
            if "tag_name" in post_data:
                decoded = urllib.parse.unquote(post_data)
                if f'"tag_name":"{tag_lower}"' not in decoded and f'tag_name={tag_lower}' not in decoded:
                    return

        # Instagram now serves /explore/tags/<tag> as a keyword SEARCH whose
        # request is {"query": "#<tag>"} (PolarisKeywordSearchExplorePageRelayQuery).
        # Those results ARE the hashtag page's grid, but most of them do not
        # repeat the hashtag in their own caption, so the literal-caption check
        # below used to discard nearly all of them (24 results -> 0-7 kept).
        # Trust a response only when its request is exactly that search for
        # THIS hashtag; everything else keeps the strict caption check.
        trusted_search = False
        if is_graphql:
            try:
                _q = urllib.parse.parse_qs(response.request.post_data or "")
                _name = (_q.get("fb_api_req_friendly_name") or [""])[0]
                if _name == "PolarisKeywordSearchExplorePageRelayQuery":
                    _vars = json.loads((_q.get("variables") or ["{}"])[0])
                    trusted_search = str(_vars.get("query", "")).strip().lstrip("#").lower() == tag_lower
            except Exception:
                trusted_search = False

        posts = extract_posts_from_data(body)
        for node in posts:
            parsed = parse_post_node(node)
            if parsed and (trusted_search or post_belongs_to_hashtag(parsed["caption"], HASHTAG)):
                api_posts.append(parsed)

    async with async_playwright() as p:
        print("Launching browser...")
        # Optional proxy (INSTAGRAM_PROXY in instagram/.env, e.g. socks5://127.0.0.1:1080):
        # direct access to instagram.com is blocked from this server.
        _proxy = os.getenv("INSTAGRAM_PROXY")
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox"],
            **({"proxy": {"server": _proxy}} if _proxy else {})
        )
        audit.log_session("Browser launched successfully")

        context = await browser.new_context(
            storage_state=os.path.join(os.path.dirname(__file__), "..", "data", "sessions", "session.json"),
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        audit.log_session("Session loaded successfully from data/sessions/session.json")

        page = await context.new_page()
        if stealth_async:
            await stealth_async(page)
            audit.log_session("Stealth mode enabled")

        async def extract_embedded_hashtag_posts():
            """Pull hashtag media that Instagram embeds directly in the
            page's <script type="application/json"> tags (server-rendered
            hydration data) instead of returning it via a separate network
            response. Without this, pages that render their initial grid
            this way yield zero results from handle_response() alone."""
            try:
                blocks = await page.evaluate('''() => {
                    let results = [];
                    let scripts = document.querySelectorAll('script[type="application/json"]');
                    for (let sc of scripts) {
                        let txt = sc.textContent || '';
                        if (txt.length < 200) continue;
                        if (txt.includes('taken_at_timestamp') ||
                            txt.includes('edge_hashtag_to_media') ||
                            txt.includes('edge_hashtag_to_top_posts') ||
                            (txt.includes('"shortcode"') && txt.includes('"owner"'))) {
                            results.push(txt);
                        }
                    }
                    return results;
                }''')
            except Exception:
                return 0

            found = 0
            for block in blocks:
                try:
                    data = json.loads(block)
                except Exception:
                    continue
                for node in extract_posts_from_data(data):
                    parsed = parse_post_node(node)
                    if parsed and post_belongs_to_hashtag(parsed["caption"], HASHTAG):
                        api_posts.append(parsed)
                        found += 1
            return found

        print("Warming up session on homepage to avoid detection... (this will take longer now)")
        try:
            await page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            # Large initial delay to simulate human looking at the screen
            await page.wait_for_timeout(random.randint(10000, 15000))
            
            # Simulate a human slowly scrolling the feed
            for _ in range(random.randint(3, 5)):
                await page.mouse.wheel(0, random.randint(400, 900))
                await page.wait_for_timeout(random.randint(3000, 7000))
                
            # One final pause before moving on
            await page.wait_for_timeout(random.randint(4000, 8000))
        except Exception as e:
            print(f"  [DEBUG] Warm-up error: {e}")

        # Attach API response interceptor
        page.on("response", handle_response)

        audit.log_config(SELECTED_HASHTAGS, MAX_POSTS1)

        processed_hashtags = 0
        for HASHTAG in SELECTED_HASHTAGS:
            if time.time() - script_start_ts > LOOP_BUDGET_SECONDS:
                print(f"\n[BUDGET] {LOOP_BUDGET_SECONDS/60:g} min used - not opening the remaining "
                      f"{len(SELECTED_HASHTAGS) - processed_hashtags} hashtag(s) this run (they go first next run).")
                break
            processed_hashtags += 1
            hashtag_start_time = time.time()
            audit.log_hashtag_start(HASHTAG)
            print(
                f"\nOpening hashtag: {HASHTAG}"
            )
            
            hashtag_url = (
                f"https://www.instagram.com/explore/tags/{HASHTAG}/"
            )

            # Clear api_posts and seen_shortcodes at the start of each hashtag
            api_posts.clear()
            seen_shortcodes.clear()

            print("Starting scrape...")
            print(f"Opening hashtag: {HASHTAG}")
    
            try:
                await page.goto(hashtag_url, wait_until="domcontentloaded", timeout=60000)
                audit.log_session(f"Hashtag page opened successfully: #{HASHTAG}")
            except Exception as e:
                print(f"  [DEBUG] Page load timeout or error: {e}")
                audit.log_error('NAVIGATION', hashtag_url, str(e), traceback.format_exc())
                pipeline_logger.log_error(e, "Hashtag page navigation failed")
            
            try:
                # Huge delay after loading hashtag page before doing anything
                print("  Waiting on hashtag page like a human...")
                await page.wait_for_timeout(random.randint(10000, 18000))

                # Take a screenshot to see what Instagram is showing
                debug_screens_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "debug_screens")
                os.makedirs(debug_screens_dir, exist_ok=True)
                debug_screen_path = os.path.join(debug_screens_dir, f"debug_screen_{HASHTAG}.png")
                await page.screenshot(path=debug_screen_path)
                print(f"  [DEBUG] Saved screenshot to {debug_screen_path}")

                # The initial grid is often server-rendered straight into the
                # page (no separate network response for it), so also pull it
                # from the page's embedded JSON.
                embedded_found = await extract_embedded_hashtag_posts()
                if embedded_found:
                    print(f"  [EMBEDDED] Extracted {embedded_found} posts from page's embedded JSON")

                print(f"Instagram page loaded — intercepted {len(api_posts)} posts from initial load (Top posts)")

                # Try to click "Recent" tab if available (some hashtag pages have Top/Recent tabs)
                switched_to_recent = False
                try:
                    recent_tab = await page.query_selector("text=Recent")
                    if not recent_tab:
                        recent_tab = await page.query_selector("text=Most recent")
                    if recent_tab:
                        # Hover first, then click, with delays
                        await recent_tab.hover()
                        await page.wait_for_timeout(random.randint(1000, 2500))
                        await recent_tab.click()
                        await page.wait_for_timeout(random.randint(8000, 12000))
                        print("Switched to 'Recent' tab")
                        audit.log_session("Recent tab selected")
                        switched_to_recent = True

                        # Clear posts intercepted from the Top section before
                        # we clicked Recent, then pull the Recent-tab posts.
                        print(f"Clearing {len(api_posts)} old posts from Top section...")
                        api_posts.clear()
                        seen_shortcodes.clear()
                        embedded_found = await extract_embedded_hashtag_posts()
                        if embedded_found:
                            print(f"  [EMBEDDED] Extracted {embedded_found} posts from page's embedded JSON")
                    else:
                        print("No 'Recent' tab found, using default view")
                        audit.log_session("Recent tab NOT selected (not found)")
                except Exception:
                    print("Could not switch to Recent tab, using default view")
                # Scroll to trigger more API calls (loading more posts)
                max_scroll_attempts = 3
                for scroll in range(max_scroll_attempts):
                    prev_count = len(api_posts)

                    # Slower, more deliberate scroll
                    await page.mouse.wheel(0, random.randint(1500, 3500))
                    # Huge delay between scrolls
                    await page.wait_for_timeout(random.randint(8000, 14000))

                    await extract_embedded_hashtag_posts()

                    new_count = len(api_posts)
                    print(f"Scroll {scroll+1}: {new_count - prev_count} new posts intercepted (total: {new_count})")

                    # Stop scrolling if no new posts loaded
                    if new_count == prev_count:
                        print("No new posts from API, stopping scroll.")
                        break
            except Exception as e:
                # Browser/page died unexpectedly (e.g. TargetClosedError) mid-hashtag -
                # stop processing further hashtags, but fall through to whatever posts
                # were already collected for earlier hashtags, so this run's progress
                # (and the comment-scraping phase + SAVE JSON step below) isn't discarded.
                print(f"  [ERROR] Browser/page closed unexpectedly while scraping #{HASHTAG}: {e}")
                audit.log_error('BROWSER', f'hashtag:{HASHTAG}', str(e), traceback.format_exc())
                pipeline_logger.log_error(e, "Browser closed unexpectedly mid-run")
                break
    
            print(f"\n[API] Total posts intercepted: {len(api_posts)}")
            audit.log_session(f"API responses intercepted: {len(api_posts)} posts")
    
            # Filter and process intercepted posts
            recent_count = 0
            old_count = 0
            hashtag_collected = 0
    
            _wm = watermarks.get(HASHTAG.lower())
            if _wm is not None:
                h_cutoff_ts = _wm - WATERMARK_OVERLAP_SECONDS
                print(f"  [CHECKPOINT] #{HASHTAG}: collecting posts newer than "
                      f"{datetime.fromtimestamp(_wm, timezone.utc).isoformat()} (last saved post)")
            else:
                h_cutoff_ts = cutoff_ts
                print(f"  [CHECKPOINT] #{HASHTAG}: first run, looking back {MAX_AGE_HOURS:g}h")

            # Oldest first: if MAX_POSTS1 is hit, the posts left over are the
            # NEWER ones, which are still above the checkpoint next run, so the
            # cap can never leave a gap.
            for idx, post in enumerate(sorted(api_posts, key=lambda p: p["timestamp"]), 1):
                if hashtag_collected >= MAX_POSTS1:
                    print(f"\n[DONE] Reached target of {MAX_POSTS1} recent posts for {HASHTAG}; "
                          f"newer ones continue next run.")
                    break
    
                ts = post["timestamp"]
                caption = post["caption"]
                username = post["username"]
    
                # checkpoint filter (was a fixed 24h window)
                if ts < h_cutoff_ts:
                    old_count += 1
                    continue
    
                recent_count += 1
                age_h = (now - datetime.fromtimestamp(ts, timezone.utc)).total_seconds() / 3600
    
                hashtags = re.findall(r"#(\w+)", caption) if caption else []

                # Log every recent post for debugging
                print(f"\n  [RECENT #{recent_count}] @{username} | {age_h:.1f}h ago | {post['likes']} likes")
                print(f"  Caption: {caption[:80] if caption else '(empty)'}...")

                post_time = datetime.fromtimestamp(ts, timezone.utc)

                # Create post object with all required parameters
                post_data = {
                    "platform": "instagram",
                    "shortcode": post.get("shortcode", ""),
                    "username": username,
                    "is_verified": post["is_verified"],
                    "created_time": post_time.isoformat(),
                    "collected_time": now.isoformat(),
                    "hashtags": HASHTAG,
                    "posthashtags": " ".join([f"#{tag}" for tag in hashtags]),
                    "post_url": post["post_url"],
                    "caption": caption,
                    "image_url": post["image_url"],
                    "location": post["location"],
                    "likes": post["likes"],
                    "comments": post["comments"],
                    "shares": post["shares"]
                }
    
                collected_posts.append(post_data)
                hashtag_collected += 1
                age_hours = (now - post_time).total_seconds() / 3600
                print(f"[{idx}] + @{username} ({age_hours:.1f}h ago, {post['likes']} likes): {caption[:50] if caption else 'No caption'}")
                audit.log_post_collected(username, post["likes"], post["comments"], post["post_url"])
    
            print(f"\n[SUMMARY] {len(api_posts)} total | {recent_count} within {MAX_AGE_HOURS:g}h | {old_count} older | {hashtag_collected} collected")
            audit.log_hashtag_processing(HASHTAG, len(api_posts), recent_count, old_count, hashtag_collected)
            audit.log_performance(f"Hashtag #{HASHTAG}", format_duration(time.time() - hashtag_start_time))
            pipeline_logger.increment_items_processed(1)

        # Remove the post interceptor before starting comment scraping
        page.remove_listener("response", handle_response)
        pipeline_logger.set_rows_collected(len(collected_posts))

        # --- COMMENT SCRAPING PHASE ---
        if collected_posts:
            print(f"\n{'='*60}")
            print(f"[COMMENTS] Starting comment scraping for {len(collected_posts)} posts...")
            print(f"{'='*60}")

            for post_idx, post_data in enumerate(collected_posts, 1):
                if time.time() - script_start_ts > COMMENT_BUDGET_SECONDS:
                    _left = collected_posts[post_idx - 1:]
                    for _pd in _left:
                        _pd.setdefault("comments_data", [])
                    print(f"\n[BUDGET] {COMMENT_BUDGET_SECONDS/60:g}-min budget reached - skipping comments "
                          f"for the remaining {len(_left)} post(s); saving all posts now.")
                    break
                comment_count = post_data.get("comments", 0)
                if comment_count == 0:
                    post_data["comments_data"] = []
                    print(f"\n  [{post_idx}/{len(collected_posts)}] @{post_data['username']} — 0 comments, skipping")
                    continue

                print(f"\n  [{post_idx}/{len(collected_posts)}] @{post_data['username']} — {comment_count} comments — loading post...")
                comment_start_time = time.time()
                _api_intercepted_count = 0
                _embedded_extracted_count = 0
                _direct_api_count = 0
                _replies_extracted_count = 0

                try:
                    # ---- Multi-layer comment extraction ----
                    # Layer 1: API interception - search ALL GraphQL responses for comment nodes
                    # Layer 2: Embedded script tag extraction from page HTML
                    # Layer 3: DOM scraping fallback

                    intercepted_comments = []  # list of raw comment node dicts
                    seen_comment_pks = set()

                    def extract_comments_from_response(data, depth=0):
                        """Recursively find comment nodes in any API response."""
                        if depth > 15:  # prevent infinite recursion
                            return []
                        found = []
                        if isinstance(data, dict):
                            # Check if this dict is a comment node (XDTCommentDict)
                            is_comment = False
                            if data.get("__typename") == "XDTCommentDict":
                                is_comment = True
                            elif ("text" in data and "user" in data and "created_at" in data and "pk" in data
                                  and "comment_like_count" in data):
                                is_comment = True
                            elif ("text" in data and "owner" in data and "id" in data and "created_at" in data):
                                is_comment = True

                            if is_comment:
                                pk = str(data.get("pk", data.get("id", "")))
                                if pk and pk not in seen_comment_pks:
                                    seen_comment_pks.add(pk)
                                    # Normalize
                                    if "user" not in data and "owner" in data:
                                        data["user"] = data["owner"]
                                    if "pk" not in data and "id" in data:
                                        data["pk"] = data["id"]
                                    found.append(data)
                                # DO NOT return here, must parse nested threaded comments!

                            # Look in edges arrays (standard GraphQL pattern)
                            if "edges" in data and isinstance(data["edges"], list):
                                for edge in data["edges"]:
                                    node = edge.get("node", edge)
                                    found.extend(extract_comments_from_response(node, depth + 1))

                            # Recurse into all dict values
                            for k, v in data.items():
                                if k != "edges" and isinstance(v, (dict, list)):
                                    found.extend(extract_comments_from_response(v, depth + 1))

                        elif isinstance(data, list):
                            for item in data:
                                found.extend(extract_comments_from_response(item, depth + 1))
                        return found

                    async def handle_comment_response(response):
                        """Intercept ALL Instagram GraphQL responses and search for comments."""
                        url = response.url
                        if "graphql" not in url and "/api/v1/" not in url:
                            return
                        try:
                            content_type = response.headers.get("content-type", "")
                            if "json" not in content_type and "javascript" not in content_type:
                                return
                            body = await response.json()

                            # Search the ENTIRE response for comment nodes
                            # Don't filter by key name — comments can be nested inside
                            # post data responses like xdt_api__v1__media__shortcode__web_info
                            comments = extract_comments_from_response(body)
                            if comments:
                                intercepted_comments.extend(comments)
                                print(f"    [API] Intercepted {len(comments)} comments from {url.split('?')[0][-60:]} (total: {len(intercepted_comments)})")
                        except Exception:
                            pass

                    # Register comment interceptor
                    page.on("response", handle_comment_response)

                    await page.goto(post_data["post_url"], wait_until="domcontentloaded", timeout=60000)
                    # Wait for initial page load and comments to render
                    await page.wait_for_timeout(random.randint(8000, 12000))

                    print(f"    [INFO] After page load: {len(intercepted_comments)} comments intercepted from API")

                    # Click "View all X comments" link if present (triggers loading comments via API)
                    try:
                        view_all_js = '''() => {
                            let clicked = false;
                            let allEls = document.querySelectorAll('span, a, div[role="button"]');
                            for (let el of allEls) {
                                let t = (el.innerText || '').trim();
                                if (t.match(/^View all \\d+ comments?$/i) || t.match(/^Load more comments$/i)) {
                                    el.click();
                                    clicked = true;
                                    break;
                                }
                            }
                            return clicked;
                        }'''
                        clicked_view_all = await page.evaluate(view_all_js)
                        if clicked_view_all:
                            print(f"    Clicked 'View all comments'")
                            await page.wait_for_timeout(random.randint(8000, 12000))
                    except Exception:
                        pass

                    # Click load-more and expand-replies buttons
                    max_load_rounds = 20
                    no_new_count = 0
                    for round_num in range(max_load_rounds):
                        prev_count = len(intercepted_comments)

                        js_click_more = '''() => {
                            let clicked = 0;
                            let svgs = document.querySelectorAll('svg[aria-label="Load more comments"], svg[aria-label="View more comments"], svg[aria-label="Plus"]');
                            for (let svg of svgs) {
                                let btn = svg.closest('div[role="button"], button') || svg;
                                btn.click();
                                clicked++;
                            }
                            let spans = document.querySelectorAll('span');
                            for (let s of spans) {
                                let text = (s.innerText || '').trim();
                                if (text.match(/^View (all )?(\\d+ )?replies?$/i) || 
                                    text.match(/^View more replies$/i) ||
                                    text.match(/^View \\d+ more repl/i)) {
                                    let clickTarget = s.closest('div[role="button"], button, li') || s;
                                    clickTarget.click();
                                    clicked++;
                                }
                            }
                            let buttons = document.querySelectorAll('button, div[role="button"]');
                            for (let btn of buttons) {
                                let t = (btn.innerText || '').trim().toLowerCase();
                                if (t.includes('load more comments') || t.includes('view more comments') || t === '+') {
                                    btn.click();
                                    clicked++;
                                }
                            }
                            let commentSections = document.querySelectorAll('ul, div[style*="overflow"]');
                            for (let section of commentSections) {
                                if (section.scrollHeight > section.clientHeight + 100) {
                                    section.scrollTop = section.scrollHeight;
                                }
                            }
                            return clicked;
                        }'''
                        
                        await page.evaluate(js_click_more)
                        await page.mouse.wheel(0, random.randint(500, 1000))
                        await page.wait_for_timeout(random.randint(4000, 7000))

                        new_count = len(intercepted_comments)
                        if new_count > prev_count:
                            no_new_count = 0
                        else:
                            no_new_count += 1
                            if no_new_count >= 5:
                                break

                    # Final long wait — give any in-flight API responses time to arrive
                    await page.wait_for_timeout(random.randint(3000, 5000))
                    print(f"    [INFO] After final wait: {len(intercepted_comments)} comments from click/scroll phase")

                    # Remove the comment interceptor
                    page.remove_listener("response", handle_comment_response)

                    print(f"    [INFO] Total from API interception: {len(intercepted_comments)} comments")
                    _api_intercepted_count = len(intercepted_comments)

                    # ---- Layer 2: Extract from embedded page scripts ----
                    # Instagram embeds initial comment data in <script> tags as JSON
                    print(f"    [INFO] Trying embedded script extraction...")
                    try:
                        embedded_data = await page.evaluate('''() => {
                            let results = [];
                            // Method 1: Look through ALL script tags for comment data
                            let scripts = document.querySelectorAll('script[type="application/json"]');
                            for (let sc of scripts) {
                                let txt = sc.textContent || '';
                                if (txt.length < 100) continue;
                                try {
                                    let parsed = JSON.parse(txt);
                                    let jsonStr = JSON.stringify(parsed);
                                    // Check if this script contains comment-related data
                                    if (jsonStr.includes('comment_like_count') || 
                                        jsonStr.includes('XDTCommentDict') ||
                                        jsonStr.includes('edge_media_to_parent_comment') ||
                                        jsonStr.includes('edge_media_to_comment')) {
                                        results.push(jsonStr);
                                    }
                                } catch(e) {}
                            }
                            
                            // Method 2: Check __additionalData or window.__initialData
                            try {
                                let dataScripts = document.querySelectorAll('script');
                                for (let sc of dataScripts) {
                                    let txt = sc.textContent || '';
                                    if (txt.includes('require(') && txt.includes('comment')) {
                                        // Extract JSON objects from require() calls
                                        let matches = txt.match(/\\{[^{}]*"comment_like_count"[^{}]*\\}/g);
                                        if (matches) {
                                            for (let m of matches) {
                                                results.push(m);
                                            }
                                        }
                                    }
                                }
                            } catch(e) {}
                            
                            return results;
                        }''')
                        
                        if embedded_data:
                            print(f"    [INFO] Found {len(embedded_data)} script blocks with comment data")
                            for json_str in embedded_data:
                                try:
                                    data = json.loads(json_str)
                                    comments = extract_comments_from_response(data)
                                    if comments:
                                        intercepted_comments.extend(comments)
                                        print(f"    [EMBEDDED] Extracted {len(comments)} comments from script tag")
                                        _embedded_extracted_count += len(comments)
                                except Exception:
                                    pass
                    except Exception as e:
                        print(f"    [WARN] Embedded extraction error: {e}")

                    # ---- Approach 2: Direct API pagination fallback ----
                    # If we still have fewer comments than expected, fetch remaining via API
                    if len(intercepted_comments) < comment_count and comment_count > 0:
                        shortfall = comment_count - len(intercepted_comments)
                        print(f"    [API-DIRECT] Have {len(intercepted_comments)}/{comment_count} comments (missing ~{shortfall}). Trying direct API pagination...")

                        try:
                            media_id = shortcode_to_mediaid(post_data["shortcode"])
                            print(f"    [API-DIRECT] Media ID: {media_id}")

                            # Extract CSRF token from browser cookies
                            csrf_token = await page.evaluate('''() => {
                                let match = document.cookie.match(/csrftoken=([^;]+)/);
                                return match ? match[1] : '';
                            }''')

                            next_min_id = ""
                            max_api_pages = 15
                            for api_page in range(max_api_pages):
                                # Build API URL for comment pagination
                                api_url = f"https://www.instagram.com/api/v1/media/{media_id}/comments/?can_support_threading=true&permalink_enabled=false"
                                if next_min_id:
                                    api_url += f"&min_id={next_min_id}"

                                # Fetch from browser context (session cookies included automatically)
                                api_result = await page.evaluate('''async ([url, csrf]) => {
                                    try {
                                        let headers = {
                                            'X-Requested-With': 'XMLHttpRequest',
                                            'X-IG-App-ID': '936619743392459',
                                            'Accept': '*/*'
                                        };
                                        if (csrf) headers['X-CSRFToken'] = csrf;
                                        let resp = await fetch(url, { headers: headers, credentials: 'include' });
                                        if (!resp.ok) return JSON.stringify({"error": resp.status});
                                        return await resp.text();
                                    } catch(e) {
                                        return JSON.stringify({"error": e.message});
                                    }
                                }''', [api_url, csrf_token])

                                if not api_result:
                                    print(f"    [API-DIRECT] Page {api_page + 1}: Empty response, stopping")
                                    break

                                try:
                                    data = json.loads(api_result)
                                except json.JSONDecodeError:
                                    print(f"    [API-DIRECT] Page {api_page + 1}: Invalid JSON, stopping")
                                    break

                                if "error" in data:
                                    print(f"    [API-DIRECT] Page {api_page + 1}: API error {data['error']}, stopping")
                                    break

                                prev_total = len(intercepted_comments)
                                comments_found = extract_comments_from_response(data)
                                if comments_found:
                                    intercepted_comments.extend(comments_found)
                                new_unique = len(intercepted_comments) - prev_total

                                if new_unique > 0:
                                    print(f"    [API-DIRECT] Page {api_page + 1}: +{new_unique} new comments (total: {len(intercepted_comments)})")
                                    audit.log_pagination(media_id, api_page + 1, new_unique, len(intercepted_comments))
                                    _direct_api_count += new_unique
                                else:
                                    print(f"    [API-DIRECT] Page {api_page + 1}: No new unique comments")

                                # Check for next page cursor
                                next_min_id = data.get("next_min_id", "")
                                if not next_min_id and not data.get("has_more_comments", False):
                                     print(f"    [API-DIRECT] No more pages available")
                                     audit.log_pagination(media_id, api_page + 1, 0, len(intercepted_comments), no_more=True)
                                     break

                                # Stop if we have enough comments
                                if len(intercepted_comments) >= comment_count:
                                    print(f"    [API-DIRECT] Reached expected comment count")
                                    break

                                # Human-like delay between API calls
                                await page.wait_for_timeout(random.randint(2000, 4000))

                            # ---- Fetch remaining child comments (replies) ----
                            # Some parent comments only include a preview of replies;
                            # fetch the full reply threads for any that have more
                            parents_needing_children = [
                                c for c in intercepted_comments
                                if (c.get("child_comment_count") or 0) > len(c.get("preview_child_comments") or [])
                            ]
                            if parents_needing_children:
                                print(f"    [API-DIRECT] Fetching replies for {len(parents_needing_children)} parent comments...")
                                for parent in parents_needing_children:
                                    parent_pk = str(parent.get("pk", ""))
                                    if not parent_pk:
                                        continue
                                    child_cursor = ""
                                    for child_page in range(10):
                                        child_url = f"https://www.instagram.com/api/v1/media/{media_id}/comments/{parent_pk}/child_comments/"
                                        if child_cursor:
                                            child_url += f"?min_id={child_cursor}"

                                        child_result = await page.evaluate('''async ([url, csrf]) => {
                                            try {
                                                let resp = await fetch(url, {
                                                    headers: {
                                                        'X-Requested-With': 'XMLHttpRequest',
                                                        'X-IG-App-ID': '936619743392459',
                                                        'X-CSRFToken': csrf || ''
                                                    },
                                                    credentials: 'include'
                                                });
                                                if (!resp.ok) return null;
                                                return await resp.text();
                                            } catch(e) { return null; }
                                        }''', [child_url, csrf_token])

                                        if not child_result:
                                            break
                                        try:
                                            child_data = json.loads(child_result)
                                        except json.JSONDecodeError:
                                            break

                                        prev_child = len(intercepted_comments)
                                        child_comments = extract_comments_from_response(child_data)
                                        if child_comments:
                                            intercepted_comments.extend(child_comments)
                                        new_children = len(intercepted_comments) - prev_child
                                        if new_children > 0:
                                            print(f"      [REPLIES] +{new_children} replies for comment {parent_pk}")
                                            _replies_extracted_count += new_children

                                        child_cursor = child_data.get("next_min_child_cursor", "")
                                        if not child_cursor and not child_data.get("has_more_tail_child_comments", False):
                                            break
                                        await page.wait_for_timeout(random.randint(1500, 3000))

                            print(f"    [API-DIRECT] Final total: {len(intercepted_comments)} comments")
                            audit.log_replies(len(parents_needing_children), _replies_extracted_count)

                        except Exception as e:
                            print(f"    [API-DIRECT] Error during API pagination: {e}")
                            traceback.print_exc()
                    else:
                        if len(intercepted_comments) >= comment_count:
                            print(f"    [INFO] Already have {len(intercepted_comments)}/{comment_count} comments, skipping API fallback")

                    # Process intercepted comments into structured data
                    author = post_data["username"]
                    processed_comments = []
                    parent_comments = {}

                    for c in intercepted_comments:
                        user_data = c.get("user", {})
                        username = user_data.get("username", "unknown")
                        text = c.get("text", "")
                        created_at = c.get("created_at", 0)
                        like_count = c.get("comment_like_count", 0)
                        pk = str(c.get("pk", ""))
                        parent_id = str(c.get("parent_comment_id", "")) if c.get("parent_comment_id") else ""
                        is_verified = user_data.get("is_verified", False)

                        if not text:
                            continue

                        comment_obj = {
                            "username": username,
                            "is_verified": is_verified,
                            "text": text,
                            "created_at": datetime.fromtimestamp(created_at, timezone.utc).isoformat() if created_at else "",
                            "likes": like_count,
                            "comment_id": pk,
                            "parent_comment_id": parent_id,
                            "replies": []
                        }

                        if parent_id:
                            if parent_id not in parent_comments:
                                parent_comments[parent_id] = []
                            parent_comments[parent_id].append(comment_obj)
                        else:
                            processed_comments.append(comment_obj)

                    # Attach replies to their parent comments
                    for comment in processed_comments:
                        cid = comment["comment_id"]
                        if cid in parent_comments:
                            comment["replies"] = parent_comments[cid]
                            del parent_comments[cid]

                    # Any remaining orphan replies, add as top-level
                    for parent_id, replies in parent_comments.items():
                        for reply in replies:
                            processed_comments.append(reply)

                    # Remove the post author's own caption comment if present at top
                    final_comments = []
                    caption_text = post_data.get("caption", "")
                    for c in processed_comments:
                        if c["username"] == author and not c.get("parent_comment_id"):
                            if caption_text and len(c["text"]) > 10 and c["text"][:50] in caption_text[:100]:
                                continue
                        final_comments.append(c)

                    post_data["comments_data"] = final_comments
                    reply_count = sum(len(c.get('replies', [])) for c in final_comments)
                    print(f"    [DONE] Scraped {len(final_comments)} comments ({reply_count} replies)")
                    audit.log_comment_summary(comment_count, _api_intercepted_count, _embedded_extracted_count, _direct_api_count, reply_count, len(final_comments))
                    pipeline_logger.increment_comments_scraped(len(final_comments))
                    pipeline_logger.increment_replies_scraped(reply_count)
                    audit.log_performance(f"Comments for @{author}", format_duration(time.time() - comment_start_time))

                except Exception as e:
                    post_data["comments_data"] = []
                    print(f"    [ERROR] Could not load/parse post comments: {e}")
                    audit.log_error('COMMENT_EXTRACTION', post_data.get('post_url', ''), str(e), traceback.format_exc())
                    pipeline_logger.log_error(e, "Comment extraction failed")
                    traceback.print_exc()
                    # Make sure to remove listener even on error
                    try:
                        page.remove_listener("response", handle_comment_response)
                    except Exception:
                        pass

                # Human-like delay between posts
                if post_idx < len(collected_posts):
                    delay = random.randint(5000, 10000)
                    print(f"    Waiting {delay/1000:.1f}s before next post...")
                    try:
                        await page.wait_for_timeout(delay)
                    except Exception as e:
                        # Browser/page died unexpectedly (e.g. TargetClosedError) - stop
                        # scraping further posts, but fall through to browser.close() and
                        # the SAVE JSON step below so comments already scraped this run
                        # (and all hashtag posts collected earlier) aren't discarded.
                        print(f"  [ERROR] Browser/page closed unexpectedly during inter-post delay: {e}")
                        audit.log_error('BROWSER', 'inter-post-delay', str(e), traceback.format_exc())
                        pipeline_logger.log_error(e, "Browser closed unexpectedly mid-run")
                        break

            print(f"\n[COMMENTS] Comment scraping complete!")
        else:
            print("\n[COMMENTS] No posts to scrape comments for.")

        try:
            await browser.close()
            audit.log_session("Browser closed")
        except Exception:
            pass  # already closed/crashed - nothing to clean up

    # If the time budget cut the hashtag loop short, resume at the first hashtag we
    # did not reach (the rotation index was advanced past all of them up front).
    if processed_hashtags < len(SELECTED_HASHTAGS):
        try:
            _resume = (current_index + processed_hashtags) % len(ALL_HASHTAGS)
            with open(STATE_FILE, "w", encoding="utf-8") as _sf:
                json.dump({"last_keyword_index": _resume}, _sf)
            print(f"[BUDGET] Rotation resumes at hashtag #{_resume}")
        except Exception as _e:
            print(f"[BUDGET] could not save rotation state: {_e}")

    # SAVE JSON
    existing_posts = []
    if os.path.exists(OUTPUT_FILE1):
        try:
            with open(OUTPUT_FILE1, "r", encoding="utf-8") as f:
                existing_posts = json.load(f)
                if not isinstance(existing_posts, list):
                    existing_posts = []
        except (json.JSONDecodeError, IOError):
            existing_posts = []

    existing_urls = {post.get("post_url") for post in existing_posts if isinstance(post, dict)}
    new_posts = [post for post in collected_posts if post["post_url"] not in existing_urls]
    combined_posts = existing_posts + new_posts

    with open(OUTPUT_FILE1, "w", encoding="utf-8") as f:
        json.dump(combined_posts, f, indent=4, ensure_ascii=False)

    print(f"\n[SAVED] {len(new_posts)} new posts to {OUTPUT_FILE1}")
    print(f"[TOTAL] Posts in file: {len(combined_posts)}")
    if new_posts:
        print(f"[SAMPLE] {new_posts[0]['username']} ({new_posts[0]['likes']} likes)")

    # Posts are safely on disk -> advance each hashtag's checkpoint to its
    # newest saved post (never backwards).
    try:
        advanced = 0
        for _p in collected_posts:
            _tag = str(_p.get("hashtags", "")).lower()
            if not _tag:
                continue
            _ts = int(datetime.fromisoformat(_p["created_time"]).timestamp())
            if _ts > watermarks.get(_tag, 0):
                watermarks[_tag] = _ts
                advanced += 1
        if advanced:
            save_watermarks(watermarks)
        print(f"[CHECKPOINT] Saved; advanced {advanced} hashtag checkpoint(s)")
    except Exception as _e:
        print(f"[CHECKPOINT] WARNING could not save checkpoints (next run will re-collect, "
              f"duplicates are skipped): {_e}")

    duplicate_count = len(collected_posts) - len(new_posts)
    audit.log_save(len(new_posts), duplicate_count, len(combined_posts))
    pipeline_logger.increment_rows_inserted(len(new_posts))
    pipeline_logger.increment_duplicates(duplicate_count)

if __name__ == "__main__":
    audit.log_execution_start()
    exec_start_time = time.time()
    _scrape_success = True
    try:
        asyncio.run(scrape())
    except Exception as e:
        _scrape_success = False
        audit.log_error('EXECUTION', '', str(e), traceback.format_exc())
        pipeline_logger.log_error(e, pipeline_logger.map_exception(e))
        pipeline_logger.finish_failed(pipeline_logger.map_exception(e))
        raise
    else:
        if pipeline_logger.error_count > 0:
            pipeline_logger.finish_partial_success(
                f"Run completed with {pipeline_logger.error_count} recorded error(s)."
            )
        else:
            pipeline_logger.finish_success()
    finally:
        total_duration = time.time() - exec_start_time
        audit.log_execution_end(success=_scrape_success, duration_str=format_duration(total_duration))
        audit.log_performance('Total Execution', format_duration(total_duration))

