"""Where the SNSF <-> GeoInt person link lives.

* ``SakthiLinks``  — the ``satellite_users`` table in the Sakthi (news) PostgreSQL database, linked by foreign key to SNSF's ``app_users``.
                     Identity (username, e-mail, SNSF role, active flag) is READ from ``app_users`` on every lookup, never copied; the
                     table keeps GeoInt's own profile and approval state. Used when ``GEOINT_SAT_DB_DSN`` is set.
* ``DuckLinks``    — the original ``snsf_links`` table in GeoInt's DuckDB (copies of the identity fields). Used when no Sakthi DSN is set
                     (development without PostgreSQL, tests).

Both answer with the same ``link`` dictionaries, so the sign-in code does not care which one is behind it. GeoInt's roles, sector grants,
sessions and audit stay in DuckDB either way, keyed by the same ``user_id``.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .db import Conn
from .errors import ConfigurationError, NotFound
from .util import iso, parse_iso

logger = logging.getLogger("geoint.access")

_DDL = Path(__file__).parent / "sakthi" / "satellite_users.sql"
BREAKER_SECONDS = 10
LINK_COLUMNS = ("approval", "approved_by", "approved_at", "last_login_at", "last_seen_at", "snsf_active", "updated_at")
_TS_COLUMNS = {"approved_at", "last_login_at", "last_seen_at", "updated_at"}
_PROFILE = ("customer_id", "full_name", "status", "password_changed_at", "must_change_password", "auth_provider", "external_id",
            "attributes_json", "grants_version", "locked_until", "last_login_at", "updated_at", "deleted_at")


class DuckLinks:
    """The DuckDB ``snsf_links`` table (see migrations 0002/0003)."""

    name = "duckdb"
    needs_account_lookup = False

    def ensure_ready(self) -> None: ...

    def get_by_snsf(self, c: Conn, snsf_id: int) -> Optional[dict[str, Any]]:
        return c.one("SELECT * FROM snsf_links WHERE snsf_user_id = ?", (snsf_id,))

    def get_by_user(self, c: Conn, user_id: str) -> Optional[dict[str, Any]]:
        return c.one("SELECT * FROM snsf_links WHERE user_id = ?", (user_id,))

    def get_unbound(self, c: Conn, username: str) -> Optional[dict[str, Any]]:
        return c.one("SELECT * FROM snsf_links WHERE snsf_user_id IS NULL AND snsf_username = ?", (username,))

    def bind(self, c: Conn, user_id: str, snsf_id: int) -> None:
        c.execute("UPDATE snsf_links SET snsf_user_id=? WHERE user_id=?", (snsf_id, user_id))

    def insert_pending(self, c: Conn, user_id: str, identity, customer_id: str, now: str) -> None:
        c.execute("INSERT INTO snsf_links (user_id, snsf_user_id, snsf_username, snsf_email, snsf_full_name, snsf_role_hint, snsf_active,"
                  " approval, origin, last_seen_at, created_at, updated_at) VALUES (?,?,?,?,?,?,1,'pending','login',?,?,?)",
                  (user_id, identity.snsf_user_id, identity.username.lower(), identity.email, identity.full_name, identity.role, now, now, now))

    def refresh(self, c: Conn, user_id: str, identity, now: str) -> None:
        c.execute("UPDATE snsf_links SET snsf_username=?, snsf_email=?, snsf_full_name=?, snsf_role_hint=?, snsf_active=1, last_seen_at=?, updated_at=?"
                  " WHERE user_id=?", (identity.username.lower(), identity.email, identity.full_name, identity.role, now, now, user_id))

    def update(self, c: Conn, user_id: str, **cols: Any) -> None:
        cols = {k: v for k, v in cols.items() if k in LINK_COLUMNS}
        if cols:
            c.execute(f"UPDATE snsf_links SET {', '.join(f'{k}=?' for k in cols)} WHERE user_id=?", (*cols.values(), user_id))

    def username_taken(self, c: Conn, username: str) -> bool:
        return bool(c.one("SELECT 1 AS x FROM snsf_links l JOIN users u ON u.user_id = l.user_id WHERE lower(l.snsf_username) = ? AND u.status <> 'deleted'", (username.lower(),)))

    def preregister(self, c: Conn, user_id: str, username: str, full_name: str, actor: str, now: str, bind_until: str, customer_id: str):
        existing = c.one("SELECT user_id FROM snsf_links WHERE lower(snsf_username) = ?", (username.lower(),))
        if existing:
            c.execute("UPDATE snsf_links SET user_id = ?, snsf_full_name = ?, approval = 'approved', bind_until = ?, "
                      "approved_by = ?, approved_at = ?, updated_at = ? WHERE lower(snsf_username) = ?",
                      (user_id, full_name or None, bind_until, actor, now, now, username.lower()))
        else:
            c.execute("INSERT INTO snsf_links (user_id, snsf_user_id, snsf_username, snsf_full_name, approval, bind_until, origin, approved_by, approved_at,"
                      " created_at, updated_at) VALUES (?,NULL,?,?, 'approved', ?, 'admin', ?, ?, ?, ?)",
                      (user_id, username.lower(), full_name or None, bind_until, actor, now, now, now))
        return None                                            # not bound to an SNSF account yet

    def listing(self, c: Conn, approval: str = "", q: str = "") -> list[dict[str, Any]]:
        where, params = ["u.status <> 'deleted'"], []
        if approval:
            where.append("l.approval = ?")
            params.append(approval)
        if q:
            where.append("(LOWER(l.snsf_username) LIKE ? OR LOWER(COALESCE(l.snsf_full_name,'')) LIKE ? OR LOWER(COALESCE(l.snsf_email,'')) LIKE ?)")
            params += [f"%{q.lower()}%"] * 3
        return c.query("SELECT l.*, u.status AS user_status, u.full_name AS full_name FROM snsf_links l JOIN users u ON u.user_id = l.user_id "
                       f"WHERE {' AND '.join(where)} ORDER BY CASE l.approval WHEN 'pending' THEN 0 ELSE 1 END, l.snsf_username LIMIT 3000")

    def active_linked(self, c: Conn) -> list[dict[str, Any]]:
        return c.query("SELECT * FROM snsf_links WHERE snsf_user_id IS NOT NULL AND snsf_active = 1")

    def push_user(self, c: Conn, user: dict[str, Any]) -> None: ...      # the DuckDB users row IS the profile here

    def accounts(self):
        return None                                              # SNSF's account list comes from SNSF's API in this mode


def _ts(v: Any):
    return parse_iso(v) if isinstance(v, str) and v else None


def _from_ts(v: Any) -> Optional[str]:
    return iso(v) if v is not None else None


class SakthiLinks:
    """The ``satellite_users`` table in the Sakthi PostgreSQL database."""

    name = "sakthi"
    needs_account_lookup = True

    _SELECT = ("SELECT s.user_id, s.snsf_user_id, s.snsf_active, s.approval, s.origin, s.approved_by, s.approved_at, s.last_seen_at,"
               " s.last_login_at, s.created_at, s.updated_at, s.status AS sat_status, s.full_name AS sat_full_name,"
               " a.username AS snsf_username, a.email AS snsf_email, a.full_name AS snsf_full_name, a.role AS snsf_role_hint,"
               " a.is_active AS snsf_live_active"
               " FROM satellite_users s JOIN app_users a ON a.id = s.snsf_user_id")

    def __init__(self, dsn: str):
        if not dsn:
            raise ConfigurationError("GEOINT_SAT_DB_DSN is empty")
        try:
            import psycopg  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise ConfigurationError("psycopg is required for the Sakthi link store") from exc
        self.dsn = dsn
        self._tls = threading.local()
        self._down_until = 0.0

    # ------------------------------------------------------------------ plumbing
    def _connect(self):
        import psycopg
        from psycopg.rows import dict_row
        return psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row, connect_timeout=3,
                               options="-c statement_timeout=5000 -c lock_timeout=3000")

    def _run(self, fn):
        """Run ``fn(connection)`` on this thread's long-lived autocommit connection (opening a connection per statement made a full sync
        of every SNSF account take many seconds). A dropped connection is replaced once and the statement retried."""
        import psycopg
        # Circuit breaker: while the database is down, fail at once instead of making every request wait for a connect timeout (the
        # statements often run while GeoInt's own database is locked, so a slow failure here would stall unrelated requests too).
        if time.monotonic() < self._down_until:
            raise _unavailable(RuntimeError("database unavailable (retrying shortly)")) from None
        last: Optional[Exception] = None
        for _attempt in (1, 2):
            conn = getattr(self._tls, "conn", None)
            try:
                if conn is None or conn.closed:
                    conn = self._tls.conn = self._connect()
                return fn(conn)
            except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
                last = exc
                self._tls.conn = None
                try:
                    if conn is not None:
                        conn.close()
                except Exception:       # noqa: BLE001
                    pass
            except Exception as exc:
                raise _unavailable(exc) from None
        self._down_until = time.monotonic() + BREAKER_SECONDS
        raise _unavailable(last or RuntimeError("database unavailable")) from None

    def _rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        return self._run(lambda conn: [dict(r) for r in conn.execute(sql, params).fetchall()])

    def _exec(self, sql: str, params: tuple = ()) -> int:
        return self._run(lambda conn: conn.execute(sql, params).rowcount)

    @staticmethod
    def _link(row: dict[str, Any]) -> dict[str, Any]:
        out = dict(row)
        for k in ("approved_at", "last_seen_at", "last_login_at", "created_at", "updated_at"):
            out[k] = _from_ts(out.get(k))
        out["snsf_active"] = 1 if out.get("snsf_active") else 0
        out["bind_until"] = None
        out["snsf_username"] = str(out["snsf_username"]).lower()
        return out

    def ensure_ready(self) -> None:
        """The table must exist (created by an administrator with the SQL in sakthi/satellite_users.sql, or here if this role may)."""
        with self._connect() as conn:
            if conn.execute("SELECT to_regclass('satellite_users') AS t").fetchone()["t"] is not None:
                return
            try:
                for stmt in filter(None, (s.strip() for s in _split(_DDL.read_text(encoding="utf-8")))):
                    conn.execute(stmt)
            except Exception as exc:
                raise ConfigurationError(f"the satellite_users table is missing in the Sakthi database and could not be created ({exc}); "
                                         f"run {_DDL} as an administrator") from None

    # ------------------------------------------------------------------ lookups
    def get_by_snsf(self, c: Conn, snsf_id: int) -> Optional[dict[str, Any]]:
        rows = self._rows(self._SELECT + " WHERE s.snsf_user_id = %s", (int(snsf_id),))
        return self._link(rows[0]) if rows else None

    def get_by_user(self, c: Conn, user_id: str) -> Optional[dict[str, Any]]:
        rows = self._rows(self._SELECT + " WHERE s.user_id = %s", (user_id,))
        return self._link(rows[0]) if rows else None

    def get_unbound(self, c: Conn, username: str) -> Optional[dict[str, Any]]:
        return None                                              # every row is tied to an existing SNSF account

    def bind(self, c: Conn, user_id: str, snsf_id: int) -> None:
        raise NotFound("not applicable: Sakthi links are always tied to an SNSF account")

    def username_taken(self, c: Conn, username: str) -> bool:
        return bool(self._rows("SELECT 1 FROM satellite_users s JOIN app_users a ON a.id = s.snsf_user_id WHERE lower(a.username) = %s AND s.status <> 'deleted'", (username.lower(),)))

    def accounts(self):
        """Every SNSF account straight from app_users (credentials are never read)."""
        from .sso import SnsfIdentity
        return [SnsfIdentity(int(r["id"]), str(r["username"]), str(r["email"] or ""), str(r["full_name"] or ""), str(r["role"] or ""), bool(r["is_active"]))
                for r in self._rows("SELECT id, username, full_name, email, role, is_active FROM app_users ORDER BY id")]

    def account_by_username(self, username: str):
        from .sso import SnsfIdentity
        rows = self._rows("SELECT id, username, full_name, email, role, is_active FROM app_users WHERE lower(username) = %s", (username.lower(),))
        if not rows:
            return None
        r = rows[0]
        return SnsfIdentity(int(r["id"]), str(r["username"]), str(r["email"] or ""), str(r["full_name"] or ""), str(r["role"] or ""), bool(r["is_active"]))

    # ------------------------------------------------------------------ writes
    def insert_pending(self, c: Conn, user_id: str, identity, customer_id: str, now: str) -> None:
        self._exec("INSERT INTO satellite_users (user_id, snsf_user_id, customer_id, full_name, status, auth_provider, external_id, attributes_json,"
                   " created_at, updated_at, snsf_active, approval, origin, last_seen_at) VALUES (%s,%s,%s,%s,'invited','snsf',%s,%s::jsonb,%s,%s,TRUE,'pending','login',%s)",
                   (user_id, identity.snsf_user_id, customer_id, identity.full_name or identity.username, str(identity.snsf_user_id),
                    json.dumps({"sso": "snsf"}), _ts(now), _ts(now), _ts(now)))

    def refresh(self, c: Conn, user_id: str, identity, now: str) -> None:
        self._exec("UPDATE satellite_users SET snsf_active = TRUE, last_seen_at = %s, updated_at = %s WHERE user_id = %s", (_ts(now), _ts(now), user_id))

    def update(self, c: Conn, user_id: str, **cols: Any) -> None:
        cols = {k: v for k, v in cols.items() if k in LINK_COLUMNS}
        if not cols:
            return
        vals = [(_ts(v) if k in _TS_COLUMNS else (bool(v) if k == "snsf_active" else v)) for k, v in cols.items()]
        self._exec(f"UPDATE satellite_users SET {', '.join(f'{k} = %s' for k in cols)} WHERE user_id = %s", (*vals, user_id))

    def preregister(self, c: Conn, user_id: str, username: str, full_name: str, actor: str, now: str, bind_until: str, customer_id: str):
        acc = self.account_by_username(username)
        if acc is None:
            raise NotFound("there is no SNSF account with that username")
        existing = self._rows("SELECT user_id, status FROM satellite_users WHERE snsf_user_id = %s", (acc.snsf_user_id,))
        if existing:
            if existing[0]["status"] != "deleted":
                from .errors import Conflict
                raise Conflict("this SNSF account is already registered here")
            self._exec("UPDATE satellite_users SET user_id = %s, customer_id = %s, full_name = %s, status = 'active', "
                       "deleted_at = NULL, approval = 'approved', approved_by = %s, approved_at = %s, updated_at = %s, "
                       "snsf_active = %s WHERE snsf_user_id = %s",
                       (user_id, customer_id, (full_name or acc.full_name or acc.username)[:200], actor, _ts(now), _ts(now),
                        bool(acc.active), acc.snsf_user_id))
            return acc
        self._exec("INSERT INTO satellite_users (user_id, snsf_user_id, customer_id, full_name, status, auth_provider, external_id, attributes_json,"
                   " created_at, updated_at, snsf_active, approval, origin, approved_by, approved_at, last_seen_at)"
                   " VALUES (%s,%s,%s,%s,'active','snsf',%s,%s::jsonb,%s,%s,%s,'approved','admin',%s,%s,NULL)",
                   (user_id, acc.snsf_user_id, customer_id, (full_name or acc.full_name or acc.username)[:200], str(acc.snsf_user_id),
                    json.dumps({"sso": "snsf"}), _ts(now), _ts(now), bool(acc.active), actor, _ts(now)))
        return acc

    def listing(self, c: Conn, approval: str = "", q: str = "") -> list[dict[str, Any]]:
        where, params = ["s.status <> 'deleted'"], []
        if approval:
            where.append("s.approval = %s")
            params.append(approval)
        if q:
            where.append("(lower(a.username) LIKE %s OR lower(coalesce(a.full_name,'')) LIKE %s OR lower(coalesce(a.email,'')) LIKE %s)")
            params += [f"%{q.lower()}%"] * 3
        rows = self._rows(self._SELECT + f" WHERE {' AND '.join(where)} ORDER BY CASE s.approval WHEN 'pending' THEN 0 ELSE 1 END, a.username LIMIT 3000", tuple(params))
        out = []
        for r in rows:
            link = self._link(r)
            link["user_status"] = link.pop("sat_status")
            link["full_name"] = link.pop("sat_full_name")
            out.append(link)
        return out

    def active_linked(self, c: Conn) -> list[dict[str, Any]]:
        return [self._link(r) for r in self._rows(self._SELECT + " WHERE s.snsf_active")]

    def has_user(self, user_id: str) -> bool:
        return bool(self._rows("SELECT 1 FROM satellite_users WHERE user_id = %s", (user_id,)))

    def import_row(self, link: dict[str, Any], user: dict[str, Any], snsf_id: int, active: bool) -> bool:
        """One-time copy of a person from the DuckDB link table. Idempotent (existing rows are left alone). Returns whether a row was added."""
        n = self._exec(
            "INSERT INTO satellite_users (user_id, snsf_user_id, customer_id, full_name, status, password_changed_at, must_change_password, auth_provider,"
            " external_id, attributes_json, grants_version, locked_until, last_login_at, created_at, updated_at, deleted_at, snsf_active, approval, origin,"
            " approved_by, approved_at, last_seen_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT DO NOTHING",
            (user["user_id"], int(snsf_id), user["customer_id"], user["full_name"], user["status"], _ts(user.get("password_changed_at")),
             bool(user.get("must_change_password")), user["auth_provider"], str(snsf_id), user.get("attributes_json") or "{}",
             int(user.get("grants_version") or 1), _ts(user.get("locked_until")), _ts(user.get("last_login_at")), _ts(user["created_at"]),
             _ts(user["updated_at"]), _ts(user.get("deleted_at")), bool(active), link["approval"], link.get("origin") or "login",
             link.get("approved_by"), _ts(link.get("approved_at")), _ts(link.get("last_seen_at"))))
        return n > 0

    def push_user(self, c: Conn, user: dict[str, Any]) -> None:
        """Mirror GeoInt's own `users` row (DuckDB) into the profile columns of the Sakthi row. No-op for people without a Sakthi row."""
        if user.get("auth_provider") != "snsf":
            return
        vals = {
            "customer_id": user["customer_id"], "full_name": user["full_name"], "status": user["status"],
            "password_changed_at": _ts(user.get("password_changed_at")), "must_change_password": bool(user.get("must_change_password")),
            "auth_provider": user["auth_provider"], "external_id": user.get("external_id"),
            "attributes_json": user.get("attributes_json") or "{}", "grants_version": int(user.get("grants_version") or 1),
            "locked_until": _ts(user.get("locked_until")), "last_login_at": _ts(user.get("last_login_at")),
            "updated_at": _ts(user.get("updated_at")) or _ts(iso_now()), "deleted_at": _ts(user.get("deleted_at")),
        }
        sets = ", ".join(f"{k} = %s::jsonb" if k == "attributes_json" else f"{k} = %s" for k in _PROFILE)
        self._exec(f"UPDATE satellite_users SET {sets} WHERE user_id = %s", (*(vals[k] for k in _PROFILE), user["user_id"]))


def _unavailable(exc: Exception) -> Exception:
    """A database error becomes a clean 503 for the person (never a raw 500); integrity errors the caller must see stay as they are."""
    import psycopg
    from .errors import Conflict
    from .sso import SsoUnavailable
    if isinstance(exc, (NotFound, Conflict, SsoUnavailable)):
        return exc
    if isinstance(exc, psycopg.errors.UniqueViolation):
        return Conflict("this SNSF account is already registered here")
    logger.error("Sakthi database error: %s", exc)
    return SsoUnavailable("the satellite user database (Sakthi) is not reachable right now")


def iso_now() -> str:
    from .util import now_iso
    return now_iso()


def _split(text: str):
    import re
    return re.split(r";\s*\n", text)
