import os
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from sqlalchemy import text
from sqlalchemy.orm import Session


def _jwt_secret_key() -> str:
    """The signing secret, read and validated on use rather than at import.

    Standalone this raised at import time, which is correct for a process that
    serves nothing else. Inside the unified backend ``unified_api`` imports every
    child at process start, so an import-time raise here would stop the social RAG
    and news backends from starting too, and would break the offline test suite,
    which imports ``unified_api`` with no environment configured. A missing secret
    now fails the first ``/api/socialmon`` request that needs a token instead --
    still loudly, still with no fallback secret.
    """
    key = os.getenv("JWT_SECRET_KEY")
    if not key:
        raise RuntimeError(
            "JWT_SECRET_KEY environment variable is not set. Refusing to issue or "
            "verify tokens without it - set it in backend/.env (no hardcoded "
            "fallback secret is provided)."
        )
    return key


# Only symmetric HMAC algorithms are acceptable with a shared secret. An env
# value of "none" (or an asymmetric name) must never reach jwt.decode().
_ALLOWED_JWT_ALGORITHMS = ("HS256", "HS384", "HS512")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
if JWT_ALGORITHM not in _ALLOWED_JWT_ALGORITHMS:
    JWT_ALGORITHM = "HS256"

ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))


def hash_password(password: str) -> str:

    return bcrypt.hashpw(
        password.encode("utf-8"),
        bcrypt.gensalt(),
    ).decode("utf-8")


def verify_password(password: str, hashed_password: str) -> bool:

    return bcrypt.checkpw(
        password.encode("utf-8"),
        hashed_password.encode("utf-8"),
    )


def create_access_token(user_id: int) -> str:

    now = datetime.now(timezone.utc)

    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    }

    return jwt.encode(payload, _jwt_secret_key(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:

    try:

        return jwt.decode(
            token,
            _jwt_secret_key(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )

    except jwt.PyJWTError:

        return None


def authenticate_user(db: Session, email: str, password: str) -> Optional[dict]:
    """
    Returns the user row (as a dict, including hashed_password) on success,
    or None if the email doesn't exist, the account is inactive, or the
    password doesn't match.
    """

    row = db.execute(
        text("""
            SELECT id, email, name, hashed_password, role, is_active, created_at
            FROM users
            WHERE email = :email
        """),
        {"email": email},
    ).mappings().first()

    if not row:
        return None

    if not row["is_active"]:
        return None

    if not verify_password(password, row["hashed_password"]):
        return None

    return dict(row)
