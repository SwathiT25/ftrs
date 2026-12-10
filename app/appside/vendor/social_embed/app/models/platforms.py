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
# whatsapp_posts moved OUT of this set 2026-08-10: ingest.py now populates it
# (157 rows) and it has real embedding/text_search columns + a GIN index
# (added the same day) -- see its PlatformSpec entry below.
EMPTY_PLATFORMS: frozenset[str] = frozenset()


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
    "whatsapp_posts": PlatformSpec(
        # Added 2026-08-10 alongside the DB migration that gave this table real
        # embedding/text_search columns (see EMPTY_PLATFORMS note above). pk_col
        # is the surrogate "id" -- message_id has no unique/exclusion constraint
        # on the live table (verified against information_schema), so it can't
        # serve as a citation-stable identity column the way tweet_id does.
        # No post_url exists for WhatsApp Web channel messages -- url_col stays
        # unset (None), same as youtube_comments falling back to a constructed
        # link, except here there is genuinely nothing to link to.
        table="whatsapp_posts", platform="whatsapp", pk_col="id",
        embedded_text_col="text",
        timestamp_col="posted_at", author_col="channel_id", keyword_col=None,
        language_col="language",
        # No hashtag/engagement columns exist in this schema at all -- not an
        # omission, same reasoning as reddit_posts above.
        has_engagement_signal=False,
    ),
    "mastodon_posts": PlatformSpec(
        # id is Mastodon's own status id (VARCHAR(50) PRIMARY KEY on the live
        # table) -- a trustworthy natural key, same reasoning as
        # twitter_posts' tweet_id above, so pk_col is the real id column
        # rather than a surrogate.
        table="mastodon_posts", platform="mastodon", pk_col="id",
        embedded_text_col="content_text", url_col="url",
        timestamp_col="created_at", author_col="account_display_name",
        keyword_col="matched_hashtag", hashtags_col="tags", language_col="language",
        # No blue-check-style verification concept on Mastodon (account_bot
        # flags automated accounts, not a verified/authentic distinction),
        # so verified_col stays unset like reddit_posts/telegram_posts.
        engagement_cols={"reblogs": "reblogs_count", "favourites": "favourites_count",
                          "replies": "replies_count"},
    ),
    "truthsocial_posts": PlatformSpec(
        # post_id is Truth Social's own status id (VARCHAR(50) PRIMARY KEY on
        # the live table) -- a trustworthy natural key, same reasoning as
        # mastodon_posts' id / twitter_posts' tweet_id above, so pk_col is
        # the real id column rather than a surrogate.
        table="truthsocial_posts", platform="truth_social", pk_col="post_id",
        embedded_text_col="text_plain", url_col="url",
        timestamp_col="created_at", author_col="author_display_name",
        keyword_col="matched_variant",
        # No language column on this table (collector.py doesn't detect one),
        # and no blue-check-style verification concept exposed by the
        # collector -- language_col / verified_col stay unset like
        # mastodon_posts / reddit_posts / telegram_posts.
        engagement_cols={"replies": "replies_count", "reblogs": "reblogs_count",
                          "favourites": "favourites_count"},
    ),
    "tiktok_posts": PlatformSpec(
        # post_id is TikTok's own aweme_id (VARCHAR(64) PRIMARY KEY on the
        # live table) -- a trustworthy natural key, same reasoning as
        # mastodon_posts' id / truthsocial_posts' post_id above, so pk_col
        # is the real id column rather than a surrogate.
        table="tiktok_posts", platform="tiktok", pk_col="post_id",
        embedded_text_col="desc", url_col="video_url",
        timestamp_col="create_time_local", author_col="author_nickname",
        keyword_col="keyword", language_col="desc_language",
        # author_verification_type is an integer code (EnsembleData's raw
        # value), not a boolean flag like facebook's is_verified -- doesn't
        # fit verified_col's boolean shape, so left unset, same reasoning
        # as mastodon_posts/truthsocial_posts leaving it unset for their
        # own non-boolean/absent verification concepts.
        engagement_cols={"plays": "play_count", "likes": "digg_count",
                          "comments": "comment_count", "shares": "share_count"},
    ),
    "baidu_video_posts": PlatformSpec(
        # Surrogate "id" (BIGSERIAL) is the pk; video_url is UNIQUE but is a long
        # baidu.com/link redirect, so it serves as the citation url_col instead.
        # The title is Chinese; translation/run.py fills translated_title +
        # detected_language, and embed_ingest.py embeds translated_title in
        # preference to title (see _text_expr()), so embedded_text_col is the
        # raw "title" column name the same way every other translated table is.
        # Engagement is frequently NULL (the Haokan scraper only reads a view
        # count; likes/comments/shares are always NULL) -- NULL means "no data",
        # never zero, so the engagement signal is a hint.
        table="baidu_video_posts", platform="baidu_video", pk_col="id",
        embedded_text_col="title", url_col="video_url",
        timestamp_col="posted_time", author_col="author",
        keyword_col="keyword_used", language_col="detected_language",
        engagement_cols={"views": "view_count", "likes": "likes",
                          "comments": "comment_count", "shares": "share_count"},
    ),
    "baidu_images": PlatformSpec(
        # Surrogate "id" (BIGSERIAL) is the pk: baidu_images has no other unique key
        # (an image is stored again as a fresh sighting once the 24h dedup window has
        # passed). source_page_url (the page the image was found on) is the citation
        # url; image_url is the picture itself. The searchable text is the Chinese
        # title of that page: translation/run.py fills translated_source_page_title +
        # detected_language and embed_ingest.py embeds the translation in preference
        # to the raw title (see _text_expr()).
        table="baidu_images", platform="baidu_image", pk_col="id",
        embedded_text_col="source_page_title", url_col="source_page_url",
        # posted_time (Baidu's bdImgnewsDate) is NULL on every row, so recency is
        # time-since-collection, not time-since-posting - flagged, same reasoning as
        # reddit_posts above.
        timestamp_col="collected_time", timestamp_is_estimated=True,
        author_col="source_site", keyword_col="keyword_original",
        language_col="detected_language",
        # An image search result carries no likes/views/comments at all.
        has_engagement_signal=False,
    ),
    "baidu_tieba_posts": PlatformSpec(
        # Surrogate "id" (BIGSERIAL) is the pk; post_url (https://tieba.baidu.com/p/<tid>)
        # is UNIQUE and the citation url_col. title and content are Chinese; embed_ingest.py
        # embeds translated_title / translated_content in preference to the raw columns
        # (see _text_expr()), and translation/run.py fills detected_language, so
        # embedded_text_col is the raw "title" column name like every other translated table.
        # Likes are Tieba's "agree" count and replies its post_num; both are real counts
        # (0 means no engagement), so the engagement signal is usable.
        table="baidu_tieba_posts", platform="baidu_tieba", pk_col="id",
        embedded_text_col="title", url_col="post_url",
        timestamp_col="posted_time", author_col="author_name",
        keyword_col="keyword_used", language_col="detected_language",
        engagement_cols={"likes": "like_count", "comments": "reply_count"},
    ),
    "x_posts": PlatformSpec(
        # x-crawler's own tweet table (posts, replies and reposts alike; content_type tells
        # them apart), structurally the same as twitter_posts above. pk is tweet_id (TEXT
        # PRIMARY KEY, the tweet's own id). translation/run.py fills translated_text +
        # detected_language and embed_ingest.py embeds the translation in preference to the
        # raw text (see _text_expr()), so embedded_text_col is the raw "text" column name like
        # every other translated table. quote_count / is_verified stay NULL until the
        # scraper supplies them -- NULL means "no data", never zero.
        table="x_posts", platform="x_crawler", pk_col="tweet_id",
        embedded_text_col="text", url_col="post_url",
        timestamp_col="posted_at", author_col="author_username", keyword_col="keyword",
        hashtags_col="hashtags", language_col="language", verified_col="is_verified",
        engagement_cols={"likes": "like_count", "retweets": "retweet_count",
                          "replies": "reply_count", "impressions": "impression_count",
                          "bookmarks": "bookmark_count", "quotes": "quote_count"},
    ),
    "weibo_posts": PlatformSpec(
        # Weibo (Sina Weibo) keyword-search posts, loaded by ingest.py from
        # Weibo/output/output.jsonl. Surrogate "id" (BIGSERIAL) is the pk; weibo_id (the post's
        # own id) is UNIQUE and post_url (https://m.weibo.cn/detail/<weibo_id>) is the citation
        # url_col. text is the Chinese post body; translation/run.py fills translated_text +
        # detected_language and embed_ingest.py embeds the translation in preference to the raw
        # text (see _text_expr()), so embedded_text_col is the raw "text" column name like every
        # other translated table. posted_at is the post's real time (China Standard Time,
        # stored as timestamptz). topics is the jsonb array of #话题# names. Engagement counters
        # are real counts (0 = no engagement): attitudes are Weibo's "likes".
        table="weibo_posts", platform="weibo", pk_col="id",
        embedded_text_col="text", url_col="post_url",
        timestamp_col="posted_at", author_col="author_name", keyword_col="keyword",
        hashtags_col="topics", language_col="detected_language",
        engagement_cols={"likes": "attitudes_count", "comments": "comments_count",
                          "reposts": "reposts_count"},
    ),
    "chirpwire_posts": PlatformSpec(
        # ChirpWire (chirpwire.net) hashtag-search posts, loaded by ingest.py from
        # ChirpWire/output/output.jsonl. Surrogate "id" (BIGSERIAL) is the pk; post_id (ChirpWire's
        # own thread id) is UNIQUE and thread_url (https://chirpwire.net/thread/<post_id>) is the
        # citation url_col. post_text is the post body (mostly Arabic and other non-English);
        # translation/run.py fills translated_post_text + detected_language and embed_ingest.py
        # embeds the translation in preference to the raw text (see _text_expr()), so
        # embedded_text_col is the raw "post_text" column name like every other translated table.
        # posted_at is ESTIMATED: the site only shows relative text ("3 hours ago"), anchored to
        # fetch time, so recency is approximate (flagged, same reasoning as reddit_posts above).
        # hashtags is the jsonb array of the post's own hashtags; hashtag_queried is the tracked
        # hashtag that found it first. The site never exposes likes/comments/reposts (the columns
        # are always NULL), so there is no engagement signal.
        table="chirpwire_posts", platform="chirpwire", pk_col="id",
        embedded_text_col="post_text", url_col="thread_url",
        timestamp_col="posted_at", timestamp_is_estimated=True,
        author_col="author_handle", keyword_col="hashtag_queried",
        hashtags_col="hashtags", language_col="detected_language",
        has_engagement_signal=False,
    ),
    "kashmirfight_posts": PlatformSpec(
        # KashmirFight: Matrix room messages (matrix.org rooms such as #KashmirFight) collected
        # from Element Desktop by the Windows-only kashmirfight/ collector into all_data.json and
        # loaded by ingest.py. Surrogate "id" (BIGSERIAL) is the pk; dedupe_key (the collector's
        # own hash of username + timestamp + content + filename) is UNIQUE. message_content is the
        # chat text (English and other languages; image-only messages have none) -
        # translation/run.py fills translated_message_content + detected_language and
        # embed_ingest.py embeds the translation in preference to the raw text (see _text_expr()),
        # so embedded_text_col is the raw "message_content" column name like every other
        # translated table. Messages have no permalink (message_id / element_web_link are
        # normally NULL), so url_col is the attached media's source_url when there is one.
        # posted_at is Element's date + HH:MM in the collector PC's local time (date only,
        # i.e. midnight, when Element showed no time). The chat exposes no likes/replies, so
        # there is no engagement signal.
        table="kashmirfight_posts", platform="kashmirfight", pk_col="id",
        embedded_text_col="message_content", url_col="source_url",
        timestamp_col="posted_at", author_col="username",
        language_col="detected_language",
        has_engagement_signal=False,
    ),
    "rocketchat_messages": PlatformSpec(
        # Rocket.Chat channel messages (open.rocket.chat channels listed in
        # RocketChat_Research_Collection_Final/channels.py) collected through the REST API and
        # loaded by ingest.py. Surrogate "id" (BIGSERIAL) is the pk; message_id (Rocket.Chat's own
        # _id) is UNIQUE. text is the chat text (mostly English; system messages such as "user
        # joined" and image-only messages have none) - translation/run.py fills translated_text +
        # detected_language and embed_ingest.py embeds the translation in preference to the raw
        # text (see _text_expr()), so embedded_text_col is the raw "text" column name like every
        # other translated table. channel_url (a go.rocket.chat deep link to the room) is the
        # citation url_col, author_username the author. posted_at is the message's real UTC
        # timestamp. Messages carry no likes/replies in the collected fields, so there is no
        # engagement signal.
        table="rocketchat_messages", platform="rocketchat", pk_col="id",
        embedded_text_col="text", url_col="channel_url",
        timestamp_col="posted_at", author_col="author_username",
        language_col="detected_language",
        has_engagement_signal=False,
    ),
    "discord_posts": PlatformSpec(
        # Discord messages that matched a keyword group of discord_scraper/config/keywords.json,
        # collected by the Playwright scraper from the servers the logged-in account joined and
        # loaded by ingest.py (the scraper never writes the database). Surrogate "id" (BIGSERIAL) is
        # the pk; message_id (Discord's snowflake) is UNIQUE. content is the message text (English,
        # Bengali, Arabic, French ... with Discord markdown) - translation/run.py fills
        # translated_content + detected_language and embed_ingest.py embeds the translation in
        # preference to the raw text (see _text_expr()), so embedded_text_col is the raw "content"
        # column name like every other translated table. url is the message permalink
        # (discord.com/channels/<server>/<channel>/<message>), author the Discord user name.
        # "timestamp" is the message's real UTC time. keyword_used holds the matched keyword group
        # name(s), comma separated. Messages carry no like/reply counts in the collected fields, so
        # there is no engagement signal.
        table="discord_posts", platform="discord", pk_col="id",
        embedded_text_col="content", url_col="url",
        timestamp_col="timestamp", author_col="author", keyword_col="keyword_used",
        language_col="detected_language",
        has_engagement_signal=False,
    ),
    "wechat_posts": PlatformSpec(
        # WeChat Official Account articles scraped via Apify (dami_studio/wechat-articles-scraper).
        table="wechat_posts", platform="wechat", pk_col="id",
        embedded_text_col="content_text", url_col="article_url",
        timestamp_col="published_at", author_col="account_name", keyword_col="keyword",
        hashtags_col="topics", language_col="detected_language",
        has_engagement_signal=False,
    ),
}
