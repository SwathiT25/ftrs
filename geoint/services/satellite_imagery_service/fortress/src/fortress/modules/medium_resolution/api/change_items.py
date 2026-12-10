"""Keyword-tagged change results and fixes: one store, one history, one download path.

Every item (a processing output, a region, a scan, a border corridor, an SCN
product, or a fix made to any of them) is written to ``monitoring_change_items``
so the admin history, the download endpoint and the chatbot read the same rows.
Downloads consume a daily allowance shared by the person and the whole site.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from geoint.sdk.core import change_items, download_quota
from geoint.sdk import scope as _scope
from geoint.sdk.core import roots

logger = logging.getLogger("geoint.fortress.change_items")
router = APIRouter()


class ChangeItemCreate(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=40)
    title: str = Field("", max_length=200)
    summary: str = ""
    payload: Any = None
    geojson: Any = None
    location_id: Optional[int] = None
    location_name: Optional[str] = None
    artifact_path: Optional[str] = None


class FixCreate(BaseModel):
    title: str = Field("", max_length=200)
    summary: str = ""
    payload: Any = None
    geojson: Any = None
    artifact_path: Optional[str] = None


class QuotaUpdate(BaseModel):
    scope_key: str = Field(..., min_length=1, max_length=200)
    daily_limit: int = Field(..., ge=0, le=1_000_000)


def _actor() -> str:
    return _scope.current_actor("local") or "local"


def _is_admin() -> bool:
    return _scope.visible_locations() is None


def _readable(item: dict[str, Any]) -> bool:
    """A limited person reads only their own items (or ones on a place they can see)."""
    if _is_admin():
        return True
    visible = _scope.visible_locations() or frozenset()
    if item.get("owner") == _actor():
        return True
    try:
        return int(item.get("location_id")) in visible
    except (TypeError, ValueError):
        return False


def _get(item_id: str) -> dict[str, Any]:
    item = change_items.get_item(item_id)
    if item is None or not _readable(item):
        raise HTTPException(status_code=404, detail="Change item not found")
    return item


def _quota_view(owner: str | None) -> dict[str, Any]:
    day = download_quota.usage_today(owner)
    user_key = download_quota.user_scope(owner)
    user_limit = download_quota.get_limit(user_key)
    global_limit = download_quota.get_limit(download_quota.GLOBAL_SCOPE)
    return {
        "date": day["date"],
        "user": {"used": day["user"], "limit": user_limit, "remaining": max(0, user_limit - day["user"])},
        "global": {"used": day["global"], "limit": global_limit, "remaining": max(0, global_limit - day["global"])},
    }


@router.get("/change-items/quota")
def get_my_quota() -> dict[str, Any]:
    """The signed-in person's own download allowance for today."""
    return _quota_view(_actor())


@router.get("/change-items/quotas")
def get_quotas() -> dict[str, Any]:
    """Admin only: the configured daily limits and what has been used today."""
    return {"limits": download_quota.list_limits(), "usage": download_quota.usage_today(_actor()),
            "usage_by_scope": download_quota.usage_for_all(), "self": _quota_view(_actor())}


@router.put("/change-items/quotas")
def update_quota(body: QuotaUpdate) -> dict[str, Any]:
    """Admin only: change the overall limit (scope_key='global') or one person's (scope_key='user:<id>')."""
    try:
        if body.scope_key == download_quota.GLOBAL_SCOPE:
            download_quota.set_global_limit(body.daily_limit)
        else:
            download_quota.set_limit(body.scope_key, body.daily_limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"scope_key": body.scope_key, "daily_limit": body.daily_limit}


@router.get("/change-items")
def list_change_items(
    keyword: Optional[str] = Query(None), owner: Optional[str] = Query(None),
    location_id: Optional[int] = Query(None), limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Newest first. A limited person sees only their own items; an administrator may filter by owner."""
    scoped_owner = owner if _is_admin() else _actor()
    return change_items.list_items(
        keyword=keyword, owner=scoped_owner, location_id=location_id, limit=limit, offset=offset,
        visible=_scope.visible_locations(),
    )


@router.post("/change-items", status_code=201)
def create_change_item(body: ChangeItemCreate) -> dict[str, Any]:
    if body.location_id is not None:
        _scope.require_location_visible(body.location_id, what="Place not found")
    return change_items.store_item(
        keyword=body.keyword, owner=_actor(), location_id=body.location_id, location_name=body.location_name,
        title=body.title, summary=body.summary, payload=body.payload, geojson=body.geojson,
        artifact_path=body.artifact_path,
    )


@router.get("/change-items/{item_id}")
def get_change_item(item_id: str) -> dict[str, Any]:
    return _get(item_id)


@router.post("/change-items/{item_id}/fix", status_code=201)
def create_fix(item_id: str, body: FixCreate) -> dict[str, Any]:
    _get(item_id)  # visibility check
    try:
        return change_items.add_fix(
            item_id, owner=_actor(), title=body.title, summary=body.summary,
            payload=body.payload, geojson=body.geojson, artifact_path=body.artifact_path,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _artifact_file(path: Optional[str]) -> Optional[Path]:
    """Only serve real files inside the imagery roots; a stored path elsewhere is not a download source."""
    if not path:
        return None
    try:
        resolved = Path(path).resolve()
        allowed = (roots.live_root().resolve(), roots.border_root().resolve())
        if resolved.is_file() and any(resolved.is_relative_to(root) for root in allowed):
            return resolved
    except (OSError, ValueError):
        pass
    return None


@router.get("/change-items/{item_id}/download")
def download_change_item(item_id: str) -> Response:
    """Download a result or a fix, consuming one daily download from the person and the site."""
    item = _get(item_id)
    try:
        usage = download_quota.check_and_record(_actor())
    except download_quota.QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail={"code": "download_limit", "message": str(exc)}) from exc

    artifact = _artifact_file(item.get("artifact_path"))
    if artifact is not None:
        return FileResponse(artifact, filename=f"{item['keyword']}-{item['item_id'][:8]}{artifact.suffix}")
    safe_keyword = change_items.normalize_keyword(item["keyword"])
    document = {
        "item_id": item["item_id"], "keyword": item["keyword"], "title": item["title"],
        "summary": item["summary"], "location_id": item["location_id"], "location_name": item["location_name"],
        "created_at": str(item["created_at"]),
        "payload": json.loads(item["payload_json"]) if item["payload_json"] else None,
        "geojson": json.loads(item["geojson"]) if item["geojson"] else None,
    }
    headers = {
        "Content-Disposition": f'attachment; filename="{safe_keyword}-{item["item_id"][:8]}.json"',
        "X-Download-Remaining-User": str(max(0, download_quota.get_limit(download_quota.user_scope(_actor())) - usage["user"])),
        "X-Download-Remaining-Global": str(max(0, download_quota.get_limit(download_quota.GLOBAL_SCOPE) - usage["global"])),
    }
    return Response(json.dumps(document, default=str, indent=2), media_type="application/json", headers=headers)
