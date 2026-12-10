from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.target_stats_service import attach_stats, key_handle

# ChirpWire's collector reads its hashtag list from monitor_targets in the
# shared pipeline database (platform='chirpwire', target_type='hashtag')
# from day one -- see README.md's "Configuration" section -- so, like
# weibo_keyword_service.py, this never needed a file-based version at all.
# monitor_targets is shared across multiple platforms (also
# "twitter"/username, "weibo"/keyword), so every query is scoped to
# platform='chirpwire' AND target_type='hashtag'.
#
# Identity: monitor_targets.id (the real primary key), same reasoning as
# twitter_profile_service.py/weibo_keyword_service.py -- globally unique
# and DB-guaranteed, unlike extra->>'src_id' which only identifies a row
# within ChirpWire's own original numbering and collides across platforms.
#
# UNLIKE weibo_keyword_service.py, there IS a field that must be set on
# create here: hashtag_db.py's load_hashtags_from_db() silently SKIPS any
# row with no extra->>'src_id' (logs a warning, never collects it) -- see
# README.md: "extra containing a unique src_id (used only for
# logging/tracking -- pick the next unused integer)". Confirmed against
# the real 65 existing rows: sort_order mirrors extra->>'src_id' exactly
# for every one of them (0 mismatches), contiguous 1..65 -- matching the
# README's "sort_order mirrors src_id so ordering can use a fast native
# integer column instead of unpacking jsonb every time". So create_hashtag()
# must mint the next src_id itself and write both extra.src_id and
# sort_order, or a newly-created hashtag would silently never be scraped.
#
# Renaming does NOT touch extra/src_id/sort_order -- same reasoning as
# weibo_keyword_service.py's omission of twitter_profile_service.py's
# external_id-reset-on-rename logic: src_id is "used only for
# logging/tracking" (README's own words), not a reference to anything
# external that could go stale, so there's no stale-identity risk a rename
# needs to guard against.
PLATFORM = "chirpwire"
TARGET_TYPE = "hashtag"


def get_hashtags():
    """Hashtags with the per-hashtag collection stats (total posts, latest
    post, last scraped at, posts last run)."""
    return attach_stats(_list_hashtags(), "chirpwire_hashtag", key_handle("hashtag"))


def _list_hashtags():
    with engine.begin() as conn:
        rows = conn.execute(
            text("""
                SELECT id, value AS hashtag, enabled
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
                ORDER BY sort_order, id
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE},
        ).mappings().all()

        return [dict(row) for row in rows]


def create_hashtag(hashtag: str):
    hashtag = hashtag.strip().lstrip("#")

    if not hashtag:
        return False

    with engine.begin() as conn:
        duplicate = conn.execute(
            text("""
                SELECT 1
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
                  AND lower(value) = lower(:hashtag)
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE, "hashtag": hashtag},
        ).first()

        if duplicate:
            return False

        next_src_id = conn.execute(
            text("""
                SELECT COALESCE(MAX((extra->>'src_id')::int), 0) + 1
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE},
        ).scalar()

        conn.execute(
            text("""
                INSERT INTO monitor_targets
                    (platform, target_type, value, enabled, sort_order, extra)
                VALUES
                    (:platform, :target_type, :hashtag, true, :sort_order,
                     jsonb_build_object('src_id', :src_id))
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "hashtag": hashtag,
                "sort_order": next_src_id,
                "src_id": next_src_id,
            },
        )

    return True


def edit_hashtag(hashtag_id: int, hashtag: str):
    hashtag = hashtag.strip().lstrip("#")

    if not hashtag:
        return False

    with engine.begin() as conn:
        duplicate = conn.execute(
            text("""
                SELECT 1
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
                  AND lower(value) = lower(:hashtag) AND id != :id
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "hashtag": hashtag,
                "id": hashtag_id,
            },
        ).first()

        if duplicate:
            return False

        result = conn.execute(
            text("""
                UPDATE monitor_targets
                SET value = :hashtag, updated_at = now()
                WHERE id = :id AND platform = :platform AND target_type = :target_type
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "hashtag": hashtag,
                "id": hashtag_id,
            },
        )

        return result.rowcount > 0


def remove_hashtag(hashtag_id: int):
    with engine.begin() as conn:
        conn.execute(
            text("""
                DELETE FROM monitor_targets
                WHERE id = :id AND platform = :platform AND target_type = :target_type
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE, "id": hashtag_id},
        )

    return True


def enable_disable_hashtag(hashtag_id: int):
    with engine.begin() as conn:
        result = conn.execute(
            text("""
                UPDATE monitor_targets
                SET enabled = NOT enabled, updated_at = now()
                WHERE id = :id AND platform = :platform AND target_type = :target_type
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE, "id": hashtag_id},
        )

        return result.rowcount > 0
