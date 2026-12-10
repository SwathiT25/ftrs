"""Admin API of a module's access domain (users, roles, regions, service accounts, audit, system).

Authorization (permission + step-up) is enforced by the guard through the route policy table; the service layer
adds the invariants no policy can express (last admin, privilege escalation, two-person rule).
"""
from __future__ import annotations

import csv
import html
import io
import json
from typing import Any, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..sdk import HealthCheckResult
from .routes import api, ip_of, require_principal

NOSTORE = {"Cache-Control": "no-store"}


class ScopeBody(BaseModel):
    mode: str = Field(..., pattern="^(all|managed)$")
    managed_users: list[str] = Field(default_factory=list, max_length=500)


class RoleAssignment(BaseModel):
    role_id: str = Field(max_length=64)
    expires_at: Optional[str] = Field(default=None, max_length=40)


class NewUser(BaseModel):
    email: str = Field(max_length=320)
    full_name: str = Field(default="", max_length=200)             # optional: a username is enough
    roles: list[str] = []
    attributes: dict[str, Any] = {}
    send_invite: bool = True
    password: Optional[str] = Field(default=None, max_length=256)   # set => create the account with this temporary password (changed at first sign-in)


class UserPatch(BaseModel):
    full_name: Optional[str] = Field(default=None, max_length=200)
    login: Optional[str] = Field(default=None, max_length=320)       # the sign-in name (username or e-mail)
    attributes: Optional[dict[str, Any]] = None


class SsoDecision(BaseModel):
    approve: bool
    roles: list[str] = []


class SsoPreRegister(BaseModel):
    username: str = Field(max_length=200)
    full_name: str = Field(default="", max_length=200)
    roles: list[str] = []


class SnsfAccountBody(BaseModel):
    username: str = Field(max_length=128)
    password: str = Field(min_length=1, max_length=200)
    admin_password: str = Field(min_length=1, max_length=200)
    full_name: str = Field(default="", max_length=200)
    email: str = Field(max_length=255)
    roles: list[str] = []


class StatusBody(BaseModel):
    status: str = Field(max_length=16)


class ResetBody(BaseModel):
    send_email: bool = True


class RolesBody(BaseModel):
    roles: list[RoleAssignment] = []


class RegionGrant(BaseModel):
    location_id: Any
    expires_at: Optional[str] = Field(default=None, max_length=40)


class GroupGrant(BaseModel):
    group_id: str = Field(max_length=64)
    expires_at: Optional[str] = Field(default=None, max_length=40)


class RegionsBody(BaseModel):
    direct: list[RegionGrant] = []
    groups: list[GroupGrant] = []


class NewRole(BaseModel):
    role_id: str = Field(max_length=64)
    name: str = Field(max_length=100)
    label: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=500)
    permissions: list[str]
    region_scope: str = Field(default="granted", max_length=10)


class RolePatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=100)
    label: Optional[str] = Field(default=None, max_length=100)
    description: Optional[str] = Field(default=None, max_length=500)
    permissions: Optional[list[str]] = None
    region_scope: Optional[str] = Field(default=None, max_length=10)


class DecisionBody(BaseModel):
    approve: bool


class NewGroup(BaseModel):
    name: str = Field(max_length=64)
    description: str = Field(default="", max_length=300)
    location_ids: list[int] = []


class GroupPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = Field(default=None, max_length=300)
    location_ids: Optional[list[int]] = None


def build_admin_router(engine) -> APIRouter:
    svc = engine.service
    router = APIRouter(prefix="/admin", tags=["access-admin"])

    def J(data: Any, status: int = 200) -> JSONResponse:
        return JSONResponse(data, status_code=status, headers=NOSTORE)

    # ------------------------------------------------------------------------------ users
    @router.get("/users")
    @api
    def users(q: str = "", status: str = "", limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
        return J(svc.list_users(q=q, status=status, limit=limit, offset=offset))

    @router.post("/users")
    @api
    def create_user(body: NewUser, request: Request):
        return J(svc.create_user(require_principal(request), email=body.email, full_name=body.full_name, role_ids=body.roles,
                                 attributes=body.attributes, send_invite=body.send_invite, password=body.password, ip=ip_of(engine, request)), 201)

    @router.get("/users/{user_id}")
    @api
    def get_user(user_id: str):
        return J(svc.get_user(user_id))

    @router.patch("/users/{user_id}")
    @api
    def patch_user(user_id: str, body: UserPatch, request: Request):
        return J(svc.update_user(require_principal(request), user_id, full_name=body.full_name, attributes=body.attributes, login=body.login, ip=ip_of(engine, request)))

    @router.delete("/users/{user_id}")
    @api
    def delete_user(user_id: str, request: Request):
        svc.delete_user(require_principal(request), user_id, ip=ip_of(engine, request))
        return J({"status": "ok"})

    @router.post("/users/{user_id}/status")
    @api
    def user_status(user_id: str, body: StatusBody, request: Request):
        return J(svc.set_status(require_principal(request), user_id, body.status, ip=ip_of(engine, request)))

    @router.post("/users/{user_id}/unlock")
    @api
    def user_unlock(user_id: str, request: Request):
        svc.unlock_user(require_principal(request), user_id, ip=ip_of(engine, request))
        return J({"status": "ok"})

    @router.post("/users/{user_id}/reset")
    @api
    def user_reset(user_id: str, body: ResetBody, request: Request):
        return J(svc.admin_issue_reset(require_principal(request), user_id, send_email=body.send_email, ip=ip_of(engine, request)))

    @router.delete("/users/{user_id}/sessions")
    @api
    def user_sessions_revoke(user_id: str, request: Request):
        return J({"revoked": svc.admin_revoke_sessions(require_principal(request), user_id, ip=ip_of(engine, request))})

    # ------------------------------------------------------------------------------ sessions
    @router.get("/sessions")
    @api
    def sessions():
        return J({"items": svc.list_all_sessions()})

    @router.delete("/sessions")
    @api
    def sessions_revoke_all(request: Request, include_current: bool = Query(False)):
        actor = require_principal(request)
        return J({"revoked": svc.admin_revoke_all_sessions(actor, except_current=not include_current, ip=ip_of(engine, request))})

    @router.get("/users/{user_id}/roles")
    @api
    def user_roles(user_id: str):
        return J({"roles": svc.get_user(user_id)["roles"]})

    @router.put("/users/{user_id}/roles")
    @api
    def put_user_roles(user_id: str, body: RolesBody, request: Request):
        return J(svc.set_user_roles(require_principal(request), user_id, [r.model_dump() for r in body.roles], ip=ip_of(engine, request)))

    @router.get("/users/{user_id}/regions")
    @api
    def user_regions(user_id: str):
        return J(svc.get_user_regions(user_id))

    @router.put("/users/{user_id}/regions")
    @api
    def put_user_regions(user_id: str, body: RegionsBody, request: Request):
        return J(svc.set_user_regions(require_principal(request), user_id, direct=[d.model_dump() for d in body.direct],
                                      groups=[g.model_dump() for g in body.groups], ip=ip_of(engine, request)))

    @router.get("/users/{user_id}/scope")
    @api
    def user_scope(user_id: str):
        return J(svc.get_admin_scope(user_id))

    @router.put("/users/{user_id}/scope")
    @api
    def put_user_scope(user_id: str, body: ScopeBody, request: Request):
        """Limit an administrator to themself and their assigned users, or give back the view of every place (platform administrators only)."""
        return J(svc.set_admin_scope(require_principal(request), user_id, mode=body.mode, managed_users=body.managed_users, ip=ip_of(engine, request)))

    # ------------------------------------------------------------------------------ roles
    @router.get("/roles")
    @api
    def roles(request: Request):
        return J({"items": svc.list_roles(require_principal(request))})

    @router.post("/roles")
    @api
    def create_role(body: NewRole, request: Request):
        return J(svc.create_role(require_principal(request), role_id=body.role_id, name=body.name, label=body.label,
                                 description=body.description, permissions=body.permissions, region_scope=body.region_scope,
                                 ip=ip_of(engine, request)), 201)

    @router.put("/roles/{role_id}")
    @api
    def update_role(role_id: str, body: RolePatch, request: Request):
        return J(svc.update_role(require_principal(request), role_id, name=body.name, label=body.label, description=body.description,
                                 permissions=body.permissions, region_scope=body.region_scope, ip=ip_of(engine, request)))

    @router.post("/roles/{role_id}/reset")
    @api
    def reset_role(role_id: str, request: Request):
        return J(svc.reset_role(require_principal(request), role_id, ip=ip_of(engine, request)))

    @router.delete("/roles/{role_id}")
    @api
    def delete_role(role_id: str, request: Request):
        svc.delete_role(require_principal(request), role_id, ip=ip_of(engine, request))
        return J({"status": "ok"})

    @router.get("/permissions")
    @api
    def permissions():
        return J({"items": svc.list_permissions()})

    # ------------------------------------------------------------------------------ SNSF sign-ins
    @router.get("/snsf-links")
    @api
    def snsf_links(approval: str = "", q: str = ""):
        return J({"items": svc.list_snsf_links(approval=approval, q=q), "sso": svc.sso_info()})

    @router.post("/snsf-links")
    @api
    def snsf_preregister(body: SsoPreRegister, request: Request):
        return J(svc.sso_preregister(require_principal(request), body.username, role_ids=body.roles, full_name=body.full_name, ip=ip_of(engine, request)))

    @router.post("/snsf-accounts")
    @api
    def snsf_create_account(body: SnsfAccountBody, request: Request):
        return J(svc.sso_create_snsf_account(require_principal(request), admin_password=body.admin_password, username=body.username,
                                             password=body.password, full_name=body.full_name, email=body.email, role_ids=body.roles,
                                             ip=ip_of(engine, request)), 201)

    @router.post("/snsf-links/sync")
    @api
    def snsf_sync(request: Request):
        return J(svc.sso_sync_users(actor=require_principal(request).actor))

    @router.post("/snsf-links/{user_id}")
    @api
    def snsf_decide(user_id: str, body: SsoDecision, request: Request):
        return J(svc.sso_decide(require_principal(request), user_id, approve=body.approve, role_ids=body.roles, ip=ip_of(engine, request)))

    @router.get("/role-requests")
    @api
    def role_requests(status: str = "pending"):
        return J({"items": svc.list_role_requests(status)})

    @router.post("/role-requests/{request_id}")
    @api
    def decide_request(request_id: str, body: DecisionBody, request: Request):
        svc.decide_role_request(require_principal(request), request_id, approve=body.approve, ip=ip_of(engine, request))
        return J({"status": "ok"})

    # ------------------------------------------------------------------------------ regions
    @router.get("/regions")
    @api
    def regions():
        return J({"items": svc.list_regions()})

    @router.post("/regions/reconcile")
    @api
    def reconcile(request: Request):
        return J(svc.reconcile_regions(require_principal(request), ip=ip_of(engine, request)))

    @router.get("/region-groups")
    @api
    def groups():
        return J({"items": svc.list_groups()})

    @router.post("/region-groups")
    @api
    def create_group(body: NewGroup, request: Request):
        return J(svc.create_group(require_principal(request), name=body.name, description=body.description,
                                  location_ids=body.location_ids, ip=ip_of(engine, request)), 201)

    @router.get("/region-groups/{group_id}")
    @api
    def get_group(group_id: str):
        return J(svc.get_group(group_id))

    @router.patch("/region-groups/{group_id}")
    @api
    def patch_group(group_id: str, body: GroupPatch, request: Request):
        return J(svc.update_group(require_principal(request), group_id, name=body.name, description=body.description,
                                  location_ids=body.location_ids, ip=ip_of(engine, request)))

    @router.delete("/region-groups/{group_id}")
    @api
    def delete_group(group_id: str, request: Request):
        svc.delete_group(require_principal(request), group_id, ip=ip_of(engine, request))
        return J({"status": "ok"})

    # ------------------------------------------------------------------------------ audit
    @router.get("/audit")
    @api
    def audit(since: Optional[str] = None, until: Optional[str] = None, actor: Optional[str] = None, action: Optional[str] = None,
              outcome: Optional[str] = None, resource_type: Optional[str] = None, before_seq: Optional[int] = None,
              limit: int = Query(100, ge=1, le=500)):
        rows = svc.audit.query(since=since, until=until, actor=actor, action=action, outcome=outcome,
                               resource_type=resource_type, before_seq=before_seq, limit=limit)
        return J({"items": rows, "next_before_seq": rows[-1]["seq"] if len(rows) == limit else None})

    @router.get("/audit/verify")
    @api
    def audit_verify():
        v = svc.audit.verify()
        return J({"ok": v.ok, "checked": v.checked, "problems": v.problems})

    @router.get("/audit/export")
    @api
    def audit_export(request: Request, since: Optional[str] = None, until: Optional[str] = None, actor: Optional[str] = None,
                     action: Optional[str] = None, outcome: Optional[str] = None, format: str = "csv"):
        p = require_principal(request)
        rows = svc.audit.query(since=since, until=until, actor=actor or None, action=action or None, outcome=outcome or None, limit=5000)   # the newest 5,000 that match
        svc.audit.append(actor=p.actor, action="admin.audit.export", resource_type="audit", details={"rows": len(rows), "format": format},
                         ip=ip_of(engine, request), user_id=p.subject if p.kind == "user" else None)
        if format == "json":
            return Response(json.dumps(rows, default=str), media_type="application/json",
                            headers={**NOSTORE, "Content-Disposition": "attachment; filename=audit.json"})
        if format == "excel":
            columns = ["Seq", "When", "Actor", "Action", "Resource type", "Resource id", "Result", "IP", "Details"]
            def cell(value: Any) -> str:
                return html.escape(json.dumps(value, default=str) if isinstance(value, (dict, list)) else str(value if value is not None else ""))
            table = "<table><thead><tr>" + "".join(f"<th>{html.escape(c)}</th>" for c in columns) + "</tr></thead><tbody>"
            for r in rows:
                values = [r["seq"], r["created_at"], r["actor"], r["action"], r["resource_type"], r["resource_id"], r["outcome"], r["ip"], r["details"]]
                table += "<tr>" + "".join(f"<td>{cell(v)}</td>" for v in values) + "</tr>"
            table += "</tbody></table>"
            workbook = f"<!doctype html><html><head><meta charset='utf-8'></head><body>{table}</body></html>"
            return Response(workbook, media_type="application/vnd.ms-excel",
                            headers={**NOSTORE, "Content-Disposition": "attachment; filename=audit.xls"})
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["seq", "created_at", "actor", "action", "resource_type", "resource_id", "outcome", "ip", "details"])
        for r in rows:
            cells = [r["seq"], r["created_at"], r["actor"], r["action"], r["resource_type"], r["resource_id"], r["outcome"], r["ip"], json.dumps(r["details"])]
            # neutralise spreadsheet formula injection in any cell that could carry attacker-controlled text
            w.writerow([("'" + c) if isinstance(c, str) and c[:1] in ("=", "+", "-", "@", "\t", "\r") else c for c in cells])
        return Response(buf.getvalue(), media_type="text/csv", headers={**NOSTORE, "Content-Disposition": "attachment; filename=audit.csv"})

    # ------------------------------------------------------------------------------ system / security / export
    @router.get("/system")
    @api
    def system():
        info = svc.system_info()
        health: list[dict[str, Any]] = []
        for check in engine.manifest.health_checks:
            try:
                for r in check():
                    health.append({"name": r.name, "ok": r.ok, "detail": r.detail, "severity": r.severity})
            except Exception as exc:
                health.append({"name": getattr(check, "__name__", "check"), "ok": False, "detail": f"check failed: {type(exc).__name__}", "severity": "error"})
        info["health"] = health
        info["shared_gis"] = {"protected": engine.settings.protect_core_gis}
        return J(info)

    @router.get("/security")
    @api
    def security():
        info = svc.system_info()
        s = engine.settings
        return J({"policy": info["policy"], "secrets": info["secrets"], "protect_core_gis": s.protect_core_gis, "mode": s.mode,
                  "origin_check": s.origin_check, "locked": list(s.locked), "audit": info["audit"], "store": info["store"]})

    @router.get("/export")
    @api
    def export(request: Request, include_hashes: bool = False):
        p = require_principal(request)
        if include_hashes and "platform_admin" not in p.roles:
            from .errors import PermissionDenied
            raise PermissionDenied("only a platform administrator may export password hashes")
        data = svc.export_data(include_hashes=include_hashes)
        svc.audit.append(actor=p.actor, action="admin.export", resource_type="access", details={"include_hashes": include_hashes,
                         "users": len(data["users"])}, ip=ip_of(engine, request), user_id=p.subject if p.kind == "user" else None)
        return Response(json.dumps(data, default=str), media_type="application/json",
                        headers={**NOSTORE, "Content-Disposition": "attachment; filename=access-export.json"})

    return router
