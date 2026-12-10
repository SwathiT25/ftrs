import os
import re
import json
import math
import time
import random
import logging
import threading
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from requests.adapters import HTTPAdapter
from pathlib import Path
from datetime import datetime, timezone, timedelta
from dateutil.relativedelta import relativedelta
from urllib.parse import quote_plus

import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from youtube.utils.PipelineRunLogger import PipelineRunLogger

PIPELINE_LOGGER = None
PIPELINE_RECOVERABLE_ERRORS = 0
PIPELINE_SUCCESSFUL_ITEMS = 0


BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR.parent / ".env")

DB_HOST = os.getenv("YOUTUBE_DB_HOST")
DB_PORT = os.getenv("YOUTUBE_DB_PORT")
DB_NAME = os.getenv("YOUTUBE_DB_NAME")
DB_USER = os.getenv("YOUTUBE_DB_USER")
DB_PASSWORD = os.getenv("YOUTUBE_DB_PASSWORD")

DATABASE_URL = (
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True
)

PROCESSED_VIDEOS_FILE = (
    BASE_DIR / "logs" / "processed_keyword_videos.json"
)


LOOKBACK_HOURS = 24
MAX_SEARCH_RESULTS_PER_KEYWORD = 10
MAX_VIDEOS_PER_KEYWORD_TO_COMMENT = 5
MAX_REPLIES_PER_COMMENT = 10
COMMENTS_PER_VIDEO = 100
MIN_RELEVANCE_SCORE_TO_FETCH = 2
FETCH_REPLIES = True
KEYWORDS_PER_RUN = 8
DEBUG = False

KEYWORD_WORKERS = 8

HTTP_POOL_SIZE = (
    KEYWORD_WORKERS * 4
)

DB_BATCH_SIZE = 500

HTTP_TIMEOUT = 30

METADATA_SLEEP_RANGE = (2, 6)

COMMENT_SLEEP_RANGE = (1, 3)

KEYWORDS_FILE = BASE_DIR / "config" / "youtube_keywords.json"
STATE_FILE = BASE_DIR / "logs" / "hybrid_youtube_batch_state.json"
OUTPUT_DIR = BASE_DIR / "output"

COMMENTS_TABLE = "youtube_monitoring_data"
VIDEOS_TABLE = "youtube_video_metadata"

OUTPUT_DIR.mkdir(
    exist_ok=True
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/137.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9"
}

session = requests.Session()
session.headers.update(HEADERS)

http_adapter = requests.adapters.HTTPAdapter(
    pool_connections=HTTP_POOL_SIZE,
    pool_maxsize=HTTP_POOL_SIZE,
    max_retries=0,
    pool_block=True
)

session.mount(
    "https://",
    http_adapter
)

session.mount(
    "http://",
    http_adapter
)

print("Initializing YouTube session...")

try:

    home = session.get(
        "https://www.youtube.com",
        timeout=HTTP_TIMEOUT
    )

    print(
        "Home status:",
        home.status_code
    )

except Exception as e:

    logging.exception(
        f"HOME REQUEST FAILED | {e}"
    )

#
# Thread synchronization primitives
# (Used beginning in Phase 2)
#

processed_videos_lock = threading.Lock()

records_lock = threading.Lock()

videos_lock = threading.Lock()

jsonl_lock = threading.Lock()


def utc_now():
    return datetime.now(timezone.utc)


def debug_print(*args, **kwargs):
    if DEBUG:
        print(*args, **kwargs)



def log_exception(
    exception,
    friendly_message=None
):
    """
    Send exceptions to the PipelineRunLogger if available.
    Fall back to the standard logger during startup.
    """

    global PIPELINE_RECOVERABLE_ERRORS

    PIPELINE_RECOVERABLE_ERRORS += 1

    try:

        if PIPELINE_LOGGER is not None:

            PIPELINE_LOGGER.exception(
                exception,
                friendly_message
            )

        else:

            logging.exception(exception)

    except Exception:

        logging.exception(exception)


def safe_int(value):
    try:
        return int(str(value).replace(",", ""))
    except Exception:
        return 0


def parse_youtube_datetime(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None


def load_keywords():
    
    try:

        with open(
            KEYWORDS_FILE,
            "r",
            encoding="utf-8"
        ) as f:

            data = json.load(f)

        keywords = []

        for item in data.get("keywords", []):

            #
            # Backwards compatibility
            #

            if isinstance(item, str):

                if item.strip():

                    keywords.append(item.strip())

            elif isinstance(item, dict):

                if item.get("enabled", True):

                    keyword = item.get("keyword", "").strip()

                    if keyword:

                        keywords.append(keyword)

        return keywords

    except Exception as e:

        log_exception(
            e,
            "Failed to load keyword configuration"
        )

        return []
    

def load_batch_state():
    
    if not STATE_FILE.exists():
        return {"start_index": 0}

    try:

        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as f:

            return json.load(f)

    except Exception as e:

        log_exception(
            e,
            "Failed to load batch state"
        )

        return {"start_index": 0}
    

def load_processed_videos():
    
    if not PROCESSED_VIDEOS_FILE.exists():
        return {}

    try:

        with open(
            PROCESSED_VIDEOS_FILE,
            "r",
            encoding="utf-8"
        ) as f:

            return json.load(f)

    except Exception as e:

        log_exception(
            e,
            "Failed to load processed video state"
        )

        return {}


def save_processed_videos(data):
    
    try:

        with open(
            PROCESSED_VIDEOS_FILE,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                data,
                f,
                indent=2
            )

    except Exception as e:

        log_exception(
            e,
            "Failed to save processed video state"
        )



def save_batch_state(start_index):
    
    try:

        with open(
            STATE_FILE,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                {"start_index": start_index},
                f,
                indent=2
            )

    except Exception as e:

        log_exception(
            e,
            "Failed to save batch state"
        )


def create_keyword_executor():
    return ThreadPoolExecutor(
        max_workers=KEYWORD_WORKERS,
        thread_name_prefix="keyword-worker"
    )


def get_current_keyword_batch():
    keywords = load_keywords()
    state = load_batch_state()
    start = state.get("start_index", 0)

    end = min(start + KEYWORDS_PER_RUN, len(keywords))
    batch = keywords[start:end]

    next_start = 0 if end >= len(keywords) else end
    save_batch_state(next_start)

    return start, batch


def extract_json(html, variable_name):
    start = html.find(variable_name)
    if start == -1:
        return None

    start = html.find("{", start)
    if start == -1:
        return None

    depth = 0
    for i in range(start, len(html)):
        ch = html[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:

                    return json.loads(
                        html[start:i + 1]
                    )

                except Exception as e:

                    log_exception(
                        e,
                        "Failed to parse embedded YouTube JSON"
                    )

                    return None
    return None


def extract_reply_tokens(data):
    
    tokens = []

    for item in find_key(
        data,
        "continuationItemRenderer"
    ):

        try:

            token = (
                item["continuationEndpoint"]
                ["continuationCommand"]
                ["token"]
            )

            tokens.append(token)

        except Exception:
            pass

    return tokens



def find_key(obj, target):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == target:
                yield v
            yield from find_key(v, target)
    elif isinstance(obj, list):
        for item in obj:
            yield from find_key(item, target)


def search_youtube(keyword):
    try:

        url = f"https://www.youtube.com/results?search_query={quote_plus(keyword)}"

        r = session.get(url, timeout=HTTP_TIMEOUT)

        data = extract_json(r.text, "ytInitialData")
        if not data:
            return []

        renderers = list(find_key(data, "videoRenderer"))

        results = []

        for vr in renderers:
            try:
                video_id = vr.get("videoId")

                title_runs = vr.get("title", {}).get("runs", [])
                title = title_runs[0]["text"] if title_runs else ""

                owner_runs = (
                    vr.get("ownerText", {})
                    .get("runs", [])
                )

                channel = owner_runs[0]["text"] if owner_runs else ""

                if video_id:
                    results.append({
                        "video_id": video_id,
                        "title": title,
                        "channel": channel
                    })

            except Exception:
                pass

        dedup = {}
        for item in results:
            dedup[item["video_id"]] = item

        return list(dedup.values())[:MAX_SEARCH_RESULTS_PER_KEYWORD]
    
    except Exception as e:

        log_exception(
            e,
            "Failed to search YouTube"
        )

        return []
    


def parse_compact_number(text):
    
    if not text:
        return None

    text = text.upper().strip()

    multiplier = 1

    if text.endswith("K"):
        multiplier = 1000
        text = text[:-1]

    elif text.endswith("M"):
        multiplier = 1000000
        text = text[:-1]

    elif text.endswith("B"):
        multiplier = 1000000000
        text = text[:-1]

    return int(float(text) * multiplier)



def fetch_watch_metadata(video_id):

    try:
        
        url = f"https://www.youtube.com/watch?v={video_id}"


        r = session.get(
            url,
            timeout=HTTP_TIMEOUT
        )

        html = r.text

        if "unusual traffic" in html.lower():
            print("BLOCKED: unusual traffic")

        if "captcha-form" in html.lower():
            print("BLOCKED: captcha")

        player = extract_json(
            html,
            "ytInitialPlayerResponse"
        )

        initial = extract_json(
            html,
            "ytInitialData"
        )

    
        comment_count = None

        for endpoint in initial.get(
            "engagementPanels",
            []
        ):
            try:

                header = (
                    endpoint["engagementPanelSectionListRenderer"]
                    ["header"]
                    ["engagementPanelTitleHeaderRenderer"]
                )

                runs = (
                    header["contextualInfo"]["runs"]
                )

                text = "".join(
                    r["text"]
                    for r in runs
                ).strip()

                comment_count = parse_compact_number(text)

                break

            except Exception:
                pass

        if not player:
            
            if DEBUG:

                with open(
                    f"failed_{video_id}.html",
                    "w",
                    encoding="utf-8"
                ) as f:
                    f.write(html)

            return None


        vd = player.get(
            "videoDetails",
            {}
        )

        micro = (
            player
            .get("microformat", {})
            .get(
                "playerMicroformatRenderer",
                {}
            )
        )


        return {
            "video_id": video_id,
            "video_title": vd.get("title"),
            "video_description": vd.get(
                "shortDescription",
                ""
            ),
            "video_published_at": micro.get(
                "publishDate"
            ),
            "channel_name": vd.get("author"),
            "channel_id": vd.get("channelId"),
            "tags": vd.get(
                "keywords",
                []
            ),
            "view_count": safe_int(
                vd.get("viewCount")
            ),
            "like_count": safe_int(
                micro.get("likeCount")
            ),

            "comment_count":
                comment_count,

            "video_url": url,
            "_initial_data": initial,
            "_html": html
        }
    except requests.exceptions.ContentDecodingError as e:

        log_exception(
            e,
            "Failed to decode YouTube watch page response"
        )

        return None


    except MemoryError as e:

        log_exception(
            e,
            "Ran out of memory while processing watch page"
        )

        return None


    except requests.RequestException as e:

        log_exception(
            e,
            "Failed to fetch watch page"
        )

        return None


    except Exception as e:

        log_exception(
            e,
            "Failed to fetch watch page"
        )

        return None


def filter_recent_videos(videos):
    
    cutoff = utc_now() - timedelta(hours=LOOKBACK_HOURS)

    out = []

    for v in videos:

        published = v.get("video_published_at")

        dt = parse_youtube_datetime(published)


        if dt and dt >= cutoff:
            out.append(v)

    return out


def relevance_score(video):
    text = " ".join([
        video.get("video_title") or "",
        video.get("video_description") or "",
        " ".join(video.get("tags") or [])
    ]).lower()

    terms = [
        "border","army","military","china","pakistan","war",
        "terror","attack","riot","security","defence","defense"
    ]

    return sum(1 for t in terms if t in text)


def freshness_score(video):
    dt = parse_youtube_datetime(
        str(video.get("video_published_at")) + "T00:00:00+00:00"
    )

    if not dt:
        return 0

    age = max((utc_now() - dt).total_seconds()/3600, 0)

    if age <= 3: return 10
    if age <= 6: return 8
    if age <= 12: return 6
    if age <= 24: return 4
    return 0


def rank_videos(videos):
    ranked = []

    for v in videos:
        rel = relevance_score(v)

        score = (
            rel * 5
            + min(math.log10(v.get("view_count",0)+1),6)
            + freshness_score(v)
        )

        v["ranking_score"] = round(score,2)
        v["relevance_score"] = rel
        ranked.append(v)

    ranked.sort(
        key=lambda x: x["ranking_score"],
        reverse=True
    )
    return ranked


def extract_continuation(initial_data):
    
    for item in find_key(
        initial_data,
        "continuationItemRenderer"
    ):

        try:

            token = (
                item["continuationEndpoint"]
                ["continuationCommand"]
                ["token"]
            )

            request_type = (
                item["continuationEndpoint"]
                ["continuationCommand"]
                .get("request")
            )

            if request_type == (
                "CONTINUATION_REQUEST_TYPE_WATCH_NEXT"
            ):
                return token

        except Exception:
            pass

    return None


def extract_comment_likes(toolbar):
    
    count = (
        toolbar.get(
            "likeCountNotliked",
            ""
        )
        .strip()
    )

    if count:
        return safe_int(count)

    a11y = toolbar.get(
        "likeCountA11y",
        ""
    )

    if a11y:

        text = a11y.replace(
            "likes",
            ""
        ).replace(
            "like",
            ""
        ).strip()

        return parse_compact_number(text)

    return 0



def estimate_comment_date(relative_text):

    if not relative_text:
        return None

    now = utc_now()

    text = relative_text.lower().strip()

    if text == "just now":
        return now.isoformat()

    match = re.search(r"(\d+)", text)

    if not match:
        return None

    n = int(match.group(1))

    if "minute" in text or "min" in text:

        return (
            now - relativedelta(minutes=n)
        ).isoformat()

    if "hour" in text or "hr" in text:

        return (
            now - relativedelta(hours=n)
        ).isoformat()

    if "day" in text:

        return (
            now - relativedelta(days=n)
        ).isoformat()

    if "week" in text:

        return (
            now - relativedelta(weeks=n)
        ).isoformat()

    if "month" in text:

        return (
            now - relativedelta(months=n)
        ).isoformat()

    if "year" in text:

        return (
            now - relativedelta(years=n)
        ).isoformat()

    return None

def fetch_comments(video):

    try:
        
        page_count = 0

        initial_data = video.get(
            "_initial_data"
        )

        if not initial_data:
            return []

        continuation = extract_continuation(initial_data)

        if not continuation:

            print(
                "continuationItemRenderer count:",
                len(
                    list(
                        find_key(
                            initial_data,
                            "continuationItemRenderer"
                        )
                    )
                )
            )

        if not continuation:
            
            debug_print(
                "continuationItemRenderer count:",
                len(
                    list(
                        find_key(
                            initial_data,
                            "continuationItemRenderer"
                        )
                    )
                )
            )

            return []

        html = video.get("_html")

        if not html:
            html = session.get(
                video["video_url"],
                timeout=HTTP_TIMEOUT
            ).text

        api_match = re.search(
            r'"INNERTUBE_API_KEY":"([^"]+)"',
            html
        )

        version_match = re.search(
            r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"',
            html
        )

        if not api_match:
            return []

        api_key = api_match.group(1)

        client_version = (
            version_match.group(1)
            if version_match
            else "2.20260606.02.00"
        )

        comments = []

        seen_tokens = set()
        seen_comment_ids = set()
        parent_comment_count = 0

        while (
            continuation
            and parent_comment_count < COMMENTS_PER_VIDEO
        ):

            if continuation in seen_tokens:

                debug_print(
                    "TOKEN LOOP DETECTED"
                )

                break

            seen_tokens.add(
                continuation
            )

            page_count += 1

            payload = {
                "context": {
                    "client": {
                        "clientName": "WEB",
                        "clientVersion": client_version
                    }
                },
                "continuation": continuation
            }

            r = session.post(
                f"https://www.youtube.com/youtubei/v1/next?key={api_key}",
                json=payload,
                timeout=HTTP_TIMEOUT
            )

            data = r.json()

            comment_count_before = len(
                comments
            )

            next_token = None

            #
            # FIND NEXT PAGE TOKEN
            #

            for item in find_key(
                data,
                "continuationItemRenderer"
            ):

                try:

                    token = (
                        item["continuationEndpoint"]
                        ["continuationCommand"]
                        ["token"]
                    )

                    next_token = token

                except Exception:
                    pass

            mutations = (
                data.get(
                    "frameworkUpdates",
                    {}
                )
                .get(
                    "entityBatchUpdate",
                    {}
                )
                .get(
                    "mutations",
                    []
                )
            )

            for mutation in mutations:

                cp = (
                    mutation.get(
                        "payload",
                        {}
                    )
                    .get(
                        "commentEntityPayload"
                    )
                )

                if not cp:
                    continue

                props = cp.get(
                    "properties",
                    {}
                )

                comment_id = props.get(
                    "commentId"
                )

                if comment_id in seen_comment_ids:
                    continue

                seen_comment_ids.add(
                    comment_id
                )

                author = cp.get(
                    "author",
                    {}
                )

                toolbar = cp.get(
                    "toolbar",
                    {}
                )

                reply_token = None

                for thread in find_key(
                    data,
                    "commentThreadRenderer"
                ):

                    try:

                        thread_comment_id = (
                            thread["commentViewModel"]
                            ["commentViewModel"]
                            ["commentId"]
                        )

                        if (
                            thread_comment_id
                            != props.get(
                                "commentId"
                            )
                        ):
                            continue

                        reply_token = (
                            thread["replies"]
                            ["commentRepliesRenderer"]
                            ["contents"][0]
                            ["continuationItemRenderer"]
                            ["continuationEndpoint"]
                            ["continuationCommand"]
                            ["token"]
                        )

                        break

                    except Exception:
                        pass

                reply_count = safe_int(
                    toolbar.get(
                        "replyCount"
                    )
                )

                published_time = props.get(
                    "publishedTime",
                    ""
                )

                is_edited = (
                    "(edited)"
                    in published_time.lower()
                )

                parent_id = props.get(
                    "parentCommentId"
                )

                is_reply = parent_id is not None

                comments.append({

                    "keyword_group": video.get(
                        "discovery_keyword"
                    ),

                    "source": "YouTube",

                    "channel_name": video.get(
                        "channel_name"
                    ),

                    "channel_id": video.get(
                        "channel_id"
                    ),

                    "video_id": video.get(
                        "video_id"
                    ),

                    "video_title": video.get(
                        "video_title"
                    ),

                    "video_description": video.get(
                        "video_description"
                    ),

                    "video_view_count": video.get(
                        "view_count"
                    ),

                    "video_like_count": video.get(
                        "like_count"
                    ),

                    "video_comment_count_est": video.get(
                        "comment_count"
                    ),

                    "video_url": video.get(
                        "video_url"
                    ),

                    "video_published_at": video.get(
                        "video_published_at"
                    ),

                    "comment_id": comment_id,

                    "parent_id": parent_id,

                    "is_reply": is_reply,

                    "reply_count": reply_count,

                    "author_display_name": author.get(
                        "displayName"
                    ),

                    "author_channel_id": author.get(
                        "channelId"
                    ),

                    "comment_text": (
                        props.get(
                            "content",
                            {}
                        ).get(
                            "content"
                        )
                    ),

                    "like_count": extract_comment_likes(
                        toolbar
                    ),

                    "published_at": None,

                    "updated_at": None,

                    "published_date_est":
                        estimate_comment_date(
                            published_time
                        ),

                    "published_time_text":
                        published_time,

                    "is_edited":
                        is_edited,

                    "is_verified":
                        author.get(
                            "isVerified"
                        ),

                    "is_creator":
                        author.get(
                            "isCreator"
                        ),

                    "extraction_time":
                        utc_now().isoformat()
                })

                if not is_reply:
                    parent_comment_count += 1

                debug_print(
                    f"PARENTS={parent_comment_count} "
                    f"TOTAL_ROWS={len(comments)}"
                )

                if (
                    FETCH_REPLIES
                    and reply_token
                ):

                    replies = fetch_replies(
                        video,
                        comment_id,
                        reply_token,
                        api_key,
                        client_version,
                        seen_comment_ids
                    )

                    comments.extend(
                        replies
                    )

                if (
                    parent_comment_count
                    >= COMMENTS_PER_VIDEO
                ):
                    break

            if next_token == continuation:

                debug_print(
                    "SAME TOKEN RETURNED"
                )

                break

            if next_token:

                debug_print(
                    "NEXT TOKEN PREFIX:",
                    next_token[:80]
                )


            if (
                len(comments)
                == comment_count_before
            ):

                debug_print(
                    "NO NEW COMMENTS ON PAGE"
                )

                break

            continuation = next_token

        return comments
    
    except Exception as e:

        log_exception(
            e,
            "Failed to fetch video comments"
        )

        return []


def fetch_replies(
    video,
    parent_comment_id,
    reply_token,
    api_key,
    client_version,
    seen_comment_ids
):
    
    try:

        replies = []

        continuation = reply_token

        while (
            continuation
            and len(replies) < 10
        ):

            payload = {
                "context": {
                    "client": {
                        "clientName": "WEB",
                        "clientVersion": client_version
                    }
                },
                "continuation": continuation
            }

            r = session.post(
                f"https://www.youtube.com/youtubei/v1/next?key={api_key}",
                json=payload,
                timeout=HTTP_TIMEOUT
            )

            data = r.json()

            next_token = None

            for item in find_key(
                data,
                "continuationItemRenderer"
            ):

                try:

                    next_token = (
                        item["continuationEndpoint"]
                        ["continuationCommand"]
                        ["token"]
                    )

                    break

                except Exception:
                    pass

            mutations = (
                data.get("frameworkUpdates", {})
                .get("entityBatchUpdate", {})
                .get("mutations", [])
            )

            for mutation in mutations:

                cp = (
                    mutation.get("payload", {})
                    .get("commentEntityPayload")
                )

                if not cp:
                    continue

                props = cp.get("properties", {})
                author = cp.get("author", {})
                toolbar = cp.get("toolbar", {})

            
                published_time = props.get(
                    "publishedTime",
                    ""
                )

                reply_comment_id = props.get(
                    "commentId"
                )

                if reply_comment_id in seen_comment_ids:
                    continue

                seen_comment_ids.add(
                    reply_comment_id
                )

                replies.append({

                    "keyword_group": video.get(
                        "discovery_keyword"
                    ),

                    "source": "YouTube",

                    "channel_name": video.get(
                        "channel_name"
                    ),

                    "channel_id": video.get(
                        "channel_id"
                    ),

                    "video_id": video.get(
                        "video_id"
                    ),

                    "video_title": video.get(
                        "video_title"
                    ),

                    "video_description": video.get(
                        "video_description"
                    ),

                    "video_view_count": video.get(
                        "view_count"
                    ),

                    "video_like_count": video.get(
                        "like_count"
                    ),

                    "video_comment_count_est": video.get(
                        "comment_count"
                    ),

                    "video_url": video.get(
                        "video_url"
                    ),

                    "video_published_at": video.get(
                        "video_published_at"
                    ),

                    "comment_id": props.get(
                        "commentId"
                    ),

                    "parent_id": parent_comment_id,

                    "is_reply": True,

                    "reply_count": 0,

                    "author_display_name":
                        author.get("displayName"),

                    "author_channel_id":
                        author.get("channelId"),

                    "comment_text": (
                        props.get("content", {})
                        .get("content")
                    ),

                    "like_count":
                        extract_comment_likes(toolbar),

                    "published_at": None,

                    "updated_at": None,

                    "published_date_est":
                        estimate_comment_date(
                            published_time
                        ),

                    "published_time_text":
                        published_time,

                    "is_edited":
                        "(edited)"
                        in published_time.lower(),

                    "is_verified":
                        author.get("isVerified"),

                    "is_creator":
                        author.get("isCreator"),

                    "extraction_time":
                        utc_now().isoformat()
                })

                if len(replies) >= 10:
                    break
            
            if len(replies) >= 10:
                break

            continuation = next_token

        return replies

    except Exception as e:

        log_exception(
            e,
            "Failed to fetch replies"
        )

        return []


def save_results_jsonl(records):
    
    if not records:
        return None

    try:

        date_str = utc_now().strftime("%Y%m%d")

        output_file = (
            OUTPUT_DIR /
            f"youtube_results_{date_str}.jsonl"
        )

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
                            ensure_ascii=False
                        )
                    )

                    f.write("\n")

        return output_file

    except Exception as e:

        log_exception(
            e,
            "Failed to write JSONL output"
        )

        return None


def insert_comments(records):
    
    if not records:
        return 0, 0

    insert_sql = text(f"""
    INSERT INTO {COMMENTS_TABLE}
    (
        keyword_group,
        source,
        channel_name,
        channel_id,
        video_id,
        video_title,
        video_url,
        comment_id,
        parent_id,
        is_reply,
        author_display_name,
        author_channel_id,
        comment_text,
        like_count,
        published_at,
        updated_at,
        extraction_time,
        video_published_at,
        video_description,
        video_view_count,
        video_like_count,
        video_comment_count,
        reply_count,
        published_date_est,
        published_time_text,
        is_edited,
        is_verified,
        is_creator
    )
    VALUES
    (
        :keyword_group,
        :source,
        :channel_name,
        :channel_id,
        :video_id,
        :video_title,
        :video_url,
        :comment_id,
        :parent_id,
        :is_reply,
        :author_display_name,
        :author_channel_id,
        :comment_text,
        :like_count,
        :published_at,
        :updated_at,
        :extraction_time,
        :video_published_at,
        :video_description,
        :video_view_count,
        :video_like_count,
        :video_comment_count_est,
        :reply_count,
        :published_date_est,
        :published_time_text,
        :is_edited,
        :is_verified,
        :is_creator
    )
    ON CONFLICT (comment_id)
    DO NOTHING
    """)

    rows_inserted = 0

    with engine.begin() as conn:

        for i in range(
            0,
            len(records),
            DB_BATCH_SIZE
        ):

            result = conn.execute(
                insert_sql,
                records[
                    i:i + DB_BATCH_SIZE
                ]
            )

            rows_inserted += result.rowcount
    
    duplicates_skipped = len(records) - rows_inserted

    return rows_inserted, duplicates_skipped


def upsert_video_metadata(videos):
    
    if not videos:
        return 0

    sql = text(f"""
    INSERT INTO {VIDEOS_TABLE}
    (
        keyword_group,
        source,
        channel_name,
        channel_id,
        video_id,
        video_title,
        video_url,
        video_description,
        video_published_at,
        video_view_count,
        video_like_count,
        video_comment_count,
        created_at,
        updated_at
    )
    VALUES
    (
        :keyword_group,
        'YouTube',
        :channel_name,
        :channel_id,
        :video_id,
        :video_title,
        :video_url,
        :video_description,
        :video_published_at,
        :view_count,
        :like_count,
        :comment_count,
        NOW(),
        NOW()
    )

    ON CONFLICT (video_id)

    DO UPDATE SET

        video_title=EXCLUDED.video_title,
        video_description=EXCLUDED.video_description,
        video_view_count=EXCLUDED.video_view_count,
        video_like_count=EXCLUDED.video_like_count,
        video_comment_count=EXCLUDED.video_comment_count,
        updated_at=NOW()
    """)
    # video_rows = 0

    with engine.begin() as conn:

        for i in range(
            0,
            len(videos),
            DB_BATCH_SIZE
        ):

            conn.execute(
                sql,
                videos[i:i + DB_BATCH_SIZE]
            )

    return len(videos)


def process_keyword(
    keyword,
    processed_videos,
    logger
):
    global PIPELINE_SUCCESSFUL_ITEMS

    keyword_records = []

    keyword_videos = []
    #
    # Per-keyword collections remain local until
    # returned to the orchestrator.
    #

    print(f"Searching: {keyword}")

    results = search_youtube(keyword)

    print(
        f"{keyword}: search returned {len(results)} videos"
    )

    filtered_results = []

    with processed_videos_lock:

        for r in results:

            video_id = r["video_id"]

            if video_id in processed_videos:
                continue

            processed_videos[
                video_id
            ] = utc_now().isoformat()

            filtered_results.append(r)

    results = filtered_results


    if results:
        print(
            "FIRST RESULT:",
            results[0]
        )

    metadata = []

    for item in results:

        try:

            m = fetch_watch_metadata(
                item["video_id"]
            )

            if m:

                m["discovery_keyword"] = keyword
                metadata.append(m)

            time.sleep(
                random.uniform(
                    *METADATA_SLEEP_RANGE
                )
            )

        except Exception as e:

            log_exception(
                e,
                "Failed to fetch metadata for search result"
            )

    metadata = filter_recent_videos(
        metadata
    )

    ranked = rank_videos(
        metadata
    )

    ranked = [
        x
        for x in ranked
        if (
            x["relevance_score"]
            >= MIN_RELEVANCE_SCORE_TO_FETCH
        )
    ]

    selected = ranked[
        :MAX_VIDEOS_PER_KEYWORD_TO_COMMENT
    ]

    for video in selected:

        try:

            keyword_videos.append({

                "keyword_group": keyword,

                "channel_name":
                    video["channel_name"],

                "channel_id":
                    video["channel_id"],

                "video_id":
                    video["video_id"],

                "video_title":
                    video["video_title"],

                "video_url":
                    video["video_url"],

                "video_description":
                    video["video_description"],

                "video_published_at":
                    video["video_published_at"],

                "view_count":
                    video["view_count"],

                "like_count":
                    video["like_count"],

                "comment_count":
                    video["comment_count"]

            })

            comments = fetch_comments(
                video
            )

            keyword_records.extend(
                comments
            )

            time.sleep(
                random.uniform(
                    *COMMENT_SLEEP_RANGE
                )
            )

        except Exception as e:

            log_exception(
                e,
                "Failed to process selected video"
            )

    PIPELINE_SUCCESSFUL_ITEMS += 1
    return (
        keyword_records,
        keyword_videos
    )



def main():

    run_start = time.perf_counter()
    global PIPELINE_RECOVERABLE_ERRORS
    global PIPELINE_LOGGER
    global PIPELINE_SUCCESSFUL_ITEMS

    logger = PipelineRunLogger(
        pipeline_name="keyword_monitor",
        item_type="KEYWORD"
    )
    
    PIPELINE_RECOVERABLE_ERRORS = 0
    PIPELINE_SUCCESSFUL_ITEMS = 0

    PIPELINE_LOGGER = logger
    try:
        logger.start()

        start_index, keywords = get_current_keyword_batch()
        logger.set_items_loaded(len(keywords))
        processed_keywords = 0
        processed_videos = load_processed_videos()

        cutoff = utc_now() - timedelta(hours=LOOKBACK_HOURS)

        processed_videos = {

            vid: ts

            for vid, ts in processed_videos.items()

            if parse_youtube_datetime(ts)
            and parse_youtube_datetime(ts) >= cutoff
        }
        all_records = []

        videos_to_upsert = []

        executor = create_keyword_executor()

        futures = []

        print(f"Keywords this run: {len(keywords)}")

        for keyword in keywords:
            
            futures.append(

                executor.submit(

                    process_keyword,

                    keyword,

                    processed_videos,

                    logger

                )

            )


        for future in as_completed(futures):

            try:

                records, videos = future.result()
                processed_keywords += 1

                logger.set_items_processed(
                    processed_keywords
                )

                if records:
                    
                    with records_lock:

                        all_records.extend(
                            records
                        )

                if videos:

                    with videos_lock:

                        videos_to_upsert.extend(
                            videos
                        )

            except Exception as e:

                logger.exception(
                    e,
                    "Worker thread failed"
                )

        try:
            executor.shutdown(
                wait=True,
                cancel_futures=False
            )

        finally:
            session.close()



        save_processed_videos(
            processed_videos
        )
        
        output_file = save_results_jsonl(
            all_records
        )
        logger.set_rows_collected(
            len(all_records)
        )

        if all_records:
            try:
                rows_inserted, duplicates_skipped = insert_comments(all_records)

                logger.increment_rows_inserted(rows_inserted)

                logger.increment_duplicates(duplicates_skipped)

                print(
                    f"Inserted {rows_inserted} comments "
                    f"({duplicates_skipped} duplicates skipped)."
                )
            except Exception as e:
                logger.exception(
                    e,
                    "Failed to insert comments into database"
                )
                print(f"\nCOMMENT INSERT ERROR:\n{e}\n")

        if videos_to_upsert:
            try:
                video_rows = upsert_video_metadata(
                    videos_to_upsert
                )

                logger.increment_video_metadata_upserted(
                    video_rows
                )
                print("Upserted video metadata to db.")
            except Exception as e:
                logger.exception(
                    e,
                    "Failed to upsert video metadata"
                )
                print(f"\nVIDEO UPSERT ERROR:\n{e}\n")


        print(
            f"\nRUN COMPLETE"
        )

        print(
            f"Keywords processed: {len(keywords)}"
        )

        print(
            f"Rows collected: {len(all_records)}"
        )

        print(
            f"Output file: {output_file}"
        )

        elapsed = time.perf_counter() - run_start

        print(f"Elapsed time: {elapsed:.1f} seconds ({elapsed/60:.2f} minutes)")

        print(
            f"Completed at: {datetime.now()}"
        )

        if PIPELINE_SUCCESSFUL_ITEMS == 0:
            
            logger.finish_failed(
                "No keywords could be processed."
            )

        elif PIPELINE_RECOVERABLE_ERRORS > 0:

            logger.finish_partial_success(
                f"Processed {PIPELINE_SUCCESSFUL_ITEMS} of "
                f"{processed_keywords} keywords successfully."
            )

        else:

            logger.finish_success(
                "Keyword monitoring completed successfully."
            )

    except Exception as e:
        logger.exception(
            e,
            "Keyword monitor terminated unexpectedly"
        )

        logger.finish_failed(
            logger.map_exception(e)
        )
        raise


if __name__ == "__main__":
    main()