from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy import text
from sqlalchemy.orm import Session


class EmailAlreadyExistsError(Exception):
    """Raised when adding an alert email that's already in the list."""


class AlertEmailNotFoundError(Exception):
    """Raised when an operation targets an alert email id that doesn't exist."""


def list_alert_emails(db: Session) -> list[dict]:

    rows = db.execute(
        text("""
            SELECT id, email, label, is_active, created_at
            FROM alert_emails
            ORDER BY created_at ASC
        """)
    ).mappings()

    return [dict(row) for row in rows]


def list_active_alert_addresses(db: Session) -> list[str]:

    rows = db.execute(
        text("SELECT email FROM alert_emails WHERE is_active = TRUE")
    ).scalars()

    return list(rows)


def create_alert_email(
    db: Session,
    email: str,
    label: Optional[str] = None,
) -> dict:

    try:

        row = db.execute(
            text("""
                INSERT INTO alert_emails (email, label)
                VALUES (:email, :label)
                RETURNING id, email, label, is_active, created_at
            """),
            {"email": email, "label": label},
        ).mappings().first()

        db.commit()

        return dict(row)

    except IntegrityError:

        db.rollback()

        raise EmailAlreadyExistsError(f"{email} is already in the alert list")


def update_alert_email(
    db: Session,
    alert_email_id: int,
    label: Optional[str] = None,
    is_active: Optional[bool] = None,
) -> dict:

    current = db.execute(
        text("SELECT id FROM alert_emails WHERE id = :id"),
        {"id": alert_email_id},
    ).mappings().first()

    if not current:
        raise AlertEmailNotFoundError(f"No alert email with id {alert_email_id}")

    set_clauses = ["updated_at = now()"]
    params: dict = {"id": alert_email_id}

    if label is not None:
        set_clauses.append("label = :label")
        params["label"] = label

    if is_active is not None:
        set_clauses.append("is_active = :is_active")
        params["is_active"] = is_active

    row = db.execute(
        text(f"""
            UPDATE alert_emails
            SET {", ".join(set_clauses)}
            WHERE id = :id
            RETURNING id, email, label, is_active, created_at
        """),
        params,
    ).mappings().first()

    db.commit()

    return dict(row)


def delete_alert_email(db: Session, alert_email_id: int) -> None:

    result = db.execute(
        text("DELETE FROM alert_emails WHERE id = :id"),
        {"id": alert_email_id},
    )

    if result.rowcount == 0:
        db.rollback()
        raise AlertEmailNotFoundError(f"No alert email with id {alert_email_id}")

    db.commit()
