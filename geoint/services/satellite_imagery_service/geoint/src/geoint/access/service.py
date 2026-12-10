"""AccessService — authentication core: lifecycle, sessions, login, passwords, one-time tokens.

Admin operations (users, roles, regions, service accounts, export/import, maintenance) live in
``admin_service.AdminMixin`` and are mixed into the final ``AccessService`` class below.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import timedelta
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from ..sdk import AccessPolicy, PermissionSpec, RoleTemplate
from . import crypto
from .audit import AuditLog
from .blocklist import weakness
from .catalog import GEOINT_PERMISSIONS, expand_role_permissions
from .db import Conn, Store
from .errors import (AccessError, AuthenticationRequired, Conflict, ConfigurationError, InvalidCredentials, NotFound,
                     PermissionDenied, PolicyViolation, StepUpRequired, TooManyAttempts)
from .models import LoginOutcome, Principal
from .sso import SsoMixin
from .settings import AccessSettings
from .util import (expired, in_future, iso, new_id, normalize_email, now_iso, parse_iso, plus, subnet_key, utcnow)

logger = logging.getLogger("geoint.access")

def missing_password_classes(password: str) -> list[str]:
    """What a new password still lacks: an uppercase letter, a lowercase letter, a number, a symbol (anything that is not a letter or digit)."""
    out = []
    if not any(ch.isupper() for ch in password):
        out.append("an uppercase letter")
    if not any(ch.islower() for ch in password):
        out.append("a lowercase letter")
    if not any(ch.isdigit() for ch in password):
        out.append("a number")
    if not any(not ch.isalnum() and not ch.isspace() for ch in password):
        out.append("a symbol such as ! ? - _ @ #")
    return out


def _join_words(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
SESSION_TOUCH_SECONDS = 60
PRINCIPAL_CACHE_SECONDS = 30


class AuthMixin:
    # ------------------------------------------------------------------------------------ lifecycle
    def __init__(self, *, module_id: str, customer_id: str, policy: AccessPolicy, settings: AccessSettings, store: Store,
                 secrets_: crypto.Secrets, data_dir: Path, mailer: Optional[Callable[[str, str, list[str]], tuple[bool, str]]] = None,
                 location_lookup: Optional[Callable[[], list[dict[str, Any]]]] = None, public_base_url: str = "",
                 app_name: str = "GeoInt", clock: Callable[[], Any] = utcnow):
        self.module_id = module_id
        self.customer_id = customer_id
        self.policy = policy
        self.settings = settings
        self.store = store
        self.secrets = secrets_
        self.data_dir = data_dir
        self.mailer = mailer
        self.location_lookup = location_lookup or (lambda: [])
        self.public_base_url = public_base_url.rstrip("/")
        self.app_name = app_name
        self.clock = clock
        # The daily audit anchors (tamper evidence) live in a plain file OUTSIDE the database. GEOINT_AUDIT_ANCHORS_FILE puts it next to the database
        # (compose: /app/db/audit-anchors.log); unset keeps the old place inside the Customer Data Home.
        anchors = os.environ.get("GEOINT_AUDIT_ANCHORS_FILE", "").strip()
        self.audit = AuditLog(store, anchors_file=Path(anchors) if anchors else data_dir / "access" / "backups" / "audit-anchors.log")
        self._cache: dict[str, tuple[float, Principal]] = {}
        self._touch: dict[str, float] = {}
        self._cache_lock = threading.Lock()
        self._universe: set[str] = set()
        self._module_permissions: tuple[PermissionSpec, ...] = ()
        self._started = False
        self._last_now = None

    def start(self) -> None:
        """Migrate the schema, seed permissions/roles (idempotent) and bootstrap the first admin if configured."""
        self.store.migrate()
        self._seed()
        self.sso_start()
        from ..sdk import scope as _scope
        _scope.on_locations_created(self.grant_created_locations)
        self._started = True

    # ------------------------------------------------------------------------------------ seeding
    def _seed(self) -> None:
        module_perms = tuple(self.policy.permissions())
        for p in module_perms:
            if not p.permission_id.startswith(f"{self.module_id}."):
                raise ConfigurationError(f"module permission {p.permission_id!r} must be namespaced '{self.module_id}.*'")
        self._module_permissions = module_perms
        all_perms = list(GEOINT_PERMISSIONS) + list(module_perms)
        self._universe = {p.permission_id for p in all_perms}
        templates = list(self.policy.roles())
        for t in templates:
            expand_role_permissions(t, self._universe)  # validates references; raises ValueError on unknown ids
        with self.store.tx() as c:
            known_before = {r["permission_id"] for r in c.query("SELECT permission_id FROM permissions")}
            brand_new = self._universe - known_before if known_before else set()      # permissions this version introduces (none on the very first start)
            for p in all_perms:
                owner = "geoint" if p.permission_id.startswith("geoint.") else self.module_id
                row = c.one("SELECT permission_id FROM permissions WHERE permission_id = ?", (p.permission_id,))
                if row:
                    c.execute("UPDATE permissions SET owner=?, category=?, description=? WHERE permission_id=?",
                              (owner, p.category, p.description, p.permission_id))
                else:
                    c.execute("INSERT INTO permissions (permission_id, owner, category, description) VALUES (?,?,?,?)",
                              (p.permission_id, owner, p.category, p.description))
            for t in templates:
                perms = expand_role_permissions(t, self._universe)
                row = c.one("SELECT role_id FROM roles WHERE role_id = ?", (t.role_id,))
                if row:
                    c.execute("UPDATE roles SET name=?, label=?, description=?, is_system=1, region_scope=?, source='module' WHERE role_id=?",
                              (t.name, t.label, t.description, t.region_scope, t.role_id))
                else:
                    c.execute("INSERT INTO roles (role_id, name, label, description, source, is_system, region_scope) VALUES (?,?,?,?,?,?,?)",
                              (t.role_id, t.name, t.label, t.description, "module", 1, t.region_scope))
                override = c.one("SELECT value FROM kv WHERE key = ?", ("role_override:" + t.role_id,))
                if override:                       # an administrator changed this standard role's capabilities: that choice survives restarts
                    try:
                        chosen = {str(x) for x in json.loads(override["value"])} & self._universe
                    except (TypeError, ValueError):
                        chosen = set()
                    # A permission this version introduces and the product grants to this role by default is added to the administrator's choice too: otherwise a role that was
                    # ever edited would silently miss every new capability (and the people in it could not use the new tool). Permissions the administrator removed earlier are
                    # untouched, because they are not new.
                    added = perms & brand_new
                    perms = (chosen | added) if chosen else perms
                    if chosen and added:
                        c.execute("UPDATE kv SET value = ? WHERE key = ?", (json.dumps(sorted(perms)), "role_override:" + t.role_id))
                c.execute("DELETE FROM role_permissions WHERE role_id = ?", (t.role_id,))
                for pid in sorted(perms):
                    c.execute("INSERT INTO role_permissions (role_id, permission_id) VALUES (?,?)", (t.role_id, pid))
            # roles the module has retired: their people move to the replacement role, then the old role is deleted
            retired = getattr(self.policy, "retired_roles", None)
            for old, new in (dict(retired()) if callable(retired) else {}).items():
                if old == new or not c.one("SELECT role_id FROM roles WHERE role_id = ?", (old,)) or not c.one("SELECT role_id FROM roles WHERE role_id = ?", (new,)):
                    continue
                moved = c.query("SELECT user_id, expires_at, granted_by, created_at FROM user_roles WHERE role_id = ?", (old,))
                for r in moved:
                    if not c.one("SELECT 1 AS x FROM user_roles WHERE user_id = ? AND role_id = ?", (r["user_id"], new)):
                        c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                                  (r["user_id"], new, r["expires_at"], r["granted_by"], r["created_at"]))
                    c.execute("UPDATE users SET grants_version = grants_version + 1 WHERE user_id = ?", (r["user_id"],))
                c.execute("DELETE FROM user_roles WHERE role_id = ?", (old,))
                c.execute("UPDATE role_grant_requests SET role_id = ? WHERE role_id = ?", (new, old))
                c.execute("DELETE FROM role_permissions WHERE role_id = ?", (old,))
                c.execute("DELETE FROM roles WHERE role_id = ?", (old,))
                self._audit(c, "access.role.retired", "role", old, actor="system", details={"replaced_by": new, "people_moved": len(moved)})
            # one role per person: a higher role includes the lower ones, so a person holding both keeps only the higher one
            implied = getattr(self.policy, "implied_roles", None)
            for high, lows in (dict(implied()) if callable(implied) else {}).items():
                for low in lows:
                    both = c.query("SELECT u.user_id FROM user_roles u JOIN user_roles h ON h.user_id = u.user_id AND h.role_id = ? WHERE u.role_id = ?", (high, low))
                    for r in both:
                        c.execute("DELETE FROM user_roles WHERE user_id = ? AND role_id = ?", (r["user_id"], low))
                        c.execute("UPDATE users SET grants_version = grants_version + 1 WHERE user_id = ?", (r["user_id"],))
                        self._audit(c, "access.role.redundant_removed", "user", r["user_id"], actor="system", details={"removed": low, "kept": high})
            # permissions that no longer exist (module removed/renamed them) disappear from every role
            known = tuple(sorted(self._universe))
            marks = ",".join("?" for _ in known)
            c.execute(f"DELETE FROM role_permissions WHERE permission_id NOT IN ({marks})", known)
            c.execute(f"DELETE FROM permissions WHERE permission_id NOT IN ({marks})", known)

    def permission_universe(self) -> set[str]:
        return set(self._universe)

    # ------------------------------------------------------------------------------------ helpers
    def _now(self):
        """Strictly increasing time: events written back-to-back are ordered even if the clock did not tick
        (login counters compare 'failures after the last success')."""
        with self._cache_lock:
            t = self.clock()
            if self._last_now is not None and t <= self._last_now:
                t = self._last_now + timedelta(microseconds=1)
            self._last_now = t
            return t

    def _bootstrap_needed(self) -> bool:
        with self.store.read() as c:
            return (c.scalar("SELECT COUNT(*) FROM users") or 0) == 0

    def _audit(self, c: Optional[Conn], action: str, resource_type: str, resource_id: Optional[str] = None, *,
               actor: str = "anonymous", outcome: str = "success", details: Optional[Mapping[str, Any]] = None,
               ip: Optional[str] = None, user_id: Optional[str] = None) -> None:
        self.audit.append(actor=actor, action=action, resource_type=resource_type, resource_id=resource_id,
                          outcome=outcome, details=details, ip=ip, user_id=user_id, conn=c)

    def _user_by_email(self, c: Conn, email: str) -> Optional[dict[str, Any]]:
        return c.one("SELECT * FROM users WHERE email = ?", (normalize_email(email),))

    def _user(self, c: Conn, user_id: str) -> dict[str, Any]:
        u = c.one("SELECT * FROM users WHERE user_id = ?", (user_id,))
        if not u or u["status"] == "deleted":
            raise NotFound("user not found")
        return u

    def _user_role_rows(self, c: Conn, user_id: str) -> list[dict[str, Any]]:
        now = iso(self._now())
        return c.query("SELECT ur.role_id, ur.expires_at, r.region_scope, r.name, r.label FROM user_roles ur "
                       "JOIN roles r ON r.role_id = ur.role_id WHERE ur.user_id = ? AND (ur.expires_at IS NULL OR ur.expires_at > ?)",
                       (user_id, now))

    def _permissions_for_roles(self, c: Conn, role_ids: Sequence[str]) -> set[str]:
        if not role_ids:
            return set()
        marks = ",".join("?" for _ in role_ids)
        rows = c.query(f"SELECT DISTINCT permission_id FROM role_permissions WHERE role_id IN ({marks})", tuple(role_ids))
        return {r["permission_id"] for r in rows}

    def _effective_locations(self, c: Conn, user_id: str) -> set[int]:
        now = iso(self._now())
        direct = c.query("SELECT location_id FROM user_region_grants WHERE user_id = ? AND (expires_at IS NULL OR expires_at > ?)", (user_id, now))
        grouped = c.query("SELECT m.location_id FROM user_group_grants g JOIN region_group_members m ON m.group_id = g.group_id "
                          "WHERE g.user_id = ? AND (g.expires_at IS NULL OR g.expires_at > ?)", (user_id, now))
        return {int(r["location_id"]) for r in direct} | {int(r["location_id"]) for r in grouped}

    def effective_locations(self, user_id: str) -> set[int]:
        with self.store.read() as c:
            return self._effective_locations(c, user_id)

    def _build_principal(self, c: Conn, user: dict[str, Any], session: Optional[dict[str, Any]]) -> Principal:
        role_rows = self._user_role_rows(c, user["user_id"])
        role_ids = [r["role_id"] for r in role_rows]
        perms = self._permissions_for_roles(c, role_ids)
        all_scope = any(r["region_scope"] == "all" for r in role_rows)
        try:
            attrs = json.loads(user.get("attributes_json") or "{}")
        except ValueError:
            attrs = {}
        locations = None if all_scope else frozenset(self._effective_locations(c, user["user_id"]))
        if all_scope and attrs.get("admin_scope") == "managed" and "platform_admin" not in role_ids:
            # An administrator limited to "themself and their assigned users": the places they hold plus the places each assigned user can see.
            # A platform administrator is never limited. Assigned users who were deleted stop counting.
            held = set(self._effective_locations(c, user["user_id"]))
            for managed in self._live_managed_ids(c, attrs):
                held |= self._effective_locations(c, managed)
            locations, all_scope = frozenset(held), False
        # A restriction stored in the session is only valid while its reason still holds: once the password was changed the
        # session is simply unrestricted again — nobody stays stuck on a screen that no longer applies.
        restricted = session.get("restricted") if session else None
        if restricted not in (None, "password_change"):
            restricted = None               # a session stored by the removed two-step sign-in ("mfa_enrollment") is free again
        if restricted == "password_change" and not user["must_change_password"] and not self.password_expired(user):
            restricted = None
        return Principal(
            kind="user", subject=user["user_id"], label=user["email"], roles=frozenset(role_ids), permissions=frozenset(perms),
            region_scope="all" if all_scope else "granted", locations=locations,
            session_hash=session["session_hash"] if session else None, csrf=session["csrf_token"] if session else None,
            restricted=restricted, step_up_until=session.get("step_up_until") if session else None,
            must_change_password=bool(user["must_change_password"]), full_name=user["full_name"], attributes=attrs,
        )

    # ------------------------------------------------------------------------------------ throttle
    def _recent_failures(self, c: Conn, ident_hash: str, ip: Optional[str]) -> tuple[int, int, Optional[str]]:
        window_start = iso(self._now() - timedelta(minutes=self.settings.lockout.window_minutes))
        last_ok = c.scalar("SELECT MAX(created_at) FROM login_attempts WHERE identifier_hash = ? AND success = 1", (ident_hash,))
        since = max(window_start, last_ok or "")
        ident_fail = c.one("SELECT COUNT(*) AS n, MAX(created_at) AS last FROM login_attempts WHERE identifier_hash = ? AND success = 0 AND created_at > ?",
                           (ident_hash, since))
        ip_fail = 0
        if ip:
            ip_fail = int(c.scalar("SELECT COUNT(*) FROM login_attempts WHERE ip = ? AND success = 0 AND created_at > ?", (ip, window_start)) or 0)
        return int(ident_fail["n"] or 0), ip_fail, ident_fail["last"]

    def _lock_seconds(self, failures: int, last: Optional[str]) -> int:
        """Seconds an account stays locked after `failures` wrong passwords, the last at `last` (0 = not locked)."""
        lo = self.settings.lockout
        if failures < lo.max_failures or not last:
            return 0
        extra = (failures - lo.max_failures) // lo.max_failures
        lock_minutes = min(lo.base_lock_minutes * (2 ** extra), lo.max_lock_minutes)
        return max(0, int((parse_iso(last) + timedelta(minutes=lock_minutes) - self._now()).total_seconds()))

    def lock_seconds_left(self, c: Conn, email: str) -> int:
        """How much longer this person is locked out by wrong passwords (for the administrator's list)."""
        n, _ip, last = self._recent_failures(c, crypto.hash_identifier(email, self.secrets), None)
        return self._lock_seconds(n, last)

    def _check_throttle(self, c: Conn, ident_hash: str, ip: Optional[str]) -> None:
        lo = self.settings.lockout
        n, ip_n, last = self._recent_failures(c, ident_hash, ip)
        retry = self._lock_seconds(n, last)
        if ip_n >= lo.ip_max_failures:
            # the address is free again once fewer than the limit of its failures are still inside the window
            window_start = iso(self._now() - timedelta(minutes=lo.window_minutes))
            recent = c.query("SELECT created_at FROM login_attempts WHERE ip = ? AND success = 0 AND created_at > ? ORDER BY created_at DESC LIMIT ?",
                             (ip, window_start, lo.ip_max_failures))
            if recent:
                free_at = parse_iso(recent[-1]["created_at"]) + timedelta(minutes=lo.window_minutes)
                retry = max(retry, int((free_at - self._now()).total_seconds()) + 1)
            else:
                retry = max(retry, lo.base_lock_minutes * 60)
        if retry > 0:
            raise TooManyAttempts("too many attempts; try again later", retry_after=retry, commit=True)

    def _record_attempt(self, c: Conn, ident_hash: str, ip: Optional[str], success: bool, reason: str = "") -> None:
        c.execute("INSERT INTO login_attempts (id, identifier_hash, ip, success, reason, created_at) VALUES (?,?,?,?,?,?)",
                  (new_id(), ident_hash, ip, 1 if success else 0, reason, iso(self._now())))

    # ------------------------------------------------------------------------------------ passwords
    def validate_new_password(self, password: str, *, email: str = "", full_name: str = "", user_id: Optional[str] = None,
                              c: Optional[Conn] = None) -> None:
        pol = self.settings.password
        if not isinstance(password, str) or len(password) < pol.min_length:
            raise PolicyViolation(f"Password must be at least {pol.min_length} characters long", rule="min_length")
        if len(password) > pol.max_length:
            raise PolicyViolation(f"Password must be at most {pol.max_length} characters long", rule="max_length")
        missing = missing_password_classes(password)
        if missing:
            raise PolicyViolation("Password must also contain " + _join_words(missing), rule="complexity")
        if pol.blocklist:
            context = [email.split("@")[0] if email else "", full_name, *full_name.split()]
            reason = weakness(password, context=context)
            if not reason:
                low = password.lower()
                if any(len(w) >= 4 and w in low for w in (str(self.app_name).lower(), str(self.module_id).lower())):
                    reason = "contains the name of this product"
            if reason:
                raise PolicyViolation(f"Password {reason}", rule="weak")
        if user_id and pol.history > 0:
            def recent(conn: Conn) -> list[str]:
                rows = conn.query("SELECT hash FROM password_history WHERE user_id = ? ORDER BY created_at DESC LIMIT ?", (user_id, pol.history))
                cur = conn.scalar("SELECT password_hash FROM users WHERE user_id = ?", (user_id,))
                return [*(r["hash"] for r in rows), *([cur] if cur else [])]

            if c is not None:
                hashes = recent(c)
            else:
                with self.store.read() as r:
                    hashes = recent(r)
            for h in hashes:
                if crypto.verify_password(password, h, self.secrets).ok:
                    raise PolicyViolation("Password was used recently; choose a different one", rule="history")

    def _set_password(self, c: Conn, user: dict[str, Any], new_password: str, *, must_change: bool = False) -> None:
        if self.is_sso_user(user):      # an SNSF person's password lives in SNSF; a local one would be a back door around SNSF disabling them
            raise PolicyViolation("This account signs in through SNSF; its password is managed there.", rule="sso_managed")
        new_hash = crypto.hash_password(new_password, self.secrets)
        if user.get("password_hash"):
            c.execute("INSERT INTO password_history (user_id, hash, created_at) VALUES (?,?,?)",
                      (user["user_id"], user["password_hash"], iso(self._now())))
            keep = max(self.settings.password.history, 1)
            c.execute("DELETE FROM password_history WHERE user_id = ? AND created_at NOT IN "
                      "(SELECT created_at FROM password_history WHERE user_id = ? ORDER BY created_at DESC LIMIT ?)",
                      (user["user_id"], user["user_id"], keep))
        c.execute("UPDATE users SET password_hash=?, password_changed_at=?, must_change_password=?, updated_at=? WHERE user_id=?",
                  (new_hash, iso(self._now()), 1 if must_change else 0, iso(self._now()), user["user_id"]))

    def password_expired(self, user: Mapping[str, Any]) -> bool:
        days = self.settings.password.max_age_days
        if not days or not user.get("password_changed_at"):
            return False
        return parse_iso(user["password_changed_at"]) + timedelta(days=days) <= self._now()

    # ------------------------------------------------------------------------------------ sessions
    def _create_session(self, c: Conn, user: dict[str, Any], *, ip: Optional[str], user_agent: Optional[str],
                        restricted: Optional[str] = None) -> tuple[str, str, str]:
        token = crypto.new_token()
        csrf = crypto.new_token(24)
        now = self._now()
        absolute = plus(now, days=self.settings.session.absolute_days)
        c.execute("INSERT INTO sessions (session_hash, user_id, csrf_token, auth_time, mfa_verified_at, step_up_until, restricted,"
                  " grants_version, ip, user_agent, created_at, last_seen_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (crypto.hash_token(token), user["user_id"], csrf, iso(now), None, None, restricted,
                   user["grants_version"], ip, (user_agent or "")[:300], iso(now), iso(now), absolute))
        cap = self.settings.session.max_concurrent
        if cap:
            live = c.query("SELECT session_hash FROM sessions WHERE user_id = ? AND revoked_at IS NULL AND expires_at > ? "
                           "ORDER BY created_at DESC", (user["user_id"], iso(now)))
            for old in live[cap:]:
                c.execute("UPDATE sessions SET revoked_at=?, revoked_reason='max_concurrent' WHERE session_hash=?", (iso(now), old["session_hash"]))
                self._forget(old["session_hash"])
        return token, csrf, absolute

    def _forget(self, session_hash: str) -> None:
        with self._cache_lock:
            self._cache.pop(session_hash, None)
            self._touch.pop(session_hash, None)

    @staticmethod
    def _managed_ids_of(attrs: dict[str, Any]) -> list[str]:
        value = attrs.get("managed_users")
        return [str(v) for v in value] if isinstance(value, list) else []

    def _live_managed_ids(self, c: Conn, attrs: dict[str, Any]) -> list[str]:
        ids = self._managed_ids_of(attrs)
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        rows = c.query(f"SELECT user_id FROM users WHERE user_id IN ({marks}) AND status <> 'deleted'", tuple(ids))
        return [r["user_id"] for r in rows]

    def invalidate_user(self, user_id: str) -> None:
        """Drop cached principals of every session of ``user_id`` (grants/roles changed). Administrators limited to their assigned users are dropped too: what they
        can see depends on the places of the users assigned to them, and this user may be one of those."""
        with self._cache_lock:
            for h, (_, p) in list(self._cache.items()):
                if p.subject == user_id or (p.attributes or {}).get("admin_scope") == "managed":
                    self._cache.pop(h, None)

    def invalidate_all(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def revoke_sessions(self, c: Conn, user_id: str, *, reason: str, except_hash: Optional[str] = None) -> int:
        rows = c.query("SELECT session_hash FROM sessions WHERE user_id = ? AND revoked_at IS NULL", (user_id,))
        n = 0
        for r in rows:
            if except_hash and r["session_hash"] == except_hash:
                continue
            c.execute("UPDATE sessions SET revoked_at=?, revoked_reason=? WHERE session_hash=?", (iso(self._now()), reason, r["session_hash"]))
            self._forget(r["session_hash"])
            n += 1
        return n

    def authenticate_session(self, token: str, *, ip: Optional[str] = None) -> Optional[Principal]:
        if not token or len(token) > 200:
            return None
        h = crypto.hash_token(token)
        mono = time.monotonic()
        with self._cache_lock:
            hit = self._cache.get(h)
        if hit and mono - hit[0] < PRINCIPAL_CACHE_SECONDS and not self._ip_mismatch(hit[1], h, ip):
            return hit[1]
        with self.store.read() as c:
            s = c.one("SELECT * FROM sessions WHERE session_hash = ?", (h,))
            if not s or s["revoked_at"]:
                self._forget(h)
                return None
            now = self._now()
            if expired(s["expires_at"], now=now):
                return None
            idle = parse_iso(s["last_seen_at"]) + timedelta(hours=self.settings.session.idle_hours)
            if idle <= now:
                return None
            user = c.one("SELECT * FROM users WHERE user_id = ?", (s["user_id"],))
            if not user or user["status"] != "active":
                return None
            if self.settings.session.bind_ip_subnet and s["ip"] and subnet_key(s["ip"]) != subnet_key(ip):
                with self.store.tx() as w:
                    w.execute("UPDATE sessions SET revoked_at=?, revoked_reason='ip_changed' WHERE session_hash=?", (iso(now), h))
                self._forget(h)
                return None
            principal = self._build_principal(c, user, s)
        with self._cache_lock:
            self._cache[h] = (mono, principal)
            last_touch = self._touch.get(h, 0.0)
        if mono - last_touch > SESSION_TOUCH_SECONDS:
            with self.store.tx() as w:
                w.execute("UPDATE sessions SET last_seen_at=? WHERE session_hash=?", (iso(self._now()), h))
            with self._cache_lock:
                self._touch[h] = mono
        return principal

    def _ip_mismatch(self, principal: Principal, h: str, ip: Optional[str]) -> bool:
        return False  # the bind check runs on every cache refresh (30 s); revocation drops the cache immediately

    def logout(self, principal: Principal, *, ip: Optional[str] = None) -> None:
        if not principal.session_hash:
            return
        with self.store.tx() as c:
            c.execute("UPDATE sessions SET revoked_at=?, revoked_reason='logout' WHERE session_hash=?", (iso(self._now()), principal.session_hash))
            self._audit(c, "auth.logout", "session", principal.session_hash[:12], actor=principal.actor, ip=ip, user_id=principal.subject)
        self._forget(principal.session_hash)

    def list_sessions(self, user_id: str, current_hash: Optional[str] = None) -> list[dict[str, Any]]:
        with self.store.read() as c:
            rows = c.query("SELECT session_hash, ip, user_agent, created_at, last_seen_at, expires_at, restricted FROM sessions "
                           "WHERE user_id = ? AND revoked_at IS NULL AND expires_at > ? ORDER BY last_seen_at DESC", (user_id, now_iso()))
        return [{"id": r["session_hash"][:16], "ip": r["ip"], "user_agent": r["user_agent"], "created_at": r["created_at"],
                 "last_seen_at": r["last_seen_at"], "expires_at": r["expires_at"], "current": r["session_hash"] == current_hash,
                 "restricted": r["restricted"]} for r in rows]

    def revoke_session_by_prefix(self, user_id: str, prefix: str, *, actor: str, ip: Optional[str] = None) -> bool:
        with self.store.tx() as c:
            rows = c.query("SELECT session_hash FROM sessions WHERE user_id = ? AND revoked_at IS NULL", (user_id,))
            matches = [r["session_hash"] for r in rows if r["session_hash"].startswith(prefix) and len(prefix) >= 8]
            if len(matches) != 1:
                return False
            c.execute("UPDATE sessions SET revoked_at=?, revoked_reason='revoked_by_user' WHERE session_hash=?", (iso(self._now()), matches[0]))
            self._audit(c, "auth.session.revoke", "session", matches[0][:12], actor=actor, ip=ip, user_id=user_id)
        self._forget(matches[0])
        return True

    # ------------------------------------------------------------------------------------ login
    def login(self, email: str, password: str, *, ip: Optional[str] = None, user_agent: Optional[str] = None) -> LoginOutcome:
        email = normalize_email(email)
        ident = crypto.hash_identifier(email, self.secrets)
        malformed = not isinstance(password, str) or not password or len(password) > 1024 or not email or len(email) > 320

        # 1) read-only: throttle gate + user lookup (no write lock held while we burn CPU on scrypt)
        with self.store.read() as c:
            self._check_throttle(c, ident, ip)
            user = None if malformed else self._user_by_email(c, email)
        usable = bool(user and user["status"] == "active" and user["password_hash"])
        check = crypto.verify_password("" if malformed else password, user["password_hash"] if usable else None, self.secrets)

        # 2) write: record the outcome. Failures COMMIT before raising so counters/audit survive the exception.
        with self.store.tx() as c:
            if malformed or not (usable and check.ok):
                self._record_attempt(c, ident, ip, False, "malformed" if malformed else "bad_credentials")
                self._audit(c, "auth.login", "user", user["user_id"] if user else None, actor=f"user:{email}" if user else "anonymous",
                            outcome="denied", details={"reason": "bad_credentials", "email_hash": ident[:12]}, ip=ip,
                            user_id=user["user_id"] if user else None)
                raise InvalidCredentials("invalid username or password", commit=True)
            self._record_attempt(c, ident, ip, True)
            if check.needs_rehash:
                c.execute("UPDATE users SET password_hash=? WHERE user_id=?", (crypto.hash_password(password, self.secrets), user["user_id"]))
            restricted = "password_change" if (user["must_change_password"] or self.password_expired(user)) else None
            token, csrf, absolute = self._create_session(c, user, ip=ip, user_agent=user_agent, restricted=restricted)
            c.execute("UPDATE users SET last_login_at=? WHERE user_id=?", (iso(self._now()), user["user_id"]))
            self._audit(c, "auth.login", "user", user["user_id"], actor=f"user:{user['email']}", ip=ip, user_id=user["user_id"],
                        details={"restricted": restricted})
            return LoginOutcome("password_change_required" if restricted else "ok", session_token=token, csrf=csrf, expires_at=absolute, restricted=restricted)

    # ------------------------------------------------------------------------------------ step-up
    def require_step_up(self, principal: Principal) -> None:
        if principal.kind != "user" or self.settings.step_up_minutes <= 0:
            return
        if not principal.step_up_until or not in_future(principal.step_up_until, now=self._now()):
            raise StepUpRequired("re-authentication required for this action")

    def step_up(self, principal: Principal, *, password: Optional[str] = None, ip: Optional[str] = None) -> str:
        if principal.kind != "user" or not principal.session_hash:
            raise PermissionDenied("step-up requires an interactive session")
        ident = crypto.hash_identifier(f"stepup:{principal.subject}", self.secrets)
        with self.store.tx() as c:
            self._check_throttle(c, ident, None)
            user = self._user(c, principal.subject)
            ok = False
            if self.is_sso_user(user):
                ok = self.sso_confirm_password(user, password or "")
            else:
                ok = bool(password) and crypto.verify_password(password or "", user["password_hash"], self.secrets).ok
            self._record_attempt(c, ident, ip, ok, "stepup")
            if not ok:
                self._audit(c, "auth.step_up", "session", principal.session_hash[:12], actor=principal.actor, outcome="denied", ip=ip, user_id=principal.subject)
                raise InvalidCredentials("verification failed", commit=True)
            until = plus(self._now(), minutes=self.settings.step_up_minutes)
            c.execute("UPDATE sessions SET step_up_until = ? WHERE session_hash = ?", (until, principal.session_hash))
            self._audit(c, "auth.step_up", "session", principal.session_hash[:12], actor=principal.actor, ip=ip, user_id=principal.subject)
        self.invalidate_user(principal.subject)
        return until

    def confirm_password(self, user_id: str, password: str) -> str:
        """Re-ask for the signed-in person's password for one sensitive action. Throttled and audited like a login; changes no session."""
        ident = crypto.hash_identifier(f"confirm:{user_id}", self.secrets)
        try:
            with self.store.tx() as c:
                self._check_throttle(c, ident, None)
                user = self._user(c, user_id)
                ok = self.sso_confirm_password(user, password) if self.is_sso_user(user) else (
                    bool(password) and crypto.verify_password(password, user["password_hash"], self.secrets).ok)
                self._record_attempt(c, ident, None, ok, "confirm")
                self._audit(c, "auth.confirm", "user", user_id, actor=f"user:{user['email']}", outcome="success" if ok else "denied", user_id=user_id)
                return "ok" if ok else "bad"
        except TooManyAttempts:
            return "locked"

    # ------------------------------------------------------------------------------------ passwords (self-service)
    def change_password(self, principal: Principal, current: str, new: str, *, ip: Optional[str] = None) -> None:
        ident = crypto.hash_identifier(f"pwchange:{principal.subject}", self.secrets)
        with self.store.tx() as c:
            self._check_throttle(c, ident, None)
            user = self._user(c, principal.subject)
            if self.is_sso_user(user):
                raise PolicyViolation("This account signs in through SNSF; change the password there.", rule="sso_managed")
            if not crypto.verify_password(current or "", user["password_hash"], self.secrets).ok:
                self._record_attempt(c, ident, ip, False, "pwchange")
                self._audit(c, "auth.password.change", "user", user["user_id"], actor=principal.actor, outcome="denied", ip=ip, user_id=user["user_id"])
                raise InvalidCredentials("current password is incorrect", commit=True)
            if new == current:
                raise PolicyViolation("The new password must be different from your current password", rule="same_as_current")
            self.validate_new_password(new, email=user["email"], full_name=user["full_name"], user_id=user["user_id"], c=c)
            self._set_password(c, user, new)
            self.revoke_sessions(c, user["user_id"], reason="password_changed", except_hash=principal.session_hash)
            if principal.session_hash:
                c.execute("UPDATE sessions SET restricted = NULL WHERE session_hash = ? AND restricted = 'password_change'", (principal.session_hash,))
            self._audit(c, "auth.password.change", "user", user["user_id"], actor=principal.actor, ip=ip, user_id=user["user_id"])
        self.invalidate_user(principal.subject)

    # ------------------------------------------------------------------------------------ one-time tokens
    def _issue_token(self, c: Conn, user_id: str, purpose: str, ttl: timedelta, created_by: Optional[str]) -> str:
        c.execute("DELETE FROM one_time_tokens WHERE user_id = ? AND purpose = ? AND used_at IS NULL", (user_id, purpose))
        token = crypto.new_token()
        c.execute("INSERT INTO one_time_tokens (token_hash, user_id, purpose, expires_at, used_at, created_by, created_at) VALUES (?,?,?,?,NULL,?,?)",
                  (crypto.hash_token(token), user_id, purpose, iso(self._now() + ttl), created_by, iso(self._now())))
        return token

    def _consume_token(self, c: Conn, token: str, purpose: str) -> dict[str, Any]:
        row = c.one("SELECT * FROM one_time_tokens WHERE token_hash = ? AND purpose = ?", (crypto.hash_token(token or ""), purpose))
        if not row or row["used_at"] or expired(row["expires_at"], now=self._now()):
            raise InvalidCredentials("this link is invalid or has expired")
        # single-use: the UPDATE only succeeds once even under concurrency
        if c.execute("UPDATE one_time_tokens SET used_at = ? WHERE token_hash = ? AND used_at IS NULL", (iso(self._now()), row["token_hash"])) != 1:
            raise InvalidCredentials("this link is invalid or has expired")
        return row

    def accept_invite(self, token: str, password: str, *, ip: Optional[str] = None) -> str:
        with self.store.tx() as c:
            row = self._consume_token(c, token, "invite")
            user = self._user(c, row["user_id"])
            self.validate_new_password(password, email=user["email"], full_name=user["full_name"], user_id=user["user_id"], c=c)
            self._set_password(c, user, password)
            c.execute("UPDATE users SET status='active', updated_at=? WHERE user_id=? AND status='invited'", (iso(self._now()), user["user_id"]))
            self._audit(c, "auth.invite.accepted", "user", user["user_id"], actor=f"user:{user['email']}", ip=ip, user_id=user["user_id"])
        return user["email"]

    def request_reset(self, email: str, *, ip: Optional[str] = None) -> None:
        """Self-service reset: ALWAYS behaves the same whether or not the account exists (no enumeration)."""
        if not self.settings.reset.self_service:
            return
        ident = crypto.hash_identifier(f"reset:{normalize_email(email)}", self.secrets)
        with self.store.tx() as c:
            self._check_throttle(c, ident, ip)
            self._record_attempt(c, ident, ip, False, "reset_request")  # counts toward the throttle either way
            user = self._user_by_email(c, email)
            if not user or user["status"] != "active":
                return
            token = self._issue_token(c, user["user_id"], "reset", timedelta(minutes=self.settings.reset.minutes), None)
            self._audit(c, "auth.reset.requested", "user", user["user_id"], actor=f"user:{user['email']}", ip=ip, user_id=user["user_id"])
        self._send_token_mail(user["email"], user["full_name"], token, "reset")

    def confirm_reset(self, token: str, new_password: str, *, ip: Optional[str] = None) -> str:
        with self.store.tx() as c:
            row = self._consume_token(c, token, "reset")
            user = self._user(c, row["user_id"])
            if user["status"] != "active":
                raise InvalidCredentials("this link is invalid or has expired")
            self.validate_new_password(new_password, email=user["email"], full_name=user["full_name"], user_id=user["user_id"], c=c)
            self._set_password(c, user, new_password)
            self.revoke_sessions(c, user["user_id"], reason="password_reset")
            self._audit(c, "auth.reset.completed", "user", user["user_id"], actor=f"user:{user['email']}", ip=ip, user_id=user["user_id"])
        self.invalidate_user(user["user_id"])
        return user["email"]

    def _send_token_mail(self, email: str, name: str, token: str, purpose: str) -> tuple[bool, str]:
        if "@" not in email:
            return False, "this person signs in with a username and has no e-mail address; share the link yourself"
        if not self.mailer:
            return False, "no mailer configured"
        link = f"{self.public_base_url}/?access_token={token}&purpose={purpose}" if self.public_base_url else f"(token: {token})"
        if purpose == "invite":
            subject = f"You have been invited to {self.app_name}"
            body = (f"Hello {name},\n\nAn account has been created for you on {self.app_name}.\n"
                    f"Set your password here (valid for {self.settings.invitation_hours} hours):\n\n{link}\n\n"
                    "If you did not expect this, ignore this email.\n")
        else:
            subject = f"{self.app_name} password reset"
            body = (f"Hello {name},\n\nUse this link to choose a new password (valid for {self.settings.reset.minutes} minutes):\n\n{link}\n\n"
                    "If you did not request this, contact your administrator immediately. The previous password will stop working when this reset is completed.\n")
        try:
            return self.mailer(subject, body, [email])
        except Exception as exc:  # never let mail trouble break the flow
            logger.error("Could not send %s email: %s", purpose, exc)
            return False, str(exc)

    # ------------------------------------------------------------------------------------ session manifest
    def principal_summary(self, p: Principal) -> dict[str, Any]:
        return {
            "user": {"id": p.subject, "email": p.label, "name": p.full_name, "attributes": p.attributes,
                     "mustChangePassword": p.must_change_password},
            "roles": sorted(p.roles), "permissions": sorted(p.permissions), "regionScope": p.region_scope,
            "allowedLocationIds": None if p.locations is None else sorted(p.locations), "restricted": p.restricted,
            "passwordMinLength": self.settings.password.min_length, "passwordMaxLength": self.settings.password.max_length,
        }


from .admin_service import AdminMixin  # noqa: E402


class AccessService(AuthMixin, AdminMixin, SsoMixin):
    """The complete access system for ONE module instance."""
