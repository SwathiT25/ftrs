from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services import post_viewer_service as pv_service

router = APIRouter(
    tags=["Post Viewer"],
    dependencies=[Depends(get_current_user)],
)


class TranslationUpdateRequest(BaseModel):
    table: str
    post_id: Any
    field: str
    new_text: str


class PostViewerQueryRequest(BaseModel):
    tables: Optional[List[str]] = None
    handles: Optional[List[str]] = None
    keywords: Optional[List[str]] = None
    channels: Optional[List[str]] = None
    languages: Optional[List[str]] = None
    numbers: Optional[List[str]] = None
    search: Optional[str] = ""
    from_date: Optional[str] = ""
    to_date: Optional[str] = ""
    page: int = 1
    page_size: int = 50


@router.get("/platforms")
def get_platforms(refresh: bool = False):
    return pv_service.get_platforms_list(force=refresh)


@router.get("/options")
def get_options(
    tables: Optional[str] = Query(None, description="Comma-separated platform keys or table names"),
    table: Optional[str] = Query(None, description="Legacy single table/platform name"),
    refresh: bool = False,
):
    target_tables = []
    if tables:
        target_tables = [t.strip() for t in tables.split(",") if t.strip()]
    elif table:
        target_tables = [table.strip()]

    return pv_service.get_platform_options(tables=target_tables, force=refresh)


@router.post("/query")
def query_posts(req: PostViewerQueryRequest):
    try:
        return pv_service.query_posts(
            tables=req.tables,
            handles=req.handles,
            keywords=req.keywords,
            channels=req.channels,
            languages=req.languages,
            numbers=req.numbers,
            search=req.search or "",
            from_date=req.from_date or "",
            to_date=req.to_date or "",
            page=req.page,
            page_size=req.page_size,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database query error: {str(e)}")


@router.get("/posts")
def get_posts(
    table: str = Query(..., description="Platform key or table name"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    search: str = Query("", description="Search keywords in text fields"),
    handle: str = Query("", description="Filter by author/handle"),
    keyword: str = Query("", description="Filter by topic keyword"),
    lang: str = Query("", description="Filter by language code"),
    number: str = Query("", description="Filter by Truecaller phone number"),
    from_date: str = Query("", description="Start date YYYY-MM-DD"),
    to_date: str = Query("", description="End date YYYY-MM-DD"),
):
    """Backward-compatible single table/platform GET endpoint."""
    try:
        return pv_service.query_posts(
            tables=[table] if table else None,
            handles=[handle] if handle else None,
            keywords=[keyword] if keyword else None,
            channels=None,
            languages=[lang] if lang else None,
            numbers=[number] if number else None,
            search=search,
            from_date=from_date,
            to_date=to_date,
            page=page,
            page_size=page_size,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database query error: {str(e)}")


@router.post("/translation")
def update_translation_endpoint(req: TranslationUpdateRequest):
    try:
        updated = pv_service.update_translation(
            table=req.table,
            post_id=req.post_id,
            field_name=req.field,
            new_text=req.new_text,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Post not found or no changes made")
        return {"status": "ok", "message": "Translation updated"}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update translation: {str(e)}")


@router.get("/comments")
def get_post_comments(
    table: str = Query(..., description="Table name of the post"),
    post_id: str = Query(..., description="Post id (as shown in Post Viewer)"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Scraped comments / replies stored in the DB for one post."""
    try:
        return pv_service.get_post_comments(table=table, post_id=post_id, limit=limit, offset=offset)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load comments: {str(e)}")


@router.get("/transcript")
def get_post_transcript(post_id: str = Query(..., description="YouTube video_id")):
    try:
        return pv_service.get_youtube_transcript(post_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load transcript: {str(e)}")
