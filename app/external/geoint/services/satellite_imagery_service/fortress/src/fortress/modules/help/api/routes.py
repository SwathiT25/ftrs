"""Help docs: admin upload/manage, users list/download."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

router = APIRouter(prefix="/fortress/help", tags=["fortress-help"])

ALLOWED_EXT = {".pdf", ".doc", ".docx", ".pptx", ".xlsx", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".md", ".txt", ".csv"}


def _help_dir() -> Path:
    base = os.environ.get("FORTRESS_HELP_DIR", "").strip()
    p = Path(base) if base else Path(os.environ.get("FORTRESS_DATA_DIR", "/data")) / "fortress-help"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _manifest_path() -> Path:
    return _help_dir() / "manifest.json"


def _load_manifest() -> list[dict[str, Any]]:
    p = _manifest_path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_manifest(items: list[dict[str, Any]]) -> None:
    _manifest_path().write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _safe_name(name: str) -> str:
    name = Path(name).name
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" ._")
    return name[:120] or "document"


@router.get("/docs")
def list_docs() -> dict[str, Any]:
    items = _load_manifest()
    kept = []
    for it in items:
        fn = it.get("filename")
        if isinstance(fn, str) and (_help_dir() / fn).exists():
            kept.append(it)
    if len(kept) != len(items):
        _save_manifest(kept)
    kept.sort(key=lambda x: str(x.get("updated_at") or x.get("created_at") or ""), reverse=True)
    return {"docs": kept}


@router.get("/can-manage")
def can_manage() -> dict[str, bool]:
    return {"can_manage": True}


@router.post("/docs")
async def upload_doc(
    file: UploadFile = File(...),
    title: str = Form(""),
    description: str = Form(""),
) -> dict[str, Any]:
    orig = _safe_name(file.filename or "document")
    ext = Path(orig).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext}")
    content = await file.read()
    doc_id = uuid.uuid4().hex[:12]
    stored = f"{doc_id}_{orig}"
    (_help_dir() / stored).write_bytes(content)
    now = datetime.now(timezone.utc).isoformat()
    item = {
        "id": doc_id,
        "title": (title or Path(orig).stem).strip()[:200],
        "description": description.strip()[:1000],
        "filename": stored,
        "original_name": orig,
        "size_bytes": len(content),
        "content_type": mimetypes.guess_type(orig)[0] or "application/octet-stream",
        "created_at": now,
        "updated_at": now,
    }
    items = _load_manifest()
    items.append(item)
    _save_manifest(items)
    return item


@router.get("/docs/{doc_id}/download")
def download_doc(doc_id: str) -> FileResponse:
    items = _load_manifest()
    item = next((x for x in items if x.get("id") == doc_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Document not found")
    fn = item.get("filename")
    if not isinstance(fn, str):
        raise HTTPException(status_code=404, detail="Document not found")
    path = (_help_dir() / fn).resolve()
    if _help_dir().resolve() not in path.parents and path != _help_dir().resolve():
        raise HTTPException(status_code=400, detail="Invalid path")
    if not path.exists():
        raise HTTPException(status_code=404, detail="Document not found")
    return FileResponse(str(path), filename=str(item.get("original_name") or fn), media_type=str(item.get("content_type") or "application/octet-stream"))


@router.delete("/docs/{doc_id}")
def delete_doc(doc_id: str) -> dict[str, Any]:
    items = _load_manifest()
    item = next((x for x in items if x.get("id") == doc_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Document not found")
    fn = item.get("filename")
    if isinstance(fn, str):
        p = (_help_dir() / fn)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    items = [x for x in items if x.get("id") != doc_id]
    _save_manifest(items)
    return {"deleted": True, "id": doc_id}
