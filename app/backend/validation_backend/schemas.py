"""Request/response contracts for article validation.

The step payloads are one flat model: ``step`` says which group of fields the
request carries, and the validator insists on exactly that group. Closed sets are
``Literal``s here and CHECK constraints in ``migrations/article_validation.sql``.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_TEXT_CHARS = 2000
MAX_URL_CHARS = 2048
MAX_MINE_URLS = 500

Step = Literal["relevance", "location", "taxonomy", "severity", "review"]
STEP_NUMBER: dict[str, int] = {"relevance": 1, "location": 2, "taxonomy": 3, "severity": 4, "review": 5}

Relevance = Literal["relevant", "not_relevant"]
Colour = Literal["green", "yellow", "red"]
Band = Literal["", "green", "yellow", "red"]

# D01 / D01.T02 / D01.T02.C03, or D00 (out of scope).
_TAXON_RE = re.compile(r"^D\d{2}(\.T\d{2}(\.C\d{2})?)?$")

# The severity inputs an analyst may edit. Anything else is dropped rather than stored.
METRIC_NUMBERS = (
    "goldsteinscale", "quadclass", "cas_kill", "cas_wound", "cas_arrest", "cas_affect",
    "n_mentions", "tone_mean",
)
METRIC_TEXTS = ("actor1code", "actor2code", "actor1_name", "actor2_name", "eventcode")


def _clean_metrics(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    out: dict[str, Any] = {}
    for key in METRIC_NUMBERS:
        v = value.get(key)
        if v is None or v == "":
            out[key] = None
        elif isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"{key} must be a number")
        else:
            out[key] = v
    for key in METRIC_TEXTS:
        v = value.get(key)
        out[key] = "" if v is None else str(v).strip()[:120]
    return out


class LocationCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    place: str = Field(default="", max_length=200)
    country: str = Field(default="", max_length=100)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    # How the analyst gave the place: picked from the gazetteer search ("search", with the gazetteer id) or typed by hand
    # ("manual"). Empty for rows saved before the search existed.
    place_id: str = Field(default="", max_length=80)
    chosen: Literal["", "search", "manual"] = ""


class _ArticleFields(BaseModel):
    """Every answer the wizard collects, plus the context the analyst saw. Shared by both request models."""

    model_config = ConfigDict(extra="forbid")

    article_url: str = Field(min_length=1, max_length=MAX_URL_CHARS)

    # Context at the time of review (stored on first sight, kept afterwards).
    globaleventid: int | None = None
    category_id_at_review: str = Field(default="", max_length=40)
    hybrid_w_at_review: float | None = Field(default=None, ge=0, le=1)
    hybrid_band_at_review: Band = ""
    grid_band_at_review: Band = ""      # colour of the grid cell / dot the popup was opened from

    # relevance
    relevance: Relevance | None = None
    relevance_reason: str = Field(default="", max_length=MAX_TEXT_CHARS)

    # location
    location_ok: bool | None = None
    location_corrected: LocationCorrection | None = None

    # taxonomy
    taxonomy_is_correct: bool | None = None
    taxonomy_suggested: str = Field(default="", max_length=40)

    # severity
    metrics_original: dict[str, Any] | None = None
    metrics_edited: dict[str, Any] | None = None
    expected_colour: Colour | None = None          # the grid cell
    expected_event_colour: Colour | None = None    # the event itself
    preview_w: float | None = Field(default=None, ge=0, le=1)
    preview_band: Band = ""

    notes: str = Field(default="", max_length=MAX_TEXT_CHARS)

    @field_validator("article_url")
    @classmethod
    def _strip_url(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("article_url is required")
        return v

    @field_validator("taxonomy_suggested")
    @classmethod
    def _taxon_shape(cls, v: str) -> str:
        v = v.strip()
        if v and not _TAXON_RE.match(v):
            raise ValueError("taxonomy_suggested must look like D01, D01.T02 or D01.T02.C03")
        return v

    @field_validator("metrics_original", "metrics_edited")
    @classmethod
    def _metrics(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return _clean_metrics(v)



class ValidationStepIn(_ArticleFields):
    """Save ONE step (kept for API clients that save as they go; the S2 drawer uses ValidationSubmitIn)."""

    step: Step

    @model_validator(mode="after")
    def _step_fields(self) -> "ValidationStepIn":
        if self.step == "relevance" and self.relevance is None:
            raise ValueError("relevance is required for the relevance step")
        if self.step == "location":
            if self.location_ok is None:
                raise ValueError("location_ok is required for the location step")
            if self.location_ok is False and self.location_corrected is None:
                raise ValueError("location_corrected is required when the location is wrong")
        if self.step == "taxonomy":
            if self.taxonomy_is_correct is None:
                raise ValueError("taxonomy_is_correct is required for the taxonomy step")
            if self.taxonomy_is_correct is False and not self.taxonomy_suggested:
                raise ValueError("taxonomy_suggested is required when the taxonomy is wrong")
        if self.step == "severity" and self.expected_colour is None:
            raise ValueError("expected_colour is required for the severity step")
        return self


class MineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    urls: list[str] = Field(max_length=MAX_MINE_URLS)

    @field_validator("urls")
    @classmethod
    def _urls(cls, v: list[str]) -> list[str]:
        out = [u.strip() for u in v if isinstance(u, str) and u.strip()]
        if any(len(u) > MAX_URL_CHARS for u in out):
            raise ValueError("a url is too long")
        return out


class ValidationSubmitIn(_ArticleFields):
    """The whole review in one request, saved atomically. Relevant articles need every step answered; a
    not-relevant article needs only the relevance answer (its other steps are cleared)."""

    @model_validator(mode="after")
    def _complete(self) -> "ValidationSubmitIn":
        if self.relevance is None:
            raise ValueError("relevance is required")
        if self.relevance == "not_relevant":
            return self
        if self.location_ok is None:
            raise ValueError("location_ok is required")
        if self.location_ok is False and self.location_corrected is None:
            raise ValueError("location_corrected is required when the location is wrong")
        if self.taxonomy_is_correct is None:
            raise ValueError("taxonomy_is_correct is required")
        if self.taxonomy_is_correct is False and not self.taxonomy_suggested:
            raise ValueError("taxonomy_suggested is required when the taxonomy is wrong")
        if self.expected_colour is None:
            raise ValueError("expected_colour is required")
        if self.expected_event_colour is None:
            raise ValueError("expected_event_colour is required")
        return self
