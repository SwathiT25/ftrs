print("FILE STARTED")
import os
import re
import argparse
import math
import time
import random
import json
import logging
import html
import requests
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import (
    urlparse,
    parse_qsl,
    urlencode,
    urlunparse,
)

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from YOUTUBE1.utils.PipelineRunLogger import PipelineRunLogger
from YOUTUBE1.utils.jsonl_file_lock import file_lock


# =========================================================
# CONFIG
# =========================================================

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

OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)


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
    Create youtube_videos / youtube_comments if missing.
    Safe to call every run.
    """
    try:
        with engine.begin() as conn:
            for statement in CREATE_SCHEMA_SQL.strip().split(";"):
                stmt = statement.strip()
                if stmt:
                    conn.execute(text(stmt))
        logging.info("Schema verified (youtube_videos, youtube_comments).")
        print("Schema verified (youtube_videos, youtube_comments).")
    except Exception as e:
        log_exception(
            e,
            "Failed to create/verify database schema"
        )
        raise


def _jsonl_default(obj):
    if isinstance(obj, datetime):
        return obj.isoformat()
    return str(obj)


def upsert_videos_jsonl(rows):
    """
    Merge enriched video rows (full DB row + enrichment columns, keyed
    by video_id) into the SAME youtube_videos_<date>.jsonl file that
    keywordScraper_v4.py writes -- there is deliberately no separate
    youtube_videos_enriched_*.jsonl file; the data team only wants two
    output files total (youtube_videos + youtube_comments).

    Read-modify-write against the day's file, guarded by a
    cross-process lock (keywordScraper_v4.py also appends to this same
    file on its own schedule, so the two need to serialize).
    """
    if not rows:
        return None
    try:
        date_str = utc_now().strftime("%Y%m%d")
        output_file = (
            OUTPUT_DIR /
            f"youtube_videos_{date_str}.jsonl"
        )
        lock_path = str(output_file) + ".lock"

        with file_lock(lock_path):

            existing = []
            index_by_id = {}

            if output_file.exists():
                with open(output_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            record = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        existing.append(record)
                        vid = record.get("video_id")
                        if vid:
                            index_by_id[vid] = len(existing) - 1

            for row in rows:
                vid = row.get("video_id")
                if not vid:
                    continue
                if vid in index_by_id:
                    existing[index_by_id[vid]] = row
                else:
                    index_by_id[vid] = len(existing)
                    existing.append(row)

            tmp_file = output_file.with_suffix(".jsonl.tmp")
            with open(tmp_file, "w", encoding="utf-8") as f:
                for record in existing:
                    f.write(
                        json.dumps(
                            record,
                            ensure_ascii=False,
                            default=_jsonl_default
                        )
                    )
                    f.write("\n")

            os.replace(tmp_file, output_file)

        return output_file
    except Exception as e:
        log_exception(
            e,
            "Failed to merge enriched rows into videos JSONL"
        )
        return None


PIPELINE_LOGGER = None

PIPELINE_RECOVERABLE_ERRORS = 0

PIPELINE_SUCCESSFUL_ITEMS = 0

BATCH_SIZE = 25

REQUEST_SLEEP_MIN = 2
REQUEST_SLEEP_MAX = 5

# MAX_TRANSCRIPT_CHARS = 50000  # (unused) full transcripts are now stored uncapped

POT_SERVER_URL = "http://127.0.0.1:4416/get_pot"

MAX_REQUEST_RETRIES = 3

INITIAL_RETRY_DELAY = 1

pot_cache = {}

# =========================================================
# COMMAND LINE ARGUMENTS
# =========================================================

parser = argparse.ArgumentParser()

parser.add_argument(
    "--retry-ip-blocked",
    action="store_true",
    help="Retry only videos previously marked as IP_BLOCKED."
)

args = parser.parse_args()

RETRY_IP_BLOCKED = args.retry_ip_blocked


LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

LOG_FILE = LOG_DIR / "video_metadata_enricher.log"

logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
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
try:
    home = session.get(
        "https://www.youtube.com",
        timeout=30
    )

    logging.info(
        f"YouTube home status: {home.status_code}"
    )

except Exception as exc:

    logging.exception(
        f"YouTube connectivity test failed: {exc}"
    )


# =========================================================
# HELPERS
# =========================================================

def utc_now():
    return datetime.now(timezone.utc)


def log_exception(
    exception,
    friendly_message=None
):
    """
    Send recoverable exceptions to PipelineRunLogger.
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
                    return json.loads(html[start:i + 1])
                except Exception as e:

                    log_exception(
                        e,
                        "Failed to parse embedded YouTube JSON"
                    )

                    return None

    return None



def get_with_status(url, **kwargs):
    r = session.get(url, **kwargs)
    r.raise_for_status()
    return r


def post_with_status(url, **kwargs):
    r = session.post(url, **kwargs)
    r.raise_for_status()
    return r



def request_with_retry(description, func):
    """
    Executes an HTTP request with exponential backoff.

    Retries:
        1 second
        2 seconds
        4 seconds
    """

    delay = INITIAL_RETRY_DELAY

    last_exception = None
    logged = False

    for attempt in range(1, MAX_REQUEST_RETRIES + 1):

        try:
            return func()

        except requests.Timeout as exc:

            last_exception = exc
            if not logged:
                
                log_exception(
                    exc,
                    f"{description} timed out"
                )

                logged = True

            logging.warning(
                "%s timed out (attempt %d/%d)",
                description,
                attempt,
                MAX_REQUEST_RETRIES
            )

        except requests.ConnectionError as exc:

            last_exception = exc
            if not logged:
                
                log_exception(
                    exc,
                    f"{description} connection failed"
                )

                logged = True

            logging.warning(
                "%s connection error (attempt %d/%d)",
                description,
                attempt,
                MAX_REQUEST_RETRIES
            )

        except requests.HTTPError as exc:

            last_exception = exc
            if not logged:
                
                log_exception(
                    exc,
                    f"{description} returned an HTTP error"
                )

                logged = True
            logging.warning(
                "%s HTTP error (attempt %d/%d): %s",
                description,
                attempt,
                MAX_REQUEST_RETRIES,
                exc
            )

        if attempt < MAX_REQUEST_RETRIES:

            time.sleep(delay)

            delay *= 2

    raise last_exception



def build_timedtext_url(
    base_url,
    po_token,
    client_name
):
    """
    Safely rebuild the timedtext URL.

    Never concatenate query strings manually.
    """

    parts = urlparse(base_url)

    query = dict(
        parse_qsl(parts.query)
    )

    query["fmt"] = "json3"
    query["pot"] = po_token
    query["potc"] = "1"
    query["c"] = client_name

    return urlunparse(
        parts._replace(
            query=urlencode(query)
        )
    )


def clean_transcript(text):
    
    if not text:
        return ""

    text = html.unescape(text)

    text = re.sub(
        r"\[.*?\]",
        "",
        text
    )

    text = re.sub(
        r"\s+",
        " ",
        text
    )

    return text.strip()


def get_po_token(
    video_id,
    innertube_context
):
    """
    Fetch a PO Token from the local POT server.

    Uses a simple in-memory cache so the same
    video isn't requested twice during one run.
    """
    try:

        if video_id in pot_cache:
            
            print(
                "    Using cached PO Token"
            )

            return pot_cache[video_id]

        response = request_with_retry(

            f"PO Token ({video_id})",

            lambda: post_with_status(

                POT_SERVER_URL,

                json={
                    "content_binding": video_id,
                    "innertube_context": innertube_context
                },

                timeout=30
            )
        )


        data = response.json()

        token = data.get("poToken")

        if not token:
            raise ValueError(
                "PO Token missing from server response."
            )

        pot_cache[video_id] = token

        print(
            f"    PO Token generated"
        )

        logging.info(
            "PO Token generated for %s",
            video_id
        )

        return token
    
    except Exception as e:

        log_exception(
            e,
            "Failed to contact POT server"
        )

        raise


def parse_transcript_json3(data):
    """
    Extract transcript text from YouTube JSON3.
    """

    transcript_parts = []

    for event in data.get(
        "events",
        []
    ):

        for seg in event.get(
            "segs",
            []
        ):

            text = seg.get("utf8")

            if text:
                transcript_parts.append(text)

    transcript = "".join(
        transcript_parts
    )

    return clean_transcript(
        transcript
    )


# =========================================================
# YOUTUBE METADATA
# =========================================================

def fetch_watch_metadata(video_id):
    """
    Downloads the YouTube watch page once and extracts everything
    needed by the enrichment pipeline.

    Returns
    -------
    {
        duration_seconds,
        duration_minutes,
        caption_tracks,
        innertube_context
    }
    """
    try:

        url = f"https://www.youtube.com/watch?v={video_id}"

        response = request_with_retry(

            f"Watch page ({video_id})",

            lambda: (
                lambda r: (
                    r.raise_for_status(),
                    r
                )[1]
            )(
                session.get(
                    url,
                    timeout=30
                )
            )
        )


        html_text = response.text

        #
        # Extract INNERTUBE_CONTEXT
        #

        match = re.search(
            r'INNERTUBE_CONTEXT":(\{.*?\})\s*,\s*"INNERTUBE_CONTEXT_CLIENT_NAME"',
            html_text,
            re.DOTALL,
        )

        if not match:
            raise ValueError(
                "Couldn't locate INNERTUBE_CONTEXT"
            )

        try:
            innertube_context = json.loads(
                match.group(1)
            )

        except json.JSONDecodeError as exc:
            raise ValueError(
                "Failed to decode INNERTUBE_CONTEXT"
            ) from exc

        #
        # Extract ytInitialPlayerResponse
        #

        player = extract_json(
            html_text,
            "ytInitialPlayerResponse"
        )

        if not player:
            raise ValueError(
                "ytInitialPlayerResponse not found"
            )

        video_details = player.get(
            "videoDetails",
            {}
        )

        #
        # Duration
        #

        duration_seconds = int(
            video_details.get(
                "lengthSeconds",
                0
            ) or 0
        )

        duration_minutes = round(
            duration_seconds / 60,
            2
        )

        #
        # Caption tracks
        #

        captions = (
            player
            .get("captions", {})
            .get(
                "playerCaptionsTracklistRenderer",
                {}
            )
        )

        caption_tracks = captions.get(
            "captionTracks",
            []
        )

        logging.info(
            "Watch page parsed | %s | duration=%s | caption_tracks=%d",
            video_id,
            duration_seconds,
            len(caption_tracks)
        )

        return {

            "duration_seconds":
                duration_seconds,

            "duration_minutes":
                duration_minutes,

            "caption_tracks":
                caption_tracks,

            "innertube_context":
                innertube_context

        }
    
    except Exception as e:

        log_exception(
            e,
            "Failed to fetch watch page"
        )

        raise


# =========================================================
# TRANSCRIPTS
# =========================================================

def fetch_transcript(
    video_id,
    watch_data=None
):
    """
    Fetch transcript directly from YouTube timedtext.

    Uses:
        Watch page
            -> captionTracks
            -> INNERTUBE_CONTEXT
            -> PO Token
            -> timedtext JSON3

    Returns exactly the same structure as the previous
    youtube-transcript-api implementation.
    """

    if watch_data is None:
        
        watch_data = fetch_watch_metadata(
            video_id
        )

    caption_tracks = watch_data["caption_tracks"]

    innertube_context = watch_data["innertube_context"]

    try:

        #
        # No captions
        #

        if not caption_tracks:

            return {
                "transcript_available": False,
                "transcript_language": None,
                "transcript_word_count": 0,
                "transcript_length_chars": 0,
                "transcript_text": None,
                "transcript_fetch_status": "NO_TRANSCRIPT",
                "transcript_error": "No caption tracks available."
            }

        #
        # Use first caption track
        #

        # track = caption_tracks[0]
        track = next(
            (
                t
                for t in caption_tracks
                if t.get("languageCode") == "en"
            ),
            caption_tracks[0]
        )

        transcript_language = track.get(
            "languageCode"
        )

        base_url = track.get(
            "baseUrl"
        )

        if not base_url:

            return {
                "transcript_available": False,
                "transcript_language": transcript_language,
                "transcript_word_count": 0,
                "transcript_length_chars": 0,
                "transcript_text": None,
                "transcript_fetch_status": "NO_TRANSCRIPT",
                "transcript_error": "Caption track missing baseUrl."
            }

        #
        # PO Token
        #

        po_token = get_po_token(
            video_id,
            innertube_context
        )

        #
        # Build final timedtext URL
        #
        client = innertube_context.get("client", {})

        client_name = client.get("clientName", "WEB")

        transcript_url = build_timedtext_url(
            base_url,
            po_token,
            client_name
        )

        #
        # Download transcript
        #

        response = request_with_retry(

            f"Transcript ({video_id})",

            lambda: get_with_status(
                transcript_url,
                timeout=30
            )

        )


        #
        # Parse JSON3
        #

        data = response.json()

        transcript_text = parse_transcript_json3(
            data
        )

        print(
            f"    Transcript downloaded "
            f"({len(transcript_text):,} chars)"
        )

        if not transcript_text:

            return {
                "transcript_available": False,
                "transcript_language": transcript_language,
                "transcript_word_count": 0,
                "transcript_length_chars": 0,
                "transcript_text": None,
                "transcript_fetch_status": "NO_TRANSCRIPT",
                "transcript_error": "Transcript was empty."
            }

        full_length_chars = len(
            transcript_text
        )

        full_word_count = len(
            transcript_text.split()
        )

        # Store the FULL transcript (no character cap). transcript_text
        # is a TEXT column so length is unbounded.
        stored_transcript = transcript_text

        return {

            "transcript_available":
                True,

            "transcript_language":
                transcript_language,

            "transcript_word_count":
                full_word_count,

            "transcript_length_chars":
                full_length_chars,

            "transcript_text":
                stored_transcript,

            "transcript_fetch_status":
                "SUCCESS",

            "transcript_error":
                None
        }

    #
    # Timeout
    #

    except requests.Timeout as exc:

        log_exception(
            exc,
            "Transcript download timed out"
        )

        return {

            "transcript_available": False,
            "transcript_language": None,
            "transcript_word_count": 0,
            "transcript_length_chars": 0,
            "transcript_text": None,
            "transcript_fetch_status": "ERROR",
            "transcript_error": str(exc)

        }
    
    ## HTTP
    except requests.HTTPError as exc:

        status = "ERROR"

        response = getattr(exc, "response", None)

        if response is not None:

            if response.status_code in (401, 403, 429):

                status = "IP_BLOCKED"

            elif response.status_code == 404:

                status = "VIDEO_UNAVAILABLE"

        log_exception(
            exc,
            "Failed to download transcript"
        )

        return {

            "transcript_available": False,
            "transcript_language": None,
            "transcript_word_count": 0,
            "transcript_length_chars": 0,
            "transcript_text": None,
            "transcript_fetch_status": status,
            "transcript_error": str(exc)

        }
    
    
    #
    # Invalid JSON
    #

    except json.JSONDecodeError as exc:

        log_exception(
            exc,
            "Failed to parse transcript JSON"
        )

        return {

            "transcript_available": False,
            "transcript_language": None,
            "transcript_word_count": 0,
            "transcript_length_chars": 0,
            "transcript_text": None,
            "transcript_fetch_status": "ERROR",
            "transcript_error": str(exc)

        }

    #
    # Connection
    #

    except Exception as exc:

        error_text = str(exc).lower()

        #
        # Retryable errors
        #

        if (
            "connection reset" in error_text
            or "connection aborted" in error_text
            or "timed out" in error_text
            or "timeout" in error_text
            or "temporary failure in name resolution" in error_text
            or "name or service not known" in error_text
            or "failed to establish a new connection" in error_text
        ):
            status = "NETWORK_ERROR"

        elif (
            "processing this video" in error_text
            or "still being processed" in error_text
        ):
            status = "PROCESSING"

        #
        # Permanent failures
        #

        elif "private video" in error_text:
            status = "PRIVATE_VIDEO"

        elif "video unavailable" in error_text:
            status = "VIDEO_UNAVAILABLE"

        elif "video is unavailable" in error_text:
            status = "VIDEO_UNAVAILABLE"

        elif "video has been removed" in error_text:
            status = "VIDEO_REMOVED"

        elif "removed by the uploader" in error_text:
            status = "VIDEO_REMOVED"

        elif "copyright" in error_text:
            status = "COPYRIGHT_BLOCKED"

        elif "age-restricted" in error_text:
            status = "AGE_RESTRICTED"

        elif "not available in your country" in error_text:
            status = "COUNTRY_BLOCKED"

        elif "government" in error_text:
            status = "GOVERNMENT_BLOCKED"

        else:
            status = "ERROR"

        log_exception(
            exc,
            "Failed to extract transcript"
        )

        return {

            "transcript_available": False,
            "transcript_language": None,
            "transcript_word_count": 0,
            "transcript_length_chars": 0,
            "transcript_text": None,
            "transcript_fetch_status": status,
            "transcript_error": str(exc)

        }


    #
    # Anything unexpected
    #

    except Exception as exc:

        logging.exception(
            "Transcript extraction failed: %s",
            video_id
        )

        return {

            "transcript_available": False,
            "transcript_language": None,
            "transcript_word_count": 0,
            "transcript_length_chars": 0,
            "transcript_text": None,
            "transcript_fetch_status": "ERROR",
            "transcript_error": str(exc)

        }


# =========================================================
# IMPORTANCE SCORING
# =========================================================

def calculate_relevance_score(
    keyword_group,
    video_title,
    video_description
):
    keyword_group = keyword_group or ""
    video_title = video_title or ""
    video_description = video_description or ""

    keyword_terms = [
        term.strip()
        for term in keyword_group.lower().split()
        if term.strip()
    ]

    if not keyword_terms:
        return 0.0

    search_text = (
        video_title
        + " "
        + video_description
    ).lower()

    matches = 0

    for term in keyword_terms:
        matches += search_text.count(term)

    relevance_score = min(
        matches * 10,
        50
    )

    return float(relevance_score)


def calculate_engagement_score(
    views,
    likes,
    comments
):
    views = views or 0
    likes = likes or 0
    comments = comments or 0

    score = (
        math.log10(views + 1)
        + math.log10(likes + 1)
        + math.log10(comments + 1)
    ) * 3

    return min(score, 30)


def calculate_duration_score(
    duration_minutes
):
    duration_minutes = duration_minutes or 0

    return min(
        duration_minutes / 3,
        20
    )


def calculate_importance(row, duration_minutes):
    relevance_score = calculate_relevance_score(
        row["keyword"],
        row["video_title"],
        row["video_description"]
    )

    engagement_score = calculate_engagement_score(
        row["video_view_count"],
        row["video_like_count"],
        row["video_comment_count"]
    )

    duration_score = calculate_duration_score(
        duration_minutes
    )

    importance_score = (
        relevance_score
        + engagement_score
        + duration_score
    )

    importance_score = round(
        importance_score,
        4
    )

    if importance_score >= 80:
        bucket = "HIGH"

    elif importance_score >= 50:
        bucket = "MEDIUM"

    else:
        bucket = "LOW"

    return importance_score, bucket


# =========================================================
# DATABASE
# =========================================================

if RETRY_IP_BLOCKED:
    
    print("\nRunning in RETRY MODE (IP_BLOCKED only)\n")

    SELECT_SQL = text("""
    SELECT *
    FROM youtube_videos
    WHERE transcript_fetch_status IN (
        'IP_BLOCKED',
        'NETWORK_ERROR',
        'PROCESSING',
        'ERROR'
    )
    LIMIT :batch_size
    """)

else:

    print("\nRunning in NORMAL MODE\n")

    SELECT_SQL = text("""
    SELECT *
    FROM youtube_videos
    WHERE transcript_fetch_status IS NULL
    LIMIT :batch_size
    """)

UPDATE_SQL = text("""
UPDATE youtube_videos
SET
    video_duration_seconds = :video_duration_seconds,
    video_duration_minutes = :video_duration_minutes,

    transcript_available = :transcript_available,
    transcript_language = :transcript_language,

    transcript_word_count = :transcript_word_count,
    transcript_length_chars = :transcript_length_chars,
    transcript_text = :transcript_text,

    importance_score = :importance_score,
    importance_bucket = :importance_bucket,

    last_transcript_attempt = :last_transcript_attempt,
    last_enrichment_attempt = :last_enrichment_attempt,

    updated_at = :updated_at,

    transcript_fetch_status = :transcript_fetch_status,
    transcript_error = :transcript_error

WHERE video_id = :video_id
""")


# =========================================================
# PROCESSING
# =========================================================

def enrich_video(row):
    
    logging.info(
        "Enriching %s",
        row["video_id"]
    )

    now = utc_now()

    transcript_data = {

        "transcript_available": False,
        "transcript_language": None,
        "transcript_word_count": 0,
        "transcript_length_chars": 0,
        "transcript_text": None,
        "transcript_fetch_status": "ERROR",
        "transcript_error": None

    }

    # Retry mode
    # Reuse stored duration/importance.
    # Watch page is still fetched internally to obtain
    # fresh captionTracks and INNERTUBE_CONTEXT.

    if RETRY_IP_BLOCKED:

        duration_seconds = row[
            "video_duration_seconds"
        ]

        duration_minutes = row[
            "video_duration_minutes"
        ]

        logging.info(
            "Retry mode - reusing stored duration."
        )

        transcript_data = fetch_transcript(
            row["video_id"]
        )

        print(
            f"    -> {transcript_data['transcript_fetch_status']}"
        )

        if transcript_data["transcript_available"]:
            print(
                f"       Language: {transcript_data['transcript_language']} | "
                f"Words: {transcript_data['transcript_word_count']:,}"
            )
        else:
            print(
                f"       Error: {transcript_data['transcript_error']}"
            )

        score = row["importance_score"]

        bucket = row["importance_bucket"]

    #
    # Normal mode
    #

    else:

        watch_data = fetch_watch_metadata(
            row["video_id"]
        )

        duration_seconds = watch_data[
            "duration_seconds"
        ]
        print(
            f"    Duration: {duration_seconds} sec"
        )

        duration_minutes = watch_data[
            "duration_minutes"
        ]

        transcript_data = fetch_transcript(
            row["video_id"],
            watch_data
        )

        print(
            f"    -> {transcript_data['transcript_fetch_status']}"
        )

        if transcript_data["transcript_available"]:
            print(
                f"       Language: {transcript_data['transcript_language']} | "
                f"Words: {transcript_data['transcript_word_count']:,}"
            )
        else:
            print(
                f"       Error: {transcript_data['transcript_error']}"
            )

        score, bucket = calculate_importance(
            row,
            duration_minutes
        )

    return {

        "video_id":
            row["video_id"],

        "video_duration_seconds":
            duration_seconds,

        "video_duration_minutes":
            duration_minutes,

        "transcript_available":
            transcript_data[
                "transcript_available"
            ],

        "transcript_language":
            transcript_data[
                "transcript_language"
            ],

        "transcript_word_count":
            transcript_data[
                "transcript_word_count"
            ],

        "transcript_length_chars":
            transcript_data[
                "transcript_length_chars"
            ],

        "transcript_text":
            transcript_data[
                "transcript_text"
            ],

        "importance_score":
            score,

        "importance_bucket":
            bucket,

        "last_transcript_attempt":
            now,

        "last_enrichment_attempt":
            now,

        "updated_at":
            now,

        "transcript_fetch_status":
            transcript_data[
                "transcript_fetch_status"
            ],

        "transcript_error":
            transcript_data[
                "transcript_error"
            ]
    }


def process_batch(logger):

    global PIPELINE_SUCCESSFUL_ITEMS

    with engine.begin() as conn:
        rows = conn.execute(
            SELECT_SQL,
            {
                "batch_size": BATCH_SIZE
            }
        ).mappings().all()

    logging.info(
        "Fetched %d rows",
        len(rows)
    )
    logger.increment_items_loaded(
        len(rows)
    )
    logger.increment_rows_collected(
        len(rows)
    )

    if not rows:
        return 0, 0

    updates = []
    merged_rows = []

    for idx, row in enumerate(rows, start=1):
        try:

            print(
                f"[{idx}/{len(rows)}] "
                f"{row['video_id']}"
            )
            logging.info(
                "[%d/%d] %s",
                idx,
                len(rows),
                row["video_id"]
            )
            logging.info(
                f"Processing video: {row['video_id']}"
            )

            result = enrich_video(
                row
            )

            updates.append(
                result
            )

            # Full row (original raw columns from the DB + the new
            # enrichment columns) for the merged JSONL -- the data
            # team wants one youtube_videos file with everything
            # filled in, not a separate enriched-only file.
            merged_rows.append(
                {**dict(row), **result}
            )
            PIPELINE_SUCCESSFUL_ITEMS += 1

            logger.increment_items_processed()
            print(
                f"    ✓ Saved to database\n"
            )

            time.sleep(
                random.uniform(
                    REQUEST_SLEEP_MIN,
                    REQUEST_SLEEP_MAX
                )
            )

        except Exception as exc:

            log_exception(
                exc,
                f"Failed to enrich video {row['video_id']}"
            )

    with engine.begin() as conn:
        for update_row in updates:
            conn.execute(
                UPDATE_SQL,
                update_row
            )

    # Merge the enriched rows into the same day's youtube_videos JSONL.
    videos_file = upsert_videos_jsonl(merged_rows)
    if videos_file:
        print(f"    Updated {len(merged_rows)} rows in {videos_file}")

    logger.increment_rows_inserted(
        len(updates)
    )

    logger.increment_video_metadata_upserted(
        len(updates)
    )

    logging.info(
        f"Batch completed. Updated {len(updates)} rows."
    )

    return len(rows), len(updates)


# =========================================================
# MAIN
# =========================================================

def main():

    global PIPELINE_LOGGER
    global PIPELINE_RECOVERABLE_ERRORS
    global PIPELINE_SUCCESSFUL_ITEMS

    logger = PipelineRunLogger(
        pipeline_name="video_metadata_enricher",
        item_type="VIDEO"
    )

    PIPELINE_LOGGER = logger

    PIPELINE_RECOVERABLE_ERRORS = 0

    PIPELINE_SUCCESSFUL_ITEMS = 0
    logger.start()

    # Ensure youtube_videos / youtube_comments exist.
    ensure_schema()

    logging.info(
        "========================================"
    )
    logging.info(
        "VIDEO METADATA ENRICHER STARTED"
    )

    total_processed = 0

    while True:
        try:
            loaded, updated = process_batch(
                logger
            )

            if loaded == 0:
                break

            total_processed += updated

        except Exception as exc:

            logger.exception(
                exc,
                "Video metadata enricher terminated unexpectedly"
            )

            logger.finish_failed(
                logger.map_exception(exc)
            )

            return

    if logger.items_loaded == 0:
    
        logger.finish_success(
            "No videos pending enrichment."
        )

    elif PIPELINE_RECOVERABLE_ERRORS > 0:
        
        logger.finish_partial_success(
            f"Successfully enriched "
            f"{PIPELINE_SUCCESSFUL_ITEMS} video(s) "
            f"with {PIPELINE_RECOVERABLE_ERRORS} recoverable error(s)."
        )

    else:

        logger.finish_success(
            "Video metadata enrichment completed successfully."
        )


if __name__ == "__main__":
    main()