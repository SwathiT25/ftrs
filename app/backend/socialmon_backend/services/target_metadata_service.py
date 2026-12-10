"""
Per-user favorites and 'added_by' creator tracking for all platform selector
tables (keywords, hashtags, channels, profiles, sources, rooms, phone numbers).

Stored in two dedicated PostgreSQL tables so every platform — whether backed by
public.monitor_targets, twitter_profiles, or JSON config files — gets uniform
user-specific favorites and creator attribution without altering scraper schemas.
"""
from __future__ import annotations

import logging
import threading
from typing import Dict, List

from sqlalchemy import text

from socialmon_backend.database import engine

logger = logging.getLogger(__name__)

_INIT_LOCK = threading.Lock()
_INITIALIZED = False


def normalize_target_key(value: str) -> str:
    return (value or "").strip().lower()


def user_key_from_user(user: dict) -> str:
    raw = user.get("email") or user.get("username") or f"uid:{user.get('id', 0)}"
    return str(raw).strip().lower()


def display_name_from_user(user: dict) -> str:
    name = (user.get("name") or user.get("email") or user.get("username") or "").strip()
    return name or "Admin"


def ensure_target_metadata_tables() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    with _INIT_LOCK:
        if _INITIALIZED:
            return
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS public.user_target_favorites (
                    id BIGSERIAL PRIMARY KEY,
                    user_key TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (user_key, platform, target_type, target_key)
                )
            """))
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_user_target_favorites_lookup
                ON public.user_target_favorites (user_key, platform, target_type)
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS public.target_creators (
                    platform TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    added_by TEXT NOT NULL DEFAULT 'Admin',
                    added_by_user_key TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (platform, target_type, target_key)
                )
            """))
        _INITIALIZED = True


def get_target_metadata(user: dict, platform: str, target_type: str) -> Dict[str, object]:
    ensure_target_metadata_tables()
    ukey = user_key_from_user(user)
    plat = (platform or "").strip().lower()
    ttype = (target_type or "").strip().lower()

    with engine.connect() as conn:
        fav_rows = conn.execute(
            text("""
                SELECT target_key
                FROM public.user_target_favorites
                WHERE user_key = :ukey
                  AND platform = :plat
                  AND target_type = :ttype
                ORDER BY created_at DESC
            """),
            {"ukey": ukey, "plat": plat, "ttype": ttype},
        ).fetchall()

        creator_rows = conn.execute(
            text("""
                SELECT target_key, added_by
                FROM public.target_creators
                WHERE platform = :plat
                  AND target_type = :ttype
            """),
            {"plat": plat, "ttype": ttype},
        ).fetchall()

    favorites: List[str] = [str(r[0]) for r in fav_rows if r[0]]
    creators: Dict[str, str] = {
        str(r[0]): (str(r[1]).strip() or "Admin")
        for r in creator_rows
        if r[0]
    }
    return {
        "platform": plat,
        "target_type": ttype,
        "favorites": favorites,
        "creators": creators,
    }


def toggle_favorite(user: dict, platform: str, target_type: str, target_key: str) -> bool:
    ensure_target_metadata_tables()
    ukey = user_key_from_user(user)
    plat = (platform or "").strip().lower()
    ttype = (target_type or "").strip().lower()
    tkey = normalize_target_key(target_key)
    if not tkey:
        return False

    with engine.begin() as conn:
        deleted = conn.execute(
            text("""
                DELETE FROM public.user_target_favorites
                WHERE user_key = :ukey
                  AND platform = :plat
                  AND target_type = :ttype
                  AND target_key = :tkey
            """),
            {"ukey": ukey, "plat": plat, "ttype": ttype, "tkey": tkey},
        )
        if deleted.rowcount and deleted.rowcount > 0:
            return False

        conn.execute(
            text("""
                INSERT INTO public.user_target_favorites (user_key, platform, target_type, target_key)
                VALUES (:ukey, :plat, :ttype, :tkey)
                ON CONFLICT (user_key, platform, target_type, target_key) DO NOTHING
            """),
            {"ukey": ukey, "plat": plat, "ttype": ttype, "tkey": tkey},
        )
        return True


def record_target_added(user: dict, platform: str, target_type: str, target_key: str) -> Dict[str, object]:
    """
    Record who created a newly added target AND automatically add it to that
    user's personal favorites list (leaving other users' favorites untouched).
    """
    ensure_target_metadata_tables()
    ukey = user_key_from_user(user)
    added_by = display_name_from_user(user)
    plat = (platform or "").strip().lower()
    ttype = (target_type or "").strip().lower()
    tkey = normalize_target_key(target_key)
    if not tkey:
        return {"recorded": False, "added_by": added_by, "favorited": False}

    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO public.target_creators (platform, target_type, target_key, added_by, added_by_user_key)
                VALUES (:plat, :ttype, :tkey, :added_by, :ukey)
                ON CONFLICT (platform, target_type, target_key) DO NOTHING
            """),
            {"plat": plat, "ttype": ttype, "tkey": tkey, "added_by": added_by, "ukey": ukey},
        )
        conn.execute(
            text("""
                INSERT INTO public.user_target_favorites (user_key, platform, target_type, target_key)
                VALUES (:ukey, :plat, :ttype, :tkey)
                ON CONFLICT (user_key, platform, target_type, target_key) DO NOTHING
            """),
            {"ukey": ukey, "plat": plat, "ttype": ttype, "tkey": tkey},
        )

    return {"recorded": True, "added_by": added_by, "favorited": True}


def rename_target_metadata(platform: str, target_type: str, old_key: str, new_key: str) -> None:
    ensure_target_metadata_tables()
    plat = (platform or "").strip().lower()
    ttype = (target_type or "").strip().lower()
    okey = normalize_target_key(old_key)
    nkey = normalize_target_key(new_key)
    if not okey or not nkey or okey == nkey:
        return

    with engine.begin() as conn:
        # Update creator record if destination doesn't already exist
        conn.execute(
            text("""
                UPDATE public.target_creators
                SET target_key = :nkey
                WHERE platform = :plat
                  AND target_type = :ttype
                  AND target_key = :okey
                  AND NOT EXISTS (
                      SELECT 1 FROM public.target_creators
                      WHERE platform = :plat AND target_type = :ttype AND target_key = :nkey
                  )
            """),
            {"plat": plat, "ttype": ttype, "okey": okey, "nkey": nkey},
        )
        # Update user favorites (avoiding unique conflicts if user already favorited new key)
        conn.execute(
            text("""
                DELETE FROM public.user_target_favorites f_old
                WHERE f_old.platform = :plat
                  AND f_old.target_type = :ttype
                  AND f_old.target_key = :okey
                  AND EXISTS (
                      SELECT 1 FROM public.user_target_favorites f_new
                      WHERE f_new.user_key = f_old.user_key
                        AND f_new.platform = :plat
                        AND f_new.target_type = :ttype
                        AND f_new.target_key = :nkey
                  )
            """),
            {"plat": plat, "ttype": ttype, "okey": okey, "nkey": nkey},
        )
        conn.execute(
            text("""
                UPDATE public.user_target_favorites
                SET target_key = :nkey
                WHERE platform = :plat
                  AND target_type = :ttype
                  AND target_key = :okey
            """),
            {"plat": plat, "ttype": ttype, "okey": okey, "nkey": nkey},
        )


def delete_target_metadata(platform: str, target_type: str, target_key: str) -> None:
    ensure_target_metadata_tables()
    plat = (platform or "").strip().lower()
    ttype = (target_type or "").strip().lower()
    tkey = normalize_target_key(target_key)
    if not tkey:
        return

    with engine.begin() as conn:
        conn.execute(
            text("""
                DELETE FROM public.user_target_favorites
                WHERE platform = :plat
                  AND target_type = :ttype
                  AND target_key = :tkey
            """),
            {"plat": plat, "ttype": ttype, "tkey": tkey},
        )
        conn.execute(
            text("""
                DELETE FROM public.target_creators
                WHERE platform = :plat
                  AND target_type = :ttype
                  AND target_key = :tkey
            """),
            {"plat": plat, "ttype": ttype, "tkey": tkey},
        )
