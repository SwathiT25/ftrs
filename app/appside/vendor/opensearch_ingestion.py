#!/usr/bin/env python3
"""Whole-article OpenSearch ingester for the full-article index (10.10.180.241:9200).

Reads raw.scraped_articles (or raw.china_myanmar_scraped_articles) from
shaktidb_news (10.10.180.241:13355, schema `raw`), enriches each article
with GDELT GKG (entities/themes/tone), GDELT events (actors/event codes),
and a mentions summary (count/confidence/tone), embeds the FULL article
(title + content, no paragraph chunking -- one embedding vector per
article), and bulk-indexes into the article-grain `full-articles-v1` index.

This is a sibling to opensearch_chunk_ingest.py, not a replacement: that
script builds the chunk-grain gdelt-chunks index on the local (10.10.180.48)
OpenSearch cluster; this one builds the article-grain full-articles index on
the remote (10.10.180.241) cluster. Do not point either script at the
other's target.

Long articles: BGE-M3's max input is 8192 tokens. ~1% of articles exceed
that (up to ~38k tokens at the observed max). The EMBEDDING VECTOR is based
on a token-truncated view of title+content; the indexed `content` field
always stores the full, untruncated article text. Truncation is recorded
per-document via `embedding_truncated`. Token counting uses tiktoken's
cl100k_base encoding as a conservative proxy for BGE-M3's own tokenizer
(a different BPE vocabulary) -- the truncation target is deliberately set
below the real 8192 limit to leave margin for that mismatch.

Author and language remain unavailable from the source tables. Publication
fields are emitted as null until the deterministic publication-time backfill
provides verified values; this ingester never infers published_at from
scraped_at or GDELT event/seen timestamps. The GKG v2_1date is collection
time, not publication time. All generated/indexed timestamps are rendered in
IST with an explicit +05:30 offset.

Secrets (PostgreSQL/embedding/OpenSearch passwords or API keys) are only
ever read from environment variables or an interactive hidden prompt --
never accepted as CLI argument values.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterator, Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

# The remote OpenSearch cluster serves a self-signed demo TLS cert (its own
# README documents this is expected for this deployment); --no-verify-tls is
# the deliberate, already-approved posture, not an oversight. At full-corpus
# scale this issues on the order of 10^5-10^6 HTTPS requests, and urllib3's
# per-request InsecureRequestWarning would otherwise flood a multi-hour log
# with noise proportional to that -- suppress it here rather than per-call.
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

INGEST_VERSION = "1.2.0"
DB_SCHEMA = "raw"

OS_DB_RETRY_ATTEMPTS = int(os.environ.get("OS_DB_RETRY_ATTEMPTS", "120"))
OS_DB_RETRY_DELAY_SECONDS = int(os.environ.get("OS_DB_RETRY_DELAY_SECONDS", "30"))
OS_DB_RETRY_MAX_DELAY_SECONDS = int(os.environ.get("OS_DB_RETRY_MAX_DELAY_SECONDS", "300"))


def is_transient_db_error(exc: BaseException) -> bool:
    if not isinstance(exc, psycopg.Error):
        return False
    message = str(exc).lower()
    permanent = ("password authentication failed", "no pg_hba.conf entry", "role \"", "database \"")
    transient = (
        "server closed the connection", "consuming input failed", "connection refused",
        "connection reset", "connection timed out", "could not connect",
        "not yet accepting connections", "consistent recovery state",
        "terminating connection", "broken pipe", "network is unreachable",
        "ssl connection has been closed",
    )
    return not any(marker in message for marker in permanent) and any(marker in message for marker in transient)


def wait_before_db_retry(attempt: int) -> int:
    delay = min(OS_DB_RETRY_MAX_DELAY_SECONDS, OS_DB_RETRY_DELAY_SECONDS * (2 ** min(attempt - 1, 4)))
    time.sleep(delay)
    return delay
IST = ZoneInfo("Asia/Kolkata")
UTC = datetime.timezone.utc


def iso_ist(value: Optional[datetime.datetime] = None) -> str:
    """Format generated/indexed timestamps with an explicit IST offset."""

    if value is None:
        value = datetime.datetime.now(IST)
    elif value.tzinfo is None:
        value = value.replace(tzinfo=IST)
    return value.astimezone(IST).isoformat()

# Whitelist of source tables. Every table identifier is validated against
# this set before it is ever interpolated into SQL -- arbitrary identifiers
# are rejected outright.
SOURCE_TABLES = ("scraped_articles", "china_myanmar_scraped_articles", "scraped_articles_trusted")

# scraped_articles and china_myanmar_scraped_articles share the same schema
# (id, globaleventid, sourceurl, article_title, article_content, scraped_at).
# scraped_articles_trusted has no globaleventid column at all (it is
# populated from a curated/manual source, not the GDELT event pipeline), so
# the gdelt_events LATERAL join has no join key for it -- build_article_query
# substitutes NULL for globaleventid on these tables, which makes the events
# join match nothing (gdelt object stays absent) instead of erroring on a
# nonexistent column. GKG and mentions still join fine, both keyed on
# sourceurl rather than globaleventid.
TABLES_WITHOUT_GLOBALEVENTID = frozenset({"scraped_articles_trusted"})


def validate_table_identifier(name: str) -> str:
    if name not in SOURCE_TABLES:
        raise SystemExit(
            f"table {name!r} is not an allowed source table (allowed: {', '.join(SOURCE_TABLES)})"
        )
    return name


RETRYABLE_OPENSEARCH_ERROR_TYPES = {
    "es_rejected_execution_exception",
    "cluster_block_exception",
    "timeout_exception",
    "process_cluster_event_timeout_exception",
    "circuit_breaking_exception",
    "unavailable_shards_exception",
}

try:
    import tiktoken

    _ENCODING_CACHE: dict[str, Any] = {}

    def get_encoding(name: str):
        enc = _ENCODING_CACHE.get(name)
        if enc is None:
            enc = tiktoken.get_encoding(name)
            _ENCODING_CACHE[name] = enc
        return enc

    def count_tokens(text: str, encoding_name: str) -> int:
        if not text:
            return 0
        # disallowed_special=(): scraped article text is arbitrary web
        # content, not an LLM prompt -- treat any literal occurrence of a
        # string that happens to match a tiktoken special token (e.g. a
        # stray "<|endoftext|>" in scraped/corrupted HTML) as ordinary text
        # to encode, not as a request to inject a special token. Without
        # this, tiktoken raises ValueError and kills the whole batch.
        return len(get_encoding(encoding_name).encode(text, disallowed_special=()))

    def token_slice(text: str, encoding_name: str, start: int, end: int) -> str:
        enc = get_encoding(encoding_name)
        ids = enc.encode(text, disallowed_special=())
        return enc.decode(ids[start:end])

except ImportError:  # pragma: no cover - tiktoken is present in the target venv
    raise SystemExit("tiktoken is required; run inside the CAG_Lora venv")


# --------------------------------------------------------------------------
# GKG parsers (validated against raw.gdelt_gkg samples; see analysis notes)
# --------------------------------------------------------------------------


def _to_float(s: Optional[str]) -> Optional[float]:
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _to_int(s: Optional[str]) -> Optional[int]:
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def _parse_name_offset_list(raw: Optional[str]) -> list[str]:
    """Shared parser for GKG themes/persons/organizations/allnames.

    Format: 'Name,CharOffset;Name,CharOffset;...'. Records split on ';';
    the name is everything before the first ','. '' is a normal empty value
    (not NULL) -> []. Order-preserving de-dup.
    """
    if not raw:
        return []
    names: list[str] = []
    seen: set[str] = set()
    for rec in raw.split(";"):
        rec = rec.strip()
        if not rec:
            continue
        name = rec.split(",", 1)[0].strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def parse_gkg_locations(raw: Optional[str]) -> list[dict]:
    """v2enhancedlocations: ';'-separated records, each up to 9 '#'-separated
    fields: Type#FullName#CC#ADM1#ADM2#Lat#Long#FeatureID#CharOffset.

    Defensive: fields read positionally with an out-of-range guard; a record
    with no FullName is dropped; lat/lon omitted (not defaulted to 0,0) when
    blank, non-numeric, or out of range.
    """
    if not raw:
        return []
    locations: list[dict] = []
    for rec in raw.split(";"):
        rec = rec.strip()
        if not rec:
            continue
        fields = rec.split("#")

        def field(i: int) -> str:
            return fields[i].strip() if i < len(fields) else ""

        full_name = field(1)
        if not full_name:
            continue

        lat = _to_float(field(5))
        lon = _to_float(field(6))
        geo = None
        if lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            geo = {"lat": lat, "lon": lon}

        locations.append(
            {
                "name": full_name,
                "country_code": field(2) or None,
                "adm1": field(3) or None,
                "geo": geo,
            }
        )
    return locations


def parse_gkg_tone(raw: Optional[str]) -> Optional[dict]:
    """v1_5tone: single 7-tuple comma-separated record:
    tone,positive,negative,polarity,activity_ref_density,
    self_group_ref_density,word_count.
    '' or a malformed/short tuple -> None (not zeros): unmeasured and
    neutral must stay distinguishable.
    """
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) < 7:
        return None
    tone = _to_float(parts[0])
    if tone is None:
        return None
    return {
        "tone": tone,
        "positive_score": _to_float(parts[1]),
        "negative_score": _to_float(parts[2]),
        "polarity": _to_float(parts[3]),
        "activity_reference_density": _to_float(parts[4]),
        "self_group_reference_density": _to_float(parts[5]),
        "word_count": _to_int(parts[6]),
    }


def build_gkg_object(row: dict) -> Optional[dict]:
    themes = _parse_name_offset_list(row.get("v2enhancedthemes"))
    persons = _parse_name_offset_list(row.get("v2enhancedpersons"))
    organizations = _parse_name_offset_list(row.get("v2enhancedorganizations"))
    all_names = _parse_name_offset_list(row.get("v2_1allnames"))
    tone = parse_gkg_tone(row.get("v1_5tone"))
    locations = parse_gkg_locations(row.get("v2enhancedlocations"))
    if not (themes or persons or organizations or all_names or tone or locations):
        return None
    return {
        "themes": themes,
        "persons": persons,
        "organizations": organizations,
        "all_names": all_names,
        "tone": tone,
        "locations_name": [l["name"] for l in locations] or None,
        "locations_country_code": [l["country_code"] for l in locations if l["country_code"]] or None,
        "locations_adm1": [l["adm1"] for l in locations if l["adm1"]] or None,
        "locations_geo": [l["geo"] for l in locations if l["geo"]] or None,
    }


def build_gdelt_object(row: dict) -> Optional[dict]:
    """raw.gdelt_events stores every column as TEXT (matches globaleventid's
    own type, GDELT's usual CSV-ETL convention) -- actiongeo_lat/long and
    quadclass are text here even though they are numeric semantically.
    Cast explicitly rather than pass raw strings into an integer/geo_point
    field: OpenSearch's leniency for numeric-string coercion is not a
    documented contract, and geo_point specifically expects real numbers
    for its object form. Out-of-range or non-numeric values are omitted
    (not defaulted to 0), matching the GKG location parser's discipline.
    """
    if not row.get("ge_globaleventid"):
        return None
    lat = _to_float(row.get("actiongeo_lat"))
    lon = _to_float(row.get("actiongeo_long"))
    action_geo = None
    if lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        action_geo = {"lat": lat, "lon": lon}
    return {
        "globaleventid": row.get("ge_globaleventid"),
        "actor1_name": row.get("actor1name"),
        "actor2_name": row.get("actor2name"),
        "actor1_country": row.get("actor1countrycode"),
        "actor2_country": row.get("actor2countrycode"),
        "event_code": row.get("eventcode"),
        "event_base_code": row.get("eventbasecode"),
        "event_root_code": row.get("eventrootcode"),
        "quad_class": _to_int(row.get("quadclass")),
        "action_country": row.get("actiongeo_countrycode"),
        "action_location": row.get("actiongeo_fullname"),
        "action_geo": action_geo,
    }


def build_mentions_object(row: dict) -> Optional[dict]:
    count = row.get("mention_count")
    if not count:
        return None
    return {
        "count": count,
        "avg_confidence": float(row["avg_confidence"]) if row.get("avg_confidence") is not None else None,
        "avg_tone": float(row["avg_tone"]) if row.get("avg_tone") is not None else None,
    }


# --------------------------------------------------------------------------
# Deterministic IDs and metadata
# --------------------------------------------------------------------------


def article_doc_id(article_id: int, source_table: str) -> str:
    """Source-qualified, collision-free document id. One document per
    article -- no chunk suffix, this ingester does not chunk."""
    return f"{source_table}-{article_id}"


def normalize_article_content(content: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (content or "")).strip()


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def url_domain(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    netloc = urlsplit(url).netloc
    return netloc or None


def config_hash(args: argparse.Namespace) -> str:
    """Guard resumability: any change here forces a fresh checkpoint.

    Deliberately scoped to settings that change WHAT gets produced (data
    identity, sample window, embedding/target identity, truncation
    behavior) -- NOT settings that only change HOW FAST or HOW RESILIENTLY
    the same output is produced (batch sizes, timeouts, retry counts,
    worker/concurrency counts, TLS verification, which OpenSearch user
    authenticates the write). Those are free to retune across a resumed
    run without invalidating progress -- doc ids are article-id-based, not
    batch-position-based, so batch/concurrency changes can never skip or
    duplicate an article.

    --start-id is deliberately EXCLUDED too: run() only consults args.start_id
    to seed a FRESH run (`start_id = checkpoint["last_completed_id"] + 1 if
    checkpoint else args.start_id`); once a checkpoint exists, --resume
    ignores whatever --start-id was passed. Hashing it would force whoever
    resumes a run to remember and re-type the ORIGINAL --start-id verbatim
    for no correctness benefit -- exactly the friction this function exists
    to avoid.
    """
    payload = {
        "ingest_version": INGEST_VERSION,
        "embedding_max_tokens": args.embedding_max_tokens,
        "encoding_name": args.encoding_name,
        "db_host": args.host,
        "db_port": args.port,
        "db_name": args.dbname,
        "db_schema": DB_SCHEMA,
        "source_table": args.source_table,
        "gdelt_date": args.gdelt_date,
        "gdelt_end_date": args.gdelt_end_date,
        "gdelt_start_time": args.gdelt_start_time,
        "gdelt_end_time": args.gdelt_end_time,
        "limit": args.limit,
        "embedding_url": args.embedding_url,
        "embedding_model": args.embedding_model,
        "opensearch_url": args.opensearch_url,
        "opensearch_index": args.opensearch_index,
        "vector_dim": args.vector_dim,
    }
    blob = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


MAX_DOC_CONTENT_CHARS = int(os.environ.get("OS_MAX_DOC_CONTENT_CHARS", str(10 * 1024 * 1024)))


def build_document(row: dict, args: argparse.Namespace) -> dict:
    content = row.get("article_content") or ""
    doc = {
        "article_id": row["id"],
        "source_table": args.source_table,
        "title": row.get("article_title") or "",
        "content": content,
        "summary": None,
        "url": row["sourceurl"],
        "source": None,
        "source_domain": url_domain(row["sourceurl"]),
        "author": None,
        "language": None,
        "country": None,
        "category": None,
        "tags": None,
        "published_at": iso_ist(row["published_at"]) if row.get("published_at") else None,
        "published_at_raw": row.get("published_at_raw"),
        "published_at_source": row.get("published_at_source") or "unknown",
        "published_at_confidence": row.get("published_at_confidence") or "unknown",
        "published_at_precision": row.get("published_at_precision"),
        "published_at_timezone": row.get("published_at_timezone"),
        "published_at_conflict": bool(row.get("published_at_conflict")),
        "event_start_at": None,
        "event_end_at": None,
        # scraped_at is retained as the legacy updated-at source, but is
        # always rendered in IST and is never used as published_at.
        "updated_at": iso_ist(row["scraped_at"]) if row.get("scraped_at") else None,
        "ingested_at": iso_ist(),
        "content_hash": content_hash(normalize_article_content(content)),
        "schema_version": "full-article-v1",
        "ingest_version": INGEST_VERSION,
        "embedding_model": args.embedding_model,
    }
    gkg = build_gkg_object(row)
    if gkg is not None:
        doc["gkg"] = gkg
    gdelt = build_gdelt_object(row)
    if gdelt is not None:
        doc["gdelt"] = gdelt
    mentions = build_mentions_object(row)
    if mentions is not None:
        doc["mentions"] = mentions
    return doc


def embedding_input_text(row: dict) -> str:
    title = (row.get("article_title") or "").strip()
    content = row.get("article_content") or ""
    return f"{title}\n\n{content}" if title else content


def truncate_for_embedding(text: str, encoding_name: str, max_tokens: int) -> tuple[str, bool]:
    """Return (possibly-truncated text, was_truncated). Truncation is on the
    EMBEDDING INPUT only -- build_document() always uses the untruncated
    article_content for the indexed `content` field."""
    n = count_tokens(text, encoding_name)
    if n <= max_tokens:
        return text, False
    return token_slice(text, encoding_name, 0, max_tokens), True


# --------------------------------------------------------------------------
# Database access (read-only)
# --------------------------------------------------------------------------


def build_article_query(
    source_table: str,
    gdelt_start_utc: Optional[str] = None,
    gdelt_end_utc: Optional[str] = None,
    article_ids: Optional[list[int]] = None,
) -> str:
    src = validate_table_identifier(source_table)
    globaleventid_expr = (
        "NULL::bigint" if source_table in TABLES_WITHOUT_GLOBALEVENTID else "sa.globaleventid"
    )
    gdelt_filter = ""
    if gdelt_start_utc and gdelt_end_utc:
        gdelt_filter = """
    AND (
        EXISTS (
            SELECT 1 FROM raw.gdelt_events ge_filter
            WHERE ge_filter.sourceurl = sa.sourceurl
              AND ge_filter.dateadded >= %(gdelt_start_utc)s
              AND ge_filter.dateadded < %(gdelt_end_utc)s
        )
        OR EXISTS (
            SELECT 1 FROM raw.gdelt_mentions gm_filter
            WHERE gm_filter.mentionidentifier = sa.sourceurl
              AND gm_filter.mentiontimedate >= %(gdelt_start_utc)s
              AND gm_filter.mentiontimedate < %(gdelt_end_utc)s
        )
        OR EXISTS (
            SELECT 1 FROM raw.gdelt_gkg gg_filter
            WHERE gg_filter.v2documentidentifier = sa.sourceurl
              AND gg_filter.v2_1date >= %(gdelt_start_utc)s
              AND gg_filter.v2_1date < %(gdelt_end_utc)s
        )
    )
"""

    return f"""
SELECT
    sa.id, {globaleventid_expr} AS globaleventid, sa.sourceurl, sa.article_title, sa.article_content, sa.scraped_at,
    pub.published_at, pub.published_at_raw, pub.published_at_source,
    pub.published_at_confidence, pub.published_at_precision,
    pub.published_at_timezone, pub.published_at_conflict,
    gkg.v2enhancedthemes, gkg.v2enhancedlocations, gkg.v2enhancedpersons,
    gkg.v2enhancedorganizations, gkg.v2_1allnames, gkg.v1_5tone,
    ge.globaleventid AS ge_globaleventid,
    ge.actor1name, ge.actor2name, ge.actor1countrycode, ge.actor2countrycode,
    ge.eventcode, ge.eventbasecode, ge.eventrootcode, ge.quadclass,
    ge.actiongeo_fullname, ge.actiongeo_countrycode,
    ge.actiongeo_lat, ge.actiongeo_long,
    m.mention_count, m.avg_confidence, m.avg_tone
FROM {DB_SCHEMA}.{src} sa
LEFT JOIN {DB_SCHEMA}.article_publication_metadata pub
  ON pub.source_table = %(source_table)s AND pub.article_id = sa.id
LEFT JOIN LATERAL (
    SELECT v2enhancedthemes, v2enhancedlocations, v2enhancedpersons,
           v2enhancedorganizations, v2_1allnames, v1_5tone
    FROM {DB_SCHEMA}.gdelt_gkg gkg2
    WHERE gkg2.v2documentidentifier = sa.sourceurl
    ORDER BY gkg2.gkgrecordid ASC NULLS LAST
    LIMIT 1
) gkg ON true
LEFT JOIN LATERAL (
    SELECT *
    FROM {DB_SCHEMA}.gdelt_events ge2
    WHERE ge2.globaleventid = ({globaleventid_expr})::text
    ORDER BY ge2.dateadded ASC NULLS LAST,
             ge2.sourceurl ASC NULLS LAST,
             ge2.eventcode ASC NULLS LAST,
             ge2.actor1name ASC NULLS LAST,
             ge2.actor2name ASC NULLS LAST
    LIMIT 1
) ge ON true
LEFT JOIN LATERAL (
    SELECT
        count(*) AS mention_count,
        avg(CASE WHEN confidence ~ '^-?[0-9]+\\.?[0-9]*$' THEN confidence::numeric END) AS avg_confidence,
        avg(CASE WHEN mentiondoctone ~ '^-?[0-9]+\\.?[0-9]*$' THEN mentiondoctone::numeric END) AS avg_tone
    FROM {DB_SCHEMA}.gdelt_mentions m2
    WHERE m2.mentionidentifier = sa.sourceurl
) m ON true
WHERE {"sa.id = ANY(%(article_ids)s)" if article_ids is not None else "sa.id >= %(start_id)s"}
{gdelt_filter}
ORDER BY sa.id
LIMIT %(limit)s
"""


def _pgpassfile_available() -> bool:
    path = os.environ.get("PGPASSFILE")
    if not path:
        path = os.path.join(os.path.expanduser("~"), ".pgpass")
    return os.path.isfile(path) and os.access(path, os.R_OK)


def connect(args: argparse.Namespace) -> psycopg.Connection:
    password = os.environ.get("PGPASSWORD")
    if password is None and not _pgpassfile_available():
        if sys.stdin.isatty():
            import getpass

            password = getpass.getpass("PostgreSQL password: ")
        else:
            raise SystemExit(
                "no PostgreSQL password available: set PGPASSWORD, provide a readable "
                "PGPASSFILE/~/.pgpass, or run interactively for a prompt"
            )

    kwargs = dict(
        host=args.host,
        port=args.port,
        dbname=args.dbname,
        user=args.user,
        connect_timeout=args.connect_timeout,
        row_factory=dict_row,
    )
    if password is not None:
        kwargs["password"] = password
    conn = psycopg.connect(**kwargs)
    conn.read_only = True
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'Asia/Kolkata'")
    conn.commit()
    return conn


def iter_articles(conn: psycopg.Connection, args: argparse.Namespace, limit: int) -> Iterator[dict]:
    query = build_article_query(args.source_table, args.gdelt_start_utc, args.gdelt_end_utc)
    params = {
        "start_id": args.start_id,
        "limit": limit,
        "source_table": args.source_table,
        "gdelt_start_utc": args.gdelt_start_utc,
        "gdelt_end_utc": args.gdelt_end_utc,
    }
    with conn.cursor(name="article_ingest_cursor") as cur:
        cur.itersize = args.fetch_size
        cur.execute(query, params)
        for row in cur:
            yield row


def iter_source_ids(conn: psycopg.Connection, args: argparse.Namespace, limit: int) -> Iterator[int]:
    """Stream only primary keys for reconciliation without lateral joins."""
    src = validate_table_identifier(args.source_table)
    query = f"""
        SELECT id
        FROM {DB_SCHEMA}.{src}
        WHERE id >= %(start_id)s
        ORDER BY id
        LIMIT %(limit)s
    """
    params = {"start_id": args.start_id, "limit": limit}
    with conn.cursor(name="article_id_scan_cursor") as cur:
        cur.itersize = args.reconcile_check_batch_size
        cur.execute(query, params)
        for row in cur:
            yield int(row["id"])


def iter_articles_by_ids(
    conn: psycopg.Connection, args: argparse.Namespace, article_ids: list[int]
) -> Iterator[dict]:
    """Fetch full/enriched rows only after reconciliation identifies missing IDs."""
    if not article_ids:
        return
    query = build_article_query(
        args.source_table, args.gdelt_start_utc, args.gdelt_end_utc, article_ids=article_ids
    )
    params = {
        "article_ids": article_ids,
        "limit": len(article_ids),
        "source_table": args.source_table,
        "gdelt_start_utc": args.gdelt_start_utc,
        "gdelt_end_utc": args.gdelt_end_utc,
    }
    with conn.cursor() as cur:
        cur.execute(query, params)
        for row in cur:
            yield row


# --------------------------------------------------------------------------
# Embedding adapter
# --------------------------------------------------------------------------


class EmbeddingError(RuntimeError):
    pass


class OpenAICompatibleEmbeddingClient:
    def __init__(
        self,
        url: str,
        model: str,
        api_key: Optional[str] = None,
        timeout: float = 60.0,
        max_retries: int = 3,
        verify_tls: bool = True,
    ):
        self.url = url
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.verify_tls = verify_tls
        self._local = threading.local()

    def _session(self):
        import requests
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            adapter = requests.adapters.HTTPAdapter(
                pool_connections=2, pool_maxsize=2, max_retries=0,
            )
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            self._local.session = session
        return session

    def embed(self, texts: list[str]) -> list[list[float]]:
        import requests

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {"model": self.model, "input": texts}

        last_exc: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self._session().post(
                    self.url, json=payload, headers=headers, timeout=self.timeout, verify=self.verify_tls,
                )
                resp.raise_for_status()
                body = resp.json()
                data = body.get("data")
                if not isinstance(data, list) or len(data) != len(texts):
                    raise EmbeddingError(
                        f"embedding response length {len(data) if isinstance(data, list) else 'n/a'} "
                        f"!= input length {len(texts)}"
                    )
                ordered = [None] * len(texts)
                for item in data:
                    idx = item.get("index")
                    if idx is None or not (0 <= idx < len(texts)):
                        raise EmbeddingError(f"embedding response has invalid index: {idx!r}")
                    ordered[idx] = item.get("embedding")
                if any(v is None for v in ordered):
                    raise EmbeddingError("embedding response missing entries for some indices")
                return ordered
            except Exception as exc:  # noqa: BLE001 - retry on any transient failure
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 10))
                    continue
        raise EmbeddingError(f"embedding request failed after {self.max_retries} attempts: {last_exc}")


def embed_in_batches(client: OpenAICompatibleEmbeddingClient, texts: list[str], batch_size: int) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        vectors.extend(client.embed(batch))
    return vectors


# --------------------------------------------------------------------------
# OpenSearch adapter
# --------------------------------------------------------------------------


class OpenSearchError(RuntimeError):
    pass


class OpenSearchClient:
    def __init__(
        self,
        url: str,
        index: str,
        user: Optional[str] = None,
        password: Optional[str] = None,
        timeout: float = 60.0,
        max_retries: int = 3,
        verify_tls: bool = True,
    ):
        self.url = url.rstrip("/")
        self.index = index
        self.auth = (user, password) if user else None
        self.timeout = timeout
        self.max_retries = max_retries
        self.verify_tls = verify_tls
        self._local = threading.local()
        self._read_indices: Optional[tuple[str, ...]] = None

    def _session(self):
        import requests
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            adapter = requests.adapters.HTTPAdapter(
                pool_connections=2, pool_maxsize=2, max_retries=0,
            )
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            self._local.session = session
        return session

    def verify_index(self, vector_dim: int) -> None:
        import requests

        resp = self._session().get(
            f"{self.url}/{self.index}/_mapping", auth=self.auth, timeout=self.timeout, verify=self.verify_tls,
        )
        if resp.status_code != 200:
            raise OpenSearchError(f"mapping fetch failed: HTTP {resp.status_code} {resp.text[:300]}")
        body = resp.json()
        if self.index in body:
            targets = {self.index: body[self.index]}
        else:
            # OpenSearch returns mappings keyed by concrete index names when
            # ``self.index`` is an alias. Validate every alias target so both
            # reads and writes are safe after a rollover.
            targets = body
        if not targets:
            raise OpenSearchError(f"index or alias {self.index!r} returned no mappings")
        for target_name, target_body in targets.items():
            properties = target_body.get("mappings", {}).get("properties", {})
            embedding_field = properties.get("embedding")
            if not embedding_field:
                raise OpenSearchError(f"target index {target_name!r} has no 'embedding' field mapping")
            actual_dim = embedding_field.get("dimension")
            if actual_dim != vector_dim:
                raise OpenSearchError(
                    f"target index {target_name!r} embedding dimension {actual_dim} != "
                    f"configured --vector-dim {vector_dim}"
                )
        self._read_indices = tuple(sorted(targets))

    def existing_doc_ids(self, doc_ids: list[str]) -> set[str]:
        """Return the IDs already present in OpenSearch.

        This is used by reconciliation runs. A monotonic PostgreSQL
        checkpoint is insufficient when rows are backfilled below that
        checkpoint, or when a previously skipped article needs another
        attempt. `_mget` keeps reconciliation cheap: existing rows are
        checked but never re-embedded or re-indexed.
        """
        if not doc_ids:
            return set()
        # _mget cannot address an alias spanning multiple indices, even when
        # that alias has a write index. Resolve concrete targets and union
        # existence across them. Cache only after a complete successful lookup.
        if self._read_indices is None:
            resp = self._session().get(
                f"{self.url}/{self.index}/_mapping", auth=self.auth,
                timeout=self.timeout, verify=self.verify_tls,
            )
            resp.raise_for_status()
            targets = resp.json()
            if not isinstance(targets, dict) or not targets or "error" in targets:
                raise OpenSearchError("cannot resolve reconciliation target indices")
            self._read_indices = tuple(sorted(targets))

        existing: set[str] = set()
        for target in self._read_indices:
            resp = self._session().post(
                f"{self.url}/{target}/_mget?_source=false",
                json={"ids": doc_ids},
                headers={"Content-Type": "application/json"},
                auth=self.auth, timeout=self.timeout, verify=self.verify_tls,
            )
            resp.raise_for_status()
            docs = resp.json().get("docs")
            if not isinstance(docs, list) or len(docs) != len(doc_ids):
                raise OpenSearchError(
                    f"_mget for {target!r} returned an invalid document count"
                )
            for expected_id, doc in zip(doc_ids, docs):
                if (
                    not isinstance(doc, dict)
                    or "error" in doc
                    or doc.get("_id") != expected_id
                    or type(doc.get("found")) is not bool
                ):
                    raise OpenSearchError(
                        f"_mget lookup failed for {target!r}, id {expected_id!r}: {doc!r}"
                    )
                if doc["found"]:
                    existing.add(expected_id)
        return existing

    @staticmethod
    def _is_retryable(error: dict) -> bool:
        return error.get("type") in RETRYABLE_OPENSEARCH_ERROR_TYPES

    @staticmethod
    def _validate_bulk_items(pending_docs: list[dict], items: list[dict]) -> None:
        if len(items) != len(pending_docs):
            raise OpenSearchError(
                f"bulk response item count {len(items)} != pending document count {len(pending_docs)}"
            )
        for doc, item in zip(pending_docs, items):
            if not isinstance(item, dict) or "index" not in item:
                raise OpenSearchError(f"bulk response item missing 'index' action for _id {doc['_doc_id']!r}")
            action_result = item["index"]
            if action_result.get("_id") != doc["_doc_id"]:
                raise OpenSearchError(
                    f"bulk response item _id {action_result.get('_id')!r} != expected {doc['_doc_id']!r}"
                )
            if "status" not in action_result:
                raise OpenSearchError(f"bulk response item for _id {doc['_doc_id']!r} has no 'status' field")

    def _bulk_request(self, docs: list[dict]) -> dict:
        import requests

        lines = []
        for doc in docs:
            action = {"index": {"_index": self.index, "_id": doc["_doc_id"]}}
            body = {k: v for k, v in doc.items() if k != "_doc_id"}
            lines.append(json.dumps(action))
            lines.append(json.dumps(body))
        payload = "\n".join(lines) + "\n"

        resp = self._session().post(
            f"{self.url}/_bulk", data=payload.encode("utf-8"),
            headers={"Content-Type": "application/x-ndjson"},
            auth=self.auth, timeout=self.timeout, verify=self.verify_tls,
        )
        if resp.status_code == 413:
            print(
                f"[bulk] 413 for payload {len(payload):,} bytes, {len(docs)} docs, "
                f"ids={[d['_doc_id'] for d in docs][:3]}; max single doc "
                f"{max(len(json.dumps(d)) for d in docs):,} bytes",
                file=sys.stderr, flush=True,
            )
        resp.raise_for_status()
        return resp.json()

    BULK_MAX_BYTES = int(os.environ.get("OS_BULK_MAX_BYTES", str(5 * 1024 * 1024)))

    @staticmethod
    def _is_413(exc: Exception) -> bool:
        resp = getattr(exc, "response", None)
        return getattr(resp, "status_code", None) == 413

    def bulk_index(self, docs: list[dict]) -> dict:
        """Index docs in byte-bounded chunks; on HTTP 413 split the chunk in half and retry."""
        if not docs:
            return {"indexed": 0, "errors": []}
        chunks: list[list[dict]] = []
        cur: list[dict] = []
        cur_bytes = 0
        for doc in docs:
            size = len(json.dumps(doc))
            if cur and cur_bytes + size > self.BULK_MAX_BYTES:
                chunks.append(cur)
                cur, cur_bytes = [], 0
            cur.append(doc)
            cur_bytes += size
        if cur:
            chunks.append(cur)
        indexed = 0
        for chunk in chunks:
            indexed += self._bulk_index_splitting(chunk)
        return {"indexed": indexed, "errors": []}

    def _bulk_index_splitting(self, docs: list[dict]) -> int:
        try:
            return self._bulk_index_batch(docs)["indexed"]
        except OpenSearchError as exc:
            if self._is_413(exc.__cause__) and len(docs) > 1:
                mid = len(docs) // 2
                return self._bulk_index_splitting(docs[:mid]) + self._bulk_index_splitting(docs[mid:])
            raise

    def _bulk_index_batch(self, docs: list[dict]) -> dict:
        if not docs:
            return {"indexed": 0, "errors": []}
        pending_docs = list(docs)
        indexed = 0
        last_exc: Optional[Exception] = None

        for attempt in range(1, self.max_retries + 1):
            try:
                result = self._bulk_request(pending_docs)
            except Exception as exc:  # noqa: BLE001 - network/HTTP failure, retry whole batch
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 10))
                    continue
                raise OpenSearchError(f"bulk index failed after {self.max_retries} attempts: {last_exc}") from exc

            items = result.get("items", [])
            self._validate_bulk_items(pending_docs, items)

            if not result.get("errors"):
                return {"indexed": indexed + len(pending_docs), "errors": []}

            failed_ids = {}
            for item in items:
                error = item["index"].get("error")
                if error:
                    failed_ids[item["index"].get("_id")] = error

            succeeded_count = len(pending_docs) - len(failed_ids)
            indexed += succeeded_count

            non_retryable = {doc_id: err for doc_id, err in failed_ids.items() if not self._is_retryable(err)}
            if non_retryable:
                raise OpenSearchError(
                    f"bulk index had {len(non_retryable)} non-retryable failures: "
                    f"{list(non_retryable.items())[:5]}"
                )
            if attempt >= self.max_retries:
                raise OpenSearchError(
                    f"bulk index still had {len(failed_ids)} retryable failures after {self.max_retries} attempts"
                )

            pending_docs = [d for d in pending_docs if d["_doc_id"] in failed_ids]
            time.sleep(min(2 ** attempt, 10))

        raise OpenSearchError(f"bulk index failed after {self.max_retries} attempts: {last_exc}")


# --------------------------------------------------------------------------
# Checkpoint
# --------------------------------------------------------------------------


def load_checkpoint(path: str, expected_hash: str) -> Optional[dict]:
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        data = json.load(fh)
    if data.get("config_hash") != expected_hash:
        raise SystemExit(
            f"checkpoint config_hash mismatch ({data.get('config_hash')} != {expected_hash}); "
            "refusing to resume with a different configuration, sample window, or endpoint target"
        )
    return data


def write_checkpoint(
    path: str,
    last_completed_id: int,
    processed_articles: int,
    indexed_articles: int,
    expected_hash: str,
    skipped_articles: Optional[list[dict]] = None,
) -> None:
    """`skipped_articles` (each {"id": ..., "error": <exception type name>})
    is durable, cumulative record of every article a batch skipped rather
    than let crash the run. Since a skipped article's id is still <=
    last_completed_id once its batch completes, it will never be re-attempted
    on resume -- this list is the ONLY record that it was ever dropped, so it
    must persist across restarts, not just live in an in-memory counter that
    a crash (or the next crash) would silently lose.
    """
    tmp_path = f"{path}.tmp"
    payload = {
        "config_hash": expected_hash,
        "ingest_version": INGEST_VERSION,
        "last_completed_id": last_completed_id,
        "processed_articles": processed_articles,
        "indexed_articles": indexed_articles,
        "skipped_articles": skipped_articles or [],
        "updated_at": iso_ist(),
    }
    with open(tmp_path, "w") as fh:
        json.dump(payload, fh, indent=2)
    os.replace(tmp_path, path)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--host", default=os.environ.get("PGHOST", "10.10.180.241"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PGPORT", "13355")))
    parser.add_argument("--dbname", default=os.environ.get("PGDATABASE", "shaktidb_news"))
    parser.add_argument("--user", default=os.environ.get("PGUSER", "news-media"))
    parser.add_argument("--connect-timeout", type=int, default=15)
    parser.add_argument("--fetch-size", type=int, default=int(os.environ.get("OS_FETCH_SIZE", "500")))

    parser.add_argument("--start-id", type=int, default=1)
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--batch-size", type=int, default=int(os.environ.get("OS_BATCH_SIZE", "40")))

    parser.add_argument("--encoding-name", default="cl100k_base")
    parser.add_argument(
        "--embedding-max-tokens", type=int, default=7500,
        help="truncation target for the embedding INPUT only (indexed content is never truncated); "
             "kept below BGE-M3's real 8192 limit as a margin for cl100k_base being only a proxy for its tokenizer",
    )

    parser.add_argument(
        "--embedding-url",
        default=os.environ.get("EMBEDDING_URL", "http://192.168.200.22:11450/v1/embeddings"),
    )
    parser.add_argument("--embedding-model", default=os.environ.get("EMBEDDING_MODEL", "bge-m3"))
    parser.add_argument(
        "--embedding-batch-size", type=int,
        default=int(os.environ.get("OS_EMBEDDING_BATCH_SIZE", "32")),
    )
    parser.add_argument("--embedding-timeout", type=float, default=120.0)

    parser.add_argument(
        "--opensearch-url",
        default=os.environ.get("OPENSEARCH_URL", "https://10.10.180.241:9200"),
    )
    parser.add_argument(
        "--opensearch-index",
        default=os.environ.get("OPENSEARCH_INDEX", "full-articles-v1"),
    )
    parser.add_argument("--opensearch-user", default=os.environ.get("OPENSEARCH_USER", "admin"))
    parser.add_argument("--opensearch-timeout", type=float, default=120.0)
    parser.add_argument("--no-verify-tls", action="store_true", default=True)
    parser.add_argument(
        "--vector-dim", type=int, default=int(os.environ.get("VECTOR_DIMENSION", "1024"))
    )

    parser.add_argument("--checkpoint-file", default="article_ingest_checkpoint.json")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--reconcile-missing", action="store_true",
        help="scan the whole source table and index only documents absent from OpenSearch; "
             "safe for backfilled rows and previously skipped articles",
    )
    parser.add_argument(
        "--reconcile-check-batch-size", type=int,
        default=int(os.environ.get("OS_RECONCILE_CHECK_BATCH_SIZE", "2000")),
        help="number of source rows checked per OpenSearch _mget reconciliation request",
    )
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument(
        "--pipeline-workers", type=int,
        default=int(os.environ.get("OS_PIPELINE_WORKERS", "4")),
        help="max batches embedding+indexing concurrently (network I/O bound, "
             "so threads overlap wall-clock without local CPU cost; bounds "
             "concurrent load on the embedding host and the Postgres+OpenSearch "
             "host). Pure performance knob -- excluded from the checkpoint's "
             "config_hash, safe to change across resumed runs.",
    )

    parser.add_argument(
        "--source-table", default="scraped_articles", choices=SOURCE_TABLES,
        help="whitelisted source table to ingest (default: scraped_articles)",
    )
    parser.add_argument(
        "--gdelt-date",
        help="IST calendar date to ingest only articles linked to GDELT data for that day",
    )
    parser.add_argument(
        "--gdelt-end-date",
        help="inclusive IST end date for a GDELT date range (requires --gdelt-date)",
    )
    parser.add_argument(
        "--gdelt-start-time",
        help="optional IST window start HH:MM on --gdelt-date (requires --gdelt-end-time)",
    )
    parser.add_argument(
        "--gdelt-end-time",
        help="optional exclusive IST window end HH:MM on --gdelt-date",
    )

    args = parser.parse_args(argv)

    args.embedding_api_key = os.environ.get("EMBEDDING_API_KEY")
    args.opensearch_password = os.environ.get("OPENSEARCH_PASSWORD")
    if args.opensearch_user and not args.opensearch_password:
        import getpass

        args.opensearch_password = getpass.getpass("OpenSearch password: ")

    validate_args(args)
    return args


def validate_args(args: argparse.Namespace) -> None:
    if not args.user:
        raise SystemExit("--user (or PGUSER) is required")
    if args.limit <= 0:
        raise SystemExit("--limit must be positive")
    if args.embedding_max_tokens <= 0:
        raise SystemExit("--embedding-max-tokens must be positive")
    if args.reconcile_check_batch_size <= 0:
        raise SystemExit("--reconcile-check-batch-size must be positive")
    if args.gdelt_end_date and not args.gdelt_date:
        raise SystemExit("--gdelt-end-date requires --gdelt-date")
    if (args.gdelt_start_time is None) != (args.gdelt_end_time is None):
        raise SystemExit("--gdelt-start-time and --gdelt-end-time must be supplied together")
    if args.gdelt_start_time and not args.gdelt_date:
        raise SystemExit("GDELT time windows require --gdelt-date")
    if args.gdelt_start_time and args.gdelt_end_date:
        raise SystemExit("GDELT time windows cannot be combined with --gdelt-end-date")
    if args.gdelt_date:
        try:
            start_date = datetime.datetime.strptime(args.gdelt_date, "%Y-%m-%d").date()
            end_date = datetime.datetime.strptime(
                args.gdelt_end_date or args.gdelt_date, "%Y-%m-%d"
            ).date()
        except ValueError as exc:
            raise SystemExit(f"GDELT dates must use YYYY-MM-DD: {exc}") from exc
        if end_date < start_date:
            raise SystemExit("--gdelt-end-date must be on or after --gdelt-date")
        if args.gdelt_start_time:
            try:
                start_time = datetime.datetime.strptime(args.gdelt_start_time, "%H:%M").time()
                end_time = datetime.datetime.strptime(args.gdelt_end_time, "%H:%M").time()
            except ValueError as exc:
                raise SystemExit(f"GDELT times must use HH:MM: {exc}") from exc
            if end_time == start_time:
                raise SystemExit("--gdelt-start-time and --gdelt-end-time must differ")
            if start_time.minute % 15 or end_time.minute % 15:
                raise SystemExit("GDELT times must align to 15-minute slots")
            start_ist = datetime.datetime.combine(start_date, start_time, tzinfo=IST)
            end_date = start_date + datetime.timedelta(days=1) if end_time < start_time else start_date
            end_ist = datetime.datetime.combine(end_date, end_time, tzinfo=IST)
        else:
            start_ist = datetime.datetime.combine(start_date, datetime.time.min, tzinfo=IST)
            end_ist = datetime.datetime.combine(
                end_date + datetime.timedelta(days=1), datetime.time.min, tzinfo=IST
            )
        args.gdelt_start_utc = start_ist.astimezone(UTC).strftime("%Y%m%d%H%M%S")
        args.gdelt_end_utc = end_ist.astimezone(UTC).strftime("%Y%m%d%H%M%S")
    else:
        args.gdelt_start_utc = None
        args.gdelt_end_utc = None
    validate_table_identifier(args.source_table)


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------


@dataclass
class Timings:
    read_s: float = 0.0
    embed_s: float = 0.0
    index_s: float = 0.0

    def report(self, article_count: int, embedded_count: int, indexed_count: int, truncated_count: int, total_s: float, skipped_count: int = 0) -> str:
        lines = [
            f"articles={article_count} embedded={embedded_count} indexed={indexed_count} "
            f"truncated={truncated_count} skipped={skipped_count}",
            f"read_s={self.read_s:.3f} embed_s={self.embed_s:.3f} index_s={self.index_s:.3f} total_s={total_s:.3f}",
        ]
        if total_s > 0:
            lines.append(f"throughput: {article_count / total_s:.2f} articles/s")
        return "\n".join(lines)


@dataclass
class _BatchResult:
    last_id: int
    article_count: int
    indexed_count: int
    truncated_count: int
    embed_s: float
    index_s: float
    skipped: tuple[tuple[int, str], ...] = ()


def _process_batch(
    current_batch: list[dict],
    run_args: argparse.Namespace,
    embedding_client: OpenAICompatibleEmbeddingClient,
    os_client: OpenSearchClient,
) -> _BatchResult:
    """Embed + index one batch. No shared mutable state -- safe to run
    concurrently across batches in a thread pool: both embedding_client and
    os_client make a fresh `requests` call per invocation (no session state),
    and every local (docs, embed_texts, truncated_count) is batch-local.

    A single article whose text trips something unanticipated in doc-building
    or tokenization (this run's actual incident: raw scraped text containing
    a literal tiktoken special-token string, e.g. '<|endoftext|>', which
    tiktoken refuses to encode without disallowed_special=()) must never take
    down the whole multi-hour run over one bad row. Per-article try/except:
    skip and record just that one, keep going. Only the exception TYPE name
    is recorded, not the message (same discipline as elsewhere in this
    script -- never assume an exception message is safe to persist/print).
    """
    truncated_count = 0
    skipped: list[tuple[int, str]] = []
    docs = []
    embed_texts = []
    for row in current_batch:
        content_len = len(row.get("article_content") or "")
        if content_len > MAX_DOC_CONTENT_CHARS:
            # Not a real article (scraped binary/runaway page). Indexing it
            # trips the HTTP body limit (413) and would wedge the whole
            # pipeline forever, so record it as skipped instead.
            print(f"[skip] article id={row['id']} content {content_len:,} chars > {MAX_DOC_CONTENT_CHARS:,}",
                  file=sys.stderr, flush=True)
            skipped.append((row["id"], "OversizedContent"))
            continue
        try:
            doc = build_document(row, run_args)
            raw_text = embedding_input_text(row)
            truncated_text, was_truncated = truncate_for_embedding(
                raw_text, run_args.encoding_name, run_args.embedding_max_tokens
            )
        except Exception as exc:  # noqa: BLE001 - one bad article must not sink the batch
            skipped.append((row["id"], type(exc).__name__))
            continue
        doc["embedding_truncated"] = was_truncated
        if was_truncated:
            truncated_count += 1
        doc["_doc_id"] = article_doc_id(row["id"], run_args.source_table)
        docs.append(doc)
        embed_texts.append(truncated_text)

    t0 = time.perf_counter()
    vectors = embed_in_batches(embedding_client, embed_texts, run_args.embedding_batch_size)
    embed_s = time.perf_counter() - t0
    for doc, vector in zip(docs, vectors):
        doc["embedding"] = vector

    t0 = time.perf_counter()
    result = os_client.bulk_index(docs)
    index_s = time.perf_counter() - t0

    return _BatchResult(
        last_id=current_batch[-1]["id"],
        article_count=len(current_batch),
        indexed_count=result["indexed"],
        truncated_count=truncated_count,
        embed_s=embed_s,
        index_s=index_s,
        skipped=tuple(skipped),
    )



def run_reconcile_missing(args: argparse.Namespace) -> Timings:
    """Reconcile every source row against OpenSearch document IDs.

    Reconciliation is deliberately two-phase: stream only PostgreSQL IDs and
    check them with `_mget` first, then fetch/enrich full rows only for IDs
    absent from OpenSearch. This keeps a multi-million-row GDELT table from
    triggering expensive GKG/events/mentions joins for already-indexed rows.
    Re-running after a disconnect is safe and idempotent.
    """
    from concurrent.futures import ThreadPoolExecutor

    timings = Timings()
    scanned_count = 0
    article_count = 0
    embedded_count = 0
    indexed_count = 0
    truncated_count = 0
    skipped_articles: list[dict] = []

    embedding_client = OpenAICompatibleEmbeddingClient(
        url=args.embedding_url, model=args.embedding_model, api_key=args.embedding_api_key,
        timeout=args.embedding_timeout, max_retries=args.max_retries, verify_tls=not args.no_verify_tls,
    )
    os_client = OpenSearchClient(
        url=args.opensearch_url, index=args.opensearch_index, user=args.opensearch_user,
        password=args.opensearch_password, timeout=args.opensearch_timeout,
        max_retries=args.max_retries, verify_tls=not args.no_verify_tls,
    )
    os_client.verify_index(args.vector_dim)

    run_args = argparse.Namespace(**{**vars(args), "start_id": args.start_id})
    in_flight: list = []
    pending_batch: list[dict] = []
    max_in_flight = max(args.pipeline_workers * 2, 2)
    t_start = time.perf_counter()

    with connect(run_args) as conn, ThreadPoolExecutor(max_workers=args.pipeline_workers) as pool:
        def drain_one() -> None:
            nonlocal embedded_count, indexed_count, truncated_count
            future = in_flight.pop(0)
            result = future.result()
            timings.embed_s += result.embed_s
            timings.index_s += result.index_s
            embedded_count += result.article_count - len(result.skipped)
            indexed_count += result.indexed_count
            truncated_count += result.truncated_count
            for article_id, error_type in result.skipped:
                skipped_articles.append({"id": article_id, "error": error_type})

        def queue_rows(rows: list[dict]) -> None:
            nonlocal article_count
            for row in rows:
                article_count += 1
                pending_batch.append(row)
                if len(pending_batch) >= args.batch_size:
                    in_flight.append(
                        pool.submit(_process_batch, list(pending_batch), run_args, embedding_client, os_client)
                    )
                    pending_batch.clear()
                    if len(in_flight) >= max_in_flight:
                        drain_one()

        t_read_start = time.perf_counter()
        missing_ids: list[int] = []
        check_ids: list[int] = []
        for article_id in iter_source_ids(conn, run_args, args.limit):
            scanned_count += 1
            check_ids.append(article_id)
            if len(check_ids) >= args.reconcile_check_batch_size:
                existing = os_client.existing_doc_ids(
                    [article_doc_id(row_id, args.source_table) for row_id in check_ids]
                )
                missing_ids.extend(
                    row_id for row_id in check_ids
                    if article_doc_id(row_id, args.source_table) not in existing
                )
                check_ids.clear()
                if scanned_count % 100000 == 0:
                    print(
                        f"reconciliation scan progress: scanned={scanned_count} missing={len(missing_ids)}",
                        flush=True,
                    )
        if check_ids:
            existing = os_client.existing_doc_ids(
                [article_doc_id(row_id, args.source_table) for row_id in check_ids]
            )
            missing_ids.extend(
                row_id for row_id in check_ids
                if article_doc_id(row_id, args.source_table) not in existing
            )

        for start in range(0, len(missing_ids), args.reconcile_check_batch_size):
            rows = list(iter_articles_by_ids(
                conn, run_args, missing_ids[start : start + args.reconcile_check_batch_size]
            ))
            queue_rows(rows)
        if pending_batch:
            in_flight.append(
                pool.submit(_process_batch, list(pending_batch), run_args, embedding_client, os_client)
            )
            pending_batch.clear()
        while in_flight:
            drain_one()
        timings.read_s = time.perf_counter() - t_read_start

    total_s = time.perf_counter() - t_start
    print(f"reconciliation scan: scanned={scanned_count} missing={article_count}")
    print(timings.report(article_count, embedded_count, indexed_count, truncated_count, total_s, len(skipped_articles)))
    return timings


def run(args: argparse.Namespace) -> Timings:
    from concurrent.futures import ThreadPoolExecutor

    if args.reconcile_missing:
        return run_reconcile_missing(args)

    expected_hash = config_hash(args)
    checkpoint = None
    if args.resume:
        checkpoint = load_checkpoint(args.checkpoint_file, expected_hash)

    processed_total = checkpoint["processed_articles"] if checkpoint else 0
    remaining = args.limit - processed_total
    if remaining <= 0:
        print(f"checkpoint already satisfied the requested sample of {args.limit} articles; nothing to do")
        return Timings()

    start_id = checkpoint["last_completed_id"] + 1 if checkpoint else args.start_id
    run_args = argparse.Namespace(**{**vars(args), "start_id": start_id})

    timings = Timings()
    article_count = 0
    embedded_count = 0
    indexed_count = 0
    truncated_count = 0
    skipped_articles: list[dict] = list(checkpoint.get("skipped_articles", [])) if checkpoint else []

    embedding_client = OpenAICompatibleEmbeddingClient(
        url=args.embedding_url, model=args.embedding_model, api_key=args.embedding_api_key,
        timeout=args.embedding_timeout, max_retries=args.max_retries, verify_tls=not args.no_verify_tls,
    )
    os_client = OpenSearchClient(
        url=args.opensearch_url, index=args.opensearch_index, user=args.opensearch_user,
        password=args.opensearch_password, timeout=args.opensearch_timeout,
        max_retries=args.max_retries, verify_tls=not args.no_verify_tls,
    )
    os_client.verify_index(args.vector_dim)

    t_start = time.perf_counter()
    with connect(run_args) as conn, ThreadPoolExecutor(max_workers=args.pipeline_workers) as pool:
        # Bounded pipeline: up to `pipeline_workers` batches embed+index
        # concurrently (both are network I/O, so threads genuinely overlap
        # wall-clock time -- while one batch waits on OpenSearch's bulk
        # response, another can be mid-embedding-request). Futures are
        # consumed in STRICT SUBMISSION ORDER (oldest first), never
        # completion order, so the checkpoint only ever advances past a
        # batch once every batch before it is also confirmed done --
        # resuming after a crash can never skip an article.
        in_flight: list = []
        max_in_flight = max(args.pipeline_workers * 2, 2)

        def drain_one() -> None:
            nonlocal embedded_count, indexed_count, truncated_count, processed_total
            future = in_flight.pop(0)
            result = future.result()
            timings.embed_s += result.embed_s
            timings.index_s += result.index_s
            embedded_count += result.article_count - len(result.skipped)
            indexed_count += result.indexed_count
            truncated_count += result.truncated_count
            processed_total += result.article_count
            for article_id, error_type in result.skipped:
                skipped_articles.append({"id": article_id, "error": error_type})
            write_checkpoint(
                run_args.checkpoint_file, result.last_id, processed_total, indexed_count, expected_hash,
                skipped_articles=skipped_articles,
            )

        batch: list[dict] = []
        t_read0 = time.perf_counter()
        for row in iter_articles(conn, run_args, remaining):
            timings.read_s += time.perf_counter() - t_read0
            article_count += 1
            batch.append(row)
            if len(batch) >= args.batch_size:
                in_flight.append(pool.submit(_process_batch, batch, run_args, embedding_client, os_client))
                batch = []
                if len(in_flight) >= max_in_flight:
                    drain_one()
            t_read0 = time.perf_counter()

        if batch:
            in_flight.append(pool.submit(_process_batch, batch, run_args, embedding_client, os_client))
        while in_flight:
            drain_one()

    total_s = time.perf_counter() - t_start
    print(timings.report(article_count, embedded_count, indexed_count, truncated_count, total_s, len(skipped_articles)))
    return timings


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    for attempt in range(1, OS_DB_RETRY_ATTEMPTS + 1):
        try:
            run(args)
            return 0
        except psycopg.Error as exc:
            if not is_transient_db_error(exc) or attempt >= OS_DB_RETRY_ATTEMPTS:
                raise
            delay = wait_before_db_retry(attempt)
            print(
                f"Transient PostgreSQL failure during OpenSearch ingestion (attempt "
                f"{attempt}/{OS_DB_RETRY_ATTEMPTS}): {type(exc).__name__}; "
                f"reopening the read cursor from the durable checkpoint in {delay}s",
                flush=True,
            )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
