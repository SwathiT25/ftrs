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
    # The single column this platform's PRIMARY text lives in. Note this is NOT
    # necessarily all the text that was embedded or indexed - see display_text_expr.
    embedded_text_col: str
    # SQL expression for the text shown to the Analyst as an evidence item. Defaults
    # to `embedded_text_col` when the two are the same.
    #
    # They are NOT the same on 5 platforms, and the difference was silently costing
    # most of the evidence: `ingestion/embed_ingest.py` embeds a CONCATENATION
    # (reddit `title || body`, youtube_videos `video_title || video_description`,
    # snapchat/linkedin/pinterest likewise) and each `text_search` tsvector covers
    # the same or more, but the evidence projection selected only the single column.
    # Measured: reddit showed 65 of 3,241 matched characters (26,577 of 31,531 rows
    # affected), youtube_videos 77 of 1,672. So retrieval matched on a post's body
    # and the Analyst was handed only its title - which also capped notable_quotes at
    # quoting titles and meant EVIDENCE_TEXT_CAP was never reached.
    #
    # Keep these in step with `embed_ingest.py::TABLES`, which is the source of truth
    # for what was actually embedded.
    display_text_expr: str | None = None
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
    # True when timestamp_col EXISTS but is unpopulated, so no row can satisfy a date
    # predicate. Distinct from timestamp_is_estimated ("populated but measures the
    # wrong moment"): both suppress date filtering, but only `estimated` also means
    # the value must not be presented as a real posting time. Conflating them would
    # either tell the Analyst a NULL timestamp is a misleading one, or leave a
    # platform silently filtered out of every date-scoped query.
    timestamp_missing: bool = False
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

    def text_expr(self) -> str:
        """SQL expression for the evidence text - the full matched text, not just
        the primary column. See `display_text_expr`."""
        return self.display_text_expr or self.embedded_text_col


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
        # embed_ingest embeds title || description, and the tsvector covers both.
        display_text_expr="btrim(coalesce(title,'') || ' ' || coalesce(description,''))",
        timestamp_col="posted_at", author_col="creator_name", keyword_col="keyword",
        hashtags_col="hashtags",
        engagement_cols={"comments": "comment_count"},
        # posted_at is populated on 0 of 593 rows (measured). The column exists but
        # holds nothing, which is different from reddit's "populated but untrustworthy"
        # - hence a separate flag. Without this, a date-scoped query applies
        # `posted_at >= X`, which NULL never satisfies, silently removing the whole
        # platform from the results.
        timestamp_missing=True,
    ),
    "reddit_posts": PlatformSpec(
        table="reddit_posts", platform="reddit", pk_col="id",
        embedded_text_col="title", url_col="url",
        # The big one: embed_ingest embeds title || body and the tsvector covers both,
        # but only `title` was ever shown - 65 of 3,241 matched chars on average,
        # across 26,577 of 31,531 rows. Retrieval matched a post's body and the
        # Analyst saw its headline.
        display_text_expr="btrim(coalesce(title,'') || E'\n' || coalesce(body,''))",
        timestamp_col="posted_at", author_col="author", keyword_col="keyword",
        # No hashtags/engagement columns exist in this schema at all - not an omission.
        has_engagement_signal=False,
        # NOT estimated. The previous comment here claimed posted_at was NULL on every
        # sampled row and that the stored value matched scraped_at to the microsecond;
        # re-measured against live data, posted_at is populated on 30,748 of 31,531
        # rows and ZERO rows have posted_at = scraped_at. Leaving it True exempted
        # reddit from date filtering entirely (query_scope.sql_filter) and told the
        # Analyst never to make a temporal claim about the largest text corpus here.
        timestamp_is_estimated=False,
    ),
    "snapchat_posts": PlatformSpec(
        table="snapchat_posts", platform="snapchat", pk_col="id",
        embedded_text_col="caption", url_col="spotlight_url",
        # embed_ingest embeds title || caption; the tsvector covers both.
        display_text_expr="btrim(coalesce(title,'') || ' ' || coalesce(caption,''))",
        timestamp_col="posted_at", author_col="creator", keyword_col="keyword",
        hashtags_col="hashtags", language_col="language",
        engagement_cols={"views": "view_count", "likes": "likes", "comments": "comments",
                          "shares": "shares"},
        # Engagement HAS landed since the previous comment was written (it claimed
        # every sampled row was NULL): measured comments 10,862, likes 7,115,
        # view_count 4,295, shares 4,124 of 11,071 rows. While this was False,
        # evidence.py rendered `engagement=not-tracked-on-this-platform`, which the
        # Analyst prompt reads as an absence of MEASUREMENT and refuses to compare.
        has_engagement_signal=True,
        # All 10,869 populated timestamps are exactly midnight (measured), so the
        # time-of-day is an artifact - same situation as linkedin.
        timestamp_precision="date_only",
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
        # embed_ingest embeds title || main_text; the tsvector covers both.
        display_text_expr="btrim(coalesce(title,'') || E'\n' || coalesce(main_text,''))",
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
        # embed_ingest embeds video_title || video_description (deliberately NOT the
        # transcript). 77 of 1,672 matched chars were shown, on 5,631 of 5,752 rows.
        display_text_expr=("btrim(coalesce(video_title,'') || E'\n' || "
                            "coalesce(video_description,''))"),
        timestamp_col="video_published_at", author_col="channel_name", keyword_col="keyword",
        verified_col="is_verified", importance_col="importance_score",
        engagement_cols={"views": "video_view_count", "likes": "video_like_count",
                          "comments": "video_comment_count"},
    ),
}
