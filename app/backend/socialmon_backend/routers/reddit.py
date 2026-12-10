from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.reddit_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.reddit_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
    get_hashtags,
    create_hashtag,
    edit_hashtag,
    remove_hashtag,
    enable_disable_hashtag,
)


router = APIRouter(
    prefix="/platforms/reddit",
    tags=["Reddit"]
)


class KeywordRequest(BaseModel):
    keyword: str
    group: str = "general"


class HashtagRequest(BaseModel):
    hashtag: str


@router.get("/overview")
def overview():
    return get_overview()


@router.get("/pipeline-runs")
def pipeline_runs():
    return get_pipeline_runs()


# ── keywords ──────────────────────────────────────────────────
@router.get("/keywords")
def keywords():
    return get_keywords()


@router.post("/keywords")
def create_keyword_endpoint(request: KeywordRequest):
    success = create_keyword(request.keyword, request.group)
    return {"success": success}


@router.put("/keywords/{keyword_id}")
def update_keyword_endpoint(keyword_id: int, request: KeywordRequest):
    success = edit_keyword(keyword_id, request.keyword)
    return {"success": success}


@router.delete("/keywords/{keyword_id}")
def delete_keyword_endpoint(keyword_id: int):
    success = remove_keyword(keyword_id)
    return {"success": success}


@router.patch("/keywords/{keyword_id}/toggle")
def toggle_keyword_endpoint(keyword_id: int):
    success = enable_disable_keyword(keyword_id)
    return {"success": success}


# ── hashtags (subreddit tags) ───────────────────────────────────
@router.get("/hashtags")
def hashtags():
    return get_hashtags()


@router.post("/hashtags")
def create_hashtag_endpoint(request: HashtagRequest):
    success = create_hashtag(request.hashtag)
    return {"success": success}


@router.put("/hashtags/{hashtag_id}")
def update_hashtag_endpoint(hashtag_id: int, request: HashtagRequest):
    success = edit_hashtag(hashtag_id, request.hashtag)
    return {"success": success}


@router.delete("/hashtags/{hashtag_id}")
def delete_hashtag_endpoint(hashtag_id: int):
    success = remove_hashtag(hashtag_id)
    return {"success": success}


@router.patch("/hashtags/{hashtag_id}/toggle")
def toggle_hashtag_endpoint(hashtag_id: int):
    success = enable_disable_hashtag(hashtag_id)
    return {"success": success}
