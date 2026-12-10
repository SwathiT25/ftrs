"""Change detection domain models."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class CDRequest:
    pre_path: str
    post_path: str
    model_name: str = "siamese_resnet"
    threshold: float = 0.5
    generate_outputs: bool = False


@dataclass
class ChangePolygon:
    area_pct: float
    polygon_count: int
    data_quality: str


@dataclass
class CDResponse:
    model: str
    changed_area_pct: float
    polygons: Optional[List] = None
    data_quality: str = "UNKNOWN"
    output_file_id: Optional[str] = None
