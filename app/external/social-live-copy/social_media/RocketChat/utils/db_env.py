"""Database + .env helpers shared by the Rocket.Chat scraper utils.

Environment variables (first match wins):
    TARGETS_DB_HOST / DB_HOST
    TARGETS_DB_PORT / DB_PORT
    TARGETS_DB_NAME / DB_NAME
    TARGETS_DB_USER / DB_USER
    TARGETS_DB_PASSWORD / DB_PASSWORD

.env files are read most-specific first and never override each other:
    <package>/.env  ->  social_media/.env  ->  <project root>/.env
"""
import os
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import create_engine

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def env_candidates(package_root: Path = PACKAGE_ROOT) -> list[Path]:
    root = Path(package_root).resolve()
    return [
        root / ".env",
        root.parent / ".env",
        root.parent.parent / ".env",
    ]


def load_env(package_root: Path = PACKAGE_ROOT) -> list[Path]:
    """Load every existing .env candidate; returns the files that were read."""
    loaded = []
    for path in env_candidates(package_root):
        if path.exists():
            load_dotenv(path, override=False)
            loaded.append(path)
    return loaded


def first_env(*names, default=None):
    for name in names:
        value = os.getenv(name)
        if value not in (None, ""):
            return value
    return default


def get_db_settings(package_root: Path = PACKAGE_ROOT) -> dict:
    load_env(package_root)

    settings = {
        "host": first_env("TARGETS_DB_HOST", "DB_HOST"),
        "port": first_env("TARGETS_DB_PORT", "DB_PORT"),
        "name": first_env("TARGETS_DB_NAME", "DB_NAME"),
        "user": first_env("TARGETS_DB_USER", "DB_USER"),
        "password": first_env("TARGETS_DB_PASSWORD", "DB_PASSWORD"),
    }

    labels = {
        "host": "TARGETS_DB_HOST",
        "port": "TARGETS_DB_PORT",
        "name": "TARGETS_DB_NAME",
        "user": "TARGETS_DB_USER",
        "password": "TARGETS_DB_PASSWORD",
    }
    missing = [labels[k] for k, v in settings.items() if not v]

    if missing:
        checked = "\n".join(str(p) for p in env_candidates(package_root))
        raise RuntimeError(
            "Database environment variables are missing: "
            + ", ".join(missing)
            + f"\nChecked:\n{checked}"
        )

    return settings


def build_engine(package_root: Path = PACKAGE_ROOT):
    s = get_db_settings(package_root)
    url = (
        "postgresql+psycopg2://"
        f"{quote_plus(s['user'])}:{quote_plus(s['password'])}"
        f"@{s['host']}:{s['port']}/{s['name']}"
    )
    return create_engine(url, pool_pre_ping=True)
