"""News Monitoring backend (pipeline health of SATP, GDELT and Trusted Source).

Importing this package fills in the database settings it needs from the platform's own news-database variables (NEWS_PG_*, the same
ones news_backend uses), so no second copy of the password is kept: NEWS_DB_URL is built from them when it is not set, and
DB_SOURCES defaults to all three sources and TS_SITES_STORE to "db" (the Sources tab reads and edits raw.trusted_source_sites, the website list
the Trusted Source scraper itself reads; only admins can change it). Set TS_SITES_STORE=api to go through the scraper's API instead. Setting either variable explicitly (backend/.env) wins. Nothing connects here.
"""
import os
from urllib.parse import quote


def apply_db_defaults(env=None) -> None:
    env = os.environ if env is None else env
    if not env.get("NEWS_DB_URL", "").strip():
        host, port, user, pw, name = (env.get(k, "").strip() for k in ("NEWS_PG_HOST", "NEWS_PG_PORT", "NEWS_PG_USER", "NEWS_PG_PASSWORD", "NEWS_PG_DBNAME"))
        if host and user and name:
            env["NEWS_DB_URL"] = f"postgresql://{quote(user, safe='')}:{quote(pw, safe='')}@{host}:{port or '5432'}/{quote(name, safe='')}"
    if env.get("NEWS_DB_URL", "").strip() and not env.get("DB_SOURCES", "").strip():
        env["DB_SOURCES"] = "ts,satp,gdelt"
        env.setdefault("TS_SITES_STORE", "db")


apply_db_defaults()
