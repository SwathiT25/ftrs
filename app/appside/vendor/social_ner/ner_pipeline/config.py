"""
Per-table configuration + SQL builders + runtime settings.

To onboard a new platform: add one TableConfig line to TABLES (and make sure the table has a
jsonb column named `entities`, already present on all 25 tables).  Nothing else changes.

Everything here is plain strings/dataclasses so it can be unit-tested without a database.
Identifiers come only from this file (validated + quoted), values always go through
query parameters.
"""
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def qi(name):
    """Quote an identifier (validated first)."""
    if not _IDENT.match(name):
        raise ValueError(f"bad identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class TableConfig:
    table: str
    id_col: str
    text_cols: tuple          # original text columns (joined with a newline if several)
    translated_cols: tuple    # matching translated columns
    created_col: str          # timestamp used for the NER_SINCE cut-off and translation grace
    lang_col: str = "language"
    enabled: bool = True
    write_mode: str = "overwrite"   # "overwrite" | "merge" (merge keeps other keys in the jsonb)
    note: str = ""


# Same columns that were used for the backfill, so live and backfilled rows are consistent.
TABLES = [
    TableConfig("twitter_posts", "id", ("text",), ("translated_text",), "scraped_at"),
    TableConfig("instagram_posts", "id", ("caption",), ("translated_caption",), "scraped_at"),
    TableConfig("facebook_posts", "id", ("post_text",), ("translated_post_text",), "ingested_at"),
    TableConfig("telegram_posts", "id", ("text",), ("translated_text",), "scraped_at"),
    TableConfig("linkedin_posts", "id", ("main_text",), ("translated_main_text",), "ingested_at"),
    TableConfig("reddit_posts", "id", ("title", "body"), ("translated_title", "translated_body"), "scraped_at"),
    TableConfig("youtube_videos", "video_id", ("video_title", "video_description"),
                ("translated_video_title", "translated_video_description"), "ingested_at"),
    TableConfig("snapchat_posts", "id", ("title", "caption"), ("translated_title", "translated_caption"), "ingested_at"),
    TableConfig("snap_spotlight_metadata", "id", ("title", "caption"), ("translated_title", "translated_caption"),
                "collected_at_utc"),
    TableConfig("pinterest_posts", "id", ("title", "description"), ("translated_title", "translated_description"),
                "ingested_at"),
    TableConfig("mastodon_posts", "id", ("content_text",), ("translated_content_text",), "collected_at"),
    TableConfig("tiktok_posts", "post_id", ("desc",), ("translated_desc",), "collected_at"),
    TableConfig("whatsapp_posts", "id", ("caption", "text"), ("translated_caption", "translated_text"), "scraped_at"),
    TableConfig("facebook_profile_posts", "id", ("message",), ("translated_message",), "inserted_at"),
    TableConfig("truthsocial_posts", "post_id", ("text_plain",), ("translated_text_plain",), "collected_at"),
    TableConfig("discord_posts", "id", ("content",), ("translated_content",), "collected_time"),
    TableConfig("weibo_posts", "id", ("text",), ("translated_text",), "scraped_at"),
    TableConfig("baidu_tieba_posts", "id", ("title", "content"), ("translated_title", "translated_content"),
                "collected_time"),
    TableConfig("baidu_video_posts", "id", ("title",), ("translated_title",), "collected_time"),
    TableConfig("baidu_images", "id", ("source_page_title",), ("translated_source_page_title",), "collected_time"),
    TableConfig("rocketchat_messages", "id", ("text",), ("translated_text",), "collected_at"),
    TableConfig("chirpwire_posts", "id", ("post_text",), ("translated_post_text",), "fetched_at"),
    TableConfig("kashmirfight_posts", "id", ("message_content",), ("translated_message_content",), "collected_at"),
    TableConfig("wechat_posts", "id", ("title", "content_text"), ("translated_title", "translated_content_text"),
                "collected_at"),
    # ---- disabled until the team decides (see README "Open decisions") ----
    TableConfig("x_posts", "tweet_id", ("text",), ("translated_text",), "scraped_at",
                enabled=False, write_mode="merge",
                note="entities column already holds scraper metadata (urls/hashtags/mentions/media_urls); "
                     "merge keeps it and adds the NER list under the 'entities' key"),
    # Enabled 2026-11-27: only comments ingested on/after NER_SINCE are tagged (the 378k+ older comments stay untouched).
    TableConfig("youtube_comments", "comment_id", ("comment_text",), ("translated_comment_text",), "ingested_at",
                note="forward-only via NER_SINCE; historical comments are not backfilled"),
]
BY_NAME = {t.table: t for t in TABLES}


def validate(tables=TABLES):
    for t in tables:
        for c in (t.table, t.id_col, t.created_col, t.lang_col, *t.text_cols, *t.translated_cols):
            qi(c)
        assert t.text_cols and len(t.text_cols) == len(t.translated_cols), t.table
        assert t.write_mode in ("overwrite", "merge"), t.table


# ----------------------------------------------------------------------------- SQL builders
def text_expr(cols):
    """NULL when blank; several columns are joined with a newline (title + body)."""
    if len(cols) == 1:
        return f"NULLIF(TRIM({qi(cols[0])}), '')"
    inner = ", ".join(qi(c) for c in cols)
    return f"NULLIF(TRIM(CONCAT_WS(E'\\n', {inner})), '')"


def pending_sql(t):
    if t.write_mode == "merge":
        return "(entities IS NULL OR NOT (entities ? 'entities'))"
    return "entities IS NULL"


def _where(t, use_since, use_grace):
    te, tr = text_expr(t.text_cols), text_expr(t.translated_cols)
    # "after translation": English rows are ready at once; others wait for the translation,
    # and fall back to the original text only after NER_TRANSLATION_GRACE_MINUTES.
    ready = f"LOWER(COALESCE({qi(t.lang_col)}, '')) = 'en' OR {tr} IS NOT NULL"
    if use_grace:
        ready += f" OR {qi(t.created_col)} < now() - make_interval(mins => %(grace)s)"
    where = [pending_sql(t), f"({te} IS NOT NULL OR {tr} IS NOT NULL)", f"({ready})"]
    if use_since:
        where.append(f"{qi(t.created_col)} >= %(since)s")
    # ids that failed inside the model during this run are skipped (retried after a restart)
    where.append(f"NOT ({qi(t.id_col)}::text = ANY(%(skip)s::text[]))")
    return "\n  AND ".join(where)


def build_select(t, use_since=True, use_grace=True):
    te, tr = text_expr(t.text_cols), text_expr(t.translated_cols)
    # 5th column: has the translation grace period expired? (decides whether a mixed-script
    # "English" post may still be processed on its original text)
    age_ok = (f"({qi(t.created_col)} < now() - make_interval(mins => %(grace)s))" if use_grace else "FALSE")
    return (f"SELECT {qi(t.id_col)}, {qi(t.lang_col)}, {te}, {tr}, {age_ok}\n"
            f"FROM {qi(t.table)}\nWHERE {_where(t, use_since, use_grace)}\n"
            f"ORDER BY {qi(t.id_col)}\nLIMIT %(limit)s\nFOR UPDATE SKIP LOCKED")


def build_audit(t, use_since=True):
    """Rows that should long since have entities: pending, have text, older than %(older)s minutes."""
    te, tr = text_expr(t.text_cols), text_expr(t.translated_cols)
    where = [pending_sql(t), f"({te} IS NOT NULL OR {tr} IS NOT NULL)",
             f"{qi(t.created_col)} < now() - make_interval(mins => %(older)s)"]
    if use_since:
        where.append(f"{qi(t.created_col)} >= %(since)s")
    return f"SELECT count(*) FROM {qi(t.table)}\nWHERE " + "\n  AND ".join(where)


def build_count(t, use_since=True, use_grace=True):
    return f"SELECT count(*) FROM {qi(t.table)}\nWHERE {_where(t, use_since, use_grace)}"


def build_update(t):
    if t.write_mode == "merge":
        return (f"UPDATE {qi(t.table)} SET entities = COALESCE(entities, '{{}}'::jsonb) || %s::jsonb "
                f"WHERE {qi(t.id_col)} = %s AND {pending_sql(t)}")
    return f"UPDATE {qi(t.table)} SET entities = %s WHERE {qi(t.id_col)} = %s AND {pending_sql(t)}"


# ----------------------------------------------------------------------------- settings
def _bool(v):
    return str(v).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    model_id: str = "paniyoor/ModernBERT_NER_SocialMedia_v6"
    batch_size: int = 8             # texts per model batch
    fetch_rows: int = 64            # rows per DB transaction
    poll_seconds: int = 30          # sleep when nothing is pending
    grace_minutes: int = 60         # wait this long for a translation, then use the original text (0 = wait forever)
    max_chars: int = 0              # truncate very long posts before the model (0 = no limit)
    add_handles: bool = False
    device: str = "auto"
    since: datetime = None          # forward-only cut-off (required unless --all)
    tables: tuple = ()              # empty = every enabled table

    @classmethod
    def from_env(cls, env=os.environ):
        since = None
        if env.get("NER_SINCE"):
            since = datetime.fromisoformat(env["NER_SINCE"].replace("Z", "+00:00"))
            if since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
        return cls(
            model_id=env.get("NER_MODEL_ID", cls.model_id),
            batch_size=int(env.get("NER_BATCH_SIZE", cls.batch_size)),
            fetch_rows=int(env.get("NER_FETCH_ROWS", cls.fetch_rows)),
            poll_seconds=int(env.get("NER_POLL_SECONDS", cls.poll_seconds)),
            grace_minutes=int(env.get("NER_TRANSLATION_GRACE_MINUTES", cls.grace_minutes)),
            max_chars=int(env.get("NER_MAX_CHARS", cls.max_chars)),
            add_handles=_bool(env.get("NER_ADD_HANDLES", "false")),
            device=env.get("NER_DEVICE", cls.device),
            since=since,
            tables=tuple(x.strip() for x in env.get("NER_TABLES", "").split(",") if x.strip()),
        )
