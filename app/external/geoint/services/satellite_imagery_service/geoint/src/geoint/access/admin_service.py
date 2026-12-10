"""Administrative operations of the Access Engine (mixed into AccessService).

Every mutating method: (1) enforces the invariants that no route policy can express (last admin, self-demotion,
privilege escalation, two-person approval), (2) changes state and writes its audit row in ONE transaction, and
(3) invalidates cached principals so the change applies on the user's very next request.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from . import crypto
from .catalog import ADMIN_ROLE_IDS
from .db import Conn
from .errors import AccessError, Conflict, NotFound, PermissionDenied, PolicyViolation
from .catalog import expand_role_permissions
from .models import Principal
from .util import LOGIN_RULE, expired, in_future, is_valid_login, iso, new_id, normalize_email, now_iso, parse_iso, plus

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
_ROLE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{1,63}$")
MAX_ATTR_BYTES = 4096
EXPORT_VERSION = 1

_OVERRIDE_PREFIX = "role_override:"
# Standard roles whose capabilities an administrator may change, and the capabilities each must always keep (so nobody is locked out).
_EDITABLE_SYSTEM_ROLES: dict[str, frozenset[str]] = {
    "watchstander": frozenset({"geoint.imagery.view"}),
    "customer_admin": frozenset({"geoint.imagery.view", "geoint.admin.users", "geoint.admin.system"}),
}


class AdminMixin:
    # ------------------------------------------------------------------------------------ invariants
    def _is_platform_admin(self, p: Principal) -> bool:
        return "platform_admin" in p.roles

    def _is_admin(self, p: Principal) -> bool:
        return bool(p.roles & ADMIN_ROLE_IDS)

    def _count_active_platform_admins(self, c: Conn, *, excluding: Optional[str] = None) -> int:
        sql = ("SELECT COUNT(DISTINCT u.user_id) FROM users u JOIN user_roles ur ON ur.user_id = u.user_id "
               "WHERE ur.role_id = 'platform_admin' AND u.status = 'active' AND (ur.expires_at IS NULL OR ur.expires_at > ?)")
        params: list[Any] = [iso(self._now())]
        if excluding:
            sql += " AND u.user_id <> ?"
            params.append(excluding)
        return int(c.scalar(sql, params) or 0)

    def _role_perms(self, c: Conn, role_id: str) -> set[str]:
        return {r["permission_id"] for r in c.query("SELECT permission_id FROM role_permissions WHERE role_id = ?", (role_id,))}

    def _check_role_assignable(self, c: Conn, actor: Principal, role_id: str) -> None:
        role = c.one("SELECT role_id FROM roles WHERE role_id = ?", (role_id,))
        if not role:
            raise NotFound(f"role {role_id!r} does not exist")
        if role_id == "platform_admin" and not self._is_platform_admin(actor):
            raise PermissionDenied("only a platform administrator may grant platform_admin", code="role_not_assignable")
        if role_id == "customer_admin" and not self._is_admin(actor):
            raise PermissionDenied("only an administrator may grant customer_admin", code="role_not_assignable")
        if not self._is_platform_admin(actor) and not self._role_perms(c, role_id) <= set(actor.permissions):
            raise PermissionDenied("you cannot grant a role that carries permissions you do not hold", code="privilege_escalation")

    def _bump(self, c: Conn, user_id: str) -> None:
        c.execute("UPDATE users SET grants_version = grants_version + 1, updated_at = ? WHERE user_id = ?", (iso(self._now()), user_id))
        self._sso_push(c, user_id)

    # ------------------------------------------------------------------------------------ users
    def _user_view(self, c: Conn, u: Mapping[str, Any]) -> dict[str, Any]:
        roles = self._user_role_rows(c, u["user_id"])
        try:
            attrs = json.loads(u.get("attributes_json") or "{}")
        except ValueError:
            attrs = {}
        locked_for = self.lock_seconds_left(c, u["email"]) if u["status"] == "active" else 0     # lockout is worked out from the failed attempts, not stored
        return {"user_id": u["user_id"], "email": u["email"], "full_name": u["full_name"], "status": "locked" if locked_for > 0 else u["status"],
                "locked_for_seconds": locked_for,
                "roles": [{"role_id": r["role_id"], "expires_at": r["expires_at"], "label": r["label"] or r["name"]} for r in roles],
                "must_change_password": bool(u["must_change_password"]), "attributes": attrs,
                "last_login_at": u["last_login_at"], "created_at": u["created_at"], "locked_until": u["locked_until"]}

    def list_users(self, *, q: str = "", status: str = "", limit: int = 100, offset: int = 0) -> dict[str, Any]:
        limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
        where, params = ["status <> 'deleted'"], []
        if q:
            where.append("(email LIKE ? OR LOWER(full_name) LIKE ?)")
            like = f"%{q.strip().lower()}%"
            params += [like, like]
        if status == "locked":                    # not a stored status: the active people whose wrong passwords currently lock them out
            where.append("status = 'active'")
        elif status:
            where.append("status = ?")
            params.append(status)
        with self.store.read() as c:
            if status == "locked":
                everyone = [self._user_view(c, r) for r in c.query(f"SELECT * FROM users WHERE {' AND '.join(where)} ORDER BY email", params)]
                locked = [v for v in everyone if v["status"] == "locked"]
                return {"total": len(locked), "items": locked[offset:offset + limit]}
            total = c.scalar(f"SELECT COUNT(*) FROM users WHERE {' AND '.join(where)}", params)
            rows = c.query(f"SELECT * FROM users WHERE {' AND '.join(where)} ORDER BY email LIMIT {limit} OFFSET {offset}", params)
            return {"total": int(total or 0), "items": [self._user_view(c, r) for r in rows]}

    def get_user(self, user_id: str) -> dict[str, Any]:
        with self.store.read() as c:
            return self._user_view(c, self._user(c, user_id))

    def create_user(self, actor: Principal, *, email: str, full_name: str, role_ids: Sequence[str] = (),
                    attributes: Optional[Mapping[str, Any]] = None, send_invite: bool = True, password: Optional[str] = None, ip: Optional[str] = None) -> dict[str, Any]:
        """Invite a user with one standard role and optional custom profiles, or create the account with a temporary password.

        The person must replace an administrator-set password at first sign-in. Every requested role is checked independently so
        combining profiles cannot grant the caller permissions they do not hold.
        """
        email = normalize_email(email)
        if not is_valid_login(email):
            raise PolicyViolation(f"a valid sign-in name is required: {LOGIN_RULE}", rule="email")
        full_name = (full_name or "").strip() or email          # the full name is optional: a username is enough
        if not 1 <= len(full_name) <= 200:
            raise PolicyViolation("full name is required (max 200 characters)", rule="full_name")
        attrs_json = json.dumps(dict(attributes or {}), sort_keys=True)
        if len(attrs_json.encode()) > MAX_ATTR_BYTES:
            raise PolicyViolation("attributes are too large", rule="attributes")
        user_id = new_id()
        pending: list[str] = []
        with self.store.tx() as c:
            if c.one("SELECT 1 AS x FROM users WHERE email = ? AND status <> 'deleted'", (email,)):
                raise Conflict("a user with this email already exists")
            granted: list[str] = []
            for rid in dict.fromkeys(role_ids):
                self._check_role_assignable(c, actor, rid)
                (pending if (self.settings.two_person_admin_grants and rid in ADMIN_ROLE_IDS) else granted).append(rid)
            now = iso(self._now())
            if password is not None:
                self.validate_new_password(password, email=email, full_name=full_name)
            c.execute("INSERT INTO users (user_id, customer_id, email, full_name, status, password_hash, must_change_password, attributes_json,"
                      " grants_version, created_at, updated_at) VALUES (?,?,?,?, 'invited', NULL, 0, ?, 1, ?, ?)",
                      (user_id, self.customer_id, email, full_name, attrs_json, now, now))
            for rid in granted:
                c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,NULL,?,?)", (user_id, rid, actor.subject, now))
            for rid in pending:
                c.execute("INSERT INTO role_grant_requests (request_id, user_id, role_id, requested_by, status, created_at) VALUES (?,?,?,?, 'pending', ?)",
                          (new_id(), user_id, rid, actor.subject, now))
            if password is not None:
                self._set_password(c, self._user(c, user_id), password, must_change=True)
                c.execute("UPDATE users SET status='active' WHERE user_id = ?", (user_id,))
                token = ""
            else:
                token = self._issue_token(c, user_id, "invite", timedelta(hours=self.settings.invitation_hours), actor.subject)
            self._audit(c, "admin.user.create", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"email": email, "roles": granted, "pending_roles": pending, "with_password": password is not None})
            view = self._user_view(c, self._user(c, user_id))
        sent, message = (False, "invite not emailed")
        if password is not None:
            message = "Account created with a temporary password; the person must change it when they first sign in."
        elif send_invite:
            sent, message = self._send_token_mail(email, full_name, token, "invite")
        return {"user": view, "invite_token": token, "email_sent": sent, "email_message": message, "pending_role_requests": pending}

    def update_user(self, actor: Principal, user_id: str, *, full_name: Optional[str] = None,
                    attributes: Optional[Mapping[str, Any]] = None, login: Optional[str] = None, ip: Optional[str] = None) -> dict[str, Any]:
        with self.store.tx() as c:
            u = self._user(c, user_id)
            if login is not None and normalize_email(login) != u["email"]:
                new_login = normalize_email(login)
                if not is_valid_login(new_login):
                    raise PolicyViolation(f"a valid sign-in name is required: {LOGIN_RULE}", rule="email")
                if c.one("SELECT 1 AS x FROM users WHERE email = ? AND user_id <> ?", (new_login, user_id)):
                    raise Conflict("that sign-in name is already taken")
                c.execute("UPDATE users SET email=?, updated_at=? WHERE user_id=?", (new_login, now_iso(), user_id))
                self._audit(c, "admin.user.rename", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                            details={"from": u["email"], "to": new_login})
            if full_name is not None:
                if not 1 <= len(full_name.strip()) <= 200:
                    raise PolicyViolation("full name is required (max 200 characters)")
                c.execute("UPDATE users SET full_name=?, updated_at=? WHERE user_id=?", (full_name.strip(), now_iso(), user_id))
            if attributes is not None:
                attrs_json = json.dumps(dict(attributes), sort_keys=True)
                if len(attrs_json.encode()) > MAX_ATTR_BYTES:
                    raise PolicyViolation("attributes are too large")
                c.execute("UPDATE users SET attributes_json=?, updated_at=? WHERE user_id=?", (attrs_json, now_iso(), user_id))
            self._sso_push(c, user_id)
            self._audit(c, "admin.user.update", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"full_name_changed": full_name is not None, "attributes_changed": attributes is not None})
            view = self._user_view(c, self._user(c, user_id))
        self.invalidate_user(user_id)
        return view

    def _guard_admin_target(self, c: Conn, actor: Principal, user_id: str, *, action: str) -> None:
        if user_id == actor.subject:
            raise PolicyViolation(f"you cannot {action} your own account", code="self_action")
        target_roles = {r["role_id"] for r in self._user_role_rows(c, user_id)}
        if "platform_admin" in target_roles and not self._is_platform_admin(actor):
            raise PermissionDenied("only a platform administrator may manage platform administrators", code="role_not_assignable")
        if "platform_admin" in target_roles and self._count_active_platform_admins(c, excluding=user_id) < 1:
            raise PolicyViolation("this is the last active platform administrator", code="last_admin")

    def set_status(self, actor: Principal, user_id: str, status: str, *, ip: Optional[str] = None) -> dict[str, Any]:
        if status not in ("active", "disabled"):
            raise PolicyViolation("status must be 'active' or 'disabled'")
        with self.store.tx() as c:
            u = self._user(c, user_id)
            if u["status"] == "invited":
                raise Conflict("the user has not accepted their invitation yet")
            if status == "disabled":
                self._guard_admin_target(c, actor, user_id, action="disable")
            elif "platform_admin" in {r["role_id"] for r in self._user_role_rows(c, user_id)} and not self._is_platform_admin(actor):
                raise PermissionDenied("only a platform administrator may manage platform administrators", code="role_not_assignable")
            c.execute("UPDATE users SET status=?, locked_until=NULL, updated_at=? WHERE user_id=?", (status, now_iso(), user_id))
            if status == "disabled":
                self.revoke_sessions(c, user_id, reason="user_disabled")
            self._sso_push(c, user_id)
            self._audit(c, f"admin.user.{'enable' if status == 'active' else 'disable'}", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject)
            view = self._user_view(c, self._user(c, user_id))
        self.invalidate_user(user_id)
        return view

    @staticmethod
    def _drop_unused_personal_roles(c: Any) -> None:
        """A person's own capability choice is a role named ``p_<id>``; once nobody holds it, it goes away with the person."""
        for r in c.query("SELECT role_id FROM roles WHERE is_system = 0 AND source = 'admin' AND substr(role_id, 1, 2) = 'p_'"):
            if int(c.scalar("SELECT COUNT(*) FROM user_roles WHERE role_id = ?", (r["role_id"],)) or 0) == 0:
                c.execute("DELETE FROM role_permissions WHERE role_id = ?", (r["role_id"],))
                c.execute("DELETE FROM roles WHERE role_id = ?", (r["role_id"],))

    def delete_user(self, actor: Principal, user_id: str, *, ip: Optional[str] = None) -> None:
        with self.store.tx() as c:
            u = self._user(c, user_id)
            self._guard_admin_target(c, actor, user_id, action="delete")
            self.revoke_sessions(c, user_id, reason="user_deleted")
            c.execute("DELETE FROM user_roles WHERE user_id = ?", (user_id,))
            c.execute("DELETE FROM user_region_grants WHERE user_id = ?", (user_id,))
            c.execute("DELETE FROM user_group_grants WHERE user_id = ?", (user_id,))
            c.execute("DELETE FROM mfa_totp WHERE user_id = ?", (user_id,))             # leftovers of the removed two-step sign-in, if any
            c.execute("DELETE FROM mfa_recovery_codes WHERE user_id = ?", (user_id,))
            c.execute("DELETE FROM one_time_tokens WHERE user_id = ?", (user_id,))
            self._drop_unused_personal_roles(c)
            c.execute("UPDATE users SET status='deleted', email=?, password_hash=NULL, deleted_at=?, updated_at=? WHERE user_id=?",
                      (f"deleted+{user_id}@invalid.local", now_iso(), now_iso(), user_id))
            self._sso_push(c, user_id)
            self._audit(c, "admin.user.delete", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject, details={"email": u["email"]})
        self.invalidate_user(user_id)

    def unlock_user(self, actor: Principal, user_id: str, *, ip: Optional[str] = None) -> None:
        with self.store.tx() as c:
            u = self._user(c, user_id)
            ident = crypto.hash_identifier(u["email"], self.secrets)
            c.execute("DELETE FROM login_attempts WHERE identifier_hash = ?", (ident,))
            c.execute("UPDATE users SET locked_until=NULL WHERE user_id=?", (user_id,))
            self._audit(c, "admin.user.unlock", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject)

    def admin_issue_reset(self, actor: Principal, user_id: str, *, send_email: bool = True, ip: Optional[str] = None) -> dict[str, Any]:
        with self.store.tx() as c:
            u = self._user(c, user_id)
            if user_id != actor.subject:
                if "platform_admin" in {r["role_id"] for r in self._user_role_rows(c, user_id)} and not self._is_platform_admin(actor):
                    raise PermissionDenied("only a platform administrator may reset a platform administrator", code="role_not_assignable")
            kind = "invite" if u["status"] == "invited" else "reset"
            ttl = timedelta(hours=self.settings.invitation_hours) if kind == "invite" else timedelta(minutes=self.settings.reset.minutes)
            token = self._issue_token(c, user_id, kind, ttl, actor.subject)
            if kind == "reset":
                # An administrator-issued reset is an immediate containment action:
                # the old password and every existing session stop working now.
                c.execute("UPDATE users SET password_hash=NULL, must_change_password=1, updated_at=? WHERE user_id=?", (now_iso(), user_id))
                self.revoke_sessions(c, user_id, reason="admin_password_reset")
            self._audit(c, "admin.user.reset_issued", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject, details={"kind": kind})
        self.invalidate_user(user_id)
        sent, msg = self._send_token_mail(u["email"], u["full_name"], token, kind) if send_email else (False, "not emailed")
        return {"token": token, "kind": kind, "email_sent": sent, "email_message": msg}

    def admin_revoke_sessions(self, actor: Principal, user_id: str, *, ip: Optional[str] = None) -> int:
        with self.store.tx() as c:
            self._user(c, user_id)
            n = self.revoke_sessions(c, user_id, reason="revoked_by_admin")
            self._audit(c, "admin.user.sessions_revoked", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject, details={"count": n})
        return n

    def list_all_sessions(self) -> list[dict[str, Any]]:
        """Return active interactive sessions without exposing session tokens or hashes."""
        now = now_iso()
        with self.store.read() as c:
            rows = c.query(
                """SELECT s.session_hash, s.user_id, u.email, u.full_name, s.ip, s.user_agent,
                          s.created_at, s.last_seen_at, s.expires_at, s.restricted
                     FROM sessions s JOIN users u ON u.user_id = s.user_id
                    WHERE s.revoked_at IS NULL AND s.expires_at > ?
                    ORDER BY s.last_seen_at DESC""",
                (now,),
            )
        return [
            {
                "id": row["session_hash"][:16],
                "user_id": row["user_id"],
                "email": row["email"],
                "full_name": row["full_name"],
                "ip": row["ip"],
                "user_agent": row["user_agent"],
                "created_at": row["created_at"],
                "last_seen_at": row["last_seen_at"],
                "expires_at": row["expires_at"],
                "restricted": row["restricted"],
            }
            for row in rows
        ]

    def admin_revoke_all_sessions(self, actor: Principal, *, except_current: bool = True, ip: Optional[str] = None) -> int:
        """Sign out every interactive session, normally preserving the administrator's current session."""
        with self.store.tx() as c:
            rows = c.query("SELECT session_hash FROM sessions WHERE revoked_at IS NULL AND expires_at > ?", (now_iso(),))
            keep = actor.session_hash if except_current else None
            targets = [row["session_hash"] for row in rows if not keep or row["session_hash"] != keep]
            for session_hash in targets:
                c.execute("UPDATE sessions SET revoked_at=?, revoked_reason='revoked_all_by_admin' WHERE session_hash=?", (now_iso(), session_hash))
            self._audit(c, "admin.sessions.revoke_all", "session", None, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"count": len(targets), "except_current": bool(keep)})
        self.invalidate_all()
        return len(targets)

    @staticmethod
    def _backup_status() -> dict[str, Any]:
        """Report only safe backup metadata; never return a server path or backup contents."""
        root = Path(os.environ.get("GEOINT_BACKUP_DIR", "").strip() or "/data/backups")
        try:   # the nightly backups (geoint-<date>) and the older compulsory ones (db-backup-<date>); a half-written one ends in .partial
            candidates = [p for p in root.glob("*") if p.is_dir() and p.name.startswith(("geoint-", "db-backup-")) and not p.name.endswith(".partial")]
        except OSError:
            candidates = []
        candidates.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        latest = candidates[0] if candidates else None
        verified = bool(latest and (latest / "MANIFEST.json").is_file() and (latest / "SHA256SUMS").is_file())
        age_hours = None
        created_at = None
        if latest:
            try:
                mtime = latest.stat().st_mtime
                from datetime import datetime, timezone
                created_at = datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds")
                age_hours = max(0, round((time.time() - mtime) / 3600, 1))
            except OSError:
                latest = None
        return {"configured": root.is_dir(), "count": len(candidates), "latest": {
            "name": latest.name if latest else None,
            "created_at": created_at,
            "age_hours": age_hours,
            "verified": verified,
        }}

    # ------------------------------------------------------------------------------------ roles
    def list_roles(self, actor: Optional[Principal] = None) -> list[dict[str, Any]]:
        """Every role; with ``actor`` each also says whether that person may give it to someone (the Super admin role: only a Super admin)."""
        with self.store.read() as c:
            roles = c.query("SELECT * FROM roles ORDER BY is_system DESC, role_id")
            perms: dict[str, list[str]] = {}
            for r in c.query("SELECT role_id, permission_id FROM role_permissions ORDER BY permission_id"):
                perms.setdefault(r["role_id"], []).append(r["permission_id"])
            members = {r["role_id"]: int(r["n"]) for r in c.query("SELECT role_id, COUNT(*) AS n FROM user_roles GROUP BY role_id")}
            customized = {str(r["key"])[len(_OVERRIDE_PREFIX):] for r in c.query("SELECT key FROM kv WHERE key LIKE ?", (_OVERRIDE_PREFIX + "%",))}

            def may_give(role_id: str) -> bool:
                if actor is None:
                    return True
                try:
                    self._check_role_assignable(c, actor, role_id)
                    return True
                except (PermissionDenied, NotFound):
                    return False
            assignable = {r["role_id"]: may_give(r["role_id"]) for r in roles}
        return [{"assignable": assignable[r["role_id"]], "role_id": r["role_id"], "name": r["name"], "label": r["label"], "description": r["description"], "source": r["source"],
                 "is_system": bool(r["is_system"]), "region_scope": r["region_scope"], "permissions": perms.get(r["role_id"], []),
                 "members": members.get(r["role_id"], 0), "customized": r["role_id"] in customized, "editable": bool(not r["is_system"] or r["role_id"] in _EDITABLE_SYSTEM_ROLES)} for r in roles]

    def list_permissions(self) -> list[dict[str, Any]]:
        with self.store.read() as c:
            return c.query("SELECT permission_id, owner, category, description FROM permissions ORDER BY category, permission_id")

    def create_role(self, actor: Principal, *, role_id: str, name: str, label: str = "", description: str = "",
                    permissions: Sequence[str], region_scope: str = "granted", ip: Optional[str] = None) -> dict[str, Any]:
        if not _ROLE_ID_RE.match(role_id or ""):
            raise PolicyViolation("role id must be lower-case letters, digits and underscores (3-41 chars)")
        if region_scope not in ("granted", "all"):
            raise PolicyViolation("region_scope must be 'granted' or 'all'")
        perms = set(permissions)
        unknown = perms - self._universe
        if unknown:
            raise PolicyViolation(f"unknown permissions: {sorted(unknown)}")
        if not perms:
            raise PolicyViolation("a role needs at least one permission")
        if not self._is_platform_admin(actor):
            if not perms <= set(actor.permissions):
                raise PermissionDenied("you cannot create a role with permissions you do not hold", code="privilege_escalation")
            if region_scope == "all" and actor.region_scope != "all":
                raise PermissionDenied("you cannot create a role with wider region access than you have", code="privilege_escalation")
        with self.store.tx() as c:
            if c.one("SELECT 1 AS x FROM roles WHERE role_id = ?", (role_id,)):
                raise Conflict("a role with this id already exists")
            c.execute("INSERT INTO roles (role_id, name, label, description, source, is_system, region_scope) VALUES (?,?,?,?,'admin',0,?)",
                      (role_id, name.strip() or role_id, label.strip() or None, description.strip() or None, region_scope))
            for pid in sorted(perms):
                c.execute("INSERT INTO role_permissions (role_id, permission_id) VALUES (?,?)", (role_id, pid))
            self._audit(c, "admin.role.create", "role", role_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"permissions": sorted(perms), "region_scope": region_scope})
        return next(r for r in self.list_roles() if r["role_id"] == role_id)

    def _update_system_role(self, c: Conn, actor: Principal, role: Mapping[str, Any], *, permissions: Optional[Sequence[str]], name: Optional[str],
                            label: Optional[str], description: Optional[str], region_scope: Optional[str], ip: Optional[str]) -> dict[str, Any]:
        """A standard role keeps its name and place visibility; an administrator may change which capabilities it carries.

        The choice is stored (``kv``) so it survives restarts, and "Back to default" removes it. The Super admin role is fixed, and the
        capabilities that keep the console reachable cannot be taken away."""
        role_id = role["role_id"]
        if role_id not in _EDITABLE_SYSTEM_ROLES:
            raise PermissionDenied("this role is fixed by the product and cannot be edited", code="system_role")
        if any(v is not None for v in (name, label, description, region_scope)):
            raise PermissionDenied("system roles keep their name and place visibility; only the capabilities of a standard role can be changed", code="system_role")
        if permissions is None:
            raise PolicyViolation("choose the capabilities of the role")
        perms = set(permissions)
        unknown = perms - self._universe
        if unknown:
            raise PolicyViolation(f"unknown permissions: {sorted(unknown)}")
        missing = _EDITABLE_SYSTEM_ROLES[role_id] - perms
        if missing:
            raise PolicyViolation(f"this role must keep: {', '.join(sorted(missing))}")
        if not self._is_platform_admin(actor) and not perms <= set(actor.permissions):
            raise PermissionDenied("you cannot grant permissions you do not hold", code="privilege_escalation")
        c.execute("DELETE FROM role_permissions WHERE role_id = ?", (role_id,))
        for pid in sorted(perms):
            c.execute("INSERT INTO role_permissions (role_id, permission_id) VALUES (?,?)", (role_id, pid))
        key = _OVERRIDE_PREFIX + role_id
        c.execute("DELETE FROM kv WHERE key = ?", (key,))
        c.execute("INSERT INTO kv (key, value) VALUES (?,?)", (key, json.dumps(sorted(perms))))
        for u in c.query("SELECT user_id FROM user_roles WHERE role_id = ?", (role_id,)):
            self._bump(c, u["user_id"])
        self._audit(c, "admin.role.update", "role", role_id, actor=actor.actor, ip=ip, user_id=actor.subject, details={"permissions": sorted(perms), "standard_role": True})
        self.invalidate_all()
        return next(r for r in self.list_roles() if r["role_id"] == role_id)

    def reset_role(self, actor: Principal, role_id: str, *, ip: Optional[str] = None) -> dict[str, Any]:
        """Put a standard role back to what the product defines."""
        with self.store.tx() as c:
            role = c.one("SELECT * FROM roles WHERE role_id = ?", (role_id,))
            if not role:
                raise NotFound("role not found")
            if not role["is_system"] or role_id not in _EDITABLE_SYSTEM_ROLES:
                raise PermissionDenied("this role is fixed by the product", code="system_role")
            template = next((t for t in self.policy.roles() if t.role_id == role_id), None)
            if template is None:
                raise NotFound("role not found")
            perms = expand_role_permissions(template, self._universe)
            if not self._is_platform_admin(actor) and not perms <= set(actor.permissions):
                raise PermissionDenied("you cannot grant permissions you do not hold", code="privilege_escalation")
            c.execute("DELETE FROM kv WHERE key = ?", (_OVERRIDE_PREFIX + role_id,))
            c.execute("DELETE FROM role_permissions WHERE role_id = ?", (role_id,))
            for pid in sorted(perms):
                c.execute("INSERT INTO role_permissions (role_id, permission_id) VALUES (?,?)", (role_id, pid))
            for u in c.query("SELECT user_id FROM user_roles WHERE role_id = ?", (role_id,)):
                self._bump(c, u["user_id"])
            self._audit(c, "admin.role.reset", "role", role_id, actor=actor.actor, ip=ip, user_id=actor.subject)
        self.invalidate_all()
        return next(r for r in self.list_roles() if r["role_id"] == role_id)

    def update_role(self, actor: Principal, role_id: str, *, name: Optional[str] = None, label: Optional[str] = None,
                    description: Optional[str] = None, permissions: Optional[Sequence[str]] = None,
                    region_scope: Optional[str] = None, ip: Optional[str] = None) -> dict[str, Any]:
        with self.store.tx() as c:
            role = c.one("SELECT * FROM roles WHERE role_id = ?", (role_id,))
            if not role:
                raise NotFound("role not found")
            if role["is_system"]:
                return self._update_system_role(c, actor, role, permissions=permissions, name=name, label=label, description=description,
                                                region_scope=region_scope, ip=ip)
            if permissions is not None:
                perms = set(permissions)
                if perms - self._universe:
                    raise PolicyViolation(f"unknown permissions: {sorted(perms - self._universe)}")
                if not perms:
                    raise PolicyViolation("a role needs at least one permission")
                if not self._is_platform_admin(actor) and not perms <= set(actor.permissions):
                    raise PermissionDenied("you cannot grant permissions you do not hold", code="privilege_escalation")
                c.execute("DELETE FROM role_permissions WHERE role_id = ?", (role_id,))
                for pid in sorted(perms):
                    c.execute("INSERT INTO role_permissions (role_id, permission_id) VALUES (?,?)", (role_id, pid))
            if region_scope is not None:
                if region_scope not in ("granted", "all"):
                    raise PolicyViolation("region_scope must be 'granted' or 'all'")
                if region_scope == "all" and not self._is_platform_admin(actor) and actor.region_scope != "all":
                    raise PermissionDenied("you cannot widen region access beyond your own", code="privilege_escalation")
                c.execute("UPDATE roles SET region_scope=? WHERE role_id=?", (region_scope, role_id))
            for col, val in (("name", name), ("label", label), ("description", description)):
                if val is not None:
                    c.execute(f"UPDATE roles SET {col}=? WHERE role_id=?", (val.strip() or None, role_id))
            for u in c.query("SELECT user_id FROM user_roles WHERE role_id = ?", (role_id,)):
                self._bump(c, u["user_id"])
            self._audit(c, "admin.role.update", "role", role_id, actor=actor.actor, ip=ip, user_id=actor.subject)
        self.invalidate_all()
        return next(r for r in self.list_roles() if r["role_id"] == role_id)

    def delete_role(self, actor: Principal, role_id: str, *, ip: Optional[str] = None) -> None:
        with self.store.tx() as c:
            role = c.one("SELECT * FROM roles WHERE role_id = ?", (role_id,))
            if not role:
                raise NotFound("role not found")
            if role["is_system"]:
                raise PermissionDenied("system roles cannot be deleted", code="system_role")
            if int(c.scalar("SELECT COUNT(*) FROM user_roles WHERE role_id = ?", (role_id,)) or 0) > 0:
                raise Conflict("the role is still assigned to users")
            c.execute("DELETE FROM role_permissions WHERE role_id = ?", (role_id,))
            c.execute("DELETE FROM roles WHERE role_id = ?", (role_id,))
            self._audit(c, "admin.role.delete", "role", role_id, actor=actor.actor, ip=ip, user_id=actor.subject)

    def set_user_roles(self, actor: Principal, user_id: str, roles: Sequence[Mapping[str, Any]], *, ip: Optional[str] = None) -> dict[str, Any]:
        wanted: dict[str, Optional[str]] = {}
        for r in roles:
            rid = r.get("role_id")
            exp = r.get("expires_at")
            if not isinstance(rid, str):
                raise PolicyViolation("each role needs a role_id")
            if exp:
                try:
                    parsed = parse_iso(exp)
                except ValueError:
                    raise PolicyViolation("expires_at must be an ISO-8601 UTC timestamp like 2027-01-31T00:00:00.000000Z")
                if parsed <= self._now() or parsed > self._now() + timedelta(days=365 * 5):
                    raise PolicyViolation("expires_at must be in the future and within 5 years")
            wanted[rid] = exp or None
        pending: list[str] = []
        with self.store.tx() as c:
            self._user(c, user_id)
            current = {r["role_id"]: r["expires_at"] for r in self._user_role_rows(c, user_id)}
            added = [r for r in wanted if r not in current]
            removed = [r for r in current if r not in wanted]
            changed_exp = [r for r in wanted if r in current and current[r] != wanted[r]]
            for rid in added + changed_exp:
                self._check_role_assignable(c, actor, rid)
            for rid in removed:
                if rid in ADMIN_ROLE_IDS:
                    if user_id == actor.subject:
                        raise PolicyViolation("you cannot remove your own administrator role", code="self_action")
                    if rid == "platform_admin":
                        if not self._is_platform_admin(actor):
                            raise PermissionDenied("only a platform administrator may remove platform_admin", code="role_not_assignable")
                        if self._count_active_platform_admins(c, excluding=user_id) < 1:
                            raise PolicyViolation("this is the last active platform administrator", code="last_admin")
                    elif not self._is_admin(actor):
                        raise PermissionDenied("only an administrator may remove customer_admin", code="role_not_assignable")
            now = iso(self._now())
            for rid in removed:
                c.execute("DELETE FROM user_roles WHERE user_id = ? AND role_id = ?", (user_id, rid))
            for rid in changed_exp:
                c.execute("UPDATE user_roles SET expires_at = ? WHERE user_id = ? AND role_id = ?", (wanted[rid], user_id, rid))
            for rid in added:
                if self.settings.two_person_admin_grants and rid in ADMIN_ROLE_IDS:
                    if wanted[rid]:
                        # the request does not carry a date: approving it would make the role permanent, so it is refused up front
                        raise PolicyViolation("An administrator role that needs a second administrator's approval cannot have an expiry date", rule="admin_role_expiry")
                    c.execute("INSERT INTO role_grant_requests (request_id, user_id, role_id, requested_by, status, created_at) VALUES (?,?,?,?, 'pending', ?)",
                              (new_id(), user_id, rid, actor.subject, now))
                    pending.append(rid)
                    continue
                c.execute("DELETE FROM user_roles WHERE user_id = ? AND role_id = ?", (user_id, rid))
                c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                          (user_id, rid, wanted[rid], actor.subject, now))
            self._bump(c, user_id)
            self._audit(c, "admin.user.roles", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"added": [r for r in added if r not in pending], "removed": removed, "pending": pending, "expiry_changed": changed_exp})
            view = self._user_view(c, self._user(c, user_id))
        self.invalidate_user(user_id)
        return {"user": view, "pending_role_requests": pending}

    def list_role_requests(self, status: str = "pending") -> list[dict[str, Any]]:
        with self.store.read() as c:
            return c.query("SELECT q.*, u.email AS user_email, rq.email AS requested_by_email, COALESCE(r.label, r.name, q.role_id) AS role_label "
                           "FROM role_grant_requests q JOIN users u ON u.user_id = q.user_id "
                           "LEFT JOIN users rq ON rq.user_id = q.requested_by LEFT JOIN roles r ON r.role_id = q.role_id "
                           "WHERE q.status = ? ORDER BY q.created_at DESC", (status,))

    def decide_role_request(self, actor: Principal, request_id: str, *, approve: bool, ip: Optional[str] = None) -> None:
        with self.store.tx() as c:
            req = c.one("SELECT * FROM role_grant_requests WHERE request_id = ?", (request_id,))
            if not req or req["status"] != "pending":
                raise NotFound("request not found or already decided")
            if req["requested_by"] == actor.subject:
                raise PermissionDenied("a different administrator must decide this request (two-person rule)", code="two_person_rule")
            if approve:
                self._check_role_assignable(c, actor, req["role_id"])
                c.execute("DELETE FROM user_roles WHERE user_id = ? AND role_id = ?", (req["user_id"], req["role_id"]))
                c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,NULL,?,?)",
                          (req["user_id"], req["role_id"], req["requested_by"], iso(self._now())))
                self._bump(c, req["user_id"])
            c.execute("UPDATE role_grant_requests SET status=?, decided_by=?, decided_at=? WHERE request_id=?",
                      ("approved" if approve else "rejected", actor.subject, iso(self._now()), request_id))
            self._audit(c, "admin.role_request." + ("approve" if approve else "reject"), "user", req["user_id"], actor=actor.actor, ip=ip,
                        user_id=actor.subject, details={"role": req["role_id"], "requested_by": req["requested_by"]})
        self.invalidate_user(req["user_id"])

    # ------------------------------------------------------------------------------------ regions
    def list_regions(self) -> list[dict[str, Any]]:
        seen: dict[int, dict[str, Any]] = {}
        for row in self.location_lookup():
            try:
                lid = int(row["location_id"])
            except (KeyError, TypeError, ValueError):
                continue
            seen.setdefault(lid, {"location_id": lid, "location_name": row.get("location_name") or str(lid)})
        return sorted(seen.values(), key=lambda r: str(r["location_name"]).lower())

    def _known_location_ids(self) -> Optional[set[int]]:
        regions = self.list_regions()
        return {r["location_id"] for r in regions} if regions else None

    def list_groups(self) -> list[dict[str, Any]]:
        with self.store.read() as c:
            groups = c.query("SELECT * FROM region_groups ORDER BY name")
            counts = {r["group_id"]: int(r["n"]) for r in c.query("SELECT group_id, COUNT(*) AS n FROM region_group_members GROUP BY group_id")}
            users = {r["group_id"]: int(r["n"]) for r in c.query("SELECT group_id, COUNT(*) AS n FROM user_group_grants GROUP BY group_id")}
        return [{**g, "member_count": counts.get(g["group_id"], 0), "user_count": users.get(g["group_id"], 0)} for g in groups]

    def get_group(self, group_id: str) -> dict[str, Any]:
        with self.store.read() as c:
            g = c.one("SELECT * FROM region_groups WHERE group_id = ?", (group_id,))
            if not g:
                raise NotFound("group not found")
            g["location_ids"] = sorted(int(r["location_id"]) for r in c.query("SELECT location_id FROM region_group_members WHERE group_id = ?", (group_id,)))
        return g

    def create_group(self, actor: Principal, *, name: str, description: str = "", location_ids: Sequence[int] = (), ip: Optional[str] = None) -> dict[str, Any]:
        if not _NAME_RE.match(name or ""):
            raise PolicyViolation("group name must be 2-64 characters (letters, digits, space . _ -)")
        gid = new_id()
        with self.store.tx() as c:
            if c.one("SELECT 1 AS x FROM region_groups WHERE name = ?", (name,)):
                raise Conflict("a group with this name already exists")
            c.execute("INSERT INTO region_groups (group_id, name, description, source) VALUES (?,?,?, 'admin')", (gid, name, description.strip() or None))
            self._set_members(c, gid, location_ids)
            self._audit(c, "admin.group.create", "region_group", gid, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"name": name, "members": len(list(location_ids))})
        return self.get_group(gid)

    def _validated_locations(self, ids: Iterable[Any]) -> list[int]:
        out: list[int] = []
        for i in ids:
            if isinstance(i, bool) or not isinstance(i, (int, str)) or not str(i).lstrip("-").isdigit():
                raise PolicyViolation(f"invalid location id {i!r}")
            out.append(int(i))
        known = self._known_location_ids()
        if known is not None:
            unknown = sorted(set(out) - known)
            if unknown:
                raise PolicyViolation(f"unknown locations: {unknown[:10]}")
        return sorted(set(out))

    def _set_members(self, c: Conn, group_id: str, ids: Iterable[Any]) -> None:
        clean = self._validated_locations(ids)
        c.execute("DELETE FROM region_group_members WHERE group_id = ?", (group_id,))
        for lid in clean:
            c.execute("INSERT INTO region_group_members (group_id, location_id) VALUES (?,?)", (group_id, lid))

    def update_group(self, actor: Principal, group_id: str, *, name: Optional[str] = None, description: Optional[str] = None,
                     location_ids: Optional[Sequence[int]] = None, ip: Optional[str] = None) -> dict[str, Any]:
        with self.store.tx() as c:
            g = c.one("SELECT * FROM region_groups WHERE group_id = ?", (group_id,))
            if not g:
                raise NotFound("group not found")
            if name is not None:
                if not _NAME_RE.match(name):
                    raise PolicyViolation("group name must be 2-64 characters")
                if c.one("SELECT 1 AS x FROM region_groups WHERE name = ? AND group_id <> ?", (name, group_id)):
                    raise Conflict("a group with this name already exists")
                c.execute("UPDATE region_groups SET name=? WHERE group_id=?", (name, group_id))
            if description is not None:
                c.execute("UPDATE region_groups SET description=? WHERE group_id=?", (description.strip() or None, group_id))
            if location_ids is not None:
                self._set_members(c, group_id, location_ids)
                for u in c.query("SELECT user_id FROM user_group_grants WHERE group_id = ?", (group_id,)):
                    self._bump(c, u["user_id"])
            self._audit(c, "admin.group.update", "region_group", group_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"members_changed": location_ids is not None})
        self.invalidate_all()
        return self.get_group(group_id)

    def delete_group(self, actor: Principal, group_id: str, *, ip: Optional[str] = None) -> None:
        with self.store.tx() as c:
            if not c.one("SELECT 1 AS x FROM region_groups WHERE group_id = ?", (group_id,)):
                raise NotFound("group not found")
            for u in c.query("SELECT user_id FROM user_group_grants WHERE group_id = ?", (group_id,)):
                self._bump(c, u["user_id"])
            c.execute("DELETE FROM region_group_members WHERE group_id = ?", (group_id,))
            c.execute("DELETE FROM user_group_grants WHERE group_id = ?", (group_id,))
            c.execute("DELETE FROM region_groups WHERE group_id = ?", (group_id,))
            self._audit(c, "admin.group.delete", "region_group", group_id, actor=actor.actor, ip=ip, user_id=actor.subject)
        self.invalidate_all()

    def get_user_regions(self, user_id: str) -> dict[str, Any]:
        with self.store.read() as c:
            self._user(c, user_id)
            direct = c.query("SELECT location_id, expires_at FROM user_region_grants WHERE user_id = ? ORDER BY location_id", (user_id,))
            groups = c.query("SELECT g.group_id, gg.expires_at, g.name FROM user_group_grants gg JOIN region_groups g ON g.group_id = gg.group_id "
                             "WHERE gg.user_id = ? ORDER BY g.name", (user_id,))
            effective = sorted(self._effective_locations(c, user_id))
            all_scope = any(r["region_scope"] == "all" for r in self._user_role_rows(c, user_id))
        return {"direct": direct, "groups": groups, "effective_location_ids": effective, "region_scope": "all" if all_scope else "granted"}

    def set_user_regions(self, actor: Principal, user_id: str, *, direct: Sequence[Mapping[str, Any]] = (),
                         groups: Sequence[Mapping[str, Any]] = (), ip: Optional[str] = None) -> dict[str, Any]:
        def exp_of(item: Mapping[str, Any]) -> Optional[str]:
            e = item.get("expires_at")
            if not e:
                return None
            try:
                p = parse_iso(e)
            except ValueError:
                raise PolicyViolation("expires_at must be an ISO-8601 UTC timestamp")
            if p <= self._now():
                raise PolicyViolation("expires_at must be in the future")
            return e

        loc_ids = self._validated_locations([d.get("location_id") for d in direct])
        by_loc = {int(d["location_id"]): exp_of(d) for d in direct}
        with self.store.tx() as c:
            self._user(c, user_id)
            valid_groups = {g["group_id"] for g in c.query("SELECT group_id FROM region_groups")}
            for g in groups:
                if g.get("group_id") not in valid_groups:
                    raise NotFound(f"group {g.get('group_id')!r} does not exist")
            now = iso(self._now())
            c.execute("DELETE FROM user_region_grants WHERE user_id = ?", (user_id,))
            c.execute("DELETE FROM user_group_grants WHERE user_id = ?", (user_id,))
            for lid in loc_ids:
                c.execute("INSERT INTO user_region_grants (user_id, location_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                          (user_id, lid, by_loc[lid], actor.subject, now))
            for g in groups:
                c.execute("INSERT INTO user_group_grants (user_id, group_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                          (user_id, g["group_id"], exp_of(g), actor.subject, now))
            self._bump(c, user_id)
            self._audit(c, "admin.user.regions", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"direct": len(loc_ids), "groups": len(groups)})
        self.invalidate_user(user_id)
        return self.get_user_regions(user_id)

    # ------------------------------------------------------------------------------------ administrator scope
    def _scope_view(self, c: Conn, user_id: str, attrs: Mapping[str, Any]) -> dict[str, Any]:
        mode = "managed" if attrs.get("admin_scope") == "managed" else "all"
        ids = self._managed_ids_of(dict(attrs))
        rows = []
        if ids:
            marks = ",".join("?" for _ in ids)
            rows = c.query(f"SELECT user_id, email, full_name, status FROM users WHERE user_id IN ({marks}) AND status <> 'deleted' ORDER BY email", tuple(ids))
        return {"user_id": user_id, "mode": mode, "managed_users": rows}

    def get_admin_scope(self, user_id: str) -> dict[str, Any]:
        with self.store.read() as c:
            u = self._user(c, user_id)
            try:
                attrs = json.loads(u.get("attributes_json") or "{}")
            except ValueError:
                attrs = {}
            return self._scope_view(c, user_id, attrs)

    def set_admin_scope(self, actor: Principal, user_id: str, *, mode: str, managed_users: Sequence[str] = (), ip: Optional[str] = None) -> dict[str, Any]:
        """Limit an administrator to themself and the users assigned to them (``mode='managed'``), or give back the view of every place (``'all'``).

        Only a platform administrator may do this (an administrator must not be able to widen their own view), and a platform administrator is never limited."""
        if not self._is_platform_admin(actor):
            raise PermissionDenied("only a platform administrator may change what an administrator can see", code="admin_scope_platform_only")
        if mode not in {"all", "managed"}:
            raise PolicyViolation("mode must be 'all' or 'managed'")
        wanted = list(dict.fromkeys(str(v) for v in managed_users))
        if len(wanted) > 500:
            raise PolicyViolation("an administrator can be assigned at most 500 users")
        with self.store.tx() as c:
            u = self._user(c, user_id)
            roles = self._user_role_rows(c, user_id)
            if mode == "managed":
                if any(r["role_id"] == "platform_admin" for r in roles):
                    raise PolicyViolation("a platform administrator always sees every place and cannot be limited")
                if not any(r["region_scope"] == "all" for r in roles):
                    raise PolicyViolation("only an administrator (a role that sees every place) can be limited to assigned users; other people are limited by the sectors they are given")
                if user_id in wanted:
                    raise PolicyViolation("an administrator cannot be assigned to themself; their own places are always included")
                found = {r["user_id"] for r in c.query(f"SELECT user_id FROM users WHERE user_id IN ({','.join('?' for _ in wanted)}) AND status <> 'deleted'", tuple(wanted))} if wanted else set()
                missing = [w for w in wanted if w not in found]
                if missing:
                    raise NotFound(f"user {missing[0]!r} does not exist")
            try:
                attrs = json.loads(u.get("attributes_json") or "{}")
            except ValueError:
                attrs = {}
            if mode == "managed":
                attrs["admin_scope"], attrs["managed_users"] = "managed", wanted
            else:
                attrs.pop("admin_scope", None)
                attrs.pop("managed_users", None)
            c.execute("UPDATE users SET attributes_json = ?, updated_at = ? WHERE user_id = ?", (json.dumps(attrs), iso(self._now()), user_id))
            self._bump(c, user_id)
            self._audit(c, "admin.user.scope", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject, details={"mode": mode, "managed_count": len(wanted)})
            view = self._scope_view(c, user_id, attrs)
        self.invalidate_user(user_id)
        return view

    def grant_created_locations(self, user_id: str, location_ids: Sequence[int]) -> None:
        """The person who added these places can see them, whatever the sectors an administrator gave them (kept; never removes a grant)."""
        ids = sorted({int(i) for i in location_ids})
        if not ids:
            return
        with self.store.tx() as c:
            if not c.one("SELECT 1 AS x FROM users WHERE user_id = ?", (user_id,)):
                return
            now = iso(self._now())
            for lid in ids:
                if not c.one("SELECT 1 AS x FROM user_region_grants WHERE user_id = ? AND location_id = ?", (user_id, lid)):
                    c.execute("INSERT INTO user_region_grants (user_id, location_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                              (user_id, lid, None, "self:added-place", now))
            self._bump(c, user_id)
            self._audit(c, "access.region.granted_to_adder", "user", user_id, actor="system", user_id=user_id, details={"locations": ids[:50], "count": len(ids)})
        self.invalidate_user(user_id)

    def reconcile_regions(self, actor: Principal, *, ip: Optional[str] = None) -> dict[str, int]:
        known = self._known_location_ids()
        if not known:
            raise PolicyViolation("the location registry returned no locations; refusing to reconcile")
        marks = ",".join("?" for _ in known)
        with self.store.tx() as c:
            a = c.execute(f"DELETE FROM user_region_grants WHERE location_id NOT IN ({marks})", tuple(known))
            b = c.execute(f"DELETE FROM region_group_members WHERE location_id NOT IN ({marks})", tuple(known))
            c.execute("UPDATE users SET grants_version = grants_version + 1")
            self._audit(c, "admin.regions.reconcile", "region", None, actor=actor.actor, ip=ip, user_id=actor.subject, details={"grants": a, "members": b})
        self.invalidate_all()
        return {"grants_removed": a, "group_members_removed": b}

    # ------------------------------------------------------------------------------------ alert read state
    def mark_alerts_read(self, user_id: str, alert_ids: Sequence[str]) -> int:
        n = 0
        with self.store.tx() as c:
            for aid in dict.fromkeys(str(a) for a in alert_ids):
                if not c.one("SELECT 1 AS x FROM alert_reads WHERE user_id = ? AND alert_id = ?", (user_id, aid)):
                    c.execute("INSERT INTO alert_reads (user_id, alert_id, read_at) VALUES (?,?,?)", (user_id, aid, now_iso()))
                    n += 1
        return n

    def all_read_alert_ids(self, user_id: str) -> set[str]:
        with self.store.read() as c:
            return {r["alert_id"] for r in c.query("SELECT alert_id FROM alert_reads WHERE user_id = ?", (user_id,))}

    def active_user_emails(self) -> set[str]:
        with self.store.read() as c:
            return {r["email"] for r in c.query("SELECT email FROM users WHERE status IN ('active', 'invited')")}

    def read_alert_ids(self, user_id: str, alert_ids: Sequence[str]) -> set[str]:
        ids = [str(a) for a in alert_ids]
        if not ids:
            return set()
        marks = ",".join("?" for _ in ids)
        with self.store.read() as c:
            return {r["alert_id"] for r in c.query(f"SELECT alert_id FROM alert_reads WHERE user_id = ? AND alert_id IN ({marks})", (user_id, *ids))}

    # ------------------------------------------------------------------------------------ bootstrap
    def bootstrap_admin(self, email: str, password: str, full_name: str = "Administrator", *, source: str = "bootstrap",
                        allow_existing: bool = False) -> dict[str, Any]:
        """Create a ``platform_admin``. By default only the first one (no users yet); ``allow_existing`` is the operator's
        recovery path (CLI ``add-admin``: nobody can sign in any more) and is audited as such."""
        email = normalize_email(email)
        if not is_valid_login(email):
            raise PolicyViolation(f"a valid sign-in name is required: {LOGIN_RULE}")
        with self.store.tx() as c:
            if (c.scalar("SELECT COUNT(*) FROM users") or 0) > 0 and not allow_existing:
                raise Conflict("users already exist; bootstrap is only allowed on an empty store")
            if allow_existing and c.one("SELECT 1 AS x FROM users WHERE email = ?", (email,)):
                raise Conflict("a user with this email already exists (use issue-reset to give them a new password)")
            self.validate_new_password(password, email=email, full_name=full_name)
            uid, now = new_id(), iso(self._now())
            c.execute("INSERT INTO users (user_id, customer_id, email, full_name, status, password_hash, password_changed_at, must_change_password,"
                      " attributes_json, grants_version, created_at, updated_at) VALUES (?,?,?,?, 'active', ?, ?, 1, '{}', 1, ?, ?)",
                      (uid, self.customer_id, email, full_name, crypto.hash_password(password, self.secrets), now, now, now))
            c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?, 'platform_admin', NULL, 'system', ?)", (uid, now))
            self._audit(c, "system.add_admin" if allow_existing else "system.bootstrap_admin", "user", uid, actor=f"system:{source}", details={"email": email})
            return {"user_id": uid, "email": email}

    # ------------------------------------------------------------------------------------ audit & system
    def system_info(self) -> dict[str, Any]:
        with self.store.read() as c:
            users = {r["status"]: int(r["n"]) for r in c.query("SELECT status, COUNT(*) AS n FROM users GROUP BY status")}
            sessions = int(c.scalar("SELECT COUNT(*) FROM sessions WHERE revoked_at IS NULL AND expires_at > ?", (now_iso(),)) or 0)
            head = c.one("SELECT last_seq, last_hash FROM audit_head WHERE id = 1")
            anchor = c.one("SELECT anchor_date, last_seq FROM audit_anchor ORDER BY anchor_date DESC LIMIT 1")
            version = c.scalar("SELECT MAX(version) FROM schema_version")
        s = self.settings
        return {
            "module": self.module_id, "customer": self.customer_id, "mode": s.mode, "protect_core_gis": s.protect_core_gis,
            "store": {"engine": s.store.engine, "schema_version": version}, "users": users, "active_sessions": sessions,
            "audit": {"last_seq": head["last_seq"] if head else 0, "last_anchor": anchor},
            "policy": {"password_min_length": s.password.min_length,
                       "password_max_length": s.password.max_length, "reset_minutes": s.reset.minutes, "invitation_hours": s.invitation_hours,
                       "session_idle_hours": s.session.idle_hours, "session_absolute_days": s.session.absolute_days,
                       "lockout_max_failures": s.lockout.max_failures, "two_person_admin_grants": s.two_person_admin_grants,
                       "external_email_recipients": s.external_email_recipients, "ip_allowlist": list(s.ip_allowlist)},
            "secrets": {"pepper_keys": len(self.secrets.peppers), "pepper_rotation_pending": len(self.secrets.peppers) > 1},
            "backup": self._backup_status(),
        }

    def _purge_login_attempts(self, c: Conn, cutoff: str) -> int:
        """Delete the sign-in attempts older than ``cutoff``.

        DuckDB can end up with a primary-key index that lacks entries for some rows (after an unclean shutdown). A plain DELETE of such
        a row then raises a FATAL error that invalidates the whole database for the process, so the service could not start at all.
        On DuckDB the table is therefore rebuilt from the rows to keep (always consistent); other engines use a plain DELETE."""
        if c.dialect != "duckdb":
            return c.execute("DELETE FROM login_attempts WHERE created_at < ?", (cutoff,))
        old = int(c.scalar("SELECT COUNT(*) FROM login_attempts WHERE created_at < ?", (cutoff,)) or 0)
        if old == 0:
            return 0
        c.execute("CREATE TEMP TABLE _keep_login_attempts AS SELECT id, identifier_hash, ip, success, reason, created_at FROM login_attempts WHERE created_at >= ?", (cutoff,))
        c.execute("DROP TABLE login_attempts")
        c.execute("CREATE TABLE login_attempts (id TEXT PRIMARY KEY, identifier_hash TEXT NOT NULL, ip TEXT, success INTEGER NOT NULL, reason TEXT, created_at TEXT NOT NULL)")
        c.execute("INSERT INTO login_attempts SELECT id, identifier_hash, ip, success, reason, created_at FROM _keep_login_attempts")
        c.execute("DROP TABLE _keep_login_attempts")
        c.execute("CREATE INDEX idx_login_attempts_ident ON login_attempts(identifier_hash, created_at)")
        c.execute("CREATE INDEX idx_login_attempts_ip ON login_attempts(ip, created_at)")
        return old

    def _purge_sessions(self, c: Conn, cutoff: str) -> int:
        """Purge expired sessions without relying on a possibly stale DuckDB index.

        DuckDB can leave a secondary index inconsistent after an unclean shutdown.
        Deleting directly from ``sessions`` then invalidates the whole connection
        while removing index entries. Rebuilding this small, bounded table keeps
        the session data and indexes consistent while other stores can use their
        normal DELETE path.
        """
        if c.dialect != "duckdb":
            return c.execute("DELETE FROM sessions WHERE expires_at < ? OR (revoked_at IS NOT NULL AND revoked_at < ?)",
                             (cutoff, cutoff))
        old = int(c.scalar("SELECT COUNT(*) FROM sessions WHERE expires_at < ? OR (revoked_at IS NOT NULL AND revoked_at < ?)",
                           (cutoff, cutoff)) or 0)
        if old == 0:
            return 0
        c.execute("""CREATE TEMP TABLE _keep_sessions AS
                     SELECT session_hash, user_id, csrf_token, auth_time, mfa_verified_at,
                            step_up_until, restricted, grants_version, ip, user_agent,
                            created_at, last_seen_at, expires_at, revoked_at, revoked_reason
                     FROM sessions
                     WHERE expires_at >= ? AND NOT (revoked_at IS NOT NULL AND revoked_at < ?)""",
                  (cutoff, cutoff))
        c.execute("DROP TABLE sessions")
        c.execute("""CREATE TABLE sessions (
                        session_hash TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        csrf_token TEXT NOT NULL,
                        auth_time TEXT NOT NULL,
                        mfa_verified_at TEXT,
                        step_up_until TEXT,
                        restricted TEXT,
                        grants_version INTEGER NOT NULL,
                        ip TEXT,
                        user_agent TEXT,
                        created_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        revoked_at TEXT,
                        revoked_reason TEXT
                     )""")
        c.execute("INSERT INTO sessions SELECT * FROM _keep_sessions")
        c.execute("DROP TABLE _keep_sessions")
        c.execute("CREATE INDEX idx_sessions_user ON sessions(user_id)")
        return old

    def maintenance(self) -> dict[str, Any]:
        """Prune expired data, write today's audit anchor and verify the audit chain. Safe to run any time."""
        cutoff_sessions = iso(self._now() - timedelta(days=7))
        cutoff_attempts = iso(self._now() - timedelta(hours=48))
        cutoff_tokens = iso(self._now() - timedelta(days=30))
        with self.store.tx() as c:
            s = self._purge_sessions(c, cutoff_sessions)
            a = self._purge_login_attempts(c, cutoff_attempts)
            t = c.execute("DELETE FROM one_time_tokens WHERE expires_at < ?", (cutoff_tokens,))
            ch = c.execute("DELETE FROM login_challenges WHERE expires_at < ?", (cutoff_attempts,))
        anchor = self.audit.write_anchor()
        verdict = self.audit.verify()
        return {"sessions_purged": s, "attempts_purged": a, "tokens_purged": t, "challenges_purged": ch, "anchor": anchor,
                "audit_ok": verdict.ok, "audit_checked": verdict.checked, "audit_problems": verdict.problems}

    # ------------------------------------------------------------------------------------ export / import
    def export_data(self, *, include_hashes: bool = False) -> dict[str, Any]:
        with self.store.read() as c:
            users = c.query("SELECT * FROM users WHERE status <> 'deleted' ORDER BY email")
            if not include_hashes:
                for u in users:
                    u["password_hash"] = None
            data = {
                "format": EXPORT_VERSION, "module": self.module_id, "exported_at": now_iso(), "includes_password_hashes": include_hashes,
                "users": users,
                "roles": c.query("SELECT * FROM roles WHERE source = 'admin'"),
                "role_permissions": c.query("SELECT rp.* FROM role_permissions rp JOIN roles r ON r.role_id = rp.role_id WHERE r.source = 'admin'"),
                "user_roles": c.query("SELECT * FROM user_roles"),
                "region_groups": c.query("SELECT * FROM region_groups"),
                "region_group_members": c.query("SELECT * FROM region_group_members"),
                "user_region_grants": c.query("SELECT * FROM user_region_grants"),
                "user_group_grants": c.query("SELECT * FROM user_group_grants"),
                "audit_log": c.query("SELECT * FROM audit_log ORDER BY seq"),
            }
        return data

    def import_data(self, data: Mapping[str, Any], *, ip: Optional[str] = None, actor: str = "system:import") -> dict[str, int]:
        """Merge users/roles/grants/groups into this store. Audit history is archival and is NOT imported."""
        if data.get("format") != EXPORT_VERSION or data.get("module") != self.module_id:
            raise PolicyViolation("export file does not match this module/format")
        counts = {"users": 0, "user_roles": 0, "groups": 0, "grants": 0, "roles": 0}
        with self.store.tx() as c:
            for r in data.get("roles", []):
                if not c.one("SELECT 1 AS x FROM roles WHERE role_id = ?", (r["role_id"],)):
                    c.execute("INSERT INTO roles (role_id, name, label, description, source, is_system, region_scope) VALUES (?,?,?,?, 'admin', 0, ?)",
                              (r["role_id"], r["name"], r.get("label"), r.get("description"), r["region_scope"]))
                    for rp in [x for x in data.get("role_permissions", []) if x["role_id"] == r["role_id"] and x["permission_id"] in self._universe]:
                        c.execute("INSERT INTO role_permissions (role_id, permission_id) VALUES (?,?)", (rp["role_id"], rp["permission_id"]))
                    counts["roles"] += 1
            for u in data.get("users", []):
                if c.one("SELECT 1 AS x FROM users WHERE user_id = ? OR email = ?", (u["user_id"], u["email"])):
                    continue
                status = u["status"] if data.get("includes_password_hashes") and u.get("password_hash") else "invited"
                c.execute("INSERT INTO users (user_id, customer_id, email, full_name, status, password_hash, password_changed_at, must_change_password,"
                          " attributes_json, grants_version, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                          (u["user_id"], self.customer_id, u["email"], u["full_name"], status, u.get("password_hash") if status != "invited" else None,
                           u.get("password_changed_at"), u["must_change_password"], u.get("attributes_json") or "{}", 1, u["created_at"], now_iso()))
                counts["users"] += 1
            valid_roles = {r["role_id"] for r in c.query("SELECT role_id FROM roles")}
            for ur in data.get("user_roles", []):
                if ur["role_id"] in valid_roles and c.one("SELECT 1 AS x FROM users WHERE user_id = ?", (ur["user_id"],)) \
                        and not c.one("SELECT 1 AS x FROM user_roles WHERE user_id = ? AND role_id = ?", (ur["user_id"], ur["role_id"])):
                    c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                              (ur["user_id"], ur["role_id"], ur.get("expires_at"), ur.get("granted_by"), ur["created_at"]))
                    counts["user_roles"] += 1
            for g in data.get("region_groups", []):
                if not c.one("SELECT 1 AS x FROM region_groups WHERE group_id = ? OR name = ?", (g["group_id"], g["name"])):
                    c.execute("INSERT INTO region_groups (group_id, name, description, source) VALUES (?,?,?,?)",
                              (g["group_id"], g["name"], g.get("description"), g.get("source") or "admin"))
                    counts["groups"] += 1
            valid_groups = {r["group_id"] for r in c.query("SELECT group_id FROM region_groups")}
            for m in data.get("region_group_members", []):
                if m["group_id"] in valid_groups and not c.one("SELECT 1 AS x FROM region_group_members WHERE group_id = ? AND location_id = ?", (m["group_id"], m["location_id"])):
                    c.execute("INSERT INTO region_group_members (group_id, location_id) VALUES (?,?)", (m["group_id"], m["location_id"]))
            for g in data.get("user_region_grants", []):
                if c.one("SELECT 1 AS x FROM users WHERE user_id = ?", (g["user_id"],)) and not c.one("SELECT 1 AS x FROM user_region_grants WHERE user_id = ? AND location_id = ?", (g["user_id"], g["location_id"])):
                    c.execute("INSERT INTO user_region_grants (user_id, location_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                              (g["user_id"], g["location_id"], g.get("expires_at"), g.get("granted_by"), g["created_at"]))
                    counts["grants"] += 1
            for g in data.get("user_group_grants", []):
                if g["group_id"] in valid_groups and c.one("SELECT 1 AS x FROM users WHERE user_id = ?", (g["user_id"],)) \
                        and not c.one("SELECT 1 AS x FROM user_group_grants WHERE user_id = ? AND group_id = ?", (g["user_id"], g["group_id"])):
                    c.execute("INSERT INTO user_group_grants (user_id, group_id, expires_at, granted_by, created_at) VALUES (?,?,?,?,?)",
                              (g["user_id"], g["group_id"], g.get("expires_at"), g.get("granted_by"), g["created_at"]))
            self._audit(c, "system.import", "access", None, actor=actor, ip=ip, details=counts)
        self.invalidate_all()
        return counts
