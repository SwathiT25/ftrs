"""Resolve the central PostgreSQL settings (DB_HOST/PORT/NAME/USER/PASSWORD) once, for everyone.

Targets (target_store.py), the central run logger and most scrapers read the plain DB_* variables.
Several platforms only define prefixed ones in their own .env (INSTAGRAM_DB_*, LINKEDIN_DB_*, PINTEREST_DB_*,
TARGETS_DB_*, YOUTUBE_DB_*, PG_*). ensure_db_env() fills in any missing DB_* so a scraper started from
cron, a clean shell or run_all_scrapers.py works the same as one started from a shell that already exports them.

Order (never overrides a value that is already set in the process environment):
  1. DB_* already in the environment
  2. social_media/.env
  3. a prefixed variant in the environment (e.g. INSTAGRAM_DB_HOST)
  4. a platform .env under social_media/ (first one that has a complete set)
All platforms point at the same database, so the first complete set found is used.
"""
from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import dotenv_values
except Exception:  # python-dotenv missing: only the process environment can be used
    dotenv_values = None

ROOT = Path(__file__).resolve().parent
_FIELDS = ("HOST", "PORT", "NAME", "USER", "PASSWORD")
_PREFIXES = ("", "TARGETS_", "YOUTUBE_", "INSTAGRAM_", "LINKEDIN_", "PINTEREST_", "SNAPCHAT_",
             "TIKTOK_", "TELEGRAM_", "REDDIT_", "FACEBOOK_")
_SKIP_DIRS = {".git", ".venv", ".venv310", "venv", "node_modules", "__pycache__", "backup", "backups",
              "archive", "archives", "tests", "test", "central_tests"}


def _names(field: str):
    for prefix in _PREFIXES:
        yield f"{prefix}DB_{field}"
    pg = {"NAME": ("PG_DATABASE", "PG_DBNAME", "PG_NAME")}.get(field, (f"PG_{field}",))
    yield from pg


def _pick(values, field: str):
    for n in _names(field):
        v = values.get(n)
        if v not in (None, ""):
            return v
    return None


def _complete(values) -> dict | None:
    """A full DB_* set from a mapping (plain or prefixed names), or None if any field is missing."""
    found = {f: _pick(values, f) for f in _FIELDS}
    return found if all(found.values()) else None


def _env_files():
    top = ROOT / ".env"
    if top.is_file():
        yield top
    for pattern in ("*/.env", "*/*/.env", "*/*/*/.env"):
        for p in sorted(ROOT.glob(pattern)):
            try:
                rel = p.relative_to(ROOT)
            except ValueError:
                continue
            if any(part in _SKIP_DIRS for part in rel.parts[:-1]):
                continue
            yield p


def ensure_db_env() -> str | None:
    """Make sure os.environ has DB_HOST/PORT/NAME/USER/PASSWORD. Returns where they came from
    ("environment", "<relative .env path>", "prefixed environment") or None if they could not be found."""
    if all(os.environ.get(f"DB_{f}") for f in _FIELDS):
        return "environment"
    source = None
    candidate = _complete(os.environ)
    if candidate:
        source = "prefixed environment"
    elif dotenv_values is not None:
        for path in _env_files():
            try:
                candidate = _complete(dotenv_values(path))
            except Exception:
                candidate = None
            if candidate:
                source = str(path.relative_to(ROOT))
                break
    if not candidate:
        return None
    for field in _FIELDS:
        if not os.environ.get(f"DB_{field}"):
            os.environ[f"DB_{field}"] = str(candidate[field])
    return source


def apply_test_limit(items):
    """TEST ONLY: SCRAPER_TEST_TARGET_LIMIT=N keeps just the first N targets (per platform/type) so a full
    pipeline run can be checked quickly. Unset / 0 / invalid = no effect."""
    try:
        n = int(os.environ.get("SCRAPER_TEST_TARGET_LIMIT", "") or 0)
    except ValueError:
        n = 0
    return items[:n] if n > 0 else items


if __name__ == "__main__":  # python db_env.py -> where would the DB settings come from? (no secrets printed)
    src = ensure_db_env()
    print("DB settings:", src or "NOT FOUND",
          {f: bool(os.environ.get(f"DB_{f}")) for f in _FIELDS})
