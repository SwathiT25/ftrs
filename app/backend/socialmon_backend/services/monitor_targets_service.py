
"""
Shared CRUD for public.monitor_targets.

Used by platform UI services to read and write targets from the shared
database table instead of platform-specific JSON/config files.

Supports:
    keyword, hashtag, profile, username, channel, source,
    aggression_keyword

Database credentials come from environment variables:
    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD
    DB_CONNECT_TIMEOUT is optional.
"""

from __future__ import annotations

import os
from contextlib import contextmanager

import psycopg2
import psycopg2.errors
import psycopg2.extras

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


PLATFORM_TARGET_TYPES: dict[str, tuple[str, ...]] = {
    "baidu_image": ("keyword",),
    "baidu_tieba": ("keyword", "forum"),
    "baidu_video": ("keyword",),
    "chirpwire": ("hashtag",),
    "discord": ("keyword", "server"),
    "element": ("channel",),
    "facebook": ("keyword", "profile"),
    "instagram": ("hashtag", "profile"),
    "linkedin": ("keyword", "source"),
    "mastodon": ("hashtag",),
    "pinterest": ("keyword",),
    "reddit": ("keyword", "hashtag", "source"),
    "rocketchat": ("channel", "username"),
    "snapchat": ("keyword",),
    "telegram": ("aggression_keyword", "channel"),
    "tiktok": ("keyword",),
    "truecaller": ("phone_number",),
    "truthsocial": ("keyword",),
    "twitter": ("username",),
    "wechat": ("keyword",),
    "weibo": ("keyword",),
    "whatsapp": ("channel",),
    "youtube": ("keyword", "channel"),
}

DEFAULT_GROUP = "general"
ENTITY_GROUP = "general"

_UNSET = object()
_DEDUPE_COLUMNS = ("value", "url", "external_id")


def _env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(
            f"Missing environment variable {name} (set it in .env)"
        )
    return value


@contextmanager
def _conn():
    conn = psycopg2.connect(
        host=_env("DB_HOST"),
        port=int(_env("DB_PORT")),
        dbname=_env("DB_NAME"),
        user=_env("DB_USER"),
        password=_env("DB_PASSWORD"),
        connect_timeout=int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
        application_name="social_media_ui_targets",
    )
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _check(platform: str, target_type: str) -> None:
    if target_type not in PLATFORM_TARGET_TYPES.get(platform, ()):
        raise ValueError(
            f"{platform!r} has no target_type {target_type!r}"
        )


def _db_group(group: str | None) -> str | None:
    group_name = (group or DEFAULT_GROUP).strip() or DEFAULT_GROUP
    return None if group_name == DEFAULT_GROUP else group_name


# -------------------------------------------------------------------
# Core CRUD
# -------------------------------------------------------------------

def list_targets(
    platform: str,
    target_type: str,
    group_name: str | None = None,
) -> list[dict]:
    """
    Return target rows for a platform and type.

    If group_name is None, return all groups.
    Otherwise, return only that group.

    Returned fields:
        id, value, group, enabled
    """
    _check(platform, target_type)

    with _conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        if group_name is None:
            cur.execute(
                """
                SELECT id, value, group_name, enabled
                FROM public.monitor_targets
                WHERE platform = %s
                  AND target_type = %s
                ORDER BY sort_order, id
                """,
                (platform, target_type),
            )
        else:
            cur.execute(
                """
                SELECT id, value, group_name, enabled
                FROM public.monitor_targets
                WHERE platform = %s
                  AND target_type = %s
                  AND COALESCE(group_name, 'general') = %s
                ORDER BY sort_order, id
                """,
                (platform, target_type, group_name),
            )

        return [
            {
                "id": row["id"],
                "value": row["value"],
                "group": row["group_name"] or DEFAULT_GROUP,
                "enabled": bool(row["enabled"]),
            }
            for row in cur.fetchall()
        ]


def enabled_values(platform: str, target_type: str) -> list[str]:
    """Enabled target values (keywords / hashtags / channels / profiles ...) from monitor_targets."""
    return [str(r["value"]) for r in list_targets(platform, target_type) if r.get("enabled", True) and r.get("value")]


def _invalidate_pv_options() -> None:
    try:
        from socialmon_backend.services.post_viewer_service import invalidate_options_cache
        invalidate_options_cache()
    except Exception:
        pass


def add_target(
    platform: str,
    target_type: str,
    value: str,
    group: str = DEFAULT_GROUP,
    enabled: bool = True,
) -> bool:
    _check(platform, target_type)
    value = (value or "").strip()
    group = _db_group(group)

    if not value:
        return False

    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.monitor_targets
                (platform, target_type, value, group_name, enabled, sort_order)
            VALUES (
                %s, %s, %s, %s, %s,
                (
                    SELECT COALESCE(MAX(sort_order), 0) + 1
                    FROM public.monitor_targets
                    WHERE platform = %s AND target_type = %s
                )
            )
            ON CONFLICT (
                platform, target_type, lower(value),
                COALESCE(group_name, '')
            )
            DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = now()
            """,
            (platform, target_type, value, group, bool(enabled), platform, target_type),
        )
        _invalidate_pv_options()
        return True


def update_target(
    target_id: int,
    value: str,
    group: str | None = None,
) -> bool:
    value = (value or "").strip()
    if not value:
        return False

    try:
        with _conn() as conn, conn.cursor() as cur:
            if group is None:
                cur.execute(
                    """
                    UPDATE public.monitor_targets
                    SET value = %s, updated_at = now()
                    WHERE id = %s
                    """,
                    (value, target_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE public.monitor_targets
                    SET value = %s, group_name = %s, updated_at = now()
                    WHERE id = %s
                    """,
                    (value, _db_group(group), target_id),
                )
            ok = cur.rowcount > 0
            if ok:
                _invalidate_pv_options()
            return ok
    except psycopg2.errors.UniqueViolation:
        return False


def delete_target(target_id: int) -> bool:
    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM public.monitor_targets WHERE id = %s",
            (target_id,),
        )
        ok = cur.rowcount > 0
        if ok:
            _invalidate_pv_options()
        return ok


def toggle_target(target_id: int) -> bool:
    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.monitor_targets
            SET enabled = NOT enabled, updated_at = now()
            WHERE id = %s
            """,
            (target_id,),
        )
        ok = cur.rowcount > 0
        if ok:
            _invalidate_pv_options()
        return ok


# -------------------------------------------------------------------
# Keyword / hashtag item helpers
# -------------------------------------------------------------------

def _is_duplicate(
    platform: str,
    target_type: str,
    value: str,
    exclude_id: int | None = None,
) -> bool:
    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM public.monitor_targets
                WHERE platform = %s
                  AND target_type = %s
                  AND lower(value) = lower(%s)
                  AND (%s::bigint IS NULL OR id <> %s::bigint)
            )
            """,
            (platform, target_type, value, exclude_id, exclude_id),
        )
        return bool(cur.fetchone()[0])


def item_list(
    platform: str,
    target_type: str,
    field: str = "keyword",
    group_field: str | None = None,
    sort_alpha: bool = False,
    group_name: str | None = None,
) -> list[dict]:
    items = []

    for row in list_targets(platform, target_type, group_name=group_name):
        item = {
            "id": row["id"],
            field: row["value"],
            "enabled": row["enabled"],
        }
        if group_field:
            item[group_field] = row["group"]
        items.append(item)

    if sort_alpha:
        items.sort(key=lambda item: item[field].lower())

    return items


def item_add(
    platform: str,
    target_type: str,
    value: str,
    group: str = DEFAULT_GROUP,
) -> bool:
    _check(platform, target_type)
    value = (value or "").strip()

    if not value or _is_duplicate(platform, target_type, value):
        return False

    return add_target(platform, target_type, value, group)


def item_update(
    platform: str,
    target_type: str,
    item_id: int,
    value: str,
    group: str | None = None,
) -> bool:
    _check(platform, target_type)
    value = (value or "").strip()

    if not value or _is_duplicate(
        platform, target_type, value, exclude_id=item_id
    ):
        return False

    try:
        with _conn() as conn, conn.cursor() as cur:
            if group is None:
                cur.execute(
                    """
                    UPDATE public.monitor_targets
                    SET value = %s, updated_at = now()
                    WHERE id = %s AND platform = %s AND target_type = %s
                    """,
                    (value, item_id, platform, target_type),
                )
            else:
                cur.execute(
                    """
                    UPDATE public.monitor_targets
                    SET value = %s, group_name = %s, updated_at = now()
                    WHERE id = %s AND platform = %s AND target_type = %s
                    """,
                    (
                        value,
                        _db_group(group),
                        item_id,
                        platform,
                        target_type,
                    ),
                )
            return cur.rowcount > 0
    except psycopg2.errors.UniqueViolation:
        return False


def item_delete(
    platform: str,
    target_type: str,
    item_id: int,
    strict: bool = False,
) -> bool:
    _check(platform, target_type)

    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM public.monitor_targets
            WHERE id = %s AND platform = %s AND target_type = %s
            """,
            (item_id, platform, target_type),
        )
        deleted = cur.rowcount > 0

    return deleted if strict else True


def item_toggle(
    platform: str,
    target_type: str,
    item_id: int,
) -> bool:
    _check(platform, target_type)

    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.monitor_targets
            SET enabled = NOT enabled, updated_at = now()
            WHERE id = %s AND platform = %s AND target_type = %s
            """,
            (item_id, platform, target_type),
        )
        return cur.rowcount > 0


# -------------------------------------------------------------------
# Entity helpers: profiles / channels / sources / usernames
# -------------------------------------------------------------------

def _entity_duplicate(
    platform: str,
    target_type: str,
    column: str,
    candidate: str,
    exclude_id: int | None = None,
) -> bool:
    if column not in _DEDUPE_COLUMNS:
        raise ValueError(f"cannot dedupe on {column!r}")

    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT EXISTS (
                SELECT 1
                FROM public.monitor_targets
                WHERE platform = %s
                  AND target_type = %s
                  AND lower({column}) = lower(%s)
                  AND (%s::bigint IS NULL OR id <> %s::bigint)
            )
            """,
            (platform, target_type, candidate, exclude_id, exclude_id),
        )
        return bool(cur.fetchone()[0])


def entity_list(
    platform: str,
    target_type: str,
    with_meta: bool = False,
) -> list[dict]:
    """with_meta=True also returns group_name ("group", raw, may be None)
    and the extra jsonb dict ("extra")."""
    _check(platform, target_type)

    with _conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        cur.execute(
            """
            SELECT id, value, url, external_id, enabled, group_name, extra
            FROM public.monitor_targets
            WHERE platform = %s AND target_type = %s
            ORDER BY sort_order, id
            """,
            (platform, target_type),
        )
        out = []
        for row in cur.fetchall():
            item = {
                "id": row["id"],
                "value": row["value"],
                "url": row["url"] or "",
                "external_id": row["external_id"] or "",
                "enabled": bool(row["enabled"]),
            }
            if with_meta:
                item["group"] = row["group_name"]
                item["extra"] = row["extra"] or {}
            out.append(item)
        return out


def entity_add(
    platform: str,
    target_type: str,
    value: str,
    url: str | None = None,
    external_id: str | None = None,
    dedupe_on: str = "value",
    group_name: str | None = None,
    extra: dict | None = None,
) -> bool:
    """group_name None -> ENTITY_GROUP ('general'); extra is stored as jsonb."""
    _check(platform, target_type)

    value = (value or "").strip()
    url = (url or "").strip() or None
    external_id = (external_id or "").strip() or None

    if not value:
        return False

    if dedupe_on not in _DEDUPE_COLUMNS:
        raise ValueError(f"cannot dedupe on {dedupe_on!r}")

    candidate = {
        "value": value,
        "url": url,
        "external_id": external_id,
    }[dedupe_on]

    if candidate and _entity_duplicate(
        platform, target_type, dedupe_on, candidate
    ):
        return False

    try:
        with _conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.monitor_targets
                    (platform, target_type, value, url, external_id,
                     group_name, enabled, sort_order, extra)
                VALUES (
                    %s, %s, %s, %s, %s, %s, TRUE,
                    (
                        SELECT COALESCE(MAX(sort_order), 0) + 1
                        FROM public.monitor_targets
                        WHERE platform = %s AND target_type = %s
                    ),
                    %s
                )
                """,
                (
                    platform,
                    target_type,
                    value,
                    url,
                    external_id,
                    (group_name or "").strip() or ENTITY_GROUP,
                    platform,
                    target_type,
                    psycopg2.extras.Json(extra or {}),
                ),
            )
            return True
    except psycopg2.errors.UniqueViolation:
        return False


def entity_update(
    platform: str,
    target_type: str,
    entity_id: int,
    value: str,
    url=_UNSET,
    external_id=_UNSET,
    dedupe_on: str = "value",
    group_name=_UNSET,
    extra_patch: dict | None = None,
) -> bool:
    """extra_patch is merged into the jsonb extra (a None value removes the key)."""
    _check(platform, target_type)

    value = (value or "").strip()
    if not value:
        return False

    if dedupe_on not in _DEDUPE_COLUMNS:
        raise ValueError(f"cannot dedupe on {dedupe_on!r}")

    sets = ["value = %s"]
    params = [value]
    new_values = {"value": value}

    if url is not _UNSET:
        new_values["url"] = (url or "").strip() or None
        sets.append("url = %s")
        params.append(new_values["url"])

    if external_id is not _UNSET:
        new_values["external_id"] = (external_id or "").strip() or None
        sets.append("external_id = %s")
        params.append(new_values["external_id"])

    if group_name is not _UNSET:
        sets.append("group_name = %s")
        params.append((group_name or "").strip() or ENTITY_GROUP)

    if extra_patch:
        # null-valued keys are stripped, so a None patch value deletes the key
        sets.append(
            "extra = jsonb_strip_nulls("
            "COALESCE(extra, '{}'::jsonb) || %s::jsonb)"
        )
        params.append(psycopg2.extras.Json(extra_patch))

    candidate = new_values.get(dedupe_on)

    if candidate and _entity_duplicate(
        platform,
        target_type,
        dedupe_on,
        candidate,
        exclude_id=entity_id,
    ):
        return False

    try:
        with _conn() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE public.monitor_targets
                SET {", ".join(sets)}, updated_at = now()
                WHERE id = %s
                  AND platform = %s
                  AND target_type = %s
                """,
                (*params, entity_id, platform, target_type),
            )
            return cur.rowcount > 0
    except psycopg2.errors.UniqueViolation:
        return False
