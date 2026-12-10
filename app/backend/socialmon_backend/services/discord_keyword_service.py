from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.target_stats_service import attach_stats, key_keyword

# Discord keywords live in the shared monitor_targets table
# (platform='discord', target_type='keyword'), like ChirpWire's hashtags and
# Weibo/Twitter targets, so the dashboard no longer depends on the scraper's
# config/keywords.json being present on this server.
#
#   value       the keyword / phrase
#   group_name  the keyword group shown in the UI (default "general")
#   enabled     on/off switch
#
# NOTE: the Discord scraper itself still reads its own config/keywords.json.
# Until it is changed to read monitor_targets, edits made here do not reach
# the scraper (same as the other DB-backed platforms before their collectors
# were switched over).
#
# Identity: monitor_targets.id (globally unique), not a hash of the text.
PLATFORM = "discord"
TARGET_TYPE = "keyword"
DEFAULT_GROUP = "general"


def _clean(keyword: str) -> str:
    return " ".join((keyword or "").split())


def _group(group: str | None) -> str:
    return " ".join((group or "").split()) or DEFAULT_GROUP


def get_keywords():
    """Keywords with the per-keyword collection stats (total posts, latest
    post, last scraped at, posts last run)."""
    return attach_stats(list_keywords(), "discord_keyword", key_keyword())


def list_keywords():
    """Plain keyword list (no collection stats) for internal callers."""
    with engine.begin() as conn:
        rows = conn.execute(
            text("""
                SELECT id,
                       value AS keyword,
                       COALESCE(NULLIF(group_name, ''), :default_group) AS "group",
                       enabled
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
                ORDER BY lower(value), id
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "default_group": DEFAULT_GROUP,
            },
        ).mappings().all()

        return [dict(row) for row in rows]


def get_enabled_keyword_groups() -> dict[str, str]:
    """{lower(keyword): group} for the enabled keywords (statistics)."""
    return {
        k["keyword"].strip().lower(): k["group"]
        for k in list_keywords()
        if k["enabled"] and k["keyword"].strip()
    }


def create_keyword(keyword: str, group: str = DEFAULT_GROUP):
    keyword = _clean(keyword)
    group = _group(group)

    if not keyword:
        return False

    with engine.begin() as conn:
        duplicate = conn.execute(
            text("""
                SELECT 1
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
                  AND lower(value) = lower(:keyword)
                  AND lower(COALESCE(NULLIF(group_name, ''), :default_group)) = lower(:group)
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "keyword": keyword,
                "group": group,
                "default_group": DEFAULT_GROUP,
            },
        ).first()

        if duplicate:
            return False

        next_order = conn.execute(
            text("""
                SELECT COALESCE(MAX(sort_order), 0) + 1
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE},
        ).scalar()

        conn.execute(
            text("""
                INSERT INTO monitor_targets
                    (platform, target_type, value, group_name, enabled, sort_order)
                VALUES
                    (:platform, :target_type, :keyword, :group, true, :sort_order)
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "keyword": keyword,
                "group": group,
                "sort_order": next_order,
            },
        )

    return True


def edit_keyword(keyword_id: int, keyword: str, group: str | None = None):
    keyword = _clean(keyword)

    if not keyword:
        return False

    with engine.begin() as conn:
        current = conn.execute(
            text("""
                SELECT COALESCE(NULLIF(group_name, ''), :default_group) AS grp
                FROM monitor_targets
                WHERE id = :id AND platform = :platform AND target_type = :target_type
            """),
            {
                "id": keyword_id,
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "default_group": DEFAULT_GROUP,
            },
        ).first()

        if not current:
            return False

        new_group = _group(group) if group is not None else current[0]

        duplicate = conn.execute(
            text("""
                SELECT 1
                FROM monitor_targets
                WHERE platform = :platform AND target_type = :target_type
                  AND lower(value) = lower(:keyword)
                  AND lower(COALESCE(NULLIF(group_name, ''), :default_group)) = lower(:group)
                  AND id != :id
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "keyword": keyword,
                "group": new_group,
                "default_group": DEFAULT_GROUP,
                "id": keyword_id,
            },
        ).first()

        if duplicate:
            return False

        result = conn.execute(
            text("""
                UPDATE monitor_targets
                SET value = :keyword, group_name = :group, updated_at = now()
                WHERE id = :id AND platform = :platform AND target_type = :target_type
            """),
            {
                "platform": PLATFORM,
                "target_type": TARGET_TYPE,
                "keyword": keyword,
                "group": new_group,
                "id": keyword_id,
            },
        )

        return result.rowcount > 0


def remove_keyword(keyword_id: int):
    with engine.begin() as conn:
        result = conn.execute(
            text("""
                DELETE FROM monitor_targets
                WHERE id = :id AND platform = :platform AND target_type = :target_type
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE, "id": keyword_id},
        )

        return result.rowcount > 0


def enable_disable_keyword(keyword_id: int):
    with engine.begin() as conn:
        result = conn.execute(
            text("""
                UPDATE monitor_targets
                SET enabled = NOT enabled, updated_at = now()
                WHERE id = :id AND platform = :platform AND target_type = :target_type
            """),
            {"platform": PLATFORM, "target_type": TARGET_TYPE, "id": keyword_id},
        )

        return result.rowcount > 0
