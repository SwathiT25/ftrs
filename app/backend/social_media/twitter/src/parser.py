"""
parser.py
---------
Turns raw EnsembleData JSON (for user_info and user_tweets) into clean,
flat Python dicts matching the fields the project needs.

EnsembleData's Twitter payloads mirror X's internal GraphQL structure
fairly closely, but exact key names/nesting can vary slightly between
API versions. Every getter below is defensive: it tries several
plausible key paths and falls back to None rather than raising, so a
minor schema drift degrades gracefully (missing field) instead of
crashing the whole run. If you hit consistently-missing fields, open
one raw JSON file in output/raw_json/ and adjust the key paths here.

NOTE: This module has no knowledge of requests/HTTP — it is a pure
functions module, which makes it easy to unit test independently of
the network.
"""

from typing import Any, Optional
from logger import get_logger

log = get_logger(__name__)


# --------------------------------------------------------------------------
# Small helpers for safe, defensive nested lookups
# --------------------------------------------------------------------------
def _get(d: Any, *path, default=None):
    """Walk a nested dict/list path, returning `default` if anything's missing."""
    cur = d
    for key in path:
        if cur is None:
            return default
        if isinstance(key, int):
            if isinstance(cur, list) and -len(cur) <= key < len(cur):
                cur = cur[key]
            else:
                return default
        else:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return default
    return cur if cur is not None else default


def _first_present(d: dict, *keys, default=None):
    """Return the first key in `keys` that exists (and is not None) in d."""
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return default


# --------------------------------------------------------------------------
# USER INFO parsing
# --------------------------------------------------------------------------
def parse_user_info(raw: dict) -> dict:
    """
    Normalize a raw `user_info` API response into:
        username, display_name, verified, followers_count, following_count,
        bio, location, join_date

    NOTE: bio/location/join_date all come from this SAME user_info response
    (X's "legacy" profile object) -- no extra API call or unit cost needed.
    """
    # Some responses wrap the profile under "data" / "user" / "result" / "legacy"
    node = _first_present(raw, "data", default=raw)
    node = node.get("user", node) if isinstance(node, dict) else node
    node = node.get("result", node) if isinstance(node, dict) else node
    legacy = node.get("legacy", node) if isinstance(node, dict) else {}

    username = _first_present(legacy, "screen_name", default=_first_present(node, "username", "screen_name"))
    display_name = _first_present(legacy, "name", default=_first_present(node, "name", "display_name"))
    verified = _first_present(node, "is_blue_verified", "verified", default=_first_present(legacy, "verified", default=False))
    followers = _first_present(legacy, "followers_count", default=_first_present(node, "followers_count"))
    following = _first_present(legacy, "friends_count", "following_count", default=_first_present(node, "following_count"))

    # Profile bio text (X calls this "description")
    bio = _first_present(legacy, "description", default=_first_present(node, "description", "bio"))

    # Free-text location the user put on their profile (not geo-verified)
    location = _first_present(legacy, "location", default=_first_present(node, "location"))

    # Account creation date -- NOT the same as a tweet's created_at.
    # X's legacy object uses "created_at" for this at the profile level.
    join_date = _first_present(legacy, "created_at", default=_first_present(node, "created_at", "join_date"))

    # Numeric account id -- same value main.py already extracts separately
    # for the user_tweets call, exposed here too so callers don't have to
    # duplicate that lookup.
    rest_id = _first_present(node, "rest_id", default=_first_present(raw, "rest_id"))

    # Profile photo URL. X returns the small "_normal" (48x48) size by
    # default -- swap "_normal" for "_400x400" (or drop it entirely) in the
    # URL yourself later if you want a bigger image; we store it as-is here.
    profile_picture = _first_present(legacy, "profile_image_url_https", default=_first_present(node, "profile_image_url_https"))

    return {
        "username": username,
        "display_name": display_name,
        "verified": bool(verified) if verified is not None else None,
        "followers_count": followers,
        "following_count": following,
        "bio": bio,
        "location": location,
        "join_date": join_date,
        "rest_id": rest_id,
        "profile_picture": profile_picture,
    }


# --------------------------------------------------------------------------
# USER TWEETS parsing
# --------------------------------------------------------------------------
def _extract_tweet_list(raw_page: dict) -> list:
    """
    Locate the list of individual tweet objects inside one raw page of
    the user_tweets response. Tries a handful of common shapes.
    """
    candidates = [
        _get(raw_page, "data"),
        _get(raw_page, "data", "tweets"),
        _get(raw_page, "data", "data"),
        _get(raw_page, "tweets"),
        _get(raw_page, "results"),
    ]
    for c in candidates:
        if isinstance(c, list):
            return c
    return []


def _entities(tweet: dict) -> dict:
    return _first_present(tweet, "entities", default={}) or {}


def _extract_hashtags(tweet: dict) -> str:
    tags = _get(_entities(tweet), "hashtags") or []
    names = []
    for t in tags:
        if isinstance(t, dict):
            names.append(t.get("text") or t.get("tag") or "")
        elif isinstance(t, str):
            names.append(t)
    return ",".join(n for n in names if n)


def _extract_keywords(tweet: dict) -> str:
    """
    Same hashtags as _extract_hashtags(), but formatted with a leading '#'
    (e.g. "Neet" -> "#Neet"), comma-separated if there's more than one.
    Empty string if the tweet has no hashtags at all.
    """
    raw = _extract_hashtags(tweet)
    if not raw:
        return ""
    return ",".join(f"#{tag}" for tag in raw.split(","))


def _extract_mentions(tweet: dict) -> str:
    mentions = _get(_entities(tweet), "user_mentions") or []
    names = []
    for m in mentions:
        if isinstance(m, dict):
            names.append(m.get("screen_name") or "")
    return ",".join(n for n in names if n)


def _extract_urls(tweet: dict) -> str:
    urls = _get(_entities(tweet), "urls") or []
    out = []
    for u in urls:
        if isinstance(u, dict):
            out.append(u.get("expanded_url") or u.get("url") or "")
    return ",".join(u for u in out if u)


def _extract_media(tweet: dict) -> tuple:
    """Returns (media_urls_csv, media_type)."""
    media = _get(_entities(tweet), "media") or _get(tweet, "extended_entities", "media") or []
    urls, types = [], set()
    for m in media:
        if not isinstance(m, dict):
            continue
        media_type = m.get("type", "")
        types.add(media_type)
        if media_type == "photo":
            urls.append(m.get("media_url_https") or m.get("media_url") or "")
        else:
            # video / animated_gif — grab the highest-bitrate variant if present
            variants = _get(m, "video_info", "variants") or []
            mp4_variants = [v for v in variants if isinstance(v, dict) and v.get("content_type") == "video/mp4"]
            if mp4_variants:
                best = max(mp4_variants, key=lambda v: v.get("bitrate", 0))
                urls.append(best.get("url", ""))
            else:
                urls.append(m.get("media_url_https") or m.get("media_url") or "")
    return ",".join(u for u in urls if u), ",".join(sorted(t for t in types if t))


def _extract_attachments_list(tweet: dict) -> list:
    """
    Structured version of _extract_media(), one dict per attachment instead
    of two flattened CSV strings. Shape: [{"type": "photo", "url": "..."}]
    -- this is what feeds the Postgres `attachments` jsonb column.
    """
    media = _get(_entities(tweet), "media") or _get(tweet, "extended_entities", "media") or []
    attachments = []
    for m in media:
        if not isinstance(m, dict):
            continue
        media_type = m.get("type", "")
        if media_type == "photo":
            url = m.get("media_url_https") or m.get("media_url") or ""
        else:
            variants = _get(m, "video_info", "variants") or []
            mp4_variants = [v for v in variants if isinstance(v, dict) and v.get("content_type") == "video/mp4"]
            if mp4_variants:
                url = max(mp4_variants, key=lambda v: v.get("bitrate", 0)).get("url", "")
            else:
                url = m.get("media_url_https") or m.get("media_url") or ""
        if url:
            attachments.append({"type": media_type or "unknown", "url": url})
    return attachments


def _extract_hashtags_list(tweet: dict) -> list:
    """Same hashtags as _extract_hashtags(), as a plain list instead of a CSV string."""
    raw = _extract_hashtags(tweet)
    return raw.split(",") if raw else []


def _extract_mentions_list(tweet: dict) -> list:
    """Same mentions as _extract_mentions(), as a plain list instead of a CSV string."""
    raw = _extract_mentions(tweet)
    return raw.split(",") if raw else []


def _extract_external_links_list(tweet: dict) -> list:
    """Same links as _extract_urls(), as a plain list instead of a CSV string."""
    raw = _extract_urls(tweet)
    return raw.split(",") if raw else []


def _extract_parent_tweet_id(tweet: dict) -> Optional[str]:
    """The tweet_id being replied to, if this tweet is a reply. None otherwise."""
    return _first_present(tweet, "in_reply_to_status_id_str", default=tweet.get("in_reply_to_status_id_str"))


def _extract_bookmark_count(tweet: dict) -> Optional[int]:
    """
    X added bookmark counts fairly recently and not every API
    version/response includes it -- returns None (unknown) rather than 0
    when it's genuinely missing, so "0 bookmarks" and "not reported" stay
    distinguishable.
    """
    return _first_present(tweet, "bookmark_count", default=None)


def _extract_is_ad(tweet: dict) -> bool:
    """
    Best-effort promoted/ad-tweet detection. NOTE: EnsembleData's user-timeline
    endpoint reflects a normal profile timeline, which X generally does not
    populate with promoted tweets (those are served via separate ad-placement
    surfaces) -- so this will realistically almost always be False. Kept as a
    defensive check in case a promoted marker ever does show up.
    """
    return bool(_first_present(tweet, "promoted_metadata", "is_promoted", default=False))


def _content_type_for(is_reply: bool, is_retweet: bool, is_quote: bool) -> str:
    """
    Single-label category for the post, in priority order. A tweet could
    technically be more than one of these at once (e.g. a quote-reply) --
    priority here is quote > retweet > reply > tweet, since "quote" is the
    most specific/informative label when there's overlap.
    """
    if is_quote:
        return "quote"
    if is_retweet:
        return "retweet"
    if is_reply:
        return "reply"
    return "tweet"


def _unwrap_timeline_entry(tweet: dict) -> dict:
    """
    EnsembleData's user_tweets response wraps each tweet inside a Twitter
    GraphQL timeline entry -- the actual tweet object (with 'legacy' /
    'rest_id' on it) lives at item.content.itemContent.tweet_results.result,
    not on the raw list item itself. Some tweets (e.g. ones with visibility
    restrictions) wrap one level further under a 'tweet' key
    ("TweetWithVisibilityResults"). Falls back to the original object
    unchanged if this nested path isn't present, so flatter/already-unwrapped
    response shapes keep working too.
    """
    result = _get(tweet, "content", "itemContent", "tweet_results", "result")
    if not isinstance(result, dict):
        return tweet
    inner = result.get("tweet")
    return inner if isinstance(inner, dict) else result


def parse_tweet(tweet: dict, source_username: str, author_info: Optional[dict] = None) -> Optional[dict]:
    """
    Normalize a single raw tweet object into the flat schema the project
    stores. Returns None if the object doesn't look like a real tweet
    (defensive guard against unexpected list items).

    author_info (optional): {"author_id", "author_name", "author_url",
    "author_profile_picture", "is_verified"} -- profile-level fields fetched
    once per username per cycle (via user_info) and denormalized onto every
    tweet row here, same pattern as `username` already is.
    """
    if not isinstance(tweet, dict):
        return None

    tweet = _unwrap_timeline_entry(tweet)

    legacy = tweet.get("legacy", tweet)  # some payloads nest under "legacy"

    tweet_id = _first_present(legacy, "id_str", "id", default=_first_present(tweet, "id_str", "id"))
    if tweet_id is None:
        return None

    tweet_text = _first_present(legacy, "full_text", "text", default=_first_present(tweet, "full_text", "text"))
    created_at = _first_present(legacy, "created_at", default=tweet.get("created_at"))
    language = _first_present(legacy, "lang", default=tweet.get("lang"))
    conversation_id = _first_present(legacy, "conversation_id_str", default=tweet.get("conversation_id_str"))

    likes = _first_present(legacy, "favorite_count", default=tweet.get("favorite_count"))
    replies = _first_present(legacy, "reply_count", default=tweet.get("reply_count"))
    retweets = _first_present(legacy, "retweet_count", default=tweet.get("retweet_count"))
    quotes = _first_present(legacy, "quote_count", default=tweet.get("quote_count"))
    views = _first_present(tweet, "views", default=None)
    if isinstance(views, dict):
        views = views.get("count")

    hashtags = _extract_hashtags(legacy if legacy else tweet)
    keyword = _extract_keywords(legacy if legacy else tweet)
    mentions = _extract_mentions(legacy if legacy else tweet)
    urls = _extract_urls(legacy if legacy else tweet)
    media_urls, media_type = _extract_media(legacy if legacy else tweet)
    attachments_list = _extract_attachments_list(legacy if legacy else tweet)
    hashtags_list = _extract_hashtags_list(legacy if legacy else tweet)
    mentions_list = _extract_mentions_list(legacy if legacy else tweet)
    external_links_list = _extract_external_links_list(legacy if legacy else tweet)
    parent_tweet_id = _extract_parent_tweet_id(legacy if legacy else tweet)
    bookmark_count = _extract_bookmark_count(legacy if legacy else tweet)
    is_ad = _extract_is_ad(legacy if legacy else tweet)

    is_reply = bool(_first_present(legacy, "in_reply_to_status_id_str", default=tweet.get("in_reply_to_status_id_str")))
    is_retweet = bool(_first_present(legacy, "retweeted_status_result", default=tweet.get("retweeted_status_result"))) or \
        str(tweet_text or "").startswith("RT @")
    is_quote = bool(_first_present(legacy, "is_quote_status", default=tweet.get("is_quote_status")))
    is_video = media_type in ("video", "animated_gif") if media_type else False

    tweet_url = f"https://twitter.com/{source_username}/status/{tweet_id}"
    author_info = author_info or {}

    return {
        # User info (denormalized onto every tweet row for convenience)
        "username": source_username,
        # Tweet info
        "tweet_id": str(tweet_id),
        "tweet_text": tweet_text,
        "created_at": created_at,
        "language": language,
        "tweet_url": tweet_url,
        "post_url": tweet_url,  # alias -- same value, matches the Postgres column name
        "conversation_id": conversation_id,
        # Engagement
        "likes_count": likes,
        "replies_count": replies,
        "retweets_count": retweets,
        "quotes_count": quotes,
        "views_count": views,
        "bookmark_count": bookmark_count,
        # Content (CSV-string versions, used by the local SQLite/Excel/JSON output)
        "hashtags": hashtags,
        "keyword": keyword,
        "mentions": mentions,
        "urls": urls,
        "media_urls": media_urls,
        "media_type": media_type,
        # Content (list/dict versions, used by the Postgres jsonb columns)
        "hashtags_list": hashtags_list,
        "mentions_list": mentions_list,
        "external_links_list": external_links_list,
        "attachments_list": attachments_list,
        "entities": {
            "hashtags": hashtags_list,
            "mentions": mentions_list,
            "urls": external_links_list,
            "media": attachments_list,
        },
        # Metadata
        "is_reply": is_reply,
        "is_retweet": is_retweet,
        "is_quote": is_quote,
        "is_video": is_video,
        "is_ad": is_ad,
        "parent_tweet_id": parent_tweet_id,
        "content_type": _content_type_for(is_reply, is_retweet, is_quote),
        # Author info denormalized from the one-per-cycle user_info call
        "author_id": author_info.get("author_id"),
        "author_username": source_username,
        "author_name": author_info.get("author_name"),
        "author_url": author_info.get("author_url"),
        "author_profile_picture": author_info.get("author_profile_picture"),
        "is_verified": author_info.get("is_verified"),
    }


def parse_user_tweets_page(raw_page: dict, source_username: str, author_info: Optional[dict] = None) -> list:
    """Parse every tweet in one raw API page into a list of flat dicts."""
    tweets_raw = _extract_tweet_list(raw_page)
    parsed = []
    for t in tweets_raw:
        row = parse_tweet(t, source_username, author_info=author_info)
        if row:
            parsed.append(row)
        else:
            log.debug("Skipped an unparseable tweet entry for %s", source_username)
    return parsed
