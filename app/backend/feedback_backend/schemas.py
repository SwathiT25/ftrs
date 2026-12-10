"""Request/response contracts for the feedback surface."""

from __future__ import annotations

import base64
import binascii
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_NAME_CHARS = 200
MAX_TEXT_CHARS = 4000
# Base64 data-URL cap for the shortcomings screenshot, sized for a ~6MB image
# (base64 inflates raw bytes by ~4/3) -- the frontend also caps the source
# file before it ever gets here, this is the backend's own backstop.
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
MAX_SCREENSHOT_CHARS = 7_000_000
_RASTER_SIGNATURES = {
    "image/png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR",
    "image/jpeg": lambda data: data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"),
    "image/gif": lambda data: data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 14,
    "image/webp": lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP" and int.from_bytes(data[4:8], "little") + 8 == len(data),
}


def validate_raster_screenshot(value: str) -> str:
    """Accept bounded base64 raster data only when MIME and file signature agree."""
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_SCREENSHOT_CHARS:
        raise ValueError("screenshot is too large")
    if not cleaned.startswith("data:") or ";base64," not in cleaned:
        raise ValueError("screenshot must be a base64 raster image data URL")
    header, encoded = cleaned[5:].split(";base64,", 1)
    check = _RASTER_SIGNATURES.get(header.lower())
    if check is None or not encoded:
        raise ValueError("screenshot must be PNG, JPEG, GIF, or WebP")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("screenshot has invalid base64 data") from exc
    if len(raw) > MAX_SCREENSHOT_BYTES:
        raise ValueError("screenshot is too large")
    if not check(raw):
        raise ValueError("screenshot MIME type does not match a supported raster image")
    return cleaned

# Mirrors the module names in src/data/modules.js so an admin reading a
# submission can tell exactly which page it was about.
Page = Literal[
    "",
    "Instability Analysis",
    "News Media",
    "Social Media",
    "Social Monitoring",
    "ADS-B Data",
    "Satellite Imagery",
    "Report Generator",
    "Chat",
]


class SurveyAnswerIn(BaseModel):
    """One catalogue answer. Rating may send label and/or numeric value."""

    question_id: int
    answer: Any = ""
    value: int | None = None


class FeedbackIn(BaseModel):
    """One submission from the App Survey form.

    Survey questions (choice / rating / text) come from the shared catalogue and
    are posted as ``answers``. Page, issue report, and screenshot stay on the
    app_feedback row itself.
    """

    page: Page = Field("", description="Which page/module the feedback is about.")
    has_issue: bool = Field(False, description="Whether they hit a problem or error.")
    issue: str = Field("", description="Problem description; required when has_issue is true.")
    screenshot: str = Field(
        "", description="Optional screenshot for the shortcomings question, as a data: URL."
    )
    answers: list[SurveyAnswerIn] = Field(default_factory=list)

    @field_validator("issue")
    @classmethod
    def _issue_length(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if len(cleaned) > MAX_TEXT_CHARS:
            raise ValueError(f"free-text answers must be at most {MAX_TEXT_CHARS} characters")
        return cleaned

    @field_validator("screenshot")
    @classmethod
    def _screenshot_shape(cls, value: str) -> str:
        return validate_raster_screenshot(value)

    @model_validator(mode="after")
    def _issue_required_when_reporting_one(self) -> "FeedbackIn":
        if self.has_issue and not self.issue:
            raise ValueError("issue is required when has_issue is true")
        if not self.has_issue and self.issue:
            object.__setattr__(self, "issue", "")
        return self


class FeedbackOut(BaseModel):
    """One stored App Survey submission for the admin list.

    Legacy survey columns are still returned for rows written before the
    catalogue migration; new rows carry answers instead.
    """

    id: int
    name: str
    page: str = ""
    ease_of_use: str = ""
    satisfaction: str = ""
    found_information: str = ""
    improvements: str = ""
    has_issue: bool
    issue: str
    source_diversity: int | None = None
    source_attribution: int | None = None
    factuality: int | None = None
    event_actor_accuracy: int | None = None
    timeliness: int | None = None
    consistency: int | None = None
    bias_flagging: int | None = None
    structure_clarity: int | None = None
    completeness_depth: int | None = None
    confidence_calibration: int | None = None
    good_features: str = ""
    shortcomings: str = ""
    screenshot: str = ""
    rating: int | None = None
    answers: list[dict] = Field(default_factory=list)
    submitted_by_username: str
    created_at: datetime


class FeedbackAck(BaseModel):
    """Reply to a successful POST. The submitter is not an admin in the general
    case, so they get back an id and nothing else -- not the stored row."""

    id: int
    saved: bool = True
