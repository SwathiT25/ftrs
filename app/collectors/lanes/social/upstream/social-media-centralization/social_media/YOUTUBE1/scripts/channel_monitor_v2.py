import os
import re
import json
import math
import time
import random
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta
from dateutil.relativedelta import relativedelta

import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from youtube.utils.PipelineRunLogger import PipelineRunLogger

import sys
# --- monitor_targets (PostgreSQL) -------------------------------------------
_SM_ROOT = str(Path(__file__).resolve().parents[2])
if _SM_ROOT not in sys.path:
    sys.path.append(_SM_ROOT)
from target_store import load_targets, load_target_rows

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

PIPELINE_LOGGER = None
PIPELINE_RECOVERABLE_ERRORS = 0
PIPELINE_SUCCESSFUL_ITEMS = 0
CHANNELS_FILE = BASE_DIR / "config" / "youtube_channels.json"
HISTORY_FILE = BASE_DIR / "channel_history.json"
VIDEOS_PER_CHANNEL = 10
MAX_REPLIES_PER_COMMENT = 10
COMMENTS_PER_VIDEO = 100
FETCH_REPLIES = True
DEBUG = False

OUTPUT_DIR = BASE_DIR / "output"

OUTPUT_DIR.mkdir(
    exist_ok=True
)

COMMENTS_TABLE = "youtube_monitoring_data"
VIDEOS_TABLE = "youtube_video_metadata"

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

print("Initializing YouTube session...")

try:

    home = session.get(
        "https://www.youtube.com",
        timeout=30
    )

    print(
        "Home status:",
        home.status_code
    )

except Exception as e:

    logging.exception(
        f"HOME REQUEST FAILED | {e}"
    )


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


def utc_now():
    return datetime.now(timezone.utc)


def debug_print(*args, **kwargs):
    if DEBUG:
        print(*args, **kwargs)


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


def find_key(obj, target):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == target:
                yield v
            yield from find_key(v, target)
    elif isinstance(obj, list):
        for item in obj:
            yield from find_key(item, target)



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
            timeout=30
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

        initial_data = video.get(
            "_initial_data"
        )

        if not initial_data:
            return []

        continuation = extract_continuation(initial_data)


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
                timeout=30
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
                timeout=30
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
                timeout=30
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
    try:
        
        if not records:
            return None

        date_str = utc_now().strftime("%Y%m%d")

        output_file = (
            OUTPUT_DIR
            / f"youtube_results_{date_str}.jsonl"
        )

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
        return 0,0

    sql = text(f"""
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
        result = conn.execute(sql, records)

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

        video_title = EXCLUDED.video_title,
        video_description = EXCLUDED.video_description,
        video_view_count = EXCLUDED.video_view_count,
        video_like_count = EXCLUDED.video_like_count,
        video_comment_count = EXCLUDED.video_comment_count,
        updated_at = NOW()
    """)

    with engine.begin() as conn:
        conn.execute(sql, videos)

    return len(videos)



def load_history():
    if not HISTORY_FILE.exists():
        return {}
    try:
        with open(HISTORY_FILE,"r",encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:

        log_exception(
            e,
            "Failed to load channel history"
        )

        return {}

def save_history(history):
    
    try:

        with open(
            HISTORY_FILE,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                history,
                f,
                indent=2
            )

    except Exception as e:

        log_exception(
            e,
            "Failed to save channel history"
        )


def load_channels():
    
    try:

        # Targets come from public.monitor_targets (no config-file fallback).
        channels = []

        for row in load_target_rows("youtube", "channel"):

            channel = {
                "id": row["id"],
                "name": row["value"],
                "url": row["url"],
                "enabled": True,
            }

            if row["external_id"]:

                channel["channel_id"] = row["external_id"]

            channels.append(channel)

        return channels

    except Exception as e:

        log_exception(
            e,
            "Failed to load channel configuration"
        )

        return []
    

def build_videos_url(url):
    url=url.rstrip("/")
    if url.endswith("/videos"):
        return url
    return f"{url}/videos"

def get_channel_video_ids(channel):
    channel_url=build_videos_url(channel["url"])

    try:
        response=session.get(
            channel_url,
            headers=HEADERS,
            timeout=30
        )
        response.raise_for_status()

    except Exception as e:

        log_exception(
            e,
            "Failed to fetch channel page"
        )

        return None

    yt_initial_data=extract_json(response.text,"ytInitialData")
    # print(
    #     "YT INITIAL DATA FOUND:",
    #     yt_initial_data is not None
    # )

    if not yt_initial_data:
        return None

    videos=[]
    rich_items = list(
        find_key(
            yt_initial_data,
            "richItemRenderer"
        )
    )

    # print(
    #     "RICH ITEMS:",
    #     len(rich_items)
    # )

    # if rich_items:
    
    #     print(
    #         json.dumps(
    #             rich_items[0],
    #             indent=2
    #         )[:3000]
    #     )

    for item in rich_items:
        try:
            # item_text=json.dumps(item)
            # matches=re.findall(r'"videoId":"([^"]+)"',item_text)
            # if "videoId" in item_text:
            #         print("FOUND VIDEOID STRING")
            # else:
            #     print("NO VIDEOID STRING")

            # for video_id in matches:
            #     if video_id not in videos:
            #         videos.append(video_id)
            video_ids = list(
                find_key(
                    item,
                    "videoId"
                )
            )

            for video_id in video_ids:

                if (
                    isinstance(video_id, str)
                    and len(video_id) == 11
                    and video_id not in videos
                ):
                    videos.append(video_id)
        except Exception:
            continue

    # print(
    #     "VIDEOS FOUND:",
    #     len(videos)
    # )

    # print(
    #     "FIRST 5:",
    #     videos[:5]
    # )

    return videos[:VIDEOS_PER_CHANNEL]

def process_channel(
    logger,
    channel,
    history,
    all_records,
    videos_to_upsert
):
    global PIPELINE_SUCCESSFUL_ITEMS

    channel_id=channel.get("channel_id",channel["url"])

    known_videos=set(history.get(channel_id,[]))

    logger.log_channel(
        channel["name"]
    )

    current_videos=get_channel_video_ids(channel)
    if current_videos is None:
        
        logger.warning(
            f"{channel['name']}: Unable to fetch channel."
        )

        print(
            f"{channel['name']} | Unable to fetch channel."
        )

        return False

    if channel_id not in history:
        
        history[channel_id] = []
        new_videos = []

        logger.info(
            f"{channel['name']}: bootstrap ({len(current_videos)} videos)"
        )

        print(
            f"{channel['name']}: bootstrap "
            f"({len(current_videos)} videos)"
        )
        

        # new_videos = current_videos[:3]

    else:

        new_videos = [
            v
            for v in current_videos
            if v not in known_videos
        ]

        if new_videos:
            
            logger.info(
                f"{channel['name']}: "
                f"{len(new_videos)} new video(s) discovered."
            )

        else:

            logger.info(
                f"{channel['name']}: "
                "No new videos."
            )
    if new_videos:
        
        print(
            f"{channel['name']} | "
            f"new videos: {len(new_videos)}"
        )

    else:

        print(
            f"{channel['name']} | "
            "No new videos."
        )
        
    successfully_processed = []

    for video_id in new_videos:
        try:
            metadata=fetch_watch_metadata(video_id)
            time.sleep(
                random.uniform(2,6)
            )

            if not metadata:
                continue

            metadata["discovery_keyword"] = channel["name"]

            videos_to_upsert.append({

                "keyword_group": channel["name"],

                "channel_name": metadata["channel_name"],

                "channel_id": metadata["channel_id"],

                "video_id": metadata["video_id"],

                "video_title": metadata["video_title"],

                "video_url": metadata["video_url"],

                "video_description": metadata["video_description"],

                "video_published_at": metadata["video_published_at"],

                "view_count": metadata["view_count"],

                "like_count": metadata["like_count"],

                "comment_count": metadata["comment_count"]

            })

            comments = fetch_comments(
                metadata
            )

            # for row in comments:

            #     row["keyword_group"] = (
            #         channel["name"]
            #     )

            all_records.extend(comments)

            successfully_processed.append(
                video_id
            )
            time.sleep(
                random.uniform(2, 6)
            )

        except Exception as e:

            log_exception(
                e,
                f"Failed to process video for channel '{channel['name']}'"
            )

    history[channel_id] = list(

        known_videos

        | set(
            successfully_processed
        )
    )
    PIPELINE_SUCCESSFUL_ITEMS += 1

    return True


def main():

    global PIPELINE_LOGGER
    global PIPELINE_RECOVERABLE_ERRORS
    global PIPELINE_SUCCESSFUL_ITEMS
    logger = PipelineRunLogger(
        pipeline_name="channel_monitor",
        item_type="CHANNEL"
    )
    PIPELINE_LOGGER = logger

    PIPELINE_RECOVERABLE_ERRORS = 0
    PIPELINE_SUCCESSFUL_ITEMS = 0
    try:
        logger.start()
        channels=load_channels()
        logger.set_items_loaded(
            len(channels)
        )
        processed_channels = 0
        history=load_history()
        all_records=[]
        videos_to_upsert = []

        print(f"Channels loaded: {len(channels)}")

        for channel in channels:
            try:
                success=process_channel(
                    logger,
                    channel,
                    history,
                    all_records,
                    videos_to_upsert
                )
                processed_channels += 1

                logger.set_items_processed(
                    processed_channels
                )
            except Exception as e:
                logger.exception(
                    e,
                    "Failed to process channel"
                )

        save_history(history)

        output_file = save_results_jsonl(all_records)
        logger.set_rows_collected(
            len(all_records)
        )

        if all_records:
            try:
                rows_inserted, duplicates_skipped = insert_comments(
                    all_records
                )

                logger.increment_rows_inserted(
                    rows_inserted
                )

                logger.increment_duplicates(
                    duplicates_skipped
                )
            except Exception as e:
                logger.exception(
                    e,
                    "Failed to insert comments into database"
                )

        if videos_to_upsert:
            try:
                video_rows = upsert_video_metadata(
                    videos_to_upsert
                )

                logger.increment_video_metadata_upserted(
                    video_rows
                )
            except Exception as e:
                logger.exception(
                    e,
                    "Failed to upsert video metadata"
                )

        if output_file:
            print(f"Output: {output_file}")
        else:
            print("No new records collected.")


        print("\nCHANNEL RUN COMPLETE")
        print(
            f"Rows collected: {len(all_records)}"
        )

        if PIPELINE_SUCCESSFUL_ITEMS == 0:
    
            logger.finish_failed(
                "No channels could be processed."
            )

        elif PIPELINE_RECOVERABLE_ERRORS > 0:

            logger.finish_partial_success(
                f"Processed {PIPELINE_SUCCESSFUL_ITEMS} of "
                f"{processed_channels} channels successfully."
            )

        else:

            logger.finish_success(
                "Channel monitoring completed successfully."
            )

    except Exception as e:

        logger.exception(
            e,
            "Channel monitor terminated unexpectedly"
        )

        logger.finish_failed(
            logger.map_exception(e)
        )

        raise

if __name__ == "__main__":
    main()
