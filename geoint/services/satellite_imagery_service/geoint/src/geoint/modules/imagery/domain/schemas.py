"""Pydantic schemas for mosaic endpoints."""

from __future__ import annotations

from typing import Any, List, Optional
from pydantic import BaseModel


class LocationSummary(BaseModel):
    location_id: int
    location_name: str
    center_lat: float
    center_lon: float
    radius_m: float
    mosaic_count: int


class LocationsResponse(BaseModel):
    locations: List[LocationSummary]


class MosaicDate(BaseModel):
    mosaic_id: int
    mosaic_no: int
    acquisition_date: str


class DatesResponse(BaseModel):
    location_id: int
    mosaics: List[MosaicDate]


class BoundingBoxResponse(BaseModel):
    mosaic_id: int
    west: float
    south: float
    east: float
    north: float

