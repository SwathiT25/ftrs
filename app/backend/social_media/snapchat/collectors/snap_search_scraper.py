import random
import time
import json
import math
import os
from datetime import datetime, UTC

from playwright.sync_api import sync_playwright
from .snap_extractor import (
    process_spotlight_url,
    save_results_jsonl,
    insert_metadata_rows,
    set_pipeline_logger
)
from concurrent.futures import (
    ThreadPoolExecutor,
    as_completed
)

from sqlalchemy import text

from snapchat.config.db import (
    engine,
    snap_spotlight_metadata_table
)


from pathlib import Path
from snapchat.utils.PipelineRunLogger import (
    PipelineRunLogger
)

PIPELINE_LOGGER = None

BASE_DIR = Path(__file__).resolve().parent.parent

KEYWORDS_FILE = (
    BASE_DIR
    / "config"
    / "snapchat_keywords.json"
)


KEYWORDS_PER_BATCH = 30

BATCH_STATE_FILE = BASE_DIR / "state" / "search_batch_state.json"


def ensure_state_dir():
    
    (BASE_DIR / "state").mkdir(
        parents=True,
        exist_ok=True
    )


def load_batch_state():

    ensure_state_dir()

    if not os.path.exists(
        BATCH_STATE_FILE
    ):

        state = {
            "current_batch": 0
        }

        with open(
            BATCH_STATE_FILE,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                state,
                f,
                indent=2
            )

        return state

    with open(
        BATCH_STATE_FILE,
        "r",
        encoding="utf-8"
    ) as f:

        return json.load(f)


def save_batch_state(state):

    ensure_state_dir()

    with open(
        BATCH_STATE_FILE,
        "w",
        encoding="utf-8"
    ) as f:

        json.dump(
            state,
            f,
            indent=2
        )

def advance_batch(
    current_batch,
    total_batches
):

    state = {
        "current_batch":
        (
            current_batch + 1
        )
        %
        total_batches
    }

    save_batch_state(
        state
    )


def get_keyword_batch(keywords):
    
    state = load_batch_state()

    current_batch = state.get(
        "current_batch",
        0
    )

    total_batches = max(
        1,
        math.ceil(
            len(keywords)
            /
            KEYWORDS_PER_BATCH
        )
    )

    start = (
        current_batch
        *
        KEYWORDS_PER_BATCH
    )

    end = (
        start
        +
        KEYWORDS_PER_BATCH
    )

    batch_keywords = (
        keywords[start:end]
    )

    if not batch_keywords:

        current_batch = 0

        start = 0

        end = KEYWORDS_PER_BATCH

        batch_keywords = (
            keywords[start:end]
        )

    print(
        f"Running batch "
        f"{current_batch + 1}"
        f"/{total_batches}"
    )

    print(
        f"Keywords in batch: "
        f"{len(batch_keywords)}"
    )

    print(
        f"Batch keywords: "
        f"{batch_keywords}"
    )

    return (
        current_batch,
        total_batches,
        batch_keywords
    )

def utc_now():
    return datetime.now(UTC)


def crawler_run_id():
    return datetime.now(UTC).strftime(
        "%Y%m%d_%H%M%S"
    )


def load_keywords():
    
    try:

        with open(
            KEYWORDS_FILE,
            "r",
            encoding="utf-8"
        ) as f:

            data = json.load(f)

        keywords = []

        for item in data.get(
            "keywords",
            []
        ):

            #
            # Backwards compatibility
            #

            if isinstance(
                item,
                str
            ):

                if item.strip():

                    keywords.append(
                        item.strip()
                    )

            elif isinstance(
                item,
                dict
            ):

                if item.get(
                    "enabled",
                    True
                ):

                    keyword = item.get(
                        "keyword",
                        ""
                    ).strip()

                    if keyword:

                        keywords.append(
                            keyword
                        )

        return keywords

    except Exception as e:

        print(f"Failed to load keyword configuration")

        if PIPELINE_LOGGER:

            PIPELINE_LOGGER.exception(
                e,
                friendly_message="Keyword configuration could not be loaded"
            )

        return []


    
def load_existing_urls_from_postgres():
    
    query = """
    SELECT spotlight_url
    FROM snap_spotlight_metadata
    """

    with engine.connect() as conn:

        rows = conn.execute(
            text(query)
        ).fetchall()

        if PIPELINE_LOGGER:
            
            PIPELINE_LOGGER.info(
                f"Loaded {len(rows)} existing Spotlight URLs from PostgreSQL."
            )

    return {
        row[0]
        for row in rows
    }


def scrape_search_term(
    page,
    search_term,
    existing_db_urls,
    seen_urls_run,
    max_scrolls=5
):

    print(
        f"\nSearching keyword: "
        f"{search_term}"
    )
    if PIPELINE_LOGGER:

        PIPELINE_LOGGER.log_keyword(
            search_term
        )

    try:

        page.goto(
            "https://www.snapchat.com/explore",
            wait_until="commit",
            timeout=30000
        )
        # print("Current URL:", page.url)

        # page.screenshot(
        #     path="snapchat_debug.png",
        #     full_page=True
        # )

        print(
            "Search elements:",
            page.get_by_placeholder("Search").count()
        )

        print(
            "Opened Snapchat Explore page."
        )

        time.sleep(
            random.uniform(4, 6)
        )

    except Exception as e:

        print(
            "Failed opening Snapchat:"
        )

        if PIPELINE_LOGGER:
        
            PIPELINE_LOGGER.exception(
                e,
                friendly_message="Failed to open Snapchat Explore",
                count_as_error=True
            )

        return []

    try:

        print(
            "Trying search interaction"
        )

        # search_box = page.get_by_placeholder(
        #     "Search"
        # ).nth(1)
        search_box = page.get_by_placeholder(
            "Search"
        ).first

        time.sleep(1)

        search_box.click()

        time.sleep(
            random.uniform(0.5, 1)
        )

        search_box.fill("")

        search_box.type(
            search_term,
            delay=random.randint(50, 100)
        )

        time.sleep(
            random.uniform(1, 2)
        )

        page.keyboard.press("Enter")

        print("Submitted search.")

        time.sleep(
            random.uniform(4, 6)
        )

    except Exception as e:

        if PIPELINE_LOGGER:

            print("Search failed.")

            PIPELINE_LOGGER.exception(
                e,
                friendly_message="Keyword search failed",
                count_as_error=False
            )
            PIPELINE_LOGGER.warning(
                f"Skipping keyword '{search_term}' because search interaction failed."
            )

        return []

    for i in range(max_scrolls):

        print(
            f"Scrolling "
            f"{i+1}/{max_scrolls}"
        )

        page.mouse.wheel(
            0,
            5000
        )

        time.sleep(
            random.uniform(1, 2)
        )

    anchors = page.locator("a").all()

    print(
        f"Anchor count: "
        f"{len(anchors)}"
    )

    results = []

    run_id = crawler_run_id()

    for a in anchors:

        try:

            href = a.get_attribute("href")

            if not href:
                continue

            if href.startswith("/"):

                href = (
                    "https://www.snapchat.com"
                    + href
                )

            href_lower = href.lower()

            if "/spotlight/" not in href_lower:
                continue

            if href in seen_urls_run:
                
                if PIPELINE_LOGGER:

                    PIPELINE_LOGGER.info(
                        f"Duplicate Spotlight URL in current run skipped: {href}"
                    )

                continue

            if href in existing_db_urls:

                print(
                    "Skipping duplicate DB URL"
                )
                if PIPELINE_LOGGER:
                    
                    PIPELINE_LOGGER.info(
                        f"Duplicate URL skipped: {href}"
                    )

                continue

            seen_urls_run.add(href)

            

            text_content = a.inner_text(
                timeout=500
            )

            text_content = " ".join(
                text_content.split()
            )

            row = {
                "crawler_run_id": run_id,
                "collected_at_utc": utc_now(),
                "search_term": search_term,
                "spotlight_url": href,
                "anchor_text": text_content
            }

            print(
                "\nFOUND NEW SPOTLIGHT RESULT"
            )

            results.append(row)

            if PIPELINE_LOGGER:
                
                PIPELINE_LOGGER.info(
                    f"Discovered Spotlight URL: {href}"
                )

        except Exception:
            pass

    return results


def run_search_scraper():

    global PIPELINE_LOGGER

    PIPELINE_LOGGER = PipelineRunLogger(
        pipeline_name="snapchat_keyword_monitor",
        item_type="SPOTLIGHT"
    )

    PIPELINE_LOGGER.start()
    set_pipeline_logger(
        PIPELINE_LOGGER
    )


    try:

        keywords = load_keywords()

        PIPELINE_LOGGER.log_section(
            "Pipeline Configuration"
        )

        PIPELINE_LOGGER.info(
            "Snapchat keyword pipeline started"
        )

        PIPELINE_LOGGER.info(
            f"Keyword file: {KEYWORDS_FILE}"
        )

        PIPELINE_LOGGER.info(
            f"Keywords loaded: {len(keywords)}"
        )

        PIPELINE_LOGGER.info(
            f"Keywords per batch: {KEYWORDS_PER_BATCH}"
        )

        PIPELINE_LOGGER.set_items_loaded(
            len(keywords)
        )
        
        if not keywords:
            
            raise Exception(
                "No enabled keywords found in snapchat_keywords.json"
            )

        (
            current_batch,
            total_batches,
            keywords
        ) = get_keyword_batch(
            keywords
        )
        existing_db_urls = (
            load_existing_urls_from_postgres()
        )
        seen_urls_this_run = set()

        all_rows = []

        print(
            f"Loaded "
            f"{len(existing_db_urls)} "
            f"existing URLs from DB."
        )

        search_start = time.perf_counter()

        PIPELINE_LOGGER.log_section(
            "Search Phase"
        )

        PIPELINE_LOGGER.info(
            "Launching Playwright"
        )

        with sync_playwright() as p:

            context = (
                p.chromium.launch_persistent_context(
                    user_data_dir=
                        BASE_DIR
                        / "profiles"
                        / "snapchat_001",
                    headless=True,  # change back to True after testing
                    locale="en-US"
                )
            )

            PIPELINE_LOGGER.info(
                "Persistent browser started."
            )

            page = context.new_page()

            PIPELINE_LOGGER.info(
                "Browser page created."
            )

            for keyword in keywords:

                try:

                    rows = scrape_search_term(
                        page=page,
                        search_term=keyword,
                        existing_db_urls=existing_db_urls,
                        seen_urls_run=seen_urls_this_run,
                        max_scrolls=5
                    )

                    

                    all_rows.extend(rows)

                    if PIPELINE_LOGGER:
                        
                        PIPELINE_LOGGER.info(
                            f"Keyword '{keyword}' produced {len(rows)} new Spotlight URLs."
                        )

                except Exception as e:

                    PIPELINE_LOGGER.exception(
                        e,
                        friendly_message=f"Keyword '{keyword}' failed",
                        count_as_error=False
                    )

                    continue

            context.close()

            PIPELINE_LOGGER.info(
                "Playwright browser closed."
            )

        print(
            f"\nCollected {len(all_rows)} Spotlight URLs."
        )
        print(
            "Search phase complete."
        )

        PIPELINE_LOGGER.info(
            f"Search phase completed with {len(all_rows)} Spotlight URLs."
        )

        search_duration = (
            time.perf_counter()
            -
            search_start
        )

        PIPELINE_LOGGER.set_search_duration(
            search_duration
        )

        PIPELINE_LOGGER.log_section(
            "Metadata Phase"
        )

        processing_start = time.perf_counter()

        MAX_WORKERS = 12

        with ThreadPoolExecutor(
            max_workers=MAX_WORKERS
        ) as executor:

            futures = [

                executor.submit(
                    process_spotlight_url,
                    row
                )

                for row in all_rows

            ]

            rows_to_save = []

            for future in as_completed(futures):

                try:

                    row = future.result()

                    if row:

                        rows_to_save.append(
                            row
                        )

                except Exception as e:

                    print(
                        f"Metadata worker failed: {e}"
                    )
                    PIPELINE_LOGGER.exception(
                        e,
                        friendly_message="Metadata worker failed",
                        count_as_error=False
                    )
                    PIPELINE_LOGGER.warning(
                        "One metadata worker failed. Continuing remaining workers."
                    )
            
        save_results_jsonl(
            rows_to_save
        )

        rows_inserted = insert_metadata_rows(
            rows_to_save
        )

        PIPELINE_LOGGER.info(
            f"Metadata phase completed for {len(rows_to_save)} Spotlight URLs."
        )

        processing_duration = (
            time.perf_counter()
            -
            processing_start
        )

        PIPELINE_LOGGER.set_processing_duration(
            processing_duration
        )

        PIPELINE_LOGGER.set_urls_discovered(
            len(all_rows)
        )

        PIPELINE_LOGGER.set_urls_fetched(
            len(rows_to_save)
        )

        PIPELINE_LOGGER.set_rows_collected(
            len(rows_to_save)
        )

        PIPELINE_LOGGER.increment_rows_inserted(
            rows_inserted
        )


        PIPELINE_LOGGER.set_items_processed(
            len(rows_to_save)
        )

        duplicates = (
            len(rows_to_save)
            -
            rows_inserted
        )

        PIPELINE_LOGGER.increment_duplicates(
            duplicates
        )

        print()

        print(
            f"Rows processed : {len(rows_to_save)}"
        )

        print(
            f"Rows inserted  : {rows_inserted}"
        )

        print(
            f"Duplicates     : {duplicates}"
        )

        advance_batch(
            current_batch,
            total_batches
        )

        if PIPELINE_LOGGER.error_count > 0:
            
            PIPELINE_LOGGER.finish_failed(
                f"Processed {len(keywords)} keywords with errors."
            )

        elif PIPELINE_LOGGER.warning_count > 0:

            PIPELINE_LOGGER.finish_partial_success(
                f"Processed {len(keywords)} keywords with warnings."
            )

        else:

            PIPELINE_LOGGER.finish_success(
                f"Processed {len(keywords)} keywords successfully."
            )

        return True

    except Exception as e:

        friendly = PIPELINE_LOGGER.exception(e)

        PIPELINE_LOGGER.finish_failed(
            friendly
        )

        print(
            f"SCRAPER FAILED: {e}"
        )

        return False


if __name__ == "__main__":

    run_search_scraper()
