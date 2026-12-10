#!/usr/bin/env python3
"""Shared safe ACLED API/database helpers for the pipeline v2 scripts."""
from __future__ import annotations

import logging
import os
from typing import Any

import psycopg2
import requests
from dotenv import load_dotenv
from psycopg2.extras import Json, execute_values
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_DIR = __import__("pathlib").Path(__file__).resolve().parent.parent
TOKEN_URL = "https://acleddata.com/oauth/token"
ACLED_URL = "https://acleddata.com/api/acled/read"
DELETED_URL = "https://acleddata.com/api/deleted/read"
PAGE_SIZE = 5000

FIELDS = [
    "event_id_cnty", "event_date", "year", "time_precision",
    "disorder_type", "event_type", "sub_event_type", "actor1",
    "assoc_actor_1", "inter1", "actor2", "assoc_actor_2",
    "inter2", "interaction", "civilian_targeting", "iso",
    "region", "country", "admin1", "admin2", "admin3",
    "location", "latitude", "longitude", "geo_precision",
    "source", "source_scale", "notes", "fatalities", "tags", "timestamp",
]
INTEGER_FIELDS = {"year", "iso", "geo_precision", "fatalities", "timestamp"}
NUMERIC_FIELDS = {"latitude", "longitude"}


def build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4, connect=4, read=4, status=4, backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def get_token(session: requests.Session) -> str:
    load_dotenv(BASE_DIR / ".env")
    username = os.getenv("ACLED_USERNAME")
    password = os.getenv("ACLED_PASSWORD")
    if not username or not password:
        raise RuntimeError("ACLED_USERNAME or ACLED_PASSWORD is missing from .env/environment")
    response = session.post(
        TOKEN_URL,
        data={"username": username, "password": password,
              "grant_type": "password", "client_id": "acled"},
        timeout=(15, 45),
    )
    response.raise_for_status()
    payload = response.json()
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not token:
        raise RuntimeError("ACLED OAuth response did not include access_token")
    return token


def fetch_json_page(session: requests.Session, token: str, url: str,
                    params: dict[str, Any]) -> dict[str, Any]:
    response = session.get(
        url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        params=params, timeout=(15, 120),
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("success") is not True:
        status = payload.get("status") if isinstance(payload, dict) else None
        messages = payload.get("messages") if isinstance(payload, dict) else None
        raise RuntimeError(f"ACLED API returned unsuccessful response (status={status}, messages={messages})")
    if not isinstance(payload.get("data"), list):
        raise RuntimeError("ACLED API response is missing a data list")
    restrictions = payload.get("data_query_restrictions")
    if restrictions:
        logging.getLogger("acled_pipeline").warning("ACLED API reports query restrictions: %s", restrictions)
    return payload


def normalize(record: dict[str, Any], field: str) -> Any:
    value = record.get(field)
    if value is None or value == "":
        return None
    if field in INTEGER_FIELDS:
        return int(value)
    if field in NUMERIC_FIELDS:
        return float(value)
    return value


def unique_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate by event ID before PostgreSQL ON CONFLICT processing."""
    by_id: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict) or not record.get("event_id_cnty"):
            raise ValueError("API page contains a record without event_id_cnty")
        key = str(record["event_id_cnty"])
        previous = by_id.get(key)
        if previous is None:
            by_id[key] = record
        else:
            try:
                new_ts = int(record.get("timestamp") or 0)
                old_ts = int(previous.get("timestamp") or 0)
            except (TypeError, ValueError):
                new_ts, old_ts = 0, 0
            if new_ts >= old_ts:
                by_id[key] = record
    return list(by_id.values())


def upsert_events(conn, records: list[dict[str, Any]]) -> tuple[int, int, int]:
    records = unique_records(records)
    if not records:
        return 0, 0, 0
    columns = ["source_timestamp" if field == "timestamp" else field for field in FIELDS] + ["raw_record"]
    update_fields = ["source_timestamp" if field == "timestamp" else field
                     for field in FIELDS if field != "event_id_cnty"] + ["raw_record"]
    assignments = ", ".join(f"{field} = EXCLUDED.{field}" for field in update_fields)
    sql = f"""
        INSERT INTO acled_events ({', '.join(columns)}) VALUES %s
        ON CONFLICT (event_id_cnty) DO UPDATE SET
            {assignments}, last_ingested_at = NOW()
        RETURNING (xmax = 0) AS was_inserted
    """
    rows = [tuple(normalize(record, field) for field in FIELDS) + (Json(record),)
            for record in records]
    template = "(" + ",".join(["%s"] * len(columns)) + ")"
    with conn.cursor() as cur:
        returned = execute_values(cur, sql, rows, template=template, page_size=500, fetch=True)
    inserted = sum(1 for row in returned if row[0])
    updated = len(returned) - inserted
    skipped = max(0, len(records) - inserted - updated)
    return inserted, updated, skipped


def create_run(conn, pipeline_type: str) -> int:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO acled_ingestion_runs (pipeline_type, status) VALUES (%s, 'running') RETURNING run_id",
                (pipeline_type,),
            )
            return int(cur.fetchone()[0])


def finish_run(conn, run_id: int, status: str, fetched: int, inserted: int,
               updated: int, skipped: int, failed: int, error: str | None = None) -> None:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """UPDATE acled_ingestion_runs SET status=%s, finished_at=NOW(),
                   fetched_count=%s, inserted_count=%s, updated_count=%s,
                   skipped_count=%s, failed_count=%s, error_message=%s WHERE run_id=%s""",
                (status, fetched, inserted, updated, skipped, failed,
                 error[:2000] if error else None, run_id),
            )


def ensure_checkpoint_table(conn) -> None:
    with conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS acled_pipeline_checkpoints (
                    pipeline_name TEXT PRIMARY KEY,
                    cursor_value BIGINT,
                    timestamp_value BIGINT,
                    status TEXT NOT NULL DEFAULT 'not_started',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    last_error TEXT
                )
            """)


def try_advisory_lock(conn, lock_name: str) -> bool:
    # Stable, namespace-specific integer derived from the lock name.
    import hashlib
    key = int.from_bytes(hashlib.sha256(lock_name.encode("utf-8")).digest()[:8], "big", signed=True)
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
        return bool(cur.fetchone()[0])


def release_advisory_lock(conn, lock_name: str) -> None:
    import hashlib
    key = int.from_bytes(hashlib.sha256(lock_name.encode("utf-8")).digest()[:8], "big", signed=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
    except Exception:
        logging.getLogger("acled_pipeline").exception("Failed to release advisory lock %s", lock_name)
