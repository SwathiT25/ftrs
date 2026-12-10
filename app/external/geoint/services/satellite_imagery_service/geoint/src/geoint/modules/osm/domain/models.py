"""What an OSM diff is made of, and what the change extractor reports. Pure data: no XML, no database."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Action = Literal["create", "modify", "delete"]
ElementType = Literal["node", "way", "relation"]
BBox = tuple[float, float, float, float]  # west, south, east, north (lon/lat degrees)


@dataclass(frozen=True)
class Member:
    type: ElementType
    ref: int
    role: str = ""


@dataclass(frozen=True)
class OsmElement:
    """One node, way or relation as an osmChange file states it."""
    action: Action
    type: ElementType
    id: int
    version: int = 0
    timestamp: str = ""
    changeset: int = 0
    user: str = ""
    lat: float | None = None            # nodes only
    lon: float | None = None
    tags: dict[str, str] = field(default_factory=dict)
    nodes: tuple[int, ...] = ()         # ways: node refs in order
    members: tuple[Member, ...] = ()    # relations


@dataclass(frozen=True)
class FeatureChange:
    """A change worth reporting: what kind of thing, what happened to it, where, and why it matters."""
    action: Action
    type: ElementType
    id: int
    category: str                       # a key of rules.CATEGORIES
    tags: dict[str, str]
    bbox: BBox | None
    geometry: dict | None               # GeoJSON (LineString / Polygon / Point) when the nodes were known
    timestamp: str = ""
    changeset: int = 0
    user: str = ""
    version: int = 0


@dataclass(frozen=True)
class DiffSummary:
    elements: int
    by_action: dict[str, int]
    by_type: dict[str, int]
    changes: int
    by_category: dict[str, int]
