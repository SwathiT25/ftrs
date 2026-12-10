"""
facebook_profile_data.py
=========================
Pipeline 2 (profile monitor): calls the Apify actor danek/facebook-pages-posts-ppr
for PROFILES_PER_RUN enabled profiles (rotated across runs via a state file),
and accumulates results into data/<PROFILE.OUTPUT_FILE> (facebook_profile_posts.json).

Self-locating (like Instagram's src/ scripts and this project's own
facebook_data.py): computes FACEBOOK_DIR from __file__ and resolves
config/, data/, logs/ against that.

Output record shape matches mapping/facebook_profile.json's field_map: the
raw danek/facebook-pages-posts-ppr item is kept almost verbatim (post_id,
type, url, message, message_rich, timestamp in seconds, comments_count,
reactions_count, reshare_count, reactions, author.{id,name,url,
profile_picture_url,delegate_page_id}, authors[], ...), with posted_time /
collected_time / Platform appended - ingest.py's _fbprofile_row() reads
straight off of these field names, almost no reshaping needed.
"""
import json
import os
import sys
import time
import uuid
import logging
import traceback
from datetime import datetime
from pathlib import Path

from apify_client import ApifyClient

FACEBOOK_DIR = Path(__file__).resolve().parent.parent
_SOCIAL_MEDIA_ROOT = FACEBOOK_DIR.parent
if str(_SOCIAL_MEDIA_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOCIAL_MEDIA_ROOT))

from facebook.utils.FacebookPipelineRunLogger import FacebookPipelineRunLogger
from target_store import load_target_rows


def _load_profiles():
    """Enabled profiles ({"name","url",...}) from PostgreSQL public.monitor_targets (facebook/profile)."""
    return [
        {"id": (r.get("extra") or {}).get("src_id", r["id"]), "name": r["value"],
         "url": r["url"], "enabled": True}
        for r in load_target_rows("facebook", "profile")
    ]


CONFIG_FILE = FACEBOOK_DIR / "config" / "facebook_profile.json"
LOG_DIR = FACEBOOK_DIR / "logs"
DATA_DIR = FACEBOOK_DIR / "data"

# ==========================================
# SETUP LOGGING
# ==========================================
LOG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
RUN_ID = str(uuid.uuid4())[:8]

logger = logging.getLogger("FacebookProfileScraper")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(LOG_DIR / "facebook_profile_audit.log", mode="a", encoding="utf-8")
    fh.setLevel(logging.INFO)
    formatter = logging.Formatter(
        f"%(asctime)s | %(levelname)s | [{RUN_ID}] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fh.setFormatter(formatter)
    logger.addHandler(fh)

start_time = time.time()
logger.info("[EXECUTION] Facebook profile-monitor scraper started")

pipeline_logger = FacebookPipelineRunLogger("facebook_profile_scraper", "PROFILE")

try:
    # ==========================================
    # LOAD CONFIG
    # ==========================================
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)

    APIFY_TOKEN = config["APIFY"]["TOKEN"]
    ACTOR_ID = config["APIFY"]["ACTOR_ID"]
    client = ApifyClient(APIFY_TOKEN)

    platform = "Facebook"

    PROFILE_CFG = config["PROFILE"]
    MAX_POSTS = PROFILE_CFG["MAX_POSTS"]
    PROFILES_PER_RUN = PROFILE_CFG.get("PROFILES_PER_RUN", 1)
    OUTPUT_FILE = DATA_DIR / PROFILE_CFG["OUTPUT_FILE"]
    STATE_FILE = DATA_DIR / PROFILE_CFG["STATE_FILE"]

    enabled_profiles = _load_profiles()

    if not enabled_profiles:
        raise RuntimeError("No enabled profiles found in monitor_targets (facebook/profile).")

    pipeline_logger.set_items_loaded(min(PROFILES_PER_RUN, len(enabled_profiles)))

    # ==========================================
    # ROTATE PROFILES (state file, index into enabled_profiles)
    # ==========================================
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as state_f:
            state = json.load(state_f)
            current_index = state.get("last_index", 0)
    except (FileNotFoundError, json.JSONDecodeError):
        current_index = 0

    if current_index >= len(enabled_profiles):
        current_index = 0

    selected_profiles = []
    for i in range(min(PROFILES_PER_RUN, len(enabled_profiles))):
        selected_profiles.append(enabled_profiles[(current_index + i) % len(enabled_profiles)])

    # The rotation index is advanced after each profile that was actually processed (see the loop),
    # so profiles skipped by the time budget are picked up first in the next run.
    def _save_rotation(done_count):
        with open(STATE_FILE, "w", encoding="utf-8") as state_f:
            json.dump({"last_index": (current_index + done_count) % len(enabled_profiles)}, state_f)

    # The orchestrator kills this script after ~16 min and it used to write its output only at the very
    # end, so a run of 15 slow profiles lost everything (12/2026-12-03: every run "timed out" after
    # collecting - and paying for - all posts). Stop starting new profiles once the budget is used.
    TIME_BUDGET_S = int(os.getenv("FACEBOOK_PROFILE_TIME_BUDGET_SECONDS", "780"))   # 13 min

    logger.info(
        f"[CONFIG] Profiles={[p['name'] for p in selected_profiles]} | "
        f"StartIndex={current_index} | TotalEnabled={len(enabled_profiles)} | MaxPosts={MAX_POSTS}"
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
    missing_url = 0
    duplicate_posts = 0

    profiles_done = 0
    longest_profile_s = 0.0
    for profile in selected_profiles:
        elapsed = time.time() - start_time
        if profiles_done and elapsed + max(longest_profile_s * 1.3, 60) > TIME_BUDGET_S:
            logger.warning(
                f"[BUDGET] Stopping after {profiles_done}/{len(selected_profiles)} profiles "
                f"({elapsed:.0f}s of {TIME_BUDGET_S}s used); the rest go first in the next run."
            )
            break
        profile_started = time.time()
        profile_name = profile["name"]
        profile_url = profile["url"]

        print("\n================================")
        print("Scraping profile:", profile_name)
        print("================================")

        run_input = {
            "page_url": profile_url,
            "max_posts": MAX_POSTS,
        }

        try:
            logger.info(f"[API] Calling {ACTOR_ID} for profile={profile_name!r} ({profile_url})")
            run = client.actor(ACTOR_ID).call(run_input=run_input)
            dataset_id = run["defaultDatasetId"] if isinstance(run, dict) else run.default_dataset_id
            items = list(client.dataset(dataset_id).iterate_items())
        except Exception as e:
            pipeline_logger.increment_items_failed()
            friendly = pipeline_logger.log_error(e, f"Apify call failed for profile '{profile_name}'")
            logger.error(f"[ERROR] Apify call failed for profile '{profile_name}': {e}")
            traceback.print_exc()
            print(f"[ERROR] {friendly}")
            profiles_done += 1
            _save_rotation(profiles_done)
            continue

        pipeline_logger.record_actor_run(run, logger)
        pipeline_logger.increment_items_processed(1)
        total_collected += len(items)
        logger.info(f"[COLLECTION] Posts received from Apify={len(items)}")
        print(f"Collected {len(items)} posts")

        if len(items) >= MAX_POSTS:
            pipeline_logger.set_api_limit_hit(True)

        for post in items:
            url = post.get("url")

            if not url:
                missing_url += 1
                pipeline_logger.increment_rows_filtered(1)
                continue

            timestamp = post.get("timestamp")
            if timestamp:
                post_time = datetime.fromtimestamp(timestamp)
                post["posted_time"] = post_time.strftime("%Y-%m-%d %H:%M:%S")
            else:
                post["posted_time"] = None

            post["collected_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            post["Platform"] = platform

            if url not in existing_urls:
                all_new_unique_posts.append(post)
                existing_urls.add(url)
                author_name = post.get("author", {}).get("name") or "Unknown"
                logger.info(f"[SAVED] Author={author_name} | Profile={profile_name} | URL={url}")
            else:
                duplicate_posts += 1
                pipeline_logger.increment_duplicates(1)

        # Save after every profile so a kill/timeout never loses what was already collected.
        profiles_done += 1
        longest_profile_s = max(longest_profile_s, time.time() - profile_started)
        with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
            json.dump(old_data + all_new_unique_posts, f, ensure_ascii=False, indent=4)
        _save_rotation(profiles_done)

        # Human-like pacing between profile scrapes.
        time.sleep(2)

    pipeline_logger.set_rows_collected(total_collected)
    pipeline_logger.increment_rows_inserted(len(all_new_unique_posts))

    logger.info(
        f"[FILTER] MissingUrl={missing_url} | DuplicatePosts={duplicate_posts} | "
        f"SavedPosts={len(all_new_unique_posts)}"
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
    logger.info("[EXECUTION] Facebook profile-monitor scraper completed successfully")

    # failed if every keyword/profile failed, partial_success if some failed or a
    # limit was hit, success otherwise (see FacebookPipelineRunLogger.finish_run)
    pipeline_logger.finish_run()

except Exception as e:
    logger.exception(f"[EXECUTION] Facebook profile-monitor scraper failed: {type(e).__name__} - {e}")
    pipeline_logger.log_error(e)
    pipeline_logger.finish_failed(pipeline_logger.map_exception(e))
    raise
