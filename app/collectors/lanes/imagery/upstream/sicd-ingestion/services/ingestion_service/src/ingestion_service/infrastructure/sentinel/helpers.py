"""The few geometry/block helpers the STAC crawler needs, copied from GeoLibre satellite_tiles
`server/pipeline_runner.py` (they live in a module that also imports the whole processing stack,
which this internet-facing service must not carry).

Same formulas, same file names on disk: `block_<z>_<x>_<y>.mbtiles` plus `.done_v2` marks a
finished block, so the app-side processor and this crawler agree on what is pending.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ORIGIN_SHIFT = 20037508.342789244


def tile_bounds_3857(z: int, x: int, y: int) -> "tuple[float, float, float, float]":
    n = 2 ** z
    tile_size = 2.0 * ORIGIN_SHIFT / n
    min_x = -ORIGIN_SHIFT + x * tile_size
    max_x = min_x + tile_size
    max_y = ORIGIN_SHIFT - y * tile_size
    min_y = max_y - tile_size
    return min_x, min_y, max_x, max_y


def block_id_of(block: "dict[str, int]") -> str:
    return f"{block['z']}_{block['x']}_{block['y']}"


def block_is_done(cache_dir: Path, block: "dict[str, int]") -> bool:
    bid = block_id_of(block)
    mbt = cache_dir / f"block_{bid}.mbtiles"
    done = cache_dir / f"block_{bid}.mbtiles.done_v2"
    return done.exists() and mbt.exists() and mbt.stat().st_size > 4096


def discover_countries(countries_dir: Path) -> "list[str]":
    if not countries_dir.is_dir():
        return []
    out = []
    for p in sorted(countries_dir.glob("*_aoi.geojson")):
        slug = p.name[: -len("_aoi.geojson")]
        if (countries_dir / f"{slug}_blocks.json").exists():
            out.append(slug)
    return out


def load_country_config(countries_dir: Path, slug: str) -> "tuple[dict[str, Any], list[dict[str, int]]]":
    aoi = json.loads((countries_dir / f"{slug}_aoi.geojson").read_text(encoding="utf-8"))
    blocks = json.loads((countries_dir / f"{slug}_blocks.json").read_text(encoding="utf-8"))
    return aoi, blocks
