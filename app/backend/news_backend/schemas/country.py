"""Pydantic request/response models for /api/country/coordinates."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CountryCoordinatesRequest(BaseModel):
    content: str = Field(..., min_length=1, description="RAG-generated answer text to scan for country mentions")


class CoordinatesOut(BaseModel):
    lat: float
    lng: float


class CountryOut(BaseModel):
    name: str
    display_name: str
    coordinates: CoordinatesOut
    mention_count: int


class CountryCoordinatesResponse(BaseModel):
    count: int
    countries: list[CountryOut] = Field(default_factory=list)
