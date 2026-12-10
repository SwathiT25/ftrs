"""
facebook_data.py
=================
Pipeline 1 (keyword search): calls the Apify actor scraper_one/facebook-posts-search
for KEYWORDS_PER_RUN enabled keywords (rotated across runs via a state file),
and accumulates results into data/<FACEBOOK.OUTPUT_FILE> (facebook_trending_posts.json).

Self-locating (like Instagram's src/ scripts): computes FACEBOOK_DIR from
__file__ and resolves config/, data/, logs/ against that, so this works
regardless of cwd - main.py's _facebook_run_script() runs it with
cwd=facebook/ anyway, for consistency with every other subprocess worker.

Output record shape matches mapping/facebook.json's field_map exactly: the
raw Apify item is kept as-is (postText, reactionsCount, commentsCount,
sharesCount, postId, author.{id,name,profileUrl,profilePicture},
attachments[], timestamp in ms) with a handful of derived fields appended
(posted_time, collected_time, keyword_used, is_verified, Platform) -
ingest.py's normalize() reads straight off of these field names.
"""
import json
import os
import sys
import time
import uuid
import logging
import traceback
from datetime import datetime, timedelta
from pathlib import Path

from apify_client import ApifyClient

FACEBOOK_DIR = Path(__file__).resolve().parent.parent
_SOCIAL_MEDIA_ROOT = FACEBOOK_DIR.parent
if str(_SOCIAL_MEDIA_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOCIAL_MEDIA_ROOT))

from facebook.utils.FacebookPipelineRunLogger import FacebookPipelineRunLogger
from target_store import load_target_rows


def _load_keywords():
    """Enabled keywords from PostgreSQL public.monitor_targets (facebook/keyword)."""
    return [r["value"] for r in load_target_rows("facebook", "keyword")]


CONFIG_FILE = FACEBOOK_DIR / "config" / "config.json"
LOG_DIR = FACEBOOK_DIR / "logs"
DATA_DIR = FACEBOOK_DIR / "data"

# ==========================================
# SETUP LOGGING
# ==========================================
LOG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
RUN_ID = str(uuid.uuid4())[:8]

logger = logging.getLogger("FacebookScraper")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(LOG_DIR / "facebook_audit.log", mode="a", encoding="utf-8")
    fh.setLevel(logging.INFO)
    formatter = logging.Formatter(
        f"%(asctime)s | %(levelname)s | [{RUN_ID}] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fh.setFormatter(formatter)
    logger.addHandler(fh)

start_time = time.time()
logger.info("[EXECUTION] Facebook keyword-search scraper started")

pipeline_logger = FacebookPipelineRunLogger("facebook_keyword_scraper", "KEYWORD")

try:
    # ==========================================
    # LOAD CONFIG
    # ==========================================
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)

    APIFY_TOKEN = config["APIFY"]["TOKEN"]
    ACTOR_ID = config["APIFY"]["ACTOR_ID"]
    client = ApifyClient(APIFY_TOKEN)

    today = datetime.now()
    yesterday = today - timedelta(days=1)
    platform = "Facebook"

    FB_CFG = config["FACEBOOK"]
    MAX_POSTS = FB_CFG["MAX_POSTS"]
    KEYWORDS_PER_RUN = FB_CFG.get("KEYWORDS_PER_RUN", 1)
    OUTPUT_FILE = DATA_DIR / FB_CFG["OUTPUT_FILE"]
    STATE_FILE = DATA_DIR / FB_CFG["STATE_FILE"]

    enabled_keywords = _load_keywords()

    if not enabled_keywords:
        raise RuntimeError("No enabled keywords found in monitor_targets (facebook/keyword).")

    pipeline_logger.set_items_loaded(min(KEYWORDS_PER_RUN, len(enabled_keywords)))

    # ==========================================
    # ROTATE KEYWORDS (state file, index into enabled_keywords)
    # ==========================================
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as state_f:
            state = json.load(state_f)
            current_index = state.get("last_keyword_index", 0)
    except (FileNotFoundError, json.JSONDecodeError):
        current_index = 0

    if current_index >= len(enabled_keywords):
        current_index = 0

    selected_keywords = []
    for i in range(min(KEYWORDS_PER_RUN, len(enabled_keywords))):
        selected_keywords.append(enabled_keywords[(current_index + i) % len(enabled_keywords)])

    next_index = (current_index + KEYWORDS_PER_RUN) % len(enabled_keywords)
    with open(STATE_FILE, "w", encoding="utf-8") as state_f:
        json.dump({"last_keyword_index": next_index}, state_f)

    logger.info(
        f"[CONFIG] Keywords={selected_keywords} | StartIndex={current_index} | "
        f"TotalEnabled={len(enabled_keywords)} | DateRange="
        f"{yesterday.strftime('%Y-%m-%d')} -> {today.strftime('%Y-%m-%d')} | MaxPosts={MAX_POSTS}"
    )

    pipeline_logger.start()

    # ==========================================
    # LOAD OLD DATA
    # ==========================================
    if OUTPUT_FILE.exists():
        try:
            with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
                old_data = json.load(f)
            if not isinstance(old_data, list):
                old_data = []
        except Exception:
            old_data = []
    else:
        old_data = []

    existing_urls = {post.get("url") for post in old_data if isinstance(post, dict) and post.get("url")}

    all_new_unique_posts = []
    total_collected = 0
    missing_timestamp = 0
    keyword_filtered = 0
    duplicate_posts = 0

    for keyword in selected_keywords:
        print("\n================================")
        print("Searching:", keyword)
        print("================================")

        run_input = {
            "endDate": today.strftime("%Y-%m-%d"),
            "startDate": yesterday.strftime("%Y-%m-%d"),
            "query": keyword,
            "maxPosts": MAX_POSTS,
            "recent_posts": True,
            "searchType": "top",
        }

        try:
            logger.info(f"[API] Calling {ACTOR_ID} for keyword={keyword!r}")
            run = client.actor(ACTOR_ID).call(run_input=run_input)
            dataset_id = run["defaultDatasetId"] if isinstance(run, dict) else run.default_dataset_id
            items = list(client.dataset(dataset_id).iterate_items())
        except Exception as e:
            pipeline_logger.increment_items_failed()
            friendly = pipeline_logger.log_error(e, f"Apify call failed for keyword '{keyword}'")
            logger.error(f"[ERROR] Apify call failed for keyword '{keyword}': {e}")
            traceback.print_exc()
            print(f"[ERROR] {friendly}")
            continue

        pipeline_logger.record_actor_run(run, logger)
        pipeline_logger.increment_items_processed(1)
        total_collected += len(items)
        logger.info(f"[COLLECTION] Posts received from Apify={len(items)}")
        print(f"Collected {len(items)} posts")

        if len(items) >= MAX_POSTS:
            pipeline_logger.set_api_limit_hit(True)

        keyword_words = keyword.lower().split()

        for post in items:
            url = post.get("url")
            timestamp = post.get("timestamp")

            if not timestamp:
                missing_timestamp += 1
                pipeline_logger.increment_rows_filtered(1)
                continue

            post_text = str(
                post.get("postText", "") or post.get("text", "") or post.get("message", "")
            ).lower()

            if not all(word in post_text for word in keyword_words):
                keyword_filtered += 1
                pipeline_logger.increment_rows_filtered(1)
                continue

            post_time = datetime.fromtimestamp(timestamp / 1000)

            post["posted_time"] = post_time.strftime("%Y-%m-%d %H:%M:%S")
            post["collected_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            post["keyword_used"] = keyword
            post["Platform"] = platform
            post["is_verified"] = post.get("author", {}).get("isVerified", False)

            if url and url not in existing_urls:
                all_new_unique_posts.append(post)
                existing_urls.add(url)
                author_name = (
                    post.get("author", {}).get("name")
                    or post.get("author", {}).get("userName")
                    or "Unknown"
                )
                logger.info(
                    f"[SAVED] Author={author_name} | Verified={post['is_verified']} | URL={url}"
                )
            else:
                duplicate_posts += 1
                pipeline_logger.increment_duplicates(1)

        # Human-like pacing between keyword searches (matches the previous
        # working version's rate-limiting behavior against the Apify API).
        time.sleep(2)

    pipeline_logger.set_rows_collected(total_collected)
    pipeline_logger.increment_rows_inserted(len(all_new_unique_posts))

    logger.info(
        f"[FILTER] MissingTimestamp={missing_timestamp} | KeywordFiltered={keyword_filtered} | "
        f"DuplicatePosts={duplicate_posts} | SavedPosts={len(all_new_unique_posts)}"
    )

    # ==========================================
    # SAVE JSON
    # ==========================================
    final_data = old_data + all_new_unique_posts
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(final_data, f, ensure_ascii=False, indent=4)

    print(f"\nAdded {len(all_new_unique_posts)} new posts")
    print(f"Total stored posts: {len(final_data)}")
    print("\nData saved successfully")

    logger.info(
        f"[OUTPUT] ExistingPosts={len(old_data)} | NewPosts={len(all_new_unique_posts)} | "
        f"TotalPosts={len(final_data)} | OutputFilename={OUTPUT_FILE}"
    )

    exec_time = time.time() - start_time
    logger.info(f"[PERFORMANCE] ExecutionTime={exec_time:.2f} seconds")
    logger.info("[EXECUTION] Facebook keyword-search scraper completed successfully")

    # failed if every keyword/profile failed, partial_success if some failed or a
    # limit was hit, success otherwise (see FacebookPipelineRunLogger.finish_run)
    pipeline_logger.finish_run()

except Exception as e:
    logger.exception(f"[EXECUTION] Facebook keyword-search scraper failed: {type(e).__name__} - {e}")
    pipeline_logger.log_error(e)
    pipeline_logger.finish_failed(pipeline_logger.map_exception(e))
    raise
