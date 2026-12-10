"""Admin-only user management.

The ``require_admin`` guard is declared on the APIRouter itself rather than at
``include_router`` time, so every route in this file is admin-only by
construction and an endpoint added later cannot forget it.

Two self-protection guards live here rather than in the store, because only
the router knows who is calling: an admin may not demote, disable or delete
their own account, and the last active admin may not be demoted, disabled or
deleted at all. Without them a single click can lock every user out of the
system with no recovery short of a psql session.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from auth.deps import require_admin
from auth.user_store import DuplicateUsernameError, user_store

from ..schemas.users import (
    CreateUserRequest,
    ResetPasswordRequest,
    SimpleOkResponse,
    UpdateUserRequest,
    UserDeleteResponse,
    UserListResponse,
    UserOut,
)

logger = logging.getLogger("backend.users")
router = APIRouter(tags=["users"], dependencies=[Depends(require_admin)])


def _not_found(user_id: int) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"error": "user_not_found", "detail": f"no user with id={user_id}"},
    )


def _conflict(slug: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"error": slug, "detail": message})


def _bad_request(exc: ValueError) -> HTTPException:
    return HTTPException(
        status_code=400, detail={"error": "validation_error", "detail": str(exc)}
    )


def _notes(payload: dict | None) -> str:
    raw = payload.get("admin_notes", "") if isinstance(payload, dict) else ""
    return raw[:2000] if isinstance(raw, str) else ""


@router.get("/api/users", response_model=UserListResponse)
async def list_users() -> UserListResponse:
    users = await asyncio.to_thread(user_store.list_users)
    return UserListResponse(count=len(users), users=[UserOut(**u) for u in users])


@router.post("/api/users", response_model=UserOut, status_code=201)
async def create_user(request: CreateUserRequest) -> UserOut:
    try:
        created = await asyncio.to_thread(
            user_store.create,
            username=request.username,
            password=request.password,
            role=request.role,
            full_name=request.full_name,
            email=request.email,
            phone=request.phone,
        )
    except DuplicateUsernameError as exc:
        raise _conflict("username_taken", str(exc)) from exc
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return UserOut(**created)


@router.get("/api/users/{user_id}", response_model=UserOut)
async def get_user(user_id: int) -> UserOut:
    user = await asyncio.to_thread(user_store.get_by_id, user_id)
    if user is None:
        raise _not_found(user_id)
    return UserOut(**user)


@router.patch("/api/users/{user_id}", response_model=UserOut)
async def update_user(
    user_id: int,
    request: UpdateUserRequest,
    admin: dict = Depends(require_admin),
) -> UserOut:
    demoting = request.role == "user"
    disabling = request.is_active is False

    if (demoting or disabling) and user_id == admin["id"]:
        raise _conflict(
            "self_modification",
            "You cannot demote or disable your own account.",
        )

    if demoting or disabling:
        remaining = await asyncio.to_thread(
            user_store.count_active_admins, excluding_id=user_id
        )
        if remaining == 0:
            raise _conflict(
                "last_admin", "At least one active admin account must remain."
            )

    try:
        updated = await asyncio.to_thread(
            user_store.update,
            user_id,
            full_name=request.full_name,
            email=request.email,
            phone=request.phone,
            role=request.role,
            is_active=request.is_active,
        )
    except ValueError as exc:
        if "no user with id" in str(exc):
            raise _not_found(user_id) from exc
        raise _bad_request(exc) from exc
    logger.info("user id=%s updated by %r", user_id, admin["username"])
    return UserOut(**updated)


@router.post("/api/users/{user_id}/password", response_model=SimpleOkResponse)
async def reset_user_password(
    user_id: int,
    request: ResetPasswordRequest,
    admin: dict = Depends(require_admin),
) -> SimpleOkResponse:
    try:
        await asyncio.to_thread(user_store.set_password, user_id, request.new_password)
    except ValueError as exc:
        if "no user with id" in str(exc):
            raise _not_found(user_id) from exc
        raise _bad_request(exc) from exc
    logger.info("password reset for user id=%s by %r", user_id, admin["username"])
    return SimpleOkResponse(ok=True, detail="Password updated.")


@router.delete("/api/users/{user_id}", response_model=UserDeleteResponse)
async def delete_user(
    user_id: int, admin: dict = Depends(require_admin)
) -> UserDeleteResponse:
    if user_id == admin["id"]:
        raise _conflict("self_modification", "You cannot delete your own account.")

    remaining = await asyncio.to_thread(
        user_store.count_active_admins, excluding_id=user_id
    )
    if remaining == 0:
        raise _conflict("last_admin", "At least one active admin account must remain.")

    deleted = await asyncio.to_thread(user_store.delete, user_id)
    if not deleted:
        raise _not_found(user_id)
    logger.info("user id=%s deleted by %r", user_id, admin["username"])
    return UserDeleteResponse(id=user_id, deleted=True)


@router.get("/api/admin/audit-logs")
async def get_audit_logs(limit: int = Query(100, ge=1, le=1000)):
    logs = await asyncio.to_thread(user_store.list_user_activity_logs, limit)
    return {"count": len(logs), "logs": logs}


@router.get("/api/admin/change-requests")
async def list_change_requests(status: str | None = None):
    requests = await asyncio.to_thread(user_store.list_change_requests, status)
    return {"count": len(requests), "requests": requests}


@router.post("/api/admin/change-requests/{request_id}/approve")
async def approve_change_request(request_id: int, payload: dict | None = None):
    notes = _notes(payload)
    try:
        res = await asyncio.to_thread(user_store.approve_change_request, request_id, notes)
        return {"ok": True, "result": res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/admin/change-requests/{request_id}/reject")
async def reject_change_request(request_id: int, payload: dict | None = None):
    notes = _notes(payload)
    try:
        res = await asyncio.to_thread(user_store.reject_change_request, request_id, notes)
        return {"ok": True, "result": res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/admin/change-requests/{request_id}/toggle")
async def toggle_change_request(request_id: int, payload: dict | None = None):
    enable = bool(payload.get("enable", True)) if payload else True
    try:
        res = await asyncio.to_thread(user_store.toggle_change_request_alerts, request_id, enable)
        return {"ok": True, "result": res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
