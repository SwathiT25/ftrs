"""Fail-closed PostgreSQL reader for public.monitor_targets.

All runtime monitoring targets must come from PostgreSQL. This module never
falls back to local JSON/config files.
"""
from __future__ import annotations

import os
import re
import time
from typing import Iterable

import psycopg2
from psycopg2 import sql
from dotenv import load_dotenv

from db_env import apply_test_limit  # SCRAPER_TEST_TARGET_LIMIT (test only; no effect when unset)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Load the project's .env first. Do not overwrite values already supplied by
# the process environment (e.g. service/CI configuration).
load_dotenv(os.path.join(_ROOT, ".env"), override=False)
# Preserve support for a working-directory .env used by existing launch scripts.
load_dotenv(override=False)


class TargetStoreError(RuntimeError):
    """Monitoring targets could not be loaded safely from PostgreSQL."""


def _norm(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").strip().lower())


def _req(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise TargetStoreError(f"Missing environment variable {name} (set it in the scraper's .env)")
    return value


def _connect():
    """Connect to the configured target database (with transient retry) or raise TargetStoreError."""
    from db_env import ensure_db_env
    ensure_db_env()
    last_exc = None
    for attempt in range(1, 4):
        try:
            return psycopg2.connect(
                host=_req("DB_HOST"),
                port=int(_req("DB_PORT")),
                dbname=_req("DB_NAME"),
                user=_req("DB_USER"),
                password=_req("DB_PASSWORD"),
                connect_timeout=int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
                application_name="social_media_monitor_targets",
            )
        except Exception as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(2 * attempt)
    raise TargetStoreError(
        "Cannot connect to the configured PostgreSQL target database. "
        "Check DB_HOST, DB_PORT, DB_NAME, DB_USER and DB_PASSWORD. "
        f"Details: {last_exc}"
    ) from last_exc


def load_targets(
    platform: str,
    target_type: str,
    *,
    aliases: Iterable[str] = (),
) -> list[str]:
    """Return enabled target values in stable table order.

    Compatible column naming is discovered through PostgreSQL metadata. Any
    connection, metadata, schema, or query error raises TargetStoreError.
    An empty result is returned as an empty list for the caller to handle; it
    is never replaced with local configuration.
    """
    if not str(platform or "").strip() or not str(target_type or "").strip():
        raise TargetStoreError("Both platform and target_type are required")

    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT column_name
                   FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'monitor_targets'
                   ORDER BY ordinal_position"""
            )
            columns = [row[0] for row in cur.fetchall()]
            if not columns:
                raise TargetStoreError(
                    "public.monitor_targets is missing or has no visible columns"
                )

            # Preserve the actual DB column names while matching common aliases.
            by_norm = {_norm(column): column for column in columns}

            def pick(options: Iterable[str]):
                for option in options:
                    actual = by_norm.get(_norm(option))
                    if actual is not None:
                        return actual
                return None

            platform_col = pick(("platform", "platform_name", "source_platform", "social_platform"))
            type_col = pick(("target_type", "type", "target_kind", "monitor_type"))
            value_col = pick((
                "target_value", "value", "keyword", "username", "channel_name",
                "channel", "hashtag", "profile", "source", "target", "name", "url",
            ))
            enabled_col = pick(("enabled", "is_enabled", "active", "is_active", "status"))
            id_col = pick(("id", "target_id", "monitor_target_id"))

            missing = [
                label for label, column in (
                    ("platform", platform_col),
                    ("target type", type_col),
                    ("target value", value_col),
                    ("enabled/status", enabled_col),
                ) if column is None
            ]
            if missing:
                raise TargetStoreError(
                    "public.monitor_targets is missing compatible column(s): "
                    + ", ".join(missing)
                    + ". Available columns: " + ", ".join(columns)
                )

            order_by = (
                sql.Identifier(id_col)
                if id_col
                else sql.SQL(", ").join(
                    sql.Identifier(column)
                    for column in (platform_col, type_col, value_col)
                )
            )
            query = sql.SQL("SELECT {}, {}, {}, {} FROM public.monitor_targets ORDER BY {}").format(
                sql.Identifier(platform_col),
                sql.Identifier(type_col),
                sql.Identifier(value_col),
                sql.Identifier(enabled_col),
                order_by,
            )
            cur.execute(query)
            rows = cur.fetchall()

        accepted_platforms = {_norm(platform)}
        accepted_platforms.update(_norm(alias) for alias in aliases if _norm(alias))
        wanted_type = _norm(target_type)
        type_aliases = {
            "keyword": {"keyword", "keywords"},
            "hashtag": {"hashtag", "hashtags"},
            "profile": {"profile", "profiles"},
            "source": {"source", "sources"},
            "channel": {"channel", "channels"},
            "username": {"username", "usernames"},
            "aggressionkeyword": {"aggressionkeyword", "aggressionkeywords"},
        }
        accepted_types = type_aliases.get(wanted_type, {wanted_type})

        result: list[str] = []
        seen: set[str] = set()
        for row_platform, row_type, row_value, enabled in rows:
            if _norm(row_platform) not in accepted_platforms:
                continue
            if _norm(row_type) not in accepted_types:
                continue

            # Supports boolean, common textual status, and integer 1/0 columns.
            enabled_text = str(enabled).strip().lower()
            is_enabled = enabled is True or enabled_text in {
                "1", "true", "t", "yes", "y", "enabled", "active"
            }
            if not is_enabled:
                continue

            value = str(row_value or "").strip()
            dedupe_key = value.casefold()
            if value and dedupe_key not in seen:
                seen.add(dedupe_key)
                result.append(value)

        return apply_test_limit(result)
    except TargetStoreError:
        raise
    except Exception as exc:
        raise TargetStoreError(
            f"Failed querying public.monitor_targets for {platform}/{target_type}: {exc}"
        ) from exc
    finally:
        try:
            conn.close()
        except Exception:
            # Do not hide the actual query/schema error with a close error.
            pass


def load_target_rows(
    platform: str,
    target_type: str,
    *,
    enabled_only: bool = True,
) -> list[dict]:
    """Full monitor_targets rows for scrapers that need more than the value.

    Each row: {id, value, url, external_id, group_name, enabled, extra}, ordered
    by (sort_order, id). Like load_targets this fails closed (TargetStoreError)
    and never falls back to local files. Platform/type are matched exactly
    (no aliasing) because this is the canonical vocabulary used by the UI.
    """
    if not str(platform or "").strip() or not str(target_type or "").strip():
        raise TargetStoreError("Both platform and target_type are required")
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, value, url, external_id, group_name, enabled, extra
                   FROM public.monitor_targets
                   WHERE platform = %s AND target_type = %s
                     AND (%s = FALSE OR enabled = TRUE)
                   ORDER BY sort_order, id""",
                (platform, target_type, bool(enabled_only)),
            )
            cols = ("id", "value", "url", "external_id", "group_name", "enabled", "extra")
            return apply_test_limit([dict(zip(cols, r)) for r in cur.fetchall()])
    except TargetStoreError:
        raise
    except Exception as exc:
        raise TargetStoreError(
            f"Failed querying public.monitor_targets for {platform}/{target_type}: {exc}"
        ) from exc
    finally:
        try:
            conn.close()
        except Exception:
            pass
