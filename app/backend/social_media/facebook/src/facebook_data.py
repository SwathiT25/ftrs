from apify_client import ApifyClient
from apify_client.errors import ApifyApiError
import os
import json
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path
import logging
import uuid
import time

# ==========================================
# PROJECT PATHS
# ==========================================
BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "config.json"
LOG_DIR = BASE_DIR / "logs"
DATA_DIR = BASE_DIR / "data"

# ==========================================
# PIPELINE RUN LOGGER
# ==========================================
_SOCIAL_MEDIA_ROOT = BASE_DIR.parent
if str(_SOCIAL_MEDIA_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOCIAL_MEDIA_ROOT))

from facebook.utils.FacebookPipelineRunLogger import FacebookPipelineRunLogger

# ==========================================
# SETUP LOGGING
# ==========================================
os.makedirs(LOG_DIR, exist_ok=True)
RUN_ID = str(uuid.uuid4())[:8]

logger = logging.getLogger("FacebookScraper")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(os.path.join(LOG_DIR, "facebook_audit.log"), mode='a', encoding='utf-8')
    fh.setLevel(logging.INFO)
    formatter = logging.Formatter(f'%(asctime)s | %(levelname)s | [{RUN_ID}] %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    fh.setFormatter(formatter)
    logger.addHandler(fh)

pipeline_logger = FacebookPipelineRunLogger()

start_time = time.time()
logger.info("[EXECUTION] Facebook scraper started")

try:
    # ==========================================
    # LOAD CONFIG
    # ==========================================
    
    with open(
        CONFIG_PATH,
        "r",
        encoding="utf-8"
    ) as f:
        config = json.load(f)

    # ==========================================
    # APIFY TOKEN
    # ==========================================
    # Environment overrides config.json so the real token never has to live
    # in the checked-in config file.
    APIFY_TOKEN = os.environ.get("APIFY_TOKEN") or config["APIFY"]["TOKEN"]
    
    # ==========================================
    # INITIALIZE CLIENT
    # ==========================================
    
    client = ApifyClient(APIFY_TOKEN)
    
    today = datetime.now()
    yesterday = today - timedelta(days=1)
    platform="Facebook"
    
    # ==========================================
    # FACEBOOK SEARCH INPUT
    # ==========================================
    
    # TREND_KEYWORDS entries are objects: {"id": int, "keyword": str, "enabled": bool}
    TREND_KEYWORDS = [kw["keyword"] for kw in config["TREND_KEYWORDS"] if kw.get("enabled", True)]
    if not TREND_KEYWORDS:
        raise RuntimeError("No enabled keywords found in TREND_KEYWORDS")

    KEYWORDS_PER_RUN = max(1, config["FACEBOOK"].get("KEYWORDS_PER_RUN", 1))

    STATE_FILE = DATA_DIR / config["FACEBOOK"]["STATE_FILE"]
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as state_f:
            state = json.load(state_f)
            current_index = state.get("last_keyword_index", 0)
    except (FileNotFoundError, json.JSONDecodeError):
        current_index = 0

    if current_index >= len(TREND_KEYWORDS):
        current_index = 0

    # Pick up to KEYWORDS_PER_RUN keywords starting at current_index, wrapping
    # around the list (and not repeating one twice if the list is shorter).
    n = min(KEYWORDS_PER_RUN, len(TREND_KEYWORDS))
    selected_keywords = [TREND_KEYWORDS[(current_index + i) % len(TREND_KEYWORDS)] for i in range(n)]

    # Save the index for the next execution
    next_index = (current_index + n) % len(TREND_KEYWORDS)
    with open(STATE_FILE, "w", encoding="utf-8") as state_f:
        json.dump({"last_keyword_index": next_index}, state_f)

    logger.info(f"[CONFIG] Keywords={selected_keywords} | KeywordIndex={current_index} | TotalKeywords={len(TREND_KEYWORDS)} | DateRange={yesterday.strftime('%Y-%m-%d')} -> {today.strftime('%Y-%m-%d')} | MaxPosts={config['FACEBOOK']['MAX_POSTS']}")

    pipeline_logger.start()
    pipeline_logger.set_items_loaded(len(selected_keywords))

    # ==========================================
    # LOAD OLD DATA (before the keyword loop, so duplicates are caught both
    # against prior runs and across keywords within this same run)
    # ==========================================

    OUTPUT_FILE = DATA_DIR / config["FACEBOOK"]["OUTPUT_FILE"]

    if os.path.exists(OUTPUT_FILE):
        with open(
            OUTPUT_FILE,
            "r",
            encoding="utf-8"
        ) as f:
            try:
                old_data = json.load(f)
            except:
                old_data = []
    else:
        old_data = []

    existing_urls = set()
    for post in old_data:
        url = post.get("url")
        if url:
            existing_urls.add(url)

    new_unique_posts = []
    now = datetime.now()

    missing_timestamp = 0
    keyword_filtered = 0
    duplicate_posts = 0
    saved_posts = 0

    for keyword in selected_keywords:
        print("\n================================")
        print("Searching:", keyword)
        print("================================")    
        run_input = {    
            "endDate":today.strftime("%Y-%m-%d"),
            "startDate": yesterday.strftime("%Y-%m-%d"),
            "query": keyword,
            "maxPosts": config["FACEBOOK"]["MAX_POSTS"],
            "recent_posts": True
        }
        logger.info("[API] Calling scraper_one/facebook-posts-search")
        try:
            run = client.actor(
                config["APIFY"]["ACTOR_ID"]
            ).call(
                run_input=run_input
            )
        except ApifyApiError as e:
            # Apify's account-wide usage cap / rate limit surfaces here as an HTTP error
            # (402 = usage/spend limit exceeded, 429 = rate limit exceeded).
            logger.error(f"[LIMIT] Apify API error starting run | StatusCode={e.status_code} | Type={e.type} | Message={e.message}")
            if e.status_code in (402, 429):
                print(f"\n*** APIFY USAGE/RATE LIMIT HIT (HTTP {e.status_code}): {e.message} ***")
            pipeline_logger.set_api_limit_hit()
            raise

        status_message = run.status_message or ""
        rate_limited = "rate limit" in status_message.lower()

        if run.status != "SUCCEEDED":
            # The actor itself can fail/abort mid-run (e.g. its own daily quota) without
            # the client raising an exception -- .call() just returns a non-SUCCEEDED run.
            logger.error(f"[LIMIT] Actor run did not succeed | Status={run.status} | StatusMessage={run.status_message}")
            print(f"\n*** ACTOR RUN {run.status}: {run.status_message} -- check for a daily/usage limit ***")
            pipeline_logger.set_api_limit_hit()
            pipeline_logger.log_run_error(f"Actor run did not succeed | Status={run.status} | StatusMessage={run.status_message}")
        elif rate_limited:
            # The actor can report SUCCEEDED while its status message says the rate/daily
            # limit was reached (e.g. "Rate limit reached. Please upgrade your plan or try
            # again later.") -- status alone doesn't catch this, only the message does.
            logger.warning(f"[LIMIT] Rate limit reached | Status={run.status} | StatusMessage={run.status_message}")
            print(f"\n*** APIFY RATE LIMIT REACHED: {run.status_message} ***")
            pipeline_logger.set_api_limit_hit()
            pipeline_logger.warning(f"Rate limit reached | Status={run.status} | StatusMessage={run.status_message}")
        else:
            logger.info(f"[API] RunStatus={run.status} | StatusMessage={run.status_message}")

        dataset_id = run.default_dataset_id
        logger.info(f"[API] Dataset ID={dataset_id}")
        items = list(
            client.dataset(
                dataset_id
            ).iterate_items()
        )
    
        logger.info(f"[COLLECTION] Keyword='{keyword}' | PostsReceivedFromApify={len(items)}")

        pipeline_logger.increment_rows_collected(len(items))

        print(
            f"Collected {len(items)} posts"
        )

        # ==========================================
        # APPEND ONLY NEW POSTS (per keyword, so items from earlier keywords
        # in this run aren't overwritten by later ones)
        # ==========================================

        for post in items:

            url = post.get("url")

            timestamp = post.get("timestamp")

            if not timestamp:
                missing_timestamp += 1
                pipeline_logger.increment_rows_filtered(1)
                continue

            post_text = str(post.get("text", "") or post.get("postText", "") or post.get("message", "")).lower()
            keyword_words = keyword.lower().split()

            # Filter: all words of the keyword must be present in the post text
            if not all(word in post_text for word in keyword_words):
                keyword_filtered += 1
                pipeline_logger.increment_rows_filtered(1)
                continue

            post_time = datetime.fromtimestamp(
                timestamp / 1000
            )

            # Keep only last 24 hours
            # if (now - post_time) > timedelta(hours=24):
            #     continue

            post["posted_time"] = post_time.strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            post["collected_time"] = datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            post["keyword_used"] = keyword

            post["Platform"] = platform

            post["is_verified"] = post.get("author", {}).get("isVerified", False)

            if url and url not in existing_urls:

                new_unique_posts.append(post)

                existing_urls.add(url)

                saved_posts += 1
                author_name = post.get("author", {}).get("name") or post.get("author", {}).get("userName") or "Unknown"
                is_verified = post["is_verified"]
                logger.info(f"[SAVED] Author={author_name} | Verified={is_verified} | URL={url}")
                pipeline_logger.increment_rows_inserted(1)
            else:
                duplicate_posts += 1
                pipeline_logger.increment_duplicates(1)

        pipeline_logger.increment_items_processed(1)

    logger.info(f"[FILTER] MissingTimestamp={missing_timestamp} | KeywordFiltered={keyword_filtered} | DuplicatePosts={duplicate_posts} | SavedPosts={saved_posts}")
    
    # ==========================================
    # MERGE OLD + NEW
    # ==========================================
    
    final_data = old_data + new_unique_posts
    
    # ==========================================
    # SAVE UPDATED DATA
    # ==========================================
    
    with open(
        OUTPUT_FILE,
        "w",
        encoding="utf-8"
    ) as f:
        json.dump(
            final_data,
            f,
            ensure_ascii=False,
            indent=4
        )
    
    print(
    
        f"\nAdded {len(new_unique_posts)} new posts"
    )
    
    print(
    
        f"Total stored posts: {len(final_data)}"
    )
    
    print("\nData saved successfully")
    
    logger.info(f"[OUTPUT] ExistingPosts={len(old_data)} | NewPosts={len(new_unique_posts)} | TotalPosts={len(final_data)} | OutputFilename={OUTPUT_FILE}")
    
    exec_time = time.time() - start_time
    logger.info(f"[PERFORMANCE] ExecutionTime={exec_time:.2f} seconds")
    logger.info("[EXECUTION] Facebook scraper completed successfully")

    if pipeline_logger.error_count > 0:
        pipeline_logger.finish_partial_success(
            f"Run completed with {pipeline_logger.error_count} recorded error(s)."
        )
    else:
        pipeline_logger.finish_success()

except Exception as e:
    logger.exception(f"[EXECUTION] Facebook scraper failed: {type(e).__name__} - {e}")
    pipeline_logger.log_error(e, pipeline_logger.map_exception(e))
    pipeline_logger.finish_failed(pipeline_logger.map_exception(e))
