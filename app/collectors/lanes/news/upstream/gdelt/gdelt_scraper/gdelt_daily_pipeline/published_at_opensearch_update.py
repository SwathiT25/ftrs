#!/usr/bin/env python3
"""Stream publication metadata from PostgreSQL into existing OpenSearch docs.

This is a metadata-only update: it never reads article bodies, calls the
embedding endpoint, or replaces an existing vector. OpenSearch document IDs
follow opensearch_ingestion.py: ``{source_table}-{article_id}``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional

import psycopg
import requests
from psycopg.rows import dict_row
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from time_utils import iso_ist

DB_SCHEMA = "raw"
SOURCE_TABLES = ("scraped_articles", "china_myanmar_scraped_articles", "scraped_articles_trusted")
DEFAULT_DB_HOST = os.environ.get("PGHOST", "10.10.180.241")
DEFAULT_DB_PORT = int(os.environ.get("PGPORT", "13355"))
DEFAULT_DB_NAME = os.environ.get("PGDATABASE", "shaktidb_news")
DEFAULT_DB_USER = os.environ.get("PGUSER", "REDACTED")


def article_doc_id(source_table: str, article_id: int) -> str:
    return f"{source_table}-{article_id}"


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
        "host": args.host, "port": args.port, "dbname": args.dbname,
        "user": args.user, "connect_timeout": args.connect_timeout,
        "row_factory": dict_row,
    }
    if password is not None:
        kwargs["password"] = password
    conn = psycopg.connect(**kwargs)
    conn.read_only = True
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'Asia/Kolkata'")
    conn.commit()
    return conn


def iter_metadata(
    conn: psycopg.Connection,
    args: argparse.Namespace,
    start_ids: dict[str, int],
) -> Iterator[dict[str, Any]]:
    filters = ["published_at IS NOT NULL"] if not args.include_unknown else ["TRUE"]
    params: dict[str, Any] = {}
    if args.source_table == "all":
        source_predicates = []
        for index, table in enumerate(SOURCE_TABLES):
            source_key = f"source_table_{index}"
            start_key = f"start_id_{index}"
            source_predicates.append(
                f"(source_table = %({source_key})s AND article_id >= %({start_key})s)"
            )
            params[source_key] = table
            params[start_key] = max(args.start_id, start_ids.get(table, args.start_id))
        filters.append("(" + " OR ".join(source_predicates) + ")")
    else:
        filters.append("source_table = %(source_table)s")
        params["source_table"] = args.source_table
        params["start_id"] = max(
            args.start_id, start_ids.get(args.source_table, args.start_id)
        )
        filters.append("article_id >= %(start_id)s")
    query = f"""
        SELECT source_table, article_id, published_at, published_at_raw,
               published_at_source, published_at_confidence,
               published_at_precision, published_at_timezone,
               published_at_conflict
        FROM {DB_SCHEMA}.article_publication_metadata
        WHERE {' AND '.join(filters)}
        ORDER BY source_table, article_id
        {('LIMIT %(limit)s' if args.limit else '')}
    """
    if args.limit:
        params["limit"] = args.limit
    with conn.cursor(name="published_at_os_update_cursor") as cur:
        cur.itersize = args.fetch_size
        cur.execute(query, params)
        yield from cur



class OpenSearchUpdater:
    def __init__(self, args: argparse.Namespace):
        self.url = args.opensearch_url.rstrip("/")
        self.index = args.opensearch_index
        self.auth = (args.opensearch_user, args.opensearch_password)
        self.timeout = args.opensearch_timeout
        self.max_retries = args.max_retries
        self.verify_tls = False
        self._local = threading.local()

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            adapter = requests.adapters.HTTPAdapter(
                pool_connections=2, pool_maxsize=2, max_retries=0
            )
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            self._local.session = session
        return session

    def _request(self, payload: bytes) -> dict[str, Any]:
        last: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self._session().post(
                    f"{self.url}/_bulk", data=payload,
                    headers={"Content-Type": "application/x-ndjson"},
                    auth=self.auth, timeout=self.timeout, verify=self.verify_tls,
                )
                if response.status_code in {429, 502, 503, 504}:
                    raise requests.HTTPError(f"retryable HTTP {response.status_code}")
                response.raise_for_status()
                return response.json()
            except Exception as exc:  # noqa: BLE001 - bounded network retry
                last = exc
                if attempt < self.max_retries:
                    time.sleep(min(2 ** (attempt - 1), 10))
        raise RuntimeError(f"OpenSearch metadata bulk failed after {self.max_retries} attempts: {type(last).__name__}")

    def update(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        lines: list[str] = []
        for row in rows:
            doc_id = article_doc_id(row["source_table"], int(row["article_id"]))
            fields = {
                "published_at": iso_ist(row["published_at"]) if row.get("published_at") else None,
                "published_at_raw": row.get("published_at_raw"),
                "published_at_source": row.get("published_at_source") or "unknown",
                "published_at_confidence": row.get("published_at_confidence") or "unknown",
                "published_at_precision": row.get("published_at_precision"),
                "published_at_timezone": row.get("published_at_timezone"),
                "published_at_conflict": bool(row.get("published_at_conflict")),
            }
            lines.append(json.dumps({"update": {"_index": self.index, "_id": doc_id}}))
            lines.append(json.dumps({"doc": fields, "doc_as_upsert": False}))
        result = self._request(("\n".join(lines) + "\n").encode("utf-8"))
        items = result.get("items", [])
        if len(items) != len(rows):
            raise RuntimeError(f"bulk item count {len(items)} != submitted {len(rows)}")
        updated = 0
        missing = 0
        for row, item in zip(rows, items):
            action = item.get("update", {}) if isinstance(item, dict) else {}
            status = int(action.get("status", 0) or 0)
            if 200 <= status < 300:
                updated += 1
            elif status == 404:
                # A source row can legitimately be ahead of OpenSearch. The
                # next normal article ingest/reconciliation will create it.
                missing += 1
            else:
                raise RuntimeError(
                    f"metadata update failed for {article_doc_id(row['source_table'], int(row['article_id']))}: "
                    f"HTTP {status} {action.get('error', {})}"
                )
        return {"updated": updated, "missing": missing}


def config_hash(args: argparse.Namespace) -> str:
    payload = {
        "source_table": args.source_table, "index": args.opensearch_index,
        "include_unknown": args.include_unknown,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def load_checkpoint(path: Path, expected: str) -> Optional[dict[str, Any]]:
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    if data.get("config_hash") != expected:
        raise SystemExit("publication OpenSearch checkpoint configuration mismatch")
    return data


def write_checkpoint(
    path: Path,
    expected: str,
    source_scope: str,
    last_completed_by_table: dict[str, int],
    counts: dict[str, int],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "config_hash": expected,
        "source_table": source_scope,
        "last_completed_by_table": {
            table: int(last_completed_by_table.get(table, 0))
            for table in SOURCE_TABLES
        },
        "counts": counts,
        "updated_at": iso_ist(),
    }
    if source_scope != "all":
        # Keep the old field for operators/tools that read single-table
        # checkpoints, while the map above is authoritative for resumption.
        payload["last_completed_id"] = int(last_completed_by_table[source_scope])
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    os.replace(tmp, path)



def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_DB_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_DB_PORT)
    parser.add_argument("--dbname", default=DEFAULT_DB_NAME)
    parser.add_argument("--user", default=DEFAULT_DB_USER)
    parser.add_argument("--connect-timeout", type=int, default=15)
    parser.add_argument("--fetch-size", type=int, default=1000)
    parser.add_argument("--source-table", choices=("all",) + SOURCE_TABLES, default="all")
    parser.add_argument("--start-id", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--batch-size", type=int, default=int(os.environ.get("PUB_OS_BATCH_SIZE", "500")))
    parser.add_argument("--workers", type=int, default=int(os.environ.get("PUB_OS_WORKERS", "4")))
    parser.add_argument("--include-unknown", action="store_true")
    parser.add_argument("--opensearch-url", default=os.environ.get("OPENSEARCH_URL", "https://10.10.180.241:9200"))
    parser.add_argument("--opensearch-index", default=os.environ.get("OPENSEARCH_INDEX", "full-articles-v1"))
    parser.add_argument("--opensearch-user", default=os.environ.get("OPENSEARCH_USER", "admin"))
    parser.add_argument("--opensearch-password", default=os.environ.get("OPENSEARCH_PASSWORD"))
    parser.add_argument("--opensearch-timeout", type=float, default=120.0)
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--checkpoint-file", type=Path, default=Path("published_at_opensearch_update.checkpoint.json"))
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    if not args.opensearch_password:
        raise SystemExit("--opensearch-password or OPENSEARCH_PASSWORD is required")
    if args.batch_size <= 0 or args.workers <= 0 or args.fetch_size <= 0 or args.limit < 0:
        raise SystemExit("batch-size, workers, and fetch-size must be positive; limit cannot be negative")
    return args


def run(args: argparse.Namespace) -> int:
    expected = config_hash(args)
    checkpoint = load_checkpoint(args.checkpoint_file, expected) if args.resume else None
    last_completed_by_table = {table: args.start_id - 1 for table in SOURCE_TABLES}
    if checkpoint:
        checkpoint_map = checkpoint.get("last_completed_by_table")
        if isinstance(checkpoint_map, dict):
            for table in SOURCE_TABLES:
                if checkpoint_map.get(table) is not None:
                    last_completed_by_table[table] = int(checkpoint_map[table])
        elif args.source_table != "all" and checkpoint.get("source_table") == args.source_table:
            # Read checkpoints written by the previous single-table format.
            last_completed_by_table[args.source_table] = int(
                checkpoint.get("last_completed_id", args.start_id - 1)
            )
        elif args.source_table == "all" and checkpoint.get("last_completed_id") is not None:
            # A single global ID is unsafe for mixed tables: a higher ID in one
            # table can hide lower, unprocessed IDs in another table.
            print(
                "Ignoring legacy global publication checkpoint for --source-table all; "
                "restart from --start-id to avoid skipping source tables.",
                file=sys.stderr,
            )

    start_ids = {
        table: max(args.start_id, last_completed_by_table[table] + 1)
        for table in SOURCE_TABLES
    }
    counts = {"scanned": 0, "updated": 0, "missing": 0}
    updater = OpenSearchUpdater(args)
    futures: list[tuple[Future, list[dict[str, Any]]]] = []
    batch: list[dict[str, Any]] = []
    with connect_db(args) as conn, ThreadPoolExecutor(max_workers=args.workers) as pool:
        def drain_one() -> None:
            future, rows = futures.pop(0)
            result = future.result()
            counts["updated"] += result["updated"]
            counts["missing"] += result["missing"]
            for row in rows:
                table = row["source_table"]
                last_completed_by_table[table] = max(
                    last_completed_by_table[table], int(row["article_id"])
                )
            if args.resume:
                write_checkpoint(
                    args.checkpoint_file, expected, args.source_table,
                    last_completed_by_table, counts,
                )

        def submit(rows: list[dict[str, Any]]) -> None:
            counts["scanned"] += len(rows)
            futures.append((pool.submit(updater.update, rows), rows))
            if len(futures) >= args.workers * 2:
                drain_one()

        for row in iter_metadata(conn, args, start_ids):
            batch.append(row)
            if len(batch) >= args.batch_size:
                submit(batch)
                batch = []
        if batch:
            submit(batch)
        while futures:
            drain_one()
    print(json.dumps({"status": "complete", **counts, "finished_at": iso_ist()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(run(parse_args()))
