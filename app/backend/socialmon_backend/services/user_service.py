from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy import text
from sqlalchemy.orm import Session

from socialmon_backend.services.auth_service import hash_password, verify_password


class LastAdminError(Exception):
    """Raised when an update would leave zero active admins."""


class EmailAlreadyExistsError(Exception):
    """Raised when creating a user with an email that's already taken."""


class UserNotFoundError(Exception):
    """Raised when an operation targets a user id that doesn't exist."""


class InvalidPasswordError(Exception):
    """Raised by change_own_password() when current_password doesn't match."""


def list_users(db: Session) -> list[dict]:

    rows = db.execute(
        text("""
            SELECT id, email, name, role, is_active, created_at
            FROM users
            ORDER BY created_at ASC
        """)
    ).mappings()

    return [dict(row) for row in rows]


def create_user(
    db: Session,
    email: str,
    name: str,
    password: str,
    role: str = "user",
) -> dict:

    try:

        row = db.execute(
            text("""
                INSERT INTO users (email, name, hashed_password, role)
                VALUES (:email, :name, :hashed_password, :role)
                RETURNING id, email, name, role, is_active, created_at
            """),
            {
                "email": email,
                "name": name,
                "hashed_password": hash_password(password),
                "role": role,
            },
        ).mappings().first()

        db.commit()

        return dict(row)

    except IntegrityError:

        db.rollback()

        raise EmailAlreadyExistsError(f"A user with email {email} already exists")


def _active_admin_count(db: Session, exclude_user_id: Optional[int] = None) -> int:

    query = "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = TRUE"

    params: dict = {}

    if exclude_user_id is not None:
        query += " AND id != :exclude_id"
        params["exclude_id"] = exclude_user_id

    return db.execute(text(query), params).scalar()


def update_user(
    db: Session,
    user_id: int,
    name: Optional[str] = None,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
) -> dict:
    """
    Partial update of name/role/is_active. Refuses (LastAdminError) a
    role/is_active change that would leave zero active admins.
    """

    current = db.execute(
        text("SELECT id, role, is_active FROM users WHERE id = :id"),
        {"id": user_id},
    ).mappings().first()

    if not current:
        raise UserNotFoundError(f"No user with id {user_id}")

    would_be_role = role if role is not None else current["role"]
    would_be_active = is_active if is_active is not None else current["is_active"]

    was_active_admin = current["role"] == "admin" and current["is_active"]
    would_be_active_admin = would_be_role == "admin" and would_be_active

    if was_active_admin and not would_be_active_admin:

        remaining = _active_admin_count(db, exclude_user_id=user_id)

        if remaining == 0:
            raise LastAdminError("Cannot remove the last active admin")

    set_clauses = ["updated_at = now()"]
    params: dict = {"id": user_id}

    if name is not None:
        set_clauses.append("name = :name")
        params["name"] = name

    if role is not None:
        set_clauses.append("role = :role")
        params["role"] = role

    if is_active is not None:
        set_clauses.append("is_active = :is_active")
        params["is_active"] = is_active

    row = db.execute(
        text(f"""
            UPDATE users
            SET {", ".join(set_clauses)}
            WHERE id = :id
            RETURNING id, email, name, role, is_active, created_at
        """),
        params,
    ).mappings().first()

    db.commit()

    return dict(row)


def reset_password(db: Session, user_id: int, new_password: str) -> None:
    """Admin-initiated password reset (no current-password check)."""

    result = db.execute(
        text("""
            UPDATE users
            SET hashed_password = :hashed_password, updated_at = now()
            WHERE id = :id
        """),
        {
            "hashed_password": hash_password(new_password),
            "id": user_id,
        },
    )

    if result.rowcount == 0:
        db.rollback()
        raise UserNotFoundError(f"No user with id {user_id}")

    db.commit()


def change_own_password(
    db: Session,
    user_id: int,
    current_password: str,
    new_password: str,
) -> None:
    """Self-service password change — requires the correct current password."""

    row = db.execute(
        text("SELECT hashed_password FROM users WHERE id = :id"),
        {"id": user_id},
    ).mappings().first()

    if not row or not verify_password(current_password, row["hashed_password"]):
        raise InvalidPasswordError("Current password is incorrect")

    db.execute(
        text("""
            UPDATE users
            SET hashed_password = :hashed_password, updated_at = now()
            WHERE id = :id
        """),
        {
            "hashed_password": hash_password(new_password),
            "id": user_id,
        },
    )

    db.commit()
