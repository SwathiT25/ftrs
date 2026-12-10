"""Turn a parsed osmChange into the changes worth reporting: roads, military and border features, barriers, airfields, railways, power and structures."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping

from geoint.modules.osm.diff_processing.geometry_builder import Coord, build_geometry, geometry_bbox, node_index
from geoint.modules.osm.domain.models import BBox, DiffSummary, FeatureChange, OsmElement
from geoint.modules.osm.domain.rules import categories_of


def _intersects(a: BBox, b: BBox) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def extract_changes(elements: Iterable[OsmElement], *, categories: set[str] | None = None, bbox: BBox | None = None,
                    node_lookup: Mapping[int, Coord] | None = None) -> list[FeatureChange]:
    """The reportable changes of a diff.

    A thing is reported under its most specific category (see rules.PRIORITY). Deleted elements carry the tags the diff gives them (usually none), so a delete is reported only when it has tags that match;
    `node_lookup` supplies coordinates for way nodes the diff does not carry. `categories` and `bbox` narrow the result; a change with no known position is kept when `bbox` is given (it cannot be ruled out).
    Plain untagged nodes (the vertices of ways) are never reported on their own.
    """
    items = list(elements)
    known = node_index(items)
    out: list[FeatureChange] = []
    for e in items:
        if not e.tags:
            continue
        cats = categories_of(e.tags)
        if not cats:
            continue
        category = cats[0]
        if categories is not None and category not in categories:
            continue
        geometry = build_geometry(e, known, node_lookup)
        box = geometry_bbox(geometry)
        if bbox is not None and box is not None and not _intersects(box, bbox):
            continue
        out.append(FeatureChange(action=e.action, type=e.type, id=e.id, category=category, tags=dict(e.tags), bbox=box, geometry=geometry,
                                 timestamp=e.timestamp, changeset=e.changeset, user=e.user, version=e.version))
    return out


def summarize(elements: Iterable[OsmElement], changes: Iterable[FeatureChange]) -> DiffSummary:
    els, chs = list(elements), list(changes)
    return DiffSummary(elements=len(els), by_action=dict(Counter(e.action for e in els)), by_type=dict(Counter(e.type for e in els)),
                       changes=len(chs), by_category=dict(Counter(c.category for c in chs)))
