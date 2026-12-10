"""Border catalog and relation-to-border tagging for the OSM monitor.

Border definitions (CODE -> COUNTRY) come from the Border Atlas (`border_blocks`), so the OSM dropdown matches Border Scan's borders without duplicating geographic data.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable

from fortress.modules.osm.domain import areas as dom

logger = logging.getLogger("geoint.fortress.osm.borders")

FALLBACK_BORDERS: tuple[tuple[str, str], ...] = (
    ("PAK", "Pakistan"),
    ("AFG", "Afghanistan"),
    ("CHN", "China"),
    ("NPL", "Nepal"),
    ("BTN", "Bhutan"),
    ("BGD", "Bangladesh"),
    ("MMR", "Myanmar"),
)

# Default border memberships for the preconfigured OSM relations (used when FORTRESS_OSM_DEFAULT_RELATIONS omits explicit [CODE|...] tags).
KNOWN_RELATION_BORDERS: dict[int, tuple[str, ...]] = {
    2027346: ("CHN", "BTN", "MMR"),  # Arunachal Pradesh
    2713465: ("CHN",),               # Aksai Chin
}

_BRACKET_RE = re.compile(r"^(.*?)\s*\[([A-Za-z0-9_,|\s]+)\]\s*$")


def list_borders() -> list[dict[str, str]]:
    """Active land borders from the Border Atlas, in atlas order."""
    try:
        from fortress.modules.medium_resolution.border_blocks.infrastructure import reference

        atlas = reference.atlas_model()
        if atlas.names:
            return [{"code": code, "country": country} for code, country in atlas.names.items()]
    except Exception:  # noqa: BLE001 - pure unit tests / minimal setups fall back to the standard atlas list
        logger.debug("Using fallback border catalog", exc_info=True)
    return [{"code": code, "country": country} for code, country in FALLBACK_BORDERS]


def known_codes() -> set[str]:
    return {b["code"] for b in list_borders()}


def normalize_border_codes(codes: Iterable[str] | None, *, strict: bool = True) -> list[str]:
    """Clean, deduplicate, and optionally validate border codes against the Border Atlas."""
    allowed = known_codes() if strict else None
    out: list[str] = []
    seen: set[str] = set()
    for raw in codes or ():
        code = str(raw or "").strip().upper()
        if not code:
            continue
        if allowed is not None and code not in allowed:
            raise dom.AreaError("bad_border", f"Unknown border code {code!r}.")
        if code not in seen:
            seen.add(code)
            out.append(code)
    return out


def parse_default_relation_entry(part: str) -> tuple[str, int, list[str]]:
    """Parse one FORTRESS_OSM_DEFAULT_RELATIONS item: 'Name=id' or 'Name=id[CODE|CODE]' or 'id'.

    Raises AreaError for malformed entries.
    """
    text = part.strip()
    explicit_codes: list[str] | None = None
    m = _BRACKET_RE.match(text)
    if m:
        text = m.group(1).strip()
        explicit_codes = normalize_border_codes(re.split(r"[,|\s]+", m.group(2)), strict=False)
    name, _, rid_raw = text.rpartition("=")
    rid = dom.check_relation(rid_raw)
    label = name.strip() or f"OSM relation {rid_raw.strip()}"
    codes = explicit_codes if explicit_codes is not None else list(KNOWN_RELATION_BORDERS.get(rid, ()))
    return label, rid, codes
