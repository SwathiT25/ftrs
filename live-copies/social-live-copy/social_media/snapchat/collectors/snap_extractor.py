import random
import threading
import re
import time

import json
import requests
from requests.adapters import HTTPAdapter
from datetime import datetime, UTC
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from langdetect import detect


from sqlalchemy import text

from sqlalchemy.dialects.postgresql import insert


from snapchat.config.db import (
    engine,
    snapchat_posts
)


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

SESSION = requests.Session()

adapter = HTTPAdapter(
    pool_connections=16,
    pool_maxsize=16,
)

SESSION.mount(
    "https://",
    adapter
)

SESSION.mount(
    "http://",
    adapter
)

SESSION.headers.update(HEADERS)


TOP_COMMENT_LIMIT = 20

BASE_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = (
    BASE_DIR
    / "output"
)

OUTPUT_DIR.mkdir(
    exist_ok=True
)
jsonl_lock = threading.Lock()

PIPELINE_LOGGER = None


def set_pipeline_logger(logger):

    global PIPELINE_LOGGER

    PIPELINE_LOGGER = logger


def utc_now():
    return datetime.now(UTC)


def save_results_jsonl(records):
    
    if not records:
        return None

    month = utc_now().strftime(
        "%Y_%m"
    )

    output_file = (
        OUTPUT_DIR
        / f"snapchat_results_{month}.jsonl"
    )

    try:

        with jsonl_lock:

            with open(
                output_file,
                "a",
                encoding="utf-8"
            ) as f:

                for row in records:

                    f.write(
                        json.dumps(
                            row,
                            ensure_ascii=False,
                            default=str
                        )
                    )

                    f.write("\n")

        if PIPELINE_LOGGER:
            
            PIPELINE_LOGGER.info(
                f"Saved {len(records)} records to {output_file.name}"
            )

        return output_file
    
    except Exception as e:

        if PIPELINE_LOGGER:

            PIPELINE_LOGGER.exception(
                e,
                friendly_message="JSONL output failed"
            )

        raise


def fetch_spotlight_html(url):
    
    response = SESSION.get(
        url,
        timeout=30,
        allow_redirects=True,
    )

    response.raise_for_status()

    return response.text



def safe_int(value):
    if value in (None, ""):
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        return None
    

def extract_json_ld_data(html):
    
    result = {

        "creator_url": None,
        "posted_at": None,

        "views": None,
        "likes": None,
        "comments_count": None,
        "shares": None,

        "top_comments": []

    }

    try:

        soup = BeautifulSoup(
            html,
            "lxml"
        )

        scripts = soup.find_all(
            "script",
            attrs={
                "type":
                "application/ld+json"
            }
        )

        for script in scripts:

            try:

                if not script.string:
                    continue

                data = json.loads(
                    script.string
                )

                # Snapchat serves JSON-LD in two shapes: one block with an
                # "@graph" list (/p/<uuid>/spotlight pages) or one separate
                # top-level object per block (/@user/spotlight pages).
                # Reading only "@graph" silently dropped every @user page.
                if isinstance(data, dict) and "@graph" in data:
                    graph = data["@graph"]
                elif isinstance(data, dict):
                    graph = [data]
                else:
                    graph = data

                if not isinstance(
                    graph,
                    list
                ):
                    continue

                for item in graph:

                    if not isinstance(item, dict):
                        continue

                    #
                    # SocialMediaPosting
                    #

                    if (
                        item.get("@type")
                        ==
                        "SocialMediaPosting"
                    ):

                        author = item.get(
                            "author",
                            {}
                        )

                        result[
                            "creator_url"
                        ] = author.get(
                            "url"
                        )

                        result[
                            "posted_at"
                        ] = item.get(
                            "datePublished"
                        )

                        result[
                            "comments_count"
                        ] = item.get(
                            "commentCount"
                        )

                        comments = item.get(
                            "comment",
                            []
                        )

                        
                        result[
                            "top_comments"
                        ] = extract_comments_from_jsonld(
                            comments[:TOP_COMMENT_LIMIT]
                        )

                    #
                    # VideoObject
                    #

                    elif (
                        item.get("@type")
                        ==
                        "VideoObject"
                    ):
                        stats = item.get(
                            "interactionStatistic",
                            []
                        )


                        for stat in item.get(
                            "interactionStatistic",
                            []
                        ):

                            action = (
                                stat.get(
                                    "interactionType",
                                    {}
                                ).get(
                                    "@type"
                                )
                            )

                            count = stat.get(
                                "userInteractionCount"
                            )

                            if (
                                action
                                ==
                                "WatchAction"
                            ):

                                result[
                                    "views"
                                ] = safe_int(count)

                            elif (
                                action
                                ==
                                "LikeAction"
                            ):

                                result[
                                    "likes"
                                ] = safe_int(count)

                            elif (
                                action
                                ==
                                "CommentAction"
                            ):

                                result[
                                    "comments_count"
                                ] = safe_int(count)

                            elif (
                                action
                                ==
                                "ShareAction"
                            ):

                                result[
                                    "shares"
                                ] = safe_int(count)

            except Exception:
                continue

    except Exception as e:

        if PIPELINE_LOGGER:

            PIPELINE_LOGGER.exception(
                e,
                friendly_message="JSON-LD parsing failed",
                count_as_error=False
            )
            PIPELINE_LOGGER.warning(
                "Continuing with empty metadata."
            )

    return result



def extract_comments_from_jsonld(
    comments_data
):

    comments = []

    for comment in comments_data:

        comment_likes = None

        interaction = comment.get(
            "interactionStatistic"
        )

        if isinstance(
            interaction,
            dict
        ):

            comment_likes = interaction.get(
                "userInteractionCount"
            )

        comments.append({

            "author":
                comment.get(
                    "author",
                    {}
                ).get(
                    "name"
                ),

            "text":
                comment.get(
                    "text"
                ),

            "published_at":
                comment.get(
                    "datePublished"
                ),

            "likes":
                comment_likes,

            "reply_count":
                comment.get(
                    "commentCount",
                    0
                ),

            "reply_id":
                comment.get(
                    "identifier",
                    {}
                ).get(
                    "value"
                )

        })
    comments.sort(
        key=lambda x: (
            x["likes"]
            if x["likes"] is not None
            else -1
        ),
        reverse=True
    )

    return comments





def extract_hashtags(text_content):

    if not text_content:
        return []

    return re.findall(
        r"#(\w+)",
        text_content
    )


def extract_native_text(text_content):

    native_parts = re.findall(
        r'[\u0900-\u097F'
        r'\u0B80-\u0BFF'
        r'\u0C00-\u0C7F'
        r'\u0A00-\u0A7F]+',
        text_content
    )

    return " ".join(native_parts)


def detect_language(text_content):

    if not text_content:
        return "unknown"

    native_text = extract_native_text(text_content)

    candidate = native_text if native_text else text_content

    if len(candidate.strip()) < 3:
        return "unknown"

    try:
        return detect(candidate)

    except:
        return "unknown"




def insert_metadata_row(row):

    with engine.begin() as conn:

        stmt = insert(
            snapchat_posts
        ).values(row)

        stmt = stmt.on_conflict_do_nothing(
            index_elements=["spotlight_url"]
        )

        result = conn.execute(stmt)

        return result.rowcount



def insert_metadata_rows(rows):
    
    if not rows:
        return 0

    stmt = insert(
        snapchat_posts
    ).values(rows)

    stmt = stmt.on_conflict_do_nothing(
        index_elements=[
            "spotlight_url"
        ]
    )

    with engine.begin() as conn:

        try:

            result = conn.execute(stmt)

            if PIPELINE_LOGGER:
                
                PIPELINE_LOGGER.info(
                    f"Batch inserted {result.rowcount} Spotlight records."
                )

        except Exception as e:

            if PIPELINE_LOGGER:

                PIPELINE_LOGGER.exception(
                    e,
                    friendly_message="Batch insert failed"
                )

            raise

    return result.rowcount



def scrape_spotlight_page(
    url,
    search_term,
    crawler_run_id,
    collected_at_utc
):

    url = url.split("?")[0].strip().rstrip("/")


    print(
        f"\nFetching Spotlight page:\n"
        f"{url}"
    )
    if PIPELINE_LOGGER:
        
        PIPELINE_LOGGER.info(
            f"Fetching Spotlight page: {url}"
        )

    try:

        html = fetch_spotlight_html(url)

    except Exception as e:
        if PIPELINE_LOGGER:
            print(
                f"Failed fetching {url}: {e}"
            )
        
            PIPELINE_LOGGER.exception(
                e,
                friendly_message="Spotlight page fetch failed",
                count_as_error=False
            )
            PIPELINE_LOGGER.warning(
                f"Skipping Spotlight URL: {url}"
            )

        return None

        

 
    metadata = extract_json_ld_data(html)

    if PIPELINE_LOGGER and not metadata["creator_url"]:
        
        PIPELINE_LOGGER.warning(
            f"Creator missing in JSON-LD. Falling back to URL for {url}"
        )

    creator = metadata["creator_url"]
    posted_at = metadata["posted_at"]

    if not creator:
        
        match = re.search(
            r"/@([^/]+)/spotlight/",
            url,
            re.IGNORECASE
        )

        if match:

            creator = (
                f"https://www.snapchat.com/@"
                f"{match.group(1)}"
            )  


    soup = BeautifulSoup(
        html,
        "lxml"
    )

    title = (
        (soup.title.string or "").strip()
        if soup.title
        else ""
    )

    meta_description = ""

    desc_tag = soup.find(
        "meta",
        attrs={"name": "description"}
    )

    if desc_tag:
        meta_description = desc_tag.get(
            "content",
            ""
        ).strip()

    hashtags = extract_hashtags(meta_description)

    detected_language = detect_language(
        title + " " + meta_description
    )

    views = metadata["views"]

    likes = metadata["likes"]

    comments = metadata["comments_count"]

    shares = metadata["shares"]

    if posted_at:
        
        try:

            posted_at = (
                datetime.fromisoformat(
                    posted_at.replace(
                        "Z",
                        "+00:00"
                    )
                ).date()
            )

        except Exception as e:

            posted_at = None

            if PIPELINE_LOGGER:

                PIPELINE_LOGGER.warning(
                    f"Unable to parse posted_at for {url}"
                )
  

    row = {
        "spotlight_url": url,

        "platform": "snapchat",
        "search_term": search_term,
        "crawler_run_id": crawler_run_id,
        "collected_at_utc": collected_at_utc,

        "title": title,
        "caption": meta_description,
        "language": detected_language,

        "creator": creator,
        "posted_at": posted_at,

        "hashtags": ",".join(hashtags),

        "view_count": views,

        "likes": likes,

        "comments": comments,

        "shares": shares,

        "embedded_comments": len(metadata["top_comments"]),

        "top_comments": metadata["top_comments"],

        "scraped_at_utc": utc_now()
    }

    if PIPELINE_LOGGER:

        PIPELINE_LOGGER.info(
            f"Metadata extracted | "
            f"Views={views}, "
            f"Likes={likes}, "
            f"Comments={comments}, "
            f"Shares={shares}"
        )

    return row



def process_spotlight_url(
    row_data
):

    try:

        row = scrape_spotlight_page(
            url=row_data["spotlight_url"],
            search_term=row_data["search_term"],
            crawler_run_id=row_data["crawler_run_id"],
            collected_at_utc=row_data["collected_at_utc"]
        )

        if not row:
            return
        
        if PIPELINE_LOGGER:
            
            PIPELINE_LOGGER.info(
                f"Processed Spotlight URL: {row['spotlight_url']}"
            )

        return row
    

    except Exception as e:

        if PIPELINE_LOGGER:

            # Name the URL that failed: the error summary only keeps the
            # exception type, so without this the log has no way to say
            # which page was skipped.
            PIPELINE_LOGGER.logger.error(
                f"Failed to process Spotlight URL: {row_data.get('spotlight_url')}"
            )

            PIPELINE_LOGGER.exception(e)

        return None




if __name__ == "__main__":

    pass