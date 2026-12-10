"""Password hashing and access-token minting/validation.

Deliberately pure: stdlib + PyJWT + ``app.config`` only. No psycopg2, no
FastAPI, no imports from either app. That is what lets ``tests/test_auth.py``
exercise every branch here offline, with no database and no network.

Hashing is stdlib PBKDF2-HMAC-SHA256 rather than bcrypt/argon2 so this feature
adds no pip dependency to a requirements.txt frozen from Python 3.10 and
installed during the Docker build. PyJWT is already pinned (and was previously
unused), so tokens are free too.
"""

from __future__ import annotations

import binascii
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt

from app.config import AUTH

# --------------------------------------------------------------------------- #
# Password hashing
# --------------------------------------------------------------------------- #

PBKDF2_ALGORITHM = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16
PBKDF2_DKLEN = 32

MIN_PASSWORD_CHARS = 8
# Bounds the PBKDF2 input. 200k iterations over an unbounded string is a cheap
# way to burn a worker on the one endpoint that is reachable without a token.
MAX_PASSWORD_CHARS = 128

# Verified against when the username is unknown, so a missing account and a
# wrong password cost the same wall-clock time and login is not a username
# oracle. A fixed constant rather than hash_password() at import time - the
# latter would spend ~100ms of PBKDF2 on every process start.
DUMMY_HASH = (
    "pbkdf2_sha256$200000$"
    "9f1c4b2ad7e85360af23c1d0e47b6a95$"
    "3d6f0b1e8c47a25930fd8b64e1207ac5d9438f6b2e01c7ad5936481fe2b0c7d4"
)


def validate_password_strength(password: str) -> None:
    """Raise ValueError if *password* is unusable.

    Rules are deliberately minimal - a length floor and a "not just spaces"
    check. A character-class matrix pushes operators toward predictable
    mutations of one memorable word without buying much.
    """
    if not isinstance(password, str) or not password.strip():
        raise ValueError("password must not be blank")
    if len(password) < MIN_PASSWORD_CHARS:
        raise ValueError(
            f"password must be at least {MIN_PASSWORD_CHARS} characters"
        )
    if len(password) > MAX_PASSWORD_CHARS:
        raise ValueError(
            f"password must be at most {MAX_PASSWORD_CHARS} characters"
        )


def generate_otp() -> str:
    """Return a random 6-digit numeric one-time code, zero-padded.

    ``secrets.randbelow``, not ``random`` -- this gates a password reset, so
    it needs the same CSPRNG the salts above use, not the Mersenne Twister.
    """
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_password(password: str) -> str:
    """Return ``pbkdf2_sha256$<iterations>$<salt_hex>$<dk_hex>``.

    The algorithm label and iteration count travel with the hash, so the work
    factor can be raised later and old hashes still verify against their own
    stored parameters - no schema change, no forced password reset.
    """
    if not isinstance(password, str):
        raise ValueError("password must be a string")
    salt = secrets.token_bytes(PBKDF2_SALT_BYTES)
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
        dklen=PBKDF2_DKLEN,
    )
    return (
        f"{PBKDF2_ALGORITHM}${PBKDF2_ITERATIONS}"
        f"${salt.hex()}${derived.hex()}"
    )


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check of *password* against a stored hash.

    Returns False - never raises - for any malformed stored value. A corrupt
    row must read as "wrong password", not as a 500 that tells the caller the
    account exists.
    """
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    parts = stored.split("$")
    if len(parts) != 4:
        return False
    algorithm, raw_iterations, salt_hex, expected_hex = parts
    if algorithm != PBKDF2_ALGORITHM:
        return False
    try:
        iterations = int(raw_iterations)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except (ValueError, binascii.Error):
        return False
    if iterations < 1 or not salt or not expected:
        return False
    # Recompute with the *stored* parameters, not the current module defaults,
    # so hashes written under an older work factor still verify.
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)


# --------------------------------------------------------------------------- #
# Access tokens
# --------------------------------------------------------------------------- #

JWT_ALGORITHM = "HS256"
TOKEN_TYPE = "REDACTED"
VALID_ROLES = ("admin", "user")


class TokenError(ValueError):
    """A token that cannot be trusted: bad signature, malformed, wrong shape."""


class TokenExpired(TokenError):
    """A well-formed token whose ``exp`` has passed."""


def create_access_token(*, user_id: int, username: str, role: str) -> tuple[str, int]:
    """Return ``(token, expires_in_seconds)``."""
    if role not in VALID_ROLES:
        raise ValueError(f"role must be one of {VALID_ROLES}, got {role!r}")
    ttl = AUTH.access_token_ttl_seconds
    now = datetime.now(timezone.utc)
    claims = {
        # str() is required: PyJWT 2.x rejects a non-string `sub` during
        # validation. Read it back with int().
        "sub": str(user_id),
        "username": username,
        "role": role,
        "typ": TOKEN_TYPE,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
        # Session identifier for auth/session_store.py's login_sessions table.
        # Deliberately NOT in decode_access_token's required claims below - a
        # token minted before this field existed must keep working exactly as
        # it did, just invisible to session tracking until it expires and is
        # reissued.
        "jti": secrets.token_hex(16),
    }
    token = jwt.encode(claims, AUTH.require_jwt_secret(), algorithm=JWT_ALGORITHM)
    return token, ttl


def decode_access_token(token: str) -> dict:
    """Return the validated claims, or raise TokenExpired / TokenError.

    PyJWT exception types never escape this module, so the rest of the app
    depends on the two errors above rather than on the library.
    """
    if not isinstance(token, str) or not token.strip():
        raise TokenError("empty token")
    try:
        claims = jwt.decode(
            token,
            AUTH.require_jwt_secret(),
            # Pinned explicitly to a single algorithm. Never pass None and
            # never read `alg` from the token header - that is exactly what
            # the alg:none and HS/RS confusion attacks rely on.
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpired("token has expired") from exc
    except jwt.PyJWTError as exc:
        raise TokenError(f"invalid token: {exc}") from exc

    if claims.get("typ") != TOKEN_TYPE:
        raise TokenError("token is not an access token")
    if claims.get("role") not in VALID_ROLES:
        raise TokenError("token carries an unknown role")
    try:
        int(claims["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TokenError("token subject is not a user id") from exc
    return claims
