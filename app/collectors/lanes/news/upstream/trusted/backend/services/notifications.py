"""
backend/services/notifications.py

Server-side notifications (app.md AD-11). A `dedup_key` unique constraint
means a writer can fire naively and let a repeat be silently dropped --
used by backend/pipeline_logger.py's finish_*() to raise pipeline_failed /
pipeline_partial / keyword_no_match notifications with zero coordination
between concurrent writers.

Portable across SQLite and Postgres (the app DB may be either -- see
backend/database.py) via a plain select-then-insert-and-catch-IntegrityError
pattern, rather than dialect-specific ON CONFLICT syntax.
"""
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.database import SessionLocal
from backend.models import Notification


def emit(
    kind: str,
    severity: str,
    title: str,
    body: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    link_path: Optional[str] = None,
) -> Optional[Notification]:
    """Creates a notification unless one with the same dedup_key
    (f"{kind}:{entity_type}:{entity_id}") already exists. Returns the new
    row, or None if it was a duplicate. Never raises -- callers (chiefly
    pipeline_logger.py, already wrapped in _safe()) must not have a
    notifications-table problem take down run closeout."""
    dedup_key = f"{kind}:{entity_type}:{entity_id}"
    db = SessionLocal()
    try:
        existing = db.scalars(select(Notification).where(Notification.dedup_key == dedup_key)).first()
        if existing:
            return None
        row = Notification(
            dedup_key=dedup_key, kind=kind, severity=severity, title=title, body=body,
            entity_type=entity_type, entity_id=entity_id, link_path=link_path,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            # Race: another thread inserted the same dedup_key between our
            # SELECT and this INSERT. The unique constraint caught it --
            # treat it exactly like the pre-existing-row case above.
            db.rollback()
            return None
        return row
    finally:
        db.close()
