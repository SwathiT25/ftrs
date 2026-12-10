"""The list of websites the Trusted Source scraper reads, kept in the news database.

Turn it on with TS_SITES_STORE=db (needs NEWS_DB_URL). The dashboard writes the tables below; the scraper reads
them (backend/services/trusted_sources_db.py in the website-scraper repo) and crawls new websites when
`crawl_requested_at` is newer than `crawl_started_at`. Deleting a website only marks it deleted, so articles and
runs that mention it stay readable.

This module has its own writable connection. db_source.py's connection is read-only on purpose.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Any
from urllib.parse import urlparse

SCHEMA = os.getenv("TS_SITES_SCHEMA", "raw")
if not re.fullmatch(r"[a-z_][a-z0-9_]*", SCHEMA):
    raise RuntimeError(f"TS_SITES_SCHEMA must be a plain lowercase name, got {SCHEMA!r}")
SITES = f"{SCHEMA}.trusted_source_sites"
GROUPS = f"{SCHEMA}.trusted_source_groups"
TYPES = ("news", "government", "think_tank", "defense", "military", "international", "journal", "academic_journal", "portal", "maritime", "tracker", "other")
PENDING_WARN_MINUTES = 10

_LOCK = threading.Lock()
_CONN = None
_READY = False


class SiteError(Exception):
    """Something the user can fix: carries the HTTP status the API should answer with."""

    def __init__(self, message: str, status: int = 422, existing: dict | None = None):
        super().__init__(message)
        self.status = status
        self.existing = existing


def enabled() -> bool:
    return os.getenv("TS_SITES_STORE", "").strip().lower() == "db" and bool(os.getenv("NEWS_DB_URL", "").strip())


# ------------------------------ input checks ------------------------------

def bare_domain(url_or_host: str) -> str:
    """Lowercase host without port or a leading www. - the same rule the scraper uses to tell websites apart."""
    value = (url_or_host or "").strip()
    if "://" in value:
        value = urlparse(value).netloc
    value = value.lower().split(":")[0].strip()
    return value[4:] if value.startswith("www.") else value


def normalize_url(raw: str) -> tuple[str, str]:
    """(url, domain) for what a user typed. Adds https:// when there is no scheme. Raises SiteError for anything unusable."""
    text = (raw or "").strip()
    if not text:
        raise SiteError("Enter the website's address, for example https://www.example.com.")
    if re.search(r"\s", text):
        raise SiteError("The address can't contain spaces.")
    if "://" not in text:
        text = "https://" + text
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        raise SiteError("The address must start with http:// or https://.")
    if parsed.username or parsed.password:
        raise SiteError("Remove the user name and password from the address.")
    host = (parsed.hostname or "").lower()
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z0-9-]{2,}", host) or ".." in host:
        raise SiteError("That doesn't look like a website address. It needs a domain such as example.com.")
    if len(text) > 500:
        raise SiteError("The address is too long (500 characters at most).")
    return text, bare_domain(text)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")[:60]


def _clean(patch: dict) -> dict:
    """Validated column values for the fields a caller may set."""
    out: dict[str, Any] = {}
    if "label" in patch:
        out["label"] = str(patch["label"] or "").strip()[:200]
    if "type" in patch:
        t = slug(str(patch["type"] or "")) or "news"
        out["type"] = t
    if "language" in patch:
        lang = str(patch["language"] or "").strip().lower()[:12] or "en"
        if not re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,8})?", lang):
            raise SiteError("Language must be a code such as en, hi or zh.")
        out["language"] = lang
    if "notes" in patch:
        out["notes"] = str(patch["notes"] or "").strip()[:1000]
    if "enabled" in patch:
        out["enabled"] = bool(patch["enabled"])
    for key in ("feed_url", "sitemap_url"):
        if key in patch:
            value = str(patch[key] or "").strip()
            out[key] = normalize_url(value)[0] if value else None
    return out


# -------------------------------- database --------------------------------

def _connect():
    global _CONN
    import psycopg2
    if _CONN is None or _CONN.closed:
        _CONN = psycopg2.connect(os.environ["NEWS_DB_URL"], connect_timeout=8)
        _CONN.autocommit = False
    return _CONN


def _run(work):
    """Run work(cursor) in one transaction on the shared connection. Retries once if the connection had dropped."""
    import psycopg2
    import psycopg2.extras
    global _CONN
    with _LOCK:
        for attempt in (1, 2):
            try:
                conn = _connect()
                _ensure_schema(conn)
                with conn:
                    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                        cur.execute("SET LOCAL statement_timeout = 20000")
                        return work(cur)
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                try:
                    if _CONN is not None:
                        _CONN.close()
                finally:
                    _CONN = None
                if attempt == 2:
                    raise


def _ensure_schema(conn) -> None:
    """Create the tables once, in their own transaction so a later failure can't undo them."""
    global _READY
    if _READY:
        return
    with conn:
        with conn.cursor() as cur:
            _create_tables(cur)
    _READY = True


def _create_tables(cur) -> None:
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {GROUPS} (key text PRIMARY KEY, label text NOT NULL)""")
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {SITES} (
        id bigserial PRIMARY KEY, url text NOT NULL, domain text NOT NULL,
        label text NOT NULL DEFAULT '', group_key text NOT NULL DEFAULT 'general',
        type text NOT NULL DEFAULT 'news', language text NOT NULL DEFAULT 'en', notes text NOT NULL DEFAULT '',
        feed_url text, sitemap_url text, enabled boolean NOT NULL DEFAULT true,
        crawl_requested_at timestamptz, crawl_started_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
        updated_by text, deleted_at timestamptz)""")
    cur.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS trusted_source_sites_domain_uq ON {SITES} (domain) WHERE deleted_at IS NULL")


def reset_for_tests() -> None:
    """Forget the cached connection and schema check (tests point TS_SITES_SCHEMA somewhere else)."""
    global _CONN, _READY
    with _LOCK:
        if _CONN is not None and not _CONN.closed:
            _CONN.close()
        _CONN, _READY = None, False


# ---------------------------------- reads ----------------------------------

_COLS = ("id, url, domain, label, group_key, type, language, notes, feed_url, sitemap_url, enabled, "
         "crawl_requested_at, crawl_started_at, created_at, updated_at, updated_by")


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _crawl_state(row: dict) -> str | None:
    """Where a crawl asked for from the dashboard is: requested (waiting for the scraper), started, or None."""
    req, started = row.get("crawl_requested_at"), row.get("crawl_started_at")
    if req is None:
        return None
    return "started" if started is not None and started >= req else "requested"


def _stalled(row: dict) -> bool:
    """A crawl was asked for, the scraper has not started it, and it has been waiting too long."""
    from datetime import datetime, timedelta, timezone
    req = row.get("crawl_requested_at")
    return _crawl_state(row) == "requested" and datetime.now(timezone.utc) - req > timedelta(minutes=PENDING_WARN_MINUTES)


def _public(row: dict) -> dict:
    return {
        "id": int(row["id"]), "url": row["url"], "domain": row["domain"], "label": row["label"], "group": row["group_key"],
        "type": row["type"], "language": row["language"], "notes": row["notes"], "feed_url": row["feed_url"], "sitemap_url": row["sitemap_url"],
        "enabled": bool(row["enabled"]), "crawl_state": _crawl_state(row), "crawl_stalled": _stalled(row),
        "crawl_requested_at": _iso(row["crawl_requested_at"]), "crawl_started_at": _iso(row["crawl_started_at"]),
        "created_at": _iso(row["created_at"]), "updated_at": _iso(row["updated_at"]), "updated_by": row["updated_by"],
    }


def list_sites() -> list[dict]:
    def work(cur):
        cur.execute(f"SELECT {_COLS} FROM {SITES} WHERE deleted_at IS NULL ORDER BY label, domain")
        return [_public(r) for r in cur.fetchall()]
    return _run(work)


def get_site(site_id: int) -> dict | None:
    def work(cur):
        cur.execute(f"SELECT {_COLS} FROM {SITES} WHERE id = %s AND deleted_at IS NULL", (int(site_id),))
        row = cur.fetchone()
        return _public(row) if row else None
    return _run(work)


def list_groups() -> list[dict]:
    def work(cur):
        cur.execute(f"""SELECT g.key, g.label, count(s.id) FILTER (WHERE s.deleted_at IS NULL) AS sites
                        FROM {GROUPS} g LEFT JOIN {SITES} s ON s.group_key = g.key GROUP BY g.key, g.label ORDER BY g.label""")
        return [{"key": r["key"], "label": r["label"], "sites": int(r["sites"])} for r in cur.fetchall()]
    return _run(work)


# --------------------------------- writes ----------------------------------

def _ensure_group(cur, group: str) -> str:
    """The group key for what the user picked or typed; a new name creates the group."""
    key = slug(group) or "general"
    cur.execute(f"INSERT INTO {GROUPS} (key, label) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                (key, (group or "General").strip() if key != "general" else "General"))
    return key


def _existing_by_domain(cur, domain: str, exclude_id: int | None = None) -> dict | None:
    cur.execute(f"SELECT {_COLS} FROM {SITES} WHERE domain = %s AND deleted_at IS NULL AND id IS DISTINCT FROM %s", (domain, exclude_id))
    row = cur.fetchone()
    return _public(row) if row else None


def _duplicate(existing: dict) -> SiteError:
    name = existing["label"] or existing["domain"]
    return SiteError(f"{existing['domain']} is already in the list as “{name}”.", 409, existing)


def _race_safe(call):
    """Two people adding the same domain at once: the second one hits the unique index. Report it like any duplicate."""
    import psycopg2.errors
    try:
        return call()
    except psycopg2.errors.UniqueViolation as exc:
        raise SiteError("That website is already in the list.", 409) from exc


def add_site(data: dict, user: str | None = None) -> dict:
    """Save a new website and ask the scraper to crawl it. Raises SiteError for a bad address or a duplicate."""
    url, domain = normalize_url(data.get("url", ""))
    fields = _clean({k: v for k, v in data.items() if k in ("label", "type", "language", "notes", "enabled", "feed_url", "sitemap_url")})

    def work(cur):
        existing = _existing_by_domain(cur, domain)
        if existing:
            raise _duplicate(existing)
        group = _ensure_group(cur, data.get("group") or "general")
        cur.execute(
            f"""INSERT INTO {SITES} (url, domain, label, group_key, type, language, notes, feed_url, sitemap_url, enabled, crawl_requested_at, updated_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END, %s) RETURNING {_COLS}""",
            (url, domain, fields.get("label") or domain, group, fields.get("type", "news"), fields.get("language", "en"), fields.get("notes", ""),
             fields.get("feed_url"), fields.get("sitemap_url"), fields.get("enabled", True), fields.get("enabled", True), user))
        return _public(cur.fetchone())
    return _race_safe(lambda: _run(work))


def update_site(site_id: int, patch: dict, user: str | None = None) -> dict | None:
    """Change a website. Returns None if it doesn't exist. Changing the address re-checks for a duplicate and asks for a new crawl."""
    new_url = None
    if "url" in patch:
        new_url = normalize_url(patch["url"])
    fields = _clean({k: v for k, v in patch.items() if k in ("label", "type", "language", "notes", "enabled", "feed_url", "sitemap_url")})

    def work(cur):
        sets: list[str] = []
        params: list = []
        cur.execute(f"SELECT {_COLS} FROM {SITES} WHERE id = %s AND deleted_at IS NULL FOR UPDATE", (int(site_id),))
        current = cur.fetchone()
        if not current:
            return None
        for col, value in fields.items():
            sets.append(f"{col} = %s")
            params.append(value)
        if new_url:
            url, domain = new_url
            existing = _existing_by_domain(cur, domain, int(site_id))
            if existing:
                raise _duplicate(existing)
            sets += ["url = %s", "domain = %s", "crawl_requested_at = now()"]
            params += [url, domain]
        if "group" in patch:
            sets.append("group_key = %s")
            params.append(_ensure_group(cur, patch.get("group") or "general"))
        if fields.get("enabled") is True and not current["enabled"] and not new_url:
            sets.append("crawl_requested_at = now()")      # switched back on: crawl it again
        if not sets:
            return _public(current)
        cur.execute(f"UPDATE {SITES} SET {', '.join(sets)}, updated_at = now(), updated_by = %s WHERE id = %s RETURNING {_COLS}",
                    (*params, user, int(site_id)))
        return _public(cur.fetchone())
    return _race_safe(lambda: _run(work))


def delete_site(site_id: int, user: str | None = None) -> bool:
    """Mark a website deleted. Its articles and past runs are not touched."""
    def work(cur):
        cur.execute(f"UPDATE {SITES} SET deleted_at = now(), updated_at = now(), updated_by = %s WHERE id = %s AND deleted_at IS NULL", (user, int(site_id)))
        return cur.rowcount > 0
    return _run(work)


def request_crawl(site_ids: list[int], user: str | None = None) -> list[dict]:
    """Ask the scraper to crawl these websites now. Disabled websites are skipped."""
    ids = [int(i) for i in site_ids]

    def work(cur):
        if not ids:
            return []
        cur.execute(f"UPDATE {SITES} SET crawl_requested_at = now(), updated_by = %s WHERE id = ANY(%s) AND deleted_at IS NULL AND enabled RETURNING {_COLS}", (user, ids))
        return [_public(r) for r in cur.fetchall()]
    return _run(work)


def _domains_present_readonly() -> set[str]:
    """Domains already stored, read on a separate read-only connection. Empty if the table does not exist yet (nothing is created)."""
    import psycopg2
    conn = psycopg2.connect(os.environ["NEWS_DB_URL"], connect_timeout=8)
    try:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", (SITES,))
            if cur.fetchone()[0] is None:
                return set()
            cur.execute(f"SELECT domain FROM {SITES} WHERE deleted_at IS NULL")
            return {r[0] for r in cur.fetchall()}
    finally:
        conn.close()


def seed(entries: list[dict], groups: dict[str, str], apply: bool = False) -> dict:
    """Copy a urls.json into the tables. A dry run (the default) writes nothing, not even the tables. Keeps ids; skips domains already present."""
    plan = {"entries": len(entries), "groups": len(groups), "inserted": 0, "skipped_existing": 0, "invalid": []}
    if not apply:
        have = _domains_present_readonly()
        for e in entries:
            try:
                domain = normalize_url(e.get("url", ""))[1]
            except SiteError as exc:
                plan["invalid"].append({"url": e.get("url"), "why": str(exc)})
                continue
            if domain in have:
                plan["skipped_existing"] += 1
            else:
                have.add(domain)
                plan["inserted"] += 1
        return plan

    def work(cur):
        cur.execute(f"SELECT domain FROM {SITES} WHERE deleted_at IS NULL")
        have = {r["domain"] for r in cur.fetchall()}
        for key, label in groups.items():
            cur.execute(f"INSERT INTO {GROUPS} (key, label) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING", (key, label))
        for e in entries:
            try:
                url, domain = normalize_url(e.get("url", ""))
            except SiteError as exc:
                plan["invalid"].append({"url": e.get("url"), "why": str(exc)})
                continue
            if domain in have:
                plan["skipped_existing"] += 1
                continue
            have.add(domain)
            plan["inserted"] += 1
            group = slug(e.get("group") or "general") or "general"
            cur.execute(f"INSERT INTO {GROUPS} (key, label) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING", (group, groups.get(group, group.replace("_", " ").title())))
            cur.execute(
                f"""INSERT INTO {SITES} (id, url, domain, label, group_key, type, language, notes, feed_url, sitemap_url, enabled, updated_by)
                    VALUES (COALESCE(%s::bigint, nextval(pg_get_serial_sequence('{SITES}', 'id'))), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'seed')""",
                (e.get("id"), url, domain, e.get("label") or domain, group, slug(e.get("type") or "") or "news", (e.get("language") or "en").lower(),
                 e.get("notes") or "", e.get("feed_url") or None, e.get("sitemap_url") or None, bool(e.get("enabled", True))))
        # keep new ids above the ones just copied
        cur.execute(f"SELECT setval(pg_get_serial_sequence('{SITES}', 'id'), GREATEST((SELECT max(id) FROM {SITES}), 1))")
        return plan
    return _run(work)
