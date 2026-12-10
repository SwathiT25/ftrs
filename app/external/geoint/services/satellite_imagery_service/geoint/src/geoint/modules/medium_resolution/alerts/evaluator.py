"""Change-detection alerts: bell-icon notifications + automatic email.

Whenever a ``change_detection`` row's total ``feature_shapes.area_sq_m`` is
greater than zero, an ``alerts`` row is created (surfaced in the frontend bell
icon) and a best-effort email is sent to the configured recipients. A single
background task (see ``alert_scan_loop``, started from ``main.py``) polls for
new qualifying rows every ``GEOINT_ALERT_SCAN_INTERVAL_SECONDS`` seconds;
``POST /alerts/scan`` also runs one scan immediately (used for testing without
waiting for the interval, and by the frontend after ingest-heavy operations).

Only the sender/recipient addresses are user-configurable (``/alerts/config``,
backed by the ``alert_config`` table) — SMTP transport itself is an
infrastructure concern and comes from ``GEOINT_SMTP_*`` env vars. When no SMTP
host is configured, alerts are still created (so the in-app bell/list works)
but the email send is skipped and recorded as such on the alert row.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import smtplib
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from html import escape as _html_escape
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

import duckdb
import httpx
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel

from geoint.platform.dates import dmy, dmy_time
from geoint.platform.database import get_shared_duckdb, guarded_connect, shared_duckdb_lock
from geoint.platform.master_db import master_db_path

from geoint.sdk import scope as _scope  # neutral request scope (no dependency on any access engine)

logger = logging.getLogger(__name__)


MOSAIC_DB_PATH = os.environ.get(
    "GEOINT_MOSAIC_DB_PATH",
    str(master_db_path())
)
ALERT_DB_PATH = os.environ.get(
    "GEOINT_ALERT_DB_PATH",
    str(master_db_path()),
)

SCAN_INTERVAL_SECONDS = int(os.environ.get("GEOINT_ALERT_SCAN_INTERVAL_SECONDS", os.environ.get("GEOINT_ALERT_SCAN_INTERVAL_SECS", "60")))
# Legacy mosaic annotations are intentionally not promoted to live alerts.
# Fortress owns the notification lifecycle; set this only for a legacy
# compatibility migration, never as part of the daily scan.
LEGACY_CORE_ALERTS_ENABLED = os.environ.get("GEOINT_LEGACY_CORE_ALERTS_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
MIN_ALERT_AREA_SQ_M = max(500.0, float(os.environ.get("GEOINT_MIN_ALERT_AREA_SQ_M", "500")))

SMTP_HOST = os.environ.get("GEOINT_SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("GEOINT_SMTP_PORT", "587"))
SMTP_USERNAME = os.environ.get("GEOINT_SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("GEOINT_SMTP_PASSWORD", "")
SMTP_USE_TLS = os.environ.get("GEOINT_SMTP_USE_TLS", "true").strip().lower() != "false"

# The sender is always the authenticated SMTP account -- no separate
# from-email setting to configure (Gmail and most relays reject a From that
# doesn't match the logged-in account anyway).
DEFAULT_ALERT_FROM_EMAIL = SMTP_USERNAME.strip()

# The same LLM the AI Assistant chatbot uses (see rag-assistant's LLM_BASE_URL/
# LLM_MODEL_NAME/LLM_API_KEY -- sglang exposes an OpenAI-compatible
# /v1/chat/completions API), reused here to write the alert-email body: raw
# figures in, a clear plain-text summary out. Best-effort -- unset, unreachable,
# or a slow/failed response all fall back to the plain-text template below
# rather than blocking or failing the send (see _compose_digest_email/
# _compose_single_alert_email).
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "").strip()
LLM_MODEL_NAME = os.environ.get("LLM_MODEL_NAME", "").strip()
LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()

# Default recipients, used only while alert_config's own to_emails is still
# blank (i.e. before anyone has used the bell icon's "Configure alert emails"
# dialog, which persists to the DB and then takes priority -- see
# _effective_alert_config). As many addresses as needed, comma-separated.
DEFAULT_ALERT_TO_EMAILS = [
    e.strip() for e in os.environ.get("GEOINT_ALERT_TO_EMAILS", "").split(",") if e.strip()
]

_UNREAD_COUNT_CACHE = {"count": 0, "updated_monotonic": 0.0}


class _LockedAlertConnection:
    """DuckDB connection wrapper that releases the projection file lock on close.

    DuckDB itself only reports a generic file-lock error when another backend
    process is writing. Keeping an advisory shared/exclusive lock for the
    lifetime of each connection makes the projection's read/write policy
    deterministic across Gunicorn workers while retaining DuckDB and its
    existing schema/API behavior.
    """

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        lock_handle: object | None,
        query_lock: object | None = None,
    ):
        self._connection = connection
        self._lock_handle = lock_handle
        self._query_lock = query_lock
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._connection.close()
        finally:
            _release_alert_lock(self._lock_handle)
            if self._query_lock is not None:
                self._query_lock.release()

    def __enter__(self) -> "_LockedAlertConnection":
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    def __getattr__(self, name: str):
        return getattr(self._connection, name)


def _alert_lock_path() -> Path:
    configured = Path(
        os.environ.get("FORTRESS_LOCK_DIR", "/tmp/geoint-fortress-locks")
    ).expanduser()
    try:
        configured.mkdir(parents=True, exist_ok=True)
        return configured / f"{Path(ALERT_DB_PATH).name}.lock"
    except OSError:
        fallback = Path(tempfile.gettempdir()) / f"geoint-alert-locks-{os.getuid()}"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback / f"{Path(ALERT_DB_PATH).name}.lock"


def _acquire_alert_lock(exclusive: bool) -> object | None:
    """Acquire a bounded inter-process lock; return its open file handle."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows development fallback
        return None
    try:
        timeout = max(0.1, float(os.environ.get("FORTRESS_WRITE_LOCK_TIMEOUT_SECONDS", "120")))
    except ValueError:
        timeout = 120.0
    handle = _alert_lock_path().open("a+")
    flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(handle.fileno(), flags | fcntl.LOCK_NB)
                return handle
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for alert projection lock")
                time.sleep(0.05)
    except Exception:
        handle.close()
        raise


def _release_alert_lock(handle: object | None) -> None:
    if handle is None:
        return
    try:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except (ImportError, OSError):
        pass
    try:
        handle.close()
    except OSError:
        pass


class AlertOut(BaseModel):
    alert_id: int
    change_id: Optional[int] = None
    location_id: Optional[int] = None          # empty for the end-of-day missing-imagery notice (it covers several regions)
    location_name: str
    before_date: Optional[str] = None
    after_date: Optional[str] = None
    total_area_sq_m: float
    changed_area_sq_m: float
    changed_area_percent: float
    created_at: str
    is_read: bool
    email_sent: bool
    email_error: Optional[str] = None
    source: str = "core"
    fortress_change_run_id: Optional[str] = None
    deep_link: Optional[str] = None


def _utc_iso_timestamp(value: object) -> str:
    """Expose DuckDB's UTC-naive audit timestamps unambiguously to browsers.

    The alert tables intentionally store UTC as a naive ``TIMESTAMP`` for
    DuckDB portability.  Returning that value without a timezone marker makes
    JavaScript interpret it in the browser's local zone, which can shift an
    alert to the previous day.  Keep the database value unchanged and add the
    explicit UTC marker only at the API boundary.
    """
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.isoformat(timespec="seconds").replace("+00:00", "Z")


class AlertConfig(BaseModel):
    from_email: str = ""
    to_emails: list[str] = []
    cc_emails: list[str] = []


class MarkReadRequest(BaseModel):
    # None (or omitted) marks every currently-unread alert as read.
    alert_ids: Optional[list[int]] = None


class SendAlertsEmailRequest(BaseModel):
    """Backs the All Alerts panel's "Send email" button. When `alert_ids` is
    given (the user checked specific rows), it wins and the filters below are
    ignored; otherwise the digest covers whatever the current Region/From
    date/To date/etc. filters match. Either way this is a user-triggered,
    on-demand send, distinct from the automatic per-change email."""

    alert_ids: Optional[list[int]] = None
    kind: Optional[str] = None
    location_id: Optional[int] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    min_percent: Optional[float] = None
    unread_only: bool = False
    to_emails: Optional[list[str]] = None
    cc_emails: Optional[list[str]] = None


def _connect(read_only: bool = False) -> _LockedAlertConnection:
    """Return a cursor from the canonical master database.

    The advisory lock still serializes cross-process alert transactions, while
    the in-process cursor comes from the shared master connection so alerts,
    mosaics, catalog rows, and operations metadata never compete for separate
    DuckDB file handles.
    """
    # The alert projection is an application-owned writable database. Do not
    # route its write handle through the process-wide warehouse connection:
    # that helper can intentionally fall back to read-only when another
    # worker briefly owns a lock, after which INSERT/DDL fails permanently in
    # that worker. Retry a real write connection instead and keep the retry
    # local to this small projection database.
    last_error: Exception | None = None
    for attempt in range(8):
        conn: duckdb.DuckDBPyConnection | None = None
        lock_handle: object | None = None
        query_lock = None
        try:
            # Shared locks allow concurrent readers; writers get the one
            # exclusive lock DuckDB requires. The handle is released by the
            # returned wrapper's close(), not before the transaction ends.
            lock_handle = _acquire_alert_lock(exclusive=not read_only)
            if Path(ALERT_DB_PATH).resolve() == master_db_path().resolve():
                # The alert scheduler and API handlers share one DuckDB
                # connection with catalog/ingestion.  The advisory file lock
                # does not protect threads in this process, so hold the
                # process-wide query lock for the complete cursor lifetime.
                query_lock = shared_duckdb_lock(ALERT_DB_PATH)
                query_lock.acquire()
                conn = get_shared_duckdb(ALERT_DB_PATH, load_spatial=True, read_only=False).cursor()
            else:
                conn = duckdb.connect(ALERT_DB_PATH, read_only=read_only)
            if not read_only:
                _ensure_alert_tables(conn)
            return _LockedAlertConnection(conn, lock_handle, query_lock)
        except (duckdb.IOException, duckdb.ConnectionException) as exc:
            last_error = exc
            if conn is not None:
                conn.close()
                query_lock = None
            _release_alert_lock(lock_handle)
            if query_lock is not None:
                query_lock.release()
            if attempt < 7:
                time.sleep(0.08 * (attempt + 1))
                continue
            raise
        except Exception:
            if conn is not None:
                conn.close()
                query_lock = None
            _release_alert_lock(lock_handle)
            if query_lock is not None:
                query_lock.release()
            raise
    if last_error is not None:
        raise last_error
    raise RuntimeError("Could not open alert projection database")


def _connect_core(read_only: bool = True) -> duckdb.DuckDBPyConnection:
    """Open the protected warehouse through the shared compatible handle."""
    return guarded_connect(MOSAIC_DB_PATH, read_only=read_only)


def _ensure_alert_tables(conn: duckdb.DuckDBPyConnection) -> None:
    """Idempotently create the alert tables — safe to call on every write connection."""
    conn.execute("CREATE SEQUENCE IF NOT EXISTS seq_alert_id START 1")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            alert_id             INTEGER PRIMARY KEY DEFAULT nextval('seq_alert_id'),
            change_id            INTEGER,
            location_id          INTEGER,
            location_name        VARCHAR,
            before_date          DATE,
            after_date           DATE,
            total_area_sq_m      DOUBLE,
            changed_area_sq_m    DOUBLE,
            changed_area_percent DOUBLE,
            created_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            is_read              BOOLEAN DEFAULT false,
            email_sent           BOOLEAN DEFAULT false,
            email_error          VARCHAR,
            source               VARCHAR DEFAULT 'core',
            fortress_change_run_id VARCHAR,
            deep_link            VARCHAR
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS alert_config (
            id         INTEGER PRIMARY KEY,
            from_email VARCHAR DEFAULT '',
            to_emails  VARCHAR DEFAULT ''
        )
    """)
    # Fortress columns are part of the initial projection schema.  Avoid
    # runtime ALTER TABLE statements: DuckDB versions used in deployment can
    # leave an unreplayable WAL when an ALTER is interrupted during restart.
    if conn.execute("SELECT COUNT(*) FROM alert_config WHERE id = 1").fetchone()[0] == 0:
        conn.execute("INSERT INTO alert_config (id, from_email, to_emails) VALUES (1, '', '')")


def sync_core_alerts_to_projection() -> int:
    """Copy legacy core alert rows into the writable alert projection.

    The core warehouse is never mutated by this operation.  This lets an
    existing deployment keep its historical bell rows while isolating new
    Fortress rows and user email settings from core DuckDB WAL/lock issues.
    """
    if not LEGACY_CORE_ALERTS_ENABLED:
        return 0
    try:
        core = _connect_core(read_only=True)
        try:
            rows = core.execute(
                """SELECT change_id, location_id, location_name, before_date,
                          after_date, total_area_sq_m, changed_area_sq_m,
                          changed_area_percent, created_at, is_read,
                          email_sent, email_error
                     FROM alerts
                    WHERE change_id IS NOT NULL
                 ORDER BY alert_id"""
            ).fetchall()
        finally:
            core.close()
    except Exception:
        logger.exception("Could not read legacy core alerts for projection sync")
        return 0

    if not rows:
        return 0
    projection = _connect()
    copied = 0
    try:
        for row in rows:
            exists = projection.execute(
                "SELECT 1 FROM alerts WHERE source = 'core' AND change_id = ? LIMIT 1",
                [row[0]],
            ).fetchone()
            if exists:
                continue
            projection.execute(
                """INSERT INTO alerts (
                    change_id, location_id, location_name, before_date, after_date,
                    total_area_sq_m, changed_area_sq_m, changed_area_percent,
                    created_at, is_read, email_sent, email_error, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'core')""",
                list(row),
            )
            copied += 1
        projection.commit()
    finally:
        projection.close()
    return copied


def _row_to_alert(row: tuple) -> AlertOut:
    raw_link = row[15]
    if raw_link and str(raw_link).startswith("http"):
        import re
        deep_link = re.sub(r"^https?://[^/]+", "", str(raw_link))
    else:
        deep_link = raw_link
    return AlertOut(
        alert_id=row[0],
        change_id=row[1],
        location_id=row[2],
        location_name=row[3],
        before_date=str(row[4]) if row[4] is not None else None,
        after_date=str(row[5]) if row[5] is not None else None,
        total_area_sq_m=row[6] or 0.0,
        changed_area_sq_m=row[7] or 0.0,
        changed_area_percent=row[8] or 0.0,
        created_at=_utc_iso_timestamp(row[9]),
        is_read=bool(row[10]),
        email_sent=bool(row[11]),
        email_error=row[12],
        source=str(row[13] or "core"),
        fortress_change_run_id=row[14],
        deep_link=deep_link,
    )


_ALERT_COLUMNS = (
    "alert_id, change_id, location_id, location_name, before_date, after_date, "
    "total_area_sq_m, changed_area_sq_m, changed_area_percent, created_at, "
    "is_read, email_sent, email_error, source, fortress_change_run_id, deep_link"
)


def create_fortress_alert_record(
    *,
    change_run_id: str,
    location_id: int,
    location_name: str,
    before_date: str | None,
    after_date: str | None,
    total_area_sq_m: float,
    changed_area_sq_m: float,
    changed_area_percent: float,
    deep_link: str,
) -> tuple[int | None, bool]:
    """Mirror one Fortress alert into the existing bell database.

    The Fortress operations record remains authoritative; this compatibility
    row is deliberately deduplicated by the opaque Fortress change-run ID.
    Email delivery is handled by the Fortress worker because it has the
    deep-link context and its own separate operations transaction.
    """
    if deep_link and str(deep_link).startswith("http"):
        import re
        deep_link = re.sub(r"^https?://[^/]+", "", str(deep_link))
    # A border-corridor block lives only in the Fortress operations tables; the bell table has a foreign key to the core places, so such an
    # alert is stored without a core place id (its real id and the block name stay in the review link and the name).
    bell_location_id = None if int(location_id) >= BORDER_LOCATION_ID_BASE else location_id
    conn = _connect()
    try:
        existing = conn.execute(
            "SELECT alert_id FROM alerts WHERE fortress_change_run_id = ? LIMIT 1",
            [change_run_id],
        ).fetchone()
        if existing:
            # Keep old bell rows aligned with the authoritative operations
            # record when the deployment host changes (for example, from a
            # local development URL to the production LAN URL).
            conn.execute(
                """UPDATE alerts SET location_id = ?, location_name = ?,
                         before_date = ?, after_date = ?, total_area_sq_m = ?,
                         changed_area_sq_m = ?, changed_area_percent = ?,
                         deep_link = ?
                    WHERE alert_id = ?""",
                [bell_location_id, location_name, before_date, after_date,
                 total_area_sq_m, changed_area_sq_m, changed_area_percent,
                 deep_link, int(existing[0])],
            )
            return int(existing[0]), False
        alert_id = conn.execute(
            """INSERT INTO alerts (
                change_id, location_id, location_name, before_date, after_date,
                total_area_sq_m, changed_area_sq_m, changed_area_percent,
                email_sent, email_error, source, fortress_change_run_id, deep_link
            ) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, false, NULL, 'fortress', ?, ?)
            RETURNING alert_id""",
            [bell_location_id, location_name, before_date, after_date, total_area_sq_m, changed_area_sq_m, changed_area_percent, change_run_id, deep_link],
        ).fetchone()
        return (int(alert_id[0]) if alert_id else None), True
    finally:
        conn.close()


BORDER_LOCATION_ID_BASE = 1_000_000_000       # border-corridor block ids (see modules/border_blocks/infrastructure/store.py)
MISSING_IMAGERY_SOURCE = "imagery_missing"
OSM_CHANGE_SOURCE = "osm_change"
AIRCRAFT_SOURCE = "aircraft"
NIGHTLIGHT_SOURCE = "nightlight"
NOTICE_SOURCES = (OSM_CHANGE_SOURCE, AIRCRAFT_SOURCE, NIGHTLIGHT_SOURCE)         # alerts that are not picture changes: no area, no before/after review; the list shows them with their own title
REGION_LIST_SEPARATOR = "; "


def create_missing_imagery_alert(*, run_id: str, logical_date: str, regions: list[str], deep_link: str) -> tuple[int | None, bool]:
    """The end-of-day bell notice: these regions never had imagery for the scan day.

    One row per scan run (deduplicated by ``missing:<run_id>``). ``location_name`` carries the region names joined by "; " so the bell
    and the detail dialog can list them; the change figures are zero and the row is marked with ``source = 'imagery_missing'``.
    """
    key = f"missing:{run_id}"
    conn = _connect()
    try:
        existing = conn.execute("SELECT alert_id FROM alerts WHERE fortress_change_run_id = ? LIMIT 1", [key]).fetchone()
        if existing:
            return int(existing[0]), False
        row = conn.execute(
            """INSERT INTO alerts (
                change_id, location_id, location_name, before_date, after_date,
                total_area_sq_m, changed_area_sq_m, changed_area_percent,
                email_sent, email_error, source, fortress_change_run_id, deep_link
            ) VALUES (NULL, NULL, ?, NULL, ?, 0, 0, 0, false, NULL, ?, ?, ?)
            RETURNING alert_id""",
            [REGION_LIST_SEPARATOR.join(regions), logical_date, MISSING_IMAGERY_SOURCE, key, deep_link],
        ).fetchone()
        return (int(row[0]) if row else None), True
    finally:
        conn.close()


def create_notice_alert_record(*, source: str, key: str, title: str, before_date: str | None, after_date: str | None, deep_link: str, count: int = 0,
                               location_id: int | None = None) -> tuple[int | None, bool]:
    """A bell row that is a notice, not a picture change (``source`` is one of NOTICE_SOURCES). Deduplicated by ``key`` (e.g. ``osm:<run>:<area>:<rule>``).

    ``location_name`` is the one-line title. ``changed_area_sq_m`` stays 0 (it is not a picture change) and ``changed_area_percent`` carries the number of edits / aircraft,
    so the existing list can show "n". With a ``location_id`` the row follows that place's visibility (people scoped to places see it only for their places); without one
    it shows to people who see every place. A border-corridor block id has no row in the core places, so it is stored without one.
    """
    if source not in NOTICE_SOURCES:
        raise ValueError(f"unknown notice source {source!r}")
    bell_location_id = None if location_id is None or int(location_id) >= BORDER_LOCATION_ID_BASE else int(location_id)
    conn = _connect()
    try:
        existing = conn.execute("SELECT alert_id FROM alerts WHERE fortress_change_run_id = ? LIMIT 1", [key]).fetchone()
        if existing:
            return int(existing[0]), False
        row = conn.execute(
            """INSERT INTO alerts (
                change_id, location_id, location_name, before_date, after_date,
                total_area_sq_m, changed_area_sq_m, changed_area_percent,
                email_sent, email_error, source, fortress_change_run_id, deep_link
            ) VALUES (NULL, ?, ?, ?, ?, 0, 0, ?, false, NULL, ?, ?, ?)
            RETURNING alert_id""",
            [bell_location_id, title[:300], before_date, after_date, float(count), source, key, deep_link],
        ).fetchone()
        return (int(row[0]) if row else None), True
    finally:
        conn.close()


def create_osm_alert_record(*, key: str, title: str, before_date: str | None, after_date: str | None, deep_link: str, count: int = 0) -> tuple[int | None, bool]:
    """An OpenStreetMap change alert (no place id: administrators see it)."""
    return create_notice_alert_record(source=OSM_CHANGE_SOURCE, key=key, title=title, before_date=before_date, after_date=after_date, deep_link=deep_link, count=count)


def send_notice_email(subject: str, body: str, html_body: str | None = None, kind: str = "imagery") -> tuple[bool, str]:
    """E-mail a plain notice to the configured alert recipients (the same To/Cc and the same SMTP as every other alert)."""
    conn = _connect()
    try:
        row = conn.execute("SELECT from_email, to_emails FROM alert_config WHERE id = 1").fetchone()
    finally:
        conn.close()
    from_email, to_emails, cc_emails = _effective_alert_recipient_groups(row)
    return _send_alert_email(from_email, to_emails, subject, body, html_body=html_body, cc_emails=cc_emails, kind=kind)


def update_missing_imagery_delivery(run_id: str, *, email_sent: bool, email_error: str | None = None) -> None:
    conn = _connect()
    try:
        conn.execute("UPDATE alerts SET email_sent = ?, email_error = ? WHERE fortress_change_run_id = ?", [email_sent, email_error, f"missing:{run_id}"])
    finally:
        conn.close()


def send_missing_imagery_email(logical_date: str, regions: list[str], link: str = "") -> tuple[bool, str]:
    """E-mail the configured alert recipients which regions have no imagery for the scan day (same To/Cc as the change alerts)."""
    conn = _connect()
    try:
        row = conn.execute("SELECT from_email, to_emails FROM alert_config WHERE id = 1").fetchone()
    finally:
        conn.close()
    from_email, to_emails, cc_emails = _effective_alert_recipient_groups(row)
    count = len(regions)
    subject = f"Imagery not available for {count} region{'s' if count != 1 else ''} on {logical_date}"
    lines = [f"- {name}" for name in regions]
    body = (
        f"The daily scan could not use imagery for {count} region{'s' if count != 1 else ''} on {logical_date}. "
        "The system kept checking until the end of the day, and these regions still had no complete imagery:\n\n"
        + "\n".join(lines)
        + "\n\nNo change check was made for them today. The next daily scan includes them again."
        + (f"\n\nOpen the Data page: {link}" if link else "")
        + "\n"
    )
    items = "".join(f"<li>{name.replace('&', '&amp;').replace('<', '&lt;')}</li>" for name in regions)
    html_body = (
        f"<p>The daily scan could not use imagery for <b>{count}</b> region{'s' if count != 1 else ''} on <b>{logical_date}</b>. "
        "The system kept checking until the end of the day, and these regions still had no complete imagery:</p>"
        f"<ul>{items}</ul><p>No change check was made for them today. The next daily scan includes them again.</p>"
        + (f'<p><a href="{link}">Open the Data page</a></p>' if link else "")
    )
    return _send_alert_email(from_email, to_emails, subject, body, html_body=html_body, cc_emails=cc_emails)


def update_fortress_alert_delivery(
    change_run_id: str,
    *,
    email_sent: bool,
    email_error: str | None = None,
) -> None:
    """Keep the shared alert bell's delivery status aligned with Fortress."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE alerts SET email_sent = ?, email_error = ? WHERE fortress_change_run_id = ?",
            [email_sent, email_error, change_run_id],
        )
    finally:
        conn.close()


def delete_fortress_alert_records(change_run_ids: list[str]) -> int:
    """Remove the bell's copies of Fortress alerts (used when the results of a scan are deleted); returns how many rows went."""
    ids = [str(i) for i in change_run_ids if i]
    if not ids:
        return 0
    conn = _connect()
    try:
        before = conn.execute("SELECT COUNT(*) FROM alerts WHERE fortress_change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", [ids]).fetchone()[0]
        conn.execute("DELETE FROM alerts WHERE fortress_change_run_id IN (SELECT UNNEST(?::VARCHAR[]))", [ids])
        return int(before)
    finally:
        conn.close()


def _build_filters(
    location_id: Optional[int],
    start_date: Optional[str],
    end_date: Optional[str],
    min_percent: Optional[float],
    unread_only: bool,
    kind: Optional[str] = None,
) -> tuple[str, list]:
    """Shared WHERE-clause builder for /list and /count so their filters can never drift apart."""
    # Historical mosaic change_detection rows are annotations, not live
    # Fortress alerts. Keep the notification surface limited to Fortress.
    # Keep the bell/list/count consistent with the worker's hard alert floor.
    # Older rows may exist from before the floor was introduced, so filtering
    # here prevents those rows from resurfacing without rewriting history.
    clauses: list[str] = [f"((source = 'fortress' AND COALESCE(changed_area_sq_m, 0) >= ?) OR source IN ('{OSM_CHANGE_SOURCE}', '{AIRCRAFT_SOURCE}', '{NIGHTLIGHT_SOURCE}'))"]
    params: list = [MIN_ALERT_AREA_SQ_M]
    if location_id is not None:
        clauses.append("location_id = ?")
        params.append(location_id)
    # Border-corridor alerts ("Border scan · <operation> · <block>") are kept apart from the alerts of monitored places.
    if kind == "border":
        clauses.append("location_name LIKE 'Border scan%'")
    elif kind == "places":
        clauses.append("COALESCE(location_name, '') NOT LIKE 'Border scan%' AND source <> 'osm_change'")
    elif kind == "osm":
        clauses.append("source = 'osm_change'")
    elif kind == "aircraft":
        clauses.append("source = 'aircraft'")
    elif kind == "nightlight":
        clauses.append("source = 'nightlight'")
    elif kind == "not_nightlight":
        clauses.append("source <> 'nightlight'")
    if start_date:
        clauses.append("after_date >= ?")
        params.append(start_date)
    if end_date:
        clauses.append("after_date <= ?")
        params.append(end_date)
    if min_percent is not None:
        clauses.append("changed_area_percent >= ?")
        params.append(min_percent)
    per_user = _scope.per_user_read_state()
    if unread_only:
        if per_user is None:
            clauses.append("is_read = false")
        else:
            read = sorted(int(i) for i in per_user[0].read_ids(per_user[1]) if str(i).lstrip("-").isdigit())
            if read:
                clauses.append(f"alert_id NOT IN ({','.join('?' for _ in read)})")
                params.extend(read)
    # Region scope: pushed into the SQL (never post-filtered after paging, so pages and counts cannot leak).
    scope_sql, scope_ids = _scope.sql_location_filter("location_id")
    if scope_sql:
        clauses.append(scope_sql[len(" AND "):])
        params.extend(scope_ids)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def _safe_filename_part(text: str) -> str:
    """Collapse anything not alphanumeric/dash/underscore, for a zip filename
    built from a region name a user typed into the ingest pipeline (so it can
    contain spaces, slashes, punctuation)."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip()).strip("_") or "region"


def _alert_change_area_geojson(conn: duckdb.DuckDBPyConnection, change_id: int) -> Optional[dict]:
    """Build the change-area GeoJSON straight from `feature_shapes` -- the
    geometry is already stored in this DB (see ensure_schema.py's `geom`
    column), so this needs no NAS fetch and can't disagree with the polygon
    the change-detection run itself produced. Returns None (not raised) on any
    failure -- the spatial extension being unavailable, or a run with no shapes
    yet -- since this is one best-effort piece of the export, not the whole of
    it (mirrors cd-outputs-client.ts's own "each piece is independent" note)."""
    try:
        conn.execute("INSTALL spatial; LOAD spatial;")
        rows = conn.execute(
            "SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM feature_shapes "
            "WHERE change_id = ? AND geom IS NOT NULL",
            [change_id],
        ).fetchall()
    except Exception:
        logger.exception("Could not build change-area GeoJSON for change_id=%s", change_id)
        return None
    features = []
    for feature_class, area_sq_m, geom_json in rows:
        if not geom_json:
            continue
        try:
            geometry = json.loads(geom_json)
        except (TypeError, ValueError):
            continue
        features.append({
            "type": "Feature",
            "properties": {"feature_class": feature_class, "area_sq_m": area_sq_m},
            "geometry": geometry,
        })
    if not features:
        return None
    return {"type": "FeatureCollection", "features": features}


def _mosaic_png_and_worldfile(
    conn: duckdb.DuckDBPyConnection, location_id: int, mosaic_no: Optional[int]
) -> Optional[dict]:
    """One before/after mosaic as a plain PNG + its world file (.pgw) --
    mirrors assistant_outputs.py's `images/` folder (`_past.png`/`_present.png`
    + matching `.pgw`) so an alerts export reads the same way a live AI
    Assistant run's "Download all" does. Best-effort: None when there's no
    matching mosaic row, the raster runtime isn't installed, or the NAS fetch
    fails -- any one missing piece shouldn't fail the rest of the export."""
    if mosaic_no is None:
        return None
    try:
        row = conn.execute(
            "SELECT mosaic_id FROM mosaics WHERE location_id = ? AND mosaic_no = ?",
            [location_id, mosaic_no],
        ).fetchone()
        if row is None:
            return None
        from geoint.modules.imagery.mosaics.builder import ensure_cog  # same DuckDB file; see module docstring

        import numpy as np
        import rasterio
        from PIL import Image

        with rasterio.open(ensure_cog(row[0])) as src:
            transform = src.transform
            rgb = np.moveaxis(src.read()[:3], 0, -1).astype("uint8")
        png_buf = io.BytesIO()
        Image.fromarray(rgb, mode="RGB").save(png_buf, format="PNG")
        return {"png": png_buf.getvalue(), "pgw": _write_world_file(transform)}
    except Exception:
        logger.exception(
            "Could not fetch mosaic imagery for location_id=%s mosaic_no=%s", location_id, mosaic_no
        )
        return None


def _write_world_file(transform: "rasterio.Affine") -> str:  # noqa: F821 - typing only
    """ESRI world-file text (six lines: pixel size, rotation, upper-left pixel
    center) for a rasterio Affine transform -- the standard companion file a
    plain PNG needs to be geo-locatable, matching what
    assistant_outputs.py's `_past.pgw`/`_present.pgw`/`_mask.pgw` are."""
    top_left_x, px_w, rot_x, top_left_y, rot_y, px_h = transform.to_gdal()
    lines = [px_w, rot_y, rot_x, px_h, top_left_x + px_w / 2, top_left_y + px_h / 2]
    return "\n".join(f"{v:.10f}" for v in lines) + "\n"


def _wgs84_prj_wkt() -> str:
    import rasterio

    return rasterio.crs.CRS.from_epsg(4326).to_wkt()


def _alert_change_visuals(
    conn: duckdb.DuckDBPyConnection, location_id: int, after_mosaic_no: Optional[int], change_id: int
) -> Optional[dict]:
    """Rasterize this alert's change-area polygons (`feature_shapes.geom`, WGS84)
    onto the after mosaic's own pixel grid, producing the same black/white mask
    + colored overlay PNG pair a live change-detection run's `change/` folder
    has (see assistant_outputs.py) -- so an alerts-table export looks the same
    as the AI Assistant's, even though this data comes from the bulk NAS-
    ingested `change_detection` table, not a saved per-run mask file. The red
    highlight matches CHANGE_AREA_COLOR/its fill opacity in AssistantPanel.tsx.
    Best-effort: None on any missing piece (no after-mosaic match, raster
    runtime unavailable, or no shapes to rasterize)."""
    if after_mosaic_no is None:
        return None
    try:
        row = conn.execute(
            "SELECT mosaic_id FROM mosaics WHERE location_id = ? AND mosaic_no = ?",
            [location_id, after_mosaic_no],
        ).fetchone()
        if row is None:
            return None
        conn.execute("INSTALL spatial; LOAD spatial;")
        geom_rows = conn.execute(
            "SELECT ST_AsGeoJSON(geom) FROM feature_shapes WHERE change_id = ? AND geom IS NOT NULL",
            [change_id],
        ).fetchall()
        shapes = [json.loads(g) for (g,) in geom_rows if g]
        if not shapes:
            return None

        from geoint.modules.imagery.mosaics.builder import ensure_cog  # same DuckDB file; see module docstring

        import numpy as np
        import rasterio
        from rasterio.features import rasterize
        from PIL import Image

        with rasterio.open(ensure_cog(row[0])) as src:
            transform = src.transform
            height, width = src.height, src.width
            after_rgb = np.moveaxis(src.read()[:3], 0, -1).astype("uint8")

        mask = (
            rasterize(
                [(geom, 1) for geom in shapes],
                out_shape=(height, width),
                transform=transform,
                fill=0,
                dtype="uint8",
            )
            * 255
        )
        mask_buf = io.BytesIO()
        Image.fromarray(mask, mode="L").save(mask_buf, format="PNG")

        # Same red + 0.55 fill opacity as CHANGE_AREA_COLOR in AssistantPanel.tsx.
        alpha = 0.55
        red = np.array([230, 0, 0], dtype="float32")
        selected = mask == 255
        overlay_rgb = after_rgb.copy()
        overlay_rgb[selected] = (
            overlay_rgb[selected].astype("float32") * (1 - alpha) + red * alpha
        ).astype("uint8")
        overlay_buf = io.BytesIO()
        Image.fromarray(overlay_rgb, mode="RGB").save(overlay_buf, format="PNG")

        return {
            "mask_png": mask_buf.getvalue(),
            "overlay_png": overlay_buf.getvalue(),
            "pgw": _write_world_file(transform),
            "prj": _wgs84_prj_wkt(),
        }
    except Exception:
        logger.exception(
            "Could not build change visuals for change_id=%s location_id=%s", change_id, location_id
        )
        return None


def _alert_pixel_stats(
    conn: duckdb.DuckDBPyConnection, location_id: int, after_mosaic_no: Optional[int], change_id: int
) -> Optional[dict]:
    """Total/changed pixel counts and per-pixel area for one alert's change
    mask -- the lightweight subset of what _alert_change_visuals computes (a
    plain rasterize, no PNG encoding), used only for the email's pixel-count
    fields. Best-effort: None on any missing piece, same as the visuals/zip
    helpers above."""
    if after_mosaic_no is None:
        return None
    try:
        row = conn.execute(
            "SELECT mosaic_id FROM mosaics WHERE location_id = ? AND mosaic_no = ?",
            [location_id, after_mosaic_no],
        ).fetchone()
        if row is None:
            return None
        conn.execute("INSTALL spatial; LOAD spatial;")
        geom_rows = conn.execute(
            "SELECT ST_AsGeoJSON(geom) FROM feature_shapes WHERE change_id = ? AND geom IS NOT NULL",
            [change_id],
        ).fetchall()
        shapes = [json.loads(g) for (g,) in geom_rows if g]
        if not shapes:
            return None

        from geoint.modules.imagery.mosaics.builder import ensure_cog  # same DuckDB file; see module docstring

        import rasterio
        from rasterio.features import rasterize

        with rasterio.open(ensure_cog(row[0])) as src:
            transform = src.transform
            height, width = src.height, src.width

        mask = rasterize(
            [(geom, 1) for geom in shapes],
            out_shape=(height, width),
            transform=transform,
            fill=0,
            dtype="uint8",
        )
        _, px_w, _, _, _, px_h = transform.to_gdal()
        return {
            "total_pixels": height * width,
            "changed_pixels": int(mask.sum()),
            "pixel_area_sqm": abs(px_w * px_h),
        }
    except Exception:
        logger.exception(
            "Could not compute pixel stats for change_id=%s location_id=%s", change_id, location_id
        )
        return None


def _alert_shapefile_bundle(conn: duckdb.DuckDBPyConnection, change_id: int) -> list[tuple[str, bytes]]:
    """This alert's change-area shapes as an ESRI Shapefile bundle, via
    DuckDB's spatial GDAL writer (same `COPY ... FORMAT GDAL` idiom as
    conversion.py) -- mirrors assistant_outputs.py's `shapefile/` folder.
    Best-effort: an empty list when there are no shapes or the writer fails."""
    import tempfile

    try:
        conn.execute("INSTALL spatial; LOAD spatial;")
        has_rows = conn.execute(
            "SELECT 1 FROM feature_shapes WHERE change_id = ? AND geom IS NOT NULL LIMIT 1",
            [change_id],
        ).fetchone()
        if not has_rows:
            return []
        with tempfile.TemporaryDirectory(prefix="geoint-alert-export-") as tmp:
            shp_path = Path(tmp) / "change.shp"
            conn.execute(
                "COPY (SELECT feature_class, area_sq_m, geom FROM feature_shapes "
                f"WHERE change_id = {int(change_id)} AND geom IS NOT NULL) "
                f"TO '{shp_path.as_posix()}' WITH (FORMAT GDAL, DRIVER 'ESRI Shapefile')"
            )
            return [
                (path.suffix.lstrip("."), path.read_bytes())
                for path in sorted(Path(tmp).glob("change.*"))
            ]
    except Exception:
        logger.exception("Could not build shapefile bundle for change_id=%s", change_id)
        return []


def _build_alert_export_zip(conn: duckdb.DuckDBPyConnection, alert: "AlertOut") -> tuple[bytes, str]:
    """Build the canonical legacy-alert export.

    Fortress alerts delegate to the shared change-detection writer. Legacy
    alerts are rasterized from the warehouse on demand, but use the same
    portable archive contract:

        <location>_<before>_<after>/images/<id>_{before,after}.{png,pgw}
        <location>_<before>_<after>/change/<id>_{overlay.png,change.*}
        <location>_<before>_<after>/cloud/{before,after,union}/<id>_cloud_*

    Internal masks, summaries, and model-specific filenames are intentionally
    excluded so the browser export and email attachment have the same shape.
    Returns (zip bytes, a filesystem-safe id for the zip's name).
    """
    change_row = conn.execute(
        "SELECT before_mosaic_no, after_mosaic_no FROM change_detection WHERE change_id = ?",
        [alert.change_id],
    ).fetchone()
    before_mosaic_no, after_mosaic_no = change_row if change_row else (None, None)

    geojson = _alert_change_area_geojson(conn, alert.change_id)
    before_img = _mosaic_png_and_worldfile(conn, alert.location_id, before_mosaic_no)
    after_img = _mosaic_png_and_worldfile(conn, alert.location_id, after_mosaic_no)
    visuals = _alert_change_visuals(conn, alert.location_id, after_mosaic_no, alert.change_id)
    shapefile_parts = _alert_shapefile_bundle(conn, alert.change_id)

    clean_id = (
        f"{_safe_filename_part(alert.location_name)}_"
        f"{_safe_filename_part(alert.before_date or 'before')}_"
        f"{_safe_filename_part(alert.after_date or 'after')}"
    )
    archive_root = f"{clean_id}/"

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(archive_root, b"")
        for directory in ("images/", "change/", "cloud/"):
            zf.writestr(f"{archive_root}{directory}", b"")
        if geojson is not None:
            zf.writestr(f"{archive_root}change/{clean_id}_change.geojson", json.dumps(geojson))
        if before_img is not None:
            zf.writestr(f"{archive_root}images/{clean_id}_before.png", before_img["png"])
            zf.writestr(f"{archive_root}images/{clean_id}_before.pgw", before_img["pgw"])
        if after_img is not None:
            zf.writestr(f"{archive_root}images/{clean_id}_after.png", after_img["png"])
            zf.writestr(f"{archive_root}images/{clean_id}_after.pgw", after_img["pgw"])
        if visuals is not None:
            zf.writestr(f"{archive_root}change/{clean_id}_overlay.png", visuals["overlay_png"])
        for ext, data in shapefile_parts:
            zf.writestr(f"{archive_root}change/{clean_id}_change.{ext}", data)

        # Legacy alerts do not retain cloud polygons, but they still use the
        # same stable archive shape as Fortress and Assistant exports. Empty
        # GeoJSON/Shapefile members make downstream automation deterministic.
        from geoint.modules.medium_resolution.reports.geojson_export import _geojson_shapefile_members

        empty_cloud = {"type": "FeatureCollection", "features": []}
        for side in ("before", "after", "union"):
            side_dir = f"{archive_root}cloud/{side}"
            zf.writestr(
                f"{side_dir}/{clean_id}_cloud_{side}.geojson",
                json.dumps(empty_cloud, separators=(",", ":")),
            )
            for ext, data in _geojson_shapefile_members(empty_cloud, f"{clean_id}_cloud_{side}"):
                zf.writestr(f"{side_dir}/{clean_id}_cloud_{side}.{ext}", data)
    return buffer.getvalue(), clean_id


def _recipient_list(value: object) -> list[str]:
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        values = []
    return [str(item).strip() for item in values if str(item).strip()]


def _stored_recipient_groups(raw_value: object) -> tuple[list[str], list[str]]:
    """Read the legacy comma-separated To value or the new To/Cc JSON value."""
    raw = str(raw_value or "").strip()
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            return _recipient_list(payload.get("to")), _recipient_list(payload.get("cc"))
    return _recipient_list(raw), []


def _unique_recipients(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip()
        key = normalized.casefold()
        if normalized and key not in seen:
            seen.add(key)
            result.append(normalized)
    return result


def _effective_alert_recipient_groups(config_row: Optional[tuple]) -> tuple[str, list[str], list[str]]:
    """Resolve configured To/Cc groups while accepting existing To-only rows."""
    from_email = DEFAULT_ALERT_FROM_EMAIL
    to_emails, cc_emails = _stored_recipient_groups(config_row[1] if config_row else "")
    if not to_emails and not cc_emails:
        to_emails = _recipient_list(DEFAULT_ALERT_TO_EMAILS)
    to_emails = _unique_recipients(to_emails)
    cc_emails = [email for email in _unique_recipients(cc_emails) if email.casefold() not in {item.casefold() for item in to_emails}]
    return from_email, to_emails, cc_emails


def _effective_alert_config(config_row: Optional[tuple]) -> tuple[str, list[str]]:
    """The sender is always the authenticated SMTP account (GEOINT_SMTP_USERNAME)
    -- not something to configure per alert. Recipients come from alert_config
    (set via the bell icon's "Configure alert emails" dialog) when set, or
    GEOINT_ALERT_TO_EMAILS as the default while that DB row is still blank; as
    many addresses as needed, comma-separated on either side."""
    from_email, to_emails, cc_emails = _effective_alert_recipient_groups(config_row)
    return from_email, [*to_emails, *cc_emails]


def configured_alert_recipient_groups() -> tuple[list[str], list[str]]:
    """Return the configured To and Cc addresses for automatic alert mail."""
    conn = _connect()
    try:
        row = conn.execute("SELECT from_email, to_emails FROM alert_config WHERE id = 1").fetchone()
        _from_email, to_emails, cc_emails = _effective_alert_recipient_groups(row)
        return to_emails, cc_emails
    finally:
        conn.close()


def configured_alert_recipients() -> list[str]:
    """Return the same recipients used by the Alerts Email Configuration UI.

    Fortress change detection calls this helper instead of maintaining a
    second recipient setting in geoint_master.duckdb. The environment list is
    retained only as the initial fallback until the UI saves recipients.
    """
    conn = _connect()
    try:
        row = conn.execute("SELECT from_email, to_emails FROM alert_config WHERE id = 1").fetchone()
        return _effective_alert_config(row)[1]
    finally:
        conn.close()


def _llm_chat(system_prompt: str, user_prompt: str, timeout: float = 20.0) -> Optional[str]:
    """One best-effort chat-completion call against the configured LLM
    (unset/unreachable/slow all return None so callers fall back to their own
    plain-text template -- see the LLM_BASE_URL module comment)."""
    if not LLM_BASE_URL or not LLM_MODEL_NAME:
        return None
    headers = {"Content-Type": "application/json"}
    if LLM_API_KEY:
        headers["Authorization"] = f"Bearer {LLM_API_KEY}"
    try:
        response = httpx.post(
            f"{LLM_BASE_URL.rstrip('/')}/v1/chat/completions",
            headers=headers,
            json={
                "model": LLM_MODEL_NAME,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.3,
                "max_tokens": 700,
            },
            timeout=timeout,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return content.strip() or None
    except Exception:
        logger.exception("LLM alert-email request failed; falling back to the plain-text template")
        return None


# Only the narrative paragraph is asked of the LLM -- the labeled figures
# below it are always rendered deterministically in Python from real query
# results (_alert_details_block), never trusted to the model, so a number in
# the email can never be an LLM hallucination.
_ALERT_EMAIL_SYSTEM_PROMPT = (
    "You are OSINT's change-detection alert writer. Given raw figures for a "
    "land-change alert (or several), write ONLY a short narrative overview "
    "(1-2 short paragraphs, plain text, no markdown/code fences/HTML) in the "
    "style of a change-detection report: what was analyzed, over what period, "
    "how much changed and as what percentage, and whether that is a notable, "
    "modest, or minor change. Do not list the figures again in a table or "
    "bullet list -- that follows separately -- and do not invent any figure "
    "beyond what is given."
)


def _alert_email_data_block(alerts: list[AlertOut]) -> str:
    lines = []
    for a in alerts:
        lines.append(
            f"- Region: {a.location_name}; Before: {dmy(a.before_date) or 'unknown'}; "
            f"After: {dmy(a.after_date) or 'unknown'}; Total area analyzed: "
            f"{a.total_area_sq_m / 1e6:.2f} km²; Changed area: "
            f"{a.changed_area_sq_m / 1e6:.4f} km²; Percent changed: "
            f"{a.changed_area_percent:.2f}%; Detected at: {dmy_time(a.created_at)}"
        )
    return "\n".join(lines)


def _plain_digest_body(alerts: list[AlertOut], selection_note: str) -> str:
    lines = [f"{len(alerts)} alert(s) matched the {selection_note}:\n"]
    for a in alerts:
        lines.append(
            f"- {a.location_name}: {a.changed_area_percent:.2f}% change "
            f"({dmy(a.before_date) or '?'} → {dmy(a.after_date) or '?'}), "
            f"changed area {a.changed_area_sq_m / 1e6:.4f} km², detected {dmy_time(a.created_at)}"
        )
    return "\n".join(lines) + (
        "\n\nOpen each alert's Export button in the All Alerts panel "
        "for its full report (imagery, change overlay, GeoJSON, shapefile).\n"
    )


def _compose_digest_email(alerts: list[AlertOut], date_range: str, selection_note: str) -> str:
    """Return a deterministic digest table, without assistant-generated prose."""
    return _plain_digest_body(alerts, selection_note)


_SEVERITY_THRESHOLDS = (
    (15.0, "Significant"),
    (5.0, "Notable"),
    (1.0, "Modest"),
)


def _alert_severity(changed_area_percent: float) -> str:
    for threshold, label in _SEVERITY_THRESHOLDS:
        if changed_area_percent >= threshold:
            return label
    return "Minor"


def _alert_email_context(conn: duckdb.DuckDBPyConnection, alert: "AlertOut") -> dict:
    """Every extra field the rich single-alert email format needs beyond what
    the alerts row itself stores: center coordinates, detected/large-feature
    counts, and pixel-level area stats (see _alert_pixel_stats) -- everything
    the "Change Detection Summary" panel (the AI Assistant's own change-
    detection description) shows except cloud-cover figures, which the bulk-
    ingested `change_detection` rows this alert comes from never computed (a
    live change-detection run's cloud detector isn't re-run here -- doing so
    just for an email would cost real GPU time and could disagree with
    whatever the original run actually saw). Best-effort throughout: a
    missing piece just stays None and is omitted from the email rather than
    failing it."""
    ctx: dict = {
        "center_lat": None,
        "center_lon": None,
        "polygon_count": None,
        "features_gt_100_count": None,
        "total_pixels": None,
        "changed_pixels": None,
    }
    try:
        row = conn.execute(
            "SELECT center_lat, center_lon FROM locations WHERE location_id = ?",
            [alert.location_id],
        ).fetchone()
        if row:
            ctx["center_lat"], ctx["center_lon"] = row
    except Exception:
        logger.exception("Could not look up center coordinates for location_id=%s", alert.location_id)

    try:
        counts = conn.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE area_sq_m > 100) "
            "FROM feature_shapes WHERE change_id = ?",
            [alert.change_id],
        ).fetchone()
        if counts:
            ctx["polygon_count"], ctx["features_gt_100_count"] = counts
    except Exception:
        logger.exception("Could not count feature_shapes for change_id=%s", alert.change_id)

    try:
        change_row = conn.execute(
            "SELECT after_mosaic_no FROM change_detection WHERE change_id = ?", [alert.change_id]
        ).fetchone()
        after_mosaic_no = change_row[0] if change_row else None
        pixel_stats = _alert_pixel_stats(conn, alert.location_id, after_mosaic_no, alert.change_id)
        if pixel_stats:
            ctx["total_pixels"] = pixel_stats["total_pixels"]
            ctx["changed_pixels"] = pixel_stats["changed_pixels"]
    except Exception:
        logger.exception("Could not compute pixel stats for change_id=%s", alert.change_id)

    ctx["severity"] = _alert_severity(alert.changed_area_percent)
    return ctx


def _alert_detail_rows(alert: "AlertOut", ctx: dict) -> list[tuple[str, str]]:
    """The label/value pairs shared by both the plain-text and HTML detail
    sections -- one source of truth so the two renderings can never drift."""
    rows: list[tuple[str, str]] = []
    if ctx.get("center_lat") is not None and ctx.get("center_lon") is not None:
        rows.append(("Center", f"{ctx['center_lat']:.4f}°, {ctx['center_lon']:.4f}°"))
    rows.append(("Comparison period", f"{dmy(alert.before_date) or '?'} → {dmy(alert.after_date) or '?'}"))
    rows.append(("Total area analyzed (km²)", f"{alert.total_area_sq_m / 1e6:.3f} km²"))
    if ctx.get("total_pixels") is not None:
        rows.append(("Total area analyzed (px)", f"{ctx['total_pixels']:,} px"))
    rows.append(("Changed area (km²)", f"{alert.changed_area_sq_m / 1e6:.3f} km²"))
    if ctx.get("changed_pixels") is not None:
        rows.append(("Changed area (px)", f"{ctx['changed_pixels']:,} px"))
    if ctx.get("polygon_count") is not None:
        rows.append(("Total features detected", str(ctx["polygon_count"])))
    if ctx.get("features_gt_100_count") is not None:
        rows.append(("Features > 100 m² changed", str(ctx["features_gt_100_count"])))
    rows.append(("Change", f"{alert.changed_area_percent:.2f}%"))
    return rows


def _alert_details_block(alert: "AlertOut", ctx: dict) -> str:
    """Plain-text detail section -- a fixed-width label column so the values
    line up in any monospace mail client, the fallback for HTML-less clients
    (see _compose_single_alert_email's multipart/alternative)."""
    label_width = max(len(label) for label, _ in _alert_detail_rows(alert, ctx)) + 2
    header = f"CHANGE DETECTION · {ctx['severity'].upper()}\n{alert.location_name}"
    body = "\n".join(f"{label:<{label_width}}{value}" for label, value in _alert_detail_rows(alert, ctx))
    return f"{header}\n\n{body}"


_SEVERITY_COLORS = {
    "Minor": "#6b7280",
    "Modest": "#d97706",
    "Notable": "#ea580c",
    "Significant": "#dc2626",
}


def _alert_details_html(alert: "AlertOut", ctx: dict) -> str:
    """HTML detail table -- same rows as _alert_details_block, laid out as a
    proper two-column table (a plain-text email can only ever approximate
    that alignment)."""
    color = _SEVERITY_COLORS.get(ctx["severity"], "#6b7280")
    row_html = "".join(
        f'<tr><td style="padding:6px 20px 6px 0;color:#6b7280;font-size:13px;'
        f'white-space:nowrap;border-bottom:1px solid #e5e7eb;">{_html_escape(label)}</td>'
        f'<td style="padding:6px 0;font-weight:600;font-size:13px;color:#111827;'
        f'border-bottom:1px solid #e5e7eb;">{_html_escape(value)}</td></tr>'
        for label, value in _alert_detail_rows(alert, ctx)
    )
    return (
        '<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        'max-width:480px;">'
        f'<div style="font-size:11px;font-weight:700;letter-spacing:.05em;color:{color};'
        f'text-transform:uppercase;">Change Detection &middot; {_html_escape(ctx["severity"])}</div>'
        f'<div style="font-size:17px;font-weight:600;color:#111827;margin:2px 0 14px;">'
        f'{_html_escape(alert.location_name)}</div>'
        f'<table style="border-collapse:collapse;width:100%;">{row_html}</table>'
        "</div>"
    )


def _compose_single_alert_email(
    alert: "AlertOut", ctx: dict, has_attachment: bool, manual: bool
) -> tuple[str, str]:
    """Return only the deterministic table and ZIP status."""
    attachment_note = "ZIP report attached." if has_attachment else "ZIP report is available from the alert Export action."
    plain_body = f"{_alert_details_block(alert, ctx)}\n\n{attachment_note}"

    html_body = (
        f'<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        f'color:#111827;font-size:14px;line-height:1.5;max-width:560px;">'
        f"{_alert_details_html(alert, ctx)}"
        + f'<p style="color:#6b7280;font-size:13px;">{_html_escape(attachment_note)}</p>'
        + "</div>"
    )
    return plain_body, html_body


def _send_alert_email_core(
    from_email: str,
    to_emails: list[str],
    subject: str,
    body: str,
    html_body: Optional[str] = None,
    attachment: Optional[tuple[str, bytes]] = None,
    cc_emails: Optional[list[str]] = None,
) -> tuple[bool, str]:
    """`html_body`, when given, is sent alongside `body` as a proper
    multipart/alternative (see _compose_single_alert_email) -- a mail client
    that supports it renders the styled table version, anything else falls
    back to the plain-text one. `attachment`, when given, is (filename,
    bytes) -- e.g. the same zip GET /{alert_id}/export produces (see
    _build_alert_export_zip), attached to a single-alert email."""
    to_emails = _unique_recipients(to_emails)
    cc_emails = [email for email in _unique_recipients(cc_emails or []) if email.casefold() not in {item.casefold() for item in to_emails}]
    all_recipients = [*to_emails, *cc_emails]
    if not SMTP_HOST or not from_email or not all_recipients:
        return False, "SMTP host or from/to email address not configured"
    # A zip attachment runs several MB after base64 encoding, which a 10s
    # socket timeout (fine for a plain-text send) can't reliably cover over a
    # relay like Gmail -- 180s gives real headroom for a slow/large upload
    # rather than cutting it close (a live test with a ~2MB zip already took
    # ~25s end to end; a bigger region's imagery, or a slower network, needs
    # more than a bare-minimum margin).
    socket_timeout = 180 if attachment is not None else 10

    if html_body is not None:
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(body, "plain"))
        alt.attach(MIMEText(html_body, "html"))
        content: MIMEText | MIMEMultipart = alt
    else:
        content = MIMEText(body)

    if attachment is not None:
        msg = MIMEMultipart()
        msg.attach(content)
        filename, data = attachment
        part = MIMEApplication(data, Name=filename)
        part["Content-Disposition"] = f'attachment; filename="{filename}"'
        msg.attach(part)
    else:
        msg = content
    msg["Subject"] = subject
    msg["From"] = from_email
    msg["To"] = ", ".join(to_emails)
    if cc_emails:
        msg["Cc"] = ", ".join(cc_emails)
    try:
        # Port 465 is implicit TLS (the connection is encrypted from the first
        # byte) -- a plain SMTP() + starttls() on that port hangs/fails because
        # the server never speaks plaintext SMTP to upgrade. 587/25 use
        # STARTTLS instead (plaintext handshake, then upgrade). Gmail (this
        # deployment's GEOINT_SMTP_HOST) supports both.
        if SMTP_PORT == 465:
            server_cm = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=socket_timeout)
        else:
            server_cm = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=socket_timeout)
        with server_cm as server:
            if SMTP_USE_TLS and SMTP_PORT != 465:
                server.starttls()
            if SMTP_USERNAME and SMTP_PASSWORD:
                server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.sendmail(from_email, all_recipients, msg.as_string())
        return True, ""
    except Exception as e:
        return False, str(e)


def scan_and_alert() -> int:
    """Find change_detection rows with changed area > 0 that have no alert yet,
    create an alert row for each, and best-effort email the configured
    recipients. Returns the number of new alerts created."""
    if not LEGACY_CORE_ALERTS_ENABLED:
        return 0
    core = _connect_core(read_only=True)
    projection = _connect()
    try:
        seen_change_ids = {
            int(row[0])
            for row in projection.execute(
                "SELECT change_id FROM alerts WHERE source = 'core' AND change_id IS NOT NULL"
            ).fetchall()
        }
        candidates = core.execute("""
            WITH changes AS (
                SELECT
                    cd.change_id,
                    cd.location_id,
                    cd.before_mosaic_no,
                    cd.after_mosaic_no,
                    COALESCE(SUM(fs.area_sq_m), 0) AS changed_area_sq_m
                FROM change_detection cd
                LEFT JOIN feature_shapes fs ON fs.change_id = cd.change_id
                GROUP BY cd.change_id, cd.location_id, cd.before_mosaic_no, cd.after_mosaic_no
                HAVING COALESCE(SUM(fs.area_sq_m), 0) >= ?
            )
            SELECT
                c.change_id,
                c.location_id,
                l.location_name,
                mb.acquisition_date AS before_date,
                ma.acquisition_date AS after_date,
                c.changed_area_sq_m
            FROM changes c
            
            JOIN locations l ON l.location_id = c.location_id
            LEFT JOIN mosaics mb ON mb.location_id = c.location_id AND mb.mosaic_no = c.before_mosaic_no
            LEFT JOIN mosaics ma ON ma.location_id = c.location_id AND ma.mosaic_no = c.after_mosaic_no
            ORDER BY c.change_id
        """, [MIN_ALERT_AREA_SQ_M]).fetchall()
        candidates = [row for row in candidates if int(row[0]) not in seen_change_ids]

        if not candidates:
            return 0

        config_row = projection.execute("SELECT from_email, to_emails FROM alert_config WHERE id = 1").fetchone()
        from_email, to_emails, cc_emails = _effective_alert_recipient_groups(config_row)

        # Cache each location's constant total area (see trend_analysis.py's
        # identical reasoning: individual mosaic captures can be partial, so use
        # the largest total_area_sq_m ever recorded for the location).
        total_area_cache: dict[int, float] = {}

        created = 0
        for change_id, location_id, location_name, before_date, after_date, changed_area_sq_m in candidates:
            if location_id not in total_area_cache:
                total_area_cache[location_id] = core.execute(
                    "SELECT MAX(total_area_sq_m) FROM mosaics WHERE location_id = ?",
                    [location_id],
                ).fetchone()[0] or 0.0
            total_area_sq_m = total_area_cache[location_id]
            changed_area_percent = (
                (changed_area_sq_m / total_area_sq_m * 100) if total_area_sq_m > 0 else 0.0
            )

            # Inserted (email_sent defaulted false) before composing/sending so
            # the email body -- and its zip attachment -- can use the real
            # alert_id/created_at, the same way export_alert's zip does. The
            # row is then updated in place with the actual send outcome.
            alert_id, created_at = projection.execute(
                """
                INSERT INTO alerts (
                    change_id, location_id, location_name, before_date, after_date,
                    total_area_sq_m, changed_area_sq_m, changed_area_percent,
                    email_sent, email_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, false, NULL)
                RETURNING alert_id, created_at
                """,
                [
                    change_id, location_id, location_name, before_date, after_date,
                    total_area_sq_m, changed_area_sq_m, changed_area_percent,
                ],
            ).fetchone()

            alert = AlertOut(
                alert_id=alert_id,
                change_id=change_id,
                location_id=location_id,
                location_name=location_name,
                before_date=str(before_date) if before_date is not None else None,
                after_date=str(after_date) if after_date is not None else None,
                total_area_sq_m=total_area_sq_m,
                changed_area_sq_m=changed_area_sq_m,
                changed_area_percent=changed_area_percent,
                created_at=str(created_at),
                is_read=False,
                email_sent=False,
                email_error=None,
            )
            ctx = _alert_email_context(core, alert)
            attachment: Optional[tuple[str, bytes]] = None
            try:
                zip_bytes, clean_id = _build_alert_export_zip(core, alert)
                attachment = (f"{clean_id}.zip", zip_bytes)
            except Exception:
                logger.exception("Could not build export zip for alert_id=%s", alert_id)

            subject = f"[OSINT Alert] Change detected in {location_name}"
            body, html_body = _compose_single_alert_email(
                alert, ctx, has_attachment=attachment is not None, manual=False
            )
            email_sent, email_error = _send_alert_email(
                from_email, to_emails, subject, body, html_body=html_body, attachment=attachment, cc_emails=cc_emails
            )

            projection.execute(
                "UPDATE alerts SET email_sent = ?, email_error = ? WHERE alert_id = ?",
                [email_sent, email_error or None, alert_id],
            )
            created += 1

        projection.commit()
        return created
    finally:
        projection.close()
        core.close()


def _send_alert_email(from_email: str, to_emails: list[str], subject: str, body: str, html_body: Optional[str] = None, attachment: Optional[tuple[str, bytes]] = None,
                      cc_emails: Optional[list[str]] = None, kind: str = "imagery") -> tuple[bool, str]:
    """Send to the configured recipients, then to each confirmed personal subscriber of this kind of alert, one mail each (never a shared To line). The result is the configured
    recipients' result; with none configured it is whether a personal mail went out."""
    ok, err = _send_alert_email_core(from_email, to_emails, subject, body, html_body=html_body, attachment=attachment, cc_emails=cc_emails)
    try:
        from geoint.modules.medium_resolution.alerts import subscribers

        extra = subscribers.emails_for(kind)
    except Exception:  # noqa: BLE001 - personal mail must never break the alert itself
        logger.exception("could not read the personal alert subscribers")
        extra = []
    sent_personal = 0
    for address in extra:
        try:
            if _send_alert_email_core(from_email, [address], subject, body, html_body=html_body, attachment=attachment)[0]:
                sent_personal += 1
        except Exception:  # noqa: BLE001
            logger.exception("personal alert mail failed")
    if not ok and sent_personal and not _unique_recipients([*to_emails, *(cc_emails or [])]):
        return True, ""
    return ok, err


def send_personal_code(address: str, code: str) -> bool:
    """The confirmation code of a personal alert address, to that address only."""
    conn = _connect()
    try:
        row = conn.execute("SELECT from_email FROM alert_config WHERE id = 1").fetchone()
    finally:
        conn.close()
    from_email = (row[0] if row else "") or ""
    body = f"Your GeoInt alert e-mail confirmation code is {code}.\n\nIt is valid for 15 minutes. If you did not ask for alert e-mails, ignore this message: nothing is sent to this address until the code is entered.\n"
    return _send_alert_email_core(from_email, [address], "Your GeoInt alert e-mail confirmation code", body)[0]


async def alert_scan_loop() -> None:
    """Background task (started once from main.py's startup event): periodically
    scans for new qualifying change_detection rows and alerts on them."""
    import asyncio

    while True:
        try:
            from geoint.sdk import monitoring

            if not monitoring.registered() or not await asyncio.to_thread(monitoring.get().runtime_enabled):
                await asyncio.sleep(SCAN_INTERVAL_SECONDS)       # automatic scan is off: nothing to poll
                continue
            # Projection/catalog work opens DuckDB and can scan many existing
            # rows. Keep it off the FastAPI event loop so health checks and
            # alert deep links remain responsive during production bootstrap.
            copied = await asyncio.to_thread(sync_core_alerts_to_projection)
            if copied:
                logger.info("Alert projection copied %s legacy core alert(s).", copied)
            mirrored = await asyncio.to_thread(monitoring.get().sync_alerts_projection)
            if mirrored:
                logger.info("Alert compatibility sync mirrored %s Fortress alert(s).", mirrored)
            created = await asyncio.to_thread(scan_and_alert)
            if created:
                logger.info(f"Alert scan created {created} new alert(s).")
        except Exception:
            logger.exception("Alert scan failed")
        await asyncio.sleep(SCAN_INTERVAL_SECONDS)
