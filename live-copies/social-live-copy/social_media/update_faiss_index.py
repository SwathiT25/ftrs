"""Single source of truth for how each platform table maps into the
retrieval layer: primary key, embedded text, keyword-search column,
and the timestamp/engagement/hashtag/language fields useful for filtering,
ranking, and citation.

Every platform here has a `vector(1024)` embedding column already populated
(see ../../scripts/embed_ingest.py) and a generated `text_search` tsvector
column with a GIN index (see migration in the project setup notes) for the
keyword side of hybrid retrieval.

Metadata coverage is NOT uniform across platforms - this is a fact about
the underlying schema, not an oversight. e.g. reddit_posts has no
engagement/hashtag columns at all (the schema simply doesn't carry them);
youtube_videos has three engagement metrics plus a pre-computed
importance_score; snapchat/telegram carry `language` but most others don't.
Downstream code (evidence.py, evidence_format.py) must treat every one of
these as optional and degrade gracefully, not assume presence.

Note on telegram `views`/`forwards` and youtube_videos `video_view_count`: these
are already mapped into `engagement_cols` below, so the Postgres retrieval path
reports them correctly. The gap where they were missing from `engagement` was in
the separate `metadata_index.jsonl` sample export (they sat in its `extra_fields`
bucket) - that export is not what this pipeline reads, so nothing to fix here.
"""
from dataclasses import dataclass, field

# --- Text-search language handling ------------------------------------------
# Postgres text-search config per content language. Anything unmapped - including
# telegram's literal "unknown" sentinel - resolves to SIMPLE_TSCONFIG, which does no
# stemming and no stopword removal, so it degrades to exact-token matching instead of
# running an English stemmer over non-English text.
SIMPLE_TSCONFIG = "simple"
LANGUAGE_TSCONFIG: dict[str, str] = {
    "en": "english", "eng": "english", "english": "english",
    "ru": "russian", "rus": "russian", "russian": "russian",
    "es": "spanish", "spa": "spanish", "spanish": "spanish",
    "fr": "french", "fra": "french", "french": "french",
    "de": "german", "deu": "german", "german": "german",
    "pt": "portuguese", "por": "portuguese", "portuguese": "portuguese",
    "it": "italian", "ita": "italian", "italian": "italian",
    "nl": "dutch", "nld": "dutch", "dutch": "dutch",
    "tr": "turkish", "tur": "turkish", "turkish": "turkish",
    "da": "danish", "fi": "finnish", "hu": "hungarian", "no": "norwegian",
    "ro": "romanian", "sv": "swedish",
    # Hindi and the other Indic languages in this corpus have no bundled Postgres
    # stemmer, so 'simple' is the correct config for them, not a degraded fallback.
}

# Literal values that mean "language unknown" rather than naming a language.
# telegram_posts stores the string "unknown" instead of NULL (verified against real
# rows) - looking up a regconfig literally named "unknown" would raise.
LANGUAGE_SENTINELS: frozenset[str] = frozenset(
    {"unknown", "und", "unk", "none", "null", "n/a", ""}
)

# Platforms known to hold zero rows. Their tools short-circuit and never touch
# Postgres. Deliberately kept OUT of PLATFORMS so no generated SQL can target a
# table that may not even exist in the schema.
EMPTY_PLATFORMS: frozenset[str] = frozenset({"whatsapp_posts"})


def tsconfig_for_language(language: str | None) -> str:
    """Maps a row's language value to a Postgres regconfig name.

    NULL, sentinel values ("unknown", "und", ...) and unrecognized languages all
    resolve to 'simple' rather than raising or silently applying English stemming
    to non-English text.
    """
    if not language:
        return SIMPLE_TSCONFIG
    key = language.strip().lower()
    if key in LANGUAGE_SENTINELS:
        return SIMPLE_TSCONFIG
    return LANGUAGE_TSCONFIG.get(key, SIMPLE_TSCONFIG)


@dataclass(frozen=True)
class PlatformSpec:
    table: str
    platform: str
    pk_col: str
    embedded_text_col: str          # column holding the exact text that was embedded
    text_search_col: str = "text_search"
    embedding_col: str = "embedding"
    url_col: str | None = None      # for citation; None if pk itself is a URL
    timestamp_col: str | None = None
    author_col: str | None = None
    keyword_col: str | None = None  # platform's own "keyword"/search-term field, if present
    hashtags_col: str | None = None       # jsonb array column, if present
    language_col: str | None = None
    verified_col: str | None = None       # boolean "is this author/account verified"
    importance_col: str | None = None     # pre-computed importance score, youtube_videos only
    # normalized metric name -> actual column name, e.g. {"likes": "likes_count"}
    engagement_cols: dict[str, str] = field(default_factory=dict)

    # --- Data-quality quirks ------------------------------------------------
    # These describe facts about the *data*, not the schema, and live here so no
    # consumer needs an `if platform == "reddit"` branch. Kept on PlatformSpec rather
    # than in a parallel PLATFORM_QUIRKS dict on purpose: this module is already the
    # single source of truth for these ten platforms, and two registries covering the
    # same platforms would drift apart.

    # True when timestamp_col is populated from scrape time rather than real post time.
    # Recency decay still applies, but evidence items carry the flag so a downstream
    # agent can't present "posted 2 days ago" as fact.
    timestamp_is_estimated: bool = False
    # "date_only" when timestamps are midnight-normalized dates, making sub-day
    # recency differences noise rather than signal.
    timestamp_precision: str = "exact"   # "exact" | "date_only"
    # False when the platform carries no usable engagement signal. Such platforms get
    # NEUTRAL engagement weighting downstream, never zero - a schema or collection gap
    # must not read as "nobody engaged with this". Note this is a hint: the
    # authoritative per-row signal is the `engagement_available` flag that
    # evidence.py sets from what the row actually returned.
    has_engagement_signal: bool = True

    def engagement_keys(self) -> list[str]:
        """Normalized metric names this platform can supply, e.g. ["likes", "views"]."""
        return list(self.engagement_cols.keys())


PLATFORMS: dict[str, PlatformSpec] = {
    "facebook_posts": PlatformSpec(
        # pk_col is the surrogate "id", not "url" - the same post can legitimately reappear
        # under a different "keywords" search, so url alone can't be the identity column
        # (see uq_facebook_url_keywords UNIQUE(url, keywords) instead). url_col is now explicit
        # since it can no longer fall back to pk_col for citations.
        table="facebook_posts", platform="facebook", pk_col="id",
        embedded_text_col="post_text", url_col="url",
        timestamp_col="timestamp", author_col="author_name", keyword_col="keywords",
        verified_col="is_verified",
        engagement_cols={"reactions": "reactions_count", "comments": "comments_count",
                          "shares": "shares_count"},
    ),
    "instagram_posts": PlatformSpec(
        table="instagram_posts", platform="instagram", pk_col="id",
        embedded_text_col="caption", url_col="post_url",
        timestamp_col="posted_at", author_col="user_name", keyword_col="keyword",
        hashtags_col="hashtags", verified_col="is_verified",
        engagement_cols={"likes": "likes_count", "comments": "comment_count",
                          "shares": "shares_count"},
    ),
    "pinterest_posts": PlatformSpec(
        table="pinterest_posts", platform="pinterest", pk_col="id",
        embedded_text_col="title", url_col="pin_url",
        timestamp_col="posted_at", author_col="creator_name", keyword_col="keyword",
        hashtags_col="hashtags",
        engagement_cols={"comments": "comment_count"},
    ),
    "reddit_posts": PlatformSpec(
        table="reddit_posts", platform="reddit", pk_col="id",
        embedded_text_col="title", url_col="url",
        timestamp_col="posted_at", author_col="author", keyword_col="keyword",
        # No hashtags/engagement columns exist in this schema at all - not an omission.
        has_engagement_signal=False,
        # Verified against real rows: raw posted_at is NULL on every sampled row and the
        # stored value matches scraped_at to the microsecond. So recency for reddit
        # measures time-since-scrape, not time-since-post. Flagged rather than silently
        # trusted - Synthesis must not present it as a real posting time.
        timestamp_is_estimated=True,
    ),
    "snapchat_posts": PlatformSpec(
        table="snapchat_posts", platform="snapchat", pk_col="id",
        embedded_text_col="caption", url_col="spotlight_url",
        timestamp_col="posted_at", author_col="creator", keyword_col="keyword",
        hashtags_col="hashtags", language_col="language",
        engagement_cols={"views": "view_count", "likes": "likes", "comments": "comments",
                          "shares": "shares"},
        # The columns above exist, but every sampled row has them all NULL - a
        # collection gap, not a schema gap. Marked so weighting stays neutral. If real
        # snapchat engagement ever lands, flip this back; the per-row
        # `engagement_available` flag is the authoritative runtime signal either way.
        has_engagement_signal=False,
    ),
    "telegram_posts": PlatformSpec(
        table="telegram_posts", platform="telegram", pk_col="id",
        embedded_text_col="text", url_col="post_url",
        timestamp_col="posted_at", author_col="channel_name", keyword_col=None,
        language_col="language",
        engagement_cols={"views": "views", "forwards": "forwards"},
    ),
    "linkedin_posts": PlatformSpec(
        # Same reasoning as facebook_posts above: pk_col is the surrogate "id", not "post_url" -
        # see uq_linkedin_posturl_keyword UNIQUE(post_url, keyword).
        table="linkedin_posts", platform="linkedin", pk_col="id",
        embedded_text_col="main_text", url_col="post_url",
        timestamp_col="posted_at", author_col="author_page", keyword_col="keyword",
        hashtags_col="hashtags",
        engagement_cols={"comments": "comment_count", "reactions": "reaction_count"},
        # Verified: every sampled posted_at is midnight-normalized (date only, no time
        # of day) - the raw schema carries a separate `date_confidence` field for
        # exactly this reason. Sub-day recency differences here are artifacts.
        timestamp_precision="date_only",
    ),
    "twitter_posts": PlatformSpec(
        # tweet_id already has its own standalone UNIQUE constraint (twitter_posts_tweet_id_key),
        # confirmed empirically clean (18,959 total = 18,959 distinct tweet_ids, zero duplicates)
        # unlike facebook/linkedin/reddit/instagram/telegram before their fixes - no dedup needed
        # here. pk_col is still the surrogate "id" for consistency with the rest of the registry.
        table="twitter_posts", platform="twitter", pk_col="id",
        embedded_text_col="text", url_col="post_url",
        timestamp_col="posted_at", author_col="author_username", keyword_col="keyword",
        hashtags_col="hashtags", language_col="language", verified_col="is_verified",
        engagement_cols={"likes": "like_count", "retweets": "retweet_count",
                          "replies": "reply_count", "impressions": "impression_count",
                          "bookmarks": "bookmark_count", "quotes": "quote_count"},
    ),
    "youtube_comments": PlatformSpec(
        table="youtube_comments", platform="youtube_comment", pk_col="comment_id",
        embedded_text_col="comment_text",
        # Citation should link to the video the comment is on, not the comment_id itself -
        # YouTube has no reliable public URL scheme for deep-linking a specific comment, so the
        # video page is the most useful citable link. video_id lives directly on this row (FK to
        # youtube_videos), no join needed.
        url_col="('https://www.youtube.com/watch?v=' || video_id)",
        timestamp_col="published_at", author_col="author_display_name", keyword_col=None,
        engagement_cols={"likes": "like_count"},
    ),
    # Video-level document type: title + description embedded; transcript is
    # keyword-searchable (text_search) but not embedded - see architecture doc.
    "youtube_videos": PlatformSpec(
        table="youtube_videos", platform="youtube_video", pk_col="video_id",
        embedded_text_col="video_title", url_col="video_url",
        timestamp_col="video_published_at", author_col="channel_name", keyword_col="keyword",
        verified_col="is_verified", importance_col="importance_score",
        engagement_cols={"views": "video_view_count", "likes": "video_like_count",
                          "comments": "video_comment_count"},
    ),
}
