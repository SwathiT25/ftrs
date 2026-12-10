from typing import Optional
from pydantic import BaseModel
from datetime import datetime


class Platform(BaseModel):

    id: str

    name: str

    enabled: bool


class UserOut(BaseModel):

    id: int

    email: str

    name: str

    role: str

    is_active: bool

    created_at: datetime


class TokenResponse(BaseModel):

    access_token: str

    token_type: str = "bearer"

    user: UserOut


class AlertEmailOut(BaseModel):

    id: int

    email: str

    label: Optional[str]

    is_active: bool

    created_at: datetime


class PipelineFailure(BaseModel):

    id: str

    platform: str

    pipeline_name: str

    status: str

    started_at: Optional[datetime]

    finished_at: Optional[datetime]

    status_message: Optional[str]


class PipelineOverview(BaseModel):
    pipeline_name: str

    last_run: Optional[datetime]

    status: str

    duration_seconds: Optional[int]

    items_loaded: int

    items_processed: int

    rows_collected: int

    rows_inserted: int

    duplicates_skipped: int

    video_metadata_upserted: int

    warnings: int

    errors: int

    status_message: str