from fastapi import APIRouter, Depends

from pydantic import BaseModel

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)

class KeywordRequest(BaseModel):
    keyword: str


router = APIRouter(
    prefix="/api/keywords",
    tags=["Keywords"],
    dependencies=[Depends(get_current_user)],
)


@router.get("")
def keywords():

    return get_keywords()

@router.post("")
def add_keyword_endpoint(
    request: KeywordRequest,
):

    success = create_keyword(
        request.keyword
    )

    return {

        "success": success

    }

@router.put("/{keyword_id}")
def update_keyword_endpoint(

    keyword_id: int,

    request: KeywordRequest,

):

    success = edit_keyword(

        keyword_id,

        request.keyword,

    )

    return {

        "success": success

    }

@router.delete("/{keyword_id}")
def delete_keyword_endpoint(

    keyword_id: int,

):

    success = remove_keyword(

        keyword_id

    )

    return {

        "success": success

    }


@router.patch("/{keyword_id}/toggle")
def toggle_keyword_endpoint(

    keyword_id: int,

):

    success = enable_disable_keyword(

        keyword_id

    )

    return {

        "success": success

    }