"""Which tags make an OSM change worth reporting. A rule is a tag key plus the values that count (None = any value but "no")."""
from __future__ import annotations

# category -> {tag key: accepted values or None for any}
CATEGORIES: dict[str, dict[str, frozenset[str] | None]] = {
    "road": {"highway": frozenset({"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "service", "track", "path", "road", "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link"})},
    "military": {"military": None, "landuse": frozenset({"military"}), "building": frozenset({"military", "bunker"})},
    "barrier": {"barrier": frozenset({"fence", "wall", "gate", "border_control", "checkpoint", "bollard", "chain", "cable_barrier", "jersey_barrier", "tank_trap"}), "border_type": None},
    "aeroway": {"aeroway": None},
    "border": {"boundary": frozenset({"administrative", "national_park", "protected_area"}), "barrier": frozenset({"border_control"}), "border_type": None},
    "railway": {"railway": frozenset({"rail", "light_rail", "narrow_gauge", "station", "halt", "construction", "abandoned", "disused"})},
    "power": {"power": frozenset({"plant", "substation", "line", "tower", "generator"})},
    "structure": {"building": None, "man_made": frozenset({"bridge", "tower", "mast", "pier", "storage_tank", "antenna", "communications_tower"}), "bridge": None, "tunnel": None},
}
# a thing that matches several categories is reported under the first of these (most specific first)
PRIORITY: tuple[str, ...] = ("military", "border", "aeroway", "barrier", "railway", "power", "road", "structure")
CLOSED_AREA_KEYS = frozenset({"building", "landuse", "aeroway", "military", "man_made", "power", "boundary", "natural", "amenity", "area"})


def categories_of(tags: dict[str, str]) -> list[str]:
    """Every category the tags match, most specific first."""
    hit: set[str] = set()
    for name, rule in CATEGORIES.items():
        for key, accepted in rule.items():
            value = tags.get(key)
            if value is None or value == "no":
                continue
            if accepted is None or value in accepted:
                hit.add(name)
    return [c for c in PRIORITY if c in hit]
