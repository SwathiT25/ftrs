"""Mosaic domain models."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Location:
    name: str
    lat: float
    lon: float
    region: Optional[str] = None


@dataclass
class DateEntry:
    date: str
    location: str
    path: Optional[str] = None


@dataclass
class Mosaic:
    location: str
    dates: List[DateEntry] = field(default_factory=list)
    zoom_level: int = 15
