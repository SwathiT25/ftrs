"""Per-target collection stats for the keyword / hashtag / profile / channel pages.

Twitter's scraper records, per account, when it was last visited and how many
posts that visit returned (``twitter_profiles.last_scraped_at`` /
``posts_last_run``). No other scraper writes anything per target, so for every
other platform the four columns are derived from what the scrapers do write:

* ``total_posts``      posts stored for the target
* ``latest_post``      newest ``posted`` time among them
* ``last_scraped_at``  end of the platform's most recent *completed* run
                       (status success / partial_success) of the pipeline that
                       owns that page (keyword vs profile runs are separate)
* ``posts_last_run``   the target's posts whose scraped time falls inside that
                       same run

A failed run collects nothing, so using it would show 0 on every row; the last
completed run is what "last run" has to mean for the numbers to be useful.
Both timestamps come from the same run so the two columns always agree.

Matching a post to its target is per platform (see SPECS): the posts tables
carry the keyword / hashtag / author in different columns and formats. Posts
the scraper skipped as duplicates keep their old scraped time, so they are not
counted in ``posts_last_run``.

Clock caveat: the scrapers write run times in several different conventions
(see ``RUN_CLOCK``), so run start/end are normalised to real UTC before they
are compared with the posts' own timestamps.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import text

from socialmon_backend.database import engine

logger = logging.getLogger(__name__)

# India has no DST, so a fixed offset is exact (same choice as
# notification_service.IST, kept separate so this module doesn't depend on it).
_IST = timezone(timedelta(hours=5, minutes=30), "IST")

# Postgres name for the same zone, for converting naive *post* columns that
# hold scraper-host wall-clock time inside SQL.
_IST_SQL = "Asia/Kolkata"

# How a run table's started_at / finished_at must be read. Measured against
# each table's DB-generated created_at (always real UTC):
#   ist_naive   timestamp holding IST wall-clock
#   ist_as_utc  timestamptz, but the scraper wrote IST wall-clock into it
#   utc_naive   timestamp holding real UTC
#   utc         timestamptz holding real UTC
RUN_CLOCK = {
    "youtube": "ist_naive",
    "linkedin": "ist_naive",
    "snapchat": "ist_naive",
    "instagram": "ist_naive",
    "facebook": "ist_naive",
    "tiktok": "ist_naive",
    "truthsocial": "ist_naive",
    "baidu_tieba": "ist_naive",
    "baidu_video": "ist_naive",
    # The Baidu Image scraper has written real UTC since ~2026-10-24 (run
    # times, collected_time and the run table's created_at all agree).
    "baidu_image": "utc_naive",
    "pinterest": "ist_as_utc",
    "whatsapp": "utc_naive",
    "rocketchat": "utc",
    "element": "utc",
    "mastodon": "utc_naive",
    "telegram": "utc",
    "reddit": "utc",
    # weibo_pipeline_runs is timestamptz, but its rows are built from the
    # scraper log, whose times are IST wall-clock (run end = last post's
    # scraped_at + 5h30 exactly), like Pinterest.
    "weibo": "ist_as_utc",
    "chirpwire": "utc",
    "discord": "ist_naive",
}

# Scrapers stamp a post's scraped time either at the start or at the end of a
# run; a little slack on both sides keeps either convention inside the window.
_WINDOW_SLACK = timedelta(minutes=2)

_COMPLETED = "('success', 'partial_success')"


@dataclass(frozen=True)
class Spec:
    platform: str          # key into RUN_CLOCK
    posts_table: str
    key_sql: str           # normalised target key of a post (NULL = not a match candidate)
    posted_sql: str        # SQL expr -> timestamptz, when the post was published
    scraped_sql: str       # SQL expr -> timestamptz, when the scraper stored it
    run_table: str
    run_where: str = "TRUE"  # picks the pipeline (item_type / pipeline_name) that owns the page
    where_sql: str = "TRUE"  # extra restriction on posts
    # Optional second key. A target matches a post group if either key does
    # (each group is counted once), for platforms where the config and the
    # posts can be tied together in more than one way.
    alt_key_sql: str = "NULL"
    # When the scraper re-inserts the same item on every run (Baidu Image),
    # count/list each id once instead of each row.
    id_sql: str = ""
    # Run tables differ in how "latest" is ordered (most have created_at) and
    # in which statuses mean the run completed.
    run_order_sql: str = "created_at"
    completed_sql: str = _COMPLETED


def _norm(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip().lower()
    return value or None


def _norm_handle(value) -> str | None:
    value = _norm(value)
    return (value.lstrip("@#") or None) if value else None


def _naive_to_utc_sql(column: str) -> str:
    return f"({column} AT TIME ZONE '{_IST_SQL}')"


SPECS: dict[str, Spec] = {
    # youtube_videos.scraped_at stopped being written on 2026-09-01;
    # ingested_at is the column that still tracks collection.
    "youtube_keyword": Spec(
        "youtube", "youtube_videos", "lower(btrim(keyword))",
        "video_published_at", "COALESCE(ingested_at, scraped_at)", "pipeline_runs", "item_type = 'KEYWORD'",
    ),
    # The scraper follows the channel's URL and stamps each video with the
    # configured *name* as keyword. The configured channel_id can disagree
    # with the URL's real channel (e.g. "Malaysia National Defence" has a URL
    # for another channel's id), so the name is the reliable key; channel_id
    # catches videos stored without a keyword.
    "youtube_channel": Spec(
        "youtube", "youtube_videos", "lower(btrim(keyword))",
        "video_published_at", "COALESCE(ingested_at, scraped_at)", "pipeline_runs", "item_type = 'CHANNEL'",
        alt_key_sql="lower(btrim(channel_id))",
    ),
    "reddit_keyword": Spec(
        "reddit", "reddit_posts", "lower(btrim(keyword))",
        "posted_at", "scraped_at", "reddit_pipeline_runs",
    ),
    # Subreddit posts carry the subreddit in source ("reddit_rss_<name>").
    "reddit_hashtag": Spec(
        "reddit", "reddit_posts", "lower(btrim(source))",
        "posted_at", "scraped_at", "reddit_pipeline_runs",
        where_sql="lower(source) LIKE 'reddit_rss_%'",
    ),
    "facebook_keyword": Spec(
        "facebook", "facebook_posts", "lower(btrim(keywords))",
        "posted_time", "scraped_at", "facebook_pipeline_run", "item_type = 'KEYWORD'",
    ),
    "facebook_profile": Spec(
        "facebook", "facebook_profile_posts", "lower(btrim(author_name))",
        _naive_to_utc_sql("posted_time"), _naive_to_utc_sql("collected_time"),
        "facebook_pipeline_run", "item_type = 'PROFILE'",
    ),
    "instagram_hashtag": Spec(
        "instagram", "instagram_posts", "lower(btrim(keyword))",
        "posted_at", "scraped_at", "instagram_pipeline_run", "item_type = 'HASHTAG'",
    ),
    "instagram_profile": Spec(
        "instagram", "instagram_posts", "lower(btrim(user_name))",
        "posted_at", "scraped_at", "instagram_pipeline_run", "item_type = 'PROFILE'",
    ),
    "linkedin_keyword": Spec(
        "linkedin", "linkedin_posts", "lower(btrim(keyword))",
        "posted_at", "scraped_at", "linkedin_pipeline_runs",
        "pipeline_name = 'linkedin_keyword_monitor'",
        where_sql="keyword NOT LIKE 'SOURCE:%'",
    ),
    # Source posts are stored with keyword = 'SOURCE:<configured name>'.
    "linkedin_source": Spec(
        "linkedin", "linkedin_posts", "lower(btrim(keyword))",
        "posted_at", "scraped_at", "linkedin_pipeline_runs",
        "pipeline_name = 'linkedin_source_monitor'",
        where_sql="keyword LIKE 'SOURCE:%'",
    ),
    "pinterest_keyword": Spec(
        "pinterest", "pinterest_posts", "lower(btrim(keyword))",
        "posted_at", "scraped_at", "pinterest_pipeline_runs",
    ),
    "snapchat_keyword": Spec(
        "snapchat", "snapchat_posts", "lower(btrim(COALESCE(search_term, keyword)))",
        "posted_at", "COALESCE(scraped_at, scraped_at_utc, collected_at_utc)",
        "snapchat_pipeline_runs",
    ),
    "telegram_channel": Spec(
        "telegram", "telegram_posts", "lower(ltrim(btrim(channel_name), '@'))",
        "posted_at", "scraped_at", "telegram_pipeline_runs",
    ),
    # Rocket.Chat: posts are keyed by channel name (or the Rocket.Chat room id). Runs are in the
    # shared scraper_runs table (statuses SUCCESS / PARTIAL / FAILED).
    "rocketchat_channel": Spec(
        "rocketchat", "rocketchat_messages", "lower(btrim(channel_name))",
        "posted_at", "collected_at", "scraper_runs", "platform = 'rocket-chat'",
        alt_key_sql="lower(btrim(channel_id))", run_order_sql="started_at",
        completed_sql="('success', 'partial')",
    ),
    # Element: kashmirfight_posts has no collection time, so the post time stands in for it
    # (posts_last_run counts messages posted inside the last completed run's window).
    "element_room": Spec(
        "element", "kashmirfight_posts", "lower(btrim(room_name))",
        "(posted_at AT TIME ZONE 'UTC')", "(posted_at AT TIME ZONE 'UTC')", "scraper_runs",
        "platform = 'element'", run_order_sql="started_at", completed_sql="('success', 'partial')",
    ),
    # whatsapp_posts.channel_id holds the channel's display name.
    "whatsapp_channel": Spec(
        "whatsapp", "whatsapp_posts", "lower(btrim(channel_id))",
        "posted_at", "scraped_at", "whatsapp_pipeline_runs",
    ),
    "mastodon_hashtag": Spec(
        "mastodon", "mastodon_posts", "lower(ltrim(btrim(matched_hashtag), '#'))",
        "created_at", "collected_at", "mastodon_pipeline_run",
    ),
    "tiktok_keyword": Spec(
        "tiktok", "tiktok_posts", "lower(btrim(keyword))",
        "to_timestamp(create_time)", _naive_to_utc_sql("collected_at"),
        "tiktok_pipeline_run",
    ),
    "truthsocial_keyword": Spec(
        "truthsocial", "truthsocial_posts", "lower(btrim(topic))",
        "created_at", "collected_at", "truthsocial_pipeline_run",
    ),
    "wechat_keyword": Spec(
        "wechat", "wechat_posts", "lower(btrim(keyword))",
        "published_at", "COALESCE(collected_at, scraped_at)", "scraper_runs",
        "platform = 'wechat'", run_order_sql="started_at", completed_sql="('success', 'partial')",
    ),
    # Baidu Tieba / Video: post/run times are naive IST wall-clock (the run
    # tables' own created_at proves it for Tieba). Baidu Image is the
    # exception, see its spec. Tieba posts with no keyword_used were collected
    # without a target, so they match nothing.
    "baidu_tieba_keyword": Spec(
        "baidu_tieba", "baidu_tieba_posts", "lower(btrim(keyword_used))",
        _naive_to_utc_sql("posted_time"), _naive_to_utc_sql("collected_time"),
        "baidu_tieba_pipeline_run", "item_type = 'KEYWORD'",
    ),
    "baidu_video_keyword": Spec(
        "baidu_video", "baidu_video_posts", "lower(btrim(keyword_used))",
        _naive_to_utc_sql("posted_time"), _naive_to_utc_sql("collected_time"),
        "baidu_video_pipeline_run", "item_type = 'KEYWORD'",
    ),
    # The image scraper stores the English keyword and its Chinese search
    # term; a configured keyword may be either. Every run re-inserts the same
    # images, so they are counted by image_hash. Its naive timestamps are real
    # UTC (matching RUN_CLOCK["baidu_image"]); posted_time is never filled in.
    "baidu_image_keyword": Spec(
        "baidu_image", "baidu_images", "lower(btrim(keyword_original))",
        "(posted_time AT TIME ZONE 'UTC')", "(collected_time AT TIME ZONE 'UTC')",
        "baidu_image_pipeline_run", "item_type = 'KEYWORD'",
        alt_key_sql="lower(btrim(keyword_chinese))",
        id_sql="image_hash",
    ),
    # Weibo / ChirpWire: no created_at on the run tables (inserted_at is one
    # bulk load time for Weibo), so the latest run is the latest started_at.
    # Weibo's "partial" status (not "partial_success") also counts as completed.
    "weibo_keyword": Spec(
        "weibo", "weibo_posts", "lower(btrim(keyword))",
        "posted_at", "scraped_at", "weibo_pipeline_runs",
        run_order_sql="started_at",
        completed_sql="('success', 'partial', 'partial_success')",
    ),
    "chirpwire_hashtag": Spec(
        "chirpwire", "chirpwire_posts", "lower(ltrim(btrim(hashtag_queried), '#'))",
        "posted_at", "fetched_at", "chirpwire_pipeline_runs",
        run_order_sql="started_at",
    ),
    # keyword_used holds several comma-separated keywords, so a message is
    # unnested into one row per keyword (and counted once per keyword by
    # message_id). Message time is UTC; collected_time (naive IST) is only
    # filled for part of the rows, so the message time stands in for it.
    # discord_pipeline_run has no created_at: ordered by started_at.
    "discord_keyword": Spec(
        "discord",
        "(SELECT d.message_id, d.\"timestamp\" AS ts, d.collected_time AS ct, "
        "lower(btrim(k)) AS kw FROM discord_posts d "
        "CROSS JOIN LATERAL unnest(string_to_array(d.keyword_used, ',')) AS k "
        "WHERE d.keyword_used IS NOT NULL) dk",
        "NULLIF(kw, '')",
        "(ts AT TIME ZONE 'UTC')",
        "COALESCE(ct AT TIME ZONE 'Asia/Kolkata', ts AT TIME ZONE 'UTC')",
        "discord_pipeline_run",
        id_sql="message_id",
        run_order_sql="started_at",
        completed_sql="('success', 'partial', 'partial_success')",
    ),
}

def _run_instant(value: datetime | None, platform: str) -> datetime | None:
    if value is None:
        return None

    mode = RUN_CLOCK.get(platform, "utc")

    if mode == "ist_naive":
        if value.tzinfo is None:
            value = value.replace(tzinfo=_IST)
    elif mode == "ist_as_utc":
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        value = value.replace(tzinfo=_IST)
    elif value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def _last_completed_run(conn, spec: Spec) -> tuple[datetime, datetime] | None:
    row = conn.execute(
        text(f"""
            SELECT started_at, finished_at
            FROM {spec.run_table}
            WHERE ({spec.run_where})
              AND lower(status) IN {spec.completed_sql}
              AND started_at IS NOT NULL
              AND finished_at IS NOT NULL
            ORDER BY {spec.run_order_sql} DESC
            LIMIT 1
        """)
    ).first()

    if not row:
        return None

    return (
        _run_instant(row.started_at, spec.platform),
        _run_instant(row.finished_at, spec.platform),
    )


def _collect_stats(spec: Spec) -> tuple[dict[tuple, dict], datetime | None]:
    """({(key, alt key): stats}, last run end) for every group of posts."""

    with engine.connect() as conn:
        run = _last_completed_run(conn, spec)

        params = {}
        last_run_sql = "NULL::bigint"
        count = "COUNT(DISTINCT i)" if spec.id_sql else "COUNT(*)"

        if run:
            params = {
                "w_start": run[0] - _WINDOW_SLACK,
                "w_end": run[1] + _WINDOW_SLACK,
            }
            last_run_sql = f"{count} FILTER (WHERE s BETWEEN :w_start AND :w_end)"

        rows = conn.execute(
            text(f"""
                SELECT k, k2, {count} AS total_posts, MAX(p) AS latest_post,
                       {last_run_sql} AS posts_last_run
                FROM (
                    SELECT {spec.key_sql} AS k,
                           {spec.alt_key_sql} AS k2,
                           {spec.posted_sql} AS p,
                           {spec.scraped_sql} AS s,
                           {spec.id_sql or "NULL"} AS i
                    FROM {spec.posts_table}
                    WHERE ({spec.where_sql})
                ) x
                WHERE k IS NOT NULL OR k2 IS NOT NULL
                GROUP BY k, k2
            """),
            params,
        ).all()

    last_scraped_at = run[1] if run else None

    return {
        (r.k, r.k2): {
            "total_posts": r.total_posts,
            "latest_post": r.latest_post,
            "last_scraped_at": last_scraped_at,
            "posts_last_run": r.posts_last_run,
        }
        for r in rows
    }, last_scraped_at


def attach_stats(
    rows: list[dict],
    spec_name: str,
    key_of: Callable[[dict], str | None],
) -> list[dict]:
    """Returns `rows` (copies) with the four stats fields added.

    `key_of(row)` gives the row's normalised key (or a list of candidate
    keys), matching Spec.key_sql / alt_key_sql. A
    target with no posts gets 0 / None / the run's time / 0, the same as an
    account with nothing collected yet on Twitter. If the stats query fails the
    rows come back with the fields empty rather than breaking the page.
    """

    spec = SPECS[spec_name]

    try:
        stats, last_scraped_at = _collect_stats(spec)
    except Exception:
        logger.exception("Could not compute target stats for %s", spec_name)
        stats, last_scraped_at = {}, None

    empty = {
        "total_posts": None,
        "latest_post": None,
        "last_scraped_at": None,
        "posts_last_run": None,
    }

    # Distinguish "query failed" (None everywhere) from "no posts for this
    # target" (0 posts, but the run time is still known).
    no_posts = {
        "total_posts": 0,
        "latest_post": None,
        "last_scraped_at": last_scraped_at,
        "posts_last_run": 0 if last_scraped_at else None,
    }

    failed = not stats and last_scraped_at is None

    by_key: dict[str, list[tuple]] = {}

    for group in stats:
        for key in set(group):
            if key is not None:
                by_key.setdefault(key, []).append(group)

    out = []

    for row in rows:
        merged = dict(row)
        keys = key_of(row)

        if not isinstance(keys, (list, tuple, set)):
            keys = [keys]

        groups = {g for k in keys if k for g in by_key.get(k, [])}

        if groups:
            parts = [stats[g] for g in groups]
            latest = [p["latest_post"] for p in parts if p["latest_post"]]
            last_runs = [p["posts_last_run"] for p in parts if p["posts_last_run"] is not None]

            merged.update({
                "total_posts": sum(p["total_posts"] for p in parts),
                "latest_post": max(latest) if latest else None,
                "last_scraped_at": last_scraped_at,
                "posts_last_run": sum(last_runs) if last_runs else (0 if last_scraped_at else None),
            })
        else:
            merged.update(empty if failed else no_posts)

        out.append(merged)

    return out


# ── key helpers, one per matching rule above ─────────────────────────────────

def key_keyword(field: str = "keyword") -> Callable[[dict], str | None]:
    return lambda row: _norm(row.get(field))


def key_handle(field: str) -> Callable[[dict], str | None]:
    return lambda row: _norm_handle(row.get(field))


def key_reddit_subreddit(row: dict) -> str | None:
    value = _norm(row.get("hashtag"))
    return f"reddit_rss_{value}" if value else None


def key_channel_name_or_id(row: dict) -> list[str | None]:
    return [_norm(row.get("name")), _norm(row.get("channel_id"))]


def key_youtube_channel(row: dict) -> list[str | None]:
    return [_norm(row.get("name")), _norm(row.get("channel_id"))]


def key_linkedin_source(row: dict) -> str | None:
    value = _norm(row.get("name"))
    return f"source:{value}" if value else None
