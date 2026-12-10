"""Pydantic contracts for this app's own public routes. Mirrors the ported
engine's ``engine/api/schemas.py`` field-for-field for the translate contract
so results pass through losslessly.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class TranslateRequest(BaseModel):
    text: str = Field(..., min_length=1, description="Text to translate")
    source_lang: str = Field(default="auto", description="e.g. 'auto', 'hi', 'en'")
    target_lang: str = Field(default="en", description="Always 'en' from this UI")


class TranslateResponse(BaseModel):
    model_config = {"protected_namespaces": ()}

    translated_text: str
    detected_language: str | None = None
    corrected_text: str | None = None
    pronunciation: str | None = None
    mixed_components: list[str] = []
    script_type: str
    route_reason: str
    model_used: str
    latency_ms: float
    cache_hit: bool = False
    entity_issues: list[str] = []


class HealthResponse(BaseModel):
    status: str
    models: dict[str, bool] = {}


class CustomTargetRequest(BaseModel):
    type: str = Field(..., description="'handles' | 'keywords' | 'channels'")
    value: str


class CustomTargetResponse(BaseModel):
    added: bool
    type: str
    value: str
