import json
import re
import time
import random
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

from linkedin_pipeline import (
    get_conn,
    normalize_url,
    extract_activity_urn,
    already_exists,
    fetch_url,
    extract_record,
    is_recent_enough,
    insert_record,
)

load_dotenv()

CONFIG_FILE = "config/linkedin_sources.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

MAX_POSTS_PER_SOURCE = 10


def load_sources():
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    return data.get("sources", [])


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
            return None

        return response.text

    except Exception as e:
        print(
            f"[SOURCE FETCH ERROR] "
            f"{url}: {e}"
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
    """

    return {
        "keyword": f"SOURCE:{source_name}",
        "url": post_url,
        "content_type": "post",
        "raw_search_title": None,
        "raw_search_snippet": None,
    }


def main():

    collected_dt = datetime.now(
        timezone.utc
    )

    sources = load_sources()

    print("=" * 70)
    print("LinkedIn Source Monitor Started")
    print(f"Sources loaded: {len(sources)}")
    print("=" * 70)

    conn = get_conn()

    inserted_count = 0
    skipped_count = 0
    discovered_count = 0
    fetched_count = 0

    seen_in_run = set()

    try:

        for source in sources:

            source_name = source["name"]
            source_url = source["url"]

            print(
                f"\n========== "
                f"SOURCE: {source_name} "
                f"=========="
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

            for post_url in post_urls:

                discovered_count += 1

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

                    skipped_count += 1

                    print(
                        f"Skipping run duplicate: "
                        f"{post_url}"
                    )

                    continue

                seen_in_run.add(
                    dedupe_key
                )

                if already_exists(
                    conn,
                    post_url,
                    activity_urn
                ):

                    skipped_count += 1

                    print(
                        f"Already exists: "
                        f"{post_url}"
                    )

                    continue

                print(
                    f"Fetching post: "
                    f"{post_url}"
                )

                page = fetch_url(
                    post_url
                )

                fetched_count += 1

                item = build_item(
                    source_name,
                    post_url
                )

                record = extract_record(
                    page,
                    item,
                    collected_dt
                )

                if not record:

                    skipped_count += 1

                    print(
                        f"Invalid record: "
                        f"{post_url}"
                    )

                    continue

                keep_record, reason = (
                    is_recent_enough(
                        record,
                        collected_dt
                    )
                )

                if not keep_record:

                    skipped_count += 1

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

                    inserted_count += 1

                    print(
                        f"Inserted: "
                        f"{post_url}"
                    )

                else:

                    skipped_count += 1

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

    finally:
        conn.close()

    print("\n" + "=" * 70)
    print("SOURCE MONITOR COMPLETE")
    print("=" * 70)

    print(
        f"Discovered URLs: "
        f"{discovered_count}"
    )

    print(
        f"Fetched posts: "
        f"{fetched_count}"
    )

    print(
        f"Inserted records: "
        f"{inserted_count}"
    )

    print(
        f"Skipped records: "
        f"{skipped_count}"
    )


if __name__ == "__main__":
    main()