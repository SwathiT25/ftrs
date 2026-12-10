from apify_client import ApifyClient
from apify_client.errors import ApifyApiError
import os
import json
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
CONFIG_PATH = BASE_DIR / "config" / "facebook_profile.json"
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

logger = logging.getLogger("FacebookProfileMonitor")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(os.path.join(LOG_DIR, "facebook_profile_audit.log"), mode='a', encoding='utf-8')
    fh.setLevel(logging.INFO)
    formatter = logging.Formatter(f'%(asctime)s | %(levelname)s | [{RUN_ID}] %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    fh.setFormatter(formatter)
    logger.addHandler(fh)

pipeline_logger = FacebookPipelineRunLogger(
    pipeline_name="facebook_profile_scraper",
    item_type="PROFILE",
)

start_time = time.time()
logger.info("[EXECUTION] Facebook profile monitor started")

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
    platform = "Facebook"

    # ==========================================
    # PROFILE SELECTION
    # ==========================================

    # PROFILES entries are objects: {"id": int, "name": str, "url": str, "enabled": bool}
    PROFILES = [p for p in config["PROFILES"] if p.get("enabled", True)]
    if not PROFILES:
        raise RuntimeError("No enabled profiles found in PROFILES")

    PROFILES_PER_RUN = max(1, config["PROFILE"].get("PROFILES_PER_RUN", 1))

    STATE_FILE = DATA_DIR / config["PROFILE"]["STATE_FILE"]
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as state_f:
            state = json.load(state_f)
            current_index = state.get("last_index", 0)
    except (FileNotFoundError, json.JSONDecodeError):
        current_index = 0

    if current_index >= len(PROFILES):
        current_index = 0

    # Pick up to PROFILES_PER_RUN profiles starting at current_index, wrapping
    # around the list (and not repeating one twice if the list is shorter).
    n = min(PROFILES_PER_RUN, len(PROFILES))
    selected_profiles = [PROFILES[(current_index + i) % len(PROFILES)] for i in range(n)]

    # Save the index for the next execution
    next_index = (current_index + n) % len(PROFILES)
    with open(STATE_FILE, "w", encoding="utf-8") as state_f:
        json.dump({"last_index": next_index}, state_f)

    logger.info(
        f"[CONFIG] Profiles={[p['url'] for p in selected_profiles]} | ProfileIndex={current_index} | "
        f"TotalProfiles={len(PROFILES)} | DateRange={yesterday.strftime('%Y-%m-%d')} -> {today.strftime('%Y-%m-%d')} | "
        f"MaxPosts={config['PROFILE']['MAX_POSTS']}"
    )

    pipeline_logger.start()
    pipeline_logger.set_items_loaded(len(selected_profiles))

    # ==========================================
    # LOAD OLD DATA (before the profile loop, so duplicates are caught both
    # against prior runs and across profiles within this same run)
    # ==========================================

    OUTPUT_FILE = DATA_DIR / config["PROFILE"]["OUTPUT_FILE"]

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
    duplicate_posts = 0
    saved_posts = 0

    for profile in selected_profiles:
        profile_name = profile.get("name") or ""
        profile_url = profile["url"]

        print("\n================================")
        print("Searching profile:", profile_name or profile_url)
        print("================================")
        run_input = {
            "max_posts": config["PROFILE"]["MAX_POSTS"],
            # danek/facebook-pages-posts-ppr's own input schema (confirmed via its
            # Apify Console "Input" tab) -- note these are snake_case, unlike the
            # keyword-search actor's camelCase startDate/endDate.
            "start_date": yesterday.strftime("%Y-%m-%d"),
            "end_date": today.strftime("%Y-%m-%d"),
        }
        if profile_url.startswith("http"):
            run_input["page_url"] = profile_url
        else:
            run_input["page_id"] = profile_url

        logger.info(
            f"[API] Calling {config['APIFY']['ACTOR_ID']} | Profile={profile_name} ({profile_url}) | "
            f"DateRange={run_input['start_date']} -> {run_input['end_date']}"
        )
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
            # limit was reached -- status alone doesn't catch this, only the message does.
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

        logger.info(f"[COLLECTION] Profile='{profile_name}' ({profile_url}) | PostsReceivedFromApify={len(items)}")

        pipeline_logger.increment_rows_collected(len(items))

        print(
            f"Collected {len(items)} posts"
        )

        # ==========================================
        # APPEND ONLY NEW POSTS (per profile, so items from earlier profiles
        # in this run aren't overwritten by later ones)
        # ==========================================
        # No keyword-relevance filtering here (unlike facebook_data.py): every
        # post the actor returns for a profile already belongs to that profile
        # by construction, there's no search-relevance text match to apply.

        for post in items:

            url = post.get("url")

            timestamp = post.get("timestamp")

            if not timestamp:
                missing_timestamp += 1
                pipeline_logger.increment_rows_filtered(1)
                continue

            # Unlike facebook_data.py's timestamp (milliseconds, hence /1000),
            # this actor's timestamp is already in seconds -- confirmed by
            # decoding real values from a live run. Don't add /1000 here.
            post_time = datetime.fromtimestamp(
                timestamp
            )

            # No client-side 24h cutoff here (unlike an earlier version of this
            # script): the actor's own start_date/end_date input already scopes
            # results to the requested window, so a second filter here was
            # redundant -- verified against a real run before removing it.
            # if (now - post_time) > timedelta(hours=24):
            #     continue

            post_text = post.get("text") or post.get("postText") or post.get("message") or ""

            post["posted_time"] = post_time.strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            post["collected_time"] = datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            post["Platform"] = platform

            post["is_verified"] = post.get("author", {}).get("isVerified", False)

            if url and url not in existing_urls:

                new_unique_posts.append(post)

                existing_urls.add(url)

                saved_posts += 1
                author_name = post.get("author", {}).get("name") or post.get("author", {}).get("userName") or profile_name or "Unknown"
                is_verified = post["is_verified"]
                logger.info(f"[SAVED] Profile={profile_name} | Author={author_name} | Verified={is_verified} | URL={url}")
                pipeline_logger.increment_rows_inserted(1)
            else:
                duplicate_posts += 1
                pipeline_logger.increment_duplicates(1)

        pipeline_logger.increment_items_processed(1)

    logger.info(
        f"[FILTER] MissingTimestamp={missing_timestamp} | "
        f"DuplicateOrMissingUrl={duplicate_posts} | SavedPosts={saved_posts}"
    )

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
    logger.info("[EXECUTION] Facebook profile monitor completed successfully")

    if pipeline_logger.error_count > 0:
        pipeline_logger.finish_partial_success(
            f"Run completed with {pipeline_logger.error_count} recorded error(s)."
        )
    else:
        pipeline_logger.finish_success()

except Exception as e:
    logger.exception(f"[EXECUTION] Facebook profile monitor failed: {type(e).__name__} - {e}")
    pipeline_logger.log_error(e, pipeline_logger.map_exception(e))
    pipeline_logger.finish_failed(pipeline_logger.map_exception(e))
