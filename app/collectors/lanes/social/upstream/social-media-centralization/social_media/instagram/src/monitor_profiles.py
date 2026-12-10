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
    """Production-quality audit logger for profile scraper operations."""

    def __init__(self):
        self.execution_id = str(uuid.uuid4())[:8]
        self.logger = logging.getLogger('ProfileAudit')
        self.logger.setLevel(logging.INFO)
        # Prevent duplicate handlers on re-import
        if not self.logger.handlers:
            log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs")
            os.makedirs(log_dir, exist_ok=True)
            fh = logging.FileHandler(os.path.join(log_dir, 'profile_audit.log'), encoding='utf-8')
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
    def log_config(self, profiles, max_posts):
        self._log(logging.INFO, 'CONFIG', f'Profiles={profiles} | MaxPosts={max_posts} | {MAX_AGE_HOURS:g}-hour cutoff applied')

    # --- Session & Browser ---
    def log_session(self, message):
        self._log(logging.INFO, 'SESSION', message)

    # --- Profile Processing ---
    def log_profile_start(self, profile):
        self._log(logging.INFO, 'PROFILE', f'Processing @{profile}')

    def log_profile_processing(self, profile, intercepted, recent, old, collected):
        self._log(logging.INFO, 'PROFILE',
                  f'@{profile} summary | API_Intercepted={intercepted} | Recent={recent} | Old={old} | Collected={collected}')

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
    pipeline_name="instagram_profile_scraper",
    item_type="PROFILE",
)

def _load_profiles():
    """Enabled profiles from PostgreSQL public.monitor_targets (instagram/profile)."""
    return [r["value"] for r in load_target_rows("instagram", "profile")]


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

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "profiles.json")
with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

def shortcode_to_mediaid(shortcode):
    """Convert Instagram shortcode to numeric media ID."""
    alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
    media_id = 0
    for char in shortcode:
        media_id = media_id * 64 + alphabet.index(char)
    return media_id

OUTPUT_FILE2 = os.path.join(os.path.dirname(__file__), "..", "data", "output", CONFIG["OUTPUT_FILE2"])
MAX_POSTS2 = CONFIG["MAX_POSTS2"]

# --- Per-profile checkpoint (same idea as the hashtag scraper) -----------------
# Remember the timestamp of the newest post SAVED for each profile; the next run
# collects only posts newer than that (minus a small overlap - posts are deduped
# by post_url, so overlap can't create duplicates). Profiles with no checkpoint
# yet look back MAX_AGE_HOURS. The checkpoint is written only AFTER the output
# JSON is saved; a run killed before that simply collects the same range again.
WATERMARK_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "states", "instagram_profile_watermarks.json")
WATERMARK_OVERLAP_SECONDS = int(float(os.getenv("INSTAGRAM_WATERMARK_OVERLAP_MINUTES", "60")) * 60)

# The runner hard-kills this script at its stage cap (24 min under main12.py) and
# a killed run saves NOTHING. So stop visiting profiles at 70% of the budget, stop
# comment scraping at 100%, then save; posts not reached for comments are still
# saved (without comments). Profiles not reached are visited first next run.
COMMENT_BUDGET_SECONDS = int(float(os.getenv("INSTAGRAM_TIME_BUDGET_MINUTES", "20")) * 60)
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
    os.replace(tmp, WATERMARK_FILE)  # atomic

async def scrape_profiles():
    audit.log_execution_start()
    now = datetime.now(timezone.utc)
    cutoff_time = now - timedelta(hours=MAX_AGE_HOURS)
    cutoff_ts = int(cutoff_time.timestamp())
    script_start_ts = time.time()
    watermarks = load_watermarks()
    print(f"[CHECKPOINT] Loaded checkpoints for {len(watermarks)} profile(s)")

    # Load profiles and sequence state
    profiles = _load_profiles()
    state_file = os.path.join(os.path.dirname(__file__), "..", "data", "states", "monitor_state.json")
    next_index = 0
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as sf:
                state = json.load(sf)
                next_index = state.get("next_index", 0)
        except Exception:
            pass

    if profiles:
        next_index = next_index % len(profiles)
        selected_profiles = []
        for i in range(37):
            if len(selected_profiles) < len(profiles):
                selected_profiles.append(profiles[(next_index + i) % len(profiles)])
        
        # Save next state index
        next_next_index = (next_index + len(selected_profiles)) % len(profiles)
        try:
            with open(state_file, "w", encoding="utf-8") as sf:
                json.dump({"next_index": next_next_index}, sf)
        except Exception as e:
            print(f"Error saving state: {e}")
    else:
        selected_profiles = []

    print(f"Monitored profiles for this run: {selected_profiles}")
    audit.log_config(selected_profiles, MAX_POSTS2)
    pipeline_logger.start()
    pipeline_logger.set_items_loaded(len(selected_profiles))

    collected_posts = []
    processed_profiles = 0
    api_posts = []
    seen_shortcodes = set()

    def extract_posts_from_data(data):
        posts_found = []
        if isinstance(data, dict):
            if "taken_at_timestamp" in data or "taken_at" in data:
                posts_found.append(data)
                return posts_found
            for key in ["edge_owner_to_timeline_media", "edge_felix_video_timeline",
                        "recent", "top", "sections", "edges", "items"]:
                if key in data:
                    posts_found.extend(extract_posts_from_data(data[key]))
            if "edges" in data and isinstance(data["edges"], list):
                for edge in data["edges"]:
                    node = edge.get("node", edge)
                    posts_found.extend(extract_posts_from_data(node))
            for k, v in data.items():
                if k not in ["edges"] and isinstance(v, (dict, list)):
                    posts_found.extend(extract_posts_from_data(v))
        elif isinstance(data, list):
            for item in data:
                posts_found.extend(extract_posts_from_data(item))
        return posts_found

    def parse_post_node(node):
        ts = node.get("taken_at_timestamp") or node.get("taken_at")
        if not ts:
            return None
        ts = int(ts)
        shortcode = node.get("shortcode") or node.get("code", "")
        if shortcode in seen_shortcodes:
            return None
        seen_shortcodes.add(shortcode)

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

        username = "Unknown"
        is_verified = False
        owner = node.get("owner") or node.get("user")
        if owner:
            username = owner.get("username") or owner.get("full_name", "Unknown")
            is_verified = owner.get("is_verified", False)

        likes = 0
        like_data = node.get("edge_media_preview_like") or node.get("edge_liked_by")
        if like_data:
            likes = like_data.get("count", 0)
        elif node.get("like_count"):
            likes = node["like_count"]

        comments = 0
        comment_data = node.get("edge_media_to_comment") or node.get("edge_media_preview_comment")
        if comment_data:
            comments = comment_data.get("count", 0)
        elif node.get("comment_count"):
            comments = node["comment_count"]

        shares = 0
        share_data = node.get("edge_media_to_share") or node.get("edge_media_preview_share")
        if share_data:
            shares = share_data.get("count", 0)
        elif node.get("share_count"):
            shares = node["share_count"]
        elif node.get("reshare_count"):
            shares = node["reshare_count"]

        image_url = node.get("display_url") or node.get("thumbnail_src") or ""
        if not image_url:
            resources = node.get("thumbnail_resources") or node.get("image_versions2", {}).get("candidates", [])
            if resources and isinstance(resources, list):
                image_url = resources[-1].get("src") or resources[-1].get("url", "")

        location_name = "Unknown"
        location_data = node.get("location")
        if location_data:
            location_name = location_data.get("name") or location_data.get("short_name", "Unknown")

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
        url = response.url
        if any(pattern in url for pattern in [
            "graphql",
            "/api/v1/feed/user/",
        ]):
            try:
                body = await response.json()
                posts = extract_posts_from_data(body)
                for node in posts:
                    parsed = parse_post_node(node)
                    if parsed:
                        api_posts.append(parsed)
            except Exception:
                pass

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
        session_file = os.path.join(os.path.dirname(__file__), "..", "data", "sessions", "session.json")
        context = await browser.new_context(
            storage_state=session_file if os.path.exists(session_file) else None,
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        audit.log_session("Session loaded successfully from data/sessions/session.json")
        page = await context.new_page()
        if stealth_async:
            await stealth_async(page)
            audit.log_session("Stealth mode enabled")
        
        print("Warming up session on homepage...")
        try:
            await page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(random.randint(5000, 10000))
        except Exception as e:
            print(f"  [DEBUG] Warm-up error: {e}")

        page.on("response", handle_response)

        for profile in selected_profiles:
            if time.time() - script_start_ts > LOOP_BUDGET_SECONDS:
                print(f"\n[BUDGET] {LOOP_BUDGET_SECONDS/60:g} min used - not visiting the remaining "
                      f"{len(selected_profiles) - processed_profiles} profile(s) this run (they go first next run).")
                break
            processed_profiles += 1
            profile_start_time = time.time()
            audit.log_profile_start(profile)
            print(f"\nOpening profile: {profile}")
            profile_url = f"https://www.instagram.com/{profile}/"
            api_posts.clear()
            seen_shortcodes.clear()

            try:
                await page.goto(profile_url, wait_until="domcontentloaded", timeout=60000)
                audit.log_session(f"Profile page opened successfully: @{profile}")
            except Exception as e:
                print(f"  [DEBUG] Page load error: {e}")
                audit.log_error('NAVIGATION', profile_url, str(e), traceback.format_exc())
                pipeline_logger.log_error(e, "Profile page navigation failed")
            
            print("  Waiting on profile page...")
            await page.wait_for_timeout(random.randint(8000, 12000))
            
            # Scroll to trigger loading more posts
            for scroll in range(2):
                await page.mouse.wheel(0, random.randint(1000, 2500))
                await page.wait_for_timeout(random.randint(5000, 8000))

            print(f"[API] Total posts intercepted for {profile}: {len(api_posts)}")
            audit.log_session(f"API responses intercepted: {len(api_posts)} posts")
            
            profile_collected = 0
            recent_count = 0
            old_count = 0
            _wm = watermarks.get(profile.lower())
            if _wm is not None:
                p_cutoff_ts = _wm - WATERMARK_OVERLAP_SECONDS
                print(f"  [CHECKPOINT] @{profile}: collecting posts newer than "
                      f"{datetime.fromtimestamp(_wm, timezone.utc).isoformat()} (last saved post)")
            else:
                p_cutoff_ts = cutoff_ts
                print(f"  [CHECKPOINT] @{profile}: first run, looking back {MAX_AGE_HOURS:g}h")

            # Oldest first: if MAX_POSTS2 is hit, what is left over is NEWER than
            # the checkpoint we will save, so it is collected next run (no gap).
            for idx, post in enumerate(sorted(api_posts, key=lambda p: p["timestamp"]), 1):
                if profile_collected >= MAX_POSTS2:
                    break
                
                # STRICT check: Only collect posts where the username matches the monitored profile
                if not post["username"] or post["username"].lower() != profile.lower():
                    continue

                post_time = datetime.fromtimestamp(post["timestamp"], timezone.utc)
                age_hours = (now - post_time).total_seconds() / 3600
                
                # Check if it's recent
                if post["timestamp"] < p_cutoff_ts:
                    print(f"  [DEBUG] Skipped post (https://www.instagram.com/p/{post['shortcode']}/): too old ({age_hours:.1f}h ago)")
                    old_count += 1
                    continue

                recent_count += 1

                hashtags = re.findall(r"#(\w+)", post["caption"]) if post["caption"] else []

                post_data = {
                    "platform": "instagram",
                    "username": post["username"],
                    "is_verified": post["is_verified"],
                    "created_time": post_time.isoformat(),
                    "collected_time": now.isoformat(),
                    "posthashtags": " ".join([f"#{tag}" for tag in hashtags]),
                    "post_url": post["post_url"],
                    "shortcode": post.get("shortcode", post["post_url"].split("/p/")[-1].strip("/")),
                    "caption": post["caption"],
                    "image_url": post["image_url"],
                    "location": post["location"],
                    "likes": post["likes"],
                    "comments": post["comments"],
                    "shares": post["shares"]
                }
                collected_posts.append(post_data)
                profile_collected += 1
                print(f"Collected: {post['post_url']} ({age_hours:.1f}h ago, {post['likes']} likes)")
                audit.log_post_collected(post["username"], post["likes"], post["comments"], post["post_url"])

            print(f"\n[SUMMARY] {len(api_posts)} total | {recent_count} within {MAX_AGE_HOURS:g}h | {old_count} older | {profile_collected} collected")
            audit.log_profile_processing(profile, len(api_posts), recent_count, old_count, profile_collected)
            audit.log_performance(f"Profile @{profile}", format_duration(time.time() - profile_start_time))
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
                                        _embedded_extracted_count += len(comments)
                                        print(f"    [EMBEDDED] Extracted {len(comments)} comments from script tag")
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
                                _direct_api_count += new_unique

                                if new_unique > 0:
                                    print(f"    [API-DIRECT] Page {api_page + 1}: +{new_unique} new comments (total: {len(intercepted_comments)})")
                                else:
                                    print(f"    [API-DIRECT] Page {api_page + 1}: No new unique comments")

                                # Check for next page cursor
                                next_min_id = data.get("next_min_id", "")
                                if not next_min_id and not data.get("has_more_comments", False):
                                    print(f"    [API-DIRECT] No more pages available")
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
                                        _replies_extracted_count += new_children
                                        if new_children > 0:
                                            print(f"      [REPLIES] +{new_children} replies for comment {parent_pk}")

                                        child_cursor = child_data.get("next_min_child_cursor", "")
                                        if not child_cursor and not child_data.get("has_more_tail_child_comments", False):
                                            break
                                        await page.wait_for_timeout(random.randint(1500, 3000))

                            print(f"    [API-DIRECT] Final total: {len(intercepted_comments)} comments")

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
                    audit.log_comment_summary(comment_count, _api_intercepted_count, _embedded_extracted_count, _direct_api_count, _replies_extracted_count, len(final_comments))
                    pipeline_logger.increment_comments_scraped(len(final_comments))
                    pipeline_logger.increment_replies_scraped(reply_count)
                    audit.log_performance(f"Post {post_idx}", format_duration(time.time() - comment_start_time))

                except Exception as e:
                    post_data["comments_data"] = []
                    print(f"    [ERROR] Could not load/parse post comments: {e}")
                    audit.log_error('COMMENTS', post_data.get('post_url'), str(e), traceback.format_exc())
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
                        # (and all profile posts collected earlier) aren't discarded.
                        print(f"  [ERROR] Browser/page closed unexpectedly during inter-post delay: {e}")
                        audit.log_error('BROWSER', 'inter-post-delay', str(e), traceback.format_exc())
                        pipeline_logger.log_error(e, "Browser closed unexpectedly mid-run")
                        break

            print(f"\n[COMMENTS] Comment scraping complete!")
        else:
            print("\n[COMMENTS] No posts to scrape comments for.")

        try:
            await browser.close()
        except Exception:
            pass  # already closed/crashed - nothing to clean up

    # If the time budget cut the profile loop short, resume at the first profile
    # we did not reach (the rotation index was advanced past all of them up front).
    if profiles and processed_profiles < len(selected_profiles):
        try:
            with open(state_file, "w", encoding="utf-8") as sf:
                json.dump({"next_index": (next_index + processed_profiles) % len(profiles)}, sf)
            print(f"[BUDGET] Rotation resumes at profile #{(next_index + processed_profiles) % len(profiles)}")
        except Exception as e:
            print(f"Error saving state: {e}")

    # SAVE JSON
    existing_posts = []
    if os.path.exists(OUTPUT_FILE2):
        try:
            with open(OUTPUT_FILE2, "r", encoding="utf-8") as f:
                existing_posts = json.load(f)
        except Exception:
            pass

    existing_urls = {post.get("post_url") for post in existing_posts if isinstance(post, dict)}
    new_posts = [post for post in collected_posts if post["post_url"] not in existing_urls]
    combined_posts = existing_posts + new_posts

    with open(OUTPUT_FILE2, "w", encoding="utf-8") as f:
        json.dump(combined_posts, f, indent=4, ensure_ascii=False)

    print(f"\n[SAVED] {len(new_posts)} new posts to {OUTPUT_FILE2}")

    # Posts are on disk -> advance each profile's checkpoint to its newest saved post.
    try:
        advanced = 0
        for _p in collected_posts:
            _key = str(_p.get("username", "")).lower()
            if not _key:
                continue
            _ts = int(datetime.fromisoformat(_p["created_time"]).timestamp())
            if _ts > watermarks.get(_key, 0):
                watermarks[_key] = _ts
                advanced += 1
        if advanced:
            save_watermarks(watermarks)
        print(f"[CHECKPOINT] Saved; advanced {advanced} profile checkpoint(s)")
    except Exception as _e:
        print(f"[CHECKPOINT] WARNING could not save checkpoints (next run re-collects; duplicates skipped): {_e}")
    audit.log_save(len(new_posts), len(collected_posts) - len(new_posts), len(combined_posts))
    pipeline_logger.increment_rows_inserted(len(new_posts))
    pipeline_logger.increment_duplicates(len(collected_posts) - len(new_posts))
    audit.log_execution_end(success=True, duration_str=format_duration(time.time() - now.timestamp()))

if __name__ == "__main__":
    try:
        asyncio.run(scrape_profiles())
    except Exception as e:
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
