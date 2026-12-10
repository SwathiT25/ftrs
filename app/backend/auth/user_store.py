"""Postgres-backed store for application user accounts.

Follows the same shape as ``news_backend/services/session_store.py``: a
module-private ThreadedConnectionPool built lazily under a lock, one
connection borrowed per method, parameterised SQL only, and ``ValueError``
(never ``HTTPException``) raised for anything the caller got wrong - the
router layer owns the HTTP translation.

Accounts live in the same database as the news conversation history
(``NEWS_PG_*``), but in their own small pool: auth availability should not
depend on the chat-history pool having a free connection, and vice versa.

Every method is synchronous and blocking. Callers in async handlers must wrap
them in ``await asyncio.to_thread(...)``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool
from psycopg2 import errors as pg_errors

from app.config import AUTH, NEWS_PG

from .security import generate_otp, hash_password, validate_password_strength, verify_password

logger = logging.getLogger(__name__)

ROLES = ("admin", "user")
MAX_USERNAME_CHARS = 64
MAX_FULL_NAME_CHARS = 200

# Columns safe to project outward. password_hash is deliberately absent - only
# get_by_username() selects it, and only login calls that.
_PUBLIC_COLUMNS = "id, username, full_name, email, phone, role, is_active, created_at, updated_at"

MAX_EMAIL_CHARS = 255

# Forgot-password OTPs: how long a code is live, how many wrong guesses it
# tolerates before it's dead regardless of expiry, and the minimum gap
# between two codes for the same user (so a client can't just keep hitting
# forgot-password to re-roll a code they're trying to brute-force, and so a
# mail server can't be hammered by repeated requests).
OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN_SECONDS = 60

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "news_backend"
    / "migrations"
    / "app_users.sql"
)
_SCHEMA_RBAC_PATH = (
    Path(__file__).resolve().parents[1]
    / "news_backend"
    / "migrations"
    / "adsb_rbac_audit.sql"
)
_schema_lock = threading.Lock()
_schema_applied = False


class DuplicateUsernameError(ValueError):
    """Raised when a username is already taken.

    A subclass rather than a plain ValueError so the router can branch on the
    type instead of pattern-matching an error message.
    """


# --------------------------------------------------------------------------- #
# Pool + schema
# --------------------------------------------------------------------------- #

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock: threading.Lock | None = None


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Lazily initialise a per-process pool for the user table.

    get_current_user() (auth/deps.py) borrows one connection here on EVERY
    authenticated request platform-wide to re-read the account, so this pool
    sees one concurrent checkout per in-flight request, not per user. Raised
    from 4 to 10 after the live-user-tracking dashboard's polling pattern
    (several concurrent authenticated GETs per tick, occasionally doubled by
    React's dev-mode double-invoke) started exhausting a 4-connection pool
    outright (`psycopg2.pool.PoolError: connection pool exhausted`, surfaced
    to the client as a bare 500) -- the original sizing assumed one lookup
    per request arrived roughly serially, which no longer holds now that an
    admin dashboard fans out several authenticated requests at once.

    ``minconn`` matches ``maxconn`` here too, and it is a latency fix rather
    than a capacity one. psycopg2 only keeps a returned connection when fewer
    than ``minconn`` are already idle -- every other one it *closes*. At
    ``minconn=2`` (paired with ``maxconn=10``) most releases above 2 idle
    connections would throw the connection away, so a burst of authenticated
    requests would spend most of its time opening fresh TCP+TLS sessions to a
    remote database rather than querying -- the exact failure mode the
    ``minconn=1, maxconn=4`` sizing this replaced already had (see
    ``_acquire()`` below). Keeping the two equal at the new, higher ceiling
    gets the extra capacity without reintroducing that bug.
    """
    global _pool, _pool_lock
    if _pool is None:
        if _pool_lock is None:
            _pool_lock = threading.Lock()
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=10, maxconn=10, **NEWS_PG.as_dsn_kwargs()
                )
    return _pool


def _safe_rollback(conn) -> None:
    """Roll back, tolerating a connection the remote server already dropped.

    A connection idle-disconnected by the DB server (or a network blip)
    raises ``psycopg2.InterfaceError: connection already closed`` from the
    very first operation attempted on it -- including this rollback, called
    from an ``except`` block that is already handling that same error. Left
    unguarded, that second exception replaces the original one and the real
    failure is never logged."""
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 - the connection is unusable either way
        pass


# How long _acquire will wait for a free connection before giving up, and how
# often it re-checks. Every query in this module is a single indexed lookup, so
# a borrowed connection is normally back within a millisecond or two; a wait
# this long means the database itself is in trouble.
_ACQUIRE_TIMEOUT_SECONDS = 5.0
_ACQUIRE_POLL_SECONDS = 0.005


def _acquire(pool: psycopg2.pool.ThreadedConnectionPool):
    """Borrow a connection, waiting briefly rather than failing outright.

    ``pool.getconn()`` raises ``PoolError`` the instant all connections are
    checked out rather than waiting, which used to surface to callers as a
    401 indistinguishable from a bad token (see ``auth/deps.py``'s
    ``_platform_user`` / ``socialmon_backend/dependencies.py``, which now both
    treat a lookup failure here as 503, not "not authenticated"). Waiting up
    to 5s here instead means a brief burst of concurrent requests (e.g. a
    dashboard fanning out several authenticated calls at once) queues rather
    than fails outright.
    """
    deadline = time.monotonic() + _ACQUIRE_TIMEOUT_SECONDS
    while True:
        try:
            conn = pool.getconn()
        except psycopg2.pool.PoolError:
            if time.monotonic() >= deadline:
                logger.warning(
                    "auth connection pool exhausted for %.1fs; giving up",
                    _ACQUIRE_TIMEOUT_SECONDS,
                )
                raise
            time.sleep(_ACQUIRE_POLL_SECONDS)
            continue
        if _alive(conn):
            return conn
        # Dead (the server or a relay closed it while it sat idle): discard it so the pool opens a fresh one, and try again.
        logger.info("auth pool: discarded a connection the server had closed")
        pool.putconn(conn, close=True)
        if time.monotonic() >= deadline:
            raise psycopg2.OperationalError("auth database unreachable: every pooled connection was closed")


def _alive(conn) -> bool:
    """Is this pooled connection still usable? One round trip (SELECT 1), then back to idle.

    Pooled connections sit idle for hours. Anything in between can close them silently: the app's `links` relay ends a TCP
    session after 24 h without traffic, a DB restart, a network blip. psycopg2 only notices on the next query, so without
    this check the login endpoint returned 500 ("server closed the connection unexpectedly") once per dead connection --
    up to 10 failed sign-ins in a row (seen on Chaisvr 07/12 after 37 h up) before the pool had replaced them all."""
    if conn.closed:
        return False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        conn.rollback()
        return True
    except Exception:  # noqa: BLE001 - any failure here means "do not hand this one out"
        return False


def _release(pool: psycopg2.pool.ThreadedConnectionPool, conn) -> None:
    """Return a connection to the pool -- or discard it, if it is broken.

    ``pool.putconn(conn)`` alone recycles whatever it is handed, dead or not.
    A connection the server dropped (idle timeout, restart, network blip)
    stays broken forever; putting it back anyway means the *next* request
    that draws it fails the exact same way, and the one after that, until
    every connection in the pool has been poisoned -- which is what turns a
    single overnight network blip into a login endpoint that 500s for
    everyone until the process is restarted. Closing it here instead tells
    the pool to open a fresh replacement next time one is needed."""
    try:
        broken = conn.closed
    except Exception:
        broken = True
    pool.putconn(conn, close=bool(broken))


def ensure_user_schema() -> None:
    """Apply the idempotent app_users and adsb_rbac_audit migrations once per process."""
    global _schema_applied
    if _schema_applied:
        return
    with _schema_lock:
        if _schema_applied:
            return
        migration = _SCHEMA_PATH.read_text(encoding="utf-8")
        migration_rbac = _SCHEMA_RBAC_PATH.read_text(encoding="utf-8")
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor() as cur:
                cur.execute(migration)
                cur.execute(migration_rbac)
            conn.commit()
            _schema_applied = True
            logger.info("app_users & adsb_rbac_audit schemas ready")
        except Exception:
            _safe_rollback(conn)
            logger.exception("app_users / adsb_rbac_audit schema migration failed")
            raise
        finally:
            _release(pool, conn)

        try:
            ingest_flight_users()
        except Exception:
            logger.warning("Flight user ingestion error", exc_info=True)


def _fortress_pg_dsn_kwargs() -> dict | None:
    """Connection kwargs for the separate ADS-B database (fortress_ntxx_db), or
    None if it isn't configured.

    This bridge (flight-user ingestion, and the adsb_alerts branch of
    approve_change_request/toggle_change_request_alerts below) is best-effort
    and optional -- every caller already tolerates it being unavailable. So
    unlike the rest of this codebase's "no production defaults, ConfigError at
    the point of use" convention, a missing ``FORTRESS_DB_PASSWORD`` here
    degrades this one bridge rather than crashing the whole backend: there is
    no safe password to guess, and guessing one (the previous code fell back
    to the literal string "postgres") is worse than skipping the feature.
    """
    password = os.environ.get("FORTRESS_DB_PASSWORD")
    if not password:
        logger.warning(
            "FORTRESS_DB_PASSWORD not set; skipping fortress_ntxx_db bridge "
            "(flight-user ingestion / ADS-B alert change-request sync)"
        )
        return None
    return {
        "host": os.environ.get("FORTRESS_PG_HOST", "localhost"),
        "port": int(os.environ.get("FORTRESS_PG_PORT", 5433)),
        "user": os.environ.get("FORTRESS_PG_USER", "postgres"),
        "password": password,
        "dbname": os.environ.get("FORTRESS_PG_DBNAME", "fortress_ntxx_db"),
    }


def _flight_import_may_update_existing() -> bool:
    return os.environ.get("FLIGHT_USER_IMPORT_UPDATE_EXISTING", "false").strip().lower() in {"1", "true", "yes"}


def ingest_flight_users() -> None:
    """Ingest users from the flight tracking database (fortress_ntxx_db) into app_users."""
    dsn_kwargs = _fortress_pg_dsn_kwargs()
    if dsn_kwargs is None:
        return
    try:
        conn_flight = psycopg2.connect(**dsn_kwargs)
        with conn_flight.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur_f:
            cur_f.execute("SELECT * FROM users;")
            flight_users = cur_f.fetchall()
        conn_flight.close()

        if not flight_users:
            return

        pool = _get_pool()
        conn_news = _acquire(pool)
        try:
            with conn_news.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur_n:
                for u in flight_users:
                    email_or_user = (u.get("email") or "").strip().lower()
                    if not email_or_user:
                        continue
                    full_name = u.get("full_name") or ""
                    role = u.get("role") if u.get("role") in ("admin", "user") else "user"
                    is_active = bool(u.get("is_active", True))
                    raw_hash = u.get("password_hash") or ""
                    raw_salt = u.get("salt") or ""

                    formatted_hash = f"pbkdf2_sha256$100000${raw_salt}${raw_hash}" if (raw_hash and raw_salt) else ""

                    if "@" in email_or_user:
                        username = email_or_user
                        email = email_or_user
                        short_user = email_or_user.split("@")[0]
                    else:
                        username = email_or_user
                        email = ""
                        short_user = None

                    cur_n.execute(
                        "SELECT id, username, email FROM app_users "
                        "WHERE username = %s OR (email <> '' AND lower(email) = %s)",
                        (username, email_or_user),
                    )
                    existing = cur_n.fetchone()

                    if existing:
                        # Never let another database overwrite a platform account's password hash, role or active
                        # flag by default: a credential/role/status change must be an explicit decision. Opt in with
                        # FLIGHT_USER_IMPORT_UPDATE_EXISTING=true (and nothing else matches accounts by e-mail).
                        if formatted_hash and _flight_import_may_update_existing():
                            cur_n.execute(
                                "UPDATE app_users SET password_hash = %s, role = %s, is_active = %s, "
                                "full_name = COALESCE(NULLIF(%s, ''), full_name) WHERE id = %s",
                                (formatted_hash, role, is_active, full_name, existing["id"]),
                            )
                    else:
                        cur_n.execute(
                            "INSERT INTO app_users (username, password_hash, full_name, role, is_active, email) "
                            "VALUES (%s, %s, %s, %s, %s, %s)",
                            (username, formatted_hash, full_name, role, is_active, email),
                        )

                    if short_user and short_user != username and formatted_hash:
                        cur_n.execute("SELECT id FROM app_users WHERE username = %s", (short_user,))
                        if not cur_n.fetchone():
                            cur_n.execute(
                                "INSERT INTO app_users (username, password_hash, full_name, role, is_active, email) "
                                "VALUES (%s, %s, %s, %s, %s, %s)",
                                (short_user, formatted_hash, full_name, role, is_active, email),
                            )
            conn_news.commit()
            logger.info("Ingested %d flight tracking users into app_users", len(flight_users))
        except Exception:
            _safe_rollback(conn_news)
            logger.warning("Failed to ingest flight users into app_users", exc_info=True)
        finally:
            _release(pool, conn_news)
    except Exception:
        logger.warning("Could not connect to flight database fortress_ntxx_db for user ingestion", exc_info=True)


# --------------------------------------------------------------------------- #
# Validation + projection helpers
# --------------------------------------------------------------------------- #


def _normalise_username(username: str) -> str:
    """Strip and lower-case, so the plain UNIQUE constraint is case-insensitive.

    Applied on every write *and* every lookup - if the two ever diverge,
    'Alice' could create a second account alongside 'alice'.
    """
    if not isinstance(username, str) or not username.strip():
        raise ValueError("username must not be blank")
    normalised = username.strip().lower()
    if len(normalised) > MAX_USERNAME_CHARS:
        raise ValueError(f"username must be at most {MAX_USERNAME_CHARS} characters")
    if any(ch.isspace() for ch in normalised):
        raise ValueError("username must not contain spaces")
    return normalised


def _validate_role(role: str) -> str:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    return role


def _validate_full_name(full_name: str) -> str:
    if full_name is None:
        return ""
    if not isinstance(full_name, str):
        raise ValueError("full_name must be a string")
    if len(full_name) > MAX_FULL_NAME_CHARS:
        raise ValueError(f"full_name must be at most {MAX_FULL_NAME_CHARS} characters")
    return full_name.strip()


def _validate_email(email: str) -> str:
    """Blank is allowed here (an update() may deliberately clear it); create()
    is the one caller that rejects a blank result, since every account needs an
    address to be usable as an S2 Grid alert / Report Generator recipient.

    A lightweight shape check only -- this is a contact address for the admin
    who created the account to reach the person or, later, for the platform to
    notify them, not a login credential, so there is no verification flow to
    guard here the way there is for a password.
    """
    if email is None:
        return ""
    if not isinstance(email, str):
        raise ValueError("email must be a string")
    cleaned = email.strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_EMAIL_CHARS:
        raise ValueError(f"email must be at most {MAX_EMAIL_CHARS} characters")
    if "@" not in cleaned or " " in cleaned or cleaned.startswith("@") or cleaned.endswith("@"):
        raise ValueError("email is not a valid address")
    return cleaned


def _assert_no_identifier_collision(cur, *, username: str | None = None,
                                    email: str | None = None,
                                    exclude_id: int | None = None) -> None:
    """Refuse a username that is another account's email, or an email that is
    another account's username.

    Login (get_by_username) matches ``username OR email``, so such a pair makes
    one login identifier ambiguous: whoever registers first could squat the
    other person's identifier and lock them out of it. Duplicate *emails* are
    left alone (the column is not unique and legacy rows may share one).
    """
    if username:
        cur.execute(
            "SELECT 1 FROM app_users WHERE email <> '' AND lower(email) = %s "
            "AND (%s::bigint IS NULL OR id <> %s) LIMIT 1",
            (username.lower(), exclude_id, exclude_id),
        )
        if cur.fetchone():
            raise DuplicateUsernameError(f"username {username!r} already exists")
    if email:
        cur.execute(
            "SELECT 1 FROM app_users WHERE lower(username) = %s "
            "AND (%s::bigint IS NULL OR id <> %s) LIMIT 1",
            (email.lower(), exclude_id, exclude_id),
        )
        if cur.fetchone():
            raise ValueError("email is already in use as a username")


def _row_to_user(row) -> dict:
    """Project a DB row outward, dropping password_hash and ISO-ing timestamps."""
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "full_name": row["full_name"] or "",
        "email": row["email"] or "",
        "phone": row.get("phone") or "",
        "role": row["role"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"].isoformat() if row["created_at"] else "",
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else "",
    }


# --------------------------------------------------------------------------- #
# Store
# --------------------------------------------------------------------------- #


class UserStore:
    """CRUD over app_users. Raises ValueError; never raises HTTPException."""

    def create(
        self,
        *,
        username: str,
        password: str,
        role: str = "user",
        full_name: str = "",
        email: str = "",
        phone: str = "",
    ) -> dict:
        username = _normalise_username(username)
        role = _validate_role(role)
        full_name = _validate_full_name(full_name)
        email = _validate_email(email)
        if not email:
            raise ValueError("email is required to create an account")
        validate_password_strength(password)
        password_hash = hash_password(password)

        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _assert_no_identifier_collision(cur, username=username, email=email)
                cur.execute(
                    "INSERT INTO app_users "
                    "(username, full_name, email, phone, password_hash, role, is_active) "
                    f"VALUES (%s, %s, %s, %s, %s, %s, true) RETURNING {_PUBLIC_COLUMNS}",
                    (username, full_name, email, phone, password_hash, role),
                )
                row = cur.fetchone()
            conn.commit()
            logger.info("created user %r with role %s", username, role)
            return _row_to_user(row)
        except DuplicateUsernameError:
            _safe_rollback(conn)
            raise
        except ValueError:
            _safe_rollback(conn)
            raise
        except pg_errors.UniqueViolation as exc:
            # Must be caught before the generic handler below, and the
            # rollback is not optional: a connection returned to the pool in a
            # failed transaction poisons the next, unrelated borrower.
            _safe_rollback(conn)
            raise DuplicateUsernameError(
                f"username {username!r} already exists"
            ) from exc
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to create user %r", username)
            raise
        finally:
            _release(pool, conn)

    def list_users(self) -> list[dict]:
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {_PUBLIC_COLUMNS} FROM app_users "
                    "ORDER BY role DESC, username ASC"
                )
                return [_row_to_user(row) for row in cur.fetchall()]
        except Exception:
            logger.exception("failed to list users")
            raise
        finally:
            _release(pool, conn)

    def get_by_id(self, user_id: int) -> dict | None:
        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {_PUBLIC_COLUMNS} FROM app_users WHERE id = %s",
                    (user_id,),
                )
                row = cur.fetchone()
                return _row_to_user(row) if row else None
        except Exception:
            logger.exception("failed to load user id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def get_by_username(self, username: str) -> dict | None:
        """The only method that returns password_hash. Used solely by login.

        Matches by username OR email, case-insensitively either way, so a
        self-registered account (which may only know its own email) and a
        normal username-based account both work at the one login form.
        """
        username = _normalise_username(username)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {_PUBLIC_COLUMNS}, password_hash FROM app_users "
                    "WHERE lower(username) = %s OR (email <> '' AND lower(email) = %s) "
                    "ORDER BY (lower(username) = %s) DESC, id ASC LIMIT 1",
                    (username, username, username),
                )
                row = cur.fetchone()
                if not row:
                    return None
                user = _row_to_user(row)
                user["password_hash"] = row["password_hash"]
                return user
        except Exception:
            logger.exception("failed to load user %r", username)
            raise
        finally:
            _release(pool, conn)

    def get_password_hash(self, user_id: int) -> str | None:
        """password_hash for exactly this account id (no username/email matching)."""
        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT password_hash FROM app_users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                return row["password_hash"] if row else None
        except Exception:
            logger.exception("failed to load password hash for id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def get_by_email(self, email: str) -> dict | None:
        """Look up an account by its on-file email. Case-insensitive.

        A blank query never matches -- most accounts have '' as "no email
        on file" (see app_users.sql), so without this guard an empty string
        would match all of them. email is not unique in the schema (only
        username is), so if more than one account somehow shares an
        address this returns the oldest -- picking *a* consistent answer
        matters more here than which one, since forgot-password's response
        to the caller is identical either way.
        """
        if not isinstance(email, str) or not email.strip():
            raise ValueError("email must not be blank")
        normalised = email.strip().lower()
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    f"SELECT {_PUBLIC_COLUMNS} FROM app_users "
                    "WHERE email <> '' AND lower(email) = %s "
                    "ORDER BY id ASC LIMIT 1",
                    (normalised,),
                )
                row = cur.fetchone()
                return _row_to_user(row) if row else None
        except Exception:
            logger.exception("failed to load user by email")
            raise
        finally:
            _release(pool, conn)

    def update(
        self,
        user_id: int,
        *,
        full_name: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        role: str | None = None,
        is_active: bool | None = None,
    ) -> dict:
        user_id = _as_user_id(user_id)

        assignments: list[str] = []
        params: list = []
        if full_name is not None:
            assignments.append("full_name = %s")
            params.append(_validate_full_name(full_name))
        if email is not None:
            assignments.append("email = %s")
            params.append(_validate_email(email))
        if phone is not None:
            assignments.append("phone = %s")
            params.append(phone.strip() if isinstance(phone, str) else "")
        if role is not None:
            assignments.append("role = %s")
            params.append(_validate_role(role))
        if is_active is not None:
            assignments.append("is_active = %s")
            params.append(bool(is_active))

        if not assignments:
            existing = self.get_by_id(user_id)
            if existing is None:
                raise ValueError(f"no user with id={user_id}")
            return existing

        assignments.append("updated_at = now()")
        params.append(user_id)

        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                if email:
                    _assert_no_identifier_collision(cur, email=params[assignments.index("email = %s")], exclude_id=user_id)
                cur.execute(
                    f"UPDATE app_users SET {', '.join(assignments)} "
                    f"WHERE id = %s RETURNING {_PUBLIC_COLUMNS}",
                    tuple(params),
                )
                row = cur.fetchone()
            if row is None:
                _safe_rollback(conn)
                raise ValueError(f"no user with id={user_id}")
            conn.commit()
            return _row_to_user(row)
        except ValueError:
            raise
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to update user id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def set_password(self, user_id: int, new_password: str) -> None:
        user_id = _as_user_id(user_id)
        validate_password_strength(new_password)
        password_hash = hash_password(new_password)

        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE app_users SET password_hash = %s, updated_at = now() "
                    "WHERE id = %s RETURNING id",
                    (password_hash, user_id),
                )
                row = cur.fetchone()
            if row is None:
                _safe_rollback(conn)
                raise ValueError(f"no user with id={user_id}")
            conn.commit()
            logger.info("password changed for user id=%s", user_id)
        except ValueError:
            raise
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to set password for user id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def create_password_reset_otp(self, user_id: int) -> str | None:
        """Issue a fresh 6-digit reset code for user_id, or None if one was
        already issued within OTP_RESEND_COOLDOWN_SECONDS.

        The caller (forgot_password()) answers the client identically either
        way -- None just means "don't send another email", never a signal
        the client can tell apart from "sent". Only the raw code is ever
        returned; only its PBKDF2 hash (the same primitive password_hash
        uses) is persisted.
        """
        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT created_at FROM password_reset_otps "
                    "WHERE user_id = %s ORDER BY created_at DESC LIMIT 1",
                    (user_id,),
                )
                latest = cur.fetchone()
                if latest is not None:
                    age = datetime.now(timezone.utc) - latest["created_at"]
                    if age < timedelta(seconds=OTP_RESEND_COOLDOWN_SECONDS):
                        conn.commit()
                        return None

                # Only the newest code may ever be live: retire older unused
                # ones so they cannot resurface after this one is consumed.
                cur.execute(
                    "UPDATE password_reset_otps SET used_at = now() "
                    "WHERE user_id = %s AND used_at IS NULL",
                    (user_id,),
                )
                otp = generate_otp()
                expires_at = datetime.now(timezone.utc) + timedelta(minutes=OTP_TTL_MINUTES)
                cur.execute(
                    "INSERT INTO password_reset_otps (user_id, otp_hash, expires_at) "
                    "VALUES (%s, %s, %s)",
                    (user_id, hash_password(otp), expires_at),
                )
            conn.commit()
            logger.info("password reset OTP issued for user id=%s", user_id)
            return otp
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to create password reset OTP for user id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def verify_and_consume_password_reset_otp(self, user_id: int, otp: str) -> bool:
        """Check *otp* against user_id's newest unused, unexpired code.

        A match marks that code used (one-time) and returns True. Anything
        else -- no live code, wrong digits, or a code already at
        OTP_MAX_ATTEMPTS wrong guesses -- returns False without
        distinguishing why, so a caller can't use this to probe which
        failure mode they hit. FOR UPDATE serialises concurrent attempts
        against the same code, the same reasoning session_store.py's row
        locking uses for concurrent turns on one session.
        """
        user_id = _as_user_id(user_id)
        if not isinstance(otp, str) or not otp.strip():
            return False
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, otp_hash, attempts FROM password_reset_otps "
                    "WHERE user_id = %s AND used_at IS NULL AND expires_at > now() "
                    "ORDER BY created_at DESC LIMIT 1 FOR UPDATE",
                    (user_id,),
                )
                row = cur.fetchone()
                if row is None or row["attempts"] >= OTP_MAX_ATTEMPTS:
                    conn.commit()
                    return False
                if not verify_password(otp.strip(), row["otp_hash"]):
                    cur.execute(
                        "UPDATE password_reset_otps SET attempts = attempts + 1 WHERE id = %s",
                        (row["id"],),
                    )
                    conn.commit()
                    return False
                # Single use means every outstanding code for this user, not just
                # the one matched: otherwise the next-older unexpired code
                # becomes "the newest unused" and works after the reset.
                cur.execute(
                    "UPDATE password_reset_otps SET used_at = now() "
                    "WHERE user_id = %s AND used_at IS NULL",
                    (user_id,),
                )
            conn.commit()
            return True
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to verify password reset OTP for user id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def delete(self, user_id: int) -> bool:
        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM app_users WHERE id = %s RETURNING id", (user_id,)
                )
                row = cur.fetchone()
            conn.commit()
            if row is not None:
                logger.info("deleted user id=%s", user_id)
            return row is not None
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to delete user id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def count_active_admins(self, *, excluding_id: int | None = None) -> int:
        """Backs the guard that stops the last admin locking everyone out."""
        sql = "SELECT COUNT(*) AS n FROM app_users WHERE role = 'admin' AND is_active"
        params: tuple = ()
        if excluding_id is not None:
            sql += " AND id <> %s"
            params = (_as_user_id(excluding_id),)

        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                row = cur.fetchone()
                return int(row["n"]) if row else 0
        except Exception:
            logger.exception("failed to count active admins")
            raise
        finally:
            _release(pool, conn)

    def count_users(self) -> int:
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT COUNT(*) AS n FROM app_users")
                row = cur.fetchone()
                return int(row["n"]) if row else 0
        except Exception:
            logger.exception("failed to count users")
            raise
        finally:
            _release(pool, conn)

    # ----------------------------------------------------------------------- #
    # User login & activity audit logs
    # ----------------------------------------------------------------------- #

    def record_login(self, user_id: int, username: str, ip_address: str = "", user_agent: str = "") -> int:
        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "INSERT INTO user_login_logs (user_id, username, ip_address, user_agent, login_at) "
                    "VALUES (%s, %s, %s, %s, now()) RETURNING id",
                    (user_id, username, ip_address or "", user_agent or ""),
                )
                row = cur.fetchone()
            conn.commit()
            return int(row["id"]) if row else 0
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to record login for user_id=%s", user_id)
            return 0
        finally:
            _release(pool, conn)

    def record_logout(self, log_id: int) -> None:
        if not log_id or log_id <= 0:
            return
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE user_login_logs SET logout_at = now(), "
                    "session_duration_seconds = GREATEST(0, ROUND(EXTRACT(EPOCH FROM (now() - login_at)))) "
                    "WHERE id = %s AND logout_at IS NULL",
                    (log_id,),
                )
            conn.commit()
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to record logout for log_id=%s", log_id)
        finally:
            _release(pool, conn)

    def list_user_activity_logs(self, limit: int = 100) -> list[dict]:
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT l.id, l.user_id, l.username, u.full_name, u.email, u.role, u.created_at AS account_created_at, "
                    "l.login_at, l.logout_at, l.session_duration_seconds, l.ip_address, l.user_agent "
                    "FROM user_login_logs l "
                    "LEFT JOIN app_users u ON l.user_id = u.id "
                    "ORDER BY l.login_at DESC LIMIT %s",
                    (limit,),
                )
                rows = cur.fetchall()
                result = []
                for r in rows:
                    result.append({
                        "id": int(r["id"]),
                        "user_id": int(r["user_id"]),
                        "username": r["username"],
                        "full_name": r["full_name"] or "",
                        "email": r["email"] or "",
                        "role": r["role"] or "user",
                        "account_created_at": r["account_created_at"].isoformat() if r["account_created_at"] else "",
                        "login_at": r["login_at"].isoformat() if r["login_at"] else "",
                        "logout_at": r["logout_at"].isoformat() if r["logout_at"] else "",
                        "session_duration_seconds": r["session_duration_seconds"] or 0,
                        "ip_address": r["ip_address"] or "",
                        "user_agent": r["user_agent"] or "",
                    })
                return result
        except Exception:
            logger.exception("failed to list user activity logs")
            return []
        finally:
            _release(pool, conn)

    # ----------------------------------------------------------------------- #
    # Module permissions & change requests
    # ----------------------------------------------------------------------- #

    ALL_MODULE_KEYS = [
        'social-media', 'news-media', 'adsb-data', 'satellite-imagery',
        'night-light-satellite', 'propaganda-detection', 'genai-maritime',
        's2-grid', 'summarizer', 'social-monitor'
    ]

    def get_global_module_settings(self) -> dict[str, bool]:
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT module_key, is_enabled FROM global_module_settings")
                rows = cur.fetchall()
                return {r["module_key"]: bool(r["is_enabled"]) for r in rows}
        except Exception:
            return {}
        finally:
            _release(pool, conn)

    def update_global_module_setting(self, module_key: str, is_enabled: bool) -> dict:
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "INSERT INTO global_module_settings (module_key, is_enabled, updated_at) "
                    "VALUES (%s, %s, now()) "
                    "ON CONFLICT (module_key) DO UPDATE SET is_enabled = EXCLUDED.is_enabled, updated_at = now() "
                    "RETURNING module_key, is_enabled",
                    (module_key, bool(is_enabled)),
                )
                row = cur.fetchone()
            conn.commit()
            return {"module_key": row["module_key"], "is_enabled": bool(row["is_enabled"])}
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            _release(pool, conn)

    def is_user_module_allowed(self, user_id: int, role: str, module_key: str) -> bool:
        """Strict authorization read: missing rows allow, lookup failures raise.

        One SELECT reads both policies from the same database snapshot. Admins
        bypass user restrictions, but remain subject to global module disables.
        """
        if module_key not in self.ALL_MODULE_KEYS:
            return False
        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT g.module_key AS global_module_key, "
                    "g.is_enabled AS globally_enabled, p.user_id AS permission_user_id, "
                    "p.is_enabled AS user_enabled, p.status AS user_status "
                    "FROM (SELECT %s::text AS module_key, %s::bigint AS user_id) AS requested "
                    "LEFT JOIN global_module_settings AS g ON g.module_key = requested.module_key "
                    "LEFT JOIN user_module_permissions AS p "
                    "ON p.module_key = requested.module_key AND p.user_id = requested.user_id",
                    (module_key, user_id),
                )
                row = cur.fetchone()
            if row is None:
                raise RuntimeError("Module permission lookup returned no policy snapshot")
            if row["global_module_key"] is not None and row["globally_enabled"] is not True:
                return False
            if role == "admin" or row["permission_user_id"] is None:
                return True
            return row["user_enabled"] is True and row["user_status"] == "approved"
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            _release(pool, conn)

    def get_user_allowed_modules(self, user_id: int, role: str) -> list[str]:
        """A user with no row in user_module_permissions for a given module is
        allowed by default -- the table only records exceptions/approvals, not
        a full allowlist an admin must populate up front for every account.
        """
        globals_map = self.get_global_module_settings()
        base_modules = [m for m in self.ALL_MODULE_KEYS if globals_map.get(m, True)]

        if role == 'admin':
            return base_modules

        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT module_key, is_enabled, status FROM user_module_permissions WHERE user_id = %s",
                    (user_id,),
                )
                rows = cur.fetchall()

            if not rows:
                return base_modules

            user_perms = {r["module_key"]: (bool(r["is_enabled"]) and r["status"] == "approved") for r in rows}
            allowed = [m for m in base_modules if user_perms.get(m, True)]
            return allowed
        except Exception:
            logger.exception("failed to get user allowed modules for user_id=%s", user_id)
            return base_modules
        finally:
            _release(pool, conn)

    def get_user_module_permissions_status(self, user_id: int) -> list[dict]:
        user_id = _as_user_id(user_id)
        globals_map = self.get_global_module_settings()
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT module_key, is_enabled, status, updated_at FROM user_module_permissions WHERE user_id = %s",
                    (user_id,),
                )
                rows = {r["module_key"]: r for r in cur.fetchall()}

            result = []
            for m in self.ALL_MODULE_KEYS:
                globally_enabled = globals_map.get(m, True)
                if m in rows:
                    r = rows[m]
                    result.append({
                        "module_key": m,
                        "is_enabled": bool(r["is_enabled"]) and globally_enabled,
                        "status": r["status"],
                        "globally_enabled": globally_enabled,
                        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else "",
                    })
                else:
                    result.append({
                        "module_key": m,
                        "is_enabled": globally_enabled,
                        "status": "approved",
                        "globally_enabled": globally_enabled,
                        "updated_at": "",
                    })
            return result
        except Exception:
            logger.exception("failed to get module permissions for user_id=%s", user_id)
            return []
        finally:
            _release(pool, conn)

    def create_change_request(self, user_id: int, request_type: str, payload: dict) -> dict:
        user_id = _as_user_id(user_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "INSERT INTO user_change_requests (user_id, request_type, payload, status) "
                    "VALUES (%s, %s, %s, 'pending') RETURNING id, user_id, request_type, payload, status, created_at",
                    (user_id, request_type, json.dumps(payload)),
                )
                row = cur.fetchone()
            conn.commit()
            return {
                "id": int(row["id"]),
                "user_id": int(row["user_id"]),
                "request_type": row["request_type"],
                "payload": row["payload"],
                "status": row["status"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
            }
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to create change request for user_id=%s", user_id)
            raise
        finally:
            _release(pool, conn)

    def list_change_requests(self, status: str | None = None) -> list[dict]:
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                sql = (
                    "SELECT r.id, r.user_id, u.username, u.full_name, u.email, r.request_type, r.payload, "
                    "r.status, r.admin_notes, r.created_at, r.updated_at "
                    "FROM user_change_requests r "
                    "LEFT JOIN app_users u ON r.user_id = u.id "
                )
                params = []
                if status:
                    sql += "WHERE r.status = %s "
                    params.append(status)
                sql += "ORDER BY r.created_at DESC"
                cur.execute(sql, tuple(params))
                rows = cur.fetchall()
                res = []
                for r in rows:
                    raw_payload = r["payload"]
                    if isinstance(raw_payload, str):
                        try:
                            raw_payload = json.loads(raw_payload)
                        except Exception:
                            raw_payload = {}
                    elif raw_payload is None:
                        raw_payload = {}
                    res.append({
                        "id": int(r["id"]),
                        "user_id": int(r["user_id"]),
                        "username": r["username"] or "",
                        "full_name": r["full_name"] or "",
                        "email": r["email"] or "",
                        "request_type": r["request_type"],
                        "payload": raw_payload,
                        "status": r["status"],
                        "admin_notes": r["admin_notes"] or "",
                        "created_at": r["created_at"].isoformat() if r["created_at"] else "",
                        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else "",
                    })
                return res
        except Exception:
            logger.exception("failed to list change requests")
            return []
        finally:
            _release(pool, conn)

    def approve_change_request(self, request_id: int, admin_notes: str = "") -> dict:
        request_id = int(request_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, user_id, request_type, payload, status FROM user_change_requests WHERE id = %s",
                    (request_id,),
                )
                req = cur.fetchone()
                if not req:
                    raise ValueError(f"no change request with id={request_id}")
                if req["status"] != "pending":
                    raise ValueError(f"request id={request_id} is already {req['status']}")

                user_id = int(req["user_id"])
                req_type = req["request_type"]
                _raw_p = req["payload"]
                if isinstance(_raw_p, str):
                    try:
                        _raw_p = json.loads(_raw_p)
                    except Exception:
                        _raw_p = {}
                payload = _raw_p if isinstance(_raw_p, dict) else {}

                if req_type == "profile_update":
                    full_name = payload.get("full_name")
                    email = payload.get("email")
                    assignments = []
                    params = []
                    if full_name is not None:
                        assignments.append("full_name = %s")
                        params.append(_validate_full_name(full_name))
                    if email is not None:
                        assignments.append("email = %s")
                        params.append(_validate_email(email))
                        if params[-1]:
                            _assert_no_identifier_collision(cur, email=params[-1], exclude_id=user_id)
                    if assignments:
                        assignments.append("updated_at = now()")
                        params.append(user_id)
                        # assignments only ever holds hardcoded column-name
                        # fragments ("full_name = %s" etc.) appended above --
                        # never a raw value, which always goes through the %s
                        # placeholder in params. Same pattern as update() above.
                        update_sql = (
                            f"UPDATE app_users SET {', '.join(assignments)} "
                            "WHERE id = %s"
                        )
                        cur.execute(update_sql, tuple(params))

                elif req_type == "module_access":
                    module_key = payload.get("module_key")
                    desired_enabled = bool(payload.get("enable", True))
                    if module_key:
                        if module_key not in self.ALL_MODULE_KEYS:
                            raise ValueError(f"unknown module_key {module_key!r}")
                        cur.execute(
                            "INSERT INTO user_module_permissions (user_id, module_key, is_enabled, status, updated_at) "
                            "VALUES (%s, %s, %s, 'approved', now()) "
                            "ON CONFLICT (user_id, module_key) DO UPDATE "
                            "SET is_enabled = EXCLUDED.is_enabled, status = 'approved', updated_at = now()",
                            (user_id, module_key, desired_enabled),
                        )

                elif req_type == "adsb_alerts":
                    alert_codes = payload.get("alert_codes") or payload.get("requested_alerts") or payload.get("selected_alerts")
                    if alert_codes is not None and isinstance(alert_codes, list):
                        dsn_kwargs = _fortress_pg_dsn_kwargs()
                        if dsn_kwargs is not None:
                            try:
                                conn_adsb = psycopg2.connect(**dsn_kwargs)
                                with conn_adsb.cursor() as cur_adsb:
                                    cur_adsb.execute(
                                        "UPDATE user_alert_preferences SET selected_alerts = %s, requested_alerts = NULL, updated_at = now() WHERE user_id = %s",
                                        (alert_codes, user_id),
                                    )
                                conn_adsb.commit()
                                conn_adsb.close()
                            except Exception:
                                logger.exception("Failed to update user_alert_preferences in fortress_ntxx_db for user_id=%s", user_id)

                cur.execute(
                    "UPDATE user_change_requests SET status = 'approved', admin_notes = %s, updated_at = now() "
                    "WHERE id = %s RETURNING id, status",
                    (admin_notes, request_id),
                )
                cur.fetchone()
            conn.commit()
            return {"id": request_id, "status": "approved"}
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to approve change request id=%s", request_id)
            raise
        finally:
            _release(pool, conn)

    def reject_change_request(self, request_id: int, admin_notes: str = "") -> dict:
        request_id = int(request_id)
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "UPDATE user_change_requests SET status = 'rejected', admin_notes = %s, updated_at = now() "
                    "WHERE id = %s AND status = 'pending' RETURNING id, status",
                    (admin_notes, request_id),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"request id={request_id} is not pending")
            conn.commit()
            return {"id": request_id, "status": "rejected"}
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to reject change request id=%s", request_id)
            raise
        finally:
            _release(pool, conn)

    def toggle_change_request_alerts(self, request_id: int, enable: bool) -> dict:
        request_id = int(request_id)
        new_status = "approved" if enable else "disabled"
        pool = _get_pool()
        conn = _acquire(pool)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, user_id, request_type, payload, status FROM user_change_requests WHERE id = %s",
                    (request_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"request id={request_id} not found")

                user_id = row["user_id"]
                req_type = row["request_type"]
                _raw_p = row["payload"]
                payload = _raw_p if isinstance(_raw_p, dict) else {}

                if req_type == "adsb_alerts":
                    dsn_kwargs = _fortress_pg_dsn_kwargs()
                    if dsn_kwargs is not None:
                        try:
                            conn_adsb = psycopg2.connect(**dsn_kwargs)
                            with conn_adsb.cursor() as cur_adsb:
                                if enable:
                                    alert_codes = payload.get("alert_codes") or [1, 2, 3, 4, 5]
                                    cur_adsb.execute(
                                        "UPDATE user_alert_preferences SET selected_alerts = %s, email_alerts_approved = true, updated_at = now() WHERE user_id = %s",
                                        (alert_codes, user_id),
                                    )
                                else:
                                    cur_adsb.execute(
                                        "UPDATE user_alert_preferences SET email_alerts_approved = false, sms_alerts_approved = false, updated_at = now() WHERE user_id = %s",
                                        (user_id,),
                                    )
                            conn_adsb.commit()
                            conn_adsb.close()
                        except Exception:
                            logger.exception("Failed to toggle user_alert_preferences in fortress_ntxx_db for user_id=%s", user_id)

                cur.execute(
                    "UPDATE user_change_requests SET status = %s, updated_at = now() WHERE id = %s RETURNING id, status",
                    (new_status, request_id),
                )
                cur.fetchone()
            conn.commit()
            return {"id": request_id, "status": new_status}
        except Exception:
            _safe_rollback(conn)
            logger.exception("failed to toggle change request id=%s", request_id)
            raise
        finally:
            _release(pool, conn)


def _as_user_id(user_id) -> int:
    try:
        parsed = int(user_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("user_id must be an integer") from exc
    if parsed < 1:
        raise ValueError("user_id must be a positive integer")
    return parsed


user_store = UserStore()


# --------------------------------------------------------------------------- #
# Bootstrap
# --------------------------------------------------------------------------- #


_WEAK_BOOTSTRAP_PASSWORDS = frozenset((
    "password", "password1", "password123", "password123!", "admin123", "admin1234",
    "admin@123", "administrator", "changeme", "change_me", "12345678", "123456789",
    "1234567890", "qwerty123", "letmein123", "welcome123", "adminoperator",
    "shreya123", "shreya@123",
))


def _reject_weak_bootstrap_password(password: str, username: str) -> None:
    """The bootstrap admin is the highest-privilege account; refuse an obvious password."""
    lowered = password.strip().lower()
    if lowered in _WEAK_BOOTSTRAP_PASSWORDS or lowered == username.lower() or len(set(lowered)) < 4:
        raise ValueError("AUTH_BOOTSTRAP_ADMIN_PASSWORD is too weak; choose a long random password")


def seed_bootstrap_admin(*, reset_password: bool = False) -> str:
    """Ensure the configured bootstrap admin exists.

    Returns one of ``skipped_unset`` | ``created`` | ``exists`` | ``reset``.

    An existing account is never overwritten unless *reset_password* is set
    (which only the CLI does). Otherwise leaving AUTH_BOOTSTRAP_ADMIN_PASSWORD
    in the environment would silently reset the password on every container
    restart, undoing any rotation done through the UI.

    The password is never logged - only the username and the outcome word.
    """
    if not AUTH.has_bootstrap_admin():
        if user_store.count_users() == 0:
            logger.warning(
                "No users exist and AUTH_BOOTSTRAP_ADMIN_USERNAME / "
                "AUTH_BOOTSTRAP_ADMIN_PASSWORD are unset, so no admin account "
                "can be created and nobody can sign in. Set both in "
                "backend/.env and restart, or run: python -m auth.seed_admin"
            )
        else:
            logger.debug("bootstrap admin env unset; existing accounts present")
        return "skipped_unset"

    username = _normalise_username(AUTH.bootstrap_admin_username)
    password = AUTH.bootstrap_admin_password
    validate_password_strength(password)

    existing = user_store.get_by_username(username)
    if existing is not None and not reset_password:
        logger.info("bootstrap admin %r already exists; leaving it untouched", username)
        return "exists"

    _reject_weak_bootstrap_password(password, username)

    if existing is not None:
        user_store.set_password(int(existing["id"]), password)
        user_store.update(int(existing["id"]), role="admin", is_active=True)
        logger.info("bootstrap admin %r password reset", username)
        return "reset"

    try:
        user_store.create(
            username=username,
            password=password,
            role="admin",
            full_name="Bootstrap Admin",
        )
    except DuplicateUsernameError:
        # Another worker won the race between the lookup above and this
        # insert. That is the desired end state either way.
        logger.info("bootstrap admin %r created concurrently", username)
        return "exists"
    logger.info("bootstrap admin %r created", username)
    return "created"
