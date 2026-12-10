#!/usr/bin/env python3
"""Deterministic, resumable publication-time backfill.

The command streams explicit publication metadata from source pages and can
persist it to the PostgreSQL sidecar used by OpenSearch ingestion. Audit
artifacts remain optional; this command itself never writes OpenSearch.

All generated timestamps are IST (+05:30). GDELT timestamps are not consulted
for publication time.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import email.utils
import hashlib
import html.parser
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree

import psycopg
import requests
from db_retry import is_transient_db_error, retry_settings, wait_before_retry
from psycopg.rows import dict_row
from zoneinfo import ZoneInfo

from time_utils import IST, iso_ist, now_ist

VERSION = "1.2.0"
DB_SCHEMA = "raw"
SOURCE_TABLES = ("scraped_articles", "china_myanmar_scraped_articles", "scraped_articles_trusted")
PUBLICATION_TABLE = "article_publication_metadata"
TRACKING_QUERY_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}
USER_AGENT = "gdelt-publication-backfill/1.0"
DEFAULT_DB_HOST = os.environ.get("PGHOST", "10.10.180.241")
DEFAULT_DB_PORT = int(os.environ.get("PGPORT", "13355"))
DEFAULT_DB_NAME = os.environ.get("PGDATABASE", "shaktidb_news")
PUB_DB_RETRY_ATTEMPTS, PUB_DB_RETRY_DELAY_SECONDS, PUB_DB_RETRY_MAX_DELAY_SECONDS = retry_settings("PUB_BACKFILL")
DEFAULT_DB_USER = os.environ.get("PGUSER", "REDACTED")

CREATE_PUBLICATION_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.{PUBLICATION_TABLE} (
    source_table TEXT NOT NULL,
    article_id BIGINT NOT NULL,
    url TEXT,
    canonical_url TEXT,
    published_at TIMESTAMPTZ,
    published_at_raw TEXT,
    published_at_source TEXT NOT NULL,
    published_at_confidence TEXT NOT NULL,
    published_at_precision TEXT,
    published_at_timezone TEXT,
    published_at_conflict BOOLEAN NOT NULL DEFAULT FALSE,
    publication_candidates JSONB NOT NULL DEFAULT '[]'::jsonb,
    extraction_status TEXT NOT NULL,
    extraction_reason TEXT,
    observed_at TIMESTAMPTZ NOT NULL,
    last_attempt_at TIMESTAMPTZ NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (source_table, article_id)
)
"""

UPSERT_PUBLICATION_SQL = f"""
INSERT INTO {DB_SCHEMA}.{PUBLICATION_TABLE} (
    source_table, article_id, url, canonical_url, published_at, published_at_raw,
    published_at_source, published_at_confidence, published_at_precision,
    published_at_timezone, published_at_conflict, publication_candidates,
    extraction_status, extraction_reason, observed_at, last_attempt_at, attempt_count
) VALUES (
    %(source_table)s, %(article_id)s, %(url)s, %(canonical_url)s, %(published_at)s,
    %(published_at_raw)s, %(published_at_source)s, %(published_at_confidence)s,
    %(published_at_precision)s, %(published_at_timezone)s, %(published_at_conflict)s,
    %(publication_candidates)s::jsonb, %(extraction_status)s, %(extraction_reason)s,
    %(observed_at)s, %(last_attempt_at)s, 1
)
ON CONFLICT (source_table, article_id) DO UPDATE SET
    url = EXCLUDED.url,
    canonical_url = EXCLUDED.canonical_url,
    published_at = EXCLUDED.published_at,
    published_at_raw = EXCLUDED.published_at_raw,
    published_at_source = EXCLUDED.published_at_source,
    published_at_confidence = EXCLUDED.published_at_confidence,
    published_at_precision = EXCLUDED.published_at_precision,
    published_at_timezone = EXCLUDED.published_at_timezone,
    published_at_conflict = EXCLUDED.published_at_conflict,
    publication_candidates = EXCLUDED.publication_candidates,
    extraction_status = EXCLUDED.extraction_status,
    extraction_reason = EXCLUDED.extraction_reason,
    observed_at = EXCLUDED.observed_at,
    last_attempt_at = EXCLUDED.last_attempt_at,
    attempt_count = {DB_SCHEMA}.{PUBLICATION_TABLE}.attempt_count + 1
"""


class BackfillError(RuntimeError):
    """Expected per-record backfill failure."""


class CacheMiss(BackfillError):
    pass


class MetadataParser(html.parser.HTMLParser):
    """Collect only explicit metadata, JSON-LD, and nothing from article text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: list[dict[str, str]] = []
        self.jsonld: list[Any] = []
        self._jsonld_parts: Optional[list[str]] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        attrs_map = {key.lower(): value or "" for key, value in attrs}
        if tag.lower() == "meta":
            name = (attrs_map.get("property") or attrs_map.get("name") or "").strip()
            content = attrs_map.get("content", "")
            if name and content:
                self.meta.append({"name": name, "content": content})
        elif tag.lower() == "script":
            script_type = attrs_map.get("type", "").lower().split(";", 1)[0].strip()
            if script_type == "application/ld+json":
                self._jsonld_parts = []

    def handle_data(self, data: str) -> None:
        if self._jsonld_parts is not None:
            self._jsonld_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "script" or self._jsonld_parts is None:
            return
        raw = "".join(self._jsonld_parts).strip()
        self._jsonld_parts = None
        if not raw:
            return
        try:
            self.jsonld.append(json.loads(raw))
        except (TypeError, ValueError, json.JSONDecodeError):
            return


def canonicalize_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    value = url.strip()
    parts = urlsplit(value)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None
    hostname = (parts.hostname or "").lower()
    if not hostname:
        return None
    port = parts.port
    netloc = hostname
    if port is not None and not ((parts.scheme.lower() == "http" and port == 80) or
                                 (parts.scheme.lower() == "https" and port == 443)):
        netloc = f"{hostname}:{port}"
    path = parts.path or "/"
    query_pairs = [
        (key, val)
        for key, val in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_QUERY_KEYS and not key.lower().startswith("utm_")
    ]
    query_pairs.sort()
    return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(query_pairs), ""))


def _source_priority(source: str) -> int:
    if source.startswith("rss."):
        return 1
    if source == "jsonld.datePublished":
        return 2
    if source == "opengraph.article:published_time":
        return 3
    return 4


def _confidence(source: str) -> str:
    if source == "jsonld.datePublished":
        return "high"
    return "medium"


def _walk_json(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _feed_candidates(body: bytes) -> list[dict[str, str]]:
    stripped = body.lstrip()
    if not stripped.startswith(b"<"):
        return []
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return []

    candidates: list[dict[str, str]] = []
    for element in root.iter():
        local_name = element.tag.rsplit("}", 1)[-1].lower() if isinstance(element.tag, str) else ""
        if local_name == "pubdate" and (element.text or "").strip():
            candidates.append({"raw": element.text or "", "source": "rss.pubDate"})
        elif local_name == "published" and (element.text or "").strip():
            candidates.append({"raw": element.text or "", "source": "rss.published"})
    return candidates


def _page_candidates(body: bytes) -> list[dict[str, str]]:
    parser = MetadataParser()
    parser.feed(body.decode("utf-8", errors="replace"))
    candidates: list[dict[str, str]] = []

    for obj in parser.jsonld:
        for item in _walk_json(obj):
            value = item.get("datePublished")
            if isinstance(value, (str, int, float)) and str(value).strip():
                candidates.append({"raw": str(value), "source": "jsonld.datePublished"})

    for meta in parser.meta:
        name = meta["name"].strip().lower()
        raw = meta["content"]
        if name == "article:published_time":
            candidates.append({"raw": raw, "source": "opengraph.article:published_time"})
        elif name in {"datepublished", "datepublishedtime", "pubdate", "publishdate"}:
            candidates.append({"raw": raw, "source": "html_meta.datePublished"})
    return candidates


def parse_source_timestamp(raw: str, assume_timezone: Optional[ZoneInfo]) -> tuple[datetime, str, str]:
    """Return an aware datetime, precision, and timezone-assumption label."""

    value = raw.strip()
    if not value:
        raise BackfillError("empty publication metadata")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            parsed_date = date.fromisoformat(value)
        except ValueError as exc:
            raise BackfillError("malformed date-only publication metadata") from exc
        return datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=IST), "date", "Asia/Kolkata"

    normalized = value
    if re.search(r"\bIST$", normalized, flags=re.IGNORECASE):
        normalized = re.sub(r"\s+IST$", "+05:30", normalized, flags=re.IGNORECASE)
    elif re.search(r"\b(?:UTC|GMT)$", normalized, flags=re.IGNORECASE):
        normalized = re.sub(r"\s+(?:UTC|GMT)$", "+00:00", normalized, flags=re.IGNORECASE)
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"

    parsed: Optional[datetime] = None
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        # parsedate_to_datetime drops numeric offsets containing a colon on
        # some Python versions. parsedate_tz plus an explicit timezone keeps
        # the source offset before we normalize the value to IST.
        rfc_value = re.sub(r"([+-]\d{2}):(\d{2})$", r"\1\2", normalized)
        try:
            parts = email.utils.parsedate_tz(rfc_value)
            if parts is not None:
                offset_seconds = parts[-1]
                parsed = datetime(*parts[:6])
                if offset_seconds is not None:
                    parsed = parsed.replace(tzinfo=timezone(timedelta(seconds=offset_seconds)))
        except (TypeError, ValueError, IndexError, OverflowError):
            parsed = None
    if parsed is None:
        raise BackfillError("malformed publication timestamp")
    if parsed.tzinfo is None:
        if assume_timezone is None:
            raise BackfillError("publication timestamp has no timezone")
        parsed = parsed.replace(tzinfo=assume_timezone)
        assumption = str(assume_timezone)
    else:
        assumption = str(parsed.tzinfo)
    precision = "microsecond" if parsed.microsecond else "second"
    return parsed, precision, assumption


def extract_publication(
    body: bytes,
    content_type: str,
    *,
    assume_timezone: Optional[ZoneInfo],
    future_skew_minutes: int,
    min_year: int,
) -> dict[str, Any]:
    candidates = _feed_candidates(body)
    candidates.extend(_page_candidates(body))
    unique: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for candidate in candidates:
        key = (candidate["source"], candidate["raw"])
        if key not in seen:
            unique.append(candidate)
            seen.add(key)

    now = now_ist()
    valid: list[dict[str, Any]] = []
    parse_failures = 0
    future_rejections = 0
    for candidate in unique:
        try:
            parsed, precision, assumption = parse_source_timestamp(candidate["raw"], assume_timezone)
            if parsed.year < min_year:
                raise BackfillError("publication timestamp is before configured corpus range")
            if parsed > now + timedelta(minutes=future_skew_minutes):
                future_rejections += 1
                continue
            normalized = iso_ist(parsed, timespec="seconds" if precision != "microsecond" else "microseconds")
            valid.append({
                "raw": candidate["raw"],
                "source": candidate["source"],
                "confidence": _confidence(candidate["source"]),
                "normalized": normalized if precision != "date" else normalized[:10],
                "precision": precision,
                "timezone_assumption": assumption,
                "instant": parsed.timestamp(),
            })
        except BackfillError:
            parse_failures += 1

    valid.sort(key=lambda item: _source_priority(item["source"]))
    chosen = valid[0] if valid else None
    conflict = False
    if valid:
        first_instant = valid[0]["instant"]
        conflict = any(abs(item["instant"] - first_instant) > 1 for item in valid[1:])

    result: dict[str, Any] = {
        "published_at": chosen["normalized"] if chosen else None,
        "published_at_raw": chosen["raw"] if chosen else None,
        "published_at_source": chosen["source"] if chosen else "unknown",
        "published_at_confidence": chosen["confidence"] if chosen else "unknown",
        "published_at_precision": chosen["precision"] if chosen else None,
        "published_at_timezone": "Asia/Kolkata" if chosen else None,
        "published_at_conflict": conflict,
        "publication_candidates": [
            {key: item[key] for key in (
                "raw", "source", "confidence", "normalized", "precision", "timezone_assumption"
            )}
            for item in valid
        ],
        "candidate_count": len(unique),
    }
    if not unique:
        result["extraction_status"] = "unknown"
        result["extraction_reason"] = "no explicit publication metadata"
    elif chosen is None:
        result["extraction_status"] = "unknown"
        if future_rejections:
            result["extraction_reason"] = "all explicit publication timestamps were in the future"
        elif parse_failures:
            result["extraction_reason"] = "explicit publication metadata was malformed or timezone-naive"
        else:
            result["extraction_reason"] = "no valid publication timestamp"
    else:
        result["extraction_status"] = "conflict" if conflict else "ok"
        result["extraction_reason"] = None
    return result


class ResponseCache:
    def __init__(
        self, root: Path, *, no_fetch: bool, persist: bool,
        timeout: tuple[float, float], max_bytes: int, retries: int,
    ):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.no_fetch = no_fetch
        self.persist = persist
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.retries = retries
        self.local = threading.local()

    def _session(self) -> requests.Session:
        session = getattr(self.local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.1"})
            self.local.session = session
        return session

    def _paths(self, canonical_url: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
        return self.root / f"{digest}.body", self.root / f"{digest}.meta.json"

    def fetch(self, canonical_url: str) -> tuple[bytes, str, bool]:
        body_path, meta_path = self._paths(canonical_url)
        if body_path.is_file() and meta_path.is_file():
            return body_path.read_bytes(), json.loads(meta_path.read_text()).get("content_type", ""), True
        if self.no_fetch:
            raise CacheMiss("response not present in local cache")

        last_error: Optional[Exception] = None
        for attempt in range(1, self.retries + 1):
            try:
                response = self._session().get(canonical_url, timeout=self.timeout, allow_redirects=True)
                response.raise_for_status()
                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > self.max_bytes:
                    raise BackfillError("source response exceeds configured size limit")
                body = response.content
                if len(body) > self.max_bytes:
                    raise BackfillError("source response exceeds configured size limit")
                if self.persist:
                    tmp_suffix = f".{os.getpid()}.{threading.get_ident()}.tmp"
                    body_tmp = body_path.with_name(body_path.name + tmp_suffix)
                    meta_tmp = meta_path.with_name(meta_path.name + tmp_suffix)
                    body_tmp.write_bytes(body)
                    meta_tmp.write_text(json.dumps({
                        "url": canonical_url,
                        "content_type": response.headers.get("Content-Type", ""),
                        "cached_at": iso_ist(),
                    }, ensure_ascii=False, indent=2))
                    os.replace(body_tmp, body_path)
                    os.replace(meta_tmp, meta_path)
                return body, response.headers.get("Content-Type", ""), False
            except (requests.RequestException, BackfillError, ValueError) as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(min(2 ** (attempt - 1), 8))
        raise BackfillError(f"source fetch failed: {type(last_error).__name__}")


def _pgpassfile_available() -> bool:
    path = os.environ.get("PGPASSFILE") or os.path.join(os.path.expanduser("~"), ".pgpass")
    return os.path.isfile(path) and os.access(path, os.R_OK)


def connect_db(args: argparse.Namespace) -> psycopg.Connection:
    password = os.environ.get("PGPASSWORD")
    if password is None and not _pgpassfile_available():
        if sys.stdin.isatty():
            import getpass
            password = getpass.getpass("PostgreSQL password: ")
        else:
            raise SystemExit("set PGPASSWORD or provide a readable PGPASSFILE")
    kwargs: dict[str, Any] = {
        "host": args.host,
        "port": args.port,
        "dbname": args.dbname,
        "user": args.user,
        "connect_timeout": args.connect_timeout,
        "row_factory": dict_row,
    }
    if password is not None:
        kwargs["password"] = password
    conn = psycopg.connect(**kwargs)
    conn.read_only = not args.persist_db
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'Asia/Kolkata'")
        if args.persist_db:
            # only when missing: Postgres checks ownership before IF NOT EXISTS (non-owner lane role, sep v1.0)
            cur.execute(f"SELECT to_regclass('{DB_SCHEMA}.{PUBLICATION_TABLE}') AS t, "
                        f"to_regclass('{DB_SCHEMA}.{PUBLICATION_TABLE}_retry_idx') AS i")
            _have = cur.fetchone()
            if _have["t"] is None:
                cur.execute(CREATE_PUBLICATION_TABLE_SQL)
            if _have["i"] is None:
                cur.execute(
                    f"CREATE INDEX IF NOT EXISTS {PUBLICATION_TABLE}_retry_idx "
                    f"ON {DB_SCHEMA}.{PUBLICATION_TABLE} (source_table, extraction_status, last_attempt_at)"
                )
    conn.commit()
    return conn


def iter_articles(conn: psycopg.Connection, args: argparse.Namespace) -> Iterator[dict[str, Any]]:
    table = args.source_table
    publication_join = ""
    publication_filter = ""
    if args.missing_only or args.retry_unknown:
        publication_join = f"""
        LEFT JOIN {DB_SCHEMA}.{PUBLICATION_TABLE} p
          ON p.source_table = %(source_table)s AND p.article_id = a.id
        """
        filters = []
        if args.missing_only:
            filters.append("p.article_id IS NULL")
        if args.retry_unknown:
            filters.append(
                "(p.extraction_status = 'unknown' AND "
                "p.last_attempt_at < CURRENT_TIMESTAMP - "
                "(%(retry_unknown_hours)s * INTERVAL '1 hour'))"
            )
        publication_filter = "AND (" + " OR ".join(filters) + ")"
    order_by = "a.scraped_at DESC NULLS LAST, a.id DESC" if args.recent_first else "a.id"
    query = f"""
        SELECT a.id, a.sourceurl, a.article_title, a.scraped_at
        FROM {DB_SCHEMA}.{table} a
        {publication_join}
        WHERE a.id >= %(start_id)s
        {publication_filter}
        ORDER BY {order_by}
        {('LIMIT %(limit)s' if args.limit else '')}
    """
    params: dict[str, Any] = {
        "start_id": args.start_id,
        "source_table": args.source_table,
        "retry_unknown_hours": args.retry_unknown_hours,
    }
    if args.limit:
        params["limit"] = args.limit
    with conn.cursor(name="published_at_backfill_cursor", withhold=True) as cur:
        cur.itersize = args.fetch_size
        cur.execute(query, params)
        yield from cur


def persist_records(conn: psycopg.Connection, records: list[dict[str, Any]]) -> int:
    if not records:
        return 0
    params = []
    for record in records:
        params.append({
            "source_table": record["source_table"],
            "article_id": record["article_id"],
            "url": record.get("url"),
            "canonical_url": record.get("canonical_url"),
            "published_at": record.get("published_at"),
            "published_at_raw": record.get("published_at_raw"),
            "published_at_source": record.get("published_at_source") or "unknown",
            "published_at_confidence": record.get("published_at_confidence") or "unknown",
            "published_at_precision": record.get("published_at_precision"),
            "published_at_timezone": record.get("published_at_timezone"),
            "published_at_conflict": bool(record.get("published_at_conflict")),
            "publication_candidates": json.dumps(
                record.get("publication_candidates") or [], ensure_ascii=False
            ),
            "extraction_status": record.get("extraction_status") or "unknown",
            "extraction_reason": record.get("extraction_reason"),
            "observed_at": record.get("updated_at") or iso_ist(),
            "last_attempt_at": record.get("updated_at") or iso_ist(),
        })
    with conn.cursor() as cur:
        cur.executemany(UPSERT_PUBLICATION_SQL, params)
    conn.commit()
    return len(params)


def make_record(row: dict[str, Any], args: argparse.Namespace, fetcher: ResponseCache) -> tuple[dict[str, Any], Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    url = row.get("sourceurl")
    canonical_url = canonicalize_url(url)
    base: dict[str, Any] = {
        "article_id": int(row["id"]),
        "source_table": args.source_table,
        "url": url,
        "canonical_url": canonical_url,
        "title": row.get("article_title") or "",
        "scraped_at": iso_ist(row["scraped_at"]) if row.get("scraped_at") else None,
        "event_start_at": None,
        "event_end_at": None,
        "ingested_at": iso_ist(),
        "updated_at": iso_ist(),
    }
    if canonical_url is None:
        error = {
            "article_id": base["article_id"], "url": url,
            "error_type": "invalid_url", "observed_at": iso_ist(),
        }
        base.update({
            "published_at": None, "published_at_raw": None,
            "published_at_source": "unknown", "published_at_confidence": "unknown",
            "published_at_precision": None, "published_at_timezone": None,
            "published_at_conflict": False, "publication_candidates": [],
            "extraction_status": "unknown", "extraction_reason": "invalid URL",
        })
        return base, error, None

    try:
        body, content_type, from_cache = fetcher.fetch(canonical_url)
        publication = extract_publication(
            body, content_type, assume_timezone=args.assume_timezone,
            future_skew_minutes=args.future_skew_minutes, min_year=args.min_year,
        )
        base.update(publication)
        conflict = None
        if publication["published_at_conflict"]:
            conflict = {
                "article_id": base["article_id"], "url": url,
                "canonical_url": canonical_url, "observed_at": iso_ist(),
                "chosen_source": publication["published_at_source"],
                "chosen_raw": publication["published_at_raw"],
                "candidates": publication["publication_candidates"],
            }
        if publication["extraction_status"] == "unknown" and publication["extraction_reason"] != "no explicit publication metadata":
            error = {
                "article_id": base["article_id"], "url": url,
                "error_type": "publication_metadata_unusable",
                "error": publication["extraction_reason"], "observed_at": iso_ist(),
            }
        else:
            error = None
        base["response_from_cache"] = from_cache
        return base, error, conflict
    except BackfillError as exc:
        base.update({
            "published_at": None, "published_at_raw": None,
            "published_at_source": "unknown", "published_at_confidence": "unknown",
            "published_at_precision": None, "published_at_timezone": None,
            "published_at_conflict": False, "publication_candidates": [],
            "extraction_status": "unknown", "extraction_reason": str(exc),
            "response_from_cache": False,
        })
        error = {
            "article_id": base["article_id"], "url": url,
            "error_type": type(exc).__name__, "error": str(exc),
            "observed_at": iso_ist(),
        }
        return base, error, None


def repo_commit() -> Optional[str]:
    repo_root = Path(__file__).resolve().parents[2]
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_DB_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_DB_PORT)
    parser.add_argument("--dbname", default=DEFAULT_DB_NAME)
    parser.add_argument("--user", default=DEFAULT_DB_USER)
    parser.add_argument("--connect-timeout", type=int, default=15)
    parser.add_argument("--fetch-size", type=int, default=1000)
    parser.add_argument("--source-table", choices=SOURCE_TABLES, default="scraped_articles")
    parser.add_argument("--start-id", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0, help="0 means all rows from --start-id")
    parser.add_argument(
        "--recent-first",
        action="store_true",
        help="Process newest scraped_at rows first, then continue through older rows",
    )
    parser.add_argument("--workers", type=int, default=int(os.environ.get("PUB_BACKFILL_WORKERS", "32")))
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--max-response-mb", type=int, default=12)
    parser.add_argument("--future-skew-minutes", type=int, default=10)
    parser.add_argument("--min-year", type=int, default=1990)
    parser.add_argument("--assume-timezone", default=None, help="Only for timezone-naive source timestamps, e.g. Asia/Kolkata")
    parser.add_argument("--no-fetch", action="store_true", help="Use cache only; never fetch source URLs")
    parser.add_argument("--cache-responses", action="store_true", help="Persist fetched response bodies for retry/resume; disabled by default to protect disk space")
    parser.add_argument("--cache-dir", type=Path, default=Path("published_at_backfill/cache"))
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--no-artifacts", action="store_true", help="Do not write per-article JSONL artifacts; useful for the production DB sidecar")
    parser.add_argument("--persist-db", action="store_true", help="Upsert each extracted result into raw.article_publication_metadata")
    parser.add_argument("--db-batch-size", type=int, default=500)
    parser.add_argument(
        "--lock-file", type=Path,
        default=Path(os.environ.get("PUB_BACKFILL_LOCK_FILE", "/tmp/published_at_backfill.lock")),
        help="Exclusive lock used for persisted backfills",
    )
    parser.add_argument("--missing-only", action="store_true", help="Process only source rows without a sidecar record")
    parser.add_argument("--retry-unknown", action="store_true", help="Also retry unknown sidecar rows older than --retry-unknown-hours")
    parser.add_argument("--retry-unknown-hours", type=float, default=24.0)
    args = parser.parse_args(argv)
    if args.fetch_size <= 0 or args.workers <= 0 or args.limit < 0:
        parser.error("fetch-size and workers must be positive; limit cannot be negative")
    if args.max_response_mb <= 0 or args.retries <= 0:
        parser.error("max-response-mb and retries must be positive")
    if args.db_batch_size <= 0 or args.retry_unknown_hours < 0:
        parser.error("db-batch-size must be positive and retry-unknown-hours cannot be negative")
    if args.no_artifacts and args.output_dir:
        parser.error("--no-artifacts cannot be combined with --output-dir")
    if args.assume_timezone:
        try:
            args.assume_timezone = ZoneInfo(args.assume_timezone)
        except Exception as exc:
            parser.error(f"invalid --assume-timezone: {exc}")
    args.max_response_bytes = args.max_response_mb * 1024 * 1024
    return args


def run(args: argparse.Namespace) -> Optional[Path]:
    started = now_ist()
    output_dir: Optional[Path] = None
    paths: dict[str, Path] = {}
    if not args.no_artifacts:
        stamp = started.strftime("%Y-%m-%dT%H%M%S%z") + "IST"
        output_dir = (args.output_dir or Path("published_at_backfill") / stamp).resolve()
        if output_dir.exists() and any(output_dir.iterdir()):
            raise SystemExit(f"refusing to overwrite non-empty output directory: {output_dir}")
        output_dir.mkdir(parents=True, exist_ok=True)
        paths = {
            "articles": output_dir / "articles.enriched.jsonl",
            "chunks": output_dir / "chunks.enriched.jsonl",
            "errors": output_dir / "extraction_errors.jsonl",
            "conflicts": output_dir / "source_conflicts.jsonl",
            "report": output_dir / "validation_report.json",
            "manifest": output_dir / "run_manifest.json",
        }
        paths["chunks"].touch()

    counters: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()
    confidence_counts: Counter[str] = Counter()
    precision_counts: Counter[str] = Counter()
    fetch_counts: Counter[str] = Counter()
    cache = ResponseCache(
        args.cache_dir.resolve(), no_fetch=args.no_fetch, persist=args.cache_responses,
        timeout=(min(args.timeout, 10.0), args.timeout),
        max_bytes=args.max_response_bytes, retries=args.retries,
    )

    with contextlib.ExitStack() as stack:
        conn = stack.enter_context(connect_db(args))
        articles_file = stack.enter_context(
            (paths["articles"] if output_dir else Path(os.devnull)).open("w", encoding="utf-8")
        )
        errors_file = stack.enter_context(
            (paths["errors"] if output_dir else Path(os.devnull)).open("w", encoding="utf-8")
        )
        conflicts_file = stack.enter_context(
            (paths["conflicts"] if output_dir else Path(os.devnull)).open("w", encoding="utf-8")
        )
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=args.workers))
        pending: deque[tuple[Future, int]] = deque()
        db_pending: list[dict[str, Any]] = []

        def flush_db() -> None:
            if not args.persist_db or not db_pending:
                return
            counters["persisted"] += persist_records(conn, db_pending)
            db_pending.clear()

        def drain_one() -> None:
            future, _ = pending.popleft()
            record, error, conflict = future.result()
            articles_file.write(json.dumps(record, ensure_ascii=False) + "\n")
            counters["total"] += 1
            status = record.get("extraction_status")
            if status in {"ok", "conflict"}:
                counters["published_at_found"] += 1
                if status == "conflict":
                    counters["conflicts"] += 1
            else:
                counters["unknown"] += 1
            if record.get("published_at_source") and record["published_at_source"] != "unknown":
                source_counts[record["published_at_source"]] += 1
            if record.get("published_at_confidence"):
                confidence_counts[record["published_at_confidence"]] += 1
            if record.get("published_at_precision"):
                precision_counts[record["published_at_precision"]] += 1
            if record.get("response_from_cache") is True:
                fetch_counts["cache"] += 1
            elif record.get("response_from_cache") is False:
                fetch_counts["network"] += 1
            if error:
                counters["errors"] += 1
                errors_file.write(json.dumps(error, ensure_ascii=False) + "\n")
            if conflict:
                conflicts_file.write(json.dumps(conflict, ensure_ascii=False) + "\n")
            if args.persist_db:
                db_pending.append(record)
                if len(db_pending) >= args.db_batch_size:
                    flush_db()
            if counters["total"] % 10000 == 0:
                print(
                    f"publication progress: processed={counters['total']:,} "
                    f"found={counters['published_at_found']:,} unknown={counters['unknown']:,} "
                    f"persisted={counters['persisted']:,}",
                    flush=True,
                )

        def submit(row: dict[str, Any]) -> None:
            pending.append((pool.submit(make_record, row, args, cache), int(row["id"])))
            if len(pending) >= args.workers * 2:
                drain_one()

        for row in iter_articles(conn, args):
            submit(row)
        while pending:
            drain_one()
        flush_db()

    finished = now_ist()
    status = "db_sidecar_persisted" if args.persist_db else "offline_artifact_only"
    report = {
        "generated_at": iso_ist(finished),
        "timezone": "Asia/Kolkata",
        "timestamp_offset": "+05:30",
        "status": status,
        "source_table": args.source_table,
        "counts": dict(counters),
        "source_counts": dict(source_counts),
        "confidence_counts": dict(confidence_counts),
        "precision_counts": dict(precision_counts),
        "response_counts": dict(fetch_counts),
        "article_to_chunk": {"applicable": False, "reason": "current index is article-grain/full-article"},
        "unknown_publication_dates_are_not_errors": True,
        "rules": {
            "publication_sources": ["rss.pubDate", "rss.published", "jsonld.datePublished", "opengraph.article:published_time", "html_meta.datePublished"],
            "never_used_as_published_at": ["scraped_at", "updated_at", "ingested_at", "GDELT event/seen timestamps", "article body", "URL year"],
            "all_generated_timestamps": "IST (+05:30)",
        },
    }
    if output_dir:
        paths["report"].write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        manifest = {
            "manifest_version": "1.1",
            "generated_at": iso_ist(finished),
            "run_started_at": iso_ist(started),
            "run_finished_at": iso_ist(finished),
            "timezone": "Asia/Kolkata",
            "timestamp_offset": "+05:30",
            "status": status,
            "persistence": {
                "postgres_sidecar": args.persist_db,
                "opensearch_writes": False,
            },
            "source": {
                "postgres_host": args.host,
                "postgres_port": args.port,
                "postgres_database": args.dbname,
                "schema": DB_SCHEMA,
                "table": args.source_table,
                "start_id": args.start_id,
                "limit": args.limit,
                "recent_first": args.recent_first,
                "missing_only": args.missing_only,
                "retry_unknown": args.retry_unknown,
            },
            "repository": {
                "path": str(Path(__file__).resolve().parents[2]),
                "commit": repo_commit(),
                "script": str(Path(__file__).resolve()),
                "script_version": VERSION,
            },
            "parser": {
                "version": VERSION,
                "priority": ["rss.pubDate", "rss.published", "jsonld.datePublished", "opengraph.article:published_time", "html_meta.datePublished"],
                "assume_timezone": str(args.assume_timezone) if args.assume_timezone else None,
                "future_skew_minutes": args.future_skew_minutes,
                "min_year": args.min_year,
            },
            "artifacts": {},
            "checksums_exclude": ["run_manifest.json"],
        }
        for name, path in paths.items():
            if name == "manifest":
                continue
            manifest["artifacts"][path.name] = {
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        paths["manifest"].write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return output_dir


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    lock_handle = None
    if args.persist_db:
        args.lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock_handle = args.lock_file.open("w", encoding="utf-8")
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_handle.close()
            raise SystemExit(f"another persisted publication backfill already holds {args.lock_file}")
    try:
        output = None
        for attempt in range(1, PUB_DB_RETRY_ATTEMPTS + 1):
            try:
                output = run(args)
                break
            except psycopg.Error as exc:
                if not is_transient_db_error(exc) or attempt >= PUB_DB_RETRY_ATTEMPTS:
                    raise
                delay = wait_before_retry(
                    attempt, PUB_DB_RETRY_DELAY_SECONDS,
                    min(PUB_DB_RETRY_MAX_DELAY_SECONDS, 60),
                )
                print(
                    f"[{iso_ist()}] transient PostgreSQL failure in publication backfill "
                    f"(attempt {attempt}/{PUB_DB_RETRY_ATTEMPTS}): {type(exc).__name__}; "
                    f"reconnecting and resuming in {delay}s",
                    flush=True,
                )
    finally:
        if lock_handle is not None:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            lock_handle.close()
    if output is not None:
        print(f"Backfill artifact written: {output}")
    if args.persist_db:
        print("Publication metadata was persisted to raw.article_publication_metadata; no OpenSearch writes were performed.")
    else:
        print("No PostgreSQL or OpenSearch writes were performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
