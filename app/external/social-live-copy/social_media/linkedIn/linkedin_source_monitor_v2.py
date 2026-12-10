import json
import re
import sys
import time
import random
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

# social_media/ holds target_store.py (PostgreSQL monitor_targets reader)
_SOCIAL_MEDIA_ROOT = str(Path(__file__).resolve().parent.parent)
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
from target_store import load_target_rows

from linkedin_pipeline_v5 import (
    get_conn,
    normalize_url,
    extract_activity_urn,
    already_exists,
    fetch_url,
    extract_record,
    is_recent_enough,
    insert_record,
    write_jsonl,
)
from utils.PipelineRunLogger import PipelineRunLogger


PIPELINE_LOGGER = None

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR.parent / ".env")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

MAX_POSTS_PER_SOURCE = 10


def load_sources():
    """Enabled sources ({"id","name","url","enabled"}) from PostgreSQL
    public.monitor_targets (linkedin/source)."""
    sources = []
    for r in load_target_rows("linkedin", "source"):
        url = str(r.get("url") or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")) or " " in url:
            print(
                f"[WARN] Skipping invalid LinkedIn source target id={r.get('id')} "
                f"value={r.get('value')!r} url={url!r}"
            )
            continue
        sources.append({
            "id": (r.get("extra") or {}).get("src_id", r["id"]),
            "name": r["value"],
            "url": url,
            "enabled": True,
        })
    return sources


def fetch_company_page(url):
    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=30,
            allow_redirects=True
        )

        if response.status_code != 200:
            print(
                f"[SOURCE FETCH FAILED] "
                f"{url} "
                f"(status={response.status_code})"
            )
            PIPELINE_LOGGER.warning(
                f"Company page fetch failed ({response.status_code}): {url}"
            )
            return None

        return response.text

    except Exception as e:
        print(
            f"[SOURCE FETCH ERROR] "
            f"{url}: {e}"
        )
        PIPELINE_LOGGER.warning(
            f"Company page fetch exception: {url}"
        )

        PIPELINE_LOGGER.exception(
            e,
            friendly_message=type(e).__name__,
            count_as_error=False
        )
        return None


def extract_company_post_urls(html):
    """
    Extract LinkedIn post URLs from company page HTML.
    """

    if not html:
        return []

    urls = set()

    patterns = [
        r'https://www\.linkedin\.com/posts/[^\s"\']+',
        r'https:\/\/www\.linkedin\.com\/posts\/[^"]+'
    ]

    for pattern in patterns:

        matches = re.findall(
            pattern,
            html,
            flags=re.IGNORECASE
        )

        for url in matches:

            url = (
                url.replace("\\/", "/")
                .replace("&amp;", "&")
            )

            url = normalize_url(url)

            if "/posts/" in url:
                urls.add(url)

    return sorted(urls)


def build_item(source_name, post_url):
    """
    Create a fake search result object compatible
    with extract_record().

    Field names/shape mirror the dicts discover_urls() builds in
    linkedin_pipeline_v5.py (keyword, search_query, url, content_type,
    raw_search_title, raw_search_snippet) so downstream extract_record
    and write_jsonl see an identical item shape.
    """

    return {
        "keyword": f"SOURCE:{source_name}",
        "search_query": f"SOURCE:{source_name}",
        "url": post_url,
        "content_type": "post",
        "raw_search_title": None,
        "raw_search_snippet": None,
    }


def main():

    collected_dt = datetime.now(
        timezone.utc
    )

    global PIPELINE_LOGGER

    PIPELINE_LOGGER = PipelineRunLogger(
        pipeline_name="linkedin_source_monitor",
        item_type="POST"
    )

    PIPELINE_LOGGER.start()

    sources = load_sources()

    PIPELINE_LOGGER.info(
        f"Sources loaded: {len(sources)}"
    )

    PIPELINE_LOGGER.info(
        f"Max posts per source: {MAX_POSTS_PER_SOURCE}"
    )

    print("=" * 70)
    print("LinkedIn Source Monitor Started")
    print(f"Sources loaded: {len(sources)}")
    print("=" * 70)

    conn = get_conn()

    counters = {
        "sources": len(sources),
        "discovered": 0,
        "duplicates": 0,
        "fetched": 0,
        "inserted": 0,
        "too_old": 0,
        "login_pages": 0,
        "insert_conflicts": 0,
    }

    seen_in_run = set()

    processing_start = time.perf_counter()

    try:

        for source in sources:

            source_name = source["name"]
            source_url = source["url"]

            print(
                f"\n========== "
                f"SOURCE: {source_name} "
                f"=========="
            )
            PIPELINE_LOGGER.info(
                f"Processing source: {source_name}"
            )

            html = fetch_company_page(
                source_url
            )

            if not html:
                continue

            post_urls = (
                extract_company_post_urls(
                    html
                )
            )

            if MAX_POSTS_PER_SOURCE:
                post_urls = post_urls[
                    :MAX_POSTS_PER_SOURCE
                ]

            print(
                f"Discovered "
                f"{len(post_urls)} post URLs"
            )
            PIPELINE_LOGGER.info(
                f"{source_name}: discovered {len(post_urls)} post URLs"
            )

            for post_url in post_urls:

                counters["discovered"] += 1

                activity_urn = (
                    extract_activity_urn(
                        post_url
                    )
                )

                dedupe_key = (
                    activity_urn
                    if activity_urn
                    else post_url
                )

                if dedupe_key in seen_in_run:

                    counters["duplicates"] += 1

                    print(
                        f"Skipping run duplicate: "
                        f"{post_url}"
                    )
                    PIPELINE_LOGGER.info(
                        f"Run duplicate: {post_url}"
                    )

                    continue

                seen_in_run.add(
                    dedupe_key
                )

                # already_exists in linkedin_pipeline_v5.py takes (conn, url)
                # only -- activity_urn is no longer a stored column.
                if already_exists(
                    conn,
                    post_url
                ):

                    counters["duplicates"] += 1

                    print(
                        f"Already exists: "
                        f"{post_url}"
                    )
                    PIPELINE_LOGGER.info(
                        f"Database duplicate: {post_url}"
                    )

                    continue

                print(
                    f"Fetching post: "
                    f"{post_url}"
                )

                page = fetch_url(
                    post_url
                )

                counters["fetched"] += 1

                item = build_item(
                    source_name,
                    post_url
                )

                # extract_record returns a single record dict, or a
                # falsy value (None) on a login/invalid page.
                record = extract_record(
                    page,
                    item,
                    collected_dt
                )

                if not record:

                    counters["login_pages"] += 1

                    print(
                        f"Invalid record: "
                        f"{post_url}"
                    )
                    PIPELINE_LOGGER.info(
                        f"Invalid record: {post_url}"
                    )

                    continue

                keep_record, reason = (
                    is_recent_enough(
                        record,
                        collected_dt
                    )
                )

                if not keep_record:

                    counters["too_old"] += 1

                    print(
                        f"Skipping "
                        f"({reason}): "
                        f"{post_url}"
                    )

                    continue

                affected = insert_record(
                    conn,
                    record
                )

                if affected:

                    counters["inserted"] += 1

                    # Mirror the main pipeline: write JSONL only after a
                    # successful (non-conflicting) insert.
                    write_jsonl(record)

                    print(
                        f"Inserted: "
                        f"{post_url}"
                    )

                else:

                    counters["insert_conflicts"] += 1

                    print(
                        f"DB conflict: "
                        f"{post_url}"
                    )

                time.sleep(
                    random.uniform(
                        2,
                        4
                    )
                )
        PIPELINE_LOGGER.items_loaded = len(sources)
        PIPELINE_LOGGER.items_processed = counters["discovered"]

        PIPELINE_LOGGER.rows_inserted = counters["inserted"]

        PIPELINE_LOGGER.duplicates_skipped = counters["duplicates"]

        PIPELINE_LOGGER.urls_discovered = counters["discovered"]
        PIPELINE_LOGGER.urls_fetched = counters["fetched"]

        PIPELINE_LOGGER.login_pages = counters["login_pages"]

        PIPELINE_LOGGER.too_old = counters["too_old"]

        PIPELINE_LOGGER.insert_conflicts = counters["insert_conflicts"]

        PIPELINE_LOGGER.processing_duration_seconds = (
            time.perf_counter() - processing_start
        )

        PIPELINE_LOGGER.average_fetch_seconds = (
            PIPELINE_LOGGER.processing_duration_seconds /
            max(counters["fetched"], 1)
        )

        PIPELINE_LOGGER.info(
            f"Sources processed: {counters['sources']}"
        )

        PIPELINE_LOGGER.info(
            f"URLs discovered: {counters['discovered']}"
        )

        PIPELINE_LOGGER.info(
            f"Fetched pages: {counters['fetched']}"
        )

        PIPELINE_LOGGER.info(
            f"Duplicates: {counters['duplicates']}"
        )

        PIPELINE_LOGGER.info(
            f"Too old: {counters['too_old']}"
        )

        PIPELINE_LOGGER.info(
            f"Login pages: {counters['login_pages']}"
        )

        PIPELINE_LOGGER.info(
            f"Insert conflicts: {counters['insert_conflicts']}"
        )

        PIPELINE_LOGGER.info(
            f"Inserted: {counters['inserted']}"
        )

        PIPELINE_LOGGER.finish_success(
            f"Processed {len(sources)} LinkedIn sources successfully."
        )

    except Exception as e:

        PIPELINE_LOGGER.exception(e)

        PIPELINE_LOGGER.finish_failed(
            str(e)
        )

        raise

    finally:

        conn.close()


    print("\n" + "=" * 70)
    print("SOURCE MONITOR SUMMARY")
    print("=" * 70)

    print(
        f"Sources processed         : {counters['sources']}"
    )

    print(
        f"URLs discovered           : {counters['discovered']}"
    )

    print(
        f"Fetched pages             : {counters['fetched']}"
    )

    print(
        f"Duplicates                : {counters['duplicates']}"
    )

    print(
        f"Too old                   : {counters['too_old']}"
    )

    print(
        f"Login pages               : {counters['login_pages']}"
    )

    print(
        f"Insert conflicts          : {counters['insert_conflicts']}"
    )

    print(
        f"Inserted                  : {counters['inserted']}"
    )


if __name__ == "__main__":
    main()