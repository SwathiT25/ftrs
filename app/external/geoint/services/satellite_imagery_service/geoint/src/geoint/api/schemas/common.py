"""Shared pagination and error response schemas."""
from pydantic import BaseModel
from typing import Any, Optional


class ErrorResponse(BaseModel):
    detail: str
    code: Optional[str] = None


class PaginatedResponse(BaseModel):
    total: int
    page: int
    page_size: int
    results: Any
