#!/usr/bin/env python3
"""Sync the SATP tables in Postgres (``raw.satp_*``) into the OpenSearch index ``satp-v1``.

The unified chat's News branch searches this index (``unified_chat/adapters/satp.py``). The scrapers keep
``raw.satp_*`` current, but nothing re-indexed it after 12/08/2026; run this after each scrape (e.g. hourly
from cron) to keep the index in step. It is idempotent: a row whose document is already indexed with the
same ``content_hash`` is skipped without calling the embedder, so re-running it, or running ``--full``,
only costs reads.

Document shape matches what is already in ``satp-v1`` (schema ``satp-v1``, ingest 1.0.0; verified against
existing documents on 27/10/2026):
  _id           "<doc_type>-<source id>", e.g. "incident-321"
  content_hash  sha256(collapse_whitespace(title + "\\n" + content).strip())
  embedding     bge-m3 (1024-d) of that same collapsed text, cut at EMBED_MAX_CHARS (then embedding_truncated)

Modes:
  (default)   incremental: rows whose scraped_at is at or after (newest scraped_at already indexed for that
              table - 1 day). Re-scraped rows (a new scraped_at) are picked up and re-embedded only if changed.
  --full      every row of every table, skipping unchanged ones (catches rows the watermark cannot see).
  --dry-run   build and compare documents, write nothing.
  --tables    limit to some tables, e.g. --tables satp_incidents satp_terrorism_updates

Configuration (environment; nothing has a default host, a missing value stops the run):
  SATP_PG_DSN            libpq DSN for the database holding raw.satp_* (shaktidb_news). Empty -> the
                         standard PGHOST / PGPORT / PGUSER / PGPASSWORD / PGDATABASE variables are used.
  OPENSEARCH_URL         e.g. https://<host>:9200
  OPENSEARCH_USER / OPENSEARCH_PASSWORD
  OPENSEARCH_VERIFY_TLS  true/false (default true)
  SATP_INDEX             default satp-v1 (created with the mapping below if it does not exist)
  EMBED_URL              OpenAI-compatible embeddings endpoint, e.g. http://<host>:11450/v1/embeddings
  EMBED_MODEL            default bge-m3
  SATP_EMBED_PAUSE       seconds to wait after each embedding batch (default 0). Throttle for a SHARED embedder,
                         e.g. 1.0 = at most 32 texts a second; same as --pause.

Requires: Python 3.9+, psycopg2 (or psycopg2-binary), requests.
Exit code 0 = done, 1 = configuration/dependency error, 2 = another run holds the lock.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Iterator

import psycopg2
import psycopg2.extras
import requests

log = logging.getLogger("satp_index_sync")

SCHEMA_VERSION = "satp-v1"
INGEST_VERSION = "1.0.0"
SOURCE_DOMAIN = "www.satp.org"
EMBED_MAX_CHARS = 32000
EMBED_BATCH = 32
EMBED_PAUSE = 0.0               # seconds after each embedding batch (--pause / SATP_EMBED_PAUSE); set in main()
ROW_BATCH = 256
WATERMARK_OVERLAP = timedelta(days=1)
LOCK_KEY = 0x5A7B_0001          # pg advisory lock: one sync per database at a time

MAPPING = {
    "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0, "refresh_interval": "30s",
                           "knn": True, "knn.algo_param": {"ef_search": 100}}},
    "mappings": {"dynamic": "false", "properties": {
        "content": {"type": "text"}, "content_hash": {"type": "keyword"}, "country": {"type": "keyword"},
        "description_hash": {"type": "keyword"}, "doc_type": {"type": "keyword"},
        "embedding": {"type": "knn_vector", "dimension": 1024, "mode": "on_disk", "compression_level": "16x",
                      "space_type": "cosinesimil"},
        "embedding_model": {"type": "keyword"}, "embedding_skipped": {"type": "boolean"},
        "embedding_truncated": {"type": "boolean"}, "event_date": {"type": "date"}, "has_table": {"type": "boolean"},
        "ingest_version": {"type": "keyword"}, "ingested_at": {"type": "date"},
        "pdf_url": {"type": "keyword", "ignore_above": 2048}, "schema_version": {"type": "keyword"},
        "scraped_at": {"type": "date"}, "source_domain": {"type": "keyword"}, "source_id": {"type": "keyword"},
        "source_table": {"type": "keyword"}, "status": {"type": "keyword"},
        "table_content": {"type": "object", "enabled": False},
        "title": {"type": "text", "fields": {"raw": {"type": "keyword", "ignore_above": 512}}},
        "url": {"type": "keyword", "ignore_above": 2048}, "volume": {"type": "keyword"}, "year": {"type": "integer"},
    }},
}


@dataclass(frozen=True)
class TableSpec:
    table: str
    doc_type: str
    id_col: str
    content_col: str
    url_col: str
    title_col: str | None = None
    date_col: str | None = None
    extra: dict[str, str] = field(default_factory=dict)      # index field -> column, copied as-is


TABLES = (
    TableSpec("satp_incidents", "incident", "incident_id", "description", "source_url",
              date_col="incident_date", extra={"country": "country", "description_hash": "description_hash"}),
    TableSpec("satp_terrorism_updates", "terrorism_update", "update_id", "summary", "url",
              title_col="headline", date_col="update_date", extra={"country": "country"}),
    TableSpec("satp_second_sight_articles", "second_sight_article", "article_id", "article", "url",
              title_col="title", date_col="article_date", extra={"volume": "volume"}),
    TableSpec("satp_documents", "document", "document_id", "text_content", "document_url",
              title_col="document_title", extra={"country": "country", "pdf_url": "pdf_url"}),
    TableSpec("satp_assessment", "assessment", "assessment_id", "content", "url",
              extra={"country": "country", "year": "year", "has_table": "has_table", "table_content": "table_content"}),
    TableSpec("satp_militant_groups", "militant_group", "id", "content", "url",
              title_col="group_name", extra={"country": "country", "status": "status"}),
)


def collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _event_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()[:10]):
        return value.strip()[:10]
    return None


def _plain(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str) and value.isdigit() and len(value) < 12:
        return int(value)
    return value


def build_document(spec: TableSpec, row: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """(_id, document without embedding, text to embed) for one table row."""
    source_id = row[spec.id_col]
    title = (row.get(spec.title_col) or None) if spec.title_col else None
    content = row.get(spec.content_col) or ""
    text = collapse(f"{title or ''}\n{content}")
    doc: dict[str, Any] = {
        "doc_type": spec.doc_type, "source_table": spec.table, "source_id": _plain(source_id),
        "title": title, "content": content, "url": row.get(spec.url_col), "source_domain": SOURCE_DOMAIN,
        "event_date": _event_date(row.get(spec.date_col)) if spec.date_col else None,
        "scraped_at": row["scraped_at"].isoformat() if isinstance(row.get("scraped_at"), datetime) else row.get("scraped_at"),
        "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "schema_version": SCHEMA_VERSION, "ingest_version": INGEST_VERSION,
    }
    if "country" not in spec.extra:
        doc["country"] = None
    for name, column in spec.extra.items():
        value = row.get(column)
        if name == "year" and value is not None:
            value = int(value)
        elif name == "has_table" and value is not None:
            value = value if isinstance(value, bool) else str(value).lower() == "true"
        elif name == "table_content" and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                value = {"text": value}
        doc[name] = value
    return f"{spec.doc_type}-{source_id}", doc, text


class OpenSearch:
    def __init__(self, url: str, user: str | None, password: str | None, verify: bool, index: str):
        self.url, self.index = url.rstrip("/"), index
        self.session = requests.Session()
        self.session.auth = (user, password or "") if user else None
        self.session.verify = verify

    def call(self, method: str, path: str, body: Any = None, *, ndjson: str | None = None, ok404: bool = False) -> Any:
        headers = {"Content-Type": "application/x-ndjson"} if ndjson is not None else None
        for attempt in range(4):
            try:
                response = self.session.request(method, f"{self.url}/{path.lstrip('/')}", timeout=120, headers=headers,
                                                data=ndjson.encode() if ndjson is not None else None,
                                                json=body if ndjson is None else None)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
                continue
            if ok404 and response.status_code == 404:
                return None
            if response.status_code in (429, 502, 503, 504) and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            response.raise_for_status()
            return response.json()
        raise RuntimeError("unreachable")

    def ensure_index(self) -> None:
        if self.call("GET", self.index, ok404=True) is None:
            log.info("creating index %s", self.index)
            self.call("PUT", self.index, MAPPING)

    def watermark(self, table: str) -> datetime | None:
        result = self.call("POST", f"{self.index}/_search", {
            "size": 0, "query": {"term": {"source_table": table}}, "aggs": {"m": {"max": {"field": "scraped_at"}}}})
        value = result["aggregations"]["m"].get("value_as_string")
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None) if value else None

    def existing_hashes(self, ids: list[str]) -> dict[str, str]:
        result = self.call("POST", f"{self.index}/_mget?_source_includes=content_hash", {"ids": ids})
        return {d["_id"]: d["_source"].get("content_hash") for d in result["docs"] if d.get("found")}

    def bulk(self, docs: list[tuple[str, dict[str, Any]]]) -> int:
        lines = []
        for doc_id, doc in docs:
            lines.append(json.dumps({"index": {"_index": self.index, "_id": doc_id}}))
            lines.append(json.dumps(doc, ensure_ascii=False, default=str))
        result = self.call("POST", "_bulk", ndjson="\n".join(lines) + "\n")
        failed = [i for i in result.get("items", ()) if i.get("index", {}).get("error")]
        for item in failed[:5]:
            log.error("bulk error %s: %s", item["index"].get("_id"), item["index"]["error"])
        return len(docs) - len(failed)


class Embedder:
    def __init__(self, url: str, model: str):
        self.url, self.model, self.session = url, model, requests.Session()

    def embed(self, texts: list[str]) -> list[list[float]]:
        for attempt in range(4):
            try:
                response = self.session.post(self.url, json={"model": self.model, "input": texts}, timeout=180)
                response.raise_for_status()
                data = sorted(response.json()["data"], key=lambda d: d["index"])
                if len(data) != len(texts):
                    raise ValueError(f"embedder returned {len(data)} vectors for {len(texts)} texts")
                return [d["embedding"] for d in data]
            except (requests.ConnectionError, requests.Timeout, requests.HTTPError):
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
        raise RuntimeError("unreachable")


def rows(conn: Any, spec: TableSpec, since: datetime | None) -> Iterator[dict[str, Any]]:
    where, params = ("WHERE scraped_at >= %s", (since,)) if since else ("", ())
    with conn.cursor(name=f"satp_sync_{spec.table}", cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.itersize = ROW_BATCH
        cur.execute(f"SELECT * FROM raw.{spec.table} {where} ORDER BY scraped_at NULLS FIRST, {spec.id_col}", params)
        yield from cur


def batched(items: Iterable[Any], size: int) -> Iterator[list[Any]]:
    batch: list[Any] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def sync_table(conn: Any, os_: OpenSearch, embedder: Embedder, model: str, spec: TableSpec, *,
               full: bool, dry_run: bool) -> dict[str, int]:
    since = None
    if not full:
        mark = os_.watermark(spec.table)
        since = mark - WATERMARK_OVERLAP if mark else None
    log.info("%s: %s", spec.table, "full scan" if since is None else f"rows scraped since {since.isoformat()}")
    stats = {"rows": 0, "unchanged": 0, "written": 0, "embedded": 0, "skipped_empty": 0, "failed": 0}
    for batch in batched(rows(conn, spec, since), ROW_BATCH):
        stats["rows"] += len(batch)
        built = [build_document(spec, row) for row in batch]
        built = list({doc_id: (doc_id, doc, text) for doc_id, doc, text in built}.values())   # last row wins
        existing = os_.existing_hashes([doc_id for doc_id, _, _ in built])
        changed = [(i, d, t) for i, d, t in built if existing.get(i) != d["content_hash"]]
        stats["unchanged"] += len(built) - len(changed)
        if not changed:
            continue
        if dry_run:
            stats["written"] += len(changed)
            continue
        now = datetime.now(timezone.utc).isoformat()
        out: list[tuple[str, dict[str, Any]]] = []
        to_embed = [(i, d, t) for i, d, t in changed if t]
        for doc_id, doc, text in changed:
            if not text:
                doc.update(embedding_skipped=True, embedding_truncated=False, embedding_model=model, ingested_at=now)
                stats["skipped_empty"] += 1
                out.append((doc_id, doc))
        for chunk in batched(to_embed, EMBED_BATCH):
            vectors = embedder.embed([t[:EMBED_MAX_CHARS] for _, _, t in chunk])
            stats["embedded"] += len(chunk)
            for (doc_id, doc, text), vector in zip(chunk, vectors):
                doc.update(embedding=vector, embedding_model=model, embedding_skipped=False,
                           embedding_truncated=len(text) > EMBED_MAX_CHARS, ingested_at=now)
                out.append((doc_id, doc))
            if EMBED_PAUSE > 0:
                time.sleep(EMBED_PAUSE)
        written = os_.bulk(out)
        stats["written"] += written
        stats["failed"] += len(out) - written
        log.info("%s: %d rows read, %d written, %d unchanged", spec.table, stats["rows"], stats["written"], stats["unchanged"])
    return stats


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"{name} is required (see the header of {os.path.basename(__file__)})")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--full", action="store_true", help="scan every row (unchanged rows are still skipped)")
    parser.add_argument("--dry-run", action="store_true", help="compare only; write nothing")
    parser.add_argument("--tables", nargs="+", choices=[t.table for t in TABLES], help="limit to these tables")
    parser.add_argument("--pause", type=float, default=float(os.environ.get("SATP_EMBED_PAUSE", "0") or 0),
                        help="seconds to wait after each embedding batch, to spare a shared embedder (default 0)")
    args = parser.parse_args(argv)
    global EMBED_PAUSE
    EMBED_PAUSE = max(0.0, args.pause)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    os_ = OpenSearch(_require("OPENSEARCH_URL"), os.environ.get("OPENSEARCH_USER"), os.environ.get("OPENSEARCH_PASSWORD"),
                     os.environ.get("OPENSEARCH_VERIFY_TLS", "true").lower() not in {"0", "false", "no"},
                     os.environ.get("SATP_INDEX", "satp-v1").strip())
    model = os.environ.get("EMBED_MODEL", "bge-m3").strip()
    embedder = Embedder(_require("EMBED_URL"), model)
    if os.environ.get("OPENSEARCH_VERIFY_TLS", "true").lower() in {"0", "false", "no"}:
        import urllib3
        urllib3.disable_warnings()

    conn = psycopg2.connect(os.environ.get("SATP_PG_DSN", ""), connect_timeout=15,
                            application_name="satp_index_sync")
    conn.set_session(readonly=True)
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,))
        if not cur.fetchone()[0]:
            log.warning("another satp_index_sync run holds the lock; exiting")
            return 2
    conn.commit()     # the session lock survives; the named cursors below each run in their own transaction

    if not args.dry_run:
        os_.ensure_index()
    started, totals = time.time(), {}
    for spec in TABLES:
        if args.tables and spec.table not in args.tables:
            continue
        totals[spec.table] = sync_table(conn, os_, embedder, model, spec, full=args.full, dry_run=args.dry_run)
        conn.commit()
    if not args.dry_run:
        os_.call("POST", f"{os_.index}/_refresh")
    log.info("done in %.0f s: %s", time.time() - started, json.dumps(totals))
    return 1 if any(t["failed"] for t in totals.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
