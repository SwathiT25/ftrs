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
from YOUTUBE1.utils.PipelineRunLogger import PipelineRunLogger
from YOUTUBE1.utils.jsonl_file_lock import file_lock

# --- monitor_targets (PostgreSQL) -------------------------------------------
_SM_ROOT = str(Path(__file__).resolve().parents[2])
if _SM_ROOT not in sys.path:
    sys.path.append(_SM_ROOT)
from target_store import load_targets, load_target_rows

PIPELINE_LOGGER = None
PIPELINE_RECOVERABLE_ERRORS = 0
PIPELINE_SUCCESSFUL_ITEMS = 0


BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR.parent / ".env")

DB_HOST = os.getenv("PG_HOST")
DB_PORT = os.getenv("PG_PORT")
DB_NAME = os.getenv("PG_DBNAME")
DB_USER = os.getenv("PG_USER")
DB_PASSWORD = os.getenv("PG_PASSWORD")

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

# Hard cap: only keep videos published within this many days. Back to
# the 1-day default for the 15-min production cadence (a wider window
# was used temporarily for a one-off backfill pull).
LOOKBACK_DAYS = 1

DATE_FILTER_ENABLED = True

MAX_SEARCH_RESULTS_PER_KEYWORD = 10
MAX_VIDEOS_PER_KEYWORD_TO_COMMENT = 5
MAX_REPLIES_PER_COMMENT = 10
COMMENTS_PER_VIDEO = 100
MIN_RELEVANCE_SCORE_TO_FETCH = 1
FETCH_REPLIES = True
KEYWORDS_PER_RUN = 70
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

COMMENTS_TABLE = "youtube_comments"
VIDEOS_TABLE = "youtube_videos"

OUTPUT_DIR.mkdir(
    exist_ok=True
)


# =========================================================
# SCHEMA
# =========================================================

CREATE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS youtube_videos
(
    video_id                    TEXT PRIMARY KEY,

    keyword                     TEXT,

    channel_name                TEXT,
    channel_id                  TEXT,

    video_title                 TEXT,
    video_url                   TEXT NOT NULL,
    video_description           TEXT,

    video_published_at          TIMESTAMPTZ,
    published_time_text         TEXT,

    video_view_count            BIGINT,
    video_like_count            BIGINT,
    video_comment_count         BIGINT,

    video_duration_seconds      INTEGER,
    video_duration_minutes      NUMERIC(10,2),

    is_verified                 BOOLEAN DEFAULT FALSE,

    scraped_at                  TIMESTAMPTZ,
    ingested_at                 TIMESTAMPTZ DEFAULT NOW(),

    transcript_available        BOOLEAN,
    transcript_language         TEXT,
    transcript_word_count       INTEGER,
    transcript_length_chars     INTEGER,
    transcript_text             TEXT,

    importance_score            NUMERIC(10,4),
    importance_bucket           TEXT,

    transcript_fetch_status     TEXT,
    transcript_error            TEXT,

    last_transcript_attempt     TIMESTAMPTZ,
    last_enrichment_attempt     TIMESTAMPTZ,

    updated_at                  TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS youtube_comments
(
    comment_id              TEXT PRIMARY KEY,

    video_id                TEXT NOT NULL,

    parent_comment_id       TEXT,

    is_reply                BOOLEAN DEFAULT FALSE,

    author_display_name     TEXT,
    author_channel_id       TEXT,

    comment_text            TEXT,

    like_count              INTEGER DEFAULT 0,

    published_at            TIMESTAMPTZ,

    updated_at              TIMESTAMPTZ,

    is_edited               BOOLEAN DEFAULT FALSE,

    is_verified             BOOLEAN,

    is_creator              BOOLEAN,

    reply_count             INTEGER,

    scraped_at              TIMESTAMPTZ,

    ingested_at             TIMESTAMPTZ DEFAULT NOW(),

    CONSTRAINT fk_youtube_video
        FOREIGN KEY (video_id)
        REFERENCES youtube_videos(video_id)
        ON DELETE CASCADE
);
"""


def ensure_schema():
    """
    Create the youtube_videos and youtube_comments tables if they
    do not already exist. Safe to call on every run.
    """
    # Idempotent column adds for DBs created before these columns
    # existed. ADD COLUMN IF NOT EXISTS is a no-op when already present.
    alter_statements = [
        "ALTER TABLE youtube_comments ADD COLUMN IF NOT EXISTS is_verified BOOLEAN",
        "ALTER TABLE youtube_comments ADD COLUMN IF NOT EXISTS is_creator BOOLEAN",
        "ALTER TABLE youtube_comments ADD COLUMN IF NOT EXISTS reply_count INTEGER",
    ]
    try:
        with engine.begin() as conn:
            for statement in CREATE_SCHEMA_SQL.strip().split(";"):
                stmt = statement.strip()
                if stmt:
                    conn.execute(text(stmt))
            for stmt in alter_statements:
                conn.execute(text(stmt))
        print("Schema verified (youtube_videos, youtube_comments).")
    except Exception as e:
        log_exception(
            e,
            "Failed to create/verify database schema"
        )
        raise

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

        # Targets come from public.monitor_targets (no config-file fallback).
        return [
            k.strip() for k in load_targets("youtube", "keyword")
            if k and k.strip()
        ]

    except Exception as e:

        log_exception(
            e,
            "Failed to load keyword configuration"
        )

        # A failed load (DB unreachable / bad settings) must fail the run, not look like "0 keywords".
        raise
    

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


def extract_channel_verified(initial):
    """
    Best-effort: is the VIDEO OWNER's channel verified?

    Reads the owner-scoped badge from ytInitialData. On the watch page
    the owner's verification appears as a metadataBadgeRenderer inside
    videoOwnerRenderer, with style BADGE_STYLE_TYPE_VERIFIED /
    iconType CHECK_CIRCLE_THICK (validated against BBC, CNA, Reuters,
    Al Jazeera). Returns True if that badge is present, else False.

    Note: False means "no verified badge found in the page payload",
    which is almost always genuinely-unverified but cannot be fully
    distinguished from a page that didn't emit the badge.
    """
    if not initial:
        return False
    try:
        for owner in find_key(initial, "videoOwnerRenderer"):
            for badge in find_key(owner, "metadataBadgeRenderer"):
                if not isinstance(badge, dict):
                    continue
                style = badge.get("style") or ""
                icon = badge.get("icon") or {}
                icon_type = icon.get("iconType") if isinstance(icon, dict) else ""
                tooltip = (badge.get("tooltip") or "").lower()
                if (
                    "VERIFIED" in style
                    or icon_type in ("CHECK_CIRCLE_THICK", "CHECK")
                    or tooltip == "verified"
                ):
                    return True
    except Exception:
        pass
    return False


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
            "is_verified": extract_channel_verified(initial),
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

    if not DATE_FILTER_ENABLED:
        return videos

    from datetime import timezone

    cutoff = utc_now() - timedelta(days=LOOKBACK_DAYS)

    out = []
    dropped = 0
    undated = 0

    for v in videos:

        published = v.get("video_published_at")

        dt = parse_youtube_datetime(published)

        if dt is None:
            # No parseable publish date. Keep it rather than silently
            # dropping — better to over-include than lose a recent video
            # whose date we simply couldn't read.
            undated += 1
            out.append(v)
            continue

        # A bare YYYY-MM-DD parses to a naive datetime; make it tz-aware
        # (assume UTC) so the comparison against tz-aware cutoff works.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        if dt >= cutoff:
            out.append(v)
        else:
            dropped += 1

    print(
        f"Date filter (<= {LOOKBACK_DAYS}d): kept {len(out)}, "
        f"dropped {dropped} older, {undated} undated kept"
    )
    return out


# def relevance_score(video):
#     text = " ".join([
#         video.get("video_title") or "",
#         video.get("video_description") or "",
#         " ".join(video.get("tags") or [])
#     ]).lower()

#     terms = [
#         "border","army","military","china","pakistan","war",
#         "terror","attack","riot","security","defence","defense"
#     ]

#     return sum(1 for t in terms if t in text)

def relevance_score(video):
    """
    Scores how well a video matches the keyword that discovered it.
    """

    keyword = (video.get("discovery_keyword") or "").lower()

    # keyword_terms = [
    #     term.strip()
    #     for term in keyword.split()
    #     if term.strip()
    # ]

    keyword_terms = [keyword]

    # Also score individual words for partial matches.
    keyword_terms.extend(
        term.strip()
        for term in keyword.split()
        if len(term.strip()) > 3
    )

    if not keyword_terms:
        return 0

    search_text = " ".join([
        video.get("video_title") or "",
        video.get("video_description") or "",
        " ".join(video.get("tags") or [])
    ]).lower()

    matches = 0

    for term in keyword_terms:
        count = search_text.count(term)

        if " " in term:
            matches += count * 3
        else:
            matches += count

    return matches


def freshness_score(video):
    dt = parse_youtube_datetime(
        str(video.get("video_published_at")) + "T00:00:00+00:00"
    )

    if not dt:
        return 0

    age = max((utc_now() - dt).total_seconds()/3600, 0)

    # Finer granularity for the 15-min production cadence: the newest
    # uploads score highest. (Publish date is often date-only, so most
    # kept videos land in the <=24h band and are separated mainly by
    # the age steps below plus the view/relevance tie-breakers.)
    if age <= 1:  return 30
    if age <= 3:  return 26
    if age <= 6:  return 22
    if age <= 12: return 16
    if age <= 24: return 10
    if age <= 48: return 4
    return 0


def rank_videos(videos):
    ranked = []

    for v in videos:
        rel = relevance_score(v)

        # Freshness-dominant ranking: freshness_score (0-30) is the
        # primary driver; keyword relevance is a lighter secondary
        # signal (x1), and views a minor tie-breaker. This deliberately
        # ranks the newest videos above the best keyword matches, per
        # the production requirement to prioritise recency.
        score = (
            freshness_score(v) * 2
            + rel * 1
            + min(math.log10(v.get("view_count", 0) + 1), 6)
        )

        v["ranking_score"] = round(score, 2)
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

                    "published_at":
                        estimate_comment_date(
                            published_time
                        ),

                    "updated_at":
                        estimate_comment_date(
                            published_time
                        ) if is_edited else None,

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

                    "published_at":
                        estimate_comment_date(
                            published_time
                        ),

                    "updated_at":
                        estimate_comment_date(
                            published_time
                        ) if "(edited)" in published_time.lower() else None,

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


def _jsonl_default(obj):
    # datetimes -> ISO strings so json.dumps doesn't choke.
    if isinstance(obj, datetime):
        return obj.isoformat()
    return str(obj)


def save_results_jsonl(records):
    """
    Comment-level JSONL. Rows are shaped to match the
    youtube_comments table (same keys as the DB insert).
    """
    if not records:
        return None

    try:

        date_str = utc_now().strftime("%Y%m%d")

        output_file = (
            OUTPUT_DIR /
            f"youtube_comments_{date_str}.jsonl"
        )

        with jsonl_lock:

            with open(
                output_file,
                "a",
                encoding="utf-8"
            ) as f:

                for row in records:

                    if not (
                        row.get("comment_id")
                        and row.get("video_id")
                    ):
                        continue

                    f.write(
                        json.dumps(
                            normalize_comment_row(row),
                            ensure_ascii=False,
                            default=_jsonl_default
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


def save_videos_jsonl(videos):
    """
    Video-level JSONL. Rows are shaped to match the
    youtube_videos table (same keys as the DB upsert).
    """
    if not videos:
        return None

    try:

        date_str = utc_now().strftime("%Y%m%d")

        output_file = (
            OUTPUT_DIR /
            f"youtube_videos_{date_str}.jsonl"
        )

        # video_enricher_v4.py rewrites this same file in place to
        # merge in enrichment columns, so appends here must serialize
        # against that rewrite via a cross-process lock (an in-process
        # threading.Lock alone doesn't protect against the enricher,
        # which runs as a separate process on its own schedule).
        with jsonl_lock, file_lock(str(output_file) + ".lock"):

            with open(
                output_file,
                "a",
                encoding="utf-8"
            ) as f:

                for row in videos:

                    if not (
                        row.get("video_id")
                        and row.get("video_url")
                    ):
                        continue

                    f.write(
                        json.dumps(
                            normalize_video_row(row),
                            ensure_ascii=False,
                            default=_jsonl_default
                        )
                    )

                    f.write("\n")

        return output_file

    except Exception as e:

        log_exception(
            e,
            "Failed to write video JSONL output"
        )

        return None


def normalize_comment_row(record):
    """
    Map an internal comment record onto the youtube_comments schema.
    Only the columns that exist in the target table are kept, and
    source keys are renamed where the names differ:
        parent_id       -> parent_comment_id
        extraction_time -> scraped_at
    """
    return {
        "comment_id":          record.get("comment_id"),
        "video_id":            record.get("video_id"),
        "parent_comment_id":   record.get("parent_id"),
        "is_reply":            bool(record.get("is_reply")),
        "author_display_name": record.get("author_display_name"),
        "author_channel_id":   record.get("author_channel_id"),
        "comment_text":        record.get("comment_text"),
        "like_count":          record.get("like_count") or 0,
        "published_at":        record.get("published_at"),
        "updated_at":          record.get("updated_at"),
        "is_edited":           bool(record.get("is_edited")),
        "is_verified":         record.get("is_verified"),
        "is_creator":          record.get("is_creator"),
        "reply_count":         record.get("reply_count"),
        "scraped_at":          record.get("extraction_time"),
    }


def insert_comments(records):

    if not records:
        return 0, 0

    insert_sql = text(f"""
    INSERT INTO {COMMENTS_TABLE}
    (
        comment_id,
        video_id,
        parent_comment_id,
        is_reply,
        author_display_name,
        author_channel_id,
        comment_text,
        like_count,
        published_at,
        updated_at,
        is_edited,
        is_verified,
        is_creator,
        reply_count,
        scraped_at
    )
    VALUES
    (
        :comment_id,
        :video_id,
        :parent_comment_id,
        :is_reply,
        :author_display_name,
        :author_channel_id,
        :comment_text,
        :like_count,
        :published_at,
        :updated_at,
        :is_edited,
        :is_verified,
        :is_creator,
        :reply_count,
        :scraped_at
    )
    ON CONFLICT (comment_id)
    DO NOTHING
    """)

    normalized = [
        normalize_comment_row(r)
        for r in records
        if r.get("comment_id") and r.get("video_id")
    ]

    rows_inserted = 0

    with engine.begin() as conn:

        for i in range(
            0,
            len(normalized),
            DB_BATCH_SIZE
        ):

            result = conn.execute(
                insert_sql,
                normalized[
                    i:i + DB_BATCH_SIZE
                ]
            )

            rows_inserted += result.rowcount

    duplicates_skipped = len(normalized) - rows_inserted

    return rows_inserted, duplicates_skipped


def normalize_video_row(video):
    """
    Map an internal video record onto the youtube_videos schema.
    Renames:
        keyword_group -> keyword
        view_count    -> video_view_count
        like_count    -> video_like_count
        comment_count -> video_comment_count
    Enrichment-only columns (transcript_*, importance_*, duration_*)
    are left untouched for the enricher to populate later.
    """
    return {
        "video_id":            video.get("video_id"),
        "keyword":             video.get("keyword_group"),
        "channel_name":        video.get("channel_name"),
        "channel_id":          video.get("channel_id"),
        "video_title":         video.get("video_title"),
        "video_url":           video.get("video_url"),
        "video_description":   video.get("video_description"),
        "video_published_at":  video.get("video_published_at"),
        "published_time_text": video.get("published_time_text"),
        "video_view_count":    video.get("view_count"),
        "video_like_count":    video.get("like_count"),
        "video_comment_count": video.get("comment_count"),
        "is_verified":         bool(video.get("is_verified", False)),
        "scraped_at":          utc_now(),
    }


def upsert_video_metadata(videos):

    if not videos:
        return 0

    sql = text(f"""
    INSERT INTO {VIDEOS_TABLE}
    (
        video_id,
        keyword,
        channel_name,
        channel_id,
        video_title,
        video_url,
        video_description,
        video_published_at,
        published_time_text,
        video_view_count,
        video_like_count,
        video_comment_count,
        is_verified,
        scraped_at,
        updated_at
    )
    VALUES
    (
        :video_id,
        :keyword,
        :channel_name,
        :channel_id,
        :video_title,
        :video_url,
        :video_description,
        :video_published_at,
        :published_time_text,
        :video_view_count,
        :video_like_count,
        :video_comment_count,
        :is_verified,
        :scraped_at,
        NOW()
    )

    ON CONFLICT (video_id)

    DO UPDATE SET

        keyword=EXCLUDED.keyword,
        video_title=EXCLUDED.video_title,
        video_description=EXCLUDED.video_description,
        video_view_count=EXCLUDED.video_view_count,
        video_like_count=EXCLUDED.video_like_count,
        video_comment_count=EXCLUDED.video_comment_count,
        updated_at=NOW()
    """)

    normalized = [
        normalize_video_row(v)
        for v in videos
        if v.get("video_id") and v.get("video_url")
    ]

    with engine.begin() as conn:

        for i in range(
            0,
            len(normalized),
            DB_BATCH_SIZE
        ):

            conn.execute(
                sql,
                normalized[i:i + DB_BATCH_SIZE]
            )

    return len(normalized)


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

                "is_verified":
                    video.get("is_verified", False),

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

        # Ensure youtube_videos / youtube_comments exist.
        ensure_schema()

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
        
        # Write both JSONL outputs.
        output_file = save_results_jsonl(
            all_records
        )
        logger.set_rows_collected(
            len(all_records)
        )

        videos_output_file = None
        if videos_to_upsert:
            videos_output_file = save_videos_jsonl(
                videos_to_upsert
            )
            print(
                f"Wrote {len(videos_to_upsert)} videos to "
                f"{videos_output_file}"
            )

        #
        # IMPORTANT: videos MUST be inserted before comments.
        # youtube_comments.video_id has a FOREIGN KEY onto
        # youtube_videos(video_id), so the parent rows have to
        # exist first or the comment inserts will fail.
        #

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